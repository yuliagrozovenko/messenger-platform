"""Cross-account first-proof fairness with real PostgreSQL and synthetic MAX I/O."""
from datetime import timedelta
from uuid import UUID, uuid4

import pytest
from fastapi import HTTPException
from sqlalchemy import func, insert, select, update

from messenger_platform_api import billing_models as bm, dispatch_models as dm, models as m
from messenger_platform_api import inbox_realtime as ir
from messenger_platform_api.db import tenant_session
from messenger_platform_jobs.worker import Worker
from test_max_dispatch import adapter, receipt, seed
from test_postgres import db_case as _database_fixture, allocate_fixture_account

db_case = _database_fixture


async def add_account(case, tenant, blocked, name="Synthetic proof fairness B"):
    account = uuid4()
    async with tenant_session(case.engine, tenant) as session:
        await session.execute(insert(m.accounts).values(id=account, tenant_id=tenant,
            name=name, connector_type="simulator", status="connected"))
        await allocate_fixture_account(session, tenant, account)
        await session.execute(update(m.api_keys).where(m.api_keys.c.tenant_id == tenant)
            .values(account_ids=[blocked, account]))
    return account


async def capture(case, tenant, message, *, mid, bot):
    calls = []
    worker = Worker(case.engine, case.settings,
        max_adapter=adapter(lambda request: calls.append(request) or receipt(request, mid=mid, bot_id=bot)))
    dispatcher = worker.max_dispatcher
    claim = await dispatcher.claim_one(tenant)
    assert claim and claim.message_id == message
    send = await dispatcher.start_dispatch(claim)
    assert send
    result = await dispatcher.adapter.send_text(token=send.token, identity=send.identity,
        destination=send.destination, text=send.command.payload.text)
    with pytest.raises(HTTPException) as error:
        await dispatcher.record_result(claim, result)
    assert error.value.status_code == 503 and error.value.detail == "inbox_stream_unavailable"
    assert len(calls) == 1
    return calls


async def fill_account(case, tenant, account):
    async with tenant_session(case.engine, tenant) as session:
        await session.execute(select(m.accounts.c.id).where(m.accounts.c.id == account)
            .with_for_update(key_share=True))
        prepared = await ir.prepare_stream(session, tenant, account, synthetic=True)
        await ir.append_refresh(session, prepared, ("attention",))


async def proof_state(case, tenant, message):
    async with tenant_session(case.engine, tenant) as session:
        row = dict((await session.execute(select(m.messages.c.status, m.messages.c.provider_message_id,
            m.messages.c.error_code, m.messages.c.reply_confirmed_at).where(
                m.messages.c.tenant_id == tenant, m.messages.c.id == message))).mappings().one())
        row["job"] = tuple((await session.execute(select(m.outbox.c.state, m.outbox.c.dispatch_phase,
            m.outbox.c.claim_expires_at).where(m.outbox.c.message_id == message))).one())
        attempt = (await session.execute(select(m.attempts.c.status, m.attempts.c.finished_at,
            m.attempts.c.result_evidence).where(m.attempts.c.tenant_id == tenant,
                m.attempts.c.message_id == message).order_by(m.attempts.c.created_at.desc()).limit(1))).one()
        row["attempt"] = tuple(attempt)
        row["usage"] = await session.scalar(select(m.usage.c.state).where(m.usage.c.message_id == message))
        row["owner"] = tuple((await session.execute(select(dm.owners.c.state, dm.owners.c.expires_at).join(
            m.messages, m.messages.c.account_id == dm.owners.c.account_id).where(m.messages.c.id == message))).one())
        return row


async def assert_usage(case, tenant, reserved, committed):
    async with tenant_session(case.engine, tenant) as session:
        assert tuple((await session.execute(select(m.quotas.c.reserved, m.quotas.c.committed).where(
            m.quotas.c.tenant_id == tenant))).one()) == (reserved, committed)
        period = await session.scalar(select(m.usage.c.billing_period_id).where(m.usage.c.tenant_id == tenant))
        assert tuple((await session.execute(select(bm.periods.c.reserved, bm.periods.c.committed).where(
            bm.periods.c.id == period))).one()) == (reserved, committed)


async def test_oldest_full_account_proof_does_not_block_a_free_account_proof(db_case, monkeypatch):
    case = db_case
    tenant, blocked_message, _ = await seed(case, idem="fairness-a")
    blocked = UUID(case.a["account_id"])
    monkeypatch.setattr(ir, "EVENTS_PER_ACCOUNT", 1)
    calls_a = await capture(case, tenant, blocked_message, mid="fairness-proof-a", bot="9007199254740993")
    healthy = await add_account(case, tenant, blocked)
    _, healthy_message, _ = await seed(case, demo={**case.a, "account_id": str(healthy)},
        idem="fairness-b", bot="9007199254740997")
    calls_b = await capture(case, tenant, healthy_message, mid="fairness-proof-b", bot="9007199254740997")
    monkeypatch.setattr(ir, "EVENTS_PER_ACCOUNT", 2)
    await fill_account(case, tenant, blocked)
    before = await proof_state(case, tenant, blocked_message)
    cold = Worker(case.engine, case.settings)
    healthy_before = await proof_state(case, tenant, healthy_message)
    original_append = ir.append_refresh

    async def capacity_race(*args, **kwargs):
        # Admission eligibility is an optimization, not a reservation. This
        # injects the exact late capacity error after status/usage writes, with
        # a real SQL rollback preserving the separately committed first proof.
        raise HTTPException(503, "inbox_stream_unavailable")

    monkeypatch.setattr(ir, "append_refresh", capacity_race)
    assert not await cold.observed_max_results.reproject_one(tenant)
    assert await proof_state(case, tenant, healthy_message) == healthy_before
    assert await proof_state(case, tenant, blocked_message) == before
    await assert_usage(case, tenant, 2, 0)

    async def unrelated_error(*args, **kwargs):
        raise HTTPException(503, "unrelated_storage_failure")

    monkeypatch.setattr(ir, "append_refresh", unrelated_error)
    with pytest.raises(HTTPException) as error:
        await cold.observed_max_results.reproject_one(tenant)
    assert error.value.detail == "unrelated_storage_failure"
    monkeypatch.setattr(ir, "append_refresh", original_append)
    assert await cold.process_one(tenant)
    assert await proof_state(case, tenant, blocked_message) == before
    healthy_state = await proof_state(case, tenant, healthy_message)
    assert healthy_state["status"] == "provider_accepted"
    assert healthy_state["provider_message_id"] == "fairness-proof-b"
    assert healthy_state["usage"] == "committed"
    assert healthy_state["attempt"][2]["projection_pending"] is False
    assert not await cold.process_one(tenant)
    assert len(calls_a) == len(calls_b) == 1
    await assert_usage(case, tenant, 1, 1)


async def test_full_account_proof_does_not_block_an_accepted_simulator_job(db_case, monkeypatch):
    case = db_case
    tenant, blocked_message, _ = await seed(case, idem="fairness-send-a")
    blocked = UUID(case.a["account_id"])
    monkeypatch.setattr(ir, "EVENTS_PER_ACCOUNT", 1)
    calls = await capture(case, tenant, blocked_message, mid="fairness-send-proof", bot="9007199254740993")
    healthy = await add_account(case, tenant, blocked)
    response = await case.client.post("/v1/messages", headers=case.headers(idem="fairness-simulator-b"),
        json=case.body(account_id=str(healthy)))
    assert response.status_code == 202
    healthy_message = UUID(response.json()["message_id"])
    monkeypatch.setattr(ir, "EVENTS_PER_ACCOUNT", 2)
    await fill_account(case, tenant, blocked)
    before = await proof_state(case, tenant, blocked_message)
    cold = Worker(case.engine, case.settings)
    assert await cold.process_one(tenant)
    assert await proof_state(case, tenant, blocked_message) == before
    async with tenant_session(case.engine, tenant) as session:
        assert await session.scalar(select(m.messages.c.status).where(
            m.messages.c.id == healthy_message)) == "provider_accepted"
        assert await session.scalar(select(m.usage.c.state).where(
            m.usage.c.message_id == healthy_message)) == "committed"
    assert not await cold.process_one(tenant) and len(calls) == 1
    await assert_usage(case, tenant, 1, 1)


async def test_expired_generic_and_max_recovery_preserve_first_proof_until_capacity_returns(db_case, monkeypatch):
    case = db_case
    tenant, message, _ = await seed(case, idem="fairness-recovery")
    account = UUID(case.a["account_id"])
    monkeypatch.setattr(ir, "EVENTS_PER_ACCOUNT", 1)
    calls = await capture(case, tenant, message, mid="fairness-original-proof", bot="9007199254740993")
    async with tenant_session(case.engine, tenant) as session:
        await session.execute(update(m.outbox).where(m.outbox.c.message_id == message)
            .values(claim_expires_at=func.clock_timestamp() - timedelta(seconds=1)))
        await session.execute(update(dm.owners).where(dm.owners.c.account_id == account)
            .values(expires_at=func.clock_timestamp() - timedelta(seconds=1)))
    before = await proof_state(case, tenant, message)
    unexpected = []
    with_adapter = Worker(case.engine, case.settings,
        max_adapter=adapter(lambda request: unexpected.append(request) or receipt(request)))
    assert not await with_adapter.max_dispatcher.recover_one(tenant)
    assert await proof_state(case, tenant, message) == before
    # Explicit synthetic fixture switch reaches the simulator generic recovery;
    # it does not replace/re-observe the immutable factual proof or dispatch I/O.
    async with tenant_session(case.engine, tenant) as session:
        await session.execute(update(m.accounts).where(m.accounts.c.id == account)
            .values(connector_type="simulator", status="connected"))
    cold = Worker(case.engine, case.settings)
    assert not await cold.recover_one(tenant)
    assert await proof_state(case, tenant, message) == before
    async with tenant_session(case.engine, tenant) as session:
        await session.execute(update(m.accounts).where(m.accounts.c.id == account)
            .values(connector_type="max_bot_api", status="test_connected"))
    monkeypatch.setattr(ir, "EVENTS_PER_ACCOUNT", 2)
    assert await cold.process_one(tenant) and not await cold.process_one(tenant)
    after = await proof_state(case, tenant, message)
    assert after["status"] == "provider_accepted"
    assert after["provider_message_id"] == "fairness-original-proof"
    assert after["usage"] == "committed"
    assert after["attempt"][2]["captured_at"] == before["attempt"][2]["captured_at"]
    assert after["attempt"][2]["projection_pending"] is False
    assert unexpected == [] and len(calls) == 1
    await assert_usage(case, tenant, 0, 1)
