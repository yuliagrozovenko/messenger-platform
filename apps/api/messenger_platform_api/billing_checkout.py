"""Cookie owner checkout and immutable synthetic invoice reads.

Issuance commits its actor-bound intent before provider I/O. Return/replay carries
only frozen identifiers; current status comes from an authorized scoped read.
"""
import hashlib
import json
from datetime import timedelta
from typing import Literal
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends, Header, HTTPException, Query, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field, StrictInt
from sqlalchemy import func, insert, select, update

from . import billing_models as bm, billing_payment_models as pm, models as m
from .billing import current_subscription, require_cookie, subscription_view, validate_idempotency_key
from .billing_entitlements import lock_subscription
from .inbox import read_deadlines, revalidate_read


class CheckoutRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    expected_version: StrictInt = Field(ge=1, le=2**63-2)
    price_version_id: UUID
    account_slots: StrictInt = Field(ge=1, le=1000)
    operator_seats: StrictInt = Field(ge=1, le=1000)
    mode: Literal["purchase", "renewal"]


class SimulateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    outcome: Literal["succeeded", "failed"]


class ReconcileRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")


def checkout_hash(body, auth):
    payload = {"action": "billing.checkout", "user_id": str(auth.user_id),
        "membership_id": str(auth.membership_id), "body": body.model_dump(mode="json")}
    return hashlib.sha256(json.dumps(payload, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def invoice_view(row):
    result = {field: str(row[field]) for field in ("id", "subscription_id", "predecessor_period_id",
        "target_period_id", "plan_version_id", "price_version_id")}
    result.update({field: row[field] for field in ("kind", "currency", "precision", "amount_minor", "send_limit", "price_snapshot")})
    result.update(account_slots=row["account_slot_limit"], operator_seats=row["operator_seat_limit"],
        storage_bytes=row["storage_bytes_limit"], synthetic=True)
    result.update({field: row[field].isoformat() for field in
        ("target_begins_at", "target_ends_at", "expires_at", "created_at")})
    return result


async def checkout_view(session, row):
    invoice = (await session.execute(select(pm.invoices).where(pm.invoices.c.id == row["invoice_id"]))).mappings().one()
    paid = await session.scalar(select(pm.facts.c.id).where(pm.facts.c.attempt_id == row["id"]).limit(1))
    return {"id": str(row["id"]), "invoice_id": str(row["invoice_id"]), "state": row["state"],
        "payment_status": "paid" if paid is not None else "unpaid", "provider": "fake", "synthetic": True,
        "provider_object_id": str(row["provider_object_id"]) if row["provider_object_id"] else None,
        "error_code": row["error_code"], "created_at": row["created_at"].isoformat(), "invoice": invoice_view(invoice)}


def payment_service(request):
    service = getattr(request.app.state, "billing_payment_service", None)
    if service is None:
        raise HTTPException(404, "fake_payment_disabled")
    return service


async def scoped_attempt(session, identifier):
    row = (await session.execute(select(pm.attempts).where(pm.attempts.c.id == identifier))).mappings().first()
    if row is None:
        raise HTTPException(404, "not_found")
    return row


async def after_provider_read(auth, request, identifier):
    # Provider I/O followed a committed transaction. Re-establish tenant/IAM and
    # the original session before returning any current financial data.
    from .db import set_tenant
    await set_tenant(auth.session, auth.tenant_id)
    key, member = await revalidate_read(auth, request, action="billing:write")
    await current_subscription(auth.session, auth.tenant_id)
    result = await checkout_view(auth.session, await scoped_attempt(auth.session, identifier))
    await read_deadlines(auth, request, key, member)
    return result


def router(authenticate, *, fake_enabled=False):
    routes = APIRouter()

    @routes.get("/v1/billing/invoices")
    async def invoices(request: Request, limit: int = Query(default=50, ge=1, le=100), auth=Depends(authenticate)):
        require_cookie(auth)
        key, member = await revalidate_read(auth, request, action="billing:read")
        await current_subscription(auth.session, auth.tenant_id)
        rows = (await auth.session.execute(select(pm.invoices).order_by(pm.invoices.c.created_at.desc(), pm.invoices.c.id)
            .limit(limit))).mappings().all()
        result = {"items": [invoice_view(row) for row in rows], "synthetic": True}
        await read_deadlines(auth, request, key, member)
        return result

    @routes.get("/v1/billing/invoices/{identifier}")
    async def invoice(identifier: UUID, request: Request, auth=Depends(authenticate)):
        require_cookie(auth)
        key, member = await revalidate_read(auth, request, action="billing:read")
        await current_subscription(auth.session, auth.tenant_id)
        row = (await auth.session.execute(select(pm.invoices).where(pm.invoices.c.id == identifier))).mappings().first()
        if row is None:
            raise HTTPException(404, "not_found")
        await read_deadlines(auth, request, key, member)
        return invoice_view(row)

    @routes.get("/v1/billing/checkouts")
    async def checkouts(request: Request, limit: int = Query(default=50, ge=1, le=100), auth=Depends(authenticate)):
        require_cookie(auth)
        key, member = await revalidate_read(auth, request, action="billing:read")
        await current_subscription(auth.session, auth.tenant_id)
        rows = (await auth.session.execute(select(pm.attempts).order_by(pm.attempts.c.created_at.desc(), pm.attempts.c.id)
            .limit(limit))).mappings().all()
        result = {"items": [await checkout_view(auth.session, row) for row in rows], "synthetic": True}
        await read_deadlines(auth, request, key, member)
        return result

    @routes.get("/v1/billing/checkouts/{identifier}")
    async def checkout(identifier: UUID, request: Request, auth=Depends(authenticate)):
        require_cookie(auth)
        key, member = await revalidate_read(auth, request, action="billing:read")
        await current_subscription(auth.session, auth.tenant_id)
        result = await checkout_view(auth.session, await scoped_attempt(auth.session, identifier))
        await read_deadlines(auth, request, key, member)
        return result

    if not fake_enabled:
        # Production/default-off apps contain no fake effect routes, including
        # no request body parser or public OpenAPI fake confirmation operation.
        return routes

    @routes.post("/v1/billing/checkouts", status_code=201)
    async def create_checkout(body: CheckoutRequest, request: Request,
            idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"), auth=Depends(authenticate)):
        service = payment_service(request)
        require_cookie(auth)
        validate_idempotency_key(idempotency_key)
        key, member = await revalidate_read(auth, request, action="billing:write")
        sub, period = await current_subscription(auth.session, auth.tenant_id, lock=True)
        await read_deadlines(auth, request, key, member)
        action, digest = "billing.checkout", checkout_hash(body, auth)
        previous = (await auth.session.execute(select(bm.changes).where(bm.changes.c.action == action,
            bm.changes.c.idempotency_key == idempotency_key))).mappings().first()
        if previous is not None:
            if (previous["actor_user_id"] != auth.user_id or previous["actor_membership_id"] != member["id"]
                    or previous["request_hash"] != digest):
                raise HTTPException(409, "idempotency_conflict")
            result = previous["response_snapshot"]
        else:
            sub, period, now = await lock_subscription(auth.session, auth.tenant_id)
            await read_deadlines(auth, request, key, member)
            if sub["control_version"] != body.expected_version:
                view = await subscription_view(auth.session, sub, period, now, owner=True, checkout=True)
                await read_deadlines(auth, request, key, member)
                await auth.session.commit()
                return JSONResponse(status_code=409, content={"error": {"code": "billing_state_conflict",
                    "request_id": getattr(request.state, "request_id", "")}, "subscription": view})
            price = (await auth.session.execute(select(bm.prices).where(
                bm.prices.c.id == body.price_version_id, bm.prices.c.effective_from <= now,
                (bm.prices.c.effective_until.is_(None) | (bm.prices.c.effective_until > now))))).mappings().first()
            if price is None:
                raise HTTPException(422, "billing_price_unavailable")
            plan = (await auth.session.execute(select(bm.plans).where(
                bm.plans.c.id == price["plan_version_id"], bm.plans.c.id != bm.LEGACY_PLAN_ID,
                bm.plans.c.effective_from <= now,
                (bm.plans.c.effective_until.is_(None) | (bm.plans.c.effective_until > now))))).mappings().first()
            if plan is None:
                raise HTTPException(422, "billing_price_unavailable")
            if body.account_slots < plan["included_account_slots"] or body.operator_seats < plan["included_operator_seats"]:
                raise HTTPException(422, "billing_plan_minimum")
            # Catalog/DB waits can cross a finite price or billing boundary.
            sub, period, now = await lock_subscription(auth.session, auth.tenant_id)
            await read_deadlines(auth, request, key, member)
            if sub["control_version"] != body.expected_version:
                view = await subscription_view(auth.session, sub, period, now, owner=True, checkout=True)
                await read_deadlines(auth, request, key, member)
                await auth.session.commit()
                return JSONResponse(status_code=409, content={"error": {"code": "billing_state_conflict",
                    "request_id": getattr(request.state, "request_id", "")}, "subscription": view})
            if any(row["effective_from"] > now or (row["effective_until"] is not None
                    and row["effective_until"] <= now) for row in (price, plan)):
                raise HTTPException(422, "billing_price_unavailable")
            if body.mode == "purchase" and period["kind"] == "subscription" and now < period["ends_at"]:
                raise HTTPException(409, "billing_proration_unsupported")
            if body.mode == "renewal" and (period["kind"] != "subscription" or now >= period["ends_at"]):
                raise HTTPException(409, "billing_renewal_unavailable")
            extra_slots = body.account_slots - plan["included_account_slots"]
            extra_seats = body.operator_seats - plan["included_operator_seats"]
            amount = price["base_amount_minor"] + extra_slots * price["extra_slot_amount_minor"] + extra_seats * price["extra_seat_amount_minor"]
            if not 0 <= amount <= 10**12 or not 0 <= plan["send_limit"] <= 2**31-1:
                raise HTTPException(422, "billing_amount_invalid")
            invoice_id, identifier, target = uuid4(), uuid4(), uuid4()
            begins = now if body.mode == "purchase" else period["ends_at"]
            price_snapshot = {"price_version_id": str(price["id"]), "plan_version_id": str(plan["id"]),
                "base_amount_minor": price["base_amount_minor"], "extra_slot_amount_minor": price["extra_slot_amount_minor"],
                "extra_seat_amount_minor": price["extra_seat_amount_minor"], "extra_slots": extra_slots,
                "extra_seats": extra_seats, "included_account_slots": plan["included_account_slots"],
                "included_operator_seats": plan["included_operator_seats"], "currency": price["currency"], "precision": 2}
            await auth.session.execute(insert(pm.invoices).values(id=invoice_id, tenant_id=auth.tenant_id,
                subscription_id=sub["id"], predecessor_period_id=period["id"], target_period_id=target,
                kind=body.mode, plan_version_id=plan["id"], price_version_id=price["id"], currency=price["currency"],
                precision=2, amount_minor=amount, account_slot_limit=body.account_slots, operator_seat_limit=body.operator_seats,
                send_limit=plan["send_limit"], storage_bytes_limit=plan["storage_bytes_limit"], target_begins_at=begins,
                target_ends_at=begins + timedelta(days=plan["period_days"]), expires_at=now + timedelta(minutes=30),
                actor_user_id=auth.user_id, actor_membership_id=member["id"], actor_session_id=auth.session_id,
                price_snapshot=price_snapshot, synthetic=True, created_at=now))
            await auth.session.execute(insert(pm.attempts).values(id=identifier, tenant_id=auth.tenant_id,
                subscription_id=sub["id"], invoice_id=invoice_id, merchant_id=service.provider.merchant_id,
                provider_key="checkout-" + identifier.hex, state="created", synthetic=True, created_at=now, updated_at=now))
            sub = (await auth.session.execute(update(bm.subscriptions).where(bm.subscriptions.c.id == sub["id"])
                .values(current_intent_id=identifier, cancel_at_period_end=False,
                    control_version=bm.subscriptions.c.control_version + 1).returning(bm.subscriptions))).mappings().one()
            result = {"id": str(identifier), "invoice_id": str(invoice_id), "control_version": sub["control_version"],
                "provider": "fake", "synthetic": True}
            await auth.session.execute(insert(bm.changes).values(id=uuid4(), tenant_id=auth.tenant_id,
                subscription_id=sub["id"], control_version=sub["control_version"], action=action,
                actor_user_id=auth.user_id, actor_membership_id=member["id"], actor_session_id=auth.session_id,
                idempotency_key=idempotency_key, request_hash=digest, response_snapshot=result, occurred_at=now, synthetic=True))
            await auth.session.execute(insert(m.audit).values(id=uuid4(), tenant_id=auth.tenant_id,
                actor_user_id=auth.user_id, action=action, object_id=invoice_id))
        await read_deadlines(auth, request, key, member)
        await auth.session.commit()
        await service.provision(auth.tenant_id, UUID(result["id"]))
        await after_provider_read(auth, request, UUID(result["id"]))
        return result

    @routes.post("/v1/billing/checkouts/{identifier}/simulate")
    async def simulate(identifier: UUID, body: SimulateRequest, request: Request, auth=Depends(authenticate)):
        service = payment_service(request)
        require_cookie(auth)
        key, member = await revalidate_read(auth, request, action="billing:write")
        await current_subscription(auth.session, auth.tenant_id)
        await scoped_attempt(auth.session, identifier)
        await read_deadlines(auth, request, key, member)
        await auth.session.commit()
        await service.provision(auth.tenant_id, identifier)
        # Provisioning can wait. Revalidate the original owner/session/MFA before
        # committing a concrete confirmation command, then release all SQL locks.
        from .db import set_tenant
        await set_tenant(auth.session, auth.tenant_id)
        key, member = await revalidate_read(auth, request, action="billing:write")
        sub, _ = await current_subscription(auth.session, auth.tenant_id, lock=True)
        row = await scoped_attempt(auth.session, identifier)
        if row["provider_object_id"] is None:
            raise HTTPException(503, "payment_provider_unknown")
        action = "billing.fake_confirm"
        command_key = "confirm-" + identifier.hex + "-" + body.outcome
        snapshot = {"attempt_id": str(identifier), "object_id": str(row["provider_object_id"]),
            "outcome": body.outcome, "synthetic": True}
        digest = hashlib.sha256(json.dumps({"user_id": str(auth.user_id), "membership_id": str(member["id"]),
            **snapshot}, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
        previous = (await auth.session.execute(select(bm.changes).where(bm.changes.c.action == action,
            bm.changes.c.idempotency_key == command_key))).mappings().first()
        if previous is not None and previous["request_hash"] != digest:
            raise HTTPException(409, "idempotency_conflict")
        if previous is None:
            await auth.session.execute(insert(bm.changes).values(id=uuid4(), tenant_id=auth.tenant_id,
                subscription_id=sub["id"], control_version=sub["control_version"], action=action,
                actor_user_id=auth.user_id, actor_membership_id=member["id"], actor_session_id=auth.session_id,
                idempotency_key=command_key, request_hash=digest, response_snapshot=snapshot,
                occurred_at=func.clock_timestamp(), synthetic=True))
            await auth.session.execute(insert(m.audit).values(id=uuid4(), tenant_id=auth.tenant_id,
                actor_user_id=auth.user_id, action=action, object_id=identifier))
        await read_deadlines(auth, request, key, member)
        await auth.session.commit()
        from .billing_fake_provider import PaymentProviderError
        try:
            await service.provider.confirm(row["provider_object_id"], outcome=body.outcome)
        except PaymentProviderError as exc:
            raise HTTPException(exc.status_code, exc.code) from None
        await service.process_one(auth.tenant_id)
        return await after_provider_read(auth, request, identifier)

    @routes.post("/v1/billing/checkouts/{identifier}/reconcile")
    async def reconcile(identifier: UUID, body: ReconcileRequest, request: Request,
            idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"), auth=Depends(authenticate)):
        service = payment_service(request)
        require_cookie(auth)
        validate_idempotency_key(idempotency_key)
        key, member = await revalidate_read(auth, request, action="billing:write")
        await current_subscription(auth.session, auth.tenant_id)
        await scoped_attempt(auth.session, identifier)
        await read_deadlines(auth, request, key, member)
        await auth.session.commit()
        await service.reconcile_one(auth.tenant_id, identifier)
        return await after_provider_read(auth, request, identifier)

    return routes
