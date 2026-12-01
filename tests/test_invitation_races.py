import asyncio
import json
from pathlib import Path
from uuid import UUID

import httpx
import pytest
from sqlalchemy import func, select, text

from messenger_platform_api import models as m
from messenger_platform_api.db import tenant_session
from messenger_platform_api.main import create_app
from test_identity import identity_case as _identity_fixture, db_case as _db_fixture, ORIGIN, PASSWORD
from test_send_authorization_races import drain, observe_sender_lock, sender, wait_for_owned_lock

identity_case = _identity_fixture
db_case = _db_fixture


def invitation_token(case, email, invitation_id):
    for path in Path(case.settings.development_mail_dir).glob('*.json'):
        mail = json.loads(path.read_text())
        if (mail['recipient'] == email and mail['purpose'] == 'workspace_invitation'
                and mail['token'].split('_')[2] == UUID(invitation_id).hex):
            return mail['token']
    raise AssertionError('Synthetic invitation mail missing')


@pytest.mark.parametrize('revocation', ['logout', 'password_reset'])
async def test_accept_waiting_for_workspace_lock_rechecks_identity_session(identity_case, monkeypatch, revocation):
    case, owner = identity_case, identity_case.client
    await case.login(owner, await case.register(owner))
    await case.mfa(owner)
    tenant = UUID(await case.workspace(owner))
    app = create_app(case.settings, case.base.engine, case.engine)
    waiting, backend = observe_sender_lock(monkeypatch, "workspace")

    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url=ORIGIN,
                                 headers={'Origin': ORIGIN}) as recipient:
        email = await case.register(recipient)
        await case.login(recipient, email)
        invitation = await owner.post('/v1/invitations', json={'email': email, 'role': 'billing_viewer'})
        assert invitation.status_code == 201
        token = invitation_token(case, email, invitation.json()['id'])
        new_password = PASSWORD
        acceptance = None
        try:
            async with tenant_session(case.base.engine, tenant) as blocker:
                blocker_pid = await blocker.scalar(text("SELECT pg_backend_pid()"))
                await blocker.execute(select(m.workspaces.c.id).with_for_update(key_share=True))
                acceptance = asyncio.create_task(sender(recipient.post('/v1/invitations/accept', json={'token': token})))
                await wait_for_owned_lock(case.base.admin, waiting, backend, blocker_pid)
                if revocation == 'logout':
                    assert (await recipient.post('/v1/auth/logout')).status_code == 204
                else:
                    assert (await recipient.post('/v1/auth/password-reset', json={'email': email})).status_code == 202
                    reset_token = next(json.loads(path.read_text())['token']
                        for path in Path(case.settings.development_mail_dir).glob('*.json')
                        if json.loads(path.read_text())['recipient'] == email
                        and json.loads(path.read_text())['purpose'] == 'reset_password')
                    new_password = PASSWORD + '-changed'
                    reset = await recipient.post('/v1/auth/password-reset/complete',
                        json={'token': reset_token, 'password': new_password})
                    assert reset.status_code == 200
            rejected = await asyncio.wait_for(acceptance, timeout=5)
            assert rejected.status_code == 401
            assert rejected.json()['error']['code'] == 'session_invalid'
        finally:
            if acceptance is not None:
                await drain(acceptance)
        async with tenant_session(case.base.engine, tenant) as session:
            assert await session.scalar(select(func.count()).select_from(m.memberships)) == 1
            assert await session.scalar(select(m.invitations.c.used_at)) is None
        # The failed stale request does not consume a valid invitation. A fresh
        # authenticated recipient can still make the authorized acceptance.
        login = await recipient.post('/v1/auth/login', json={'email': email, 'password': new_password})
        assert login.status_code == 200
        recipient.headers['X-CSRF-Token'] = login.json()['csrf_token']
        assert (await recipient.post('/v1/invitations/accept', json={'token': token})).status_code == 200


async def test_old_invitation_cannot_restore_revoked_membership_but_fresh_invitation_can(identity_case):
    case, owner = identity_case, identity_case.client
    await case.login(owner, await case.register(owner))
    await case.mfa(owner)
    tenant = UUID(await case.workspace(owner))
    account, excluded = await case.account(owner), await case.account(owner)
    app = create_app(case.settings, case.base.engine, case.engine)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url=ORIGIN,
                                 headers={'Origin': ORIGIN}) as recipient:
        email = await case.register(recipient)
        recipient_user_id = case.users[-1]
        await case.login(recipient, email)
        initial = await owner.post('/v1/invitations', json={'email': email, 'role': 'operator', 'account_ids': [account]})
        assert initial.status_code == 201
        initial_token = invitation_token(case, email, initial.json()['id'])
        assert (await recipient.post('/v1/invitations/accept', json={'token': initial_token})).status_code == 200
        old = await owner.post('/v1/invitations', json={'email': email, 'role': 'admin', 'all_accounts': True})
        assert old.status_code == 201
        old_token = invitation_token(case, email, old.json()['id'])
        membership = next(row for row in (await owner.get('/v1/memberships')).json()['items']
                          if row['user_id'] == str(recipient_user_id))
        revoked = await owner.patch('/v1/memberships/' + membership['id'],
            json={'role': 'operator', 'account_ids': [account], 'revoked': True})
        assert revoked.status_code == 200
        rejected = await recipient.post('/v1/invitations/accept', json={'token': old_token})
        assert rejected.status_code == 409
        assert rejected.json()['error']['code'] == 'invitation_predates_membership_revocation'
        async with tenant_session(case.base.engine, tenant) as session:
            member = (await session.execute(select(m.memberships).where(m.memberships.c.user_id == recipient_user_id))).mappings().one()
            assert member['revoked_at'] is not None and member['role'] == 'operator'
            assert await session.scalar(select(m.invitations.c.used_at).where(m.invitations.c.id == UUID(old.json()['id']))) is None
        fresh = await owner.post('/v1/invitations', json={'email': email, 'role': 'operator', 'account_ids': [account]})
        assert fresh.status_code == 201
        fresh_token = invitation_token(case, email, fresh.json()['id'])
        accepted = await recipient.post('/v1/invitations/accept', json={'token': fresh_token})
        assert accepted.status_code == 200
        recipient.headers['X-Workspace-ID'] = str(tenant)
        assert (await recipient.get(f'/v1/accounts/{account}/capabilities')).status_code == 200
        assert (await recipient.get(f'/v1/accounts/{excluded}/capabilities')).status_code == 404
        assert (await recipient.get('/v1/invitations')).status_code == 403
        async with tenant_session(case.base.engine, tenant) as session:
            assert await session.scalar(select(func.count()).select_from(m.memberships)) == 2
