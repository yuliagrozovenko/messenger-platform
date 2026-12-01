"""Owned-clone real Uvicorn/h11/TCP tests; source preparation is not execution.

No ASGITransport, replaced authority, injected app or mock SQL is used. Expect
100 calibration followed by headers-only final decisions observes wire ordering,
not the absence of later ASGI disconnect receives. Only root runs this file.
"""
from __future__ import annotations

import asyncio
import base64
from dataclasses import dataclass, field
import json
import os
from pathlib import Path
import re
import secrets
import socket
import subprocess
import sys
from uuid import UUID, uuid4

from cryptography.fernet import Fernet
import h11
import httpx
import pyotp
import pytest
import sqlalchemy as sa
from sqlalchemy.engine import make_url

from messenger_platform_api import conversation_models as cm, media_storage_models as media, models as m
from messenger_platform_api.db import tenant_session
from messenger_platform_api.media_blob_crypto import MediaKeyRing
from test_media_storage_quarantine import quarantine_scratch as _quarantine_fixture
from test_media_upload_http import (
    BODY, PASSWORD, _assert_ciphertext_decrypts, _body, _cap, _error_code, _fingerprint,
    _public, _status, _usage, _verification_token,
)


quarantine_scratch = _quarantine_fixture
ROOT = Path(__file__).resolve().parents[1]
_HEADER_LIMIT, _RESPONSE_LIMIT = 16384, 65536


@dataclass(repr=False)
class TcpServer:
    process: subprocess.Popen
    listener: socket.socket
    ready: Path
    stopped: Path
    origin: str
    port: int
    ring: MediaKeyRing
    mail: Path


@dataclass
class TcpCase:
    fixture: object = field(repr=False)
    server: TcpServer = field(repr=False)
    client: httpx.AsyncClient = field(repr=False)
    ring: MediaKeyRing = field(repr=False)
    tenant: UUID
    account: UUID
    conversation: UUID
    user: UUID
    membership: UUID


@dataclass
class WireReply:
    status: int
    payload: object = field(repr=False)
    informationals: tuple[int, ...]
    body_bytes_sent: int


def _identity_url(fixture):
    supplied = os.getenv("TEST_IDENTITY_DATABASE_URL")
    if not supplied:
        pytest.skip("Dedicated identity test role required for owned TCP rehearsal")
    try:
        source = make_url(supplied)
        valid = (source.drivername == "postgresql+asyncpg" and source.host == "127.0.0.1"
            and source.port == 55432 and source.database == "messenger_platform_test"
            and not source.query and source.username
            and re.fullmatch(r"[a-z_][a-z0-9_]{0,62}", source.username))
        if not valid:
            raise ValueError("media_tcp_identity_source_invalid")
        return source.set(database=fixture.database).render_as_string(hide_password=False)
    except Exception:
        raise AssertionError("media_tcp_identity_source_invalid") from None


def _child_environment(fixture, identity_url, origin, mail, key_id, key):
    # Never inherit TEST_* admin/maintenance URLs, SMTP, proxies, PYTHONPATH or
    # unrelated credentials. Values below are new private fixture capabilities.
    system = {"PATH", "PATHEXT", "SYSTEMROOT", "WINDIR", "COMSPEC", "TEMP", "TMP",
        "USERPROFILE", "APPDATA", "LOCALAPPDATA"}
    env = {name: value for name, value in os.environ.items() if name.upper() in system}
    roots = ("apps/api", "apps/jobs", "packages/contracts/src", "packages/common/src",
        "apps/connector-max/src", "apps/connector-whatsapp/src")
    paths = [str(ROOT / path) for path in roots]
    executable = sys.executable
    if os.name == "nt":
        # Avoid the Windows venv redirector: the owned PID is the actual server.
        executable = sys._base_executable
        paths.insert(0, str(Path(sys.prefix) / "Lib" / "site-packages"))
    env.update(PYTHONPATH=os.pathsep.join(paths), PYTHONNOUSERSITE="1", PYTHONUNBUFFERED="1",
        DATABASE_URL=fixture.runtime.url.render_as_string(hide_password=False),
        IDENTITY_DATABASE_URL=identity_url, DATABASE_POOL_SIZE="2", DATABASE_MAX_OVERFLOW="0",
        APP_ENV="test", APP_ENCRYPTION_KEY=Fernet.generate_key().decode("ascii"), PUBLIC_ORIGIN=origin,
        DEVELOPMENT_MAIL_DIR=str(mail), IDENTITY_MAIL_TRANSPORT="local", ALLOW_SMTP_IDENTITY_EMAIL="0",
        BILLING_FAKE_ENABLED="0", MEDIA_UPLOADS_ENABLED="1", MEDIA_KEY_RING_JSON=json.dumps({
            "active_key_id": key_id, "keys": {key_id: base64.urlsafe_b64encode(key).decode("ascii")}}))
    return executable, env


async def _wait_ready(server):
    deadline = asyncio.get_running_loop().time()+20
    while asyncio.get_running_loop().time() < deadline:
        if server.process.poll() is not None:
            raise AssertionError("media_tcp_child_exited_before_ready")
        if server.ready.exists():
            if server.ready.read_text(encoding="ascii") != str(server.process.pid):
                raise AssertionError("media_tcp_ready_pid_mismatch")
            return
        # Polling schedules inspection of an actual post-startup PID marker;
        # elapsed time or an open port alone is never the readiness oracle.
        await asyncio.sleep(0.05)
    raise AssertionError("media_tcp_child_start_timeout")


async def _stop_server(server):
    process, forced = server.process, False
    try:
        if process.stdin is not None and not process.stdin.closed:
            try:
                if process.poll() is None:
                    process.stdin.write(b"stop\n")
                    process.stdin.flush()
            except (BrokenPipeError, OSError):
                pass
            finally:
                # Also EOF if stop could not be written; parent death closes
                # this sole writer automatically, triggering the same watcher.
                try:
                    process.stdin.close()
                except (BrokenPipeError, OSError):
                    pass
        try:
            await asyncio.to_thread(process.wait, timeout=5)
        except subprocess.TimeoutExpired:
            forced = True
            if process.poll() is None:
                process.terminate()
            try:
                await asyncio.to_thread(process.wait, timeout=3)
            except subprocess.TimeoutExpired:
                if process.poll() is None:
                    process.kill()
                await asyncio.to_thread(process.wait, timeout=3)
    except Exception:
        raise AssertionError("media_tcp_owned_child_cleanup_failed") from None
    finally:
        server.listener.close()
    if (forced or process.poll() != 0 or server.listener.fileno() != -1 or not server.stopped.exists()
            or server.stopped.read_text(encoding="ascii") != str(process.pid)):
        raise AssertionError("media_tcp_graceful_shutdown_not_proven")


@pytest.fixture
async def media_tcp_server(quarantine_scratch, tmp_path):
    fixture = quarantine_scratch
    identity_url = _identity_url(fixture)
    if not re.fullmatch(r"mp_media_quarantine_[a-f0-9]{32}", fixture.database):
        raise AssertionError("media_tcp_owned_database_name_invalid")
    async with fixture.admin.connect() as connection:
        owned = (await connection.execute(sa.text("SELECT current_database(),shobj_description(oid,'pg_database') "
            "FROM pg_database WHERE datname=current_database()"))).one()
        if tuple(owned) != (fixture.database, fixture.marker):
            raise AssertionError("media_tcp_owned_database_marker_invalid")
    listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    server = None
    try:
        option = socket.SO_EXCLUSIVEADDRUSE if os.name == "nt" else socket.SO_REUSEADDR
        listener.setsockopt(socket.SOL_SOCKET, option, 1)
        listener.bind(("127.0.0.1", 0))
        listener.listen(32)
        port = listener.getsockname()[1]
        origin, mail = f"http://127.0.0.1:{port}", tmp_path / "synthetic-tcp-mail"
        key_id, key = "synthetic_tcp", secrets.token_bytes(32)
        executable, env = _child_environment(fixture, identity_url, origin, mail, key_id, key)
        ready, stopped = tmp_path / "api.ready", tmp_path / "api.stopped"
        process = subprocess.Popen([executable, "-m", "scripts.media_upload_tcp_child"], cwd=ROOT, env=env,
            stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, close_fds=True,
            creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0,
            **({"pass_fds": (listener.fileno(),)} if os.name != "nt" else {}))
        server = TcpServer(process, listener, ready, stopped, origin, port,
            MediaKeyRing(key_id, {key_id: key}), mail)
        control = {"ready_path": str(ready), "stopped_path": str(stopped)}
        if os.name == "nt":
            control["socket_share"] = base64.b64encode(listener.share(process.pid)).decode("ascii")
        else:
            control["socket_fd"] = listener.fileno()
        process.stdin.write(json.dumps(control).encode("ascii")+b"\n")
        process.stdin.flush()
        # Deliberately keep stdin open for stop/EOF lifetime ownership.
        await _wait_ready(server)
        yield server
    finally:
        if server is None:
            listener.close()
        else:
            cleanup = asyncio.create_task(_stop_server(server), name="owned-media-tcp-shutdown")
            try:
                await asyncio.shield(cleanup)
            except asyncio.CancelledError:
                # Caller cancellation does not abandon its direct child. The
                # shutdown coroutine has its own 5+3+3 second process bounds.
                await asyncio.wait_for(asyncio.shield(cleanup), 12)
                raise


async def _authenticate(fixture, server, client):
    try:
        async with asyncio.timeout(30):
            email = "synthetic-tcp-"+uuid4().hex+"@example.com"
            response = await client.post("/v1/auth/register", json={"email": email, "password": PASSWORD})
            _status(response, 202)
            if "token" in response.json():
                raise AssertionError("identity_verification_token_exposed")
            token = _verification_token(server.mail, email)
            _status(await client.post("/v1/auth/verify-email", json={"token": token}), 200)
            token = None
            response = await client.post("/v1/auth/login", json={"email": email, "password": PASSWORD})
            _status(response, 200)
            client.headers["X-CSRF-Token"] = response.json()["csrf_token"]
            response = await client.post("/v1/auth/mfa/enroll")
            _status(response, 200)
            totp = pyotp.parse_uri(response.json()["provisioning_uri"])
            response = await client.post("/v1/auth/mfa/confirm", json={"otp": totp.now()})
            _status(response, 200)
            client.headers["X-CSRF-Token"] = response.json()["csrf_token"]
            response = await client.post("/v1/workspaces", json={"name": "Synthetic media TCP", "region": "local"})
            _status(response, 201)
            tenant = UUID(response.json()["id"])
            client.headers["X-Workspace-ID"] = str(tenant)
            response = await client.post("/v1/accounts", json={"name": "Synthetic TCP simulator", "connector_type": "simulator"})
            _status(response, 201)
            account = UUID(response.json()["id"])
            _status(await client.post(f"/v1/accounts/{account}/start"), 200)
            response = await client.get("/v1/auth/me")
            _status(response, 200)
            if response.json().get("mfa_verified") is not True:
                raise AssertionError("media_tcp_genuine_mfa_missing")
            user, conversation = UUID(response.json()["id"]), uuid4()
            async with tenant_session(fixture.runtime, tenant) as session:
                membership = await session.scalar(sa.select(m.memberships.c.id).where(
                    m.memberships.c.tenant_id == tenant, m.memberships.c.user_id == user))
                if membership is None:
                    raise AssertionError("media_tcp_genuine_membership_missing")
                await session.execute(cm.conversations.insert().values(id=conversation, tenant_id=tenant,
                    account_id=account, destination_kind="chat", destination_id="synthetic-tcp-"+uuid4().hex,
                    synthetic=True))
            return TcpCase(fixture, server, client, server.ring, tenant, account, conversation, user, UUID(str(membership)))
    except Exception:
        # Never let a provisioning URI, CSRF token or response dict enter a
        # pytest assertion explanation or a raw setup exception.
        raise AssertionError("media_tcp_genuine_auth_setup_failed") from None


async def _assert_no_held(fixture):
    async with fixture.admin.connect() as connection:
        held = await connection.scalar(sa.select(sa.func.count()).select_from(media.receive_controls).where(
            media.receive_controls.c.state == "held"))
        sessions = (await connection.execute(sa.select(sa.func.coalesce(sa.func.sum(media.receive_sessions.c.held), 0),
            sa.func.coalesce(sa.func.sum(media.receive_sessions.c.measured_held), 0)))).one()
        receives = await connection.scalar(sa.select(sa.func.coalesce(sa.func.sum(media.tenant_usage.c.receives), 0)))
    if (held, *sessions, receives) != (0, 0, 0, 0):
        raise AssertionError("media_tcp_receive_ownership_remains_held")


@pytest.fixture
async def media_tcp_case(quarantine_scratch, media_tcp_server):
    # Real TCP transport, explicit proxy isolation, no ASGITransport fallback.
    async with httpx.AsyncClient(base_url=media_tcp_server.origin, trust_env=False, http2=False,
            headers={"Origin": media_tcp_server.origin, "X-MP-Bootstrap": "1"},
            timeout=httpx.Timeout(10, connect=2), limits=httpx.Limits(max_connections=2, max_keepalive_connections=1)) as client:
        try:
            yield await _authenticate(quarantine_scratch, media_tcp_server, client)
        finally:
            await asyncio.wait_for(_assert_no_held(quarantine_scratch), 3)


async def _wire_exchange(case, path, ticket, *, send_body, changes, remove):
    request = case.client.build_request("PUT", path, content=b"", headers={
        "Content-Type": "application/octet-stream", "Content-Length": str(len(BODY)),
        "X-Media-Upload-Ticket": ticket, "Expect": "100-continue", "Connection": "close", **changes})
    for name in remove:
        request.headers.pop(name, None)
    protocol = h11.Connection(h11.CLIENT, max_incomplete_event_size=_HEADER_LIMIT)
    outbound = protocol.send(h11.Request(method=b"PUT", target=request.url.raw_path, headers=request.headers.raw))
    if len(outbound) > _HEADER_LIMIT:
        raise AssertionError("media_tcp_request_headers_unbounded")
    reader, writer = await asyncio.wait_for(asyncio.open_connection("127.0.0.1", case.server.port,
        limit=_HEADER_LIMIT), 2)
    try:
        writer.write(outbound)
        await writer.drain()
        status, informationals, body_bytes_sent, output = None, [], 0, bytearray()
        while True:
            event = protocol.next_event()
            if event is h11.NEED_DATA:
                protocol.receive_data(await reader.read(_HEADER_LIMIT))
            elif isinstance(event, h11.InformationalResponse):
                if event.status_code != 100 or informationals or not send_body:
                    raise AssertionError("media_tcp_unexpected_body_demand_before_decision")
                informationals.append(event.status_code)
                # No body byte is sent until a genuine 100 arrives. This
                # positive control calibrates the negative/replay wire oracle.
                for offset in range(0, len(BODY), 32768):
                    part = BODY[offset:offset+32768]
                    writer.write(protocol.send(h11.Data(data=part)))
                    await writer.drain()
                    body_bytes_sent += len(part)
                writer.write(protocol.send(h11.EndOfMessage()))
                await writer.drain()
            elif isinstance(event, h11.Response):
                if status is not None or (send_body and (informationals != [100] or body_bytes_sent != len(BODY))):
                    raise AssertionError("media_tcp_positive_continue_missing")
                status = event.status_code
                headers = list(event.headers)
                if (b"cache-control", b"no-store") not in headers or (b"x-content-type-options", b"nosniff") not in headers:
                    raise AssertionError("media_tcp_safe_response_headers_missing")
            elif isinstance(event, h11.Data):
                output.extend(event.data)
                if status is None or len(output) > _RESPONSE_LIMIT:
                    raise AssertionError("media_tcp_response_body_unbounded")
            elif isinstance(event, h11.EndOfMessage):
                if status is None:
                    raise AssertionError("media_tcp_final_status_missing")
                return WireReply(status, json.loads(output), tuple(informationals), body_bytes_sent)
            elif event is h11.PAUSED or isinstance(event, h11.ConnectionClosed):
                raise AssertionError("media_tcp_final_response_incomplete")
    finally:
        writer.close()
        try:
            await asyncio.wait_for(writer.wait_closed(), 1)
        except (TimeoutError, OSError):
            pass


async def _wire(case, path, ticket, *, send_body=False, changes=None, remove=()):
    try:
        async with asyncio.timeout(10):
            return await _wire_exchange(case, path, ticket, send_body=send_body, changes=changes or {}, remove=remove)
    except Exception:
        # h11/HTTP exceptions can otherwise quote request bytes or headers.
        raise AssertionError("media_tcp_bounded_wire_exchange_failed") from None


async def test_tcp_continue_large_upload_decrypt_and_headers_only_committed_replay(media_tcp_case):
    case = media_tcp_case
    reserved = await case.client.post("/v1/media/uploads", json=_body(case),
        headers={"Idempotency-Key": "synthetic-tcp-continue"})
    _status(reserved, 201)
    value = reserved.json()
    _public(value, allow_ticket=True)
    upload_id, ticket = value["upload_id"], value["upload_ticket"]
    value = None
    path = f"/v1/media/uploads/{upload_id}/content"
    usage = await _usage(case)
    assert usage[0] == len(BODY) and usage[1] == 0 and usage[2]+usage[3] == 65536
    await _cap(case, 0)
    committed = await _wire(case, path, ticket, send_body=True)
    _public(committed.payload)
    assert committed.status == 202 and committed.informationals == (100,) and committed.body_bytes_sent == len(BODY)
    assert committed.payload["state"] == "quarantined" and committed.payload["version"] == 2
    await _assert_ciphertext_decrypts(case, upload_id)
    await _assert_no_held(case.fixture)
    after_commit = await _fingerprint(case)
    replay = await _wire(case, path, ticket)
    _public(replay.payload)
    assert replay.status == 202 and replay.informationals == () and replay.body_bytes_sent == 0
    assert replay.payload == committed.payload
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


async def test_tcp_headers_only_authority_denials_do_not_demand_body_or_change_rows(media_tcp_case):
    case = media_tcp_case
    reserved = await case.client.post("/v1/media/uploads", json=_body(case),
        headers={"Idempotency-Key": "synthetic-tcp-denial"})
    _status(reserved, 201)
    value = reserved.json()
    _public(value, allow_ticket=True)
    upload_id, ticket = value["upload_id"], value["upload_ticket"]
    value = None
    path = f"/v1/media/uploads/{upload_id}/content"
    for changes, remove, expected, code in (
        ({}, ("cookie",), 401, "session_invalid"),
        ({"X-CSRF-Token": "synthetic-invalid"}, (), 403, "csrf_invalid"),
        ({"Origin": "https://synthetic-attacker.example"}, (), 403, "origin_not_allowed"),
    ):
        before = await _fingerprint(case)
        reply = await _wire(case, path, ticket, changes=changes, remove=remove)
        _error_code(reply.payload, code)
        assert reply.status == expected and reply.informationals == () and reply.body_bytes_sent == 0
        assert await _fingerprint(case) == before
    async with tenant_session(case.fixture.runtime, case.tenant) as session:
        await session.execute(m.memberships.update().where(m.memberships.c.id == case.membership)
            .values(revoked_at=sa.func.clock_timestamp()))
    before = await _fingerprint(case)
    revoked = await _wire(case, path, ticket)
    _error_code(revoked.payload, "not_found")
    assert revoked.status == 404 and revoked.informationals == () and revoked.body_bytes_sent == 0
    assert await _fingerprint(case) == before
    usage = await _usage(case)
    assert usage[0] == len(BODY) and usage[1] == 0 and usage[2]+usage[3] == 65536
    async with case.fixture.admin.connect() as connection:
        for table in (media.blobs, media.scan_jobs):
            assert await connection.scalar(sa.select(sa.func.count()).select_from(table)) == 0
