"""Financial blocks fence the reserved period, with actual owned PostgreSQL waits.

Every payment, refund/dispute and MAX adapter below is explicitly synthetic.
Provider truth and signed events use the dedicated fake-provider role, while
send decisions and original-period settlement use the normal runtime role.
"""
import asyncio
from dataclasses import replace
from datetime import timedelta
from functools import partial
from uuid import UUID, uuid4

import httpx
import pytest
from sqlalchemy import func, insert, select, text, update

from messenger_connector_max.text_transport import SendResult
from messenger_platform_api import billing_models as bm, billing_payment_models as pm
from messenger_platform_api import billing_refund_models as rm, connection_models as cm, models as m
from messenger_platform_api.billing_entitlements import financial_period_error, lock_subscription
from messenger_platform_api.connector_ingress import create_connector_app
from messenger_platform_api.db import tenant_session
from messenger_platform_api.max_connections import _encrypt_token
from messenger_platform_api.provider_inbox import issue_connector_credential
from messenger_platform_api.security import utcnow
from messenger_platform_jobs.worker import Worker
from billing_payment_fixture import (
    billing_case as _billing_fixture, checkout, db_case as _database_fixture,
    identity_case as _identity_fixture, payment_case as _payment_fixture, simulate,
)
from test_billing_allocations import observe_guard
from test_max_dispatch import adapter, receipt
from test_provider_inbox import headers as ingress_headers, status_body
from test_send_authorization_races import drain, sender, wait_for_owned_lock

db_case = _database_fixture
identity_case = _identity_fixture
billing_case = _billing_fixture
payment_case = _payment_fixture


@pytest.fixture
async def financial_case(payment_case):
    case = payment_case
    issued = await checkout(case, key="financial-dispatch-funded-period")
    assert issued.status_code == 201
    applied = await simulate(case, issued.json()["id"])
    assert applied.status_code == 200 and applied.json()["state"] == "applied"
    async with tenant_session(case.base.engine, case.tenant) as session:
        await session.execute(update(m.memberships).where(m.memberships.c.id == case.member_id)
            .values(all_accounts=True))
        case.funded_payment = dict((await session.execute(select(pm.attempts).where(
            pm.attempts.c.id == UUID(issued.json()["id"])))).mappings().one())
        case.funded_invoice = dict((await session.execute(select(pm.invoices).where(
            pm.invoices.c.id == case.funded_payment["invoice_id"]))).mappings().one())
    case.funded_period = case.funded_invoice["target_period_id"]
    case.financial_account = UUID(await case.account(case.client))
    # Dispatch does not need a second pair of financial pools or a payment timer.
    case.dispatch_settings = replace(case.settings, billing_fake_enabled=False)
    yield case


async def queue(case, *, key="financial-dispatch-message", account=None):
    account = account or case.financial_account
    body = case.body(str(account))
    body.update(destination={"chat_id": "-9007199254740993"},
        content={"type": "text", "text": "Synthetic integration test"})
    response = await case.client.post("/v1/messages", headers={"Idempotency-Key": key},
        json=body)
    assert response.status_code == 202
    return UUID(response.json()["message_id"])


async def block_funded_period(case):
    dispute = await case.fake_provider.open_dispute(case.funded_payment["provider_object_id"])
    assert dispute["status"] == "opened"
    assert await case.payment_service.process_one(case.tenant)
    async with tenant_session(case.base.engine, case.tenant) as session:
        assert await financial_period_error(session, case.tenant, case.funded_period) == "billing_financial_block"
    return dispute


async def opened_evidence(case):
    dispute = await case.fake_provider.open_dispute(case.funded_payment["provider_object_id"])
    events = await case.fake_provider.pending_events()
    event = next(row for row in events if row["type"] == "dispute.opened"
        and row["body"]["financial_object_id"] == str(dispute["id"]))
    return dispute, event


async def insert_guarded_dispatch_block(session, case, dispute, event):
    """Exact independent provider evidence, inserted by the mutex-owning fixture.

    This narrow helper allows an actual dispatch wait to observe a block at the
    blocking transaction's commit. Controller journal/version/idempotence have
    their own tests; it does not claim to exercise those application effects.
    """
    fact_id = uuid4()
    await session.execute(insert(rm.dispute_facts).values(id=fact_id, tenant_id=case.tenant,
        subscription_id=case.subscription_id, invoice_id=case.funded_invoice["id"],
        payment_attempt_id=case.funded_payment["id"], merchant_id=case.payment_merchant_id,
        provider_dispute_id=dispute["id"], provider_event_id=event["id"], revision=1,
        status="opened", amount_minor=dispute["amount_minor"], currency=dispute["currency"],
        occurred_at=dispute["occurred_at"], synthetic=True))
    await session.execute(insert(rm.financial_blocks).values(id=uuid4(), tenant_id=case.tenant,
        subscription_id=case.subscription_id, invoice_id=case.funded_invoice["id"],
        kind="dispute", dispute_fact_id=fact_id, occurred_at=dispute["occurred_at"], synthetic=True))
    await session.execute(update(bm.subscriptions).where(bm.subscriptions.c.id == case.subscription_id)
        .values(state="suspended", control_version=bm.subscriptions.c.control_version + 1))


async def dispatch_snapshot(case, message_id):
    async with tenant_session(case.base.engine, case.tenant) as session:
        return {
            "message": dict((await session.execute(select(m.messages).where(
                m.messages.c.id == message_id))).mappings().one()),
            "job": dict((await session.execute(select(m.outbox).where(
                m.outbox.c.message_id == message_id))).mappings().one()),
            "usage": dict((await session.execute(select(m.usage).where(
                m.usage.c.message_id == message_id))).mappings().one()),
            "period": dict((await session.execute(select(bm.periods).where(
                bm.periods.c.id == case.funded_period))).mappings().one()),
            "attempts": [dict(row) for row in (await session.execute(select(m.attempts)
                .where(m.attempts.c.message_id == message_id).order_by(m.attempts.c.created_at))).mappings()],
        }


async def bind_max(case, message_id):
    """Reuse an accepted durable send, then bind one verified synthetic MAX owner."""
    account, now = case.financial_account, utcnow()
    async with tenant_session(case.base.engine, case.tenant) as session:
        generation = await session.scalar(select(m.accounts.c.generation).where(m.accounts.c.id == account))
    connection = dict(id=uuid4(), tenant_id=case.tenant, account_id=account,
        attempt_id=uuid4(), generation=generation, provider_bot_id="9007199254740993",
        state="ready", synthetic=True, verification_source="mock_max_get_me",
        contract_version="max-bot-v1", verified_at=now)
    connection["token_ciphertext"] = _encrypt_token(connection,
        "financial-dispatch-synthetic-token", case.settings.encryption_key, "max_bot_connection_v1")
    async with tenant_session(case.base.engine, case.tenant) as session:
        await session.execute(insert(cm.attempts).values(id=connection["attempt_id"], tenant_id=case.tenant,
            account_id=account, generation=generation, actor_user_id=case.users[-1], actor_session_id=uuid4(),
            state="succeeded", synthetic=True, expires_at=now + timedelta(minutes=5), finished_at=now))
        await session.execute(insert(cm.identity_owners).values(provider_bot_id=connection["provider_bot_id"],
            tenant_id=case.tenant, account_id=account))
        await session.execute(insert(cm.connections).values(**connection))
        await session.execute(update(m.accounts).where(m.accounts.c.id == account)
            .values(connector_type="max_bot_api", status="test_connected"))
        await session.execute(update(m.outbox).where(m.outbox.c.message_id == message_id)
            .values(connection_id=connection["id"], generation=generation))
    return connection


async def paid_rollover(case):
    """A distinct independently confirmed renewal, not a rewritten payment fact."""
    async with tenant_session(case.base.engine, case.tenant) as session:
        sub, period, now = await lock_subscription(session, case.tenant)
        boundary = now + timedelta(seconds=1)
        await session.execute(update(bm.periods).where(bm.periods.c.id == period["id"]).values(ends_at=boundary))
        version = sub["control_version"]
    issued = await checkout(case, version=version, mode="renewal", key="financial-dispatch-independent-renewal")
    assert issued.status_code == 201
    result = await simulate(case, issued.json()["id"])
    assert result.status_code == 200 and result.json()["payment_status"] == "paid"

    async def reach_boundary():
        async with tenant_session(case.base.engine, case.tenant) as session:
            while await session.scalar(select(func.clock_timestamp())) <= boundary:
                await asyncio.sleep(.01)

    await asyncio.wait_for(reach_boundary(), 3)
    await case.payment_service.process_one(case.tenant)
    async with tenant_session(case.base.engine, case.tenant) as session:
        sub = dict((await session.execute(select(bm.subscriptions))).mappings().one())
        assert sub["state"] == "active" and sub["current_period_id"] != case.funded_period
        return sub


@pytest.mark.parametrize("connector", ["simulator", "max"])
async def test_offline_future_work_is_canceled_without_connector_adapter(financial_case, connector):
    case = financial_case
    message_id = await queue(case)
    if connector == "max":
        await bind_max(case, message_id)
    async with tenant_session(case.base.engine, case.tenant) as session:
        await session.execute(update(m.accounts).where(m.accounts.c.id == case.financial_account)
            .values(status="disconnected"))
        await session.execute(update(m.messages).where(m.messages.c.id == message_id)
            .values(not_before=utcnow() + timedelta(hours=1), expires_at=utcnow() + timedelta(hours=2)))
    await block_funded_period(case)
    worker = Worker(case.base.engine, case.dispatch_settings)
    assert await worker.process_one(case.tenant)
    assert not await worker.process_one(case.tenant)
    saved = await dispatch_snapshot(case, message_id)
    assert saved["message"]["status"] == "failed" and saved["message"]["error_code"] == "billing_financial_block"
    assert saved["job"]["state"] == "done" and saved["attempts"] == []
    assert saved["usage"]["state"] == "released" and saved["usage"]["billing_period_id"] == case.funded_period
    assert saved["period"]["reserved"] == saved["period"]["committed"] == 0


async def test_cancellation_batch_is_bounded_and_idempotent(financial_case):
    case = financial_case
    identifiers = [await queue(case, key=f"financial-batch-{index}") for index in range(3)]
    await block_funded_period(case)
    worker = Worker(case.base.engine, case.dispatch_settings)
    assert await worker.cancel_financially_blocked(case.tenant, limit=2) == 2
    async with tenant_session(case.base.engine, case.tenant) as session:
        assert await session.scalar(select(func.count()).select_from(m.usage).where(m.usage.c.state == "reserved")) == 1
        assert await session.scalar(select(func.count()).select_from(m.events).where(
            m.events.c.event_type == "message.status_changed")) == 2
    assert await worker.cancel_financially_blocked(case.tenant, limit=2) == 1
    assert await worker.cancel_financially_blocked(case.tenant, limit=2) == 0
    saved = [await dispatch_snapshot(case, identifier) for identifier in identifiers]
    assert all(row["usage"]["state"] == "released" for row in saved)


async def test_prepared_max_cancels_exact_attempt_with_normal_worker_and_no_http(financial_case):
    case, calls = financial_case, []
    message_id = await queue(case)
    await bind_max(case, message_id)
    injected = Worker(case.base.engine, case.dispatch_settings,
        max_adapter=adapter(lambda request: calls.append(request) or receipt(request)))
    dispatcher = injected.max_dispatcher
    first = await dispatcher.claim_one(case.tenant)
    assert first is not None and first is not True, (await dispatch_snapshot(case, message_id))["message"]["error_code"]
    async with tenant_session(case.base.engine, case.tenant) as session:
        await session.execute(update(m.outbox).where(m.outbox.c.message_id == message_id)
            .values(claim_expires_at=utcnow() - timedelta(seconds=1)))
    assert await dispatcher.recover_one(case.tenant)
    second = await dispatcher.claim_one(case.tenant)
    assert first.attempt_id != second.attempt_id and await dispatcher.prepare_dispatch(second)
    await block_funded_period(case)
    normal = Worker(case.base.engine, case.dispatch_settings)
    assert await normal.process_one(case.tenant)
    assert await dispatcher.start_dispatch(second) is None and calls == []
    saved = await dispatch_snapshot(case, message_id)
    attempts = {row["id"]: row for row in saved["attempts"]}
    assert attempts[first.attempt_id]["status"] == "abandoned_before_dispatch"
    assert attempts[second.attempt_id]["status"] == "failed"
    assert attempts[second.attempt_id]["dispatch_phase"] == "prepared"
    assert saved["usage"]["state"] == "released" and saved["period"]["reserved"] == 0


async def test_old_block_does_not_impair_independently_paid_current_period(financial_case):
    case = financial_case
    old_message = await queue(case, key="financial-old-period")
    independent = await paid_rollover(case)
    new_message = await queue(case, key="financial-new-period")
    await block_funded_period(case)
    async with tenant_session(case.base.engine, case.tenant) as session:
        saved = dict((await session.execute(select(bm.subscriptions))).mappings().one())
        assert saved == independent
        assert await financial_period_error(session, case.tenant, independent["current_period_id"]) is None
    worker = Worker(case.base.engine, case.dispatch_settings)
    assert await worker.process_one(case.tenant)  # Release only P1's queued reserve.
    assert await worker.process_one(case.tenant)  # P2 remains eligible to send.
    assert not await worker.process_one(case.tenant)
    assert (await dispatch_snapshot(case, old_message))["usage"]["state"] == "released"
    assert (await dispatch_snapshot(case, new_message))["message"]["status"] == "provider_accepted"
    async with tenant_session(case.base.engine, case.tenant) as session:
        quota = (await session.execute(select(m.quotas))).mappings().one()
        assert quota["current_billing_period_id"] == independent["current_period_id"]
        assert (quota["reserved"], quota["committed"]) == (0, 1)
        assert await session.scalar(select(m.usage.c.billing_period_id).where(
            m.usage.c.message_id == old_message)) == case.funded_period


@pytest.mark.parametrize("phase", ["queued", "prepared"])
async def test_old_max_period_block_fences_with_active_independently_paid_current_period(financial_case, phase):
    case, calls = financial_case, []
    message_id = await queue(case)
    await bind_max(case, message_id)
    dispatcher = Worker(case.base.engine, case.dispatch_settings,
        max_adapter=adapter(lambda request: calls.append(request) or receipt(request))).max_dispatcher
    if phase == "prepared":
        claim = await dispatcher.claim_one(case.tenant)
        assert await dispatcher.prepare_dispatch(claim)
    independent = await paid_rollover(case)
    await block_funded_period(case)
    if phase == "prepared":
        assert await dispatcher.start_dispatch(claim) is None
    else:
        assert await dispatcher.claim_one(case.tenant) is True
    saved = await dispatch_snapshot(case, message_id)
    assert saved["message"]["error_code"] == "billing_financial_block" and calls == []
    assert saved["usage"]["state"] == "released" and saved["usage"]["billing_period_id"] == case.funded_period
    async with tenant_session(case.base.engine, case.tenant) as session:
        assert dict((await session.execute(select(bm.subscriptions))).mappings().one()) == independent


async def test_started_marker_commits_before_waiting_financial_block_then_late_result_settles(financial_case, monkeypatch):
    case = financial_case
    message_id = await queue(case)
    await bind_max(case, message_id)
    dispatcher = Worker(case.base.engine, case.dispatch_settings, max_adapter=adapter(receipt)).max_dispatcher
    claim = await dispatcher.claim_one(case.tenant)
    original = dispatcher._prepared
    entered, resume, owned = asyncio.Event(), asyncio.Event(), {}
    paused = False

    async def held_preparation(session, current_claim):
        nonlocal paused
        prepared = await original(session, current_claim)
        if prepared is not None and not paused:
            paused = True
            owned["pid"] = await session.scalar(text("SELECT pg_backend_pid()"))
            entered.set()
            await resume.wait()
        return prepared

    monkeypatch.setattr(dispatcher, "_prepared", held_preparation)
    waiting, backend = observe_guard(monkeypatch)
    started = asyncio.create_task(dispatcher.start_dispatch(claim))
    financial = None
    try:
        await asyncio.wait_for(entered.wait(), 5)
        await case.fake_provider.open_dispute(case.funded_payment["provider_object_id"])
        financial = asyncio.create_task(sender(case.payment_service.process_one(case.tenant)))
        await wait_for_owned_lock(case.base.admin, waiting, backend, owned["pid"])
        resume.set()
        assert await asyncio.wait_for(started, 5)
        assert await asyncio.wait_for(financial, 5)
    finally:
        resume.set()
        await drain(started)
        if financial:
            await drain(financial)
    normal = Worker(case.base.engine, case.dispatch_settings)
    assert await normal.cancel_financially_blocked(case.tenant) == 0
    assert await dispatcher.record_result(claim, SendResult("provider_accepted",
        provider_message_id="started-before-financial-block", occurred_at=utcnow()))
    saved = await dispatch_snapshot(case, message_id)
    assert saved["job"]["dispatch_phase"] == "started" and saved["message"]["status"] == "provider_accepted"
    assert saved["usage"]["state"] == "committed" and saved["usage"]["billing_period_id"] == case.funded_period
    assert (saved["period"]["reserved"], saved["period"]["committed"]) == (0, 1)


@pytest.mark.parametrize("outcome", ["provider_accepted", "failed", "outcome_unknown"])
async def test_started_max_preserves_original_result_and_reserve_after_block(financial_case, outcome):
    case = financial_case
    message_id = await queue(case)
    await bind_max(case, message_id)
    dispatcher = Worker(case.base.engine, case.dispatch_settings,
        max_adapter=adapter(receipt)).max_dispatcher
    claim = await dispatcher.claim_one(case.tenant)
    assert await dispatcher.start_dispatch(claim)
    await block_funded_period(case)
    normal = Worker(case.base.engine, case.dispatch_settings)
    assert await normal.cancel_financially_blocked(case.tenant) == 0
    result = SendResult(outcome, provider_message_id="late-financial-mid" if outcome == "provider_accepted" else None,
        occurred_at=utcnow() if outcome == "provider_accepted" else None,
        error_code="provider_request_rejected" if outcome == "failed" else
            "provider_response_uncertain" if outcome == "outcome_unknown" else None)
    assert await dispatcher.record_result(claim, result)
    assert not await dispatcher.record_result(claim, result)
    assert await normal.cancel_financially_blocked(case.tenant) == 0
    saved = await dispatch_snapshot(case, message_id)
    assert saved["message"]["status"] == outcome and saved["job"]["dispatch_phase"] == "started"
    assert saved["usage"]["billing_period_id"] == case.funded_period
    assert saved["usage"]["state"] == {
        "provider_accepted": "committed", "failed": "released", "outcome_unknown": "reserved"}[outcome]
    assert saved["period"]["committed"] == int(outcome == "provider_accepted")
    assert saved["period"]["reserved"] == int(outcome == "outcome_unknown")


async def test_partial_refund_keeps_dispatch_but_cumulative_full_refund_cancels(financial_case):
    case = financial_case
    partial_message = await queue(case, key="partial-refund-still-eligible")
    total = case.funded_invoice["amount_minor"]
    partial_amount = total // 2
    assert 0 < partial_amount < total
    for index, amount in enumerate((partial_amount, total - partial_amount)):
        async with tenant_session(case.base.engine, case.tenant) as session:
            version = await session.scalar(select(bm.subscriptions.c.control_version))
        issued = await case.client.post("/v1/billing/refunds", headers={"Idempotency-Key": f"dispatch-refund-{index}"},
            json={"expected_version": version, "payment_attempt_id": str(case.funded_payment["id"]),
                "amount_minor": amount})
        assert issued.status_code == 201
        confirmed = await case.client.post(f"/v1/billing/refunds/{issued.json()['id']}/simulate",
            json={"outcome": "succeeded"})
        assert confirmed.status_code == 200
        worker = Worker(case.base.engine, case.dispatch_settings)
        if index == 0:
            async with tenant_session(case.base.engine, case.tenant) as session:
                assert await financial_period_error(session, case.tenant, case.funded_period) is None
                assert await session.scalar(select(bm.subscriptions.c.state)) == "active"
            assert await worker.process_one(case.tenant)
            assert (await dispatch_snapshot(case, partial_message))["usage"]["state"] == "committed"
            full_message = await queue(case, key="full-refund-ineligible")
        else:
            assert await worker.process_one(case.tenant)
            assert (await dispatch_snapshot(case, full_message))["message"]["error_code"] == "billing_financial_block"
    async with tenant_session(case.base.engine, case.tenant) as session:
        assert await session.scalar(select(func.count()).select_from(rm.refund_facts)) == 2
        assert await session.scalar(select(func.count()).select_from(rm.financial_blocks)) == 1
        assert await session.scalar(select(bm.periods.c.committed).where(bm.periods.c.id == case.funded_period)) == 1


@pytest.mark.parametrize("impairment", ["full_refund", "dispute"])
async def test_current_financial_hold_rejects_fresh_admission_and_retains_accepted_replay(financial_case, impairment):
    case = financial_case
    message_id = await queue(case, key="financial-durable-admission")
    if impairment == "dispute":
        await block_funded_period(case)
    else:
        async with tenant_session(case.base.engine, case.tenant) as session:
            version = await session.scalar(select(bm.subscriptions.c.control_version))
        issued = await case.client.post("/v1/billing/refunds", headers={"Idempotency-Key": "admission-full-refund"},
            json={"expected_version": version, "payment_attempt_id": str(case.funded_payment["id"]),
                  "amount_minor": case.funded_invoice["amount_minor"]})
        assert issued.status_code == 201
        confirmed = await case.client.post(f"/v1/billing/refunds/{issued.json()['id']}/simulate", json={"outcome": "succeeded"})
        assert confirmed.status_code == 200
    before = await dispatch_snapshot(case, message_id)
    async with tenant_session(case.base.engine, case.tenant) as session:
        counts = {table.name: await session.scalar(select(func.count()).select_from(table))
                  for table in (m.messages, m.outbox, m.usage)}
    body = case.body(str(case.financial_account))
    body.update(destination={"chat_id": "-9007199254740993"}, content={"type": "text", "text": "Synthetic integration test"})
    denied = await case.client.post("/v1/messages", headers={"Idempotency-Key": "financial-fresh-admission"}, json=body)
    assert denied.status_code == 409 and denied.json()["error"]["code"] == "billing_suspended"
    replay = await case.client.post("/v1/messages", headers={"Idempotency-Key": "financial-durable-admission"}, json=body)
    assert replay.status_code == 202 and UUID(replay.json()["message_id"]) == message_id
    assert await dispatch_snapshot(case, message_id) == before
    async with tenant_session(case.base.engine, case.tenant) as session:
        assert {table.name: await session.scalar(select(func.count()).select_from(table))
                for table in (m.messages, m.outbox, m.usage)} == counts


async def test_unknown_reservation_survives_block_until_deduplicated_late_proof(financial_case):
    case = financial_case
    message_id = await queue(case)
    worker = Worker(case.base.engine, case.dispatch_settings)
    claim = await worker.claim_one(case.tenant)
    async with tenant_session(case.base.engine, case.tenant) as session:
        await worker.finish(session, claim["message"], "outcome_unknown", error_code="worker_lost_after_claim")
    await block_funded_period(case)
    assert await worker.cancel_financially_blocked(case.tenant) == 0
    before = await dispatch_snapshot(case, message_id)
    assert before["usage"]["state"] == "reserved" and before["period"]["reserved"] == 1
    grant = await issue_connector_credential(case.base.engine, case.dispatch_settings,
        tenant_id=case.tenant, account_id=case.financial_account, generation=claim["generation"])
    body = status_body({"operation_id": str(before["message"]["operation_id"])},
        event_id="financial-block-late-synthetic-proof", status="provider_accepted")
    body["provider_chat_id"] = before["message"]["chat_id"]
    app = create_connector_app(case.dispatch_settings, case.base.engine)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://internal.local") as client:
        responses = await asyncio.gather(*(client.post("/internal/v1/provider-events",
            headers=ingress_headers(grant), json=body) for _ in range(4)))
        assert {response.status_code for response in responses} == {202}
        assert len({response.json()["receipt_id"] for response in responses}) == 1
    saved = await dispatch_snapshot(case, message_id)
    assert saved["message"]["status"] == "provider_accepted"
    assert saved["usage"]["state"] == "committed" and saved["usage"]["billing_period_id"] == case.funded_period
    assert (saved["period"]["reserved"], saved["period"]["committed"]) == (0, 1)
    async with tenant_session(case.base.engine, case.tenant) as session:
        assert await session.scalar(select(bm.subscriptions.c.state)) == "suspended"


@pytest.mark.parametrize("stage", ["simulator_claim", "simulator_process", "max_claim", "max_prepared"])
async def test_dispatch_final_fence_sees_block_committed_during_guard_wait(financial_case, monkeypatch, stage):
    case = financial_case
    message_id = await queue(case)
    calls = []
    if stage.startswith("max"):
        await bind_max(case, message_id)
        worker = Worker(case.base.engine, case.dispatch_settings,
            max_adapter=adapter(lambda request: calls.append(request) or receipt(request)))
        if stage == "max_prepared":
            claim = await worker.max_dispatcher.claim_one(case.tenant)
            dispatch = partial(worker.max_dispatcher.start_dispatch, claim)
        else:
            dispatch = partial(worker.max_dispatcher.claim_one, case.tenant)
    else:
        worker = Worker(case.base.engine, case.dispatch_settings)
        if stage == "simulator_process":
            claimed = await worker.claim_one(case.tenant)
            assert not claimed["completed"]
            assert await worker.cancel_financially_blocked(case.tenant) == 0

            class ResumeClaim(Worker):
                async def claim_one(self, tenant_id):
                    return claimed

            resumed = ResumeClaim(case.base.engine, case.dispatch_settings)
            dispatch = partial(resumed.process_one, case.tenant)
        else:
            dispatch = partial(worker.claim_one, case.tenant)
    dispute, event = await opened_evidence(case)
    waiting, backend = observe_guard(monkeypatch)
    task = None
    try:
        async with tenant_session(case.base.engine, case.tenant) as blocker:
            await blocker.execute(select(bm.subscriptions.c.id).with_for_update())
            blocker_pid = await blocker.scalar(text("SELECT pg_backend_pid()"))
            task = asyncio.create_task(sender(dispatch()))
            await wait_for_owned_lock(case.base.admin, waiting, backend, blocker_pid)
            await insert_guarded_dispatch_block(blocker, case, dispute, event)
        await asyncio.wait_for(task, 5)
    finally:
        if task:
            await drain(task)
    saved = await dispatch_snapshot(case, message_id)
    assert saved["message"]["error_code"] == "billing_financial_block"
    assert saved["usage"]["state"] == "released" and saved["period"]["committed"] == 0
    assert calls == []


@pytest.mark.parametrize("limit", [True, 0, -1, 101, "10"])
async def test_financial_cancellation_limit_is_strict_without_database(limit):
    with pytest.raises(ValueError, match="financial cancellation batch"):
        await Worker.cancel_financially_blocked(None, uuid4(), limit=limit)
