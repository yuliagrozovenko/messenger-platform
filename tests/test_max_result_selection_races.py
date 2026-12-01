"""Real READ COMMITTED snapshot gaps before the account's LockRows node.

The advisory InitPlan gate pauses the statement after its snapshot exists,
without holding the domain account. All provider POSTs stay in MockTransport.
"""
import asyncio
from contextvars import ContextVar
from uuid import UUID, uuid4

from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession

from messenger_platform_api import models as m
from messenger_platform_api import inbox_realtime as ir
from messenger_platform_api.db import tenant_session
from messenger_platform_jobs.worker import Worker
from test_max_dispatch import BOT, adapter, receipt, seed
from test_max_dispatch_realtime_result import assert_feed_denied, expire_claim, pressure, snapshot
from test_max_result_fairness import assert_usage, capture, proof_state
from test_postgres import db_case as _database_fixture
from test_send_authorization_races import drain

db_case = _database_fixture
selection_context = ContextVar("max_result_selection_snapshot", default=None)


async def select_at_gate(label, operation):
    token = selection_context.set(label)
    try:
        return await operation
    finally:
        selection_context.reset(token)


def observe_selection(monkeypatch, label, candidate_table):
    waiting, state = asyncio.Event(), {"key": (uuid4().int & (2**63 - 1)) or 1}
    execute = AsyncSession.execute

    async def observed(session, statement, *args, **kwargs):
        sql = str(statement)
        target = (selection_context.get() == label and not waiting.is_set()
            and sql.startswith("SELECT " + m.accounts.name + ".")
            and "JOIN " + candidate_table.name in sql
            and getattr(statement, "_for_update_arg", None) is not None)
        if target:
            state["pid"] = (await execute(session, text("SELECT pg_backend_pid()"))).scalar_one()
            # An independent scalar subquery becomes an InitPlan. It blocks
            # before LockRows, with this SQL statement's snapshot already fixed.
            statement = statement.where(text(
                "(SELECT count(*) FROM pg_advisory_xact_lock(CAST(:selection_gate AS bigint))) = 1")
                .bindparams(selection_gate=state["key"]))
            waiting.set()
        followup = (selection_context.get() == label and waiting.is_set() and not target
            and sql.startswith("SELECT " + candidate_table.name + "."))
        result = await execute(session, statement, *args, **kwargs)
        if target or followup:
            frozen = result.freeze()
            rows = frozen().mappings().all()
            if target:
                state["candidate_ids"] = [row["id"] for row in rows]
            else:
                state["followup_rows"] = len(rows)
            return frozen()
        return result

    monkeypatch.setattr(AsyncSession, "execute", observed)
    return waiting, state


async def wait_for_snapshot_gate(case, waiting, state, blocker_pid):
    await asyncio.wait_for(waiting.wait(), 5)

    async def inspect():
        async with case.admin.connect() as connection:
            while True:
                # The exact key, waiting backend and blocker prove that this
                # statement reached the gate; elapsed time is not the barrier.
                blocked = await connection.scalar(text(
                    "SELECT EXISTS (SELECT 1 FROM pg_locks WHERE locktype='advisory' "
                    "AND pid=:pid AND NOT granted AND classid=:high AND objid=:low "
                    "AND objsubid=1 AND :blocker=ANY(pg_blocking_pids(pid)))"),
                    {"pid": state["pid"], "high": state["key"] >> 32,
                        "low": state["key"] & (2**32 - 1), "blocker": blocker_pid})
                if blocked:
                    state["snapshot_wait_verified"] = True
                    return
                await asyncio.sleep(0.01)

    await asyncio.wait_for(inspect(), 5)


async def account_sequence(case, tenant, account):
    async with tenant_session(case.engine, tenant) as session:
        return await session.scalar(select(m.accounts.c.next_sequence).where(m.accounts.c.id == account))


async def test_max_recovery_tolerates_first_proof_committed_after_candidate_snapshot(db_case, monkeypatch):
    case = db_case
    tenant, message, _ = await seed(case, idem="recovery-candidate-snapshot")
    account, calls, unexpected = UUID(case.a["account_id"]), [], []
    original = Worker(case.engine, case.settings,
        max_adapter=adapter(lambda request: calls.append(request) or receipt(request)))
    dispatcher = original.max_dispatcher
    claim = await dispatcher.claim_one(tenant)
    assert claim and claim.message_id == message
    send = await dispatcher.start_dispatch(claim)
    assert send
    result = await dispatcher.adapter.send_text(token=send.token, identity=send.identity,
        destination=send.destination, text=send.command.payload.text)
    await expire_claim(case, tenant)
    await pressure(case, tenant, monkeypatch)
    cold = Worker(case.engine, case.settings,
        max_adapter=adapter(lambda request: unexpected.append(request) or receipt(request)))
    waiting, state = observe_selection(monkeypatch, "recover", m.outbox)
    pending = None
    try:
        async with case.engine.begin() as blocker:
            blocker_pid = await blocker.scalar(text("SELECT pg_backend_pid()"))
            await blocker.execute(text("SELECT pg_advisory_xact_lock(CAST(:key AS bigint))"),
                {"key": state["key"]})
            pending = asyncio.create_task(select_at_gate("recover", cold.max_dispatcher.recover_one(tenant)))
            await wait_for_snapshot_gate(case, waiting, state, blocker_pid)
            sequence = await account_sequence(case, tenant, account)
            # Capture commits its first fact but feed pressure rolls back only
            # projection. The account is locked, never UPDATEd by this capture.
            await assert_feed_denied(dispatcher.record_result(claim, result))
            assert await account_sequence(case, tenant, account) == sequence
            before = await proof_state(case, tenant, message)
            assert before["attempt"][2]["projection_pending"] is True
            assert before["attempt"][2]["captured_fence_valid"] is False
            assert before["usage"] == "reserved" and before["job"][0] == "dispatching"
        assert await asyncio.wait_for(pending, 5) is False
        assert state["snapshot_wait_verified"]
        assert state["candidate_ids"] == [account] and state["followup_rows"] == 0
        assert await proof_state(case, tenant, message) == before
        row = await snapshot(case, tenant, message)
        assert row["events"] == 0 and row["provider_message_id"] is None
        assert len(calls) == 1 and unexpected == []
        await assert_usage(case, tenant, 1, 0)
    finally:
        if pending is not None:
            await drain(pending)


async def test_reproject_tolerates_projection_committed_after_candidate_snapshot(db_case, monkeypatch):
    case = db_case
    tenant, message, _ = await seed(case, idem="proof-candidate-snapshot")
    account = UUID(case.a["account_id"])
    monkeypatch.setattr(ir, "EVENTS_PER_ACCOUNT", 1)
    calls = await capture(case, tenant, message, mid="first-proof-before-snapshot", bot=BOT)
    before = await proof_state(case, tenant, message)
    monkeypatch.setattr(ir, "EVENTS_PER_ACCOUNT", 2)
    waiting, state = observe_selection(monkeypatch, "reproject", m.attempts)
    cold, competitor = Worker(case.engine, case.settings), Worker(case.engine, case.settings)
    pending = None
    try:
        async with case.engine.begin() as blocker:
            blocker_pid = await blocker.scalar(text("SELECT pg_backend_pid()"))
            await blocker.execute(text("SELECT pg_advisory_xact_lock(CAST(:key AS bigint))"),
                {"key": state["key"]})
            pending = asyncio.create_task(select_at_gate("reproject", cold.observed_max_results.reproject_one(tenant)))
            await wait_for_snapshot_gate(case, waiting, state, blocker_pid)
            sequence = await account_sequence(case, tenant, account)
            assert await competitor.observed_max_results.reproject_one(tenant)
            # This competitor also UPDATEs account.next_sequence. EPQ still
            # uses the non-locked attempt's original CTID, not a fresh snapshot.
            assert await account_sequence(case, tenant, account) == sequence + 1
            projected = await proof_state(case, tenant, message)
            assert projected["status"] == "provider_accepted" and projected["usage"] == "committed"
            assert projected["provider_message_id"] == "first-proof-before-snapshot"
            assert projected["attempt"][2]["projection_pending"] is False
            assert projected["attempt"][2]["captured_at"] == before["attempt"][2]["captured_at"]
        assert await asyncio.wait_for(pending, 5) is False
        assert state["snapshot_wait_verified"]
        assert state["candidate_ids"] == [account] and state["followup_rows"] == 0
        assert await proof_state(case, tenant, message) == projected
        row = await snapshot(case, tenant, message)
        assert row["events"] == 1 and row["feed"] == 2
        assert not await cold.process_one(tenant) and len(calls) == 1
        await assert_usage(case, tenant, 0, 1)
    finally:
        if pending is not None:
            await drain(pending)
