"""Durable synthetic payment controller; adapter I/O never holds tenant locks.

An authenticated receipt proves intake only. Independent fake provider truth,
the protected object registry and an immutable invoice govern monetary facts.
Application retains original-period reservations and never locks accounts/IAM.
"""
import asyncio
import hashlib
import json
from uuid import UUID, uuid4

from sqlalchemy import case, func, insert, select, update
from sqlalchemy.exc import (DBAPIError, DataError, IntegrityError, InternalError,
    NotSupportedError, ProgrammingError, TimeoutError as DatabasePoolTimeout)

from . import billing_models as bm, billing_payment_models as pm, billing_refund_models as rm, models as m
from .billing_entitlements import allocation_count, lock_subscription
from .db import make_engine, tenant_session


def fake_payment_enabled(settings):
    return settings.environment in {"development", "test"} and settings.billing_fake_enabled is True


def build_payment_service(engine, settings):
    if not fake_payment_enabled(settings):
        return None
    if not (settings.billing_fake_database_url and settings.billing_ingress_database_url
            and settings.encryption_key and settings.billing_merchant_id):
        raise ValueError("billing_fake_configuration_required")
    from .billing_fake_provider import FakePaymentProvider
    from .billing_payment_ingress import PaymentIngress
    merchant = UUID(settings.billing_merchant_id)
    fake_engine = make_engine(settings.billing_fake_database_url, pool_size=2, max_overflow=0)
    ingress_engine = make_engine(settings.billing_ingress_database_url, pool_size=2, max_overflow=0)
    provider = FakePaymentProvider(fake_engine, settings, merchant)
    ingress = PaymentIngress(ingress_engine, settings, merchant)
    return BillingPaymentService(engine, settings, provider, ingress)


async def payment_journal(session, subscription, action, key, snapshot, now):
    digest = hashlib.sha256(json.dumps(snapshot, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
    await session.execute(insert(bm.changes).values(id=uuid4(), tenant_id=subscription["tenant_id"],
        subscription_id=subscription["id"], control_version=subscription["control_version"],
        action=action, idempotency_key=key, request_hash=digest, response_snapshot=snapshot,
        occurred_at=now, synthetic=True))
    await session.execute(insert(m.audit).values(id=uuid4(), tenant_id=subscription["tenant_id"],
        action=action, object_id=subscription["id"]))


async def activate_paid_invoice(session, subscription, period, attempt, invoice, fact, now):
    """Requires subscription guard; fresh time/allocations determine eligibility."""
    if attempt["state"] == "applied":
        return "applied"
    state, reason = None, None
    blocked = await session.scalar(select(rm.financial_blocks.c.id).where(
        rm.financial_blocks.c.invoice_id == invoice["id"]).limit(1))
    if blocked:
        state, reason = "paid_unapplied", "billing_financial_block"
    elif attempt["error_code"] == "financial_evidence_pending":
        state, reason = "paid_unapplied", "financial_evidence_pending"
    elif subscription["current_intent_id"] != attempt["id"]:
        state, reason = "paid_unapplied", "checkout_superseded"
    elif subscription["cancel_at_period_end"]:
        state, reason = "paid_unapplied", "subscription_canceled"
    elif fact["paid_at"] >= invoice["expires_at"] or now >= invoice["target_ends_at"]:
        state, reason = "paid_unapplied", "checkout_expired"
    elif period["id"] != invoice["predecessor_period_id"]:
        state, reason = "paid_unapplied", "checkout_predecessor_changed"
    elif now < invoice["target_begins_at"]:
        state = "awaiting_period"
    else:
        account_count = await allocation_count(session, bm.account_allocations, subscription, now)
        seat_count = await allocation_count(session, bm.seat_allocations, subscription, now)
        # Counts can wait on database resources. Expired target remains ineligible.
        now = await session.scalar(select(func.clock_timestamp()))
        if now >= invoice["target_ends_at"]:
            state, reason = "paid_unapplied", "checkout_expired"
        elif (account_count > invoice["account_slot_limit"]
                or seat_count > invoice["operator_seat_limit"]):
            state, reason = "awaiting_capacity", "billing_target_capacity"
        else:
            await session.execute(insert(bm.periods).values(id=invoice["target_period_id"],
                tenant_id=subscription["tenant_id"], subscription_id=subscription["id"], kind="subscription",
                begins_at=invoice["target_begins_at"], ends_at=invoice["target_ends_at"],
                send_limit=invoice["send_limit"], reserved=0, committed=0, synthetic=True, created_at=now))
            subscription = (await session.execute(update(bm.subscriptions).where(
                bm.subscriptions.c.id == subscription["id"]).values(state="active", billing_mode="fake",
                    currency=invoice["currency"], current_period_id=invoice["target_period_id"],
                    plan_version_id=invoice["plan_version_id"], account_slot_limit=invoice["account_slot_limit"],
                    operator_seat_limit=invoice["operator_seat_limit"], storage_bytes_limit=invoice["storage_bytes_limit"],
                    grace_ends_at=None, control_version=bm.subscriptions.c.control_version + 1)
                .returning(bm.subscriptions))).mappings().one()
            # Old period usage remains intact. Only the current projection resets.
            await session.execute(update(m.quotas).where(m.quotas.c.tenant_id == subscription["tenant_id"])
                .values(current_billing_period_id=invoice["target_period_id"], send_limit=invoice["send_limit"],
                    reserved=0, committed=0))
            state = "applied"
            await payment_journal(session, subscription, "subscription.payment_applied", "apply-" + attempt["id"].hex,
                {"attempt_id": str(attempt["id"]), "invoice_id": str(invoice["id"]),
                 "period_id": str(invoice["target_period_id"]), "control_version": subscription["control_version"],
                 "synthetic": True}, now)
    await session.execute(update(pm.attempts).where(pm.attempts.c.id == attempt["id"])
        .values(state=state, error_code=reason, updated_at=now))
    if state == "applied":
        from .inbox_realtime import append_workspace_policy
        await append_workspace_policy(session, subscription["tenant_id"])
    return state


class BillingPaymentService:
    def __init__(self, engine, settings, provider, ingress):
        self.engine, self.settings = engine, settings
        self.provider, self.ingress = provider, ingress
        self._turn_lock = asyncio.Lock()

    async def initialize(self):
        await self.provider.initialize()
        await self.ingress.initialize()

    async def close(self):
        await self.provider.engine.dispose()
        await self.ingress.engine.dispose()

    async def provision(self, tenant_id, attempt_id):
        """Stable provider key survives response loss, retries and process restart."""
        async with tenant_session(self.engine, tenant_id) as session:
            attempt = (await session.execute(select(pm.attempts).where(pm.attempts.c.id == attempt_id))).mappings().first()
            if attempt is None:
                return False
            invoice = (await session.execute(select(pm.invoices).where(pm.invoices.c.id == attempt["invoice_id"]))).mappings().one()
        from .billing_fake_provider import PaymentProviderError
        invariant_failure = False
        try:
            remote = await self.provider.create_payment(attempt["provider_key"], invoice["amount_minor"], invoice["currency"])
        except (DataError, IntegrityError, InternalError, NotSupportedError, ProgrammingError):
            # Broken provider SQL/schema is not an uncertain remote response.
            # Keep this failure explicit without exposing SQL or parameters.
            invariant_failure = True
        except (PaymentProviderError, DBAPIError, DatabasePoolTimeout, TimeoutError, OSError):
            # Never persist exception messages, remote bodies or credentials.
            async with tenant_session(self.engine, tenant_id) as session:
                await lock_subscription(session, tenant_id)
                await session.execute(update(pm.attempts).where(pm.attempts.c.id == attempt_id,
                    pm.attempts.c.state.in_(["created", "pending", "unknown"])).values(
                        state="unknown", error_code=case((pm.attempts.c.error_code == "financial_evidence_pending",
                            "financial_evidence_pending"), else_="payment_provider_unknown"), updated_at=func.clock_timestamp()))
            return False
        if invariant_failure:
            # Raise after leaving the DB exception handler: middleware must not
            # be able to reconstruct a SQL cause from __context__.
            raise RuntimeError("billing_payment_invariant_failure") from None
        if (remote["merchant_id"] != attempt["merchant_id"] or remote["provider_key"] != attempt["provider_key"]
                or remote["amount_minor"] != invoice["amount_minor"] or remote["currency"] != invoice["currency"]):
            raise ValueError("payment_provider_scope_mismatch")
        async with tenant_session(self.engine, tenant_id) as session:
            await lock_subscription(session, tenant_id)
            current = (await session.execute(select(pm.attempts).where(pm.attempts.c.id == attempt_id))).mappings().one()
            mapped = (await session.execute(select(pm.object_mappings).where(
                pm.object_mappings.c.attempt_id == attempt_id))).mappings().first()
            if mapped is None:
                await session.execute(insert(pm.object_mappings).values(id=uuid4(), tenant_id=tenant_id,
                    attempt_id=attempt_id, merchant_id=attempt["merchant_id"], provider_object_id=remote["id"], synthetic=True))
            elif mapped["merchant_id"] != attempt["merchant_id"] or mapped["provider_object_id"] != remote["id"]:
                raise ValueError("payment_provider_scope_mismatch")
            values = {"provider_object_id": remote["id"], "updated_at": func.clock_timestamp()}
            if current["state"] in {"created", "pending", "unknown"}:
                values.update(state="pending", error_code=("financial_evidence_pending"
                    if current["error_code"] == "financial_evidence_pending" else None))
            await session.execute(update(pm.attempts).where(pm.attempts.c.id == attempt_id).values(**values))
        return True

    async def pump_events(self, *, limit=100):
        count = 0
        for event in await self.provider.pending_events(limit=limit):
            raw, headers = await self.provider.signed_event(event)
            await self.ingress.receive(raw, headers, merchant_id=self.provider.merchant_id)
            # Crash after intake commit safely redelivers the same immutable event.
            await self.provider.mark_event_delivered(event["id"])
            count += 1
        return count

    async def apply_receipt(self, receipt):
        from .billing_payment_ingress import PaymentIngressError, parse_payment_event
        try:
            event = parse_payment_event(self.ingress.decrypt_receipt_raw(receipt))
        except PaymentIngressError:
            await self.ingress.mark_receipt(receipt["id"], "quarantined", error_code="stored_payment_raw_invalid")
            return True
        object_id = event["object_id"]
        mapping = await self.ingress.lookup_mapping(object_id)
        if mapping is None:
            # A signed event can arrive before the create response/mapping commit.
            await self.ingress.mark_receipt(receipt["id"], "pending", error_code="payment_mapping_pending")
            return False
        if event.get("kind") in {"refund", "dispute"}:
            from .billing_refund_apply import apply_financial_receipt
            return await apply_financial_receipt(self, receipt, event, mapping)
        from .billing_fake_provider import PaymentProviderError
        try:
            remote = await self.provider.get_payment(object_id=object_id)
        except PaymentProviderError as exc:
            if exc.code != "payment_provider_object_not_found":
                raise
            await self.ingress.mark_receipt(receipt["id"], "quarantined", error_code="payment_object_missing")
            return True
        if (remote["merchant_id"] != receipt["merchant_id"] or remote["amount_minor"] != event["amount_minor"]
                or remote["currency"] != event["currency"] or remote["state"] != event["status"]):
            await self.ingress.mark_receipt(receipt["id"], "quarantined", error_code="payment_evidence_mismatch")
            return True
        tenant_id, attempt_id = mapping["tenant_id"], mapping["attempt_id"]
        async with tenant_session(self.engine, tenant_id) as session:
            sub, period, now = await lock_subscription(session, tenant_id)
            attempt = (await session.execute(select(pm.attempts).where(pm.attempts.c.id == attempt_id))).mappings().one()
            invoice = (await session.execute(select(pm.invoices).where(pm.invoices.c.id == attempt["invoice_id"]))).mappings().one()
            if (attempt["merchant_id"] != receipt["merchant_id"] or attempt["provider_object_id"] != object_id
                    or remote["provider_key"] != attempt["provider_key"]
                    or event["amount_minor"] != invoice["amount_minor"] or event["currency"] != invoice["currency"]):
                valid = False
            else:
                valid = True
                fact = (await session.execute(select(pm.facts).where(pm.facts.c.attempt_id == attempt_id))).mappings().first()
                if event["status"] == "succeeded":
                    if fact is None:
                        fact = (await session.execute(insert(pm.facts).values(id=uuid4(), tenant_id=tenant_id,
                            attempt_id=attempt_id, provider_event_id=event["event_id"], provider_object_id=object_id,
                            kind="paid", amount_minor=invoice["amount_minor"], currency=invoice["currency"],
                            paid_at=remote["confirmed_at"], synthetic=True).returning(pm.facts))).mappings().one()
                        await payment_journal(session, sub, "payment.paid", "paid-" + attempt_id.hex,
                            {"attempt_id": str(attempt_id), "invoice_id": str(invoice["id"]),
                             "amount_minor": invoice["amount_minor"], "currency": invoice["currency"], "synthetic": True}, now)
                    await activate_paid_invoice(session, sub, period, attempt, invoice, fact, now)
                elif fact is None and attempt["state"] not in {"applied", "paid_unapplied"}:
                    await session.execute(update(pm.attempts).where(pm.attempts.c.id == attempt_id).values(
                        state="failed", error_code="payment_failed", updated_at=now))
        await self.ingress.mark_receipt(receipt["id"], "processed" if valid else "quarantined",
            error_code=None if valid else "payment_scope_mismatch")
        from .billing_refund_apply import release_financial_pending_activation
        await release_financial_pending_activation(self, tenant_id, attempt_id)
        return True

    async def process_one(self, tenant_id=None):
        """A bounded receipt/renewal turn; unknown mappings remain durable pending."""
        async with self._turn_lock:
            return await self._process_one(tenant_id)

    async def _process_one(self, tenant_id):
        changed = await self.pump_events(limit=100) > 0
        for receipt in await self.ingress.fetch_pending(limit=100, tenant_id=tenant_id):
            mapping = await self.ingress.lookup_mapping(receipt["provider_object_id"])
            if mapping is None:
                await self.ingress.mark_receipt(receipt["id"], "pending", error_code="payment_mapping_pending")
            if mapping is not None and (tenant_id is None or mapping["tenant_id"] == tenant_id):
                changed = await self.apply_receipt(receipt) or changed
        if tenant_id is not None:
            release_pending = []
            async with tenant_session(self.engine, tenant_id) as session:
                sub, period, now = await lock_subscription(session, tenant_id)
                if sub["current_intent_id"]:
                    attempt = (await session.execute(select(pm.attempts).where(
                        pm.attempts.c.id == sub["current_intent_id"]))).mappings().one()
                    if attempt["state"] in {"awaiting_period", "awaiting_capacity"}:
                        invoice = (await session.execute(select(pm.invoices).where(
                            pm.invoices.c.id == attempt["invoice_id"]))).mappings().one()
                        fact = (await session.execute(select(pm.facts).where(pm.facts.c.attempt_id == attempt["id"]))).mappings().one()
                        state = await activate_paid_invoice(session, sub, period, attempt, invoice, fact, now)
                        changed = state != attempt["state"] or changed
                release_pending = (await session.execute(select(pm.attempts.c.id).where(
                    pm.attempts.c.error_code == "financial_evidence_pending").order_by(
                        pm.attempts.c.updated_at, pm.attempts.c.id).limit(20))).scalars().all()
            from .billing_refund_apply import release_financial_pending_activation
            for identifier in release_pending:
                changed = await release_financial_pending_activation(self, tenant_id, identifier) or changed
        return changed

    async def reconcile_one(self, tenant_id, attempt_id):
        await self.provision(tenant_id, attempt_id)
        async with tenant_session(self.engine, tenant_id) as session:
            object_id = await session.scalar(select(pm.attempts.c.provider_object_id).where(pm.attempts.c.id == attempt_id))
        async with self._turn_lock:
            if object_id is not None:
                # Explicit reconciliation of this owned object bypasses unknown-map
                # backoff, without scanning or activating another tenant's receipts.
                for receipt in await self.ingress.fetch_pending(limit=100, object_id=object_id):
                    await self.apply_receipt(receipt)
            await self._process_one(tenant_id)

    async def reconcile_tenant(self, tenant_id, *, limit=20):
        async with tenant_session(self.engine, tenant_id) as session:
            intent = await session.scalar(select(bm.subscriptions.c.current_intent_id))
            identifiers = (await session.execute(select(pm.attempts.c.id).where(
                pm.attempts.c.state.in_(["created", "pending", "unknown"])).order_by(
                    (pm.attempts.c.id == intent).desc(), pm.attempts.c.updated_at, pm.attempts.c.id)
                .limit(limit))).scalars().all()
            refunds = (await session.execute(select(rm.refund_attempts.c.id).where(
                rm.refund_attempts.c.state.in_(rm.REFUND_ACTIVE_STATES)).order_by(
                    rm.refund_attempts.c.updated_at, rm.refund_attempts.c.id).limit(limit))).scalars().all()
        for identifier in identifiers:
            await self.provision(tenant_id, identifier)
        from .billing_refund_apply import provision_refund, recover_financial_commands
        for identifier in refunds:
            await provision_refund(self, tenant_id, identifier)
        recovered = await recover_financial_commands(self, tenant_id, limit=limit)
        return await self.process_one(tenant_id) or bool(identifiers or refunds) or recovered

    async def provision_refund(self, tenant_id, identifier):
        from .billing_refund_apply import provision_refund
        return await provision_refund(self, tenant_id, identifier)

    async def reconcile_refund(self, tenant_id, identifier):
        from .billing_refund_apply import reconcile_refund
        return await reconcile_refund(self, tenant_id, identifier)
