"""Actual PostgreSQL overlap of workspace creation and a guarded billing journal."""
import asyncio
from contextvars import ContextVar
from uuid import UUID, uuid4

from sqlalchemy import insert, select, text, update
from sqlalchemy.ext.asyncio import AsyncSession

from messenger_platform_api import billing_models as bm, models as m
from messenger_platform_api.billing_entitlements import lock_subscription
from messenger_platform_api.db import tenant_session
from test_postgres import db_case as _database_fixture

db_case = _database_fixture
actor = ContextVar("billing_workspace_lock_actor", default="fixture")


async def test_account_creator_and_guarded_journal_do_not_invert_workspace_subscription(db_case, monkeypatch):
    case, tenant = db_case, UUID(db_case.a["tenant_id"])
    async with tenant_session(case.engine, tenant) as session:
        await session.execute(update(m.api_keys).where(m.api_keys.c.id == UUID(case.a["api_key_id"]))
            .values(actions=["accounts:create"]))

    guard_held, workspace_held = asyncio.Event(), asyncio.Event()
    creator_guard_attempted, allow_journal = asyncio.Event(), asyncio.Event()
    backend = {}
    journal_id = uuid4()
    execute = AsyncSession.execute

    async def controlled_execute(session, statement, *args, **kwargs):
        sql = str(statement)
        if actor.get() == "creator" and sql.startswith("SELECT billing_subscriptions.") and "FOR " in sql:
            backend["creator"] = (await execute(session, text("SELECT pg_backend_pid()"))).scalar_one()
            creator_guard_attempted.set()
        result = await execute(session, statement, *args, **kwargs)
        if actor.get() == "creator" and sql.startswith("SELECT workspaces.id") and "FOR " in sql:
            workspace_held.set()
        return result

    monkeypatch.setattr(AsyncSession, "execute", controlled_execute)

    async def journal_writer():
        async with tenant_session(case.engine, tenant) as session:
            subscription, _, _ = await lock_subscription(session, tenant)
            backend["holder"] = await session.scalar(text("SELECT pg_backend_pid()"))
            guard_held.set()
            await allow_journal.wait()
            # A real tenant FK obtains KEY SHARE on workspace after the guard.
            # FOR UPDATE workspace admission used to form the opposite edge.
            await session.execute(insert(bm.changes).values(id=journal_id, tenant_id=tenant,
                subscription_id=subscription["id"], control_version=subscription["control_version"],
                action="fixture.workspace_lock_overlap", idempotency_key="workspace-lock-overlap",
                request_hash="a"*64, response_snapshot={"synthetic": True}, synthetic=True))

    async def create_account():
        token = actor.set("creator")
        try:
            return await case.client.post("/v1/accounts", headers=case.headers(idem="workspace-lock-create"),
                json={"name": "Synthetic workspace lock regression", "connector_type": "simulator"})
        finally:
            actor.reset(token)

    async def confirm_actual_subscription_wait():
        async with case.admin.connect() as connection:
            while True:
                await connection.execute(text("SELECT pg_stat_clear_snapshot()"))
                if await connection.scalar(text("SELECT wait_event_type='Lock' AND "
                        ":holder=ANY(pg_blocking_pids(pid)) FROM pg_stat_activity WHERE pid=:creator"), backend):
                    return
                await asyncio.sleep(0.01)

    tasks = [asyncio.create_task(journal_writer())]
    try:
        await asyncio.wait_for(guard_held.wait(), 5)
        tasks.append(asyncio.create_task(create_account()))
        await asyncio.wait_for(workspace_held.wait(), 5)
        await asyncio.wait_for(creator_guard_attempted.wait(), 5)
        # PostgreSQL, not a timing guess, proves that the creator owns workspace
        # while waiting for this exact journal transaction's subscription guard.
        await asyncio.wait_for(confirm_actual_subscription_wait(), 5)
        allow_journal.set()
        _, response = await asyncio.wait_for(asyncio.gather(*tasks), 5)
        assert response.status_code == 201
        account_id = UUID(response.json()["id"])
        async with tenant_session(case.engine, tenant) as session:
            assert await session.scalar(select(bm.changes.c.id).where(bm.changes.c.id == journal_id)) == journal_id
            assert await session.scalar(select(bm.account_allocations.c.state)
                .where(bm.account_allocations.c.account_id == account_id)) == "reserved"
            assert await session.scalar(select(bm.changes.c.id).where(
                bm.changes.c.action == "account.created", bm.changes.c.idempotency_key == "workspace-lock-create"))
    finally:
        allow_journal.set()
        for task in tasks:
            if not task.done():
                task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
