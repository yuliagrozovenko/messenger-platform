"""Authority after real merchant FK waits; shared billing roles are never mutated."""
import asyncio
import secrets

from fastapi import FastAPI
import httpx
import pytest
from sqlalchemy import func, select, text, update
from sqlalchemy.ext.asyncio import AsyncSession

from messenger_platform_api import billing_payment_models as pm
from messenger_platform_api.billing_fake_provider import (PaymentProviderError, assert_fake_provider_role,
    encrypt_merchant_secret)
from messenger_platform_api.billing_payment_ingress import (PaymentIngressError, assert_payment_ingress_role, router)
from test_billing_fake_provider import provider_case as _provider_fixture, signed_confirmation
from test_send_authorization_races import drain, sender, sender_context, wait_for_owned_lock

provider_case = _provider_fixture


def observe_insert(monkeypatch, table):
    """Capture the sender backend just before this exact INSERT reaches its FK."""
    waiting, backend = asyncio.Event(), {}
    execute = AsyncSession.execute

    async def observed(session, statement, *args, **kwargs):
        if (sender_context.get() and getattr(statement, 'is_insert', False)
                and statement.table.name == table.name and not waiting.is_set()):
            backend['pid'] = (await execute(session, text('SELECT pg_backend_pid()'))).scalar_one()
            waiting.set()
        return await execute(session, statement, *args, **kwargs)

    monkeypatch.setattr(AsyncSession, 'execute', observed)
    return waiting, backend


async def payment_evidence(case):
    async with case.admin.connect() as connection:
        return {table.name: [dict(row) for row in (await connection.execute(select(table)
            .where(table.c.merchant_id == case.merchant_id).order_by(table.c.id))).mappings()]
            for table in (pm.fake_objects, pm.fake_events, pm.raw_receipts)}


async def hold_merchant(connection, merchant_id):
    blocker_pid = await connection.scalar(text('SELECT pg_backend_pid()'))
    await connection.execute(select(pm.merchants.c.id).where(pm.merchants.c.id == merchant_id).with_for_update())
    return blocker_pid


@pytest.mark.parametrize('mutation', ['revoke', 'key_rotation'])
async def test_raw_intake_merchant_fk_wait_rechecks_authority_before_ack(provider_case, monkeypatch, mutation):
    case = provider_case
    _obj, _event, raw, headers = await signed_confirmation(case)
    before = await payment_evidence(case)
    app = FastAPI()
    app.state.settings, app.state.billing_payment_ingress = case.settings, case.ingress
    app.include_router(router())
    waiting, backend = observe_insert(monkeypatch, pm.raw_receipts)
    pending = None
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='http://test.local') as client:
        try:
            async with case.admin.begin() as blocker:
                blocker_pid = await hold_merchant(blocker, case.merchant_id)
                pending = asyncio.create_task(sender(client.post(
                    f'/v1/provider-webhooks/payments/fake/{case.merchant_id}', content=raw, headers=headers)))
                # This proves a real INSERT→merchant FK wait owned by this test,
                # rather than merely observing that the coroutine started.
                await wait_for_owned_lock(case.admin, waiting, backend, blocker_pid)
                if mutation == 'revoke':
                    values = {'revoked_at': func.clock_timestamp()}
                else:
                    values = {'key_version': 2, 'secret_ciphertext': encrypt_merchant_secret(
                        secrets.token_hex(32), case.merchant_id, 2, case.settings.encryption_key)}
                await blocker.execute(update(pm.merchants).where(pm.merchants.c.id == case.merchant_id).values(**values))
            rejected = await asyncio.wait_for(pending, 5)
            assert rejected.status_code == 401
            assert rejected.json()['detail'] == ('invalid_payment_merchant' if mutation == 'revoke' else 'invalid_payment_signature')
            assert 'receipt_id' not in rejected.json()
            assert await payment_evidence(case) == before
        finally:
            if pending is not None:
                await drain(pending)


async def test_create_merchant_fk_wait_rejects_revocation_and_rolls_back_provider_object(provider_case, monkeypatch):
    case = provider_case
    before = await payment_evidence(case)
    waiting, backend = observe_insert(monkeypatch, pm.fake_objects)
    pending = None
    try:
        async with case.admin.begin() as blocker:
            blocker_pid = await hold_merchant(blocker, case.merchant_id)
            pending = asyncio.create_task(sender(case.provider.create_payment('authority-fk-create', 10000, 'RUB')))
            await wait_for_owned_lock(case.admin, waiting, backend, blocker_pid)
            await blocker.execute(update(pm.merchants).where(pm.merchants.c.id == case.merchant_id)
                .values(revoked_at=func.clock_timestamp()))
        with pytest.raises(PaymentProviderError, match='invalid_payment_merchant') as rejected:
            await asyncio.wait_for(pending, 5)
        assert rejected.value.status_code == 401
        assert await payment_evidence(case) == before
    finally:
        if pending is not None:
            await drain(pending)


async def test_confirm_event_fk_wait_rejects_revocation_and_rolls_back_terminal_truth(provider_case, monkeypatch):
    case = provider_case
    obj = await case.provider.create_payment('authority-fk-confirm', 10000, 'RUB')
    before = await payment_evidence(case)
    waiting, backend = observe_insert(monkeypatch, pm.fake_events)
    pending = None
    try:
        async with case.admin.begin() as blocker:
            blocker_pid = await hold_merchant(blocker, case.merchant_id)
            pending = asyncio.create_task(sender(case.provider.confirm(obj['id'])))
            await wait_for_owned_lock(case.admin, waiting, backend, blocker_pid)
            await blocker.execute(update(pm.merchants).where(pm.merchants.c.id == case.merchant_id)
                .values(revoked_at=func.clock_timestamp()))
        with pytest.raises(PaymentProviderError, match='invalid_payment_merchant') as rejected:
            await asyncio.wait_for(pending, 5)
        assert rejected.value.status_code == 401
        after = await payment_evidence(case)
        assert after == before
        assert after[pm.fake_objects.name][0]['state'] == 'pending'
        assert after[pm.fake_objects.name][0]['confirmed_at'] is None
        assert after[pm.fake_events.name] == []
    finally:
        if pending is not None:
            await drain(pending)


class RoleCatalog:
    """Pure catalog answers: no GRANT/ALTER of shared PostgreSQL role identities."""
    def __init__(self, role, *, flag=None, memberships=0, wrong_role=False):
        self.role, self.memberships, self.wrong_role = role, memberships, wrong_role
        self.attributes = {name: name == flag for name in
            ('rolsuper', 'rolcreatedb', 'rolcreaterole', 'rolinherit', 'rolbypassrls')}

    async def execute(self, statement):
        sql = str(statement)
        assert 'FROM pg_roles WHERE rolname=current_user' in sql
        columns = sql.split(' FROM ', 1)[0].removeprefix('SELECT ').split(',')
        values = tuple(self.attributes[name] for name in columns)

        class Result:
            def one(self):
                return values

        return Result()

    async def scalar(self, statement, params=None):
        sql = str(statement)
        if 'SELECT current_user=:role' in sql:
            return not self.wrong_role and params['role'] == self.role
        if 'pg_auth_members' in sql:
            return self.memberships
        if 'tableowner=current_user' in sql:
            return 0
        if 'has_table_privilege' in sql:
            return ' OR ' not in sql
        if 'relforcerowsecurity' in sql:
            return 5 if self.role == pm.FAKE_ROLE else 3
        raise AssertionError('Unexpected role validation catalog query')


ROLE_ASSERTIONS = [(pm.FAKE_ROLE, assert_fake_provider_role, PaymentProviderError, 'unsafe_fake_payment_database_role'),
                   (pm.INGRESS_ROLE, assert_payment_ingress_role, PaymentIngressError, 'unsafe_payment_ingress_database_role')]


@pytest.mark.parametrize('role,assert_role,error,code', ROLE_ASSERTIONS, ids=['fake', 'ingress'])
@pytest.mark.parametrize('unsafe', ['membership', 'wrong_role', 'rolsuper', 'rolcreatedb', 'rolcreaterole', 'rolinherit', 'rolbypassrls'])
async def test_role_startup_rejects_membership_wrong_identity_and_privileged_catalog_attributes(role, assert_role, error, code, unsafe):
    catalog = RoleCatalog(role, flag=unsafe, memberships=int(unsafe == 'membership'), wrong_role=unsafe == 'wrong_role')
    with pytest.raises(error, match=code):
        await assert_role(catalog)


@pytest.mark.parametrize('role,assert_role,error,code', ROLE_ASSERTIONS, ids=['fake', 'ingress'])
async def test_role_startup_accepts_exact_isolated_catalog_identity(role, assert_role, error, code):
    await assert_role(RoleCatalog(role))
