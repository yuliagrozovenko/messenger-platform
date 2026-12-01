import asyncio
import json
from datetime import timedelta
from pathlib import Path
from uuid import UUID

import httpx
from sqlalchemy import select, update, func

from messenger_platform_api import models as m
from messenger_platform_api.db import tenant_session
from messenger_platform_api.main import create_app
from messenger_platform_api.security import utcnow
from test_identity import identity_case as _identity_fixture, db_case as _db_fixture, ORIGIN

identity_case = _identity_fixture
db_case = _db_fixture


def invitation_token(case, recipient):
    messages = [json.loads(path.read_text()) for path in Path(case.settings.development_mail_dir).glob('*.json')]
    return next(mail['token'] for mail in reversed(messages)
                if mail['recipient'] == recipient and mail['purpose'] == 'workspace_invitation')


async def test_invitation_recipient_tenant_scope_and_concurrent_one_use(identity_case):
    case, owner = identity_case, identity_case.client
    await case.login(owner, await case.register(owner))
    await case.mfa(owner)
    tenant = UUID(await case.workspace(owner))
    account = await case.account(owner)
    excluded = await case.account(owner)
    app = create_app(case.settings, case.base.engine, case.engine)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url=ORIGIN,
                                 headers={'Origin': ORIGIN}) as recipient:
        email = await case.register(recipient)
        await case.login(recipient, email)
        response = await owner.post('/v1/invitations', json={'email': email, 'role': 'operator', 'account_ids': [account]})
        assert response.status_code == 201
        token = invitation_token(case, email)
        assert token not in response.text
        assert token not in (await owner.get('/v1/invitations')).text
        assert (await owner.post('/v1/invitations/accept', json={'token': token})).status_code == 403
        results = await asyncio.gather(*(recipient.post('/v1/invitations/accept', json={'token': token}) for _ in range(2)))
        assert sorted(r.status_code for r in results) == [200, 400]
        recipient.headers['X-Workspace-ID'] = str(tenant)
        assert (await recipient.get(f'/v1/accounts/{account}/capabilities')).status_code == 200
        assert (await recipient.get(f'/v1/accounts/{excluded}/capabilities')).status_code == 404
        assert (await recipient.get('/v1/invitations')).status_code == 403
        recipient.headers['X-Workspace-ID'] = case.base.b['tenant_id']
        assert (await recipient.get('/v1/accounts')).status_code == 404
        async with tenant_session(case.base.engine, tenant) as session:
            assert await session.scalar(select(func.count()).select_from(m.memberships)) == 2


async def test_invitation_revoke_expiry_and_issuer_permission_checked_on_accept(identity_case):
    case, owner = identity_case, identity_case.client
    await case.login(owner, await case.register(owner))
    await case.mfa(owner)
    tenant = UUID(await case.workspace(owner))
    app = create_app(case.settings, case.base.engine, case.engine)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url=ORIGIN,
                                 headers={'Origin': ORIGIN}) as recipient:
        email = await case.register(recipient)
        await case.login(recipient, email)
        response = await owner.post('/v1/invitations', json={'email': email, 'role': 'billing_viewer'})
        token = invitation_token(case, email)
        identifier = response.json()['id']
        assert (await owner.delete('/v1/invitations/' + identifier)).status_code == 204
        assert (await recipient.post('/v1/invitations/accept', json={'token': token})).status_code == 400
        # Set distinct states on this fixture invitation, retaining the original verifier.
        async with tenant_session(case.base.engine, tenant) as session:
            await session.execute(update(m.invitations).values(revoked_at=None, expires_at=utcnow() - timedelta(seconds=1)))
        assert (await recipient.post('/v1/invitations/accept', json={'token': token})).status_code == 400
        async with tenant_session(case.base.engine, tenant) as session:
            await session.execute(update(m.invitations).values(expires_at=utcnow() + timedelta(hours=1)))
            await session.execute(update(m.memberships).values(role='operator', all_accounts=False))
        response = await recipient.post('/v1/invitations/accept', json={'token': token})
        assert response.status_code == 409
        assert response.json()['error']['code'] == 'invitation_authorization_revoked'
