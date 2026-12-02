"""Owned PostgreSQL + real lifespan/auth HTTP integration, prepared source only.

HTTPX uses ASGITransport; the explicit ASGI2.3 harness observes body reads and
discards completed response bodies to model lost ACKs. Neither is uvicorn/TCP
evidence. Registration, local-mail verification, cookie login, TOTP confirmation,
workspace/account creation and startup guards are actual application paths.
All databases, mail files, users, keys and payloads are new synthetic fixtures.
Only root executes this file. Existing DEV/TEST databases and fixtures stay intact.
"""
from __future__ import annotations

import asyncio
import base64
from dataclasses import dataclass, field
import hashlib
import json
import os
import re
import secrets
from uuid import UUID, uuid4

from cryptography.fernet import Fernet
import httpx
import pyotp
import pytest
import sqlalchemy as sa
from sqlalchemy.engine import make_url

from messenger_platform_api import (
    billing_models as bm, conversation_models as cm, inbox_storage_models as storage,
    media_storage_models as media, models as m,
)
from messenger_platform_api.config import Settings
from messenger_platform_api.db import make_engine, tenant_session
from messenger_platform_api.main import create_app
from messenger_platform_api.media_blob_crypto import EncryptedMediaBlob, MediaBlobBinding, MediaKeyRing, open_blob
from test_media_storage_quarantine import _fingerprints, quarantine_scratch as _quarantine_fixture


quarantine_scratch = _quarantine_fixture
ORIGIN = "http://127.0.0.1:5173"
PASSWORD = "Synthetic-http-password-219!"
BODY = b"SYNTHETIC_MEDIA_HTTP_ONLY\n"*4096
SHA256 = hashlib.sha256(BODY).hexdigest()
MEDIA_COLUMNS = ("media_payload_reserved_bytes", "media_payload_retained_bytes",
    "media_metadata_reserved_bytes", "media_metadata_retained_bytes")


@dataclass
class HttpCase:
    fixture: object = field(repr=False)
    app: object = field(repr=False)
    client: httpx.AsyncClient = field(repr=False)
    ring: MediaKeyRing = field(repr=False)
    tenant: UUID
    account: UUID
    conversation: UUID
    user: UUID
    membership: UUID


def _status(response, expected):
    assert response.status_code == expected, "synthetic_http_status_mismatch"


def _verification_token(folder, recipient):
    found, token = 0, None
    for path in folder.glob("*.json"):
        payload = json.loads(path.read_text(encoding="utf-8"))
        if payload.get("recipient") == recipient and payload.get("purpose") == "verify_email":
            found += 1
            token = payload["token"]
    assert found == 1, "synthetic_local_verification_mail_missing"
    return token


@pytest.fixture
async def media_http_case(quarantine_scratch, tmp_path):
    fixture = quarantine_scratch
    # Parse only this explicitly named TEST role when root executes the fixture.
    # The actual target is always the already owned UUID-marked clone.
    supplied = os.getenv("TEST_IDENTITY_DATABASE_URL")
    if not supplied:
        pytest.skip("Dedicated identity test role required for owned HTTP rehearsal")
    source = make_url(supplied)
    if (source.drivername != "postgresql+asyncpg" or source.host != "127.0.0.1" or source.port != 55432
            or source.database != "messenger_platform_test" or source.query or not source.username
            or not re.fullmatch(r"[a-z_][a-z0-9_]{0,62}", source.username)):
        pytest.fail("HTTP scratch refuses remote host, another source database, URL override or unsafe role")
    assert re.fullmatch(r"mp_media_quarantine_[a-f0-9]{32}", fixture.database)
    async with fixture.admin.connect() as connection:
        owned = (await connection.execute(sa.text("SELECT current_database(),shobj_description(oid,'pg_database') "
            "FROM pg_database WHERE datname=current_database()"))).one()
        assert tuple(owned) == (fixture.database, fixture.marker)
    identity_url = source.set(database=fixture.database).render_as_string(hide_password=False)
    identity_engine = make_engine(identity_url, pool_size=3, max_overflow=0)
    mail = tmp_path / "synthetic-identity-mail"
    key_id, key = "synthetic_http", secrets.token_bytes(32)
    ring = MediaKeyRing(key_id, {key_id: key})
    settings = Settings(database_url=fixture.runtime.url.render_as_string(hide_password=False),
        identity_database_url=identity_url, environment="test", encryption_key=Fernet.generate_key().decode(),
        public_origin=ORIGIN, development_mail_dir=str(mail), identity_mail_transport="local",
        allow_smtp_identity_email=False, billing_fake_enabled=False, media_uploads_enabled=True,
        media_key_ring_json=json.dumps({"active_key_id": key_id,
            "keys": {key_id: base64.urlsafe_b64encode(key).decode("ascii")}}))
    try:
        app = create_app(settings, engine=fixture.runtime, identity_engine=identity_engine)
        async with app.router.lifespan_context(app):
            # Actual in-process HTTP integration, without a listening socket.
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url=ORIGIN,
                    headers={"Origin": ORIGIN, "X-MP-Bootstrap": "1"}, timeout=10) as client:
                email = "synthetic-http-"+uuid4().hex+"@example.com"
                registered = await client.post("/v1/auth/register", json={"email": email, "password": PASSWORD})
                _status(registered, 202)
                if "token" in registered.json():
                    raise AssertionError("identity_verification_token_exposed")
                token = _verification_token(mail, email)
                verified = await client.post("/v1/auth/verify-email", json={"token": token})
                _status(verified, 200)
                token = None
                logged_in = await client.post("/v1/auth/login", json={"email": email, "password": PASSWORD})
                _status(logged_in, 200)
                client.headers["X-CSRF-Token"] = logged_in.json()["csrf_token"]
                enrolled = await client.post("/v1/auth/mfa/enroll")
                _status(enrolled, 200)
                totp = pyotp.parse_uri(enrolled.json()["provisioning_uri"])
                confirmed = await client.post("/v1/auth/mfa/confirm", json={"otp": totp.now()})
                _status(confirmed, 200)
                client.headers["X-CSRF-Token"] = confirmed.json()["csrf_token"]
                created = await client.post("/v1/workspaces", json={"name": "Synthetic media HTTP", "region": "local"})
                _status(created, 201)
                tenant = UUID(created.json()["id"])
                client.headers["X-Workspace-ID"] = str(tenant)
                created = await client.post("/v1/accounts", json={"name": "Synthetic HTTP simulator", "connector_type": "simulator"})
                _status(created, 201)
                account = UUID(created.json()["id"])
                _status(await client.post(f"/v1/accounts/{account}/start"), 200)
                me = await client.get("/v1/auth/me")
                _status(me, 200)
                assert me.json()["mfa_verified"] is True
                user = UUID(me.json()["id"])
                conversation = uuid4()
                async with tenant_session(fixture.runtime, tenant) as session:
                    membership = await session.scalar(sa.select(m.memberships.c.id).where(
                        m.memberships.c.tenant_id == tenant, m.memberships.c.user_id == user))
                    assert membership is not None
                    await session.execute(cm.conversations.insert().values(id=conversation, tenant_id=tenant,
                        account_id=account, destination_kind="chat", destination_id="synthetic-http-"+uuid4().hex,
                        synthetic=True))
                yield HttpCase(fixture, app, client, ring, tenant, account, conversation, user, UUID(str(membership)))
        assert app.state.media_cleanup_healthy is True
    finally:
        # Lifespan owns normal disposal and cleanup; this also covers setup failure.
        await identity_engine.dispose()


def _body(case):
    assert 65536 < len(BODY) <= 2097152
    return {"conversation_id": str(case.conversation), "byte_length": len(BODY), "sha256": SHA256,
        "media_type": "text/plain", "display_filename": 'Synthetic HTTP 私用 "quote".txt'}


def _public(value, *, allow_ticket=False):
    if isinstance(value, dict):
        forbidden = {"blob_id", "ticket_id", "tenant_id", "actor", "delete_actor", "cookie_hash", "session_id",
            "ciphertext", "wrapped_dek", "payload_nonce", "wrap_nonce", "key_id", "csrf_token", "token"}
        if not allow_ticket:
            forbidden.add("upload_ticket")
        if forbidden & set(value):
            raise AssertionError("private_media_http_field_exposed")
        for item in value.values():
            _public(item, allow_ticket=allow_ticket)
    elif isinstance(value, list):
        for item in value:
            _public(item, allow_ticket=allow_ticket)


def _error_code(value, expected):
    _public(value)
    if type(value) is not dict or type(value.get("error")) is not dict or value["error"].get("code") != expected:
        raise AssertionError("synthetic_http_error_code_mismatch")


async def _fingerprint(case):
    async with case.fixture.admin.connect() as connection:
        return await _fingerprints(connection)


async def _usage(case):
    async with case.fixture.admin.connect() as connection:
        row = (await connection.execute(sa.select(storage.resource_usage).where(
            storage.resource_usage.c.tenant_id == case.tenant))).mappings().one()
        return tuple(row[name] for name in MEDIA_COLUMNS)


async def _cap(case, value):
    async with case.fixture.admin.begin() as connection:
        await connection.execute(bm.subscriptions.update().where(bm.subscriptions.c.tenant_id == case.tenant)
            .values(storage_bytes_limit=value))


async def _asgi(case, method, path, *, body=b"", headers=None, remove=(), raw_path=None,
        query=b"", forbid_receive=False, discard_body=False):
    """Full app, ASGI2.3; ACK loss discards output only after durable completion."""
    supplied = {"Content-Type": "application/octet-stream", "Content-Length": str(len(body)), **(headers or {})}
    request = case.client.build_request(method, path, headers=supplied)
    for name in remove:
        request.headers.pop(name, None)
    scope = {"type": "http", "asgi": {"version": "3.0", "spec_version": "2.3"}, "http_version": "1.1",
        "scheme": "http", "method": method, "path": path, "raw_path": raw_path if raw_path is not None else path.encode("ascii"),
        "root_path": "", "query_string": query, "headers": [(name.lower(), value) for name, value in request.headers.raw],
        "server": ("127.0.0.1", 5173), "client": ("127.0.0.1", 22001)}
    parts = [body[index:index+32768] for index in range(0, len(body), 32768)] or [b""]
    received, status, response_headers, output = 0, None, [], []
    finished = asyncio.Event()

    async def receive():
        nonlocal received
        received += 1
        if forbid_receive:
            raise AssertionError("media_http_received_body_before_authority_or_replay")
        if parts:
            part = parts.pop(0)
            return {"type": "http.request", "body": part, "more_body": bool(parts)}
        await finished.wait()
        return {"type": "http.disconnect"}

    async def send(message):
        nonlocal status, response_headers
        if message["type"] == "http.response.start":
            assert status is None, "duplicate_http_response_start"
            status, response_headers = message["status"], list(message["headers"])
        elif message["type"] == "http.response.body":
            if not discard_body:
                output.append(message.get("body", b""))
            if not message.get("more_body", False):
                finished.set()

    await asyncio.wait_for(case.app(scope, receive, send), 10)
    assert finished.is_set() and status is not None, "incomplete_http_response"
    assert (b"cache-control", b"no-store") in response_headers
    assert (b"x-content-type-options", b"nosniff") in response_headers
    payload = None if discard_body else json.loads(b"".join(output))
    return status, payload, received


async def _assert_ciphertext_decrypts(case, upload_id):
    async with case.fixture.admin.connect() as connection:
        row = (await connection.execute(sa.select(media.blobs).where(media.blobs.c.upload_id == UUID(upload_id)))).mappings().one()
    binding = MediaBlobBinding(case.tenant, case.account, case.conversation, UUID(upload_id), UUID(str(row["blob_id"])),
        SHA256, len(BODY), "text/plain")
    encrypted = EncryptedMediaBlob(row["key_id"], bytes(row["payload_nonce"]), bytes(row["ciphertext"]),
        bytes(row["wrapped_dek"]), bytes(row["wrap_nonce"]), row["aad_version"], row["wrap_version"])
    assert len(encrypted.ciphertext) == len(BODY)+16 and len(encrypted.wrapped_dek) == 48
    plaintext = open_blob(binding, encrypted, case.ring)
    assert len(plaintext) == len(BODY) and hashlib.sha256(plaintext).hexdigest() == SHA256


async def test_http_large_upload_lost_acks_replay_cap_zero_conversion_and_delete_retains_charge(media_http_case):
    case = media_http_case
    detail = await case.client.get(f"/v1/conversations/{case.conversation}")
    _status(detail, 200)
    assert detail.json()["media_uploads_available"] is True
    body, key = _body(case), "synthetic-http-reserve-ack"
    raw = json.dumps(body, ensure_ascii=False, separators=(",", ":")).encode()
    status, _, _ = await _asgi(case, "POST", "/v1/media/uploads", body=raw,
        headers={"Content-Type": "application/json", "Idempotency-Key": key}, discard_body=True)
    assert status == 201
    # The first response was discarded; a real HTTPX retry recovers one intent.
    after_reserve = await _fingerprint(case)
    replay = await case.client.post("/v1/media/uploads", json=body, headers={"Idempotency-Key": key})
    _status(replay, 201)
    reserved = replay.json()
    _public(reserved, allow_ticket=True)
    assert reserved["state"] == "reserved" and reserved["version"] == 1
    assert await _fingerprint(case) == after_reserve
    upload_id, ticket = reserved["upload_id"], reserved["upload_ticket"]
    assert type(ticket) is str
    path = f"/v1/media/uploads/{upload_id}/content"
    usage = await _usage(case)
    assert usage[0] == len(BODY) and usage[1] == 0 and usage[2]+usage[3] == 65536
    await _cap(case, 0)
    # Admission already paid the full future bound; conversion must still work.
    status, _, received = await _asgi(case, "PUT", path, body=BODY,
        headers={"X-Media-Upload-Ticket": ticket}, discard_body=True)
    assert status == 202 and received >= 2
    await _assert_ciphertext_decrypts(case, upload_id)
    after_commit = await _fingerprint(case)
    status, committed, received = await _asgi(case, "PUT", path, forbid_receive=True,
        headers={"Content-Length": str(len(BODY)), "X-Media-Upload-Ticket": ticket})
    assert status == 202 and received == 0
    assert committed["state"] == "quarantined" and committed["version"] == 2
    _public(committed)
    retried = await case.client.put(path, content=BODY,
        headers={"Content-Type": "application/octet-stream", "X-Media-Upload-Ticket": ticket})
    _status(retried, 202)
    _public(retried.json())
    assert retried.json() == committed
    assert await _fingerprint(case) == after_commit
    metadata = await case.client.get(f"/v1/media/{upload_id}")
    _status(metadata, 200)
    _public(metadata.json())
    assert metadata.json()["state"] == "quarantined" and metadata.json()["allowed_actions"] == ["delete"]
    listing = await case.client.get(f"/v1/conversations/{case.conversation}/media")
    _status(listing, 200)
    _public(listing.json())
    assert [item["upload_id"] for item in listing.json()["items"]] == [upload_id]
    assert await _fingerprint(case) == after_commit
    usage = await _usage(case)
    assert usage[0] == 0 and usage[1] == len(BODY) and usage[2]+usage[3] == 65536
    deleted = await case.client.request("DELETE", f"/v1/media/{upload_id}", json={"expected_version": 2},
        headers={"Idempotency-Key": "synthetic-http-delete"})
    _status(deleted, 200)
    _public(deleted.json())
    assert deleted.json()["state"] == "deleted" and deleted.json()["version"] == 3
    _status(await case.client.get(f"/v1/media/{upload_id}"), 404)
    after_delete = await _usage(case)
    assert after_delete[0] == 0 and after_delete[1] == len(BODY) and after_delete[2]+after_delete[3] == 65536
    async with case.fixture.admin.connect() as connection:
        assert await connection.scalar(sa.select(sa.func.count()).select_from(media.blobs).where(
            media.blobs.c.upload_id == UUID(upload_id), media.blobs.c.ciphertext.is_not(None), media.blobs.c.purged_at.is_(None))) == 1
        for action in ("reserve", "quarantine", "delete"):
            total = sa.select(sa.func.count()).select_from(m.audit).where(
                m.audit.c.tenant_id == case.tenant, m.audit.c.action == "inbox.media_"+action)
            assert await connection.scalar(total) == 1
            assert await connection.scalar(total.where(m.audit.c.object_id == UUID(upload_id),
                m.audit.c.actor_user_id == case.user)) == 1


async def test_http_cookie_csrf_origin_and_revocation_reject_raw_before_receive_without_mutation(media_http_case):
    case = media_http_case
    reserved = await case.client.post("/v1/media/uploads", json=_body(case),
        headers={"Idempotency-Key": "synthetic-http-denial"})
    _status(reserved, 201)
    value = reserved.json()
    path = f"/v1/media/uploads/{value['upload_id']}/content"
    base = {"Content-Length": str(len(BODY)), "X-Media-Upload-Ticket": value["upload_ticket"]}
    for changes, remove, expected, code in (
        ({}, ("cookie",), 401, "session_invalid"),
        ({"X-CSRF-Token": "synthetic-invalid"}, (), 403, "csrf_invalid"),
        ({"Origin": "https://synthetic-attacker.example"}, (), 403, "origin_not_allowed"),
    ):
        before = await _fingerprint(case)
        status, payload, received = await _asgi(case, "PUT", path, headers={**base, **changes},
            remove=remove, forbid_receive=True)
        assert status == expected and received == 0
        _error_code(payload, code)
        assert await _fingerprint(case) == before
    async with tenant_session(case.fixture.runtime, case.tenant) as session:
        await session.execute(m.memberships.update().where(m.memberships.c.id == case.membership)
            .values(revoked_at=sa.func.clock_timestamp()))
    before = await _fingerprint(case)
    status, payload, received = await _asgi(case, "PUT", path, headers=base, forbid_receive=True)
    assert status == 404 and received == 0
    _error_code(payload, "not_found")
    assert await _fingerprint(case) == before
    usage = await _usage(case)
    assert usage[0] == len(BODY) and usage[1] == 0 and usage[2]+usage[3] == 65536
    async with case.fixture.admin.connect() as connection:
        assert await connection.scalar(sa.select(sa.func.count()).select_from(media.blobs)) == 0
        assert await connection.scalar(sa.select(sa.func.count()).select_from(media.scan_jobs)) == 0


async def test_http_cap_rejection_is_atomic_and_raw_aliases_keep_default_413_collector(media_http_case):
    case = media_http_case
    await _cap(case, 0)
    before = await _fingerprint(case)
    rejected = await case.client.post("/v1/media/uploads", json=_body(case),
        headers={"Idempotency-Key": "synthetic-http-cap"})
    _status(rejected, 409)
    _error_code(rejected.json(), "media_storage_limit")
    assert await _fingerprint(case) == before
    lower = "/v1/media/uploads/abcdefab-cdef-4abc-8def-abcdefabcdef/content"
    upper = "/v1/media/uploads/ABCDEFAB-CDEF-4ABC-8DEF-ABCDEFABCDEF/content"
    for method, path, query in (("POST", lower, b""), ("PUT", lower, b"x=1"), ("PUT", upper, b"")):
        status, payload, received = await _asgi(case, method, path, body=BODY, query=query,
            headers={"X-Media-Upload-Ticket": "synthetic-invalid-ticket"})
        assert status == 413 and received > 0
        _error_code(payload, "request_too_large")
        assert await _fingerprint(case) == before
    async with case.fixture.admin.connect() as connection:
        for table in (media.uploads, media.admissions, media.allocations, media.measurements, media.metadata_slots):
            assert await connection.scalar(sa.select(sa.func.count()).select_from(table)) == 0
