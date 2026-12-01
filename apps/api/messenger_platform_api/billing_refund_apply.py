"""Independent financial evidence and invoice-scoped holds, local fake only.

Provider calls finish before tenant locks. A receipt alone never proves money;
the independent event ledger, original paid object and exact immutable invoice
must agree. Financial application never takes account or conversation locks.
"""
from uuid import UUID, uuid4

from sqlalchemy import String, and_, cast, func, insert, or_, select, update
from sqlalchemy.exc import (DBAPIError, DataError, IntegrityError, InternalError,
    NotSupportedError, ProgrammingError, TimeoutError as DatabasePoolTimeout)

from . import billing_models as bm, billing_payment_models as pm, billing_refund_models as rm
from .billing_entitlements import lock_subscription
from .db import tenant_session


async def refund_balance(session, payment_attempt_id):
    paid = await session.scalar(select(pm.facts.c.amount_minor).where(
        pm.facts.c.attempt_id == payment_attempt_id, pm.facts.c.kind == "paid"))
    confirmed = await session.scalar(select(func.coalesce(func.sum(rm.refund_facts.c.amount_minor), 0))
        .where(rm.refund_facts.c.payment_attempt_id == payment_attempt_id))
    reserved = await session.scalar(select(func.coalesce(func.sum(rm.refund_attempts.c.amount_minor), 0))
        .where(rm.refund_attempts.c.payment_attempt_id == payment_attempt_id,
               rm.refund_attempts.c.state.in_(rm.REFUND_ACTIVE_STATES),
               ~select(rm.refund_facts.c.id).where(
                   rm.refund_facts.c.refund_attempt_id == rm.refund_attempts.c.id).exists()))
    confirmed, reserved = int(confirmed), int(reserved)
    return {"paid_minor": paid or 0, "refunded_minor": confirmed, "reserved_minor": reserved,
            "available_minor": max(0, (paid or 0) - confirmed - reserved)}


async def provision_refund(service, tenant_id, identifier):
    """Stable key is durable before I/O; uncertain results keep their reservation."""
    async with tenant_session(service.engine, tenant_id) as session:
        row = (await session.execute(select(rm.refund_attempts).where(rm.refund_attempts.c.id == identifier))).mappings().first()
        if row is None:
            return False
        payment = (await session.execute(select(pm.attempts).where(pm.attempts.c.id == row["payment_attempt_id"]))).mappings().one()
    from .billing_fake_provider import PaymentProviderError
    invariant_failure = False
    try:
        remote = await service.provider.create_refund(row["provider_key"], payment["provider_object_id"],
            row["amount_minor"], row["currency"])
    except (DataError, IntegrityError, InternalError, NotSupportedError, ProgrammingError):
        invariant_failure = True
    except (PaymentProviderError, DBAPIError, DatabasePoolTimeout, TimeoutError, OSError):
        # Only independently confirmed failed evidence can release this amount.
        async with tenant_session(service.engine, tenant_id) as session:
            await lock_subscription(session, tenant_id)
            await session.execute(update(rm.refund_attempts).where(rm.refund_attempts.c.id == identifier,
                rm.refund_attempts.c.state.in_(rm.REFUND_ACTIVE_STATES)).values(
                    state="unknown", error_code="refund_provider_unknown", updated_at=func.clock_timestamp()))
        return False
    if invariant_failure:
        raise RuntimeError("billing_payment_invariant_failure") from None
    if (remote["merchant_id"] != row["merchant_id"] or remote["provider_key"] != row["provider_key"]
            or remote["payment_object_id"] != payment["provider_object_id"]
            or remote["amount_minor"] != row["amount_minor"] or remote["currency"] != row["currency"]):
        raise ValueError("refund_provider_scope_mismatch")
    async with tenant_session(service.engine, tenant_id) as session:
        await lock_subscription(session, tenant_id)
        current = (await session.execute(select(rm.refund_attempts).where(rm.refund_attempts.c.id == identifier))).mappings().one()
        if current["provider_refund_id"] not in {None, remote["id"]}:
            raise ValueError("refund_provider_scope_mismatch")
        if current["state"] in rm.REFUND_TERMINAL_STATES and current["provider_refund_id"] == remote["id"]:
            return True
        values = {"provider_refund_id": remote["id"], "updated_at": func.clock_timestamp()}
        if current["state"] in rm.REFUND_ACTIVE_STATES:
            values.update(state="pending", error_code=None)
        await session.execute(update(rm.refund_attempts).where(rm.refund_attempts.c.id == identifier).values(**values))
    return True


async def _block_invoice(session, sub, period, invoice, kind, fact, now):
    from .billing_payment_apply import payment_journal
    existing = await session.scalar(select(rm.financial_blocks.c.id).where(
        rm.financial_blocks.c.invoice_id == invoice["id"], rm.financial_blocks.c.kind == kind))
    if existing is not None:
        return False
    await session.execute(insert(rm.financial_blocks).values(id=uuid4(), tenant_id=sub["tenant_id"],
        subscription_id=sub["id"], invoice_id=invoice["id"], kind=kind,
        refund_fact_id=fact["id"] if kind == "full_refund" else None,
        dispute_fact_id=fact["id"] if kind == "dispute" else None,
        occurred_at=fact["refunded_at"] if kind == "full_refund" else fact["occurred_at"], synthetic=True))
    if period["id"] == invoice["target_period_id"] and sub["state"] != "suspended":
        sub = (await session.execute(update(bm.subscriptions).where(bm.subscriptions.c.id == sub["id"])
            .values(state="suspended", control_version=bm.subscriptions.c.control_version + 1)
            .returning(bm.subscriptions))).mappings().one()
        await payment_journal(session, sub, "subscription.financial_suspended", "hold-" + invoice["id"].hex,
            {"invoice_id": str(invoice["id"]), "period_id": str(invoice["target_period_id"]),
             "kind": kind, "control_version": sub["control_version"], "synthetic": True}, now)
    from .inbox_realtime import append_workspace_policy
    await append_workspace_policy(session, sub["tenant_id"])
    return True


async def apply_financial_receipt(service, receipt, event, mapping):
    from .billing_fake_provider import PaymentProviderError
    from .billing_payment_ingress import parse_payment_event
    from .billing_payment_apply import payment_journal
    import json

    async def reject(code):
        await service.ingress.mark_receipt(receipt["id"], "quarantined", error_code=code)
        return True

    try:
        parent = await service.provider.get_payment(object_id=event["object_id"])
        stored = await service.provider.get_financial_event(event["event_id"])
        proof = parse_payment_event(json.dumps(stored["body"], sort_keys=True, separators=(",", ":")).encode())
        remote = (await service.provider.get_refund(refund_id=event["financial_object_id"]) if event["kind"] == "refund"
                  else await service.provider.get_dispute(event["financial_object_id"]))
    except PaymentProviderError as exc:
        if exc.code not in {"payment_provider_object_not_found", "payment_provider_financial_event_not_found",
                            "refund_provider_object_not_found", "dispute_provider_object_not_found"}:
            raise
        return await reject("financial_object_missing")
    if (proof != event or receipt["provider_event_id"] != event["event_id"]
            or receipt["provider_object_id"] != event["object_id"]
            or parent["merchant_id"] != receipt["merchant_id"] or parent["state"] != "succeeded"
            or remote["merchant_id"] != receipt["merchant_id"]
            or remote["payment_object_id"] != parent["id"] or remote["amount_minor"] != event["amount_minor"]
            or remote["currency"] != event["currency"] or parent["currency"] != event["currency"]):
        return await reject("financial_evidence_mismatch")
    if event["kind"] == "refund":
        if (remote["provider_key"] != event["provider_key"] or remote["state"] != event["status"]
                or remote["confirmed_at"] != event["occurred_at"]):
            return await reject("financial_evidence_mismatch")
    elif (remote["revision"] < event["revision"] or (remote["revision"] == event["revision"] and
            (remote["status"] != event["status"] or remote["occurred_at"] != event["occurred_at"]))):
        return await reject("financial_evidence_mismatch")

    tenant_id, payment_id = mapping["tenant_id"], mapping["attempt_id"]
    valid, pending = True, False
    async with tenant_session(service.engine, tenant_id) as session:
        sub, period, now = await lock_subscription(session, tenant_id)
        payment = (await session.execute(select(pm.attempts).where(pm.attempts.c.id == payment_id))).mappings().one()
        invoice = (await session.execute(select(pm.invoices).where(pm.invoices.c.id == payment["invoice_id"]))).mappings().one()
        paid = (await session.execute(select(pm.facts).where(pm.facts.c.attempt_id == payment_id))).mappings().first()
        if (payment["merchant_id"] != receipt["merchant_id"]
                or payment["provider_object_id"] != parent["id"] or payment["provider_key"] != parent["provider_key"]
                or invoice["amount_minor"] != parent["amount_minor"] or invoice["currency"] != event["currency"]):
            valid = False
        elif paid is None:
            pending = True
            await session.execute(update(pm.attempts).where(pm.attempts.c.id == payment_id)
                .values(error_code="financial_evidence_pending", updated_at=now))
        elif paid["provider_object_id"] != parent["id"] or paid["amount_minor"] != parent["amount_minor"]:
            valid = False
        elif event["kind"] == "refund":
            attempt = (await session.execute(select(rm.refund_attempts).where(
                rm.refund_attempts.c.provider_key == event["provider_key"],
                rm.refund_attempts.c.payment_attempt_id == payment_id))).mappings().first()
            if attempt is None:
                pending = True
            elif (attempt["merchant_id"] != receipt["merchant_id"] or attempt["invoice_id"] != invoice["id"]
                    or attempt["provider_refund_id"] not in {None, remote["id"]}
                    or attempt["amount_minor"] != event["amount_minor"] or attempt["currency"] != event["currency"]):
                valid = False
            else:
                # Receipt may beat the provider create response/binding transaction.
                if attempt["provider_refund_id"] is None:
                    await session.execute(update(rm.refund_attempts).where(rm.refund_attempts.c.id == attempt["id"])
                        .values(provider_refund_id=remote["id"], updated_at=now))
                fact = (await session.execute(select(rm.refund_facts).where(
                    rm.refund_facts.c.refund_attempt_id == attempt["id"]))).mappings().first()
                if event["status"] == "succeeded" and attempt["state"] != "failed":
                    if fact is None:
                        fact = (await session.execute(insert(rm.refund_facts).values(id=uuid4(), tenant_id=tenant_id,
                            subscription_id=sub["id"], payment_attempt_id=payment_id, invoice_id=invoice["id"],
                            merchant_id=receipt["merchant_id"], refund_attempt_id=attempt["id"],
                            provider_event_id=event["event_id"], provider_refund_id=remote["id"],
                            amount_minor=event["amount_minor"], currency=event["currency"],
                            refunded_at=remote["confirmed_at"], synthetic=True).returning(rm.refund_facts))).mappings().one()
                        await payment_journal(session, sub, "refund.confirmed", "refund-" + attempt["id"].hex,
                            {"refund_attempt_id": str(attempt["id"]), "invoice_id": str(invoice["id"]),
                             "amount_minor": fact["amount_minor"], "currency": fact["currency"], "synthetic": True}, now)
                    if attempt["state"] != "confirmed":
                        await session.execute(update(rm.refund_attempts).where(rm.refund_attempts.c.id == attempt["id"])
                            .values(state="confirmed", error_code=None, updated_at=now))
                    balance = await refund_balance(session, payment_id)
                    if balance["refunded_minor"] == paid["amount_minor"] and paid["amount_minor"] > 0:
                        await _block_invoice(session, sub, period, invoice, "full_refund", fact, now)
                elif event["status"] == "failed" and fact is None and attempt["state"] != "confirmed":
                    if attempt["state"] != "failed":
                        await session.execute(update(rm.refund_attempts).where(rm.refund_attempts.c.id == attempt["id"])
                            .values(state="failed", error_code="refund_failed", updated_at=now))
                else:
                    valid = False
        else:
            fact = (await session.execute(select(rm.dispute_facts).where(
                rm.dispute_facts.c.provider_dispute_id == remote["id"],
                rm.dispute_facts.c.revision == event["revision"]))).mappings().first()
            if fact is None:
                fact = (await session.execute(insert(rm.dispute_facts).values(id=uuid4(), tenant_id=tenant_id,
                    subscription_id=sub["id"], payment_attempt_id=payment_id, invoice_id=invoice["id"],
                    merchant_id=receipt["merchant_id"], provider_dispute_id=remote["id"],
                    provider_event_id=event["event_id"], revision=event["revision"], status=event["status"],
                    amount_minor=event["amount_minor"], currency=event["currency"],
                    occurred_at=event["occurred_at"], synthetic=True).returning(rm.dispute_facts))).mappings().one()
                await payment_journal(session, sub, "dispute." + event["status"],
                    "dispute-" + remote["id"].hex + "-" + str(event["revision"]),
                    {"provider_dispute_id": str(remote["id"]), "invoice_id": str(invoice["id"]),
                     "revision": event["revision"], "status": event["status"], "synthetic": True}, now)
            await _block_invoice(session, sub, period, invoice, "dispute", fact, now)
    if pending:
        await service.ingress.mark_receipt(receipt["id"], "pending", error_code=(
            "financial_payment_pending" if paid is None else "refund_mapping_pending"))
        return False
    await service.ingress.mark_receipt(receipt["id"], "processed" if valid else "quarantined",
        error_code=None if valid else "financial_scope_mismatch")
    await release_financial_pending_activation(service, tenant_id, payment_id)
    return True


async def release_financial_pending_activation(service, tenant_id, payment_id):
    """Release the ordering fence after projection and all parent raw markers.

The separate ingress read takes no row/advisory locks and cannot invert tenant
lock order. Every application commits its fact/hold before marking raw terminal;
any other pending parent receipt therefore retains this conservative fence.
"""
    from .billing_payment_apply import activate_paid_invoice
    async with tenant_session(service.engine, tenant_id) as session:
        sub, period, now = await lock_subscription(session, tenant_id)
        payment = (await session.execute(select(pm.attempts).where(pm.attempts.c.id == payment_id))).mappings().first()
        if payment is None or payment["error_code"] != "financial_evidence_pending":
            return False
        if await service.ingress.has_pending_for_object(payment["provider_object_id"], tenant_id):
            await session.execute(update(pm.attempts).where(pm.attempts.c.id == payment_id)
                .values(updated_at=func.clock_timestamp()))
            return False
        fact = (await session.execute(select(pm.facts).where(pm.facts.c.attempt_id == payment_id))).mappings().first()
        if fact is None:
            await session.execute(update(pm.attempts).where(pm.attempts.c.id == payment_id)
                .values(updated_at=func.clock_timestamp()))
            return False
        invoice = (await session.execute(select(pm.invoices).where(pm.invoices.c.id == payment["invoice_id"]))).mappings().one()
        payment = (await session.execute(update(pm.attempts).where(pm.attempts.c.id == payment_id)
            .values(error_code=None).returning(pm.attempts))).mappings().one()
        now = await session.scalar(select(func.clock_timestamp()))
        await activate_paid_invoice(session, sub, period, payment, invoice, fact, now)
        return True


async def reconcile_refund(service, tenant_id, identifier):
    await provision_refund(service, tenant_id, identifier)
    async with tenant_session(service.engine, tenant_id) as session:
        object_id = await session.scalar(select(pm.attempts.c.provider_object_id).join(rm.refund_attempts,
            rm.refund_attempts.c.payment_attempt_id == pm.attempts.c.id).where(rm.refund_attempts.c.id == identifier))
    async with service._turn_lock:
        await service.pump_events(limit=100)
        if object_id is not None:
            for receipt in await service.ingress.fetch_pending(limit=100, object_id=object_id, tenant_id=tenant_id):
                await service.apply_receipt(receipt)
        await service._process_one(tenant_id)


async def recover_financial_commands(service, tenant_id, *, limit=20):
    """Execute already committed actor commands; facts govern terminal recovery.

This is the explicit synthetic adapter only. A fresh session is required for
API replay/current responses, while a committed durable command remains valid
work after a worker crash. Parent update time rotates unavailable work; completed
or contradicted terminal commands are excluded by independent outcome facts.
"""
    from .billing_fake_provider import PaymentProviderError, validate_batch
    validate_batch(limit)
    actions = {"billing.fake_dispute_open", "billing.fake_refund_confirm", "billing.fake_dispute_resolve"}
    snapshot = bm.changes.c.response_snapshot
    source = bm.changes.outerjoin(rm.refund_attempts, and_(
        bm.changes.c.action == "billing.fake_refund_confirm",
        cast(rm.refund_attempts.c.id, String) == snapshot["refund_attempt_id"].astext)).join(pm.attempts,
        or_(and_(bm.changes.c.action == "billing.fake_refund_confirm",
                 pm.attempts.c.id == rm.refund_attempts.c.payment_attempt_id),
            and_(bm.changes.c.action.in_({"billing.fake_dispute_open", "billing.fake_dispute_resolve"}),
                 cast(pm.attempts.c.id, String) == snapshot["payment_attempt_id"].astext)))
    opened = select(rm.dispute_facts.c.id).where(rm.dispute_facts.c.payment_attempt_id == pm.attempts.c.id).exists()
    resolved = select(rm.dispute_facts.c.id).where(
        cast(rm.dispute_facts.c.provider_dispute_id, String) == snapshot["provider_dispute_id"].astext,
        rm.dispute_facts.c.revision == 2).exists()
    async with tenant_session(service.engine, tenant_id) as session:
        rows = [dict(row) for row in (await session.execute(select(bm.changes.c.action,
            snapshot.label("snapshot"), bm.changes.c.actor_user_id, bm.changes.c.actor_membership_id,
            bm.changes.c.actor_session_id, pm.attempts.c.id.label("payment_id"),
            pm.attempts.c.provider_object_id.label("parent_id"), pm.attempts.c.invoice_id,
            rm.refund_attempts.c.id.label("refund_id"), rm.refund_attempts.c.provider_refund_id)
            .select_from(source).where(bm.changes.c.action.in_(actions), pm.attempts.c.merchant_id == service.provider.merchant_id,
                or_(and_(bm.changes.c.action == "billing.fake_dispute_open", ~opened),
                    and_(bm.changes.c.action == "billing.fake_refund_confirm",
                         rm.refund_attempts.c.state.in_(rm.REFUND_ACTIVE_STATES)),
                    and_(bm.changes.c.action == "billing.fake_dispute_resolve", ~resolved)))
            .order_by(pm.attempts.c.updated_at, bm.changes.c.occurred_at, bm.changes.c.id).limit(limit))).mappings()]
    changed = False
    for row in rows:
        body, action = row["snapshot"], row["action"]
        if (type(body) is not dict or body.get("synthetic") is not True or row["parent_id"] is None
                or any(row[field] is None for field in ("actor_user_id", "actor_membership_id", "actor_session_id"))):
            raise RuntimeError("billing_payment_invariant_failure")
        try:
            if action == "billing.fake_dispute_open":
                if (UUID(body["provider_object_id"]) != row["parent_id"]
                        or UUID(body["invoice_id"]) != row["invoice_id"] or body.get("outcome") is not None):
                    raise ValueError
                operation = service.provider.open_dispute(row["parent_id"])
            elif action == "billing.fake_refund_confirm":
                if (UUID(body["refund_attempt_id"]) != row["refund_id"]
                        or UUID(body["provider_refund_id"]) != row["provider_refund_id"]
                        or body["outcome"] not in {"succeeded", "failed"}):
                    raise ValueError
                operation = service.provider.confirm_refund(row["provider_refund_id"], outcome=body["outcome"])
            else:
                if UUID(body["payment_attempt_id"]) != row["payment_id"] or body["outcome"] not in {"won", "lost"}:
                    raise ValueError
                # An ID in a JSON command is insufficient: bind it to this
                # tenant's independently verified dispute projection first.
                dispute_id = UUID(body["provider_dispute_id"])
                async with tenant_session(service.engine, tenant_id) as session:
                    known = await session.scalar(select(rm.dispute_facts.c.id).where(
                        rm.dispute_facts.c.provider_dispute_id == dispute_id,
                        rm.dispute_facts.c.payment_attempt_id == row["payment_id"],
                        rm.dispute_facts.c.merchant_id == service.provider.merchant_id).limit(1))
                if known is None:
                    raise ValueError
                operation = service.provider.resolve_dispute(dispute_id, outcome=body["outcome"])
        except (KeyError, TypeError, ValueError):
            raise RuntimeError("billing_payment_invariant_failure") from None
        invariant_failure = False
        try:
            await operation
            changed = True
        except (DataError, IntegrityError, InternalError, NotSupportedError, ProgrammingError):
            invariant_failure = True
        except (PaymentProviderError, DBAPIError, DatabasePoolTimeout, TimeoutError, OSError):
            # Durable outcome/event proof resolves lost or conflicting responses;
            # no transport failure invents a terminal financial result.
            pass
        if invariant_failure:
            raise RuntimeError("billing_payment_invariant_failure") from None
        async with tenant_session(service.engine, tenant_id) as session:
            await lock_subscription(session, tenant_id)
            await session.execute(update(pm.attempts).where(pm.attempts.c.id == row["payment_id"])
                .values(updated_at=func.clock_timestamp()))
    return changed
