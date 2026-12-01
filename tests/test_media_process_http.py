"""Actual cookie/MFA ASGI+PG paths on0030; no TCP or physical-death proof.

Reuse the unchanged0029 HTTP setup/scenarios with an explicitly upgraded owned
clone and registered synthetic SQL owner. Registration here is admin SET ROLE,
not an OS observation. Root alone supplies validated test-role URLs and runs it.
"""
from dataclasses import replace
from uuid import UUID, uuid4

import pytest
import sqlalchemy as sa

from messenger_platform_api import media_uploads
from test_media_storage_quarantine import quarantine_scratch as _raw_quarantine_fixture
from test_media_process_storage import _register, _supervisor, _upgrade
import test_media_upload_http as legacy


raw_quarantine_scratch = _raw_quarantine_fixture


@pytest.fixture
async def quarantine_scratch(raw_quarantine_scratch, monkeypatch):
    fixture = raw_quarantine_scratch
    # Each pytest case owns a different event loop. Keep the real process-wide
    # admission shared by every app in this case, without carrying loop affinity
    # from a completed, independent synthetic API lifetime.
    monkeypatch.setattr(media_uploads, '_PROCESS_ADMISSION', media_uploads.intake.ProcessUploadAdmission())
    await _upgrade(fixture)
    fixture.domain, fixture.supervisor, fixture.host, fixture.registered = uuid4(), uuid4(), uuid4(), []
    activated = await _supervisor(fixture, "media_process_domain_activate", expected=None, new=fixture.domain)
    assert activated == {"activated": True, "domain_id": str(fixture.domain)}
    fixture.api_process_owner = await _register(fixture)
    original_factory = legacy.create_app

    def bound_factory(settings, *args, **kwargs):
        owner = fixture.api_process_owner.capability
        configured = replace(settings, media_recovery_domain_id=str(owner.domain_id),
            media_process_owner_id=str(owner.owner_id), media_process_owner_secret=owner._secret.hex())
        return original_factory(configured, *args, **kwargs)

    monkeypatch.setattr(legacy, "create_app", bound_factory)
    yield fixture


media_http_case = legacy.media_http_case


async def _no_held_binding(case):
    async with case.fixture.admin.connect() as connection, connection.begin():
        await connection.execute(sa.text('SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY'))
        assert await connection.scalar(sa.text('SELECT version_num FROM public.alembic_version')) == '0030'
        assert await connection.scalar(sa.text('SELECT count(*) FROM public.media_receive_ownership')) == 0
        assert await connection.scalar(sa.text("SELECT count(*) FROM public.media_receive_controls WHERE state='held'")) == 0


async def test_bound_http_large_upload_lost_ack_replay_and_delete(media_http_case):
    case = media_http_case
    await legacy.test_http_large_upload_lost_acks_replay_cap_zero_conversion_and_delete_retains_charge(case)
    await _no_held_binding(case)


async def test_bound_http_cookie_csrf_origin_and_revocation_before_receive(media_http_case):
    case = media_http_case
    await legacy.test_http_cookie_csrf_origin_and_revocation_reject_raw_before_receive_without_mutation(case)
    await _no_held_binding(case)


async def test_bound_http_cap_and_raw_alias_denials_are_atomic(media_http_case):
    case = media_http_case
    await legacy.test_http_cap_rejection_is_atomic_and_raw_aliases_keep_default_413_collector(case)
    await _no_held_binding(case)


async def test_actual_bound_claim_precedes_body_and_bad_hash_cleanup_allows_original_ticket_retry(media_http_case):
    case = media_http_case
    reserved = await case.client.post('/v1/media/uploads', json=legacy._body(case),
        headers={'Idempotency-Key': 'synthetic-bound-body-failure'})
    legacy._status(reserved, 201)
    descriptor = reserved.json()
    upload = UUID(descriptor['upload_id'])
    path = f'/v1/media/uploads/{upload}/content'
    ticket = descriptor['upload_ticket']
    original_app = case.app
    observed = []

    async def observe(scope, receive, send):
        async def body():
            if not observed:
                # This deliberate test query adds an await inside receive. It
                # witnesses the already committed binding, not untouched TCP
                # timing, physical process identity or native task ownership.
                async with case.fixture.admin.connect() as connection, connection.begin():
                    await connection.execute(sa.text('SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY'))
                    row = (await connection.execute(sa.text("SELECT r.state,r.lease_id,r.generation,r.deadline,"
                        "b.owner_id,b.domain_id,b.lease_id AS bound_lease,b.generation AS bound_generation,"
                        "b.session_id,u.uploader_session_id,b.tenant_id,b.account_id,b.conversation_id "
                        "FROM public.media_receive_controls r JOIN public.media_receive_ownership b USING(upload_id) "
                        "JOIN public.media_uploads u ON u.id=r.upload_id WHERE r.upload_id=:upload"),
                        {'upload': upload})).mappings().one()
                    owner = case.fixture.api_process_owner.capability
                    assert row['state'] == 'held' and row['generation'] == row['bound_generation'] == 1
                    assert row['lease_id'] == row['bound_lease']
                    assert row['owner_id'] == owner.owner_id and row['domain_id'] == owner.domain_id
                    assert row['session_id'] == row['uploader_session_id']
                    assert (row['tenant_id'], row['account_id'], row['conversation_id']) == (
                        case.tenant, case.account, case.conversation)
                    observed.append((row['lease_id'], row['generation'], row['deadline']))
            return await receive()
        await original_app(scope, body, send)

    case.app = observe
    try:
        bad = bytes((legacy.BODY[0] ^ 1,)) + legacy.BODY[1:]
        status, payload, received = await legacy._asgi(case, 'PUT', path, body=bad,
            headers={'X-Media-Upload-Ticket': ticket})
        assert status == 422 and received >= 2 and len(observed) == 1
        legacy._error_code(payload, 'upload_digest_mismatch')
    finally:
        case.app = original_app
    assert await case.app.state.media_upload_service.drain_cleanup()
    await _no_held_binding(case)
    async with case.fixture.admin.connect() as connection, connection.begin():
        await connection.execute(sa.text('SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY'))
        row = (await connection.execute(sa.text("SELECT lease_id,generation,deadline FROM public.media_receive_controls "
            "WHERE upload_id=:upload"), {'upload': upload})).one()
        assert tuple(row) == observed[0]
        assert await connection.scalar(sa.text('SELECT count(*) FROM public.media_blobs WHERE upload_id=:upload'),
            {'upload': upload}) == 0
        assert await connection.scalar(sa.text('SELECT count(*) FROM public.media_scan_jobs WHERE upload_id=:upload'),
            {'upload': upload}) == 0
    usage = await legacy._usage(case)
    assert usage[0] == len(legacy.BODY) and usage[1] == 0 and usage[2] + usage[3] == 65536
    retried = await case.client.put(path, content=legacy.BODY,
        headers={'Content-Type': 'application/octet-stream', 'X-Media-Upload-Ticket': ticket})
    legacy._status(retried, 202)
    await legacy._assert_ciphertext_decrypts(case, str(upload))
    await _no_held_binding(case)
    async with case.fixture.admin.connect() as connection, connection.begin():
        await connection.execute(sa.text('SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY'))
        row = (await connection.execute(sa.text("SELECT state,lease_id,generation FROM public.media_receive_controls "
            "WHERE upload_id=:upload"), {'upload': upload})).one()
        assert row.state == 'committed' and row.generation == 2 and row.lease_id != observed[0][0]
        for table in ('media_blobs', 'media_scan_jobs'):
            assert await connection.scalar(sa.text('SELECT count(*) FROM public.' + table + ' WHERE upload_id=:upload'),
                {'upload': upload}) == 1
