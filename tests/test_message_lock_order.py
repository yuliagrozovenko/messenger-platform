"""Barrier-driven PostgreSQL regressions for send/recovery lock inversions."""
import asyncio
from contextvars import ContextVar
from datetime import timedelta
from uuid import UUID, uuid4

import pytest
from sqlalchemy import func, insert, select, text, update
from sqlalchemy.ext.asyncio import AsyncSession

from messenger_contracts.simulator import DeterministicSimulator
from messenger_platform_api import models as m
from messenger_platform_api.db import tenant_session
from messenger_platform_api.provider_inbox import ReceiptProof, StatusReceipt, ingest_event, issue_connector_credential
from messenger_platform_api.security import create_api_key, utcnow
from messenger_platform_jobs.worker import Worker
from test_postgres import db_case as _database_fixture, allocate_fixture_account

db_case = _database_fixture
actor = ContextVar('lock_test_actor', default='fixture')


async def as_actor(name, awaitable):
    token = actor.set(name)
    try:
        return await awaitable
    finally:
        actor.reset(token)


@pytest.mark.parametrize('same_account', [True, False])
async def test_api_acceptance_and_worker_finishing_cannot_invert_quota_account_locks(db_case, monkeypatch, same_account):
    case = db_case
    initial = await case.client.post('/v1/messages', headers=case.headers(idem='initial'), json=case.body())
    assert initial.status_code == 202
    admission_account = UUID(case.a['account_id'])
    admission_headers = case.headers(idem='during-worker')
    if not same_account:
        admission_account = uuid4()
        async with tenant_session(case.engine, UUID(case.a['tenant_id'])) as session:
            await session.execute(insert(m.accounts).values(id=admission_account, tenant_id=UUID(case.a['tenant_id']),
                name='Synthetic parallel admission', connector_type='simulator', status='connected'))
            await allocate_fixture_account(session, UUID(case.a['tenant_id']), admission_account)
            await session.execute(update(m.api_keys).values(account_ids=[UUID(case.a['account_id']), admission_account]))
            key_id = uuid4()
            token, verifier = create_api_key(UUID(case.a['tenant_id']), key_id)
            await session.execute(insert(m.api_keys).values(id=key_id, tenant_id=UUID(case.a['tenant_id']),
                verifier=verifier, prefix=key_id.hex[:12], account_ids=[admission_account],
                actions=['messages:send'], expires_at=utcnow()+timedelta(hours=1)))
            # Separate authority rows ensure this test reaches the shared billing
            # guard instead of waiting at the newly fenced worker key read.
            admission_headers = {'Authorization': 'Bearer '+token, 'Idempotency-Key': 'during-worker'}
    quota_held, release_api, worker_quota_attempted = asyncio.Event(), asyncio.Event(), asyncio.Event()
    execute = AsyncSession.execute

    async def controlled_execute(session, statement, *args, **kwargs):
        sql = str(statement)
        if actor.get() == 'worker' and sql.startswith('SELECT billing_subscriptions.') and 'FOR ' in sql:
            worker_quota_attempted.set()
        result = await execute(session, statement, *args, **kwargs)
        if actor.get() == 'api' and sql.startswith('UPDATE workspace_quotas '):
            quota_held.set()
            await release_api.wait()
        return result

    monkeypatch.setattr(AsyncSession, 'execute', controlled_execute)
    acceptance = asyncio.create_task(as_actor('api', case.client.post('/v1/messages',
        headers=admission_headers, json=case.body(account_id=str(admission_account)))))
    await asyncio.wait_for(quota_held.wait(), timeout=5)
    worker = Worker(case.engine, case.settings)
    processing = asyncio.create_task(as_actor('worker', worker.process_one(UUID(case.a['tenant_id']))))
    attempted = asyncio.create_task(worker_quota_attempted.wait())
    try:
        # Before the fix, the worker acquired account FOR UPDATE and waited for
        # quota while API held quota and was about to insert an account FK.
        # With account-first API admission, SKIP LOCKED yields for the same
        # account; a different account safely waits at the subscription guard
        # before touching the shared quota projection and its period ledger.
        done, _ = await asyncio.wait({processing, attempted}, timeout=5, return_when=asyncio.FIRST_COMPLETED)
        assert done
    finally:
        release_api.set()
        attempted.cancel()
    accepted, _ = await asyncio.wait_for(asyncio.gather(acceptance, processing), timeout=5)
    assert accepted.status_code == 202
    # Process both accepted messages after the intentional overlap. No accepted
    # command may be lost into outcome_unknown because of an avoidable DB cycle.
    while await worker.process_one(UUID(case.a['tenant_id'])):
        pass
    async with tenant_session(case.engine, UUID(case.a['tenant_id'])) as session:
        statuses = (await session.execute(select(m.messages.c.status))).scalars().all()
        assert statuses == ['provider_accepted', 'provider_accepted']
        assert await session.scalar(select(m.quotas.c.committed)) == 2
        assert await session.scalar(select(m.quotas.c.reserved)) == 0


async def test_recovery_and_provider_receipt_use_same_account_outbox_message_order(db_case, monkeypatch):
    case = db_case
    accepted = (await case.client.post('/v1/messages', headers=case.headers(), json=case.body())).json()
    tenant, account = UUID(case.a['tenant_id']), UUID(case.a['account_id'])
    worker = Worker(case.engine, case.settings)
    grant = await issue_connector_credential(case.engine, case.settings, tenant_id=tenant, account_id=account, generation=1)
    await worker.claim_one(tenant)
    async with tenant_session(case.engine, tenant) as session:
        await session.execute(update(m.outbox).values(claim_expires_at=utcnow() - timedelta(seconds=1)))
    recovery_holds_job, release_recovery, receipt_backend_known = asyncio.Event(), asyncio.Event(), asyncio.Event()
    backend = {}
    execute = AsyncSession.execute

    async def controlled_execute(session, statement, *args, **kwargs):
        sql = str(statement)
        if actor.get() == 'receipt' and sql.startswith('SELECT messenger_accounts.') and 'FOR UPDATE' in sql:
            backend['pid'] = (await execute(session, text('SELECT pg_backend_pid()'))).scalar_one()
            receipt_backend_known.set()
        result = await execute(session, statement, *args, **kwargs)
        if actor.get() == 'recovery' and sql.startswith('SELECT outbox_jobs.') and 'FOR UPDATE' in sql:
            recovery_holds_job.set()
            await release_recovery.wait()
        return result

    monkeypatch.setattr(AsyncSession, 'execute', controlled_execute)
    recovery = asyncio.create_task(as_actor('recovery', worker.recover_one(tenant)))
    await asyncio.wait_for(recovery_holds_job.wait(), timeout=5)
    receipt = StatusReceipt(provider_event_id='recovery-overlap', provider_message_id='provider-id',
        provider_chat_id='same-provider-chat-id', occurred_at=utcnow(), command_id=UUID(accepted['operation_id']),
        status='delivered', evidence=ReceiptProof(kind='simulator_fixture', provider_status='delivered', reference='fixture'))
    ingestion = asyncio.create_task(as_actor('receipt', ingest_event(case.engine, case.settings, grant['token'], receipt)))
    try:
        await asyncio.wait_for(receipt_backend_known.wait(), timeout=5)

        async def wait_for_actual_pg_lock():
            async with case.admin.connect() as connection:
                while True:
                    waiting = await connection.scalar(text('SELECT wait_event_type FROM pg_stat_activity WHERE pid=:pid'), backend)
                    if waiting == 'Lock':
                        return
                    await asyncio.sleep(0.01)

        # No timing guess: PostgreSQL confirms the second transaction is waiting.
        # Old recovery holds outbox while receipt holds account/message: deadlock.
        # Correct recovery holds account first, so receipt waits before any child lock.
        await asyncio.wait_for(wait_for_actual_pg_lock(), timeout=5)
    finally:
        release_recovery.set()
    recovered, result = await asyncio.wait_for(asyncio.gather(recovery, ingestion), timeout=5)
    assert recovered is True and result['state'] == 'processed'
    async with tenant_session(case.engine, tenant) as session:
        assert await session.scalar(select(m.messages.c.status)) == 'delivered'
        assert await session.scalar(select(m.usage.c.state)) == 'committed'
        assert await session.scalar(select(m.quotas.c.committed)) == 1
        assert await session.scalar(select(m.quotas.c.reserved)) == 0


@pytest.mark.parametrize('recover_before_resume', [False, True])
async def test_stale_claim_does_not_execute_after_expiry_or_recovery(db_case, recover_before_resume):
    case = db_case
    await case.client.post('/v1/messages', headers=case.headers(), json=case.body())
    tenant = UUID(case.a['tenant_id'])
    claimed, resume = asyncio.Event(), asyncio.Event()

    class ObservedSimulator(DeterministicSimulator):
        calls = 0

        def execute(self, *args, **kwargs):
            self.calls += 1
            return super().execute(*args, **kwargs)

    class PausedWorker(Worker):
        async def claim_one(self, tenant_id):
            claim = await super().claim_one(tenant_id)
            claimed.set()
            await resume.wait()
            return claim

    simulator = ObservedSimulator()
    processing = asyncio.create_task(PausedWorker(case.engine, case.settings, simulator=simulator).process_one(tenant))
    await asyncio.wait_for(claimed.wait(), timeout=5)
    try:
        async with tenant_session(case.engine, tenant) as session:
            await session.execute(update(m.outbox).values(claim_expires_at=utcnow() - timedelta(seconds=1)))
        if recover_before_resume:
            assert await Worker(case.engine, case.settings).recover_one(tenant)
    finally:
        resume.set()
    assert await asyncio.wait_for(processing, timeout=5)
    assert simulator.calls == 0
    async with tenant_session(case.engine, tenant) as session:
        assert await session.scalar(select(m.messages.c.status)) == 'outcome_unknown'
        assert await session.scalar(select(m.outbox.c.state)) == 'quarantined'
        assert await session.scalar(select(m.usage.c.state)) == 'reserved'


@pytest.mark.parametrize('status,ledger_state,committed', [('delivered', 'committed', 1), ('failed', 'released', 0)])
async def test_receipt_resolves_claim_before_paused_worker_without_another_dispatch(db_case, status, ledger_state, committed):
    case = db_case
    accepted = (await case.client.post('/v1/messages', headers=case.headers(), json=case.body())).json()
    tenant, account = UUID(case.a['tenant_id']), UUID(case.a['account_id'])
    grant = await issue_connector_credential(case.engine, case.settings, tenant_id=tenant, account_id=account, generation=1)
    claimed, resume = asyncio.Event(), asyncio.Event()

    class ObservedSimulator(DeterministicSimulator):
        calls = 0

        def execute(self, *args, **kwargs):
            self.calls += 1
            return super().execute(*args, **kwargs)

    class PausedWorker(Worker):
        async def claim_one(self, tenant_id):
            claim = await super().claim_one(tenant_id)
            claimed.set()
            await resume.wait()
            return claim

    simulator = ObservedSimulator()
    processing = asyncio.create_task(PausedWorker(case.engine, case.settings, simulator=simulator).process_one(tenant))
    await asyncio.wait_for(claimed.wait(), timeout=5)
    try:
        receipt = StatusReceipt(provider_event_id='receipt-during-claim', provider_message_id='provider-id',
            provider_chat_id='same-provider-chat-id', occurred_at=utcnow(), command_id=UUID(accepted['operation_id']),
            status=status, evidence=ReceiptProof(kind='simulator_fixture', provider_status=status, reference='fixture'))
        result = await ingest_event(case.engine, case.settings, grant['token'], receipt)
        assert result['state'] == 'processed'
    finally:
        resume.set()
    assert await asyncio.wait_for(processing, timeout=5)
    assert simulator.calls == 0
    async with tenant_session(case.engine, tenant) as session:
        assert await session.scalar(select(m.messages.c.status)) == status
        assert await session.scalar(select(m.outbox.c.state)) == 'done'
        assert await session.scalar(select(m.attempts.c.status)) == status
        assert await session.scalar(select(m.usage.c.state)) == ledger_state
        assert await session.scalar(select(m.quotas.c.committed)) == committed
        assert await session.scalar(select(m.quotas.c.reserved)) == 0
        assert await session.scalar(select(func.count()).select_from(m.events)) == 1
        assert await session.scalar(select(func.count()).select_from(m.attempts)) == 1


async def test_readiness_is_rechecked_after_waiting_for_account_admission_lock(db_case, monkeypatch):
    case = db_case
    tenant = UUID(case.a['tenant_id'])
    waiting = asyncio.Event()
    execute = AsyncSession.execute

    async def controlled_execute(session, statement, *args, **kwargs):
        sql = str(statement)
        if actor.get() == 'api' and sql.startswith('SELECT messenger_accounts.') and 'FOR UPDATE' in sql:
            waiting.set()
        return await execute(session, statement, *args, **kwargs)

    monkeypatch.setattr(AsyncSession, 'execute', controlled_execute)
    async with tenant_session(case.engine, tenant) as blocker:
        await blocker.execute(select(m.accounts).with_for_update(key_share=True))
        acceptance = asyncio.create_task(as_actor('api', case.client.post('/v1/messages', headers=case.headers(), json=case.body())))
        await asyncio.wait_for(waiting.wait(), timeout=5)
        await blocker.execute(update(m.accounts).values(status='disconnected'))
    result = await asyncio.wait_for(acceptance, timeout=5)
    assert result.status_code == 409 and result.json()['error']['code'] == 'account_not_ready'
    async with tenant_session(case.engine, tenant) as session:
        assert await session.scalar(select(m.quotas.c.reserved)) == 0
