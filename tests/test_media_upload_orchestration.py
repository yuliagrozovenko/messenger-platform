"""Synthetic orchestration seams only; actual PG/API admission is a separate gate."""
from __future__ import annotations

import asyncio
import base64
from contextlib import asynccontextmanager
from dataclasses import replace
from datetime import datetime, timedelta, timezone
import hashlib
import json
from types import SimpleNamespace
from uuid import uuid4

from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF
from fastapi import HTTPException, Request
from pydantic import ValidationError
import pytest

from messenger_platform_api import media_uploads as uploads
from messenger_platform_api.media_auth import MediaActor
from messenger_platform_api.media_blob_crypto import BlobCryptoError, MediaKeyRing
from messenger_platform_api.media_upload_tickets import UploadTicketClaims, issue_upload_ticket


DATA = "SYNTHETIC_PRIVATE_UPLOAD_тест\n".encode()
DIGEST = hashlib.sha256(DATA).hexdigest()


def actor(now=None):
    now = now or datetime.now(timezone.utc)
    return MediaActor(*(uuid4() for _ in range(6)), 1, 2, 3, now-timedelta(minutes=1),
        now+timedelta(hours=1), now+timedelta(minutes=20), "a"*64, "inbox:write")


def body(**changes):
    values = {"conversation_id": str(uuid4()), "byte_length": len(DATA), "sha256": DIGEST,
        "media_type": "text/plain", "display_filename": "synthetic.txt"}
    values.update(changes)
    return uploads.ReserveUpload.model_validate(values)


def request_for(owner, *, upload_id=None, method="PUT", ticket=None, receive=None, raw_path=None, query=b"",
        extra_headers=(), state=None):
    path = f"/v1/media/uploads/{upload_id}/content" if upload_id is not None else "/v1/media/uploads"
    headers = [(b"content-type", b"application/octet-stream" if method == "PUT" else b"application/json"),
        (b"content-length", str(len(DATA)).encode()), (b"x-workspace-id", str(owner.tenant_id).encode()),
        (b"origin", b"https://synthetic.example"), (b"x-csrf-token", b"synthetic"),
        (b"x-mp-bootstrap", b"1"), (b"cookie", b"synthetic=not-a-live-cookie")]
    if ticket is not None:
        headers.append((b"x-media-upload-ticket", ticket.encode()))
    headers.extend(extra_headers)
    async def forbidden():
        raise AssertionError("unexpected_body_read")
    return Request({"type": "http", "method": method, "path": path,
        "raw_path": raw_path if raw_path is not None else path.encode(), "query_string": query,
        "root_path": "", "headers": headers,
        "app": SimpleNamespace(state=state or SimpleNamespace(engine=object()))}, receive=receive or forbidden)


@pytest.fixture
def scene(monkeypatch):
    now, events = datetime.now(timezone.utc), []
    original = actor(now)
    ring = MediaKeyRing("synthetic", {"synthetic": b"S"*32})
    monkeypatch.setattr(uploads, "_PROCESS_ADMISSION", uploads.intake.ProcessUploadAdmission())
    service = uploads.MediaUploadService(ring)
    fixture = SimpleNamespace(now=now, actor=original, ring=ring, service=service, events=events,
        active=0, phase=0, intent_replay=None, commit_replay=None, delete_replay=None,
        fail_phase=None, fail_final=False, releases=[], claims=0, parent_writes=[],
        clock_wait=None, clock_phase=3, clock_started=None, latest_clock=now)
    fixture.upload_id, fixture.blob_id, fixture.ticket_id = uuid4(), uuid4(), uuid4()
    fixture.command = {"upload_id": str(fixture.upload_id), "blob_id": str(fixture.blob_id),
        "ticket_id": str(fixture.ticket_id), "tenant_id": str(original.tenant_id),
        "account_id": str(original.account_id), "conversation_id": str(original.conversation_id),
        "declared_bytes": len(DATA), "plaintext_sha256": DIGEST, "declared_mime": "text/plain",
        "display_filename": "synthetic.txt", "created_at": now.isoformat(),
        "intent_expires_at": (now+timedelta(minutes=5)).isoformat(),
        "payload_expires_at": (now+timedelta(days=7)).isoformat(), "state": "reserved", "version": 1,
        "synthetic": True, "original_uploader": True}
    claims = UploadTicketClaims(original.tenant_id, original.account_id, original.conversation_id,
        fixture.upload_id, fixture.blob_id, fixture.ticket_id, original.user_id, original.session_id,
        original.membership_id, original.membership_generation, original.mfa_generation,
        original.recovery_generation, uploads._epoch_us(original.authenticated_at), original.cookie_digest,
        len(DATA), DIGEST, "text/plain", uploads._epoch_us(now), uploads._epoch_us(now+timedelta(minutes=5)))
    fixture.ticket = issue_upload_ticket(claims, ring)

    class Session:
        async def scalar(self, statement, *args, **kwargs):
            assert str(statement) == "SELECT clock_timestamp()"
            events.append("server-clock")
            if fixture.clock_wait is not None and fixture.phase == fixture.clock_phase:
                if fixture.clock_started is not None:
                    fixture.clock_started.set()
                await fixture.clock_wait.wait()
            return fixture.latest_clock

        async def execute(self, statement, *args, **kwargs):
            events.append("audit" if "INSERT INTO audit_log" in str(statement) else "cleanup-statement")

        async def commit(self):
            events.append("cleanup-commit")

        async def __aenter__(self):
            assert fixture.active == 0, "cleanup_must_not_retain_prior_sql_scope"
            fixture.active += 1
            return self

        async def __aexit__(self, *args):
            fixture.active -= 1

    async def capture(request, conversation_id, *, action):
        events.append("capture")
        assert conversation_id == original.conversation_id
        return replace(original, action=action)

    async def capture_upload(request, upload_id, action):
        assert upload_id == fixture.upload_id
        return replace(original, action=action)

    @asynccontextmanager
    async def scope(request, captured, *, parent_write=False):
        assert type(parent_write) is bool
        fixture.parent_writes.append((captured.action, parent_write))
        fixture.phase += 1
        phase = fixture.phase
        if fixture.fail_phase == phase:
            raise HTTPException(401, "session_invalid")
        fixture.active += 1
        events.append("sql-open")
        try:
            yield SimpleNamespace(session=Session(), actor=captured, now=now,
                conversation={"synthetic": True}, member={"role": "operator"})
        except BaseException:
            events.append("synthetic-rollback")
            raise
        finally:
            fixture.active -= 1
            events.append("sql-closed")

    async def final(request, ctx, *, deadline=None, commit=False):
        assert fixture.active == 1
        events.append("final-commit" if commit else "final-read")
        if fixture.fail_final and fixture.phase == 3:
            raise HTTPException(401, "session_invalid")
        return now

    async def prepare(*args, **kwargs):
        assert fixture.active == 1
        events.append("prepare-stream")
        return object()

    async def refresh(session, prepared, reload):
        assert fixture.active == 1 and reload == ("list", "thread")
        events.append("refresh")

    async def configure(session, tenant):
        assert tenant == original.tenant_id

    async def rpc(session, name, **values):
        assert fixture.active == 1
        events.append(name)
        if name == "media_intent_replay":
            return fixture.intent_replay
        if name == "media_intent_create":
            result = dict(fixture.command)
            result.update(upload_id=str(values["upload_uuid"]), blob_id=str(values["blob_uuid"]),
                ticket_id=str(values["ticket_uuid"]))
            return result
        if name == "media_commit_replay":
            return fixture.commit_replay
        if name == "media_receive_claim":
            fixture.claims += 1
            return {**fixture.command, "lease_id": str(values["lease_uuid"]), "lease_generation": 1,
                "lease_deadline": (now+timedelta(seconds=14)).isoformat()}
        if name == "media_bytes_commit":
            assert len(values["ciphertext"]) == len(DATA)+16
            assert values["plaintext_sha256"] == DIGEST
            assert DATA not in values["ciphertext"]
            return {**fixture.command, "state": "quarantined", "version": 2}
        if name == "media_receive_release":
            fixture.releases.append((values["lease_uuid"], values["lease_generation"]))
            return {"released": True}
        if name == "media_metadata_get":
            assert fixture.parent_writes[-1] == ("inbox:read", True)
            return dict(fixture.command)
        if name == "media_metadata_list":
            assert fixture.parent_writes[-1] == ("inbox:read", True)
            return {"items": fixture.list_items}
        if name == "media_delete_replay":
            return fixture.delete_replay
        if name == "media_delete":
            return {"upload_id": str(fixture.upload_id), "state": "deleted", "version": 3,
                "deleted_at": now.isoformat()}
        raise AssertionError("unexpected_rpc")

    real_seal = uploads.seal_blob
    def seal(*args):
        assert fixture.active == 0, "encryption_must_have_no_sql_scope"
        assert service._admission.stats.active == 1
        events.append("encrypt")
        return real_seal(*args)

    monkeypatch.setattr(uploads.media_auth, "capture_media_actor", capture)
    monkeypatch.setattr(uploads.media_auth, "media_scope", scope)
    monkeypatch.setattr(uploads.media_auth, "final_media_gate", final)
    monkeypatch.setattr(uploads, "_capture_upload_actor", capture_upload)
    monkeypatch.setattr(uploads, "prepare_stream", prepare)
    monkeypatch.setattr(uploads, "append_refresh", refresh)
    monkeypatch.setattr(uploads, "_configure", configure)
    monkeypatch.setattr(uploads, "_rpc", rpc)
    monkeypatch.setattr(uploads, "seal_blob", seal)
    monkeypatch.setattr(uploads, "AsyncSession", lambda engine: Session())
    return fixture


@pytest.mark.parametrize("change", [
    {"method": "POST"}, {"method": "put"}, {"type": "websocket"}, {"query_string": b"x=1"},
    {"root_path": "/prefix"}, {"raw_path": None}, {"raw_path": b"/v1/media/uploads/%61/content"},
    {"path": "/decoded-alias"},
])
def test_raw_binary_bypass_requires_exact_scope(change):
    identifier = uuid4()
    path = f"/v1/media/uploads/{identifier}/content"
    scope = {"type": "http", "method": "PUT", "path": path, "raw_path": path.encode(), "query_string": b""}
    assert uploads.is_raw_media_upload(scope)
    assert not uploads.is_raw_media_upload({**scope, **change})


@pytest.mark.parametrize("suffix", ["/", "/content", "%2f", "?x=1", "\x00"])
def test_raw_path_suffix_cannot_escape_json_limit(suffix):
    path = f"/v1/media/uploads/{uuid4()}/content"+suffix
    assert not uploads.is_raw_media_upload({"type": "http", "method": "PUT", "path": path,
        "raw_path": path.encode(), "query_string": b""})


def test_uppercase_and_percent_encoded_uuid_paths_are_not_binary_aliases():
    identifier = "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"
    for value in (identifier.upper(), identifier.replace("a", "%61", 1)):
        path = "/v1/media/uploads/"+value+"/content"
        assert not uploads.is_raw_media_upload({"type": "http", "method": "PUT", "path": path,
            "raw_path": path.encode(), "query_string": b""})


@pytest.mark.parametrize("changes", [
    {"byte_length": True}, {"byte_length": 0}, {"byte_length": 2097153}, {"byte_length": "1"},
    {"sha256": "A"*64}, {"sha256": "a"*64+"\n"}, {"sha256": "a"*63},
    {"media_type": "image/svg+xml"}, {"media_type": "text/plain;charset=utf-8"},
    {"display_filename": "a/b.txt"}, {"display_filename": "a\\b.txt"},
    {"display_filename": "\u202eevil.txt"}, {"display_filename": "x\0.txt"},
    {"display_filename": "я"*129}, {"display_filename": "\ud800"}, {"display_filename": " "},
    {"conversation_id": "AAAAAAAA-AAAA-4AAA-8AAA-AAAAAAAAAAAA"}, {"tenant_id": str(uuid4())},
])
def test_reservation_json_rejects_ambiguous_identity_or_unsafe_private_metadata(changes):
    with pytest.raises(ValidationError):
        body(**changes)


def test_filename_utf8_boundary_and_length_boundary_are_accepted():
    assert body(byte_length=1, display_filename="я"*128).byte_length == 1
    assert body(byte_length=2097152, media_type="image/png").media_type == "image/png"


@pytest.mark.parametrize("headers", [[], [(b"idempotency-key", b"x"*65)],
    [(b"idempotency-key", b"a b")], [(b"idempotency-key", b"a"), (b"Idempotency-Key", b"a")],
    [(b"idempotency-key", b"\xff")]])
def test_scoped_idempotency_header_is_unique_bounded_visible_ascii(headers):
    request = Request({"type": "http", "headers": headers})
    with pytest.raises(HTTPException) as error:
        uploads._idempotency(request)
    assert (error.value.status_code, error.value.detail) == (422, "invalid_idempotency_key")


async def test_reserve_reads_replay_before_streams_and_hides_registered_nonce(scene):
    request = request_for(scene.actor, method="POST")
    result = await scene.service.reserve(request, body(conversation_id=str(scene.actor.conversation_id)), "synthetic-key")
    assert scene.events.index("media_intent_replay") < scene.events.index("prepare-stream")
    assert scene.events.index("prepare-stream") < scene.events.index("media_intent_create")
    assert scene.events.count("audit") == scene.events.count("refresh") == 1
    assert result["state"] == "reserved" and result["upload_ticket"].startswith("mu1.")
    assert not {"ticket_id", "blob_id", "actor", "ciphertext", "wrapped_dek"} & set(result)


async def test_intent_replay_has_no_stream_audit_refresh_or_new_ids(scene):
    scene.intent_replay = dict(scene.command)
    request = request_for(scene.actor, method="POST")
    result = await scene.service.reserve(request, body(conversation_id=str(scene.actor.conversation_id)), "synthetic-key")
    assert result["upload_id"] == str(scene.upload_id)
    assert not {"prepare-stream", "media_intent_create", "audit", "refresh"} & set(scene.events)


async def test_lost_old_intent_does_not_reissue_an_expired_upload_ticket(scene):
    scene.intent_replay = {**scene.command, "created_at": (scene.now-timedelta(minutes=10)).isoformat(),
        "intent_expires_at": (scene.now-timedelta(minutes=5)).isoformat()}
    result = await scene.service.reserve(request_for(scene.actor, method="POST"),
        body(conversation_id=str(scene.actor.conversation_id)), "synthetic-key")
    assert result["upload_id"] == str(scene.upload_id) and result["upload_ticket"] is None


async def test_put_closes_sql_for_real_intake_and_encryption_then_commits_atomically(scene):
    async def receive():
        assert scene.active == 0 and scene.service._admission.stats.active == 1
        scene.events.append("receive")
        return {"type": "http.request", "body": DATA}
    request = request_for(scene.actor, upload_id=scene.upload_id, ticket=scene.ticket, receive=receive)
    result = await scene.service.content(request, scene.upload_id)
    assert result["state"] == "quarantined" and result["version"] == 2
    assert scene.events.index("media_receive_claim") < scene.events.index("receive") < scene.events.index("encrypt")
    assert scene.events.index("encrypt") < scene.events.index("media_bytes_commit")
    assert scene.events.count("prepare-stream") == scene.events.count("refresh") == scene.events.count("audit") == 1
    assert scene.service._admission.stats.active == 0 and not scene.releases


async def test_commit_replay_reads_no_body_and_charges_no_new_stream_or_crypto(scene):
    scene.commit_replay = {**scene.command, "state": "quarantined", "version": 2}
    request = request_for(scene.actor, upload_id=scene.upload_id, ticket=scene.ticket)
    result = await scene.service.content(request, scene.upload_id)
    assert result["state"] == "quarantined" and scene.claims == 0
    assert not {"prepare-stream", "encrypt", "media_receive_claim", "media_bytes_commit", "audit", "refresh"} & set(scene.events)


async def test_pool_capacity_fails_before_durable_claim(scene):
    scene.service._admission = uploads.intake.ProcessUploadAdmission(uploads.intake.AdmissionLimits(max_active=1))
    principal = uploads.intake.UploadPrincipal(uuid4(), uuid4(), uuid4())
    with scene.service._admission.admit(principal, 1, deadline=asyncio.get_running_loop().time()+1):
        with pytest.raises(HTTPException) as error:
            await scene.service.content(request_for(scene.actor, upload_id=scene.upload_id, ticket=scene.ticket), scene.upload_id)
        assert (error.value.status_code, error.value.detail) == (429, "upload_process_capacity")
        assert scene.claims == 0


async def test_body_digest_failure_releases_only_exact_lease_without_blob_or_refresh(scene):
    async def receive():
        assert scene.active == 0
        return {"type": "http.request", "body": b"x"*len(DATA)}
    with pytest.raises(HTTPException) as error:
        await scene.service.content(request_for(scene.actor, upload_id=scene.upload_id,
            ticket=scene.ticket, receive=receive), scene.upload_id)
    assert (error.value.status_code, error.value.detail) == (422, "upload_digest_mismatch")
    assert await scene.service.drain_cleanup()
    assert len(scene.releases) == 1 and scene.releases[0][1] == 1
    assert scene.service._admission.stats.active == 0
    assert not {"media_bytes_commit", "prepare-stream", "audit", "refresh"} & set(scene.events)


async def test_original_authority_loss_after_receive_prevents_final_commit(scene):
    scene.fail_phase = 3
    async def receive():
        return {"type": "http.request", "body": DATA}
    with pytest.raises(HTTPException) as error:
        await scene.service.content(request_for(scene.actor, upload_id=scene.upload_id,
            ticket=scene.ticket, receive=receive), scene.upload_id)
    assert (error.value.status_code, error.value.detail) == (401, "session_invalid")
    assert await scene.service.drain_cleanup()
    assert len(scene.releases) == 1 and "media_bytes_commit" not in scene.events


@pytest.mark.parametrize("wait_at", ["latest-server-clock", "final-authority", "commit-await"])
async def test_original_local_deadline_bounds_late_final_sql_waits_and_commit(scene, monkeypatch, wait_at):
    started, blocked = asyncio.Event(), asyncio.Event()
    real_seal, real_final = uploads.seal_blob, uploads.media_auth.final_media_gate

    def seal_with_consumed_budget(*args):
        result = real_seal(*args)
        # Simulate claim/intake consuming almost all of the original budget.
        # Its SQL lease remains14s in the future; no new15s timer is allowed.
        permit = next(iter(scene.service._admission.permits))
        permit.deadline = asyncio.get_running_loop().time()+0.10
        return result

    async def delayed_final(request, ctx, *, deadline=None, commit=False):
        if scene.phase == 3 and commit:
            if wait_at == "commit-await":
                await real_final(request, ctx, deadline=deadline, commit=False)
                scene.events.append("synthetic-commit-started")
            started.set()
            await blocked.wait()
            scene.events.append("synthetic-visible-commit-completed")
        return await real_final(request, ctx, deadline=deadline, commit=commit)

    monkeypatch.setattr(uploads, "seal_blob", seal_with_consumed_budget)
    if wait_at == "latest-server-clock":
        scene.clock_wait, scene.clock_started = blocked, started
    else:
        monkeypatch.setattr(uploads.media_auth, "final_media_gate", delayed_final)

    async def receive():
        return {"type": "http.request", "body": DATA}

    with pytest.raises(HTTPException) as error:
        await asyncio.wait_for(scene.service.content(request_for(scene.actor, upload_id=scene.upload_id,
            ticket=scene.ticket, receive=receive), scene.upload_id), 2)
    assert started.is_set()
    assert (error.value.status_code, error.value.detail) == (408, "upload_deadline_exceeded")
    assert "synthetic-visible-commit-completed" not in scene.events
    assert "synthetic-rollback" in scene.events
    assert await scene.service.drain_cleanup()
    assert scene.service._admission.stats.active == 0 and len(scene.releases) == 1
    # These are staged mock writes followed by rollback, not evidence about PG.
    assert scene.events.count("audit") == scene.events.count("refresh") == 1


async def test_claim_wait_consumes_original_local_budget_before_any_receive(scene, monkeypatch):
    actual_admit = scene.service._admission.admit
    def short_original_budget(principal, expected_length, *, deadline):
        return actual_admit(principal, expected_length,
            deadline=min(deadline, asyncio.get_running_loop().time()+0.10))
    monkeypatch.setattr(scene.service._admission, "admit", short_original_budget)
    scene.clock_wait, scene.clock_started, scene.clock_phase = asyncio.Event(), asyncio.Event(), 2
    request = request_for(scene.actor, upload_id=scene.upload_id, ticket=scene.ticket)
    with pytest.raises(HTTPException) as error:
        await asyncio.wait_for(scene.service.content(request, scene.upload_id), 2)
    assert scene.clock_started.is_set()
    assert (error.value.status_code, error.value.detail) == (408, "upload_deadline_exceeded")
    assert scene.claims == 1 and "encrypt" not in scene.events
    assert not {"media_bytes_commit", "prepare-stream", "audit", "refresh"} & set(scene.events)
    assert await scene.service.drain_cleanup()
    assert scene.service._admission.stats.active == 0 and len(scene.releases) == 1


@pytest.mark.parametrize("server_shorter", [False, True])
async def test_final_gate_uses_latest_server_clock_and_remaining_original_budget(scene, monkeypatch, server_shorter):
    latest = scene.now+timedelta(hours=1)
    observed = {}
    class Session:
        async def scalar(self, statement):
            assert str(statement) == "SELECT clock_timestamp()"
            await asyncio.sleep(0)
            return latest
    ctx = SimpleNamespace(session=Session(), now=scene.now)
    permit = SimpleNamespace(deadline=asyncio.get_running_loop().time()+0.5)
    server_deadline = latest+timedelta(seconds=0.01 if server_shorter else 10)
    async def final(request, current, *, deadline, commit):
        observed["deadline"], observed["commit"] = deadline, commit
        assert current is ctx
        return latest
    monkeypatch.setattr(uploads.media_auth, "final_media_gate", final)
    assert await uploads._commit_receive_scope(None, ctx, permit, server_deadline) == latest
    assert observed["commit"] is True
    if server_shorter:
        assert observed["deadline"] == server_deadline
    else:
        # Using stale ctx.now would put this before latest; using lease alone
        # or resetting local+15s would exceed the remaining half-second.
        assert latest < observed["deadline"] <= latest+timedelta(seconds=0.5)


async def test_external_cancellation_during_final_scope_remains_cancellation(scene, monkeypatch):
    started, blocked = asyncio.Event(), asyncio.Event()
    actual_final = uploads.media_auth.final_media_gate
    async def final(request, ctx, *, deadline=None, commit=False):
        if scene.phase == 3:
            started.set()
            await blocked.wait()
        return await actual_final(request, ctx, deadline=deadline, commit=commit)
    monkeypatch.setattr(uploads.media_auth, "final_media_gate", final)
    async def receive():
        return {"type": "http.request", "body": DATA}
    pending = asyncio.create_task(scene.service.content(request_for(scene.actor, upload_id=scene.upload_id,
        ticket=scene.ticket, receive=receive), scene.upload_id))
    await asyncio.wait_for(started.wait(), 1)
    pending.cancel()
    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(pending, 1)
    assert await scene.service.drain_cleanup()
    assert len(scene.releases) == 1 and scene.service._admission.stats.active == 0


async def test_lost_commit_ack_timeout_is_recovered_by_exact_readonly_replay(scene, monkeypatch):
    blocked = asyncio.Event()
    actual_seal, actual_final = uploads.seal_blob, uploads.media_auth.final_media_gate

    def consumed_budget(*args):
        result = actual_seal(*args)
        next(iter(scene.service._admission.permits)).deadline = asyncio.get_running_loop().time()+0.10
        return result

    async def commit_then_lost_ack(request, ctx, *, deadline=None, commit=False):
        if scene.phase == 3 and commit:
            # Synthetic durable-server oracle: commit won, only its ACK stalls.
            # This is not evidence of an actual PostgreSQL commit/rollback race.
            scene.commit_replay = {**scene.command, "state": "quarantined", "version": 2}
            scene.events.append("synthetic-server-committed")
            await blocked.wait()
        return await actual_final(request, ctx, deadline=deadline, commit=commit)

    monkeypatch.setattr(uploads, "seal_blob", consumed_budget)
    monkeypatch.setattr(uploads.media_auth, "final_media_gate", commit_then_lost_ack)
    async def receive():
        return {"type": "http.request", "body": DATA}
    with pytest.raises(HTTPException) as error:
        await asyncio.wait_for(scene.service.content(request_for(scene.actor, upload_id=scene.upload_id,
            ticket=scene.ticket, receive=receive), scene.upload_id), 2)
    assert (error.value.status_code, error.value.detail) == (408, "upload_deadline_exceeded")
    assert "synthetic-server-committed" in scene.events
    assert await scene.service.drain_cleanup()
    previous = {name: scene.events.count(name) for name in ("media_bytes_commit", "audit", "refresh", "encrypt")}
    # The default receive raises if called: this retry must use immutable replay.
    result = await scene.service.content(request_for(scene.actor, upload_id=scene.upload_id,
        ticket=scene.ticket), scene.upload_id)
    assert result["state"] == "quarantined" and result["version"] == 2
    assert previous == {name: scene.events.count(name) for name in previous}


async def test_receive_budget_does_not_relabel_an_unrelated_timeout_as_overall_expiry():
    permit = SimpleNamespace(deadline=asyncio.get_running_loop().time()+10)
    with pytest.raises(TimeoutError, match="synthetic_inner_timeout"):
        async with uploads._receive_deadline(permit):
            raise TimeoutError("synthetic_inner_timeout")


async def test_crypto_failure_is_fixed_and_cleans_receive_lease(scene, monkeypatch):
    def fail(*args):
        assert scene.active == 0
        raise BlobCryptoError("media_key_unavailable")
    monkeypatch.setattr(uploads, "seal_blob", fail)
    async def receive():
        return {"type": "http.request", "body": DATA}
    with pytest.raises(HTTPException) as error:
        await scene.service.content(request_for(scene.actor, upload_id=scene.upload_id,
            ticket=scene.ticket, receive=receive), scene.upload_id)
    assert (error.value.status_code, error.value.detail) == (503, "media_unavailable")
    assert await scene.service.drain_cleanup() and len(scene.releases) == 1


async def test_cancel_resistant_receive_keeps_physical_slot_and_durable_lease_until_completion(scene):
    started, cancelled, finish = asyncio.Event(), asyncio.Event(), asyncio.Event()
    async def receive():
        assert scene.active == 0
        started.set()
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            cancelled.set()
            await finish.wait()
            scene.events.append("physical-finished")
            return {"type": "http.request", "body": DATA}
    task = asyncio.create_task(scene.service.content(request_for(scene.actor, upload_id=scene.upload_id,
        ticket=scene.ticket, receive=receive), scene.upload_id))
    try:
        await asyncio.wait_for(started.wait(), 1)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(task, 1)
        await asyncio.wait_for(cancelled.wait(), 1)
        assert scene.service._admission.stats.active == 1 and len(scene.service._cleanup_tasks) == 1
        assert not scene.releases and "media_bytes_commit" not in scene.events
    finally:
        finish.set()
        assert await scene.service.drain_cleanup()
    assert scene.service._admission.stats.active == 0 and len(scene.releases) == 1
    assert scene.events.index("physical-finished") < scene.events.index("media_receive_release")


@pytest.mark.parametrize("field", ["tenant_id", "account_id", "conversation_id", "user_id", "session_id", "membership_id"])
async def test_upload_ticket_cannot_be_rebound_to_another_captured_actor(scene, monkeypatch, field):
    async def capture(*args, **kwargs):
        return replace(scene.actor, **{field: uuid4()})
    monkeypatch.setattr(uploads.media_auth, "capture_media_actor", capture)
    with pytest.raises(HTTPException) as error:
        await scene.service.content(request_for(scene.actor, upload_id=scene.upload_id, ticket=scene.ticket), scene.upload_id)
    assert (error.value.status_code, error.value.detail) == (404, "not_found")
    assert scene.claims == 0


@pytest.mark.parametrize("changes", [
    {"membership_generation": 2}, {"mfa_generation": 8}, {"recovery_generation": 9},
    {"cookie_digest": "b"*64},
])
async def test_ticket_original_generations_and_cookie_are_required_before_claim(scene, monkeypatch, changes):
    async def capture(*args, **kwargs):
        return replace(scene.actor, **changes)
    monkeypatch.setattr(uploads.media_auth, "capture_media_actor", capture)
    with pytest.raises(HTTPException) as error:
        await scene.service.content(request_for(scene.actor, upload_id=scene.upload_id, ticket=scene.ticket), scene.upload_id)
    assert (error.value.status_code, error.value.detail) == (404, "not_found")
    assert scene.claims == 0


async def test_delete_replay_does_not_allocate_streams_or_another_receipt(scene):
    scene.delete_replay = {"upload_id": str(scene.upload_id), "state": "deleted", "version": 3}
    result = await scene.service.delete(request_for(scene.actor, method="DELETE"), scene.upload_id,
        uploads.DeleteUpload(expected_version=2), "synthetic-delete")
    assert result["state"] == "deleted"
    assert not {"prepare-stream", "media_delete", "audit", "refresh"} & set(scene.events)


async def test_new_delete_emits_only_one_fixed_reload_after_replay_check(scene):
    result = await scene.service.delete(request_for(scene.actor, method="DELETE"), scene.upload_id,
        uploads.DeleteUpload(expected_version=2), "synthetic-delete")
    assert result["state"] == "deleted"
    assert scene.events.index("media_delete_replay") < scene.events.index("prepare-stream") < scene.events.index("media_delete")
    assert scene.events.count("refresh") == scene.events.count("audit") == 1


async def test_listing_uses_safe_projection_and_bound_cursor_without_idle_touch(scene):
    scene.list_items = [dict(scene.command), {**scene.command, "upload_id": str(uuid4())}]
    result = await scene.service.listing(request_for(scene.actor, method="GET"), scene.actor.conversation_id, limit=1)
    assert len(result["items"]) == 1 and result["next_cursor"].startswith("mc1.")
    assert not {"ticket_id", "blob_id", "actor", "ciphertext"} & set(result["items"][0])
    assert not {"prepare-stream", "audit", "refresh"} & set(scene.events)
    read_actor = replace(scene.actor, action="inbox:read")
    before, identifier = uploads._cursor_read(result["next_cursor"], read_actor, scene.now, scene.ring)
    assert before == scene.now and identifier == scene.upload_id


@pytest.mark.parametrize("field", ["tenant_id", "account_id", "conversation_id", "user_id", "session_id", "membership_id"])
def test_encrypted_listing_cursor_is_bound_to_every_original_scope_identifier(scene, field):
    token = uploads._cursor_issue(scene.actor, scene.command, scene.now, scene.ring)
    foreign = replace(scene.actor, **{field: uuid4()})
    with pytest.raises(HTTPException) as error:
        uploads._cursor_read(token, foreign, scene.now, scene.ring)
    assert (error.value.status_code, error.value.detail) == (422, "invalid_media_cursor")


@pytest.mark.parametrize("changes", [
    {"membership_generation": 2}, {"mfa_generation": 8}, {"recovery_generation": 9},
    {"cookie_digest": "b"*64},
])
def test_listing_cursor_does_not_survive_identity_generation_or_cookie_change(scene, changes):
    token = uploads._cursor_issue(scene.actor, scene.command, scene.now, scene.ring)
    with pytest.raises(HTTPException) as error:
        uploads._cursor_read(token, replace(scene.actor, **changes), scene.now, scene.ring)
    assert error.value.detail == "invalid_media_cursor"


@pytest.mark.parametrize("offset", [-1, 120, 121])
def test_cursor_finite_ttl_and_future_issue_time(scene, offset):
    token = uploads._cursor_issue(scene.actor, scene.command, scene.now, scene.ring)
    with pytest.raises(HTTPException) as error:
        uploads._cursor_read(token, scene.actor, scene.now+timedelta(seconds=offset), scene.ring)
    assert error.value.detail == "invalid_media_cursor"


def test_cursor_tamper_wrong_purpose_and_noncanonical_encoding_fail_closed(scene):
    token = uploads._cursor_issue(scene.actor, scene.command, scene.now, scene.ring)
    changed = token[:-1]+("A" if token[-1] != "A" else "B")
    for bad in (token+"=", token.replace("mc1.", "mu1.", 1), changed, "x"*4097, "\ud800"):
        with pytest.raises(HTTPException) as error:
            uploads._cursor_read(bad, scene.actor, scene.now, scene.ring)
        assert error.value.detail == "invalid_media_cursor"


@pytest.mark.parametrize("mutation", ["extra", "duplicate", "boolean-version", "wrong-purpose",
    "float-expiry", "uppercase-uuid", "oversized-plaintext", "long-ttl", "noncanonical-json", "deep-array"])
def test_authenticated_cursor_payload_still_needs_bounded_exact_canonical_schema(scene, mutation):
    token = uploads._cursor_issue(scene.actor, scene.command, scene.now, scene.ring)
    encoded = token.split(".")[2]
    packet = base64.urlsafe_b64decode(encoded+"="*(-len(encoded) % 4))
    key = HKDF(algorithm=hashes.SHA256(), length=32, salt=None,
        info=b"messenger-platform:media-list-cursor:key:v1").derive(b"S"*32)
    aad = b"messenger-platform:media-list-cursor:v1\0\x09synthetic"
    raw = AESGCM(key).decrypt(packet[:12], packet[12:], aad)
    values = json.loads(raw)
    if mutation == "extra":
        values["extra"] = "PRIVATE"
    elif mutation == "boolean-version":
        values["version"] = True
    elif mutation == "wrong-purpose":
        values["purpose"] = "upload"
    elif mutation == "float-expiry":
        values["expires_at_us"] = float(values["expires_at_us"])
    elif mutation == "uppercase-uuid":
        values["before_upload_id"] = "AAAAAAAA-AAAA-4AAA-8AAA-AAAAAAAAAAAA"
    elif mutation == "long-ttl":
        values["expires_at_us"] = values["issued_at_us"]+121_000_000
    changed = json.dumps(values, sort_keys=True, separators=(",", ":")).encode()
    if mutation == "duplicate":
        changed = raw[:-1]+b',"version":1}'
    elif mutation == "oversized-plaintext":
        changed = b" "*2049
    elif mutation == "noncanonical-json":
        changed = json.dumps(values, sort_keys=True, indent=1).encode()
    elif mutation == "deep-array":
        changed = b"["*1000+b"0"+b"]"*1000
    # Controlled synthetic stored-token fixture, never a public nonce option.
    nonce = b"N"*12
    encrypted = AESGCM(key).encrypt(nonce, changed, aad)
    bad = "mc1.synthetic."+base64.urlsafe_b64encode(nonce+encrypted).decode().rstrip("=")
    with pytest.raises(HTTPException) as error:
        uploads._cursor_read(bad, scene.actor, scene.now, scene.ring)
    assert (error.value.status_code, error.value.detail) == (422, "invalid_media_cursor")


def test_metadata_clock_is_rechecked_locally_after_final_authority_wait(scene):
    row = {**scene.command, "state": "quarantined", "scan_expires_at": (scene.now-timedelta(microseconds=1)).isoformat()}
    assert uploads._metadata(row, member={"role": "operator"}, now=scene.now)["state"] == "expired"


async def test_router_default_off_rejects_before_body_or_auth(scene):
    route = next(route for route in uploads.router().routes if route.path == "/v1/media/uploads")
    request = request_for(scene.actor, method="POST", state=SimpleNamespace())
    with pytest.raises(HTTPException) as error:
        await route.endpoint(request)
    assert (error.value.status_code, error.value.detail) == (404, "not_found")
    assert not scene.events


@pytest.mark.parametrize("raw", [
    b'{"expected_version":1,"expected_version":2}', b'{"expected_version":NaN}',
    b'{"expected_version":true}', b'{"expected_version":1,"extra":"PRIVATE"}',
])
async def test_json_parser_rejects_duplicates_constants_coercion_and_unknown_fields_without_echo(scene, raw):
    async def receive():
        return {"type": "http.request", "body": raw}
    request = request_for(scene.actor, method="DELETE", receive=receive)
    with pytest.raises(HTTPException) as error:
        await uploads._json_body(request, uploads.DeleteUpload)
    assert (error.value.status_code, error.value.detail) == (422, "invalid_media_request")
    assert "PRIVATE" not in str(error.value.detail)


def test_http_projection_never_passes_internal_control_or_cipher_fields(scene):
    extra = {**scene.command, "actor": {"cookie_hash": "SECRET"}, "ciphertext": "SECRET",
        "payload_nonce": "SECRET", "wrapped_dek": "SECRET", "wrap_nonce": "SECRET",
        "lease_id": "SECRET", "lease_generation": 7, "key_id": "SECRET", "scan_job_id": "SECRET"}
    result = uploads._metadata(extra, member={"role": "operator"})
    assert "SECRET" not in json.dumps(result)
    assert result["allowed_actions"] == ["delete"]


@pytest.mark.parametrize("sqlstate,primary,status,detail", [
    ("P0002", "media_not_found", 404, "not_found"),
    ("42501", "media_actor_invalid", 404, "not_found"),
    ("42501", "media_ticket_invalid", 404, "not_found"),
    ("23514", "media_idempotency_conflict", 409, "media_idempotency_conflict"),
    ("23514", "media_version_conflict", 409, "media_version_conflict"),
    ("23514", "media_receive_conflict", 409, "media_receive_conflict"),
    ("23514", "media_storage_limit", 409, "media_storage_limit"),
    ("23514", "media_resource_limit", 429, "media_resource_limit"),
    ("23514", "media_receive_limit", 429, "media_receive_limit"),
    ("23514", "media_upload_expired", 410, "media_upload_expired"),
    ("23514", "media_billing_suspended", 409, "billing_suspended"),
    ("23514", "media_request_invalid", 422, "media_request_invalid"),
])
async def test_rpc_maps_only_documented_server_primary_messages(sqlstate, primary, status, detail):
    class ServerError(Exception):
        message = primary
    class OriginError(Exception):
        pass
    origin = OriginError("SYNTHETIC_PRIVATE_DRIVER_TEXT")
    origin.sqlstate = sqlstate
    origin.__cause__ = ServerError()
    failure = uploads.DBAPIError("SYNTHETIC_PRIVATE_SQL", {"private": "SYNTHETIC_PRIVATE_PARAMETER"}, origin)
    class Session:
        async def scalar(self, statement, parameters):
            raise failure
    with pytest.raises(HTTPException) as error:
        await uploads._rpc(Session(), "media_scope_resolve", tenant_uuid=uuid4(), actor={}, upload_uuid=uuid4())
    assert (error.value.status_code, error.value.detail) == (status, detail)
    assert "PRIVATE" not in str(error.value.detail)


@pytest.mark.parametrize("sqlstate,primary", [
    ("23514", "media_integrity"), ("23514", "media_slot_invalid"),
    ("23514", "prefix_media_storage_limit"), ("23514", "media_storage_limit\nPRIVATE"),
    ("08006", "media_storage_limit"), ("23514", "media_envelope_invalid"),
])
async def test_rpc_does_not_downgrade_internal_or_arbitrary_text_failures(sqlstate, primary):
    class ServerError(Exception):
        message = primary
    class OriginError(Exception):
        pass
    origin = OriginError("media_storage_limit")
    origin.sqlstate, origin.__cause__ = sqlstate, ServerError()
    failure = uploads.DBAPIError("SYNTHETIC_SQL", {}, origin)
    class Session:
        async def scalar(self, statement, parameters):
            raise failure
    with pytest.raises(uploads.DBAPIError) as error:
        await uploads._rpc(Session(), "media_scope_resolve", tenant_uuid=uuid4(), actor={}, upload_uuid=uuid4())
    assert error.value is failure
