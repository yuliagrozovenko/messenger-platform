import asyncio
from datetime import timedelta, datetime
from uuid import UUID, uuid4

import httpx
from sqlalchemy import insert, select, update, func

from messenger_platform_api import models as m
from messenger_platform_api.db import tenant_session
from messenger_platform_api.main import create_app
from messenger_platform_api.security import utcnow
from test_identity import identity_case as _identity_fixture, db_case as _db_fixture, ORIGIN

identity_case = _identity_fixture
db_case = _db_fixture


async def test_restricted_admin_cannot_expand_scope_and_audit_has_user(identity_case):
    case = identity_case
    client = case.client
    await case.login(client, await case.register(client))
    await case.mfa(client)
    tenant = UUID(await case.workspace(client))
    account = UUID(await case.account(client))
    second = UUID(await case.account(client))
    listing = (await client.get('/v1/memberships')).json()
    member = listing['items'][0]
    me = (await client.get('/v1/auth/me')).json()
    assert member['email'] == me['email']
    assert listing['viewer'] == {'membership_id': member['id'], 'role': 'owner', 'can_manage': True}
    user_id = UUID(member['user_id'])
    async with tenant_session(case.base.engine, tenant) as session:
        rows = (await session.execute(select(m.audit.c.actor_user_id))).scalars().all()
        assert rows and set(rows) == {user_id}
        await session.execute(update(m.memberships).values(role='admin', all_accounts=False, account_ids=[account]))
    restricted = (await client.get('/v1/memberships')).json()
    assert restricted['viewer'] == {'membership_id': member['id'], 'role': 'admin', 'can_manage': False}
    assert all('email' not in row for row in restricted['items'])
    for change in (
        {'role': 'admin', 'all_accounts': True},
        {'role': 'admin', 'account_ids': [str(account), str(second)]},
        {'role': 'owner', 'all_accounts': True},
    ):
        response = await client.patch('/v1/memberships/' + member['id'], json=change)
        assert response.status_code == 403
    assert (await client.get(f'/v1/accounts/{second}/capabilities')).status_code == 404
    async with tenant_session(case.base.engine, tenant) as session:
        unchanged = (await session.execute(select(m.memberships))).mappings().one()
        assert unchanged['role'] == 'admin' and unchanged['account_ids'] == [account]
        assert not unchanged['all_accounts']
        await session.execute(update(m.memberships).values(role='owner', all_accounts=True))
    key = await client.post('/v1/api-keys', json={'label': 'No membership mutation',
        'account_ids': [str(account)], 'actions': ['memberships:write']})
    assert key.status_code == 201
    response = await client.patch('/v1/memberships/' + member['id'],
        headers={'Authorization': 'Bearer ' + key.json()['secret']},
        json={'role': 'admin', 'all_accounts': True})
    assert response.status_code == 403
    assert response.json()['error']['code'] == 'user_session_required'


async def test_key_rotation_preserves_expiry_and_key_cannot_mint_child(identity_case):
    case, client = identity_case, identity_case.client
    await case.login(client, await case.register(client))
    await case.mfa(client)
    tenant = UUID(await case.workspace(client))
    account = await case.account(client)
    body = {'label': 'Bounded expiration', 'account_ids': [account], 'actions': ['keys:write', 'accounts:read']}
    created = await client.post('/v1/api-keys', json=body)
    assert created.status_code == 201
    key = created.json()
    attempted = await client.post('/v1/api-keys', json=body, headers={'Authorization': 'Bearer ' + key['secret']})
    assert attempted.status_code == 403
    expires = utcnow() + timedelta(seconds=60)
    async with tenant_session(case.base.engine, tenant) as session:
        await session.execute(update(m.api_keys).where(m.api_keys.c.id == UUID(key['id'])).values(expires_at=expires))
    rotated = await client.post('/v1/api-keys/' + key['id'] + '/rotate')
    assert rotated.status_code == 201
    assert datetime.fromisoformat(rotated.json()['expires_at']) == expires
    assert (await client.get('/v1/accounts', headers={'Authorization': 'Bearer ' + key['secret']})).status_code == 401


async def test_concurrent_owner_demotions_preserve_an_owner(identity_case):
    case = identity_case
    first = case.client
    await case.login(first, await case.register(first))
    await case.mfa(first)
    tenant = UUID(await case.workspace(first))
    first_id = (await first.get('/v1/memberships')).json()['items'][0]['id']
    app = create_app(case.settings, case.base.engine, case.engine)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url=ORIGIN,
                                 headers={'Origin': ORIGIN}) as second:
        await case.login(second, await case.register(second))
        await case.mfa(second)
        second.headers['X-Workspace-ID'] = str(tenant)
        user = (await second.get('/v1/auth/me')).json()['id']
        second_id = uuid4()
        async with tenant_session(case.base.engine, tenant) as session:
            await session.execute(insert(m.memberships).values(id=second_id, tenant_id=tenant,
                user_id=UUID(user), role='owner', all_accounts=True))
        responses = await asyncio.gather(
            first.patch('/v1/memberships/' + first_id, json={'role': 'admin', 'all_accounts': True}),
            second.patch('/v1/memberships/' + str(second_id), json={'role': 'admin', 'all_accounts': True}),
        )
        assert sorted(response.status_code for response in responses) == [200, 409]
        async with tenant_session(case.base.engine, tenant) as session:
            assert await session.scalar(select(func.count()).select_from(m.memberships)
                .where(m.memberships.c.role == 'owner', m.memberships.c.revoked_at.is_(None))) == 1
