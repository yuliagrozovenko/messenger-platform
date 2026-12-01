"""Merchant-scoped refund/dispute truth, independent of customer projections.

Every mutation serializes on the original provider payment. Pending refunds
reserve its balance until independently confirmed failed; neither a caller
timeout nor a restarted controller changes that reservation. This local fake
module performs no network request, charge, refund or dispute with real money.
"""
import hashlib
import hmac
import json
from uuid import UUID, uuid4

from sqlalchemy import func, insert, select, update

from . import billing_payment_models as pm, billing_refund_models as rm
from .billing_fake_provider import (PaymentProviderError, active_merchant,
    lock_payment_guard, merchant_context, validate_money, validate_provider_key)

FINANCIAL_EVENT_TYPES = frozenset({"refund.succeeded", "refund.failed", "dispute.opened",
                                 "dispute.won", "dispute.lost"})


def financial_uuid(value, code="invalid_financial_object_id"):
    if isinstance(value, UUID):
        return value
    try:
        if type(value) is not str or len(value) != 36:
            raise ValueError
        identifier = UUID(value)
        if str(identifier) != value:
            raise ValueError
        return identifier
    except ValueError:
        raise PaymentProviderError(code, 400) from None


def validate_refund_money(amount_minor, currency):
    validate_money(amount_minor, currency)
    if amount_minor <= 0:
        raise PaymentProviderError("invalid_refund_amount", 400)


def refund_request_hash(payment_object_id, amount_minor, currency):
    identifier = financial_uuid(payment_object_id)
    validate_refund_money(amount_minor, currency)
    body = {"schema_version": "fake-refund-request-v1", "payment_object_id": str(identifier),
            "amount_minor": amount_minor, "currency": currency, "synthetic": True}
    return hashlib.sha256(json.dumps(body, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


async def _parent_guard(session, provider, payment_object_id):
    await lock_payment_guard(session, provider.merchant_id, "financial", str(payment_object_id))
    parent = (await session.execute(select(pm.fake_objects).where(
        pm.fake_objects.c.id == payment_object_id).with_for_update())).mappings().first()
    await active_merchant(session, provider.merchant_id)
    if not parent:
        raise PaymentProviderError("payment_provider_object_not_found", 404)
    if parent["state"] != "succeeded" or parent["amount_minor"] <= 0:
        raise PaymentProviderError("invalid_refund_payment_state")
    return parent


def financial_event_body(event_id, merchant_id, row, kind, status, occurred_at):
    body = {"schema_version": "fake-financial-v2", "provider": "fake", "synthetic": True,
            "event_id": str(event_id), "object_id": str(row["payment_object_id"]),
            "merchant_id": str(merchant_id), "currency": row["currency"],
            "amount_minor": row["amount_minor"], "status": status,
            "occurred_at": occurred_at.isoformat().replace("+00:00", "Z"),
            "kind": kind, "financial_object_id": str(row["id"])}
    if kind == "refund":
        body["provider_key"] = row["provider_key"]
    else:
        body["revision"] = row["revision"]
    return body


async def _emit(session, provider, row, kind, status, occurred_at):
    event_id = uuid4()
    await session.execute(insert(pm.fake_events).values(id=event_id, merchant_id=provider.merchant_id,
        object_id=row["payment_object_id"], type=kind + "." + status, occurred_at=occurred_at,
        body=financial_event_body(event_id, provider.merchant_id, row, kind, status, occurred_at),
        delivery_state="pending", delivery_attempts=0, synthetic=True))


async def create_refund(provider, provider_key, payment_object_id, amount_minor, currency):
    await provider._ready()
    validate_provider_key(provider_key)
    payment_object_id = financial_uuid(payment_object_id)
    request_hash = refund_request_hash(payment_object_id, amount_minor, currency)
    async with merchant_context(provider.engine, provider.merchant_id) as session:
        # The key lock precedes the parent lock, including conflicting replays
        # using this same key with a different payment parent.
        await lock_payment_guard(session, provider.merchant_id, "refund-create", provider_key)
        parent = await _parent_guard(session, provider, payment_object_id)
        existing = (await session.execute(select(rm.fake_refunds).where(
            rm.fake_refunds.c.provider_key == provider_key))).mappings().first()
        if existing:
            if not hmac.compare_digest(existing["request_hash"], request_hash):
                raise PaymentProviderError("refund_provider_idempotency_conflict")
            result = dict(existing)
        else:
            if currency != parent["currency"]:
                raise PaymentProviderError("refund_provider_currency_conflict")
            blocked = await session.scalar(select(rm.fake_disputes.c.id).where(
                rm.fake_disputes.c.payment_object_id == payment_object_id,
                rm.fake_disputes.c.status.in_(("opened", "lost"))))
            if blocked:
                raise PaymentProviderError("refund_provider_dispute_blocked")
            reserved = await session.scalar(select(func.coalesce(func.sum(rm.fake_refunds.c.amount_minor), 0))
                .where(rm.fake_refunds.c.payment_object_id == payment_object_id,
                       rm.fake_refunds.c.state.in_(("pending", "succeeded"))))
            if amount_minor > parent["amount_minor"] - reserved:
                raise PaymentProviderError("refund_provider_balance_exceeded")
            result = dict((await session.execute(insert(rm.fake_refunds).values(id=uuid4(),
                merchant_id=provider.merchant_id, payment_object_id=payment_object_id,
                provider_key=provider_key, request_hash=request_hash, amount_minor=amount_minor,
                currency=currency, state="pending", synthetic=True).returning(rm.fake_refunds))).mappings().one())
        await active_merchant(session, provider.merchant_id)
    return result


async def get_refund(provider, provider_key=None, *, refund_id=None):
    await provider._ready()
    if (provider_key is None) == (refund_id is None):
        raise PaymentProviderError("invalid_refund_object_lookup", 400)
    predicate = (rm.fake_refunds.c.provider_key == validate_provider_key(provider_key)
                 if provider_key is not None else rm.fake_refunds.c.id == financial_uuid(refund_id))
    async with merchant_context(provider.engine, provider.merchant_id) as session:
        await active_merchant(session, provider.merchant_id)
        row = (await session.execute(select(rm.fake_refunds).where(predicate))).mappings().first()
        if not row:
            raise PaymentProviderError("refund_provider_object_not_found", 404)
        return dict(row)


async def confirm_refund(provider, refund_id, *, outcome="succeeded"):
    await provider._ready()
    refund_id = financial_uuid(refund_id)
    if type(outcome) is not str or outcome not in {"succeeded", "failed"}:
        raise PaymentProviderError("invalid_refund_provider_outcome", 400)
    async with merchant_context(provider.engine, provider.merchant_id) as session:
        await active_merchant(session, provider.merchant_id)
        row = (await session.execute(select(rm.fake_refunds).where(rm.fake_refunds.c.id == refund_id))).mappings().first()
        if not row:
            raise PaymentProviderError("refund_provider_object_not_found", 404)
        await _parent_guard(session, provider, row["payment_object_id"])
        row = (await session.execute(select(rm.fake_refunds).where(rm.fake_refunds.c.id == refund_id)
            .with_for_update())).mappings().one()
        if row["state"] != "pending":
            if row["state"] != outcome:
                raise PaymentProviderError("refund_provider_terminal_conflict")
            result = dict(row)
        else:
            now = await session.scalar(select(func.clock_timestamp()))
            result = dict((await session.execute(update(rm.fake_refunds).where(rm.fake_refunds.c.id == refund_id)
                .values(state=outcome, confirmed_at=now).returning(rm.fake_refunds))).mappings().one())
            await _emit(session, provider, result, "refund", outcome, now)
        await active_merchant(session, provider.merchant_id)
    return result


async def open_dispute(provider, payment_object_id, *, amount_minor=None):
    await provider._ready()
    payment_object_id = financial_uuid(payment_object_id)
    if amount_minor is not None and (type(amount_minor) is not int or not 0 < amount_minor <= pm.MAX_AMOUNT_MINOR):
        raise PaymentProviderError("invalid_dispute_amount", 400)
    async with merchant_context(provider.engine, provider.merchant_id) as session:
        parent = await _parent_guard(session, provider, payment_object_id)
        if amount_minor is not None and amount_minor != parent["amount_minor"]:
            raise PaymentProviderError("invalid_dispute_amount", 400)
        existing = (await session.execute(select(rm.fake_disputes).where(
            rm.fake_disputes.c.payment_object_id == payment_object_id))).mappings().first()
        if existing:
            result = dict(existing)
        else:
            now = await session.scalar(select(func.clock_timestamp()))
            result = dict((await session.execute(insert(rm.fake_disputes).values(id=uuid4(),
                merchant_id=provider.merchant_id, payment_object_id=payment_object_id,
                amount_minor=parent["amount_minor"], currency=parent["currency"], status="opened",
                revision=1, occurred_at=now, synthetic=True).returning(rm.fake_disputes))).mappings().one())
            await _emit(session, provider, result, "dispute", "opened", now)
        await active_merchant(session, provider.merchant_id)
    return result


async def get_dispute(provider, dispute_id):
    await provider._ready()
    dispute_id = financial_uuid(dispute_id)
    async with merchant_context(provider.engine, provider.merchant_id) as session:
        await active_merchant(session, provider.merchant_id)
        row = (await session.execute(select(rm.fake_disputes).where(rm.fake_disputes.c.id == dispute_id))).mappings().first()
        if not row:
            raise PaymentProviderError("dispute_provider_object_not_found", 404)
        return dict(row)


async def resolve_dispute(provider, dispute_id, *, outcome):
    await provider._ready()
    dispute_id = financial_uuid(dispute_id)
    if type(outcome) is not str or outcome not in {"won", "lost"}:
        raise PaymentProviderError("invalid_dispute_provider_outcome", 400)
    async with merchant_context(provider.engine, provider.merchant_id) as session:
        await active_merchant(session, provider.merchant_id)
        row = (await session.execute(select(rm.fake_disputes).where(rm.fake_disputes.c.id == dispute_id))).mappings().first()
        if not row:
            raise PaymentProviderError("dispute_provider_object_not_found", 404)
        await _parent_guard(session, provider, row["payment_object_id"])
        row = (await session.execute(select(rm.fake_disputes).where(rm.fake_disputes.c.id == dispute_id)
            .with_for_update())).mappings().one()
        if row["status"] != "opened":
            if row["status"] != outcome:
                raise PaymentProviderError("dispute_provider_terminal_conflict")
            result = dict(row)
        else:
            now = await session.scalar(select(func.clock_timestamp()))
            result = dict((await session.execute(update(rm.fake_disputes).where(rm.fake_disputes.c.id == dispute_id)
                .values(status=outcome, revision=2, occurred_at=now).returning(rm.fake_disputes))).mappings().one())
            await _emit(session, provider, result, "dispute", outcome, now)
        await active_merchant(session, provider.merchant_id)
    return result


async def get_financial_event(provider, event_id):
    from .billing_payment_ingress import parse_payment_event

    await provider._ready()
    event_id = financial_uuid(event_id)
    async with merchant_context(provider.engine, provider.merchant_id) as session:
        await active_merchant(session, provider.merchant_id)
        row = (await session.execute(select(pm.fake_events).where(pm.fake_events.c.id == event_id,
            pm.fake_events.c.type.in_(FINANCIAL_EVENT_TYPES)))).mappings().first()
        if not row:
            raise PaymentProviderError("payment_provider_financial_event_not_found", 404)
        raw = json.dumps(row["body"], sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()
        parsed = parse_payment_event(raw)
        if (parsed.get("schema_version") != "fake-financial-v2" or parsed["event_id"] != row["id"]
                or parsed["object_id"] != row["object_id"] or parsed["merchant_id"] != provider.merchant_id
                or parsed["kind"] + "." + parsed["status"] != row["type"]
                or parsed["occurred_at"] != row["occurred_at"]):
            raise PaymentProviderError("stored_payment_provider_event_invalid", 503)
        return dict(row)
