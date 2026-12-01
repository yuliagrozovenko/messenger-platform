"""Period attribution, live guard waits and durable synthetic dispatch effects."""
import asyncio
from datetime import timedelta
from uuid import UUID, uuid4

import httpx
import pytest
from sqlalchemy import func, insert, select, text, update

from messenger_platform_api import billing_models as bm, models as m
from messenger_platform_api.billing_entitlements import lock_subscription
from messenger_platform_api.connector_ingress import create_connector_app
from messenger_platform_api.db import tenant_session
from messenger_platform_jobs.worker import Worker
from test_billing_allocations import observe_guard
from test_max_dispatch import adapter, receipt, seed
from test_postgres import db_case as _database_fixture
from test_provider_inbox import grant_for, headers as ingress_headers, status_body
from test_send_authorization_races import drain, sender, wait_for_owned_lock

db_case = _database_fixture


async def next_period(case, tenant, *, state="active", send_limit=7):
    """Explicit fixture rollover; payment-driven renewal is a separate vertical."""
    async with tenant_session(case.engine, tenant) as session:
        sub, previous, now = await lock_subscription(session, tenant)
        identifier = uuid4()
        await session.execute(insert(bm.periods).values(id=identifier, tenant_id=tenant,
            subscription_id=sub["id"], kind="subscription", begins_at=now,
            ends_at=now + timedelta(days=30), send_limit=send_limit, synthetic=True))
        await session.execute(update(bm.subscriptions).where(bm.subscriptions.c.id == sub["id"])
            .values(current_period_id=identifier, state=state, control_version=sub["control_version"] + 1))
        await session.execute(update(m.quotas).where(m.quotas.c.tenant_id == tenant)
            .values(current_billing_period_id=identifier, send_limit=send_limit, reserved=0, committed=0))
        return previous["id"], identifier


async def usage_rows(case, tenant):
    async with tenant_session(case.engine, tenant) as session:
        periods = {row["id"]: dict(row) for row in (await session.execute(select(bm.periods))).mappings()}
        quota = dict((await session.execute(select(m.quotas))).mappings().one())
        return periods, quota


async def test_queued_old_reservation_settles_old_period_after_rollover_once(db_case):
    case, tenant = db_case, UUID(db_case.a["tenant_id"])
    accepted = await case.client.post("/v1/messages", headers=case.headers(), json=case.body())
    assert accepted.status_code == 202
    old, current = await next_period(case, tenant)
    worker = Worker(case.engine, case.settings)
    assert await worker.process_one(tenant)
    assert not await worker.process_one(tenant)
    periods, quota = await usage_rows(case, tenant)
    assert (periods[old]["reserved"], periods[old]["committed"]) == (0, 1)
    assert (periods[current]["reserved"], periods[current]["committed"]) == (0, 0)
    assert (quota["reserved"], quota["committed"], quota["current_billing_period_id"]) == (0, 0, current)
    async with tenant_session(case.engine, tenant) as session:
        ledger = (await session.execute(select(m.usage))).mappings().one()
        assert ledger["billing_period_id"] == old and ledger["state"] == "committed"
    usage = (await case.client.get("/v1/usage", headers=case.headers())).json()
    assert usage["billing_period_id"] == str(current) and usage["reserved"] == usage["committed"] == 0


async def test_unknown_keeps_old_reserve_until_deduplicated_late_receipt_after_rollover(db_case):
    case, tenant = db_case, UUID(db_case.a["tenant_id"])
    response = await case.client.post("/v1/messages", headers=case.headers(), json=case.body())
    accepted = response.json()
    assert response.status_code == 202
    message_id = UUID(accepted["message_id"])
    worker = Worker(case.engine, case.settings)
    claimed = await worker.claim_one(tenant)
    assert not claimed["completed"]
    async with tenant_session(case.engine, tenant) as session:
        await worker.finish(session, claimed["message"], "outcome_unknown", error_code="worker_lost_after_claim")
    old, current = await next_period(case, tenant, state="suspended")
    periods, quota = await usage_rows(case, tenant)
    assert periods[old]["reserved"] == 1 and quota["reserved"] == 0
    grant = await grant_for(case)
    app = create_connector_app(case.settings, case.engine)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://internal.local") as client:
        body = status_body(accepted, event_id="late-old-period-receipt", status="provider_accepted")
        results = await asyncio.gather(*(client.post("/internal/v1/provider-events",
            headers=ingress_headers(grant), json=body) for _ in range(4)))
        assert all(result.status_code == 202 for result in results)
        assert len({result.json()["receipt_id"] for result in results}) == 1
    periods, quota = await usage_rows(case, tenant)
    assert (periods[old]["reserved"], periods[old]["committed"]) == (0, 1)
    assert (periods[current]["reserved"], periods[current]["committed"]) == (0, 0)
    assert quota["reserved"] == quota["committed"] == 0
    async with tenant_session(case.engine, tenant) as session:
        assert await session.scalar(select(m.usage.c.state).where(m.usage.c.message_id == message_id)) == "committed"
        assert await session.scalar(select(bm.subscriptions.c.state)) == "suspended"
    # Fresh admission is blocked, but the previously accepted request is durable.
    replay = await case.client.post("/v1/messages", headers=case.headers(), json=case.body())
    assert replay.status_code == 202 and replay.json()["message_id"] == accepted["message_id"]
    assert replay.json()["status"] == "provider_accepted"
    denied = await case.client.post("/v1/messages", headers=case.headers(idem="after-suspended"), json=case.body())
    assert denied.status_code == 409 and denied.json()["error"]["code"] == "billing_suspended"


@pytest.mark.parametrize("transition", ["suspend", "rollover"])
async def test_started_max_result_is_retained_across_subscription_change(db_case, transition):
    case = db_case
    tenant, message_id, _ = await seed(case)
    entered, resume, calls = asyncio.Event(), asyncio.Event(), []

    async def handle(request):
        calls.append(request)
        entered.set()
        await resume.wait()
        return receipt(request)

    worker = Worker(case.engine, case.settings, max_adapter=adapter(handle))
    task = asyncio.create_task(worker.process_one(tenant))
    try:
        await asyncio.wait_for(entered.wait(), 5)
        if transition == "rollover":
            old, current = await next_period(case, tenant)
        else:
            async with tenant_session(case.engine, tenant) as session:
                sub, period, _ = await lock_subscription(session, tenant)
                old = current = period["id"]
                await session.execute(update(bm.subscriptions).where(bm.subscriptions.c.id == sub["id"])
                    .values(state="suspended", control_version=sub["control_version"] + 1))
        resume.set()
        assert await asyncio.wait_for(task, 5)
    finally:
        resume.set()
        await drain(task)
    assert len(calls) == 1 and not await worker.process_one(tenant)
    periods, quota = await usage_rows(case, tenant)
    assert (periods[old]["reserved"], periods[old]["committed"]) == (0, 1)
    assert quota["reserved"] == 0 and quota["committed"] == int(old == current)
    async with tenant_session(case.engine, tenant) as session:
        assert await session.scalar(select(m.messages.c.status).where(m.messages.c.id == message_id)) == "provider_accepted"


async def test_prepared_max_suspension_prevents_http_and_releases_original_reserve(db_case):
    case = db_case
    tenant, message_id, _ = await seed(case)
    calls = []
    dispatcher = Worker(case.engine, case.settings,
        max_adapter=adapter(lambda request: calls.append(request) or receipt(request))).max_dispatcher
    claim = await dispatcher.claim_one(tenant)
    assert await dispatcher.prepare_dispatch(claim)
    async with tenant_session(case.engine, tenant) as session:
        sub, _, _ = await lock_subscription(session, tenant)
        await session.execute(update(bm.subscriptions).where(bm.subscriptions.c.id == sub["id"]).values(state="suspended"))
    assert await dispatcher.start_dispatch(claim) is None and calls == []
    async with tenant_session(case.engine, tenant) as session:
        assert await session.scalar(select(m.messages.c.error_code).where(m.messages.c.id == message_id)) == "billing_suspended"
        assert await session.scalar(select(m.usage.c.state)) == "released"
        assert await session.scalar(select(bm.periods.c.reserved)) == 0


@pytest.mark.parametrize("connector", ["simulator", "max"])
@pytest.mark.parametrize("deadline", ["key", "message"])
async def test_actual_billing_wait_does_not_extend_dispatch_deadlines(db_case, monkeypatch, connector, deadline):
    case, tenant = db_case, UUID(db_case.a["tenant_id"])
    calls = []
    if connector == "max":
        tenant, message_id, _ = await seed(case)
        worker = Worker(case.engine, case.settings,
            max_adapter=adapter(lambda request: calls.append(request) or receipt(request)))
        claim = await worker.max_dispatcher.claim_one(tenant)
        def dispatch():
            return worker.max_dispatcher.start_dispatch(claim)
    else:
        accepted = await case.client.post("/v1/messages", headers=case.headers(), json=case.body())
        assert accepted.status_code == 202
        message_id = UUID(accepted.json()["message_id"])
        worker = Worker(case.engine, case.settings)
        def dispatch():
            return worker.claim_one(tenant)
    waiting, backend = observe_guard(monkeypatch)
    task = None
    try:
        async with tenant_session(case.engine, tenant) as blocker:
            await blocker.execute(select(bm.subscriptions.c.id).with_for_update())
            blocker_pid = await blocker.scalar(text("SELECT pg_backend_pid()"))
            now = await blocker.scalar(select(func.clock_timestamp()))
            expires = now + timedelta(seconds=1)
            table, predicate = (m.api_keys, m.api_keys.c.id == UUID(case.a["api_key_id"])) if deadline == "key" else (
                m.messages, m.messages.c.id == message_id)
            # No key/message update is attempted after the worker holds IAM locks.
            async with tenant_session(case.engine, tenant) as setter:
                await setter.execute(update(table).where(predicate).values(expires_at=expires))
            task = asyncio.create_task(sender(dispatch()))
            await wait_for_owned_lock(case.admin, waiting, backend, blocker_pid)

            async def elapsed():
                while await blocker.scalar(select(func.clock_timestamp())) <= expires:
                    await asyncio.sleep(.01)

            await asyncio.wait_for(elapsed(), 3)
        await asyncio.wait_for(task, 5)
    finally:
        if task:
            await drain(task)
    assert calls == []
    async with tenant_session(case.engine, tenant) as session:
        message = (await session.execute(select(m.messages).where(m.messages.c.id == message_id))).mappings().one()
        assert message["error_code"] == ("authorization_revoked" if deadline == "key" else "message_expired")
        assert await session.scalar(select(m.usage.c.state)) == "released"
        assert await session.scalar(select(bm.periods.c.reserved)) == 0


async def test_jobs_materialize_trial_expiry_once_while_reads_and_reserves_survive(db_case):
    case, tenant = db_case, UUID(db_case.a["tenant_id"])
    response = await case.client.post("/v1/messages", headers=case.headers(), json=case.body())
    assert response.status_code == 202
    async with tenant_session(case.engine, tenant) as session:
        now = await session.scalar(select(func.clock_timestamp()))
        await session.execute(update(bm.periods).values(begins_at=now-timedelta(days=7), ends_at=now-timedelta(seconds=1)))
        await session.execute(update(bm.subscriptions).values(state="trialing", cancel_at_period_end=True))
    worker = Worker(case.engine, case.settings)
    assert await worker.maintain_billing(tenant, force=True)
    assert not await worker.maintain_billing(tenant, force=True)
    async with tenant_session(case.engine, tenant) as session:
        assert await session.scalar(select(bm.subscriptions.c.state)) == "canceled"
        assert await session.scalar(select(bm.subscriptions.c.control_version)) == 2
        assert await session.scalar(select(func.count()).select_from(bm.changes)
            .where(bm.changes.c.action == "subscription.expired")) == 1
        assert await session.scalar(select(bm.periods.c.reserved)) == 1
    assert (await case.client.get("/v1/messages/" + response.json()["message_id"], headers=case.headers())).status_code == 200
    assert await worker.process_one(tenant)
    async with tenant_session(case.engine, tenant) as session:
        assert await session.scalar(select(m.messages.c.error_code)) == "subscription_expired"
        assert await session.scalar(select(bm.periods.c.reserved)) == 0
        assert await session.scalar(select(m.usage.c.state)) == "released"
