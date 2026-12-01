"""Unwired private quarantine uploads; no scanner proof, ready state or download.

SQL phases are short original-authority scopes. Intake and encryption hold no
SQL session; a process permit survives commit or actual receive/lease cleanup.
"""
from __future__ import annotations

import asyncio
import base64
import binascii
from contextlib import asynccontextmanager
import hashlib
import hmac
import json
import os
import re
import unicodedata
from datetime import datetime, timedelta, timezone
from uuid import UUID, uuid4

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF
from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field, StrictInt, StrictStr, ValidationError, field_validator
from sqlalchemy import insert, select, text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncSession

from . import media_auth, media_upload_body as intake, models as m
from .db import set_tenant
from .identity import stream_cookie_user
from .inbox_realtime import append_refresh, prepare_stream
from .media_blob_crypto import BlobCryptoError, MediaBlobBinding, MediaKeyRing, _valid_key_id, seal_blob
from .media_upload_tickets import (
    UploadTicketClaims, UploadTicketError, issue_upload_ticket, read_upload_ticket,
)
from .permissions import membership_can
from .media_process_owner import MediaProcessOwner, _bind_receive_rpc


_EPOCH = datetime(1970, 1, 1, tzinfo=timezone.utc)
_MAX_INTEGER = 2**63-1
_UUID_PATTERN = r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}"
_RAW_PATH = re.compile(rb"/v1/media/uploads/("+_UUID_PATTERN.encode()+rb")/content\Z")
_CURSOR_INFO = b"messenger-platform:media-list-cursor:key:v1"
_CURSOR_AAD = b"messenger-platform:media-list-cursor:v1\0"
_CURSOR_TTL_US = 120_000_000
_TOKEN_ALPHABET = frozenset("ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-_")
_PROCESS_ADMISSION = intake.ProcessUploadAdmission()
_SAFE_METADATA = ("upload_id", "account_id", "conversation_id", "declared_bytes", "plaintext_sha256",
    "declared_mime", "display_filename", "state", "version", "created_at", "intent_expires_at",
    "payload_expires_at", "scan_expires_at", "committed_at", "terminal_reason", "deleted_at", "synthetic")
_MANAGER_ROLES = frozenset({"owner", "admin", "supervisor"})
_COMMON = (("tenant_uuid", "uuid"), ("account_uuid", "uuid"),
    ("conversation_uuid", "uuid"), ("actor", "jsonb"))
_RPC_ARGS = {
    "media_scope_resolve": (("tenant_uuid", "uuid"), ("actor", "jsonb"), ("upload_uuid", "uuid")),
    "media_intent_replay": (*_COMMON, ("idempotency_key", "text"), ("request_hash", "text")),
    "media_intent_create": (*_COMMON, ("upload_uuid", "uuid"), ("blob_uuid", "uuid"),
        ("ticket_uuid", "uuid"), ("idempotency_key", "text"), ("request_hash", "text"),
        ("declared_bytes", "bigint"), ("plaintext_sha256", "text"), ("declared_mime", "text"),
        ("display_filename", "text")),
    "media_commit_replay": (*_COMMON, ("upload_uuid", "uuid"), ("plaintext_bytes", "bigint"),
        ("plaintext_sha256", "text")),
    "media_receive_claim": (*_COMMON, ("upload_uuid", "uuid"), ("ticket_uuid", "uuid"), ("lease_uuid", "uuid")),
    "media_receive_release": (*_COMMON, ("upload_uuid", "uuid"), ("lease_uuid", "uuid"),
        ("lease_generation", "bigint")),
    "media_bytes_commit": (*_COMMON, ("upload_uuid", "uuid"), ("lease_uuid", "uuid"),
        ("lease_generation", "bigint"), ("plaintext_bytes", "bigint"), ("plaintext_sha256", "text"),
        ("ciphertext", "bytea"), ("payload_nonce", "bytea"), ("wrapped_dek", "bytea"),
        ("wrap_nonce", "bytea"), ("key_id", "text"), ("aad_version", "integer"), ("wrap_version", "bigint")),
    "media_metadata_get": (*_COMMON, ("upload_uuid", "uuid")),
    "media_metadata_list": (*_COMMON, ("before_created_at", "timestamptz"),
        ("before_upload_uuid", "uuid"), ("maximum", "integer")),
    "media_delete_replay": (*_COMMON, ("upload_uuid", "uuid"), ("expected_version", "bigint"),
        ("idempotency_key", "text"), ("request_hash", "text")),
    "media_delete": (*_COMMON, ("upload_uuid", "uuid"), ("expected_version", "bigint"),
        ("idempotency_key", "text"), ("request_hash", "text")),
}
_PROCESS_AUTH_ARGS = (("domain_uuid", "uuid"), ("owner_uuid", "uuid"), ("owner_secret", "text"))
_RPC_ARGS.update({"media_process_" + name.removeprefix("media_"): (*_PROCESS_AUTH_ARGS, *_RPC_ARGS[name])
    for name in ("media_receive_claim", "media_receive_release", "media_bytes_commit")})


def _unavailable():
    return HTTPException(503, "media_unavailable", headers={"Retry-After": "5"})


@asynccontextmanager
async def _receive_deadline(permit):
    """The original budget wraps SQL scope entry, final waits and COMMIT too."""
    loop = asyncio.get_running_loop()
    budget = asyncio.timeout_at(permit.deadline)
    try:
        async with budget:
            if loop.time() >= permit.deadline:
                raise intake.UploadBodyError("upload_deadline_exceeded")
            yield
            # A synchronously completed await/coarse timer must not produce a late ACK.
            if loop.time() >= permit.deadline:
                raise intake.UploadBodyError("upload_deadline_exceeded")
    except TimeoutError:
        if not budget.expired():
            raise
        raise intake.UploadBodyError("upload_deadline_exceeded") from None


async def _commit_receive_scope(request, ctx, permit, server_deadline):
    # Sample DB time after the preceding domain/feed waits. A timestamp from
    # scope entry would be stale; a new local+15s budget would extend admission.
    fresh = _time(await ctx.session.scalar(text("SELECT clock_timestamp()")))
    remaining_us = int((permit.deadline-asyncio.get_running_loop().time())*1_000_000)
    if remaining_us <= 0:
        raise intake.UploadBodyError("upload_deadline_exceeded")
    projected = fresh+timedelta(microseconds=remaining_us)
    # The fixed translated deadline is rechecked by the existing final gate
    # after its own deferred/identity waits. The outer monotonic timeout also
    # covers the COMMIT await; a lost commit ACK is resolved by immutable replay.
    return await media_auth.final_media_gate(request, ctx,
        deadline=min(server_deadline, projected), commit=True)


def _uuid(value):
    if type(value) is UUID:
        return value
    if type(value) is not str or len(value) != 36:
        raise ValueError("media_uuid_invalid")
    parsed = UUID(value)
    if str(parsed) != value:
        raise ValueError("media_uuid_invalid")
    return parsed


def _epoch_us(value):
    if type(value) is not datetime or value.utcoffset() is None:
        raise ValueError("media_clock_invalid")
    delta = value.astimezone(timezone.utc)-_EPOCH
    result = (delta.days*86400+delta.seconds)*1_000_000+delta.microseconds
    if not 0 <= result <= _MAX_INTEGER:
        raise ValueError("media_clock_invalid")
    return result


def _time(value):
    if type(value) is str and len(value) <= 64:
        value = datetime.fromisoformat(value)
    _epoch_us(value)
    return value.astimezone(timezone.utc)


def _canonical(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")


def _unique_pairs(pairs):
    if len(pairs) > 24:
        raise ValueError("media_json_invalid")
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("media_json_invalid")
        result[key] = value
    return result


def _integer_token(value):
    if len(value) > 20:
        raise ValueError("media_json_invalid")
    return int(value)


def _constant(_value):
    raise ValueError("media_json_invalid")


class ReserveUpload(BaseModel):
    model_config = ConfigDict(extra="forbid")
    conversation_id: UUID
    byte_length: StrictInt = Field(ge=1, le=intake.MAX_BYTES)
    sha256: StrictStr = Field(min_length=64, max_length=64, pattern=r"^[0-9a-f]{64}$", repr=False)
    media_type: StrictStr
    display_filename: StrictStr = Field(min_length=1, max_length=256, repr=False)

    @field_validator("conversation_id", mode="before")
    @classmethod
    def canonical_conversation(cls, value):
        return _uuid(value)

    @field_validator("media_type")
    @classmethod
    def supported_type(cls, value):
        if value not in {"image/png", "text/plain"}:
            raise ValueError("media_type_invalid")
        return value

    @field_validator("display_filename")
    @classmethod
    def safe_filename(cls, value):
        try:
            valid = (len(value.encode("utf-8")) <= 256 and bool(value.strip())
                and not any(char in "/\\" or unicodedata.category(char) in {"Cc", "Cf"} for char in value))
        except UnicodeError:
            valid = False
        if not valid:
            raise ValueError("media_filename_invalid")
        return value


class DeleteUpload(BaseModel):
    model_config = ConfigDict(extra="forbid")
    expected_version: StrictInt = Field(ge=1, le=_MAX_INTEGER-1)


def is_raw_media_upload(scope):
    """Exact binary bypass predicate; encoded aliases/query/methods stay JSON-limited."""
    if (type(scope) is not dict or scope.get("type") != "http" or scope.get("method") != "PUT"
            or scope.get("query_string") != b"" or scope.get("root_path", "") != ""):
        return False
    raw = scope.get("raw_path")
    return (type(raw) is bytes and _RAW_PATH.fullmatch(raw) is not None
        and scope.get("path") == raw.decode("ascii"))


def _header(request, name, maximum, code, *, required=True):
    values = [value for key, value in request.scope.get("headers", ()) if key.lower() == name]
    if (len(values) > 1 or required and not values
            or any(type(value) is not bytes or not 1 <= len(value) <= maximum or not value.isascii()
                or any(char < 33 or char > 126 for char in value) for value in values)):
        raise HTTPException(422, code)
    return values[0].decode("ascii") if values else None


def _idempotency(request):
    return _header(request, b"idempotency-key", 64, "invalid_idempotency_key")


def _actor(actor):
    return {"user_id": str(actor.user_id), "session_id": str(actor.session_id),
        "membership_id": str(actor.membership_id), "membership_generation": actor.membership_generation,
        "mfa_generation": actor.mfa_generation, "recovery_generation": actor.recovery_generation,
        "authenticated_at_us": _epoch_us(actor.authenticated_at), "cookie_hash": actor.cookie_digest}


def _scope(actor):
    return {"tenant_uuid": actor.tenant_id, "account_uuid": actor.account_id,
        "conversation_uuid": actor.conversation_id, "actor": _actor(actor)}


def _request_hash(actor, action, body, upload_id=None):
    return hashlib.sha256(_canonical({"action": action, "tenant_id": str(actor.tenant_id),
        "account_id": str(actor.account_id), "conversation_id": str(actor.conversation_id),
        "upload_id": str(upload_id) if upload_id is not None else None,
        "user_id": str(actor.user_id), "membership_id": str(actor.membership_id),
        "membership_generation": actor.membership_generation, "body": body.model_dump(mode="json")})).hexdigest()


async def _rpc(session, name, **values):
    arguments = _RPC_ARGS[name]
    if set(values) != {argument for argument, _ in arguments}:
        raise ValueError("media_rpc_arguments_invalid")
    parameters = dict(values)
    if "actor" in parameters:
        parameters["actor"] = _canonical(parameters["actor"]).decode("utf-8")
    expression = ",".join(f"{argument}=>CAST(:{argument} AS {kind})" for argument, kind in arguments)
    statement = text(f"SELECT public.{name}({expression}) AS result").columns(result=JSONB)
    try:
        result = await session.scalar(statement, parameters)
    except DBAPIError as error:
        code = getattr(error.orig, "sqlstate", None)
        primary = getattr(getattr(error.orig, "__cause__", None), "message", None)
        if (code == "P0002" and primary == "media_not_found"
                or code == "42501" and primary in {"media_actor_invalid", "media_scope", "media_ticket_invalid"}):
            raise HTTPException(404, "not_found") from None
        if code == "23514":
            if primary in {"media_idempotency_conflict", "media_version_conflict", "media_receive_conflict",
                    "media_already_committed", "media_storage_limit"}:
                raise HTTPException(409, primary) from None
            if primary in {"media_resource_limit", "media_receive_limit", "media_process_receive_capacity"}:
                raise HTTPException(429, primary, headers={"Retry-After": "5"}) from None
            if primary == "media_upload_expired":
                raise HTTPException(410, "media_upload_expired") from None
            if primary == "media_billing_suspended":
                raise HTTPException(409, "billing_suspended") from None
            if primary in {"media_request_invalid", "media_filename_invalid"}:
                raise HTTPException(422, primary) from None
        raise
    if result is not None and type(result) is not dict:
        raise _unavailable()
    return result


async def _configure(session, tenant_id):
    await set_tenant(session, tenant_id)
    await session.execute(text("SET LOCAL statement_timeout='2s'"))
    await session.execute(text("SET LOCAL lock_timeout='2s'"))


async def _capture_upload_actor(request, upload_id, action):
    """Read-only protected discovery, then ordered capture of the same original tuple."""
    tenant_id = media_auth._request_gate(request, action)
    try:
        async with asyncio.timeout(2):
            user = await stream_cookie_user(request)
            async with AsyncSession(request.app.state.engine) as session:
                await _configure(session, tenant_id)
                member = (await session.execute(select(m.memberships).where(
                    m.memberships.c.tenant_id == tenant_id, m.memberships.c.user_id == user["id"]))).mappings().first()
                if not member or member["revoked_at"] or not membership_can(member, action):
                    raise HTTPException(404, "not_found")
                identity = {"user_id": str(user["id"]), "session_id": str(user["session_id"]),
                    "membership_id": str(member["id"]), "membership_generation": member["access_generation"],
                    "mfa_generation": user["mfa_generation"], "recovery_generation": user["recovery_generation"],
                    "authenticated_at_us": _epoch_us(user["authenticated_at"]), "cookie_hash": user["_cookie_digest"]}
                located = await _rpc(session, "media_scope_resolve", tenant_uuid=tenant_id,
                    actor=identity, upload_uuid=upload_id)
                if located is None:
                    raise HTTPException(404, "not_found")
                try:
                    conversation_id, account_id = _uuid(located["conversation_id"]), _uuid(located["account_id"])
                except (ValueError, TypeError, KeyError):
                    raise _unavailable() from None
            # No discovered scope escapes before a new ordered authority capture.
            actor = await media_auth.capture_media_actor(request, conversation_id, action=action)
            if (actor.tenant_id != tenant_id or actor.account_id != account_id or _actor(actor) != identity):
                raise HTTPException(404, "not_found")
            return actor
    except (TimeoutError, DBAPIError):
        raise _unavailable() from None


def _metadata(value, *, member=None, now=None):
    if type(value) is not dict or "upload_id" not in value or "state" not in value or "version" not in value:
        raise _unavailable()
    result = {name: value[name] for name in _SAFE_METADATA if name in value}
    if result["state"] not in {"reserved", "quarantined", "expired", "deleted"}:
        raise _unavailable()
    if now is not None:
        deadlines = ([value.get("intent_expires_at")] if result["state"] == "reserved"
            else [value.get("payload_expires_at"), value.get("scan_expires_at")]
            if result["state"] == "quarantined" else [])
        if any(deadline is not None and _time(deadline) <= now for deadline in deadlines):
            result["state"] = "expired"
    result["allowed_actions"] = (["delete"] if result["state"] != "deleted" and member is not None
        and (member["role"] in _MANAGER_ROLES or value.get("original_uploader") is True) else [])
    return result


def _match_ticket(claims, actor, upload_id):
    if (claims.upload_id != upload_id or claims.tenant_id != actor.tenant_id
            or claims.account_id != actor.account_id or claims.conversation_id != actor.conversation_id
            or any(getattr(claims, name) != _actor(actor)[name]
                for name in ("membership_generation", "mfa_generation", "recovery_generation", "authenticated_at_us"))
            or any(getattr(claims, name) != getattr(actor, name)
                for name in ("user_id", "session_id", "membership_id"))
            or not hmac.compare_digest(claims.cookie_hash, actor.cookie_digest)):
        raise HTTPException(404, "not_found")


def _match_identity(claims, value):
    try:
        valid = (all(_uuid(value[name]) == getattr(claims, name)
            for name in ("tenant_id", "account_id", "conversation_id", "upload_id", "blob_id", "ticket_id"))
            and value["declared_bytes"] == claims.byte_length
            and value["plaintext_sha256"] == claims.sha256 and value["declared_mime"] == claims.media_type
            and _epoch_us(_time(value["created_at"])) == claims.created_at_us
            and _epoch_us(_time(value["intent_expires_at"])) == claims.intent_expires_at_us)
    except (ValueError, KeyError, TypeError):
        raise _unavailable() from None
    if not valid:
        raise HTTPException(409, "media_idempotency_conflict")


def _cursor_binding(actor):
    return {"tenant_id": str(actor.tenant_id), "account_id": str(actor.account_id),
        "conversation_id": str(actor.conversation_id), **_actor(actor)}


def _cursor_key(keyring, key_id):
    return HKDF(algorithm=hashes.SHA256(), length=32, salt=None, info=_CURSOR_INFO).derive(keyring._key(key_id))


def _cursor_aad(key_id):
    raw = key_id.encode("ascii")
    return _CURSOR_AAD+len(raw).to_bytes(1, "big")+raw


def _cursor_issue(actor, row, now, keyring):
    issued = _epoch_us(now)
    payload = {**_cursor_binding(actor), "version": 1, "purpose": "media-list",
        "before_created_at_us": _epoch_us(_time(row["created_at"])), "before_upload_id": str(_uuid(row["upload_id"])),
        "issued_at_us": issued, "expires_at_us": issued+_CURSOR_TTL_US}
    encoded = _canonical(payload)
    if len(encoded) > 2048:
        raise _unavailable()
    key_id, nonce = keyring.active_key_id, os.urandom(12)
    encrypted = AESGCM(_cursor_key(keyring, key_id)).encrypt(nonce, encoded, _cursor_aad(key_id))
    return "mc1."+key_id+"."+base64.urlsafe_b64encode(nonce+encrypted).decode("ascii").rstrip("=")


def _cursor_read(token, actor, now, keyring):
    try:
        if type(token) is not str or not 1 <= len(token) <= 4096 or not token.isascii():
            raise ValueError("invalid_cursor")
        parts = token.split(".")
        if len(parts) != 3 or parts[0] != "mc1" or not _valid_key_id(parts[1]):
            raise ValueError("invalid_cursor")
        key_id, encoded = parts[1:]
        if not encoded or any(char not in _TOKEN_ALPHABET for char in encoded):
            raise ValueError("invalid_cursor")
        packet = base64.b64decode(encoded+"="*(-len(encoded) % 4), altchars=b"-_", validate=True)
        if (not 29 <= len(packet) <= 2076
                or base64.urlsafe_b64encode(packet).decode("ascii").rstrip("=") != encoded):
            raise ValueError("invalid_cursor")
        plaintext = AESGCM(_cursor_key(keyring, key_id)).decrypt(packet[:12], packet[12:], _cursor_aad(key_id))
        values = json.loads(plaintext.decode("utf-8"), object_pairs_hook=_unique_pairs,
            parse_constant=_constant, parse_int=_integer_token)
        expected = {**_cursor_binding(actor), "version": 1, "purpose": "media-list"}
        fields = {"before_created_at_us", "before_upload_id", "issued_at_us", "expires_at_us"}
        if (type(values) is not dict or set(values) != set(expected)|fields or _canonical(values) != plaintext
                or any(type(values[key]) is not type(value) or values[key] != value for key, value in expected.items())
                or any(type(values[key]) is not int or not 0 <= values[key] <= _MAX_INTEGER
                    for key in ("before_created_at_us", "issued_at_us", "expires_at_us"))
                or not 0 < values["expires_at_us"]-values["issued_at_us"] <= _CURSOR_TTL_US
                or not values["issued_at_us"] <= _epoch_us(now) < values["expires_at_us"]):
            raise ValueError("invalid_cursor")
        return (_EPOCH+timedelta(microseconds=values["before_created_at_us"]), _uuid(values["before_upload_id"]))
    except (ValueError, TypeError, KeyError, UnicodeError, OverflowError, RecursionError,
            binascii.Error, InvalidTag, BlobCryptoError):
        raise HTTPException(422, "invalid_media_cursor") from None


class MediaUploadService:
    """One configured service per app, sharing one fail-fast process admission."""

    def __init__(self, keyring: MediaKeyRing, *, process_owner: MediaProcessOwner | None = None):
        if type(keyring) is not MediaKeyRing:
            raise ValueError("media_keyring_invalid")
        if process_owner is not None and type(process_owner) is not MediaProcessOwner:
            raise ValueError("media_process_owner_invalid")
        self._keyring, self._admission = keyring, _PROCESS_ADMISSION
        self._process_owner = process_owner
        self._content_owners = set()
        self._cleanup_tasks = set()
        self._stopping = False
        self.cleanup_failures = 0

    def __repr__(self):
        return "MediaUploadService()"

    def _private_scope(self, request, actor, *, parent_write=False):
        if self._process_owner is None:
            return media_auth.media_scope(request, actor, parent_write=parent_write)
        return media_auth.media_scope(request, actor, parent_write=parent_write, process_owner=self._process_owner)

    async def _receive_rpc(self, session, name, **values):
        if (type(name) is not str or name not in {"media_receive_claim", "media_receive_release", "media_bytes_commit"}
                or set(values) != {argument for argument, _ in _RPC_ARGS[name]}):
            raise ValueError("media_rpc_arguments_invalid")
        if self._process_owner is not None:
            name, values = _bind_receive_rpc(name, self._process_owner, values)
        return await _rpc(session, name, **values)

    def begin_shutdown(self):
        """Fence only this service; other apps may share process admission."""
        self._stopping = True

    def _require_running(self):
        if self._stopping:
            raise _unavailable()

    @property
    def cleanup_quiescent(self):
        # A completed task awaiting its removal callback is still registered.
        # Health also checks failures, but physical quiescence does not.
        return not self._content_owners and not self._cleanup_tasks

    async def reserve(self, request, body: ReserveUpload, idempotency_key):
        actor = await media_auth.capture_media_actor(request, body.conversation_id, action="inbox:write")
        digest = _request_hash(actor, "reserve", body)
        async with self._private_scope(request, actor) as ctx:
            values = {**_scope(actor), "idempotency_key": idempotency_key, "request_hash": digest}
            result = await _rpc(ctx.session, "media_intent_replay", **values)
            if result is None:
                prepared = await prepare_stream(ctx.session, actor.tenant_id, actor.account_id,
                    synthetic=ctx.conversation["synthetic"])
                result = await _rpc(ctx.session, "media_intent_create", **values,
                    upload_uuid=uuid4(), blob_uuid=uuid4(), ticket_uuid=uuid4(), declared_bytes=body.byte_length,
                    plaintext_sha256=body.sha256, declared_mime=body.media_type, display_filename=body.display_filename)
                await self._visible(ctx, actor, prepared, "reserve", _uuid(result["upload_id"]))
            now = await media_auth.final_media_gate(request, ctx, commit=True)
        response = _metadata(result)
        response["upload_ticket"] = None
        if _time(result["intent_expires_at"]) > now:
            claims = UploadTicketClaims(actor.tenant_id, actor.account_id, actor.conversation_id,
                _uuid(result["upload_id"]), _uuid(result["blob_id"]), _uuid(result["ticket_id"]),
                actor.user_id, actor.session_id, actor.membership_id, actor.membership_generation,
                actor.mfa_generation, actor.recovery_generation, _epoch_us(actor.authenticated_at), actor.cookie_digest,
                result["declared_bytes"], result["plaintext_sha256"], result["declared_mime"],
                _epoch_us(_time(result["created_at"])), _epoch_us(_time(result["intent_expires_at"])))
            response["upload_ticket"] = issue_upload_ticket(claims, self._keyring)
        return response

    async def metadata(self, request, upload_id):
        actor = await _capture_upload_actor(request, upload_id, "inbox:read")
        async with self._private_scope(request, actor, parent_write=True) as ctx:
            result = await _rpc(ctx.session, "media_metadata_get", **_scope(actor), upload_uuid=upload_id)
            now = await media_auth.final_media_gate(request, ctx)
            if result is None or result.get("state") == "deleted":
                raise HTTPException(404, "not_found")
            return _metadata(result, member=ctx.member, now=now)

    async def listing(self, request, conversation_id, *, limit=50, cursor=None):
        if type(limit) is not int or not 1 <= limit <= 100:
            raise HTTPException(422, "invalid_media_query")
        actor = await media_auth.capture_media_actor(request, conversation_id, action="inbox:read")
        async with self._private_scope(request, actor, parent_write=True) as ctx:
            before, before_id = _cursor_read(cursor, actor, ctx.now, self._keyring) if cursor is not None else (None, None)
            result = await _rpc(ctx.session, "media_metadata_list", **_scope(actor),
                before_created_at=before, before_upload_uuid=before_id, maximum=min(limit+1, 100))
            if type(result) is not dict or type(result.get("items")) is not list or len(result["items"]) > 100:
                raise _unavailable()
            now = await media_auth.final_media_gate(request, ctx)
            rows = result["items"][:limit]
            items = [_metadata(row, member=ctx.member, now=now) for row in rows]
        more = len(result["items"]) > limit or limit == 100 and len(rows) == 100
        return {"items": items, "next_cursor": _cursor_issue(actor, rows[-1], now, self._keyring) if rows and more else None}

    async def delete(self, request, upload_id, body: DeleteUpload, idempotency_key):
        actor = await _capture_upload_actor(request, upload_id, "inbox:write")
        digest = _request_hash(actor, "delete", body, upload_id)
        async with self._private_scope(request, actor) as ctx:
            values = {**_scope(actor), "upload_uuid": upload_id, "expected_version": body.expected_version,
                "idempotency_key": idempotency_key, "request_hash": digest}
            result = await _rpc(ctx.session, "media_delete_replay", **values)
            if result is None:
                prepared = await prepare_stream(ctx.session, actor.tenant_id, actor.account_id,
                    synthetic=ctx.conversation["synthetic"])
                result = await _rpc(ctx.session, "media_delete", **values)
                await self._visible(ctx, actor, prepared, "delete", upload_id)
            await media_auth.final_media_gate(request, ctx, commit=True)
        return _metadata(result)

    async def content(self, request, upload_id):
        # Middleware may cancel an outer request before this inner handler has
        # reached its cleanup handoff. Register a distinct completion token for
        # every attempt before the first await, including actor capture.
        completion = asyncio.get_running_loop().create_future()
        self._content_owners.add(completion)
        try:
            self._require_running()
            return await self._content(request, upload_id)
        finally:
            # _content has already synchronously handed its permit to cleanup,
            # or closed the manager. No await may separate that handoff from
            # this token's removal/completion.
            self._content_owners.discard(completion)
            completion.set_result(None)

    async def _content(self, request, upload_id):
        if not is_raw_media_upload(request.scope):
            raise HTTPException(404, "not_found")
        token = _header(request, b"x-media-upload-ticket", 4096, "media_upload_ticket_invalid")
        try:
            claims = read_upload_ticket(token, self._keyring, now_us=_epoch_us(datetime.now(timezone.utc)))
        except UploadTicketError as error:
            raise HTTPException(410 if error.code == "media_upload_ticket_expired" else 404,
                "media_upload_expired" if error.code == "media_upload_ticket_expired" else "not_found") from None
        actor = await media_auth.capture_media_actor(request, claims.conversation_id, action="inbox:write")
        self._require_running()
        _match_ticket(claims, actor, upload_id)
        ticket_deadline = _EPOCH+timedelta(microseconds=claims.intent_expires_at_us)
        try:
            intake.parse_framing(request.scope["headers"], claims.byte_length)
            async with self._private_scope(request, actor) as ctx:
                replay = await _rpc(ctx.session, "media_commit_replay", **_scope(actor), upload_uuid=upload_id,
                    plaintext_bytes=claims.byte_length, plaintext_sha256=claims.sha256)
                if replay is not None:
                    _match_identity(claims, replay)
                    await media_auth.final_media_gate(request, ctx, deadline=ticket_deadline)
                    return _metadata(replay)
                now = await media_auth.final_media_gate(request, ctx, deadline=ticket_deadline)
            del ctx
            loop = asyncio.get_running_loop()
            started = loop.time()
            local_deadline = started+min(15, (ticket_deadline-now).total_seconds())
            self._require_running()
            manager = self._admission.admit(intake.UploadPrincipal(actor.tenant_id, actor.user_id, actor.session_id),
                claims.byte_length, deadline=local_deadline)
            permit = manager.__enter__()
            lease, received, encrypted, committed = None, None, None, False
            try:
                phase_started = loop.time()
                async with _receive_deadline(permit), self._private_scope(request, actor) as ctx:
                    replay = await _rpc(ctx.session, "media_commit_replay", **_scope(actor), upload_uuid=upload_id,
                        plaintext_bytes=claims.byte_length, plaintext_sha256=claims.sha256)
                    if replay is not None:
                        _match_identity(claims, replay)
                        await media_auth.final_media_gate(request, ctx, deadline=ticket_deadline)
                        return _metadata(replay)
                    self._require_running()
                    lease_id = uuid4()
                    claim = await self._receive_rpc(ctx.session, "media_receive_claim", **_scope(actor), upload_uuid=upload_id,
                        ticket_uuid=claims.ticket_id, lease_uuid=lease_id)
                    _match_identity(claims, claim)
                    if (_uuid(claim["lease_id"]) != lease_id or type(claim["lease_generation"]) is not int
                            or not 1 <= claim["lease_generation"] <= _MAX_INTEGER):
                        raise _unavailable()
                    lease_deadline = min(ticket_deadline, _time(claim["lease_deadline"]))
                    lease = (lease_id, claim["lease_generation"])
                    self._require_running()
                    fresh = await _commit_receive_scope(request, ctx, permit, lease_deadline)
                    self._require_running()
                    permit.deadline = min(permit.deadline, phase_started+(lease_deadline-fresh).total_seconds())
                del ctx, claim
                self._require_running()
                received = await intake.read_body(request.receive, request.scope["headers"], permit,
                    expected_sha256=claims.sha256)
                if loop.time() >= permit.deadline:
                    raise intake.UploadBodyError("upload_deadline_exceeded")
                bound = MediaBlobBinding(actor.tenant_id, actor.account_id, actor.conversation_id, upload_id,
                    claims.blob_id, claims.sha256, claims.byte_length, claims.media_type)
                encrypted = seal_blob(bound, received.data, self._keyring)
                if loop.time() >= permit.deadline:
                    raise intake.UploadBodyError("upload_deadline_exceeded")
                async with _receive_deadline(permit), self._private_scope(request, actor) as ctx:
                    replay = await _rpc(ctx.session, "media_commit_replay", **_scope(actor), upload_uuid=upload_id,
                        plaintext_bytes=claims.byte_length, plaintext_sha256=claims.sha256)
                    if replay is None:
                        prepared = await prepare_stream(ctx.session, actor.tenant_id, actor.account_id,
                            synthetic=ctx.conversation["synthetic"])
                        result = await self._receive_rpc(ctx.session, "media_bytes_commit", **_scope(actor), upload_uuid=upload_id,
                            lease_uuid=lease[0], lease_generation=lease[1], plaintext_bytes=received.byte_length,
                            plaintext_sha256=received.sha256, ciphertext=encrypted.ciphertext,
                            payload_nonce=encrypted.payload_nonce, wrapped_dek=encrypted.wrapped_dek,
                            wrap_nonce=encrypted.wrap_nonce, key_id=encrypted.key_id,
                            aad_version=encrypted.aad_version, wrap_version=encrypted.wrap_version)
                        _match_identity(claims, result)
                        await self._visible(ctx, actor, prepared, "quarantine", upload_id)
                        await _commit_receive_scope(request, ctx, permit, lease_deadline)
                    else:
                        _match_identity(claims, replay)
                        result = replay
                        await media_auth.final_media_gate(request, ctx, deadline=ticket_deadline)
                    committed = True
                return _metadata(result)
            finally:
                received = encrypted = None
                if lease is not None and not committed:
                    self._start_cleanup(request.app.state.engine, actor, upload_id, lease, manager, permit)
                else:
                    manager.__exit__(None, None, None)
        except intake.UploadBodyError as error:
            status = (429 if error.code == "upload_process_capacity" else 413 if error.code == "upload_body_too_large"
                else 408 if error.code in {"upload_deadline_exceeded", "upload_receive_timeout"} else 422)
            raise HTTPException(status, error.code, headers={"Retry-After": "5"} if status == 429 else None) from None
        except BlobCryptoError:
            raise _unavailable() from None

    async def _visible(self, ctx, actor, prepared, action, upload_id):
        await ctx.session.execute(insert(m.audit).values(id=uuid4(), tenant_id=actor.tenant_id,
            actor_user_id=actor.user_id, action="inbox.media_"+action, object_id=upload_id))
        await append_refresh(ctx.session, prepared, ("list", "thread"))

    def _start_cleanup(self, engine, actor, upload_id, lease, manager, permit):
        async def cleanup():
            try:
                pending = permit.pending
                if pending is not None and not pending.done():
                    # No new cancellation or replacement task while old receive lives.
                    await asyncio.wait({pending})
                async with asyncio.timeout(2), AsyncSession(engine) as session:
                    await _configure(session, actor.tenant_id)
                    await self._receive_rpc(session, "media_receive_release", **_scope(actor), upload_uuid=upload_id,
                        lease_uuid=lease[0], lease_generation=lease[1])
                    await session.execute(text("SET CONSTRAINTS ALL IMMEDIATE"))
                    await session.commit()
            except BaseException:
                self.cleanup_failures += 1
                raise
            finally:
                manager.__exit__(None, None, None)
        task = asyncio.create_task(cleanup(), name="media-upload-lease-cleanup")
        self._cleanup_tasks.add(task)
        def finished(done):
            self._cleanup_tasks.discard(done)
            if not done.cancelled():
                done.exception()
        task.add_done_callback(finished)

    async def drain_cleanup(self):
        """Observe owners and late cleanup under one budget; never cancel them.

        Calling this helper alone does not fence new requests. Lifespan first
        calls begin_shutdown synchronously to make quiescence stable.
        """
        loop = asyncio.get_running_loop()
        deadline = loop.time()+2.1
        while not self.cleanup_quiescent:
            remaining = deadline-loop.time()
            if remaining <= 0:
                return False
            # Refresh after every completion: an owner can register cleanup
            # before settling its token. Keep done tasks until their actual
            # removal callbacks run; asyncio.wait provides that callback turn.
            tasks = self._content_owners | self._cleanup_tasks
            await asyncio.wait(tasks, timeout=remaining, return_when=asyncio.FIRST_COMPLETED)
        return self.cleanup_failures == 0


def _service(request):
    service = getattr(request.app.state, "media_upload_service", None)
    if type(service) is not MediaUploadService:
        raise HTTPException(404, "not_found")
    return service


async def _json_body(request, model):
    content_type = _header(request, b"content-type", 64, "invalid_media_request")
    if content_type.lower() not in {"application/json", "application/json;charset=utf-8"}:
        raise HTTPException(422, "invalid_media_request")
    raw = await request.body()
    try:
        if not 1 <= len(raw) <= 65536:
            raise ValueError("media_json_invalid")
        value = json.loads(raw.decode("utf-8"), object_pairs_hook=_unique_pairs,
            parse_constant=_constant, parse_int=_integer_token)
        return model.model_validate(value)
    except (ValueError, TypeError, UnicodeError, RecursionError, ValidationError):
        raise HTTPException(422, "invalid_media_request") from None


def _response(value, status=200):
    return JSONResponse(value, status_code=status, headers={"Cache-Control": "no-store"})


def _path_uuid(value):
    try:
        return _uuid(value)
    except (ValueError, TypeError):
        raise HTTPException(404, "not_found") from None


def router():
    routes = APIRouter(tags=["Private Inbox quarantine uploads"])
    idempotency = {"name": "Idempotency-Key", "in": "header", "required": True,
        "schema": {"type": "string", "minLength": 1, "maxLength": 64}}

    @routes.post("/v1/media/uploads", status_code=201, openapi_extra={
        "requestBody": {"required": True, "content": {"application/json": {"schema": ReserveUpload.model_json_schema()}}},
        "parameters": [idempotency]})
    async def reserve(request: Request):
        service = _service(request)
        body = await _json_body(request, ReserveUpload)
        return _response(await service.reserve(request, body, _idempotency(request)), 201)

    @routes.put("/v1/media/uploads/{upload_id}/content", status_code=202, openapi_extra={
        "requestBody": {"required": True, "content": {"application/octet-stream": {"schema": {"type": "string", "format": "binary"}}}},
        "parameters": [{"name": "X-Media-Upload-Ticket", "in": "header", "required": True,
            "schema": {"type": "string", "minLength": 1, "maxLength": 4096}}]})
    async def content(upload_id: str, request: Request):
        return _response(await _service(request).content(request, _path_uuid(upload_id)), 202)

    @routes.get("/v1/media/{upload_id}")
    async def metadata(upload_id: str, request: Request):
        return _response(await _service(request).metadata(request, _path_uuid(upload_id)))

    @routes.get("/v1/conversations/{conversation_id}/media", openapi_extra={"parameters": [
        {"name": "limit", "in": "query", "required": False,
            "schema": {"type": "integer", "minimum": 1, "maximum": 100, "default": 50}},
        {"name": "cursor", "in": "query", "required": False,
            "schema": {"type": "string", "maxLength": 4096}}]})
    async def listing(conversation_id: str, request: Request):
        service = _service(request)
        values = request.query_params.multi_items()
        if (len(values) > 2 or len({name for name, _ in values}) != len(values)
                or any(name not in {"limit", "cursor"} for name, _ in values)):
            raise HTTPException(422, "invalid_media_query")
        supplied = request.query_params.get("limit", "50")
        if (not supplied.isascii() or not supplied.isdecimal() or len(supplied) > 3
                or str(int(supplied)) != supplied or not 1 <= int(supplied) <= 100):
            raise HTTPException(422, "invalid_media_query")
        return _response(await service.listing(request, _path_uuid(conversation_id), limit=int(supplied),
            cursor=request.query_params.get("cursor")))

    @routes.delete("/v1/media/{upload_id}", openapi_extra={
        "requestBody": {"required": True, "content": {"application/json": {"schema": DeleteUpload.model_json_schema()}}},
        "parameters": [idempotency]})
    async def delete(upload_id: str, request: Request):
        service = _service(request)
        body = await _json_body(request, DeleteUpload)
        return _response(await service.delete(request, _path_uuid(upload_id), body, _idempotency(request)))

    return routes
