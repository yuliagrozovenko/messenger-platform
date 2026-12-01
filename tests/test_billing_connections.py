"""MAX mock identity onboarding respects finite slots and fresh billing guards."""
import asyncio
from datetime import timedelta

import pytest
from sqlalchemy import func, select, text, update
from sqlalchemy.ext.asyncio import AsyncSession

from messenger_platform_api import billing_models as bm, connection_models as cm, models as m
from messenger_platform_api.billing_entitlements import active_allocation
from messenger_platform_api.db import tenant_session
from test_billing_allocations import observe_guard
from test_identity import identity_case as _identity_fixture
from test_max_connections import max_case as _max_fixture, path, rows, start, verify
from test_postgres import db_case as _database_fixture
from test_send_authorization_races import drain, sender, sender_context, wait_for_owned_lock

identity_case = _identity_fixture
db_case = _database_fixture
max_case = _max_fixture


async def allocation(case):
    return (await rows(case, bm.account_allocations))[0]


async def test_max_reservation_activates_only_after_identity_without_overbooking_two_slots(max_case):
    case = max_case
    tenant = case.tenants[-1]
    original = await allocation(case)
    assert original["state"] == "reserved"
    simulator = await case.account(case.client)
    assert simulator != str(case.account_id)

    async def inspect_before_identity():
        # A callback can acquire the same billing mutex: SQL committed before I/O.
        async with tenant_session(case.base.engine, tenant) as session:
            await session.execute(text("SET LOCAL lock_timeout='500ms'"))
            await session.execute(select(bm.subscriptions).with_for_update())
            now = await session.scalar(select(func.clock_timestamp()))
            current = (await session.execute(select(bm.account_allocations).where(
                bm.account_allocations.c.account_id == case.account_id))).mappings().one()
            assert current["id"] == original["id"] and current["state"] == "reserved"
            assert await session.scalar(select(func.count()).select_from(bm.account_allocations)
                .where(active_allocation(bm.account_allocations, now))) == 2
            assert await session.scalar(select(func.count()).select_from(cm.connections)) == 0

    case.probe.on_probe = inspect_before_identity
    attempt = await start(case)
    assert (await verify(case, attempt)).status_code == 200
    current = await allocation(case)
    assert current["id"] == original["id"] and current["state"] == "allocated"
    assert current["reservation_expires_at"] is None and current["allocated_at"]
    assert (await verify(case, attempt)).status_code == 200 and len(case.probe.calls) == 1
    overflow = await case.client.post("/v1/accounts", json={"name": "Synthetic overflow", "connector_type": "simulator"})
    assert overflow.status_code == 409 and overflow.json()["error"]["code"] == "account_slot_limit"


@pytest.mark.parametrize("reconnect", [False, True])
async def test_failed_probe_releases_new_reservation_and_preserves_allocated_reconnect(max_case, reconnect):
    case = max_case
    if reconnect:
        assert (await verify(case, await start(case))).status_code == 200
    original = await allocation(case)
    case.probe.status = 401
    attempt = await start(case)
    failed = await verify(case, attempt)
    assert failed.status_code == 409 and failed.json()["error"]["code"] == "provider_authorization_failed"
    current = await allocation(case)
    assert current["id"] == original["id"]
    assert current["state"] == ("allocated" if reconnect else "released")
    assert len(await rows(case, bm.account_allocations)) == 1
    if not reconnect:
        assert not await rows(case, cm.connections) and not await rows(case, cm.identity_owners)
    async with tenant_session(case.base.engine, case.tenants[-1]) as session:
        assert await session.scalar(select(m.accounts.c.status).where(m.accounts.c.id == case.account_id)) == "disconnected"


@pytest.mark.parametrize("reconnect", [False, True])
@pytest.mark.parametrize("termination", ["cancel", "expire"])
async def test_cancel_expire_releases_only_unverified_reservation(max_case, reconnect, termination):
    case = max_case
    if reconnect:
        assert (await verify(case, await start(case))).status_code == 200
    attempt = await start(case)
    if termination == "cancel":
        result = await case.client.post(path(case, f"/attempts/{attempt}/cancel"))
        expected = "cancelled"
    else:
        async with tenant_session(case.base.engine, case.tenants[-1]) as session:
            now = await session.scalar(select(func.clock_timestamp()))
            await session.execute(update(cm.attempts).where(cm.attempts.c.id == attempt)
                .values(expires_at=now - timedelta(seconds=1)))
        result = await case.client.get(path(case, f"/attempts/{attempt}"))
        expected = "expired"
    assert result.status_code == 200 and result.json()["state"] == expected
    assert (await allocation(case))["state"] == ("allocated" if reconnect else "released")
    assert len(await rows(case, bm.account_allocations)) == 1


async def test_subscription_expires_during_get_me_cannot_persist_verified_identity(max_case):
    case = max_case
    reached, resume = asyncio.Event(), asyncio.Event()

    async def pause():
        reached.set()
        await resume.wait()

    case.probe.on_probe = pause
    attempt = await start(case)
    task = asyncio.create_task(verify(case, attempt))
    try:
        await asyncio.wait_for(reached.wait(), 5)
        async with tenant_session(case.base.engine, case.tenants[-1]) as session:
            now = await session.scalar(select(func.clock_timestamp()))
            await session.execute(update(bm.periods).values(
                begins_at=now - timedelta(days=8), ends_at=now - timedelta(days=1)))
        resume.set()
        denied = await asyncio.wait_for(task, 5)
        assert denied.status_code == 409 and denied.json()["error"]["code"] == "subscription_expired"
        assert not await rows(case, cm.connections) and not await rows(case, cm.identity_owners)
        assert (await allocation(case))["state"] == "released"
        saved = next(row for row in await rows(case, cm.attempts) if row["id"] == attempt)
        assert saved["state"] == "failed" and saved["error_code"] == "subscription_expired"
        async with tenant_session(case.base.engine, case.tenants[-1]) as session:
            assert await session.scalar(select(m.accounts.c.status).where(m.accounts.c.id == case.account_id)) != "test_connected"
            assert await session.scalar(select(bm.subscriptions.c.state)) == "suspended"
            assert await session.scalar(select(func.count()).select_from(bm.changes)
                .where(bm.changes.c.action == "subscription.expired")) == 1
    finally:
        resume.set()
        await drain(task)


async def test_logout_during_subscription_guard_wait_rolls_back_reacquired_slot_and_attempt(max_case, monkeypatch):
    case = max_case
    tenant = case.tenants[-1]
    async with tenant_session(case.base.engine, tenant) as session:
        now = await session.scalar(select(func.clock_timestamp()))
        await session.execute(update(bm.account_allocations).where(bm.account_allocations.c.account_id == case.account_id)
            .values(state="released", reservation_expires_at=None, released_at=now))
    waiting, backend = observe_guard(monkeypatch)
    pending = None
    try:
        async with tenant_session(case.base.engine, tenant) as blocker:
            blocker_pid = await blocker.scalar(text("SELECT pg_backend_pid()"))
            await blocker.execute(select(bm.subscriptions).with_for_update())
            pending = asyncio.create_task(sender(case.client.post(path(case, "/attempts"),
                json={"token": "synthetic-billing-wait-token"})))
            await wait_for_owned_lock(case.base.admin, waiting, backend, blocker_pid)
            assert (await case.client.post("/v1/auth/logout")).status_code == 204
        result = await asyncio.wait_for(pending, 5)
        assert result.status_code == 401 and result.json()["error"]["code"] == "session_invalid"
        assert (await allocation(case))["state"] == "released"
        assert not await rows(case, cm.attempts) and not await rows(case, cm.connections)
        async with tenant_session(case.base.engine, tenant) as session:
            assert await session.scalar(select(m.accounts.c.status).where(m.accounts.c.id == case.account_id)) == "created"
    finally:
        if pending:
            await drain(pending)


async def test_stage_audit_wait_rechecks_identity_before_mock_probe(max_case, monkeypatch):
    case = max_case
    attempt = await start(case)
    waiting, backend = asyncio.Event(), {}
    original = AsyncSession.execute

    async def observed(session, statement, *args, **kwargs):
        if sender_context.get() and str(statement).startswith(f"INSERT INTO {m.audit.name} ") and not waiting.is_set():
            backend["pid"] = (await original(session, text("SELECT pg_backend_pid()"))).scalar_one()
            waiting.set()
        return await original(session, statement, *args, **kwargs)

    monkeypatch.setattr(AsyncSession, "execute", observed)
    pending = None
    try:
        async with case.base.admin.begin() as blocker:
            blocker_pid = await blocker.scalar(text("SELECT pg_backend_pid()"))
            await blocker.execute(text(f"LOCK TABLE {m.audit.name} IN ACCESS EXCLUSIVE MODE"))
            pending = asyncio.create_task(sender(verify(case, attempt)))
            await wait_for_owned_lock(case.base.admin, waiting, backend, blocker_pid)
            assert (await case.client.post("/v1/auth/logout")).status_code == 204
        response = await asyncio.wait_for(pending, 5)
        assert response.status_code == 401 and response.json()["error"]["code"] == "session_invalid"
        assert case.probe.calls == []
        assert not await rows(case, cm.connections)
        saved = next(row for row in await rows(case, cm.attempts) if row["id"] == attempt)
        assert saved["state"] == "pending" and saved["claim_id"] is None
    finally:
        if pending:
            await drain(pending)
