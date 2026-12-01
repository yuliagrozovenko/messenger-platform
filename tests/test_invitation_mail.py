import asyncio
import json
from datetime import timedelta
from dataclasses import replace
from pathlib import Path
from uuid import UUID, uuid4

from fastapi import HTTPException
import httpx
import pytest
from sqlalchemy import select, update, func, text
from sqlalchemy.exc import DBAPIError

from messenger_platform_api import models as m, invitations
from messenger_platform_api.db import tenant_session
from messenger_platform_api.identity_mail import LocalMailTransport, MailDeliveryError, decrypt_mail_payload
from messenger_platform_api.main import create_app
from messenger_platform_api.invitation_mail import InvitationMailDispatcher
from messenger_platform_api.security import utcnow
from test_identity import identity_case as _identity_fixture, db_case as _db_fixture, PASSWORD, ORIGIN
from test_send_authorization_races import drain, observe_sender_lock, sender, wait_for_owned_lock

identity_case, db_case = _identity_fixture, _db_fixture


async def owner_setup(case):
    await case.login(case.client, await case.register(case.client))
    await case.mfa(case.client)
    return UUID(await case.workspace(case.client))


async def no_flush(*args):
    pass


async def queue_invitation(case, monkeypatch, *, email=None):
    monkeypatch.setattr(invitations, "flush_local_invitation", no_flush)
    response = await case.client.post("/v1/invitations", json={
        "email": email or f"synthetic-{uuid4().hex}@example.com", "role": "billing_viewer"})
    assert response.status_code == 201, response.status_code
    return UUID(response.json()["id"])


async def row(case, tenant, identifier):
    async with tenant_session(case.base.engine, tenant) as session:
        return (await session.execute(select(m.invitations).where(m.invitations.c.id == identifier))).mappings().one()


class CapturingTransport:
    def __init__(self, error=None):
        self.calls, self.error = [], error

    async def send(self, identifier, payload):
        self.calls.append((identifier, payload))
        if self.error:
            raise self.error


async def test_invitation_email_rollback_has_no_file_or_intent(identity_case, monkeypatch):
    case = identity_case
    tenant = await owner_setup(case)
    before = set(Path(case.settings.development_mail_dir).glob("*.json"))

    async def fail_audit(*args):
        raise HTTPException(503, "synthetic_storage_failure")

    monkeypatch.setattr(invitations, "record", fail_audit)
    response = await case.client.post("/v1/invitations", json={
        "email": "synthetic-rollback@example.com", "role": "billing_viewer"})
    assert response.status_code == 503
    async with tenant_session(case.base.engine, tenant) as session:
        assert await session.scalar(select(func.count()).select_from(m.invitations)) == 0
    assert set(Path(case.settings.development_mail_dir).glob("*.json")) == before


async def test_invitation_email_encrypted_and_tenant_scoped_with_concurrent_claim(identity_case, monkeypatch):
    case = identity_case
    tenant = await owner_setup(case)
    identifier = await queue_invitation(case, monkeypatch)
    stored = await row(case, tenant, identifier)
    assert stored["mail_state"] == "pending" and stored["email"] not in stored["mail_ciphertext"]
    transport = CapturingTransport()
    dispatcher = InvitationMailDispatcher(case.base.engine, case.settings, transport)
    assert not await dispatcher.deliver_one(UUID(case.base.b["tenant_id"]), identifier)
    async with case.engine.begin() as connection:
        with pytest.raises(DBAPIError):
            await connection.execute(select(m.invitations.c.mail_ciphertext))
    claims = await asyncio.gather(*(dispatcher.claim_one(tenant, identifier) for _ in range(2)))
    assert sum(claim is not None for claim in claims) == 1
    claim = next(claim for claim in claims if claim)
    payload = await dispatcher.payload_for_claim(tenant, claim)
    assert payload["purpose"] == "workspace_invitation"
    assert payload["token"] not in stored["mail_ciphertext"]
    await transport.send(identifier, payload)
    await dispatcher.finish(tenant, claim)
    final = await row(case, tenant, identifier)
    assert final["mail_state"] == "delivered" and final["mail_ciphertext"] is None
    assert final["mail_attempts"] == 1
    assert not await dispatcher.deliver_one(tenant)


async def test_invitation_email_revocation_between_claim_and_send_prevents_dispatch(identity_case, monkeypatch):
    case = identity_case
    tenant = await owner_setup(case)
    identifier = await queue_invitation(case, monkeypatch)
    transport = CapturingTransport()
    dispatcher = InvitationMailDispatcher(case.base.engine, case.settings, transport)
    claim = await dispatcher.claim_one(tenant)
    assert (await case.client.delete(f"/v1/invitations/{identifier}")).status_code == 204
    assert await dispatcher.payload_for_claim(tenant, claim) is None
    assert (await row(case, tenant, identifier))["mail_ciphertext"] is None
    assert transport.calls == []


@pytest.mark.parametrize("reason", ["expiry", "issuer", "superseded"])
async def test_invitation_email_invalid_tokens_are_never_sent(identity_case, monkeypatch, reason):
    case = identity_case
    tenant = await owner_setup(case)
    email = f"synthetic-{uuid4().hex}@example.com"
    identifier = await queue_invitation(case, monkeypatch, email=email)
    if reason == "superseded":
        await queue_invitation(case, monkeypatch, email=email)
    else:
        async with tenant_session(case.base.engine, tenant) as session:
            if reason == "expiry":
                await session.execute(update(m.invitations).values(expires_at=utcnow() - timedelta(seconds=1)))
            else:
                await session.execute(update(m.memberships).values(role="operator", all_accounts=False))
    transport = CapturingTransport()
    await InvitationMailDispatcher(case.base.engine, case.settings, transport).deliver_one(tenant, identifier)
    final = await row(case, tenant, identifier)
    assert final["mail_state"] in ("expired", "canceled") and final["mail_ciphertext"] is None
    assert transport.calls == []


async def test_invitation_email_retry_uncertainty_and_stale_claim_fencing(identity_case, monkeypatch):
    case = identity_case
    tenant = await owner_setup(case)
    identifier = await queue_invitation(case, monkeypatch)
    transport = CapturingTransport(MailDeliveryError("smtp_transport_error", uncertain=True))
    dispatcher = InvitationMailDispatcher(case.base.engine, case.settings, transport)
    await dispatcher.deliver_one(tenant)
    final = await row(case, tenant, identifier)
    assert final["mail_state"] == "pending" and final["mail_last_error"] == "smtp_outcome_unknown"
    assert final["mail_next_attempt_at"] > utcnow()
    async with tenant_session(case.base.engine, tenant) as session:
        await session.execute(update(m.invitations).values(mail_next_attempt_at=utcnow() - timedelta(seconds=1)))
    stale = await dispatcher.claim_one(tenant)
    async with tenant_session(case.base.engine, tenant) as session:
        await session.execute(update(m.invitations).values(mail_claim_expires_at=utcnow() - timedelta(seconds=1)))
    assert await dispatcher.payload_for_claim(tenant, stale) is None
    await dispatcher.finish(tenant, stale)
    assert (await row(case, tenant, identifier))["mail_state"] == "dispatching"
    current = await dispatcher.claim_one(tenant)
    assert current["claim_id"] != stale["claim_id"]
    await dispatcher.finish(tenant, stale)
    assert (await row(case, tenant, identifier))["mail_claim_id"] == current["claim_id"]
    transport.error = None
    await transport.send(identifier, await dispatcher.payload_for_claim(tenant, current))
    await dispatcher.finish(tenant, current)
    assert (await row(case, tenant, identifier))["mail_state"] == "delivered"


async def test_invitation_email_ciphertext_cannot_be_swapped(identity_case, monkeypatch):
    case = identity_case
    tenant = await owner_setup(case)
    first = await queue_invitation(case, monkeypatch)
    second = await queue_invitation(case, monkeypatch)
    ciphertext = (await row(case, tenant, first))["mail_ciphertext"]
    async with tenant_session(case.base.engine, tenant) as session:
        await session.execute(update(m.invitations).where(m.invitations.c.id == second).values(mail_ciphertext=ciphertext))
    transport = CapturingTransport()
    await InvitationMailDispatcher(case.base.engine, case.settings, transport).deliver_one(tenant, second)
    final = await row(case, tenant, second)
    assert final["mail_state"] == "dead_letter" and final["mail_last_error"] == "stored_mail_invalid"
    assert final["mail_ciphertext"] is None and transport.calls == []


async def test_invitation_email_local_recovery_after_lost_finalize_has_one_file(identity_case, monkeypatch):
    case = identity_case
    tenant = await owner_setup(case)
    identifier = await queue_invitation(case, monkeypatch)
    transport = LocalMailTransport(case.settings.development_mail_dir, case.settings.environment)
    dispatcher = InvitationMailDispatcher(case.base.engine, case.settings, transport)
    stale = await dispatcher.claim_one(tenant)
    payload = await dispatcher.payload_for_claim(tenant, stale)
    before_files = set(Path(case.settings.development_mail_dir).glob('*'))
    await transport.send(identifier, payload)
    original = (Path(case.settings.development_mail_dir) / f'{identifier}.json').read_bytes()
    # Simulate death after publication, before the DB status update.
    async with tenant_session(case.base.engine, tenant) as session:
        await session.execute(update(m.invitations).values(mail_claim_expires_at=utcnow() - timedelta(seconds=1)))
    await dispatcher.deliver_one(tenant)
    final = await row(case, tenant, identifier)
    assert final["mail_state"] == "delivered" and final["mail_attempts"] == 2
    assert (Path(case.settings.development_mail_dir) / f'{identifier}.json').read_bytes() == original
    assert set(Path(case.settings.development_mail_dir).glob('*')) - before_files == {
        Path(case.settings.development_mail_dir) / f'{identifier}.json'}


@pytest.mark.parametrize("permanent", [False, True])
async def test_invitation_email_retry_budget_and_permanent_failure_clear_ciphertext(identity_case, monkeypatch, permanent):
    case = identity_case
    tenant = await owner_setup(case)
    identifier = await queue_invitation(case, monkeypatch)
    if not permanent:
        async with tenant_session(case.base.engine, tenant) as session:
            await session.execute(update(m.invitations).values(mail_attempts=11))
    transport = CapturingTransport(MailDeliveryError("smtp_recipient_rejected", retryable=not permanent))
    await InvitationMailDispatcher(case.base.engine, case.settings, transport).deliver_one(tenant)
    final = await row(case, tenant, identifier)
    assert final["mail_state"] == "dead_letter" and final["mail_ciphertext"] is None
    assert final["mail_attempts"] == (1 if permanent else 12)


@pytest.mark.parametrize('operation', ['create', 'revoke'])
@pytest.mark.parametrize('revocation', ['logout', 'password_reset'])
async def test_invitation_mutation_waiting_for_workspace_lock_rechecks_session(identity_case, monkeypatch, operation, revocation):
    case = identity_case
    tenant = await owner_setup(case)
    email = (await case.client.get('/v1/auth/me')).json()['email']
    identifier = await queue_invitation(case, monkeypatch) if operation == 'revoke' else None
    waiting, backend = observe_sender_lock(monkeypatch, "workspace")
    pending = None
    try:
        async with tenant_session(case.base.engine, tenant) as blocker:
            blocker_pid = await blocker.scalar(text("SELECT pg_backend_pid()"))
            await blocker.execute(select(m.workspaces.c.id).with_for_update(key_share=True))
            pending = asyncio.create_task(sender(case.client.post('/v1/invitations', json={
                'email': 'synthetic-lock-race@example.com', 'role': 'billing_viewer'}) if operation == 'create'
                else case.client.delete(f'/v1/invitations/{identifier}')))
            await wait_for_owned_lock(case.base.admin, waiting, backend, blocker_pid)
            if revocation == 'logout':
                assert (await case.client.post('/v1/auth/logout')).status_code == 204
            else:
                assert (await case.client.post('/v1/auth/password-reset', json={'email': email})).status_code == 202
                token = next(json.loads(path.read_text())['token']
                    for path in Path(case.settings.development_mail_dir).glob('*.json')
                    if json.loads(path.read_text())['recipient'] == email
                    and json.loads(path.read_text())['purpose'] == 'reset_password')
                assert (await case.client.post('/v1/auth/password-reset/complete',
                    json={'token': token, 'password': PASSWORD + '-changed'})).status_code == 200
        result = await asyncio.wait_for(pending, timeout=5)
        assert result.status_code == 401 and result.json()['error']['code'] == 'session_invalid'
    finally:
        if pending is not None:
            await drain(pending)
    async with tenant_session(case.base.engine, tenant) as session:
        assert await session.scalar(select(func.count()).select_from(m.invitations)) == (0 if operation == 'create' else 1)
        assert await session.scalar(select(func.count()).select_from(m.audit).where(
            m.audit.c.action == ('invitation.created' if operation == 'create' else 'invitation.revoked'))) == 0
        if identifier:
            stored = (await session.execute(select(m.invitations).where(m.invitations.c.id == identifier))).mappings().one()
            assert stored['revoked_at'] is None and stored['mail_state'] == 'pending'
    assert not any(json.loads(path.read_text())['purpose'] == 'workspace_invitation'
        for path in Path(case.settings.development_mail_dir).glob('*.json'))


@pytest.mark.parametrize('state', ['pending', 'dispatching'])
async def test_invitation_acceptance_cancels_unsent_mail_and_fences_claim(identity_case, monkeypatch, state):
    case = identity_case
    tenant = await owner_setup(case)
    app = create_app(case.settings, case.base.engine, case.engine)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url=ORIGIN,
            headers={'Origin': ORIGIN}) as recipient:
        email = await case.register(recipient)
        await case.login(recipient, email)
        identifier = await queue_invitation(case, monkeypatch, email=email)
        stored = await row(case, tenant, identifier)
        payload = decrypt_mail_payload(stored['mail_ciphertext'],
            {'tenant_id': str(tenant), 'invitation_id': str(identifier)}, case.settings.encryption_key)
        transport = CapturingTransport()
        dispatcher = InvitationMailDispatcher(case.base.engine, case.settings, transport)
        claim = await dispatcher.claim_one(tenant) if state == 'dispatching' else None
        assert (await recipient.post('/v1/invitations/accept', json={'token': payload['token']})).status_code == 200
        final = await row(case, tenant, identifier)
        assert final['used_at'] is not None and final['mail_state'] == 'canceled' and final['mail_ciphertext'] is None
        if claim:
            assert await dispatcher.payload_for_claim(tenant, claim) is None
            await dispatcher.finish(tenant, claim)
        assert not await dispatcher.deliver_one(tenant)
        assert transport.calls == []


async def test_invitation_revoke_during_physical_io_does_not_hold_database_lock(identity_case, monkeypatch):
    case = identity_case
    tenant = await owner_setup(case)
    identifier = await queue_invitation(case, monkeypatch)
    started, release = asyncio.Event(), asyncio.Event()

    class BlockingTransport:
        async def send(self, mail_id, payload):
            started.set()
            await release.wait()

    dispatcher = InvitationMailDispatcher(case.base.engine, case.settings, BlockingTransport())
    delivery = asyncio.create_task(dispatcher.deliver_one(tenant))
    try:
        await asyncio.wait_for(started.wait(), timeout=5)
        # Completion while send is blocked proves the transaction locks are gone.
        result = await asyncio.wait_for(case.client.delete(f'/v1/invitations/{identifier}'), timeout=5)
        assert result.status_code == 204
        assert (await row(case, tenant, identifier))['mail_state'] == 'canceled'
    finally:
        release.set()
        await asyncio.wait_for(delivery, timeout=5)
    final = await row(case, tenant, identifier)
    assert final['revoked_at'] is not None and final['mail_state'] == 'canceled'
    assert final['mail_delivered_at'] is None and final['mail_ciphertext'] is None


async def test_invitation_local_disk_outage_keeps_committed_retryable_intent(identity_case):
    case = identity_case
    tenant = await owner_setup(case)
    broken = Path(case.settings.development_mail_dir) / 'synthetic-not-a-directory'
    broken.write_text('Synthetic blocked directory')
    settings = replace(case.settings, development_mail_dir=str(broken))
    app = create_app(settings, case.base.engine, case.engine)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url=ORIGIN,
            headers=dict(case.client.headers), cookies=case.client.cookies) as client:
        result = await client.post('/v1/invitations', json={
            'email': 'synthetic-disk-outage@example.com', 'role': 'billing_viewer'})
    assert result.status_code == 201
    identifier = UUID(result.json()['id'])
    stored = await row(case, tenant, identifier)
    assert stored['mail_state'] == 'pending' and stored['mail_attempts'] == 1
    assert stored['mail_last_error'] == 'local_mail_unavailable' and stored['mail_ciphertext']
    async with tenant_session(case.base.engine, tenant) as session:
        await session.execute(update(m.invitations).where(m.invitations.c.id == identifier)
            .values(mail_next_attempt_at=utcnow() - timedelta(seconds=1)))
    await InvitationMailDispatcher(case.base.engine, case.settings,
        LocalMailTransport(case.settings.development_mail_dir, case.settings.environment)).deliver_one(tenant)
    assert (await row(case, tenant, identifier))['mail_state'] == 'delivered'
