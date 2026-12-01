"""Cookie-only synthetic subscription reads and durable owner cancellation.

Catalog amounts are local fixtures. No payment provider is enabled by these
routes, and a migrated workspace is never represented as having paid.
"""
import hashlib
import json
from uuid import uuid4

from fastapi import APIRouter, Depends, Header, HTTPException, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field, StrictInt
from sqlalchemy import func, insert, select, update

from . import billing_models as bm, models as m
from .billing_entitlements import active_allocation, lock_subscription, subscription_error
from .inbox import read_deadlines, revalidate_read


class CancelRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    expected_version: StrictInt = Field(ge=1, le=2**63-2)


def require_cookie(auth):
    if auth.key_id is not None or auth.user_id is None or auth.session_id is None:
        raise HTTPException(403, "user_session_required")


def validate_idempotency_key(value):
    if (not value or len(value) > 128 or not value.isascii()
            or any(not 33 <= ord(character) <= 126 for character in value)):
        raise HTTPException(400, "idempotency_key_required")


def cancellation_hash(body, auth):
    # A new valid session of the same actor can recover a lost response. The
    # original session remains immutable evidence in the journal.
    payload = {"action": "subscription.cancel_at_period_end", "user_id": str(auth.user_id),
        "membership_id": str(auth.membership_id), "body": body.model_dump(mode="json")}
    return hashlib.sha256(json.dumps(payload, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


async def subscription_view(session, subscription, period, now, *, owner=False, checkout=False):
    allocations = {}
    for label, table, limit in (("accounts", bm.account_allocations, subscription["account_slot_limit"]),
                                ("seats", bm.seat_allocations, subscription["operator_seat_limit"])):
        rows = (await session.execute(select(table.c.state, func.count().label("count"))
            .where(table.c.tenant_id == subscription["tenant_id"], active_allocation(table, now))
            .group_by(table.c.state))).mappings().all()
        counts = {row["state"]: row["count"] for row in rows}
        reserved, allocated = counts.get("reserved", 0), counts.get("allocated", 0)
        allocations[label] = {"reserved": reserved, "allocated": allocated,
            "available": max(0, limit - reserved - allocated)}
    state = subscription["state"]
    if subscription_error(subscription, period, now) == "subscription_expired":
        state = "canceled" if subscription["cancel_at_period_end"] else "suspended"
    return {"id": str(subscription["id"]), "state": state,
        "plan_version_id": str(subscription["plan_version_id"]),
        "billing_mode": subscription["billing_mode"], "synthetic": True,
        "control_version": subscription["control_version"],
        "cancel_at_period_end": subscription["cancel_at_period_end"],
        "current_period": {"id": str(period["id"]), "kind": period["kind"],
            "begins_at": period["begins_at"].isoformat(), "ends_at": period["ends_at"].isoformat(),
            "send_limit": period["send_limit"], "reserved": period["reserved"], "committed": period["committed"]},
        "entitlements": {"account_slots": subscription["account_slot_limit"],
            "operator_seats": subscription["operator_seat_limit"],
            "storage_bytes": subscription["storage_bytes_limit"]}, "allocations": allocations,
        "allowed_actions": (["cancel_at_period_end"] if owner and not subscription["cancel_at_period_end"]
            and state in {"trialing", "active", "past_due", "grace_period"} else [])
            + (["checkout"] if owner and checkout else [])}


async def current_subscription(session, tenant_id, *, lock=False):
    query = select(bm.subscriptions).where(bm.subscriptions.c.tenant_id == tenant_id)
    # Every billing writer takes this guard. SHARE gives a consistent period and
    # allocation view while allowing parallel financial reads.
    query = query.with_for_update(key_share=True) if lock else query.with_for_update(read=True)
    subscription = (await session.execute(query)).mappings().first()
    if subscription is None:
        raise HTTPException(409, "billing_not_initialized")
    period = (await session.execute(select(bm.periods).where(
        bm.periods.c.tenant_id == tenant_id, bm.periods.c.id == subscription["current_period_id"]))).mappings().one()
    return subscription, period


def router(authenticate):
    routes = APIRouter()

    @routes.get("/v1/billing/catalog")
    async def catalog(request: Request, auth=Depends(authenticate)):
        require_cookie(auth)
        key, member = await revalidate_read(auth, request, action="billing:read")
        now = await auth.session.scalar(select(func.clock_timestamp()))
        plans = (await auth.session.execute(select(bm.plans).where(
            bm.plans.c.id != bm.LEGACY_PLAN_ID, bm.plans.c.effective_from <= now,
            (bm.plans.c.effective_until.is_(None) | (bm.plans.c.effective_until > now)))
            .order_by(bm.plans.c.code, bm.plans.c.version))).mappings().all()
        prices = (await auth.session.execute(select(bm.prices).where(
            bm.prices.c.plan_version_id.in_([plan["id"] for plan in plans]),
            bm.prices.c.effective_from <= now,
            (bm.prices.c.effective_until.is_(None) | (bm.prices.c.effective_until > now)))
            .order_by(bm.prices.c.currency))).mappings().all()
        items = []
        for plan in plans:
            item = {name: plan[name] for name in ("code", "version", "name", "trial_days", "period_days",
                "included_account_slots", "included_operator_seats", "send_limit", "storage_bytes_limit")}
            item.update(id=str(plan["id"]), synthetic=True, prices=[{
                **{name: price[name] for name in ("currency", "precision", "base_amount_minor",
                    "extra_slot_amount_minor", "extra_seat_amount_minor")},
                "price_version_id": str(price["id"]),
                "effective_from": price["effective_from"].isoformat()}
                for price in prices if price["plan_version_id"] == plan["id"]])
            items.append(item)
        await read_deadlines(auth, request, key, member)
        return {"items": items, "billing_mode": "fake", "payment_available":
            getattr(request.app.state, "billing_payment_service", None) is not None}

    @routes.get("/v1/billing/subscription")
    async def subscription(request: Request, auth=Depends(authenticate)):
        require_cookie(auth)
        key, member = await revalidate_read(auth, request, action="billing:read")
        sub, period = await current_subscription(auth.session, auth.tenant_id)
        now = await auth.session.scalar(select(func.clock_timestamp()))
        result = await subscription_view(auth.session, sub, period, now, owner=member["role"] == "owner",
            checkout=getattr(request.app.state, "billing_payment_service", None) is not None)
        await read_deadlines(auth, request, key, member)
        return result

    @routes.post("/v1/billing/subscription/cancel")
    async def cancel(body: CancelRequest, request: Request,
                     idempotency_key: str = Header(alias="Idempotency-Key"), auth=Depends(authenticate)):
        require_cookie(auth)
        validate_idempotency_key(idempotency_key)
        key, member = await revalidate_read(auth, request, action="billing:write")
        sub, period = await current_subscription(auth.session, auth.tenant_id, lock=True)
        await read_deadlines(auth, request, key, member)
        action = "subscription.cancel_at_period_end"
        request_hash = cancellation_hash(body, auth)
        previous = (await auth.session.execute(select(bm.changes).where(
            bm.changes.c.tenant_id == auth.tenant_id, bm.changes.c.action == action,
            bm.changes.c.idempotency_key == idempotency_key))).mappings().first()
        if previous is not None:
            if (previous["actor_user_id"] != auth.user_id or previous["actor_membership_id"] != member["id"]
                    or previous["request_hash"] != request_hash):
                raise HTTPException(409, "idempotency_conflict")
            await read_deadlines(auth, request, key, member)
            return previous["response_snapshot"]
        sub, period, now = await lock_subscription(auth.session, auth.tenant_id)
        await read_deadlines(auth, request, key, member)
        if sub["control_version"] != body.expected_version:
            current = await subscription_view(auth.session, sub, period, now, owner=True,
                checkout=getattr(request.app.state, "billing_payment_service", None) is not None)
            await read_deadlines(auth, request, key, member)
            # The guard may have materialized expiry. A conflict must describe
            # committed state, including its version, rather than a rolled-back
            # system transition.
            await auth.session.commit()
            return JSONResponse(status_code=409, content={"error": {"code": "billing_state_conflict",
                "request_id": getattr(request.state, "request_id", "")}, "subscription": current})
        if sub["state"] not in {"trialing", "active", "past_due", "grace_period"}:
            raise HTTPException(409, "billing_suspended")
        if not sub["cancel_at_period_end"]:
            sub = (await auth.session.execute(update(bm.subscriptions).where(
                bm.subscriptions.c.id == sub["id"]).values(cancel_at_period_end=True,
                    control_version=bm.subscriptions.c.control_version + 1)
                .returning(bm.subscriptions))).mappings().one()
        now = await auth.session.scalar(select(func.clock_timestamp()))
        result = await subscription_view(auth.session, sub, period, now, owner=True,
            checkout=getattr(request.app.state, "billing_payment_service", None) is not None)
        await auth.session.execute(insert(bm.changes).values(id=uuid4(), tenant_id=auth.tenant_id,
            subscription_id=sub["id"], control_version=sub["control_version"], actor_user_id=auth.user_id,
            actor_membership_id=member["id"], actor_session_id=auth.session_id, action=action,
            idempotency_key=idempotency_key, request_hash=request_hash, response_snapshot=result,
            occurred_at=now, synthetic=True))
        await auth.session.execute(insert(m.audit).values(id=uuid4(), tenant_id=auth.tenant_id,
            actor_user_id=auth.user_id, action=action, object_id=sub["id"]))
        from .inbox_realtime import append_workspace_policy
        await append_workspace_policy(auth.session, auth.tenant_id)
        await read_deadlines(auth, request, key, member)
        await auth.session.commit()
        return result

    return routes
