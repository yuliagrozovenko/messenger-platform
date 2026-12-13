"""Cookie financial reads and durable synthetic refund/dispute commands.

Money, currency, merchant and payment parent come from immutable owned evidence.
Commands commit before provider I/O; frozen issuance is never a financial fact.
"""
import hashlib
import json
from typing import Literal
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends, Header, HTTPException, Query, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field, StrictInt
from sqlalchemy import func, insert, select, update
from sqlalchemy.dialects.postgresql import distinct_on
from sqlalchemy.exc import (DBAPIError, DataError, IntegrityError, InternalError,
    NotSupportedError, ProgrammingError, TimeoutError as DatabasePoolTimeout)

from . import billing_models as bm, billing_payment_models as pm, billing_refund_models as rm, models as m
from .billing import current_subscription, require_cookie, subscription_view, validate_idempotency_key
from .billing_checkout import payment_service, scoped_attempt
from .billing_entitlements import lock_subscription
from .billing_refund_apply import refund_balance
from .db import set_tenant
from .inbox import read_deadlines, revalidate_read


class RefundRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    expected_version: StrictInt = Field(ge=1, le=2**63-2)
    payment_attempt_id: UUID
    amount_minor: StrictInt = Field(ge=1, le=10**12)


class DisputeRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    expected_version: StrictInt = Field(ge=1, le=2**63-2)


class RefundSimulateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    outcome: Literal["succeeded", "failed"]


class DisputeSimulateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    outcome: Literal["won", "lost"]


class ReconcileRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")


def command_hash(action, body, auth):
    payload = {"action": action, "user_id": str(auth.user_id),
               "membership_id": str(auth.membership_id), "body": body}
    return hashlib.sha256(json.dumps(payload, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


async def previous_command(auth, member, action, key, digest):
    previous = (await auth.session.execute(select(bm.changes).where(
        bm.changes.c.action == action, bm.changes.c.idempotency_key == key))).mappings().first()
    if previous is not None and (previous["actor_user_id"] != auth.user_id
            or previous["actor_membership_id"] != member["id"] or previous["request_hash"] != digest):
        raise HTTPException(409, "idempotency_conflict")
    return previous


async def record_command(auth, member, sub, action, key, digest, snapshot, *, identifier=None):
    await auth.session.execute(insert(bm.changes).values(id=identifier or uuid4(), tenant_id=auth.tenant_id,
        subscription_id=sub["id"], control_version=sub["control_version"], action=action,
        actor_user_id=auth.user_id, actor_membership_id=member["id"], actor_session_id=auth.session_id,
        idempotency_key=key, request_hash=digest, response_snapshot=snapshot,
        occurred_at=func.clock_timestamp(), synthetic=True))
    await auth.session.execute(insert(m.audit).values(id=uuid4(), tenant_id=auth.tenant_id,
        actor_user_id=auth.user_id, action=action, object_id=identifier or sub["id"]))
    from .inbox_realtime import append_workspace_policy
    await append_workspace_policy(auth.session, auth.tenant_id)


async def state_conflict(auth, request, key, member, sub, period, now):
    view = await subscription_view(auth.session, sub, period, now, owner=True, checkout=True)
    await read_deadlines(auth, request, key, member)
    await auth.session.commit()
    return JSONResponse(status_code=409, content={"error": {"code": "billing_state_conflict",
        "request_id": getattr(request.state, "request_id", "")}, "subscription": view})


async def scoped_refund(session, identifier):
    row = (await session.execute(select(rm.refund_attempts).where(rm.refund_attempts.c.id == identifier))).mappings().first()
    if row is None:
        raise HTTPException(404, "not_found")
    return row


def refund_view(row):
    return {"id": str(row["id"]), "payment_attempt_id": str(row["payment_attempt_id"]),
        "invoice_id": str(row["invoice_id"]), "state": row["state"], "amount_minor": row["amount_minor"],
        "currency": row["currency"], "provider_refund_id": str(row["provider_refund_id"]) if row["provider_refund_id"] else None,
        "error_code": row["error_code"], "created_at": row["created_at"].isoformat(),
        "updated_at": row["updated_at"].isoformat(), "provider": "fake", "synthetic": True}


def dispute_view(row):
    return {"id": str(row["provider_dispute_id"]), "fact_id": str(row["id"]),
        "payment_attempt_id": str(row["payment_attempt_id"]), "invoice_id": str(row["invoice_id"]),
        "status": row["status"], "revision": row["revision"], "amount_minor": row["amount_minor"],
        "currency": row["currency"], "occurred_at": row["occurred_at"].isoformat(),
        "created_at": row["created_at"].isoformat(), "provider": "fake", "synthetic": True}


def block_view(row):
    return {"id": str(row["id"]), "invoice_id": str(row["invoice_id"]), "kind": row["kind"],
        "refund_fact_id": str(row["refund_fact_id"]) if row["refund_fact_id"] else None,
        "dispute_fact_id": str(row["dispute_fact_id"]) if row["dispute_fact_id"] else None,
        "occurred_at": row["occurred_at"].isoformat(), "synthetic": True}


async def latest_dispute(session, *, payment_id=None, provider_id=None):
    predicate = (rm.dispute_facts.c.payment_attempt_id == payment_id if payment_id is not None
                 else rm.dispute_facts.c.provider_dispute_id == provider_id)
    return (await session.execute(select(rm.dispute_facts).where(predicate)
        .order_by(rm.dispute_facts.c.revision.desc(), rm.dispute_facts.c.id).limit(1))).mappings().first()


async def financial_view(session, identifier):
    payment = await scoped_attempt(session, identifier)
    invoice = (await session.execute(select(pm.invoices).where(pm.invoices.c.id == payment["invoice_id"]))).mappings().one()
    dispute = await latest_dispute(session, payment_id=identifier)
    blocks = (await session.execute(select(rm.financial_blocks).where(
        rm.financial_blocks.c.invoice_id == invoice["id"]).order_by(rm.financial_blocks.c.kind).limit(2))).mappings().all()
    return {"payment_attempt_id": str(identifier), "invoice_id": str(invoice["id"]),
        "currency": invoice["currency"], "balance": await refund_balance(session, identifier),
        "refund_blocked": bool(dispute and dispute["status"] in {"opened", "lost"}),
        "dispute": dispute_view(dispute) if dispute else None,
        "blocks": [block_view(row) for row in blocks], "provider": "fake", "synthetic": True}


async def after_provider_read(auth, request, *, refund_id=None, payment_id=None, dispute_id=None):
    await set_tenant(auth.session, auth.tenant_id)
    key, member = await revalidate_read(auth, request, action="billing:write")
    await current_subscription(auth.session, auth.tenant_id)
    if refund_id is not None:
        result = refund_view(await scoped_refund(auth.session, refund_id))
    elif payment_id is not None:
        result = await financial_view(auth.session, payment_id)
    else:
        row = await latest_dispute(auth.session, provider_id=dispute_id)
        if row is None:
            raise HTTPException(404, "not_found")
        result = dispute_view(row)
    await read_deadlines(auth, request, key, member)
    return result


async def refundable_payment(session, service, identifier):
    payment = await scoped_attempt(session, identifier)
    invoice = (await session.execute(select(pm.invoices).where(pm.invoices.c.id == payment["invoice_id"]))).mappings().one()
    paid = (await session.execute(select(pm.facts).where(pm.facts.c.attempt_id == identifier,
        pm.facts.c.kind == "paid"))).mappings().first()
    if paid is None or paid["amount_minor"] <= 0:
        raise HTTPException(409, "refund_payment_unpaid")
    if payment["provider_object_id"] is None or payment["merchant_id"] != service.provider.merchant_id:
        raise HTTPException(409, "refund_provider_unavailable")
    if (paid["provider_object_id"] != payment["provider_object_id"] or paid["amount_minor"] != invoice["amount_minor"]
            or paid["currency"] != invoice["currency"]):
        raise RuntimeError("billing_payment_invariant_failure")
    return payment, invoice


async def provider_effect(operation, unknown_code):
    """Committed commands survive uncertainty; schema failures remain explicit."""
    invariant_failure = False
    try:
        return await operation
    except (DataError, IntegrityError, InternalError, NotSupportedError, ProgrammingError):
        invariant_failure = True
    except (DBAPIError, DatabasePoolTimeout, TimeoutError, OSError):
        raise HTTPException(503, unknown_code) from None
    if invariant_failure:
        raise RuntimeError("billing_payment_invariant_failure") from None


def router(authenticate, *, fake_enabled=False):
    routes = APIRouter()

    @routes.get("/v1/billing/refunds")
    async def refunds(request: Request, limit: int = Query(default=50, ge=1, le=100),
            payment_attempt_id: UUID | None = Query(default=None), auth=Depends(authenticate)):
        require_cookie(auth)
        key, member = await revalidate_read(auth, request, action="billing:read")
        await current_subscription(auth.session, auth.tenant_id)
        query = select(rm.refund_attempts)
        if payment_attempt_id is not None:
            await scoped_attempt(auth.session, payment_attempt_id)
            query = query.where(rm.refund_attempts.c.payment_attempt_id == payment_attempt_id)
        rows = (await auth.session.execute(query.order_by(rm.refund_attempts.c.created_at.desc(), rm.refund_attempts.c.id)
            .limit(limit))).mappings().all()
        await read_deadlines(auth, request, key, member)
        return {"items": [refund_view(row) for row in rows], "synthetic": True}

    @routes.get("/v1/billing/refunds/{identifier}")
    async def refund(identifier: UUID, request: Request, auth=Depends(authenticate)):
        require_cookie(auth)
        key, member = await revalidate_read(auth, request, action="billing:read")
        await current_subscription(auth.session, auth.tenant_id)
        result = refund_view(await scoped_refund(auth.session, identifier))
        await read_deadlines(auth, request, key, member)
        return result

    @routes.get("/v1/billing/disputes")
    async def disputes(request: Request, limit: int = Query(default=50, ge=1, le=100), auth=Depends(authenticate)):
        require_cookie(auth)
        key, member = await revalidate_read(auth, request, action="billing:read")
        await current_subscription(auth.session, auth.tenant_id)
        latest = select(rm.dispute_facts).ext(distinct_on(rm.dispute_facts.c.provider_dispute_id)).order_by(
            rm.dispute_facts.c.provider_dispute_id, rm.dispute_facts.c.revision.desc()).subquery()
        rows = (await auth.session.execute(select(latest).order_by(latest.c.occurred_at.desc(), latest.c.id)
            .limit(limit))).mappings().all()
        await read_deadlines(auth, request, key, member)
        return {"items": [dispute_view(row) for row in rows], "synthetic": True}

    @routes.get("/v1/billing/disputes/{identifier}")
    async def dispute(identifier: UUID, request: Request, auth=Depends(authenticate)):
        require_cookie(auth)
        key, member = await revalidate_read(auth, request, action="billing:read")
        await current_subscription(auth.session, auth.tenant_id)
        row = await latest_dispute(auth.session, provider_id=identifier)
        if row is None:
            raise HTTPException(404, "not_found")
        await read_deadlines(auth, request, key, member)
        return dispute_view(row)

    @routes.get("/v1/billing/financial-blocks")
    async def financial_blocks(request: Request, limit: int = Query(default=50, ge=1, le=100), auth=Depends(authenticate)):
        require_cookie(auth)
        key, member = await revalidate_read(auth, request, action="billing:read")
        await current_subscription(auth.session, auth.tenant_id)
        rows = (await auth.session.execute(select(rm.financial_blocks).order_by(
            rm.financial_blocks.c.occurred_at.desc(), rm.financial_blocks.c.id).limit(limit))).mappings().all()
        await read_deadlines(auth, request, key, member)
        return {"items": [block_view(row) for row in rows], "synthetic": True}

    @routes.get("/v1/billing/checkouts/{identifier}/financial")
    async def payment_financial(identifier: UUID, request: Request, auth=Depends(authenticate)):
        require_cookie(auth)
        key, member = await revalidate_read(auth, request, action="billing:read")
        await current_subscription(auth.session, auth.tenant_id)
        result = await financial_view(auth.session, identifier)
        await read_deadlines(auth, request, key, member)
        return result

    if not fake_enabled:
        return routes

    @routes.post("/v1/billing/refunds", status_code=201)
    async def issue_refund(body: RefundRequest, request: Request,
            idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"), auth=Depends(authenticate)):
        service = payment_service(request)
        require_cookie(auth)
        validate_idempotency_key(idempotency_key)
        key, member = await revalidate_read(auth, request, action="billing:write")
        sub, period = await current_subscription(auth.session, auth.tenant_id, lock=True)
        await read_deadlines(auth, request, key, member)
        action, digest = "billing.refund", command_hash("billing.refund", body.model_dump(mode="json"), auth)
        previous = await previous_command(auth, member, action, idempotency_key, digest)
        if previous is not None:
            result = previous["response_snapshot"]
        else:
            sub, period, now = await lock_subscription(auth.session, auth.tenant_id)
            await read_deadlines(auth, request, key, member)
            if sub["control_version"] != body.expected_version:
                return await state_conflict(auth, request, key, member, sub, period, now)
            payment, invoice = await refundable_payment(auth.session, service, body.payment_attempt_id)
            dispute = await latest_dispute(auth.session, payment_id=payment["id"])
            if dispute and dispute["status"] in {"opened", "lost"}:
                raise HTTPException(409, "refund_dispute_blocked")
            balance = await refund_balance(auth.session, payment["id"])
            if body.amount_minor > balance["available_minor"]:
                raise HTTPException(409, "refund_balance_exceeded")
            identifier = uuid4()
            await auth.session.execute(insert(rm.refund_attempts).values(id=identifier, tenant_id=auth.tenant_id,
                subscription_id=sub["id"], payment_attempt_id=payment["id"], invoice_id=invoice["id"],
                merchant_id=payment["merchant_id"], provider_key="refund-" + identifier.hex,
                amount_minor=body.amount_minor, currency=invoice["currency"], state="created",
                actor_user_id=auth.user_id, actor_membership_id=member["id"], actor_session_id=auth.session_id,
                created_at=now, updated_at=now, synthetic=True))
            sub = (await auth.session.execute(update(bm.subscriptions).where(bm.subscriptions.c.id == sub["id"])
                .values(control_version=bm.subscriptions.c.control_version + 1).returning(bm.subscriptions))).mappings().one()
            result = {"id": str(identifier), "payment_attempt_id": str(payment["id"]), "invoice_id": str(invoice["id"]),
                "control_version": sub["control_version"], "provider": "fake", "synthetic": True}
            await record_command(auth, member, sub, action, idempotency_key, digest, result, identifier=identifier)
        await read_deadlines(auth, request, key, member)
        await auth.session.commit()
        await service.provision_refund(auth.tenant_id, UUID(result["id"]))
        await after_provider_read(auth, request, refund_id=UUID(result["id"]))
        return result

    @routes.post("/v1/billing/refunds/{identifier}/simulate")
    async def simulate_refund(identifier: UUID, body: RefundSimulateRequest, request: Request, auth=Depends(authenticate)):
        service = payment_service(request)
        require_cookie(auth)
        key, member = await revalidate_read(auth, request, action="billing:write")
        await current_subscription(auth.session, auth.tenant_id)
        await scoped_refund(auth.session, identifier)
        await read_deadlines(auth, request, key, member)
        await auth.session.commit()
        await service.provision_refund(auth.tenant_id, identifier)
        await set_tenant(auth.session, auth.tenant_id)
        key, member = await revalidate_read(auth, request, action="billing:write")
        sub, _ = await current_subscription(auth.session, auth.tenant_id, lock=True)
        row = await scoped_refund(auth.session, identifier)
        if row["provider_refund_id"] is None:
            raise HTTPException(503, "refund_provider_unknown")
        action, command_key = "billing.fake_refund_confirm", "refund-confirm-" + identifier.hex + "-" + body.outcome
        snapshot = {"refund_attempt_id": str(identifier), "provider_refund_id": str(row["provider_refund_id"]),
                    "outcome": body.outcome, "synthetic": True}
        digest = command_hash(action, snapshot, auth)
        previous = await previous_command(auth, member, action, command_key, digest)
        if previous is None:
            await record_command(auth, member, sub, action, command_key, digest, snapshot)
        await read_deadlines(auth, request, key, member)
        await auth.session.commit()
        from .billing_fake_provider import PaymentProviderError
        try:
            await provider_effect(service.provider.confirm_refund(row["provider_refund_id"], outcome=body.outcome),
                "refund_provider_unknown")
        except PaymentProviderError as exc:
            await after_provider_read(auth, request, refund_id=identifier)
            raise HTTPException(exc.status_code, exc.code) from None
        except HTTPException:
            await after_provider_read(auth, request, refund_id=identifier)
            raise
        await service.process_one(auth.tenant_id)
        return await after_provider_read(auth, request, refund_id=identifier)

    @routes.post("/v1/billing/refunds/{identifier}/reconcile")
    async def reconcile_refund(identifier: UUID, body: ReconcileRequest, request: Request,
            idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"), auth=Depends(authenticate)):
        service = payment_service(request)
        require_cookie(auth)
        validate_idempotency_key(idempotency_key)
        key, member = await revalidate_read(auth, request, action="billing:write")
        sub, _ = await current_subscription(auth.session, auth.tenant_id, lock=True)
        await scoped_refund(auth.session, identifier)
        action, snapshot = "billing.refund_reconcile", {"refund_attempt_id": str(identifier), "synthetic": True}
        digest = command_hash(action, snapshot, auth)
        if await previous_command(auth, member, action, idempotency_key, digest) is None:
            await record_command(auth, member, sub, action, idempotency_key, digest, snapshot)
        await read_deadlines(auth, request, key, member)
        await auth.session.commit()
        await service.reconcile_refund(auth.tenant_id, identifier)
        return await after_provider_read(auth, request, refund_id=identifier)

    @routes.post("/v1/billing/checkouts/{identifier}/dispute", status_code=201)
    async def open_dispute(identifier: UUID, body: DisputeRequest, request: Request,
            idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"), auth=Depends(authenticate)):
        service = payment_service(request)
        require_cookie(auth)
        validate_idempotency_key(idempotency_key)
        key, member = await revalidate_read(auth, request, action="billing:write")
        sub, period = await current_subscription(auth.session, auth.tenant_id, lock=True)
        await read_deadlines(auth, request, key, member)
        action = "billing.fake_dispute_open"
        digest = command_hash(action, {"payment_attempt_id": str(identifier), **body.model_dump(mode="json")}, auth)
        previous = await previous_command(auth, member, action, idempotency_key, digest)
        if previous is not None:
            snapshot = previous["response_snapshot"]
        else:
            sub, period, now = await lock_subscription(auth.session, auth.tenant_id)
            await read_deadlines(auth, request, key, member)
            if sub["control_version"] != body.expected_version:
                return await state_conflict(auth, request, key, member, sub, period, now)
            payment, invoice = await refundable_payment(auth.session, service, identifier)
            issued = await auth.session.scalar(select(bm.changes.c.id).where(bm.changes.c.action == action,
                bm.changes.c.response_snapshot["payment_attempt_id"].astext == str(identifier)).limit(1))
            if issued is not None or await latest_dispute(auth.session, payment_id=identifier) is not None:
                raise HTTPException(409, "dispute_already_exists")
            sub = (await auth.session.execute(update(bm.subscriptions).where(bm.subscriptions.c.id == sub["id"])
                .values(control_version=bm.subscriptions.c.control_version + 1).returning(bm.subscriptions))).mappings().one()
            command_id = uuid4()
            snapshot = {"command_id": str(command_id), "payment_attempt_id": str(identifier),
                "invoice_id": str(invoice["id"]), "control_version": sub["control_version"],
                "provider": "fake", "synthetic": True, "provider_object_id": str(payment["provider_object_id"]), "outcome": None}
            await record_command(auth, member, sub, action, idempotency_key, digest, snapshot, identifier=command_id)
        await read_deadlines(auth, request, key, member)
        await auth.session.commit()
        from .billing_fake_provider import PaymentProviderError
        try:
            await provider_effect(service.provider.open_dispute(UUID(snapshot["provider_object_id"])),
                "dispute_provider_unknown")
        except PaymentProviderError as exc:
            await after_provider_read(auth, request, payment_id=identifier)
            raise HTTPException(exc.status_code, exc.code) from None
        except HTTPException:
            await after_provider_read(auth, request, payment_id=identifier)
            raise
        await service.process_one(auth.tenant_id)
        await after_provider_read(auth, request, payment_id=identifier)
        return {field: snapshot[field] for field in
            ("command_id", "payment_attempt_id", "invoice_id", "control_version", "provider", "synthetic")}

    @routes.post("/v1/billing/disputes/{identifier}/simulate")
    async def simulate_dispute(identifier: UUID, body: DisputeSimulateRequest, request: Request, auth=Depends(authenticate)):
        service = payment_service(request)
        require_cookie(auth)
        key, member = await revalidate_read(auth, request, action="billing:write")
        sub, _ = await current_subscription(auth.session, auth.tenant_id, lock=True)
        row = await latest_dispute(auth.session, provider_id=identifier)
        if row is None or row["merchant_id"] != service.provider.merchant_id:
            raise HTTPException(404, "not_found")
        action, command_key = "billing.fake_dispute_resolve", "dispute-resolve-" + identifier.hex + "-" + body.outcome
        snapshot = {"provider_dispute_id": str(identifier), "payment_attempt_id": str(row["payment_attempt_id"]),
                    "outcome": body.outcome, "synthetic": True}
        digest = command_hash(action, snapshot, auth)
        if await previous_command(auth, member, action, command_key, digest) is None:
            await record_command(auth, member, sub, action, command_key, digest, snapshot)
        await read_deadlines(auth, request, key, member)
        await auth.session.commit()
        from .billing_fake_provider import PaymentProviderError
        try:
            await provider_effect(service.provider.resolve_dispute(identifier, outcome=body.outcome),
                "dispute_provider_unknown")
        except PaymentProviderError as exc:
            await after_provider_read(auth, request, dispute_id=identifier)
            raise HTTPException(exc.status_code, exc.code) from None
        except HTTPException:
            await after_provider_read(auth, request, dispute_id=identifier)
            raise
        await service.process_one(auth.tenant_id)
        return await after_provider_read(auth, request, dispute_id=identifier)

    return routes
