"""Finite synthetic entitlements and allocations under one subscription mutex.

Callers acquire existing workspace/account and IAM locks before this module.
No helper locks an existing account, invitation, or membership after the guard.
The catalog is a demo; an allocation is never evidence of a real payment.
"""
import hashlib
import json
from datetime import timedelta
from uuid import uuid4

from fastapi import HTTPException
from sqlalchemy import and_, func, insert, or_, select, update

from . import billing_models as bm, billing_payment_models as pm, models as m
from . import billing_refund_models as rm


SEAT_ROLES = frozenset({"owner", "admin", "supervisor", "operator"})
RESERVATION_TTL = timedelta(minutes=15)
TRIAL_DURATION = timedelta(days=7)
EXPIRY_BATCH = 1000
EXPIRABLE_STATES = frozenset({"trialing", "active", "past_due", "grace_period"})


def subscription_deadline(subscription, period):
    """Grace may extend access only while period-end cancellation is absent."""
    if subscription["state"] == "grace_period":
        grace_end = subscription["grace_ends_at"]
        if grace_end is None:
            return None
        if not subscription.get("cancel_at_period_end", False):
            return grace_end
        return min(period["ends_at"], grace_end)
    return period["ends_at"]


def subscription_error(subscription, period, now):
    """Current effective policy, including deadlines not yet materialized by jobs."""
    state = subscription["state"]
    if state not in EXPIRABLE_STATES:
        if state in {"suspended", "canceled"} and now >= period["ends_at"]:
            return "subscription_expired"
        return "billing_suspended"
    if now < period["begins_at"]:
        return "billing_suspended"
    deadline = subscription_deadline(subscription, period)
    if deadline is None or now >= deadline:
        return "subscription_expired"
    if state == "past_due":
        return "billing_suspended"
    return None


require_subscription_policy = subscription_error


def require_subscription(subscription, period, now):
    error = subscription_error(subscription, period, now)
    if error:
        raise HTTPException(409, error)


async def init_subscription(session, tenant_id, *, owner_membership_id=None,
                            send_limit=10000, account_slot_limit=2, operator_seat_limit=3,
                            storage_bytes_limit=10 * 1024 * 1024, billing_mode="fake",
                            state="trialing", kind="trial", plan_version_id=None,
                            duration=TRIAL_DURATION, now=None):
    """New workspace only; creates quota projection and optional owner's seat."""
    if (type(send_limit) is not int or not 0 <= send_limit <= 2**31 - 1
            or type(account_slot_limit) is not int or not 1 <= account_slot_limit <= 1000
            or type(operator_seat_limit) is not int or not 1 <= operator_seat_limit <= 1000
            or type(storage_bytes_limit) is not int or not 0 <= storage_bytes_limit <= 2**63 - 1
            or not timedelta(0) < duration <= timedelta(days=366)):
        raise ValueError("Invalid finite synthetic entitlement")
    now = now or await session.scalar(select(func.clock_timestamp()))
    subscription_id, period_id = uuid4(), uuid4()
    plan_version_id = plan_version_id or bm.BASIC_PLAN_ID
    subscription = (await session.execute(insert(bm.subscriptions).values(
        id=subscription_id, tenant_id=tenant_id, plan_version_id=plan_version_id,
        current_period_id=period_id, currency=None, billing_mode=billing_mode,
        state=state, account_slot_limit=account_slot_limit,
        operator_seat_limit=operator_seat_limit, storage_bytes_limit=storage_bytes_limit,
        synthetic=True, created_at=now).returning(bm.subscriptions))).mappings().one()
    period = (await session.execute(insert(bm.periods).values(
        id=period_id, tenant_id=tenant_id, subscription_id=subscription_id, kind=kind,
        begins_at=now, ends_at=now + duration, send_limit=send_limit,
        reserved=0, committed=0, synthetic=True, created_at=now)
        .returning(bm.periods))).mappings().one()
    await session.execute(insert(m.quotas).values(tenant_id=tenant_id, send_limit=send_limit,
        current_billing_period_id=period_id))
    if owner_membership_id is not None:
        await session.execute(insert(bm.seat_allocations).values(id=uuid4(), tenant_id=tenant_id,
            membership_id=owner_membership_id, state="allocated", allocated_at=now,
            synthetic=True, created_at=now))
    return subscription, period


async def init_trial(session, tenant_id, owner_membership_id, *, send_limit=10000):
    return await init_subscription(session, tenant_id,
        owner_membership_id=owner_membership_id, send_limit=send_limit)


async def expire_reservations(session, subscription, now):
    """Bounded cleanup; expired rows do not consume capacity even before cleanup."""
    for table in (bm.account_allocations, bm.seat_allocations):
        identifiers = select(table.c.id).where(table.c.tenant_id == subscription["tenant_id"],
            table.c.state == "reserved", table.c.reservation_expires_at <= now)
        identifiers = identifiers.order_by(table.c.reservation_expires_at, table.c.id).limit(EXPIRY_BATCH)
        await session.execute(update(table).where(table.c.id.in_(identifiers)).values(
            state="released", reservation_expires_at=None, released_at=now))


async def lock_subscription(session, tenant_id, now=None):
    subscription = (await session.execute(select(bm.subscriptions).where(
        bm.subscriptions.c.tenant_id == tenant_id).with_for_update(key_share=True))).mappings().first()
    if subscription is None:
        raise HTTPException(409, "billing_not_initialized")
    period = (await session.execute(select(bm.periods).where(
        bm.periods.c.id == subscription["current_period_id"], bm.periods.c.tenant_id == tenant_id)
        .with_for_update())).mappings().one()
    # Transaction start timestamps are stale after a lock wait; read the DB clock.
    now = now or await session.scalar(select(func.clock_timestamp()))
    if subscription["state"] in EXPIRABLE_STATES and subscription_error(subscription, period, now) == "subscription_expired":
        state = "canceled" if subscription["cancel_at_period_end"] else "suspended"
        subscription = (await session.execute(update(bm.subscriptions).where(
            bm.subscriptions.c.id == subscription["id"]).values(state=state,
                control_version=bm.subscriptions.c.control_version + 1)
            .returning(bm.subscriptions))).mappings().one()
        snapshot = {"subscription_id": str(subscription["id"]), "period_id": str(period["id"]),
            "state": state, "control_version": subscription["control_version"], "synthetic": True}
        request_hash = hashlib.sha256(json.dumps(snapshot, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
        await session.execute(insert(bm.changes).values(id=uuid4(), tenant_id=tenant_id,
            subscription_id=subscription["id"], control_version=subscription["control_version"],
            action="subscription.expired", idempotency_key="period-expired-" + period["id"].hex,
            request_hash=request_hash, response_snapshot=snapshot, occurred_at=now, synthetic=True))
        await session.execute(insert(m.audit).values(id=uuid4(), tenant_id=tenant_id,
            action="subscription.expired", object_id=subscription["id"]))
    await expire_reservations(session, subscription, now)
    return subscription, period, now


def active_allocation(table, now):
    return or_(table.c.state == "allocated", and_(table.c.state == "reserved",
        table.c.reservation_expires_at > now))


async def allocation_count(session, table, subscription, now):
    return await session.scalar(select(func.count()).select_from(table).where(
        table.c.tenant_id == subscription["tenant_id"], active_allocation(table, now)))


async def account_allocation(session, subscription, account_id):
    return (await session.execute(select(bm.account_allocations).where(
        bm.account_allocations.c.tenant_id == subscription["tenant_id"],
        bm.account_allocations.c.account_id == account_id))).mappings().first()


async def reserve_account_slot(session, subscription, account_id, now):
    """Requires active subscription checked by caller and the guard held."""
    row = await account_allocation(session, subscription, account_id)
    if row and (row["state"] == "allocated" or (row["state"] == "reserved"
            and row["reservation_expires_at"] > now)):
        return row
    if await allocation_count(session, bm.account_allocations, subscription, now) >= subscription["account_slot_limit"]:
        raise HTTPException(409, "account_slot_limit")
    values = dict(state="reserved", reserved_at=now, reservation_expires_at=now + RESERVATION_TTL,
        allocated_at=None, released_at=None)
    if row:
        statement = update(bm.account_allocations).where(bm.account_allocations.c.id == row["id"]).values(**values)
    else:
        statement = insert(bm.account_allocations).values(id=uuid4(), tenant_id=subscription["tenant_id"],
            account_id=account_id, synthetic=True, created_at=now, **values)
    return (await session.execute(statement.returning(bm.account_allocations))).mappings().one()


async def activate_account_slot(session, subscription, account_id, now):
    row = await reserve_account_slot(session, subscription, account_id, now)
    if row["state"] == "allocated":
        return row
    return (await session.execute(update(bm.account_allocations).where(
        bm.account_allocations.c.id == row["id"]).values(state="allocated",
            reservation_expires_at=None, allocated_at=now, released_at=None)
        .returning(bm.account_allocations))).mappings().one()


async def release_account_slot(session, subscription, account_id, now):
    await session.execute(update(bm.account_allocations).where(
        bm.account_allocations.c.tenant_id == subscription["tenant_id"],
        bm.account_allocations.c.account_id == account_id, bm.account_allocations.c.state != "released")
        .values(state="released", reservation_expires_at=None, released_at=now))


async def dispatch_error(session, subscription, period, account_id, now):
    error = subscription_error(subscription, period, now)
    if error:
        return error
    row = await account_allocation(session, subscription, account_id)
    if row is None or row["state"] != "allocated":
        return "account_slot_unallocated"
    return None


async def financial_period_error(session, tenant_id, period_id):
    """Financial impairment follows the immutable invoice's funded period.

    Callers hold the subscription guard before deciding to start a send. An old
    period's expiry is irrelevant here: its reservation may settle much later,
    but its confirmed financial block still prevents a new external effect.
    """
    blocked = await session.scalar(select(rm.financial_blocks.c.id).join(pm.invoices,
        and_(pm.invoices.c.tenant_id == rm.financial_blocks.c.tenant_id,
            pm.invoices.c.id == rm.financial_blocks.c.invoice_id)).where(
        rm.financial_blocks.c.tenant_id == tenant_id,
        pm.invoices.c.target_period_id == period_id).limit(1))
    return "billing_financial_block" if blocked is not None else None


async def require_account_allocation(session, subscription, account_id, now, *, period=None):
    if period is None:
        period = (await session.execute(select(bm.periods).where(
            bm.periods.c.id == subscription["current_period_id"]))).mappings().one()
    error = await dispatch_error(session, subscription, period, account_id, now)
    if error:
        raise HTTPException(409, error)


async def release_invitation_seat(session, subscription, invitation_id, now):
    await session.execute(update(bm.seat_allocations).where(
        bm.seat_allocations.c.tenant_id == subscription["tenant_id"],
        bm.seat_allocations.c.invitation_id == invitation_id, bm.seat_allocations.c.state != "released")
        .values(state="released", reservation_expires_at=None, released_at=now))


async def reserve_invitation_seat(session, subscription, invitation_id, role, expires_at, now):
    if role not in SEAT_ROLES:
        return None
    if not now < expires_at <= now + timedelta(days=30):
        raise HTTPException(409, "invitation_invalid")
    if await allocation_count(session, bm.seat_allocations, subscription, now) >= subscription["operator_seat_limit"]:
        raise HTTPException(409, "operator_seat_limit")
    return (await session.execute(insert(bm.seat_allocations).values(id=uuid4(),
        tenant_id=subscription["tenant_id"], invitation_id=invitation_id, state="reserved",
        reserved_at=now, reservation_expires_at=expires_at, synthetic=True, created_at=now)
        .returning(bm.seat_allocations))).mappings().one()


async def reconcile_membership_seat(session, subscription, membership_id, role, revoked, now):
    """The target membership lock is acquired by the caller before the guard."""
    row = (await session.execute(select(bm.seat_allocations).where(
        bm.seat_allocations.c.tenant_id == subscription["tenant_id"],
        bm.seat_allocations.c.membership_id == membership_id,
        bm.seat_allocations.c.state != "released"))).mappings().first()
    counted = role in SEAT_ROLES and not revoked
    if not counted:
        if row:
            await session.execute(update(bm.seat_allocations).where(bm.seat_allocations.c.id == row["id"])
                .values(state="released", reservation_expires_at=None, released_at=now))
        return None
    if row and row["state"] == "allocated":
        return row
    if await allocation_count(session, bm.seat_allocations, subscription, now) >= subscription["operator_seat_limit"]:
        raise HTTPException(409, "operator_seat_limit")
    return (await session.execute(insert(bm.seat_allocations).values(id=uuid4(),
        tenant_id=subscription["tenant_id"], membership_id=membership_id, state="allocated",
        allocated_at=now, synthetic=True, created_at=now).returning(bm.seat_allocations))).mappings().one()


async def accept_invitation_seat(session, subscription, invitation_id, membership_id, role, now):
    """Transfers a still-live reservation; never counts invitation and member twice."""
    row = (await session.execute(select(bm.seat_allocations).where(
        bm.seat_allocations.c.tenant_id == subscription["tenant_id"],
        bm.seat_allocations.c.invitation_id == invitation_id,
        bm.seat_allocations.c.state != "released"))).mappings().first()
    if role not in SEAT_ROLES:
        await release_invitation_seat(session, subscription, invitation_id, now)
        return None
    if row is None or row["state"] != "reserved" or row["reservation_expires_at"] <= now:
        raise HTTPException(409, "invitation_seat_unallocated")
    existing = (await session.execute(select(bm.seat_allocations).where(
        bm.seat_allocations.c.tenant_id == subscription["tenant_id"],
        bm.seat_allocations.c.membership_id == membership_id,
        bm.seat_allocations.c.state != "released"))).mappings().first()
    if existing:
        # Active membership acceptance is rejected before this helper. A stale
        # revoked member allocation is released before the transfer, atomically.
        await session.execute(update(bm.seat_allocations).where(bm.seat_allocations.c.id == existing["id"])
            .values(state="released", reservation_expires_at=None, released_at=now))
    return (await session.execute(update(bm.seat_allocations).where(bm.seat_allocations.c.id == row["id"])
        .values(membership_id=membership_id, invitation_id=None, state="allocated",
            reservation_expires_at=None, allocated_at=now, released_at=None)
        .returning(bm.seat_allocations))).mappings().one()
