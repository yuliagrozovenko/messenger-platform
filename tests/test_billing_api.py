"""Cookie billing reads and cancellation against owned synthetic PostgreSQL rows.

No account scope is needed for billing. Races observe actual PostgreSQL backend
locks; no provider, payment, external mail, or guessed race sleep is involved.
"""
import asyncio
from types import SimpleNamespace
from uuid import UUID, uuid4

import httpx
import pytest
from fastapi import HTTPException
from pydantic import ValidationError
from sqlalchemy import func, insert, select, text, update
from sqlalchemy.ext.asyncio import AsyncSession

from messenger_platform_api import billing_models as bm, identity_models as im, models as m
from messenger_platform_api.billing import CancelRequest, cancellation_hash, validate_idempotency_key
from messenger_platform_api.db import tenant_session
from messenger_platform_api.permissions import KEY_ACTIONS, ROLE_ACTIONS
from test_identity import ORIGIN, identity_case as _identity_fixture
from test_mfa_recovery import enrolled, recovery_login
from test_postgres import db_case as _database_fixture
from test_send_authorization_races import drain, sender, sender_context, wait_for_owned_lock

identity_case = _identity_fixture
db_case = _database_fixture
CANCEL = '/v1/billing/subscription/cancel'
READS = ('/v1/billing/catalog', '/v1/billing/subscription')
ACTION = 'subscription.cancel_at_period_end'


@pytest.mark.parametrize('value', [True, False, '1', 1.0, 0, -1, 2**63-1, 2**63])
def test_cancel_requires_bounded_positive_strict_version(value):
    with pytest.raises(ValidationError):
        CancelRequest(expected_version=value)


def test_cancel_cannot_accept_client_actor_or_tenant_authority():
    for field in ('tenant_id', 'actor_user_id', 'subscription_id', 'cancel_at_period_end'):
        with pytest.raises(ValidationError):
            CancelRequest(expected_version=1, **{field: str(uuid4())})


@pytest.mark.parametrize('value', [None, '', 'x'*129, 'two words', 'newline\n', 'тест', '\x7f'])
def test_cancel_idempotency_key_is_finite_ascii_without_whitespace(value):
    with pytest.raises(HTTPException) as rejected:
        validate_idempotency_key(value)
    assert rejected.value.status_code == 400 and rejected.value.detail == 'idempotency_key_required'


def test_cancel_hash_binds_actor_member_intent_but_survives_session_replacement():
    auth = SimpleNamespace(user_id=uuid4(), membership_id=uuid4(), session_id=uuid4())
    body = CancelRequest(expected_version=1)
    initial = cancellation_hash(body, auth)
    assert len(initial) == 64
    assert cancellation_hash(body, SimpleNamespace(**{**vars(auth), 'session_id': uuid4()})) == initial
    assert cancellation_hash(CancelRequest(expected_version=2), auth) != initial
    for field in ('user_id', 'membership_id'):
        assert cancellation_hash(body, SimpleNamespace(**{**vars(auth), field: uuid4()})) != initial


@pytest.mark.parametrize('role', ['owner', 'admin', 'billing_viewer', 'developer', 'operator', 'supervisor'])
def test_billing_permissions_are_cookie_roles_without_key_escalation(role):
    assert ('billing:read' in ROLE_ACTIONS[role]) == (role in {'owner', 'admin', 'billing_viewer'})
    assert ('billing:write' in ROLE_ACTIONS[role]) == (role == 'owner')
    assert not {'billing:read', 'billing:write'} & KEY_ACTIONS


@pytest.fixture
async def billing_case(identity_case):
    case = identity_case
    case.email, case.totp, case.recovery = await enrolled(case)
    case.tenant = UUID(await case.workspace(case.client, 'Synthetic finite billing'))
    async with tenant_session(case.base.engine, case.tenant) as session:
        case.member_id = await session.scalar(select(m.memberships.c.id).where(m.memberships.c.user_id == case.users[-1]))
        subscription = (await session.execute(select(bm.subscriptions))).mappings().one()
        case.subscription_id, case.period_id = subscription['id'], subscription['current_period_id']
        # Billing does not borrow the account access of the owner role.
        await session.execute(update(m.memberships).where(m.memberships.c.id == case.member_id)
            .values(all_accounts=False, account_ids=[]))
    yield case


async def cancel(case, *, version=1, key='synthetic-billing-cancel', client=None):
    return await (client or case.client).post(CANCEL,
        headers={'Idempotency-Key': key}, json={'expected_version': version})


async def snapshot(case):
    async with tenant_session(case.base.engine, case.tenant) as session:
        rows = {}
        for table in (bm.subscriptions, bm.periods, bm.account_allocations, bm.seat_allocations, bm.changes):
            rows[table.name] = [dict(row) for row in (await session.execute(select(table)
                .where(table.c.tenant_id == case.tenant).order_by(table.c.id))).mappings()]
        rows['cancellation_audits'] = [dict(row) for row in (await session.execute(select(m.audit)
            .where(m.audit.c.action == ACTION).order_by(m.audit.c.id))).mappings()]
        rows['message_counts'] = {table.name: await session.scalar(select(func.count()).select_from(table))
            for table in (m.accounts, m.messages, m.outbox, m.usage)}
        return rows


async def role_fixture(case, role):
    async with tenant_session(case.base.engine, case.tenant) as session:
        await session.execute(update(m.memberships).where(m.memberships.c.id == case.member_id).values(role=role))
        if role in {'developer', 'billing_viewer'}:
            await session.execute(update(bm.seat_allocations).where(bm.seat_allocations.c.membership_id == case.member_id)
                .values(state='released', reservation_expires_at=None, released_at=func.clock_timestamp()))


@pytest.mark.parametrize('role', ['owner', 'admin', 'billing_viewer'])
async def test_cookie_billing_read_works_with_no_account_and_empty_account_scope(billing_case, role):
    case = billing_case
    await role_fixture(case, role)
    result = await case.client.get('/v1/billing/subscription')
    assert result.status_code == 200
    data = result.json()
    assert data['id'] == str(case.subscription_id)
    assert data['billing_mode'] == 'fake' and data['synthetic'] is True and data['state'] == 'trialing'
    assert data['control_version'] == 1 and data['cancel_at_period_end'] is False
    assert data['allowed_actions'] == (['cancel_at_period_end'] if role == 'owner' else [])
    assert data['current_period']['kind'] == 'trial'
    assert data['current_period']['reserved'] == data['current_period']['committed'] == 0
    assert data['allocations']['accounts'] == {'reserved': 0, 'allocated': 0, 'available': data['entitlements']['account_slots']}
    assert (await case.client.get('/v1/billing/catalog')).status_code == 200
    assert (await snapshot(case))['message_counts']['messenger_accounts'] == 0


async def test_catalog_is_finite_demo_versions_integer_currencies_and_no_invoice_or_payment_offer(billing_case):
    case = billing_case
    result = await case.client.get('/v1/billing/catalog')
    assert result.status_code == 200
    data = result.json()
    assert data['billing_mode'] == 'fake' and data['payment_available'] is False and data['items']
    for plan in data['items']:
        assert plan['synthetic'] is True and UUID(plan['id']) != bm.LEGACY_PLAN_ID
        assert 0 < plan['trial_days'] <= 30 and 0 < plan['period_days'] <= 366
        assert 0 < plan['included_account_slots'] <= 1000 and 0 < plan['included_operator_seats'] <= 1000
        assert {price['currency'] for price in plan['prices']} == {'RUB', 'USD'}
        for price in plan['prices']:
            assert price['precision'] == 2 and price['effective_from']
            for field in ('base_amount_minor', 'extra_slot_amount_minor', 'extra_seat_amount_minor'):
                assert type(price[field]) is int and 0 <= price[field] <= 10**12
    for route in ('/v1/billing/invoices', '/v1/billing/checkouts'):
        result = await case.client.get(route)
        assert result.status_code == 200 and result.json()['items'] == []
    assert (await case.client.get('/v1/billing/payments')).status_code == 404


@pytest.mark.parametrize('role', ['developer', 'operator', 'supervisor'])
async def test_non_financial_roles_cannot_read_or_cancel_even_without_account_scope(billing_case, role):
    case = billing_case
    await role_fixture(case, role)
    before = await snapshot(case)
    for route in READS:
        response = await case.client.get(route)
        assert response.status_code == 403 and set(response.json()) == {'error'}
    assert (await cancel(case)).status_code == 403
    assert await snapshot(case) == before


@pytest.mark.parametrize('role', ['admin', 'billing_viewer'])
async def test_financial_read_roles_cannot_mutate_subscription(billing_case, role):
    case = billing_case
    await role_fixture(case, role)
    before = await snapshot(case)
    response = await cancel(case)
    assert response.status_code == 403 and set(response.json()) == {'error'}
    assert await snapshot(case) == before


async def test_api_key_cannot_borrow_cookie_billing_authority(billing_case):
    case = billing_case
    async with tenant_session(case.base.engine, case.tenant) as session:
        await session.execute(update(m.memberships).where(m.memberships.c.id == case.member_id).values(all_accounts=True))
    account = await case.account(case.client)
    created = await case.client.post('/v1/api-keys', json={'label': 'Synthetic billing boundary',
        'account_ids': [account], 'actions': ['accounts:read']})
    assert created.status_code == 201
    headers = {'Authorization': 'Bearer ' + created.json()['secret']}
    before = await snapshot(case)
    for route in READS:
        response = await case.client.get(route, headers=headers)
        assert response.status_code == 403 and response.json()['error']['code'] == 'user_session_required'
    response = await case.client.post(CANCEL, headers={**headers, 'Idempotency-Key': 'synthetic-key-cancel'},
        json={'expected_version': 1})
    assert response.status_code == 403 and response.json()['error']['code'] == 'user_session_required'
    assert await snapshot(case) == before


async def test_workspace_header_requires_membership_and_query_cannot_override_current_tenant(billing_case):
    case = billing_case
    for route in READS:
        foreign = await case.client.get(route, headers={'X-Workspace-ID': case.base.a['tenant_id']})
        assert foreign.status_code == 404 and set(foreign.json()) == {'error'}
    own = await case.client.get('/v1/billing/subscription', params={'tenant_id': case.base.a['tenant_id']})
    assert own.status_code == 200 and own.json()['id'] == str(case.subscription_id)
    assert (await cancel(case, version=1)).status_code == 200


async def test_cancellation_cas_race_has_one_journal_audit_and_current_authorized_conflict(billing_case):
    case = billing_case
    responses = await asyncio.gather(*(cancel(case, key=f'synthetic-cas-{index}') for index in range(2)))
    assert sorted(response.status_code for response in responses) == [200, 409]
    first = next(response.json() for response in responses if response.status_code == 200)
    conflict = next(response.json() for response in responses if response.status_code == 409)
    assert first['control_version'] == 2 and first['cancel_at_period_end'] is True
    assert conflict['error']['code'] == 'billing_state_conflict' and conflict['subscription'] == first
    after = await snapshot(case)
    assert len(after[bm.changes.name]) == len(after['cancellation_audits']) == 1
    assert after[bm.changes.name][0]['response_snapshot'] == first
    assert after[bm.changes.name][0]['actor_membership_id'] == case.member_id
    assert after['message_counts']['messages'] == after['message_counts']['outbox_jobs'] == after['message_counts']['usage_ledger'] == 0


async def test_concurrent_same_intent_replays_exact_response_without_second_change(billing_case):
    case = billing_case
    responses = await asyncio.gather(*(cancel(case) for _ in range(2)))
    assert [response.status_code for response in responses] == [200, 200]
    assert responses[0].json() == responses[1].json()
    after = await snapshot(case)
    assert len(after[bm.changes.name]) == len(after['cancellation_audits']) == 1
    assert after[bm.subscriptions.name][0]['control_version'] == 2


async def test_changed_payload_cannot_reuse_successful_cancellation_key(billing_case):
    case = billing_case
    assert (await cancel(case)).status_code == 200
    before = await snapshot(case)
    changed = await cancel(case, version=2)
    assert changed.status_code == 409 and changed.json()['error']['code'] == 'idempotency_conflict'
    assert await snapshot(case) == before


async def test_other_mfa_owner_cannot_read_a_first_actors_idempotent_response(billing_case):
    case = billing_case
    assert (await cancel(case)).status_code == 200
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=case.client._transport.app),
        base_url=ORIGIN, headers={'Origin': ORIGIN}) as colleague:
        await case.login(colleague, await case.register(colleague))
        await case.mfa(colleague)
        member = uuid4()
        async with tenant_session(case.base.engine, case.tenant) as session:
            await session.execute(insert(m.memberships).values(id=member, tenant_id=case.tenant,
                user_id=case.users[-1], role='owner', all_accounts=False, account_ids=[]))
            await session.execute(insert(bm.seat_allocations).values(id=uuid4(), tenant_id=case.tenant,
                membership_id=member, state='allocated', allocated_at=func.clock_timestamp(), synthetic=True))
        colleague.headers['X-Workspace-ID'] = str(case.tenant)
        before = await snapshot(case)
        response = await cancel(case, client=colleague)
        assert response.status_code == 409 and response.json()['error']['code'] == 'idempotency_conflict'
        assert set(response.json()) == {'error'} and await snapshot(case) == before


async def test_new_recovery_session_of_same_actor_can_replay_saved_response(billing_case):
    case = billing_case
    original_session = (await case.client.get('/v1/auth/me')).json()['session_id']
    accepted = await cancel(case)
    assert accepted.status_code == 200
    before = await snapshot(case)
    signed_in = await recovery_login(case, case.email, case.recovery[0])
    assert signed_in.status_code == 200 and signed_in.json()['session_id'] != original_session
    replay = await cancel(case)
    assert replay.status_code == 200 and replay.json() == accepted.json()
    after = await snapshot(case)
    assert after == before
    assert str(after[bm.changes.name][0]['actor_session_id']) == original_session


async def test_successful_cancellation_replays_snapshot_before_expiry_policy(billing_case):
    case = billing_case
    accepted = await cancel(case)
    assert accepted.status_code == 200
    async with tenant_session(case.base.engine, case.tenant) as session:
        await session.execute(update(bm.periods).where(bm.periods.c.id == case.period_id).values(
            begins_at=func.clock_timestamp() - text("INTERVAL '2 days'"),
            ends_at=func.clock_timestamp() - text("INTERVAL '1 day'")))
    before = await snapshot(case)
    read = await case.client.get('/v1/billing/subscription')
    assert read.status_code == 200 and read.json()['state'] == 'canceled'
    assert read.json()['current_period'] != accepted.json()['current_period']
    replay = await cancel(case)
    assert replay.status_code == 200 and replay.json() == accepted.json()
    assert await snapshot(case) == before


async def test_expired_cancellation_conflict_commits_one_expiry_and_returns_current_authorized_summary(billing_case):
    case = billing_case
    async with tenant_session(case.base.engine, case.tenant) as session:
        await session.execute(update(bm.periods).where(bm.periods.c.id == case.period_id).values(
            begins_at=func.clock_timestamp() - text("INTERVAL '2 days'"),
            ends_at=func.clock_timestamp() - text("INTERVAL '1 day'")))
    result = await cancel(case, key='synthetic-expired-cas')
    assert result.status_code == 409
    assert result.json()['error']['code'] == 'billing_state_conflict'
    current = result.json()['subscription']
    assert current['id'] == str(case.subscription_id) and current['state'] == 'suspended'
    assert current['control_version'] == 2 and current['cancel_at_period_end'] is False
    assert current['allowed_actions'] == []
    assert (await case.client.get('/v1/billing/subscription')).json() == current
    after = await snapshot(case)
    assert after[bm.subscriptions.name][0]['state'] == 'suspended'
    assert after[bm.subscriptions.name][0]['control_version'] == 2
    assert [row['action'] for row in after[bm.changes.name]] == ['subscription.expired']
    assert after['cancellation_audits'] == []
    repeated = await cancel(case, key='synthetic-expired-cas')
    assert repeated.status_code == 409 and repeated.json()['subscription'] == current
    assert await snapshot(case) == after


def observe_billing_lock(monkeypatch):
    waiting, backend = asyncio.Event(), {}
    execute = AsyncSession.execute

    async def observed(session, statement, *args, **kwargs):
        if (sender_context.get() and str(statement).startswith('SELECT billing_subscriptions.')
                and getattr(statement, '_for_update_arg', None) is not None and not waiting.is_set()):
            backend['pid'] = (await execute(session, text('SELECT pg_backend_pid()'))).scalar_one()
            waiting.set()
        return await execute(session, statement, *args, **kwargs)

    monkeypatch.setattr(AsyncSession, 'execute', observed)
    return waiting, backend


@pytest.mark.parametrize('kind', ['read', 'new_cancel', 'replay'])
async def test_logout_after_actual_subscription_lock_wait_releases_no_data_or_mutation(billing_case, monkeypatch, kind):
    case = billing_case
    if kind == 'replay':
        assert (await cancel(case)).status_code == 200
    before = await snapshot(case)
    waiting, backend = observe_billing_lock(monkeypatch)
    pending = None
    try:
        async with tenant_session(case.base.engine, case.tenant) as blocker:
            blocker_pid = await blocker.scalar(text('SELECT pg_backend_pid()'))
            await blocker.execute(select(bm.subscriptions).where(bm.subscriptions.c.id == case.subscription_id).with_for_update())
            request = case.client.get('/v1/billing/subscription') if kind == 'read' else cancel(case)
            pending = asyncio.create_task(sender(request))
            await wait_for_owned_lock(case.base.admin, waiting, backend, blocker_pid)
            assert (await case.client.post('/v1/auth/logout')).status_code == 204
        response = await asyncio.wait_for(pending, 5)
        assert response.status_code == 401 and response.json()['error']['code'] == 'session_invalid'
        assert set(response.json()) == {'error'} and await snapshot(case) == before
    finally:
        if pending:
            await drain(pending)


async def test_cancellation_requires_csrf_and_current_owner_mfa(billing_case):
    case = billing_case
    before = await snapshot(case)
    bad_csrf = await case.client.post(CANCEL, headers={'Idempotency-Key': 'synthetic-bad-csrf', 'X-CSRF-Token': 'incorrect'},
        json={'expected_version': 1})
    assert bad_csrf.status_code == 403 and await snapshot(case) == before
    session_id = UUID((await case.client.get('/v1/auth/me')).json()['session_id'])
    async with case.engine.begin() as connection:
        await connection.execute(update(im.sessions).where(im.sessions.c.id == session_id).values(mfa_verified=False))
    no_mfa = await cancel(case)
    assert no_mfa.status_code == 403 and no_mfa.json()['error']['code'] == 'mfa_required'
    assert await snapshot(case) == before


async def test_cancellation_strict_body_and_invalid_key_leave_all_state_unchanged(billing_case):
    case = billing_case
    before = await snapshot(case)
    for value in (True, '1', 2**63-1):
        response = await case.client.post(CANCEL, headers={'Idempotency-Key': 'synthetic-invalid-version'},
            json={'expected_version': value})
        assert response.status_code == 422 and response.json()['error']['code'] == 'invalid_request'
    extra = await case.client.post(CANCEL, headers={'Idempotency-Key': 'synthetic-extra-actor'},
        json={'expected_version': 1, 'tenant_id': str(case.tenant)})
    assert extra.status_code == 422
    bad_key = await case.client.post(CANCEL, headers={'Idempotency-Key': 'two words'}, json={'expected_version': 1})
    assert bad_key.status_code == 400 and bad_key.json()['error']['code'] == 'idempotency_key_required'
    assert await snapshot(case) == before
