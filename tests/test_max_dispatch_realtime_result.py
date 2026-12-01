"""Durable observed MAX receipts under real PostgreSQL feed backpressure.

Only an explicitly injected, in-process synthetic MAX transport performs POSTs.
Cold/default jobs must project the first stored receipt without a transport.
"""
import asyncio
from datetime import timedelta
from uuid import UUID

import httpx
import pytest
from fastapi import HTTPException
from sqlalchemy import func, select, text, update
from sqlalchemy.dialects import postgresql

from messenger_connector_max.text_transport import SendResult
from messenger_platform_api import billing_models as bm, dispatch_models as dm, models as m
from messenger_platform_api import inbox_realtime as ir, inbox_realtime_models as rt
from messenger_platform_api.db import tenant_session
from messenger_platform_api.security import utcnow
from messenger_platform_jobs.max_dispatch import ObservedMaxResultProjector, PENDING_RESULT
from messenger_platform_jobs.worker import Worker
from test_max_dispatch import TOKEN, adapter, receipt, seed
from test_postgres import db_case as _database_fixture

db_case = _database_fixture


def test_pending_proof_predicate_compiles_as_a_literal_without_accidental_binds():
    assert not PENDING_RESULT._bindparams
    compiled = select(m.attempts.c.id).where(PENDING_RESULT).compile(dialect=postgresql.dialect())
    assert compiled.params == {}
    assert "message_attempts.result_evidence @> " in str(compiled)
    assert "'{\"proof_version\": 1,\"projection_pending\": true}'::jsonb" in str(compiled)


async def snapshot(case, tenant, message):
    async with tenant_session(case.engine, tenant) as session:
        row = dict((await session.execute(select(m.messages.c.status, m.messages.c.provider_message_id,
            m.messages.c.error_code, m.messages.c.observed_provider_chat_id,
            m.messages.c.reply_confirmed_at).where(m.messages.c.id == message))).mappings().one())
        row["job"] = dict((await session.execute(select(m.outbox.c.state, m.outbox.c.dispatch_phase,
            m.outbox.c.claim_id).where(m.outbox.c.message_id == message))).mappings().one())
        ledger = (await session.execute(select(m.usage).where(m.usage.c.message_id == message))).mappings().one()
        row["usage"] = ledger["state"]
        row["quota"] = tuple((await session.execute(select(m.quotas.c.reserved, m.quotas.c.committed))).one())
        row["period"] = tuple((await session.execute(select(bm.periods.c.reserved, bm.periods.c.committed)
            .where(bm.periods.c.id == ledger["billing_period_id"]))).one())
        row["evidence"] = await session.scalar(select(m.attempts.c.result_evidence)
            .where(m.attempts.c.message_id == message).order_by(m.attempts.c.created_at.desc()).limit(1))
        row["events"] = await session.scalar(select(func.count()).select_from(m.events)
            .where(m.events.c.message_id == message))
        row["feed"] = await session.scalar(select(func.coalesce(func.sum(rt.streams.c.event_rows), 0)))
        return row


async def pressure(case, tenant, monkeypatch):
    async with tenant_session(case.engine, tenant) as session:
        count = await session.scalar(select(func.coalesce(func.sum(rt.streams.c.event_rows), 0)))
    monkeypatch.setattr(ir, "EVENTS_PER_ACCOUNT", count)
    return count


async def assert_feed_denied(operation):
    with pytest.raises(HTTPException) as error:
        await operation
    assert error.value.status_code == 503 and error.value.detail == "inbox_stream_unavailable"


async def expire_claim(case, tenant):
    async with tenant_session(case.engine, tenant) as session:
        await session.execute(update(m.outbox).values(claim_expires_at=func.clock_timestamp() - timedelta(seconds=1)))
        await session.execute(update(dm.owners).values(expires_at=func.clock_timestamp() - timedelta(seconds=1)))


def assert_unprojected(row, count, *, status="provider_accepted", captured=True):
    assert row["status"] == "sending" and row["provider_message_id"] is None
    assert row["reply_confirmed_at"] is None and row["job"]["state"] == "dispatching"
    assert row["usage"] == "reserved" and row["quota"] == row["period"] == (1, 0)
    assert row["events"] == 0 and row["feed"] == count
    evidence = row["evidence"]
    assert evidence["status"] == status and evidence["proof_version"] == 1
    assert evidence["captured_fence_valid"] is captured and evidence["projection_pending"] is True
    assert evidence["applied"] is False and evidence["synthetic"] is True
    assert TOKEN not in str(evidence) and "Synthetic integration test" not in str(evidence)


@pytest.mark.parametrize("cold_has_adapter", [False, True])
async def test_observed_acceptance_survives_full_feed_and_cold_worker_projects_once(db_case, monkeypatch, cold_has_adapter):
    case = db_case
    tenant, message, _ = await seed(case)
    calls = []
    first = Worker(case.engine, case.settings, max_adapter=adapter(lambda request: calls.append(request) or receipt(request)))
    count = await pressure(case, tenant, monkeypatch)
    await assert_feed_denied(first.process_one(tenant))
    assert len(calls) == 1
    before = await snapshot(case, tenant, message)
    assert_unprojected(before, count)
    assert before["evidence"]["provider_message_id"] == "synthetic-max-mid"
    await expire_claim(case, tenant)
    monkeypatch.setattr(ir, "EVENTS_PER_ACCOUNT", count + 1)
    unexpected = []
    cold = Worker(case.engine, case.settings,
        max_adapter=adapter(lambda request: unexpected.append(request) or receipt(request)) if cold_has_adapter else None)
    assert await cold.process_one(tenant) and not await cold.process_one(tenant)
    after = await snapshot(case, tenant, message)
    assert unexpected == [] and len(calls) == 1
    assert after["status"] == "provider_accepted" and after["provider_message_id"] == "synthetic-max-mid"
    assert after["reply_confirmed_at"] is not None and after["job"]["state"] == "done"
    assert after["usage"] == "committed" and after["quota"] == after["period"] == (0, 1)
    assert after["events"] == 1 and after["feed"] == count + 1
    assert after["evidence"]["applied"] is True and after["evidence"]["projection_pending"] is False
    assert after["evidence"]["captured_at"] == before["evidence"]["captured_at"]


async def test_connection_rotation_before_observation_preserves_receipt_but_remains_unknown(db_case, monkeypatch):
    case = db_case
    tenant, message, _ = await seed(case)
    calls = []
    async def handler(request):
        calls.append(request)
        async with tenant_session(case.engine, tenant) as session:
            await session.execute(update(m.accounts).values(generation=m.accounts.c.generation + 1))
        return receipt(request)
    worker = Worker(case.engine, case.settings, max_adapter=adapter(handler))
    count = await pressure(case, tenant, monkeypatch)
    await assert_feed_denied(worker.process_one(tenant))
    assert_unprojected(await snapshot(case, tenant, message), count, captured=False)
    monkeypatch.setattr(ir, "EVENTS_PER_ACCOUNT", count + 1)
    cold = Worker(case.engine, case.settings)
    assert await cold.process_one(tenant) and not await cold.process_one(tenant)
    row = await snapshot(case, tenant, message)
    assert len(calls) == 1 and row["status"] == "outcome_unknown"
    assert row["provider_message_id"] is None and row["error_code"] == "stale_dispatch_result"
    assert row["usage"] == "reserved" and row["quota"] == row["period"] == (1, 0)
    assert row["evidence"]["provider_message_id"] == "synthetic-max-mid" and row["evidence"]["applied"] is False
    assert row["evidence"]["projection_pending"] is False and row["events"] == 1 and row["feed"] == count + 1


async def test_rotation_after_durable_valid_observation_does_not_discard_factual_acceptance(db_case, monkeypatch):
    case = db_case
    tenant, message, _ = await seed(case)
    calls = []
    worker = Worker(case.engine, case.settings, max_adapter=adapter(lambda request: calls.append(request) or receipt(request)))
    count = await pressure(case, tenant, monkeypatch)
    await assert_feed_denied(worker.process_one(tenant))
    assert_unprojected(await snapshot(case, tenant, message), count)
    async with tenant_session(case.engine, tenant) as session:
        await session.execute(update(m.accounts).values(generation=m.accounts.c.generation + 1))
    await expire_claim(case, tenant)
    monkeypatch.setattr(ir, "EVENTS_PER_ACCOUNT", count + 1)
    cold = Worker(case.engine, case.settings)
    assert await cold.process_one(tenant)
    row = await snapshot(case, tenant, message)
    assert len(calls) == 1 and row["status"] == "provider_accepted" and row["usage"] == "committed"
    assert row["evidence"]["captured_fence_valid"] is True and row["evidence"]["applied"] is True
    assert row["provider_message_id"] == "synthetic-max-mid" and row["quota"] == row["period"] == (0, 1)


async def test_first_unknown_proof_wins_over_bounded_conflicting_acceptances_and_no_resend(db_case, monkeypatch):
    case = db_case
    tenant, message, _ = await seed(case)
    calls = []
    def handler(request):
        calls.append(request)
        raise httpx.ReadTimeout("Sensitive remote diagnostic must stay absent", request=request)
    worker = Worker(case.engine, case.settings, max_adapter=adapter(handler))
    count = await pressure(case, tenant, monkeypatch)
    await assert_feed_denied(worker.process_one(tenant))
    before = await snapshot(case, tenant, message)
    assert_unprojected(before, count, status="outcome_unknown")
    async with tenant_session(case.engine, tenant) as session:
        attempt = (await session.execute(select(m.attempts))).mappings().one()
    from messenger_platform_jobs.max_dispatch import SendClaim
    claim = SendClaim(tenant, UUID(case.a["account_id"]), message, attempt["claim_id"], attempt["id"],
        attempt["connection_id"], attempt["generation"], attempt["owner_lease_token"])
    for number in range(4):
        await assert_feed_denied(worker.max_dispatcher.record_result(claim,
            SendResult("provider_accepted", provider_message_id=f"conflicting-{number}", occurred_at=utcnow())))
    conflicted = await snapshot(case, tenant, message)
    assert_unprojected(conflicted, count, status="outcome_unknown")
    assert len(conflicted["evidence"]["late_results"]) == 2
    assert conflicted["evidence"]["error_code"] == before["evidence"]["error_code"] == "provider_transport_uncertain"
    assert "Sensitive" not in str(conflicted["evidence"])
    monkeypatch.setattr(ir, "EVENTS_PER_ACCOUNT", count + 1)
    cold = Worker(case.engine, case.settings)
    assert await cold.process_one(tenant) and not await cold.process_one(tenant)
    row = await snapshot(case, tenant, message)
    assert len(calls) == 1 and row["status"] == "outcome_unknown" and row["provider_message_id"] is None
    assert row["error_code"] == "provider_transport_uncertain" and row["usage"] == "reserved"
    assert row["evidence"]["projection_pending"] is False and row["evidence"]["applied"] is True
    assert row["quota"] == row["period"] == (1, 0) and row["events"] == 1 and row["feed"] == count + 1
    assert not await worker.max_dispatcher.record_result(claim,
        SendResult("provider_accepted", provider_message_id="final-late-conflict", occurred_at=utcnow()))
    assert await snapshot(case, tenant, message) == row


async def test_observed_failure_under_pressure_releases_original_reservation_once(db_case, monkeypatch):
    case = db_case
    tenant, message, _ = await seed(case)
    calls = []
    worker = Worker(case.engine, case.settings,
        max_adapter=adapter(lambda request: calls.append(request) or httpx.Response(403)))
    count = await pressure(case, tenant, monkeypatch)
    await assert_feed_denied(worker.process_one(tenant))
    assert_unprojected(await snapshot(case, tenant, message), count, status="failed")
    monkeypatch.setattr(ir, "EVENTS_PER_ACCOUNT", count + 1)
    cold = Worker(case.engine, case.settings)
    assert await cold.process_one(tenant) and not await cold.process_one(tenant)
    row = await snapshot(case, tenant, message)
    assert len(calls) == 1 and row["status"] == "failed" and row["error_code"] == "provider_forbidden"
    assert row["usage"] == "released" and row["quota"] == row["period"] == (0, 0)
    assert row["events"] == 1 and row["feed"] == count + 1 and row["evidence"]["applied"] is True


async def test_two_cold_projectors_compete_for_one_proof_without_double_status_or_usage(db_case, monkeypatch):
    case = db_case
    tenant, message, _ = await seed(case)
    calls = []
    first = Worker(case.engine, case.settings, max_adapter=adapter(lambda request: calls.append(request) or receipt(request)))
    count = await pressure(case, tenant, monkeypatch)
    await assert_feed_denied(first.process_one(tenant))
    monkeypatch.setattr(ir, "EVENTS_PER_ACCOUNT", count + 1)
    cold_a, cold_b = Worker(case.engine, case.settings), Worker(case.engine, case.settings)
    results = await asyncio.gather(ObservedMaxResultProjector(case.engine, finalize=cold_a._finish_locked).reproject_one(tenant),
        ObservedMaxResultProjector(case.engine, finalize=cold_b._finish_locked).reproject_one(tenant))
    assert sum(bool(result) for result in results) == 1 and len(calls) == 1
    row = await snapshot(case, tenant, message)
    assert row["status"] == "provider_accepted" and row["events"] == 1 and row["feed"] == count + 1
    assert row["usage"] == "committed" and row["quota"] == row["period"] == (0, 1)


async def test_capture_clock_follows_actual_attempt_lock_wait_and_expired_fence_stays_unknown(db_case, monkeypatch):
    case = db_case
    tenant, message, _ = await seed(case)
    dispatcher = Worker(case.engine, case.settings, max_adapter=adapter(receipt)).max_dispatcher
    claim = await dispatcher.claim_one(tenant)
    assert await dispatcher.start_dispatch(claim)
    count = await pressure(case, tenant, monkeypatch)
    async with tenant_session(case.engine, tenant) as session:
        deadline = await session.scalar(select(func.clock_timestamp() + timedelta(milliseconds=400)))
        await session.execute(update(m.outbox).values(claim_expires_at=deadline))
        await session.execute(update(dm.owners).values(expires_at=deadline))
    pending = None
    try:
        async with case.admin.begin() as blocker:
            blocker_pid = await blocker.scalar(text("SELECT pg_backend_pid()"))
            await blocker.execute(select(m.attempts.c.id).where(m.attempts.c.id == claim.attempt_id).with_for_update())
            pending = asyncio.create_task(dispatcher.record_result(claim,
                SendResult("provider_accepted", provider_message_id="proof-after-owned-wait", occurred_at=utcnow())))
            async with asyncio.timeout(5):
                while True:
                    async with case.admin.connect() as observer:
                        blocked = await observer.scalar(text("SELECT EXISTS (SELECT 1 FROM pg_stat_activity "
                            "WHERE :blocker = ANY(pg_blocking_pids(pid)) AND query LIKE '%message_attempts%')"),
                            {"blocker": blocker_pid})
                    if blocked:
                        break
                    await asyncio.sleep(0.01)
            await asyncio.sleep(0.5)
            await blocker.commit()
            await assert_feed_denied(pending)
        assert_unprojected(await snapshot(case, tenant, message), count, captured=False)
        monkeypatch.setattr(ir, "EVENTS_PER_ACCOUNT", count + 1)
        assert await Worker(case.engine, case.settings).process_one(tenant)
        row = await snapshot(case, tenant, message)
        assert row["status"] == "outcome_unknown" and row["usage"] == "reserved"
        assert row["evidence"]["provider_message_id"] == "proof-after-owned-wait" and row["evidence"]["applied"] is False
    finally:
        if pending is not None:
            if not pending.done():
                pending.cancel()
            await asyncio.gather(pending, return_exceptions=True)
