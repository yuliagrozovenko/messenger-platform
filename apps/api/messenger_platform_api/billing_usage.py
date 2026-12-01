"""Period attribution for durable send reservations and late provider evidence.

All writers hold the account/conversation/IAM locks needed for their operation
before the subscription guard. No function acquires an account or membership.
The current quota is a projection; an old reserve always settles its own period.
"""
from sqlalchemy import func, select, update

from . import billing_models as bm, models as m
from .billing_entitlements import lock_subscription


async def reserve_send(session, subscription, period):
    """Caller holds subscription/current-period locks; rollback undoes both."""
    admitted = (await session.execute(update(m.quotas).where(
        m.quotas.c.tenant_id == subscription["tenant_id"],
        m.quotas.c.current_billing_period_id == period["id"],
        m.quotas.c.reserved + m.quotas.c.committed < func.least(
            m.quotas.c.send_limit, period["send_limit"]))
        .values(reserved=m.quotas.c.reserved + 1)
        .returning(m.quotas.c.tenant_id))).first()
    if admitted is None:
        return False
    # The guard serializes rollover and every reserve/finalization. Check both
    # projection and durable period so a corrupted projection cannot over-admit.
    recorded = (await session.execute(update(bm.periods).where(
        bm.periods.c.tenant_id == subscription["tenant_id"], bm.periods.c.id == period["id"],
        bm.periods.c.reserved + bm.periods.c.committed < bm.periods.c.send_limit)
        .values(reserved=bm.periods.c.reserved + 1).returning(bm.periods.c.id))).first()
    if recorded is None:
        # This indicates drift, rather than an exhausted public quota. The caller
        # must roll back the projection update; never return a false acceptance.
        raise RuntimeError("Billing period projection is inconsistent")
    return True


async def settle_send(session, tenant_id, message_id, *, committed):
    """Move reserved once; late results affect only the immutable ledger period."""
    subscription, _, _ = await lock_subscription(session, tenant_id)
    ledger = (await session.execute(update(m.usage).where(
        m.usage.c.tenant_id == tenant_id, m.usage.c.message_id == message_id,
        m.usage.c.state == "reserved")
        .values(state="committed" if committed else "released")
        .returning(m.usage.c.id, m.usage.c.billing_period_id))).mappings().first()
    if ledger is None:
        return False
    changed = (await session.execute(update(bm.periods).where(
        bm.periods.c.tenant_id == tenant_id, bm.periods.c.id == ledger["billing_period_id"],
        bm.periods.c.reserved > 0)
        .values(reserved=bm.periods.c.reserved - 1,
                committed=bm.periods.c.committed + int(committed))
        .returning(bm.periods.c.id))).first()
    if changed is None:
        raise RuntimeError("Billing reservation is inconsistent")
    if ledger["billing_period_id"] == subscription["current_period_id"]:
        projected = (await session.execute(update(m.quotas).where(
            m.quotas.c.tenant_id == tenant_id,
            m.quotas.c.current_billing_period_id == ledger["billing_period_id"],
            m.quotas.c.reserved > 0)
            .values(reserved=m.quotas.c.reserved - 1,
                    committed=m.quotas.c.committed + int(committed))
            .returning(m.quotas.c.tenant_id))).first()
        if projected is None:
            raise RuntimeError("Billing quota projection is inconsistent")
    return True


async def current_usage(session, tenant_id):
    row = (await session.execute(select(m.quotas, bm.periods.c.kind,
        bm.periods.c.begins_at, bm.periods.c.ends_at)
        .join(bm.periods, (bm.periods.c.id == m.quotas.c.current_billing_period_id)
              & (bm.periods.c.tenant_id == m.quotas.c.tenant_id))
        .where(m.quotas.c.tenant_id == tenant_id))).mappings().one()
    return {"send_limit": row["send_limit"], "reserved": row["reserved"],
        "committed": row["committed"], "synthetic": True,
        "billing_period_id": str(row["current_billing_period_id"]),
        "period": {"kind": row["kind"], "begins_at": row["begins_at"].isoformat(),
                   "ends_at": row["ends_at"].isoformat()}}
