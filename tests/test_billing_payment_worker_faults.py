"""Expected payment failures stay separate from durable synthetic messaging."""
from types import SimpleNamespace
from traceback import format_exception
from uuid import UUID, uuid4

import pytest
from sqlalchemy import func, select, update
from sqlalchemy.exc import (DBAPIError, DataError, IntegrityError, InternalError,
    NotSupportedError, ProgrammingError, TimeoutError as DatabasePoolTimeout)

from messenger_platform_api import billing_payment_models as pm, models as m
from messenger_platform_api.billing_fake_provider import PaymentProviderError
from messenger_platform_api.billing_payment_ingress import PaymentIngressError
from messenger_platform_api.db import tenant_session
from messenger_platform_jobs import worker as worker_module
from messenger_platform_jobs.worker import Worker
from billing_payment_fixture import (payment_case as _payment_fixture, billing_case as _billing_fixture,
    identity_case as _identity_fixture, db_case as _database_fixture)

payment_case = _payment_fixture
billing_case = _billing_fixture
identity_case = _identity_fixture
db_case = _database_fixture
PRIVATE_FAULT = 'SENSITIVE_PRIVATE_PAYMENT_CONTEXT'


def controlled_clock(monkeypatch):
    """Replace only the worker's clock reference; asyncio's clock stays real."""
    clock = SimpleNamespace(now=100.0)
    original_time = worker_module.time.time
    monkeypatch.setattr(worker_module, 'time', SimpleNamespace(monotonic=lambda: clock.now, time=original_time))
    return clock


async def revoke_owned_merchant(case):
    async with case.base.admin.begin() as connection:
        await connection.execute(update(pm.merchants).where(pm.merchants.c.id == case.payment_merchant_id)
            .values(revoked_at=func.clock_timestamp()))


async def test_revoked_payment_merchant_does_not_block_queued_simulator_and_does_not_hot_retry(payment_case, monkeypatch, capsys):
    case = payment_case
    async with tenant_session(case.base.engine, case.tenant) as session:
        await session.execute(update(m.memberships).where(m.memberships.c.id == case.member_id).values(all_accounts=True))
    account = await case.account(case.client)
    queued = await case.client.post('/v1/messages', headers={'Idempotency-Key': 'payment-fault-simulator'}, json=case.body(account))
    assert queued.status_code == 202
    message_id = UUID(queued.json()['message_id'])
    clock = controlled_clock(monkeypatch)
    worker = Worker(case.base.engine, case.settings)
    service = worker.billing_payment_service
    assert service is not None
    attempts = []
    reconcile = service.reconcile_tenant

    async def observed(tenant_id):
        attempts.append(tenant_id)
        return await reconcile(tenant_id)

    monkeypatch.setattr(service, 'reconcile_tenant', observed)
    try:
        await service.initialize()
        await revoke_owned_merchant(case)
        capsys.readouterr()
        assert not await worker.maintain_payments(case.tenant)
        assert attempts == [case.tenant]
        assert worker._payment_maintenance_due[case.tenant] == clock.now + 5
        for _ in range(3):
            assert not await worker.maintain_payments(case.tenant)
        assert attempts == [case.tenant]
        diagnostic = capsys.readouterr()
        assert diagnostic.out == 'jobs payment_unavailable; bounded retry\n' and diagnostic.err == ''
        # The ordinary jobs turn continues after the payment boundary returns
        # False: simulator dispatch and the original-period quota still commit.
        assert await worker.process_one(case.tenant)
        async with tenant_session(case.base.engine, case.tenant) as session:
            assert await session.scalar(select(m.messages.c.status).where(m.messages.c.id == message_id)) == 'provider_accepted'
            assert await session.scalar(select(m.usage.c.state).where(m.usage.c.message_id == message_id)) == 'committed'
            quota = (await session.execute(select(m.quotas))).mappings().one()
            assert (quota['reserved'], quota['committed']) == (0, 1)
        assert not await worker.process_one(case.tenant)
        # Retry is enabled at a finite deadline, with no guessed race sleep.
        clock.now += 6
        assert not await worker.maintain_payments(case.tenant)
        assert attempts == [case.tenant, case.tenant]
    finally:
        await service.close()


async def test_revoked_owned_merchant_once_mode_returns_fixed_failure_and_backoff(payment_case, monkeypatch, capsys):
    case = payment_case
    clock = controlled_clock(monkeypatch)
    worker = Worker(case.base.engine, case.settings)
    service = worker.billing_payment_service
    assert service is not None
    try:
        await service.initialize()
        await revoke_owned_merchant(case)
        capsys.readouterr()
        with pytest.raises(RuntimeError, match='^jobs payment_unavailable$') as rejected:
            await worker.maintain_payments(case.tenant, raise_on_failure=True)
        assert rejected.value.__cause__ is None and rejected.value.__suppress_context__
        assert worker._payment_maintenance_due[case.tenant] == clock.now + 5
        diagnostic = capsys.readouterr()
        assert diagnostic.out == 'jobs payment_unavailable; bounded retry\n' and diagnostic.err == ''
    finally:
        await service.close()


EXPECTED_FAULTS = [
    pytest.param(lambda: PaymentProviderError(PRIVATE_FAULT), id='provider_domain'),
    pytest.param(lambda: PaymentIngressError(PRIVATE_FAULT), id='ingress_domain'),
    pytest.param(lambda: DBAPIError(None, None, RuntimeError(PRIVATE_FAULT)), id='database'),
    pytest.param(lambda: DatabasePoolTimeout(PRIVATE_FAULT), id='pool_timeout'),
    pytest.param(lambda: TimeoutError(PRIVATE_FAULT), id='timeout'),
    pytest.param(lambda: OSError(PRIVATE_FAULT), id='os_error'),
]


def pure_worker(factory):
    """The maintenance method itself needs no engine or provider process."""
    calls = []

    async def failed(tenant_id):
        calls.append(tenant_id)
        raise factory()

    worker = Worker.__new__(Worker)
    worker.billing_payment_service = SimpleNamespace(reconcile_tenant=failed)
    worker._payment_maintenance_due = {}
    return worker, calls


@pytest.mark.parametrize('factory', EXPECTED_FAULTS)
@pytest.mark.parametrize('strict', [False, True], ids=['ordinary', 'once'])
async def test_expected_payment_domain_and_storage_faults_are_safe_and_retry_bounded(factory, strict, monkeypatch, capsys):
    clock = controlled_clock(monkeypatch)
    tenant = uuid4()
    worker, calls = pure_worker(factory)
    if strict:
        with pytest.raises(RuntimeError, match='^jobs payment_unavailable$') as rejected:
            await worker.maintain_payments(tenant, raise_on_failure=True)
        assert rejected.value.__cause__ is None and rejected.value.__suppress_context__
    else:
        assert not await worker.maintain_payments(tenant)
    assert calls == [tenant]
    assert worker._payment_maintenance_due[tenant] == clock.now + 5
    assert not await worker.maintain_payments(tenant)
    assert calls == [tenant]
    diagnostic = capsys.readouterr()
    assert diagnostic.out == 'jobs payment_unavailable; bounded retry\n' and diagnostic.err == ''
    assert PRIVATE_FAULT not in diagnostic.out + diagnostic.err


@pytest.mark.parametrize('error', [ValueError, TypeError, KeyError])
async def test_programming_errors_remain_visible_to_scheduler(error, monkeypatch, capsys):
    controlled_clock(monkeypatch)
    worker, calls = pure_worker(lambda: error(PRIVATE_FAULT))
    tenant = uuid4()
    with pytest.raises(error):
        await worker.maintain_payments(tenant, raise_on_failure=True)
    assert calls == [tenant]
    diagnostic = capsys.readouterr()
    assert diagnostic.out == diagnostic.err == ''


@pytest.mark.parametrize('error', [DataError, IntegrityError, ProgrammingError, NotSupportedError, InternalError])
@pytest.mark.parametrize('strict', [False, True], ids=['ordinary', 'once'])
async def test_database_invariant_faults_are_fatal_without_private_context(error, strict, monkeypatch, capsys, caplog):
    clock = controlled_clock(monkeypatch)
    worker, calls = pure_worker(lambda: error(PRIVATE_FAULT, {'private': PRIVATE_FAULT}, RuntimeError(PRIVATE_FAULT)))
    tenant = uuid4()
    with pytest.raises(RuntimeError, match='^jobs payment_invariant_failure$') as rejected:
        await worker.maintain_payments(tenant, raise_on_failure=strict)
    assert rejected.value.__cause__ is None and rejected.value.__suppress_context__
    assert PRIVATE_FAULT not in ''.join(format_exception(rejected.value))
    assert calls == [tenant]
    assert worker._payment_maintenance_due[tenant] == clock.now + 5
    assert not await worker.maintain_payments(tenant, raise_on_failure=strict)
    assert calls == [tenant]
    diagnostic = capsys.readouterr()
    assert diagnostic.out == diagnostic.err == ''
    assert caplog.records == []
