"""Durable, cookie-scoped Inbox invalidation and advisory presence.

SQL transactions end before a network write or notification wait. The feed owns
no customer payload, private resource IDs, command intent or send permission.
"""
import asyncio
import base64
import hashlib
import hmac
import json
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Literal
from types import MappingProxyType
from uuid import UUID, uuid4

from cryptography.fernet import Fernet, InvalidToken
from fastapi import APIRouter, HTTPException, Query, Request
from pydantic import BaseModel, ConfigDict, Field, StrictBool, StrictInt
from sqlalchemy import and_, func, insert, or_, select, text, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.responses import Response

from . import conversation_models as cm, inbox_realtime_models as rt, models as m
from .db import set_tenant
from .permissions import membership_can
from .email_test import EMAIL, email_reply_ready
from .telegram_test import TELEGRAM_BOT, telegram_reply_ready
from .identity import require_bootstrap_origin, stream_cookie_user, stream_session_authority


RELOAD_FLAGS = ("list", "thread", "notes", "catalog", "mentions", "attention", "presence")
RELOAD_BITS = {value: 1 << index for index, value in enumerate(RELOAD_FLAGS)}
ALL_RELOAD = tuple(RELOAD_FLAGS)
EVENT_BYTES = 128
EVENTS_PER_ACCOUNT = 100_000
EVENTS_PER_WORKSPACE = 1_000_000
RETAINED_BYTES_PER_WORKSPACE = 128 * 1024 * 1024
STREAMS_PER_WORKSPACE = 10_000
CONNECTIONS_PER_SESSION = 2
CONNECTIONS_PER_MEMBER = 6
CONNECTIONS_PER_WORKSPACE = 200
CONNECTIONS_PER_PROCESS = 1000
RETAINED_CONNECTIONS_PER_WORKSPACE = 1000
RETAINED_PRESENCE_PER_WORKSPACE = 1000
PAGE_LIMIT = 100
FRAME_BYTES_LIMIT = 64 * 1024
CURSOR_LIMIT = 1024
CURSOR_TTL_SECONDS = 3600
LEASE_SECONDS = 30
CONNECTION_SECONDS = 300
POLL_SECONDS = 3
PING_SECONDS = 15
EXPIRY_REFRESH_SECONDS = 30
WRITE_SECONDS = 2
HEARTBEAT_SECONDS = 5
VIEW_SECONDS = 30
TYPING_SECONDS = 8
MAX_CLIENT_SEQUENCE = 2**53 - 1


def reload_mask(values):
    if not values or any(value not in RELOAD_BITS for value in values):
        raise ValueError("invalid_inbox_reload_flags")
    return sum(RELOAD_BITS[value] for value in set(values))


def reload_flags(mask):
    if type(mask) is not int or not 1 <= mask < 128:
        raise ValueError("invalid_inbox_reload_mask")
    return [value for value in RELOAD_FLAGS if mask & RELOAD_BITS[value]]


def _canonical(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode("ascii")


def _integer(value, minimum=0):
    if type(value) is not int or not minimum <= value <= 2**63 - 1:
        raise ValueError("invalid_inbox_cursor")
    return value


@dataclass(frozen=True)
class StreamActor:
    tenant_id: UUID
    account_id: UUID
    user_id: UUID
    session_id: UUID
    membership_id: UUID
    membership_generation: int
    identity: object

    def cursor_binding(self):
        return [value.hex for value in (self.tenant_id, self.account_id, self.user_id,
            self.session_id, self.membership_id)] + [self.membership_generation,
            self.identity["mfa_generation"], self.identity["recovery_generation"], self.identity["_cookie_digest"]]


@dataclass(frozen=True)
class StreamPosition:
    shared_id: UUID
    personal_id: UUID
    shared_sequence: int
    personal_sequence: int
    policy_sequence: int = 0


class CursorCodec:
    """A separate key namespace supports rotation without clear high-water marks."""

    def __init__(self, keys, active_key_id):
        if (not isinstance(keys, dict) or active_key_id not in keys or len(keys) > 3
                or any(not isinstance(key, str) or not key.isalnum() or not 1 <= len(key) <= 16 for key in keys)):
            raise ValueError("invalid_inbox_cursor_keys")
        self.active_key_id = active_key_id
        self.keys = {name: Fernet(value.encode("ascii") if isinstance(value, str) else value)
            for name, value in keys.items()}

    @classmethod
    def from_settings(cls, settings):
        configured = getattr(settings, "inbox_stream_cursor_keys", ())
        if configured:
            keys = {hashlib.sha256(value.encode("ascii")).hexdigest()[:12]: value for value in configured}
            return cls(keys, hashlib.sha256(configured[0].encode("ascii")).hexdigest()[:12])
        # Domain separation prevents a cursor being accepted as another encrypted
        # platform secret. Explicit key rings can rotate this namespace separately.
        try:
            source = base64.urlsafe_b64decode(settings.encryption_key.encode("ascii"))
            if len(source) != 32:
                raise ValueError
        except (ValueError, UnicodeError):
            raise HTTPException(503, "inbox_stream_unavailable") from None
        derived = hmac.new(source, b"messenger-platform/inbox-cursor/v1", hashlib.sha256).digest()
        name = hashlib.sha256(derived).hexdigest()[:12]
        return cls({name: base64.urlsafe_b64encode(derived)}, name)

    def _encode(self, payload):
        token = self.keys[self.active_key_id].encrypt(_canonical(payload)).decode("ascii")
        value = f"ir1.{self.active_key_id}.{token}"
        if len(value) > CURSOR_LIMIT:
            raise ValueError("inbox_cursor_size_exceeded")
        return value

    def _decode(self, value):
        try:
            if type(value) is not str or not 1 <= len(value) <= CURSOR_LIMIT or not value.isascii():
                raise ValueError
            namespace, key, token = value.split(".", 2)
            if namespace != "ir1" or key not in self.keys:
                raise ValueError
            raw = self.keys[key].decrypt(token.encode("ascii"))
            if len(raw) > 640:
                raise ValueError
            data = json.loads(raw)
            if type(data) is not list:
                raise ValueError
            return data
        except (ValueError, TypeError, UnicodeError, InvalidToken, json.JSONDecodeError):
            raise HTTPException(422, "invalid_inbox_cursor") from None

    def encode(self, actor, position, now):
        return self._encode(["cursor", 1, *actor.cursor_binding(), position.shared_id.hex,
            position.personal_id.hex, position.shared_sequence, position.personal_sequence,
            position.policy_sequence,
            int((now + timedelta(seconds=CURSOR_TTL_SECONDS)).timestamp())])

    def decode(self, value, actor, now):
        data = self._decode(value)
        try:
            bound = 2 + len(actor.cursor_binding())
            if len(data) != bound + 6 or data[:2] != ["cursor", 1] or data[2:bound] != actor.cursor_binding():
                raise ValueError
            _integer(data[1], 1)
            _integer(data[7], 1)
            _integer(data[8])
            _integer(data[9])
            shared, personal = UUID(hex=data[bound]), UUID(hex=data[bound + 1])
            if shared.hex != data[bound] or personal.hex != data[bound + 1]:
                raise ValueError
            position = StreamPosition(shared, personal, _integer(data[bound + 2]), _integer(data[bound + 3]), _integer(data[bound + 4]))
            deadline = _integer(data[bound + 5], 1)
            if deadline > int(now.timestamp()) + CURSOR_TTL_SECONDS:
                raise ValueError
        except (ValueError, TypeError, AttributeError):
            raise HTTPException(422, "invalid_inbox_cursor") from None
        if deadline <= now.timestamp():
            raise HTTPException(410, "cursor_expired")
        return position

    def connection_token(self, actor, connection, expires_at):
        return self._encode(["connection", 1, *actor.cursor_binding(), connection.hex,
            int(expires_at.timestamp())])

    def decode_connection(self, value, actor, now):
        try:
            data = self._decode(value)
        except HTTPException:
            raise HTTPException(422, "invalid_presence_token") from None
        try:
            bound = 2 + len(actor.cursor_binding())
            if len(data) != bound + 2 or data[:2] != ["connection", 1] or data[2:bound] != actor.cursor_binding():
                raise ValueError
            _integer(data[1], 1)
            _integer(data[7], 1)
            _integer(data[8])
            _integer(data[9])
            identifier, deadline = UUID(hex=data[bound]), _integer(data[bound + 1], 1)
            if identifier.hex != data[bound]:
                raise ValueError
        except (ValueError, TypeError, AttributeError):
            raise HTTPException(422, "invalid_presence_token") from None
        if deadline <= now.timestamp():
            raise HTTPException(410, "presence_token_expired")
        return identifier


def sse_frame(event, payload, cursor=None):
    if event not in {"ready", "inbox.refresh", "auth_lost", "resync_required", "stream_unavailable"}:
        raise ValueError("invalid_inbox_stream_event")
    expected = {"schema_version", "account_id", "synthetic"}
    if event == "ready":
        expected.add("connection_token")
    elif event == "inbox.refresh":
        expected.add("reload")
    if (not isinstance(payload, dict) or set(payload) != expected
            or payload["schema_version"] != ("inbox-refresh-v1" if event == "inbox.refresh" else "inbox-stream-v1")
            or type(payload["synthetic"]) is not bool or type(payload["account_id"]) is not str):
        raise ValueError("invalid_inbox_stream_payload")
    try:
        if str(UUID(payload["account_id"])) != payload["account_id"]:
            raise ValueError
    except (ValueError, TypeError, AttributeError):
        raise ValueError("invalid_inbox_stream_payload") from None
    if event == "ready" and (type(payload["connection_token"]) is not str or not 1 <= len(payload["connection_token"]) <= CURSOR_LIMIT):
        raise ValueError("invalid_inbox_stream_payload")
    if event == "inbox.refresh" and (type(payload["reload"]) is not list or not payload["reload"]
            or any(type(value) is not str for value in payload["reload"])
            or len(set(payload["reload"])) != len(payload["reload"]) or any(value not in RELOAD_BITS for value in payload["reload"])):
        raise ValueError("invalid_inbox_stream_payload")
    if cursor is not None and (len(cursor) > CURSOR_LIMIT or not cursor.isascii() or "\n" in cursor or "\r" in cursor):
        raise ValueError("invalid_inbox_stream_cursor")
    frame = (f"event: {event}\n" + (f"id: {cursor}\n" if cursor else "")
        + "data: " + _canonical(payload).decode("ascii") + "\n\n").encode("ascii")
    if len(frame) > FRAME_BYTES_LIMIT:
        raise ValueError("inbox_stream_frame_too_large")
    return frame


class PresenceRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    viewing: StrictBool
    typing: Literal["none", "reply", "note"]
    connection_token: str = Field(min_length=1, max_length=CURSOR_LIMIT)
    sequence: StrictInt = Field(ge=1, le=MAX_CLIENT_SEQUENCE)


@dataclass
class PreparedStreams:
    tenant_id: UUID
    account_id: UUID
    synthetic: bool
    shared: dict | None
    personal: dict

    @property
    def rows(self):
        return ([self.shared] if self.shared else []) + list(self.personal.values())


async def prepare_stream(session, tenant_id, account_id, *, synthetic,
        personal_targets=(), include_shared=True):
    """Caller already holds the account and all required IAM locks.

    Stream locks precede any domain subscription/usage locks. No feed budget
    is acquired here; deferred counted guards prevent an uncharged commit. A
    shared-only worker may prepare late after domain usage if it already holds
    the EXCLUSIVE account mutex: all stream mutators are account-first and no
    new account/IAM/global budget lock is acquired by this narrow exception.
    """
    if type(synthetic) is not bool or len(personal_targets) > 1000:
        raise ValueError("invalid_stream_preparation")
    targets = sorted(set(personal_targets), key=lambda item: tuple(map(str, item)))
    identities = [("shared", None, None, None)] if include_shared else []
    for member, user, generation in targets:
        if not isinstance(member, UUID) or not isinstance(user, UUID):
            raise ValueError("invalid_stream_target")
        _integer(generation, 1)
        identities.append(("personal", member, user, generation))
    identifiers = []
    for kind, member, user, generation in identities:
        scope = [rt.streams.c.tenant_id == tenant_id, rt.streams.c.account_id == account_id,
            rt.streams.c.kind == kind]
        if kind == "personal":
            scope += [rt.streams.c.membership_id == member, rt.streams.c.user_id == user,
                rt.streams.c.membership_generation == generation]
        existing = await session.scalar(select(rt.streams.c.id).where(*scope))
        if existing is None:
            existing = uuid4()
            await session.execute(pg_insert(rt.streams).values(id=existing, tenant_id=tenant_id,
                account_id=account_id, kind=kind, membership_id=member, user_id=user,
                membership_generation=generation, synthetic=synthetic).on_conflict_do_nothing())
            existing = await session.scalar(select(rt.streams.c.id).where(*scope))
        identifiers.append(existing)
    rows = [dict(row) for row in (await session.execute(select(rt.streams).where(
        rt.streams.c.tenant_id == tenant_id, rt.streams.c.account_id == account_id,
        rt.streams.c.id.in_(identifiers)).order_by(rt.streams.c.id)
        .with_for_update(key_share=True))).mappings()]
    if len(rows) != len(identities):
        raise HTTPException(503, "inbox_stream_unavailable", headers={"Retry-After": "5"})
    return PreparedStreams(tenant_id, account_id, synthetic,
        next((row for row in rows if row["kind"] == "shared"), None),
        {(row["membership_id"], row["user_id"], row["membership_generation"]): row
            for row in rows if row["kind"] == "personal"})


async def _lock_feed_budget(session, tenant_id):
    await session.execute(pg_insert(rt.budgets).values(tenant_id=tenant_id).on_conflict_do_nothing())
    return dict((await session.execute(select(rt.budgets).where(rt.budgets.c.tenant_id == tenant_id)
        .with_for_update())).mappings().one())


def _unavailable():
    return HTTPException(503, "inbox_stream_unavailable", headers={"Retry-After": "5"})


async def _charge_prepared(session, prepared, budget):
    uncounted = [row for row in prepared.rows if not row["is_counted"]]
    if budget["stream_rows"] + len(uncounted) > STREAMS_PER_WORKSPACE:
        raise _unavailable()
    if uncounted:
        await session.execute(update(rt.streams).where(rt.streams.c.id.in_([row["id"] for row in uncounted]),
            rt.streams.c.tenant_id == prepared.tenant_id).values(is_counted=True, updated_at=func.clock_timestamp()))
        await session.execute(update(rt.budgets).where(rt.budgets.c.tenant_id == prepared.tenant_id)
            .values(stream_rows=rt.budgets.c.stream_rows + len(uncounted), updated_at=func.clock_timestamp()))
        budget["stream_rows"] += len(uncounted)
        for row in uncounted:
            row["is_counted"] = True


async def append_refresh(session, prepared, reload, *, personal_target=None, shared=True):
    """Append after the domain change in the same transaction; never commit.

    Only the prelocked stream is used. The late workspace feed budget is the
    final new mutex, after any domain subscription/usage locks.
    """
    mask = reload_mask(reload)
    stream = prepared.shared if shared else prepared.personal.get(personal_target)
    if stream is None:
        raise ValueError("stream_not_prepared")
    budget = await _lock_feed_budget(session, prepared.tenant_id)
    await _charge_prepared(session, prepared, budget)
    account_rows = await session.scalar(select(func.coalesce(func.sum(rt.streams.c.event_rows), 0))
        .where(rt.streams.c.tenant_id == prepared.tenant_id, rt.streams.c.account_id == prepared.account_id))
    if (account_rows >= EVENTS_PER_ACCOUNT or budget["event_rows"] >= EVENTS_PER_WORKSPACE
            or budget["retained_bytes"] + EVENT_BYTES > RETAINED_BYTES_PER_WORKSPACE
            or stream["next_sequence"] >= 2**63 - 1):
        raise _unavailable()
    updated = dict((await session.execute(update(rt.streams).where(rt.streams.c.id == stream["id"],
        rt.streams.c.tenant_id == prepared.tenant_id).values(next_sequence=rt.streams.c.next_sequence + 1,
        event_rows=rt.streams.c.event_rows + 1, retained_bytes=rt.streams.c.retained_bytes + EVENT_BYTES,
        updated_at=func.clock_timestamp()).returning(rt.streams))).mappings().one())
    stream.update(updated)
    await session.execute(update(rt.budgets).where(rt.budgets.c.tenant_id == prepared.tenant_id)
        .values(event_rows=rt.budgets.c.event_rows + 1, retained_bytes=rt.budgets.c.retained_bytes + EVENT_BYTES,
            updated_at=func.clock_timestamp()))
    now = await session.scalar(select(func.clock_timestamp()))
    return (await session.execute(insert(rt.events).values(id=uuid4(), tenant_id=prepared.tenant_id,
        account_id=prepared.account_id, stream_id=stream["id"], sequence=stream["next_sequence"],
        reload_mask=mask, metadata_bytes=EVENT_BYTES, occurred_at=now, synthetic=prepared.synthetic)
        .returning(rt.events))).mappings().one()


async def append_workspace_policy(session, tenant_id):
    """Financial writers need no account/stream locks after subscription locks."""
    budget = await _lock_feed_budget(session, tenant_id)
    if budget["policy_sequence"] >= 2**63 - 1:
        raise _unavailable()
    return await session.scalar(update(rt.budgets).where(rt.budgets.c.tenant_id == tenant_id)
        .values(policy_sequence=rt.budgets.c.policy_sequence + 1, updated_at=func.clock_timestamp())
        .returning(rt.budgets.c.policy_sequence))


async def _account_synthetic(session, account, settings):
    if account["connector_type"] in {"simulator", TELEGRAM_BOT, EMAIL}:
        return True
    if account["connector_type"] == "web_chat":
        from .web_chat import web_chat_synthetic
        return web_chat_synthetic(settings)
    from .main import synthetic_max_accounts
    return account["id"] in await synthetic_max_accounts(session, [account])


def _session_snapshot(actor):
    return {"user_id": actor.user_id, "session_id": actor.session_id,
        "mfa_generation": actor.identity["mfa_generation"],
        "recovery_generation": actor.identity["recovery_generation"]}


def _member_gate(actor, member, account_id, user):
    if (not member or member["id"] != actor.membership_id or member["user_id"] != actor.user_id
            or member["access_generation"] != actor.membership_generation or member["revoked_at"]):
        raise HTTPException(404, "not_found")
    if not membership_can(member, "inbox:read"):
        raise HTTPException(403, "action_not_allowed")
    if not membership_can(member, "inbox:read", account_id):
        raise HTTPException(404, "not_found")
    if member["role"] == "owner" and not user["mfa_verified"]:
        raise HTTPException(403, "mfa_required")


def _runtime_engine(request):
    return getattr(request.app.state, "inbox_realtime_engine", request.app.state.engine)


async def capture_actor(request, account_id=None, *, conversation_id=None):
    async with asyncio.timeout(2):
        return await _capture_actor(request, account_id, conversation_id=conversation_id)


async def _capture_actor(request, account_id=None, *, conversation_id=None):
    if request.headers.get("authorization") is not None:
        raise HTTPException(403, "cookie_session_required")
    if request.method == "GET":
        require_bootstrap_origin(request)
    user = await stream_cookie_user(request)
    try:
        tenant_id = UUID(request.headers.get("x-workspace-id", ""))
    except ValueError:
        raise HTTPException(400, "workspace_required") from None
    async with AsyncSession(_runtime_engine(request)) as session:
        await set_tenant(session, tenant_id)
        await session.execute(text("SET LOCAL statement_timeout='2s'"))
        member = (await session.execute(select(m.memberships).where(
            m.memberships.c.tenant_id == tenant_id, m.memberships.c.user_id == user["id"]))).mappings().first()
        if not membership_can(member, "inbox:read"):
            raise HTTPException(403, "action_not_allowed")
        if conversation_id is not None:
            filters = [cm.conversations.c.tenant_id == tenant_id, cm.conversations.c.id == conversation_id]
            if not member["all_accounts"]:
                filters.append(cm.conversations.c.account_id.in_(member["account_ids"]))
            account_id = await session.scalar(select(cm.conversations.c.account_id).where(*filters))
            if account_id is None:
                raise HTTPException(404, "not_found")
        actor = StreamActor(tenant_id, account_id, user["id"], user["session_id"], member["id"],
            member["access_generation"], MappingProxyType(dict(user)))
        _member_gate(actor, member, account_id, user)
        return actor


@dataclass
class ReadContext:
    session: AsyncSession
    actor: StreamActor
    account: object
    member: object
    now: datetime
    synthetic: bool
    conversation: object = None


@asynccontextmanager
async def short_scope(request, actor, *, write=False, conversation_id=None, member_ids=()):
    # Includes pool and identity waits; a blocked database closes a stream rather
    # than accumulating one waiting transaction for each open client.
    async with asyncio.timeout(2), AsyncSession(_runtime_engine(request)) as session:
        await set_tenant(session, actor.tenant_id)
        await session.execute(text("SET LOCAL statement_timeout='2s'"))
        user = await stream_cookie_user(request, actor.identity)
        query = select(m.accounts).where(m.accounts.c.tenant_id == actor.tenant_id,
            m.accounts.c.id == actor.account_id)
        account = (await session.execute(query.with_for_update(key_share=True) if write
            else query.with_for_update(read=True))).mappings().first()
        if not account or account["status"] in {"deleting", "deleted"}:
            raise HTTPException(404, "not_found")
        conversation = None
        if conversation_id is not None:
            conversation = (await session.execute(select(cm.conversations).where(
                cm.conversations.c.tenant_id == actor.tenant_id, cm.conversations.c.account_id == actor.account_id,
                cm.conversations.c.id == conversation_id).with_for_update(read=True))).mappings().first()
            if conversation is None:
                raise HTTPException(404, "not_found")
        identifiers = sorted({actor.membership_id, *member_ids}, key=str)
        members = (await session.execute(select(m.memberships).where(m.memberships.c.tenant_id == actor.tenant_id,
            m.memberships.c.id.in_(identifiers)).order_by(m.memberships.c.id)
            .with_for_update(read=True))).mappings().all()
        member = next((row for row in members if row["id"] == actor.membership_id), None)
        _member_gate(actor, member, actor.account_id, user)
        now = await session.scalar(select(func.clock_timestamp()))
        ctx = ReadContext(session, actor, account, member, now,
            await _account_synthetic(session, account, request.app.state.settings), conversation)
        try:
            yield ctx
        except BaseException:
            await session.rollback()
            raise


async def final_gate(request, ctx, *, targets=(), commit=False, deadline=None):
    await ctx.session.execute(text("SET CONSTRAINTS ALL IMMEDIATE"))
    user = await stream_cookie_user(request, ctx.actor.identity)
    snapshots = [_session_snapshot(ctx.actor), *targets]
    sessions = await stream_session_authority(request, snapshots)
    current = sessions.get(ctx.actor.session_id)
    if current is None or current["user_id"] != ctx.actor.user_id:
        raise HTTPException(401, "session_invalid")
    now = await ctx.session.scalar(select(func.clock_timestamp()))
    if user["session_expires_at"] <= now or user["session_idle_expires_at"] <= now:
        raise HTTPException(401, "session_invalid")
    _member_gate(ctx.actor, ctx.member, ctx.actor.account_id, current)
    if deadline is not None and deadline <= now:
        raise HTTPException(410, "presence_connection_closed")
    ctx.now = now
    if commit:
        await ctx.session.commit()
    return sessions


class ProcessBudget:
    def __init__(self):
        self.key = uuid4().hex
        self.leases = set()
        self.lock = asyncio.Lock()

    async def acquire(self):
        async with self.lock:
            if len(self.leases) >= CONNECTIONS_PER_PROCESS:
                raise HTTPException(429, "inbox_stream_limit", headers={"Retry-After": "5"})
            identifier = uuid4()
            self.leases.add(identifier)
            return identifier

    async def release(self, identifier):
        async with self.lock:
            self.leases.discard(identifier)


PROCESS_BUDGET = ProcessBudget()


@dataclass
class OpenStream:
    actor: StreamActor
    connection_id: UUID
    position: StreamPosition
    hard_expires_at: datetime
    synthetic: bool
    codec: CursorCodec
    ready: bytes


def _stream_pair(prepared, actor):
    return prepared.shared, prepared.personal[(actor.membership_id, actor.user_id, actor.membership_generation)]


def _validate_position(position, shared, personal, policy):
    if position.shared_id != shared["id"] or position.personal_id != personal["id"]:
        raise HTTPException(410, "cursor_expired")
    if (position.shared_sequence > shared["next_sequence"] or position.personal_sequence > personal["next_sequence"]
            or position.policy_sequence > policy):
        raise HTTPException(422, "invalid_inbox_cursor")
    if (position.shared_sequence < shared["retained_floor"]
            or position.personal_sequence < personal["retained_floor"]):
        raise HTTPException(410, "cursor_expired")


async def open_stream(request, actor, cursor):
    codec = CursorCodec.from_settings(request.app.state.settings)
    identifier = await PROCESS_BUDGET.acquire()
    try:
        async with short_scope(request, actor, write=True) as ctx:
            prepared = await prepare_stream(ctx.session, actor.tenant_id, actor.account_id, synthetic=ctx.synthetic,
                personal_targets=[(actor.membership_id, actor.user_id, actor.membership_generation)])
            budget = await _lock_feed_budget(ctx.session, actor.tenant_id)
            await _charge_prepared(ctx.session, prepared, budget)
            shared, personal = _stream_pair(prepared, actor)
            now = await ctx.session.scalar(select(func.clock_timestamp()))
            position = codec.decode(cursor, actor, now) if cursor else StreamPosition(
                shared["id"], personal["id"], shared["next_sequence"], personal["next_sequence"], budget["policy_sequence"])
            _validate_position(position, shared, personal, budget["policy_sequence"])
            active = rt.connections.c.closed_at.is_(None), rt.connections.c.expires_at > now, rt.connections.c.hard_expires_at > now
            rows = (await ctx.session.execute(select(rt.connections.c.session_id, rt.connections.c.membership_id,
                rt.connections.c.membership_generation).where(rt.connections.c.tenant_id == actor.tenant_id, *active)
                .limit(CONNECTIONS_PER_WORKSPACE + 1))).all()
            if (len(rows) >= CONNECTIONS_PER_WORKSPACE
                    or sum(row.session_id == actor.session_id for row in rows) >= CONNECTIONS_PER_SESSION
                    or sum(row.membership_id == actor.membership_id and row.membership_generation == actor.membership_generation
                        for row in rows) >= CONNECTIONS_PER_MEMBER):
                raise HTTPException(429, "inbox_stream_limit", headers={"Retry-After": "5"})
            if budget["connection_rows"] >= RETAINED_CONNECTIONS_PER_WORKSPACE:
                raise _unavailable()
            hard = now + timedelta(seconds=CONNECTION_SECONDS)
            await ctx.session.execute(insert(rt.connections).values(id=identifier, tenant_id=actor.tenant_id,
                account_id=actor.account_id, shared_stream_id=shared["id"], personal_stream_id=personal["id"],
                membership_id=actor.membership_id, user_id=actor.user_id, membership_generation=actor.membership_generation,
                session_id=actor.session_id, mfa_generation=actor.identity["mfa_generation"],
                recovery_generation=actor.identity["recovery_generation"], process_key=PROCESS_BUDGET.key,
                expires_at=now + timedelta(seconds=LEASE_SECONDS), hard_expires_at=hard, synthetic=ctx.synthetic,
                created_at=now, updated_at=now))
            await ctx.session.execute(update(rt.budgets).where(rt.budgets.c.tenant_id == actor.tenant_id)
                .values(connection_rows=rt.budgets.c.connection_rows + 1, updated_at=func.clock_timestamp()))
            await final_gate(request, ctx, commit=True, deadline=now + timedelta(seconds=LEASE_SECONDS))
            ready = sse_frame("ready", {"schema_version": "inbox-stream-v1", "account_id": str(actor.account_id),
                "synthetic": ctx.synthetic, "connection_token": codec.connection_token(actor, identifier, hard)},
                codec.encode(actor, position, ctx.now))
            return OpenStream(actor, identifier, position, hard, ctx.synthetic, codec, ready)
    except BaseException:
        await PROCESS_BUDGET.release(identifier)
        raise


async def stream_batch(request, opened, *, expiry_refresh=False):
    actor = opened.actor
    async with short_scope(request, actor) as ctx:
        # Existing IDs only: reading a stream does not implicitly create a new
        # target generation or silently jump to a replacement personal cursor.
        streams = {row["id"]: row for row in (await ctx.session.execute(select(rt.streams).where(
            rt.streams.c.tenant_id == actor.tenant_id, rt.streams.c.account_id == actor.account_id,
            rt.streams.c.id.in_([opened.position.shared_id, opened.position.personal_id]))
            .order_by(rt.streams.c.id).with_for_update(read=True))).mappings()}
        if len(streams) != 2:
            raise HTTPException(410, "cursor_expired")
        shared, personal = streams[opened.position.shared_id], streams[opened.position.personal_id]
        if (shared["kind"] != "shared" or personal["kind"] != "personal"
                or (personal["membership_id"], personal["user_id"], personal["membership_generation"])
                    != (actor.membership_id, actor.user_id, actor.membership_generation)):
            raise HTTPException(422, "invalid_inbox_cursor")
        policy = await ctx.session.scalar(select(rt.budgets.c.policy_sequence).where(rt.budgets.c.tenant_id == actor.tenant_id))
        if policy is None:
            raise HTTPException(503, "inbox_stream_unavailable")
        _validate_position(opened.position, shared, personal, policy)
        rows = (await ctx.session.execute(select(rt.events).where(rt.events.c.tenant_id == actor.tenant_id,
            rt.events.c.account_id == actor.account_id,
            or_(and_(rt.events.c.stream_id == shared["id"], rt.events.c.sequence > opened.position.shared_sequence),
                and_(rt.events.c.stream_id == personal["id"], rt.events.c.sequence > opened.position.personal_sequence)))
            .order_by(rt.events.c.sequence, rt.events.c.stream_id).limit(PAGE_LIMIT))).mappings().all()
        positions = {shared["id"]: opened.position.shared_sequence, personal["id"]: opened.position.personal_sequence}
        mask = reload_mask(ALL_RELOAD) if expiry_refresh else 0
        if policy != opened.position.policy_sequence:
            mask |= reload_mask(("list", "thread", "attention"))
        for row in rows:
            if row["sequence"] != positions[row["stream_id"]] + 1:
                raise HTTPException(410, "cursor_expired")
            positions[row["stream_id"]] = row["sequence"]
            mask |= row["reload_mask"]
        now = await ctx.session.scalar(select(func.clock_timestamp()))
        lease = (await ctx.session.execute(select(rt.connections).where(rt.connections.c.tenant_id == actor.tenant_id,
            rt.connections.c.account_id == actor.account_id, rt.connections.c.id == opened.connection_id)
            .with_for_update(key_share=True))).mappings().first()
        if not lease or lease["closed_at"] or min(lease["expires_at"], lease["hard_expires_at"]) <= now:
            raise HTTPException(410, "presence_connection_closed")
        renewed = min(now + timedelta(seconds=LEASE_SECONDS), lease["hard_expires_at"])
        await ctx.session.execute(update(rt.connections).where(rt.connections.c.id == opened.connection_id,
            rt.connections.c.tenant_id == actor.tenant_id).values(expires_at=renewed,
            version=rt.connections.c.version + 1, updated_at=now))
        await final_gate(request, ctx, commit=True, deadline=renewed)
        position = StreamPosition(shared["id"], personal["id"], positions[shared["id"]], positions[personal["id"]], policy)
        frame = sse_frame("inbox.refresh", {"schema_version": "inbox-refresh-v1", "account_id": str(actor.account_id),
            "reload": reload_flags(mask), "synthetic": ctx.synthetic}, opened.codec.encode(actor, position, ctx.now)) if mask else None
        opened.position, opened.synthetic = position, ctx.synthetic
        return frame


async def close_stream(request, opened):
    try:
        async with asyncio.timeout(2), AsyncSession(_runtime_engine(request)) as session:
            actor = opened.actor
            await set_tenant(session, actor.tenant_id)
            await session.execute(text("SET LOCAL statement_timeout='2s'"))
            await session.execute(select(m.accounts.c.id).where(m.accounts.c.tenant_id == actor.tenant_id,
                m.accounts.c.id == actor.account_id).with_for_update(key_share=True))
            await session.execute(update(rt.connections).where(rt.connections.c.tenant_id == actor.tenant_id,
                rt.connections.c.account_id == actor.account_id, rt.connections.c.id == opened.connection_id,
                rt.connections.c.closed_at.is_(None)).values(closed_at=func.clock_timestamp(),
                    version=rt.connections.c.version + 1, updated_at=func.clock_timestamp()))
            await session.commit()
    except Exception:
        # TTL provides bounded recovery when the exact owned lease cannot close.
        pass
    finally:
        await PROCESS_BUDGET.release(opened.connection_id)


class InboxStreamResponse(Response):
    media_type = "text/event-stream"

    def __init__(self, request, opened):
        super().__init__(headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"})
        self.raw_headers = [(name, value) for name, value in self.raw_headers if name != b"content-length"]
        self.request, self.opened = request, opened

    async def __call__(self, scope, receive, send):
        async def write(message):
            await asyncio.wait_for(send(message), WRITE_SECONDS)

        async def body(value):
            await write({"type": "http.response.body", "body": value, "more_body": True})

        async def produce():
            await write({"type": "http.response.start", "status": 200, "headers": self.raw_headers})
            await body(self.opened.ready)
            clock = asyncio.get_running_loop().time
            last_ping = last_expiry = clock()
            while True:
                await asyncio.sleep(POLL_SECONDS)
                now = clock()
                frame = await stream_batch(self.request, self.opened,
                    expiry_refresh=now - last_expiry >= EXPIRY_REFRESH_SECONDS)
                if frame:
                    await body(frame)
                if now - last_expiry >= EXPIRY_REFRESH_SECONDS:
                    last_expiry = now
                if now - last_ping >= PING_SECONDS:
                    await body(b": keepalive\n\n")
                    last_ping = now

        async def disconnected():
            while (await receive())["type"] != "http.disconnect":
                pass

        producer, listener = asyncio.create_task(produce()), asyncio.create_task(disconnected())
        try:
            done, _ = await asyncio.wait((producer, listener), return_when=asyncio.FIRST_COMPLETED)
            if producer in done:
                try:
                    producer.result()
                except HTTPException as error:
                    event = "auth_lost" if error.status_code in {401, 403, 404} else (
                        "resync_required" if error.status_code in {410, 422} else "stream_unavailable")
                    await body(sse_frame(event, {"schema_version": "inbox-stream-v1",
                        "account_id": str(self.opened.actor.account_id), "synthetic": self.opened.synthetic}))
                except (TimeoutError, OSError):
                    # A blocked/partial socket has no safely reusable buffer.
                    pass
                except Exception:
                    await body(sse_frame("stream_unavailable", {"schema_version": "inbox-stream-v1",
                        "account_id": str(self.opened.actor.account_id), "synthetic": self.opened.synthetic}))
        except (TimeoutError, OSError, RuntimeError):
            # A closed socket cannot receive an additional control frame.
            pass
        finally:
            producer.cancel()
            listener.cancel()
            await asyncio.gather(producer, listener, return_exceptions=True)
            await close_stream(self.request, self.opened)
            try:
                await write({"type": "http.response.body", "body": b"", "more_body": False})
            except (TimeoutError, OSError, RuntimeError):
                pass


async def _reply_policy(session, tenant_id, account, conversation, settings):
    """Read policy without materializing expiry or changing billing reservations."""
    from . import billing_models as bm
    subscription = (await session.execute(select(bm.subscriptions).where(bm.subscriptions.c.tenant_id == tenant_id)
        .with_for_update(read=True))).mappings().first()
    if not subscription:
        return None
    period = (await session.execute(select(bm.periods).where(bm.periods.c.tenant_id == tenant_id,
        bm.periods.c.id == subscription["current_period_id"]).with_for_update(read=True))).mappings().first()
    if not period:
        return None
    from .billing_entitlements import dispatch_error, financial_period_error
    now = await session.scalar(select(func.clock_timestamp()))
    if await dispatch_error(session, subscription, period, account["id"], now):
        return None
    if await financial_period_error(session, tenant_id, period["id"]):
        return None
    ready = account["status"] == "connected"
    if account["connector_type"] == "simulator":
        ready = ready and conversation["destination_kind"] == "chat"
    elif account["connector_type"] == "web_chat":
        from .web_chat import web_chat_target_available
        ready = await web_chat_target_available(session, account, conversation["destination_kind"], conversation["destination_id"])
    elif account["connector_type"] == TELEGRAM_BOT:
        ready = telegram_reply_ready(account["status"], conversation, settings)
    elif account["connector_type"] == EMAIL:
        ready = email_reply_ready(account["status"], conversation, settings)
    elif account["connector_type"] == "max_bot_api":
        from .max_connections import connection_ready
        from messenger_connector_max.text_transport import ChatDestination, UserDestination
        from messenger_connector_max.provider_payload import MaxContractError
        try:
            destination_type = UserDestination if conversation["destination_kind"] == "user" else ChatDestination
            destination_type(conversation["destination_id"])
        except MaxContractError:
            ready = False
        else:
            ready = await connection_ready(session, account, allow_synthetic=True) is not None
    else:
        ready = False
    return (subscription, period) if ready else None


def _typing_allowed(member, user, conversation, account_id, policy, now, typing):
    if typing == "none":
        return True
    if member["role"] == "owner" and not user["mfa_verified"]:
        return False
    if typing == "note":
        return membership_can(member, "inbox:write", account_id)
    if not policy or not membership_can(member, "messages:send", account_id):
        return False
    from .billing_entitlements import subscription_error
    from .inbox import send_policy_error
    if subscription_error(*policy, now):
        return False
    return send_policy_error(conversation, actor_origin="operator", membership_id=member["id"], role=member["role"]) is None


def _presence_receipt(row):
    return {"conversation_id": str(row["conversation_id"]), "sequence": row["heartbeat_sequence"],
        "view_expires_at": row["view_expires_at"].isoformat(),
        "typing_expires_at": row["typing_expires_at"].isoformat() if row["typing_expires_at"] else None}


async def heartbeat_presence(request, actor, conversation_id, body):
    if not body.viewing and body.typing != "none":
        raise HTTPException(422, "invalid_presence_state")
    codec = CursorCodec.from_settings(request.app.state.settings)
    async with short_scope(request, actor, write=True, conversation_id=conversation_id) as ctx:
        identifier = codec.decode_connection(body.connection_token, actor, ctx.now)
        prepared = await prepare_stream(ctx.session, actor.tenant_id, actor.account_id, synthetic=ctx.synthetic)
        policy = await _reply_policy(ctx.session, actor.tenant_id, ctx.account, ctx.conversation, request.app.state.settings) if body.typing == "reply" else None
        connection = (await ctx.session.execute(select(rt.connections).where(rt.connections.c.tenant_id == actor.tenant_id,
            rt.connections.c.account_id == actor.account_id, rt.connections.c.id == identifier)
            .with_for_update(key_share=True))).mappings().first()
        now = await ctx.session.scalar(select(func.clock_timestamp()))
        if (not connection or connection["closed_at"] or min(connection["expires_at"], connection["hard_expires_at"]) <= now
                or (connection["membership_id"], connection["user_id"], connection["session_id"], connection["membership_generation"],
                    connection["mfa_generation"], connection["recovery_generation"])
                != (actor.membership_id, actor.user_id, actor.session_id, actor.membership_generation,
                    actor.identity["mfa_generation"], actor.identity["recovery_generation"])):
            raise HTTPException(410, "presence_connection_closed")
        existing = (await ctx.session.execute(select(rt.presence).where(rt.presence.c.tenant_id == actor.tenant_id,
            rt.presence.c.account_id == actor.account_id, rt.presence.c.connection_id == identifier)
            .with_for_update(key_share=True))).mappings().first()
        if existing and body.sequence <= existing["heartbeat_sequence"]:
            await final_gate(request, ctx, deadline=min(connection["expires_at"], connection["hard_expires_at"]))
            return _presence_receipt(existing)
        stopping = bool(existing and ((existing["viewing"] and not body.viewing)
            or (existing["typing"] != "none" and body.typing == "none")))
        if existing and not stopping and existing["updated_at"] + timedelta(seconds=HEARTBEAT_SECONDS) > now:
            raise HTTPException(429, "presence_rate_limited", headers={"Retry-After": "5"})
        if not _typing_allowed(ctx.member, actor.identity, ctx.conversation, actor.account_id, policy, now, body.typing):
            raise HTTPException(409, "typing_not_allowed")
        budget = await _lock_feed_budget(ctx.session, actor.tenant_id)
        await _charge_prepared(ctx.session, prepared, budget)
        if not existing and budget["presence_rows"] >= RETAINED_PRESENCE_PER_WORKSPACE:
            raise _unavailable()
        values = {"conversation_id": conversation_id, "viewing": body.viewing, "typing": body.typing,
            "heartbeat_sequence": body.sequence, "view_expires_at": min(now + timedelta(seconds=VIEW_SECONDS), connection["hard_expires_at"])
                if body.viewing else now, "typing_expires_at": min(now + timedelta(seconds=TYPING_SECONDS), connection["hard_expires_at"])
                if body.typing != "none" else None, "updated_at": now}
        if existing:
            row = (await ctx.session.execute(update(rt.presence).where(rt.presence.c.id == existing["id"],
                rt.presence.c.tenant_id == actor.tenant_id).values(**values).returning(rt.presence))).mappings().one()
        else:
            row = (await ctx.session.execute(insert(rt.presence).values(id=uuid4(), tenant_id=actor.tenant_id,
                account_id=actor.account_id, connection_id=identifier, membership_id=actor.membership_id,
                user_id=actor.user_id, membership_generation=actor.membership_generation, session_id=actor.session_id,
                synthetic=ctx.synthetic, **values).returning(rt.presence))).mappings().one()
            await ctx.session.execute(update(rt.budgets).where(rt.budgets.c.tenant_id == actor.tenant_id)
                .values(presence_rows=rt.budgets.c.presence_rows + 1, updated_at=now))
        # Heartbeat extends a hint, not the cookie idle timer or connection hard
        # deadline. Observers need the new expiry through an authorized GET.
        if body.viewing or existing and (existing["viewing"] or existing["typing"] != "none"):
            await append_refresh(ctx.session, prepared, ("presence",))
        await final_gate(request, ctx, deadline=min(connection["expires_at"], connection["hard_expires_at"]))
        if not _typing_allowed(ctx.member, actor.identity, ctx.conversation, actor.account_id, policy, ctx.now, body.typing):
            raise HTTPException(409, "typing_not_allowed")
        await ctx.session.commit()
        return _presence_receipt(row)


async def list_presence(request, actor, conversation_id):
    # Initial scoped candidate IDs are not locked before the account. The final
    # short scope takes every candidate IAM lock in global UUID order.
    async with AsyncSession(_runtime_engine(request)) as locator:
        await set_tenant(locator, actor.tenant_id)
        await locator.execute(text("SET LOCAL statement_timeout='2s'"))
        now = await locator.scalar(select(func.clock_timestamp()))
        candidates = (await locator.execute(select(rt.presence.c.membership_id).join(rt.connections,
            and_(rt.connections.c.tenant_id == rt.presence.c.tenant_id, rt.connections.c.account_id == rt.presence.c.account_id,
                rt.connections.c.id == rt.presence.c.connection_id)).join(m.memberships,
            and_(m.memberships.c.tenant_id == rt.presence.c.tenant_id, m.memberships.c.id == rt.presence.c.membership_id,
                m.memberships.c.user_id == rt.presence.c.user_id, m.memberships.c.access_generation == rt.presence.c.membership_generation))
            .where(rt.presence.c.tenant_id == actor.tenant_id, rt.presence.c.account_id == actor.account_id,
                rt.presence.c.conversation_id == conversation_id, rt.presence.c.membership_id != actor.membership_id,
                rt.presence.c.viewing.is_(True), rt.presence.c.view_expires_at > now,
                rt.connections.c.closed_at.is_(None), rt.connections.c.expires_at > now, rt.connections.c.hard_expires_at > now,
                m.memberships.c.revoked_at.is_(None), m.memberships.c.role.in_(("owner", "admin", "supervisor", "operator")),
                or_(m.memberships.c.all_accounts.is_(True), m.memberships.c.account_ids.contains([actor.account_id])))
            .order_by(rt.presence.c.membership_id).limit(999))).scalars().all()
    async with short_scope(request, actor, conversation_id=conversation_id, member_ids=candidates) as ctx:
        members = {row["id"]: row for row in (await ctx.session.execute(select(m.memberships).where(
            m.memberships.c.tenant_id == actor.tenant_id, m.memberships.c.id.in_(candidates)))).mappings()}
        now = await ctx.session.scalar(select(func.clock_timestamp()))
        rows = (await ctx.session.execute(select(rt.presence, rt.connections.c.mfa_generation,
            rt.connections.c.recovery_generation, rt.connections.c.expires_at.label("connection_expires_at"),
            rt.connections.c.hard_expires_at.label("connection_hard_expires_at")).join(rt.connections,
            and_(rt.connections.c.tenant_id == rt.presence.c.tenant_id, rt.connections.c.account_id == rt.presence.c.account_id,
                rt.connections.c.id == rt.presence.c.connection_id)).where(rt.presence.c.tenant_id == actor.tenant_id,
                rt.presence.c.account_id == actor.account_id, rt.presence.c.conversation_id == conversation_id,
                rt.presence.c.membership_id.in_(candidates), rt.presence.c.viewing.is_(True), rt.presence.c.view_expires_at > now,
                rt.connections.c.closed_at.is_(None), rt.connections.c.expires_at > now, rt.connections.c.hard_expires_at > now)
            .order_by(rt.presence.c.membership_id, rt.presence.c.id).limit(999))).mappings().all()
        policy = await _reply_policy(ctx.session, actor.tenant_id, ctx.account, ctx.conversation, request.app.state.settings) if any(row["typing"] == "reply" for row in rows) else None
        sessions = await final_gate(request, ctx, targets=[{key: row[key] for key in (
            "user_id", "session_id", "mfa_generation", "recovery_generation")} for row in rows])
        items = {}
        for row in rows:
            member, user = members.get(row["membership_id"]), sessions.get(row["session_id"])
            if (not user or user["user_id"] != row["user_id"] or not member
                    or any(row[key] != user[key] for key in ("mfa_generation", "recovery_generation"))
                    or member["access_generation"] != row["membership_generation"]
                    or not membership_can(member, "inbox:read", actor.account_id)
                    or member["role"] == "owner" and not user["mfa_verified"]
                    or row["view_expires_at"] <= ctx.now
                    or min(row["connection_expires_at"], row["connection_hard_expires_at"]) <= ctx.now):
                continue
            typing = row["typing"] if row["typing_expires_at"] and row["typing_expires_at"] > ctx.now and (
                _typing_allowed(member, user, ctx.conversation, actor.account_id, policy, ctx.now, row["typing"])) else "none"
            previous = items.get(row["membership_id"])
            if previous is None or row["view_expires_at"] > previous["view_expires_at"]:
                items[row["membership_id"]] = {"membership_id": row["membership_id"], "viewing": True,
                    "typing": typing, "view_expires_at": row["view_expires_at"],
                    "typing_expires_at": row["typing_expires_at"] if typing != "none" else None}
            elif typing != "none" and (previous["typing_expires_at"] is None or row["typing_expires_at"] > previous["typing_expires_at"]):
                previous.update(typing=typing, typing_expires_at=row["typing_expires_at"])
        ordered = [items[key] for key in sorted(items, key=str)]
        view = [{**item, "membership_id": str(item["membership_id"]), "view_expires_at": item["view_expires_at"].isoformat(),
            "typing_expires_at": item["typing_expires_at"].isoformat() if item["typing_expires_at"] else None} for item in ordered[:20]]
        return {"conversation_id": str(conversation_id), "server_time": ctx.now.isoformat(), "items": view, "has_more": len(ordered) > 20}


def router():
    routes = APIRouter(tags=["Inbox realtime"])

    @routes.get("/v1/accounts/{account_id}/inbox-stream", status_code=200, response_class=InboxStreamResponse,
        description="Cookie-only scoped metadata stream. X-Workspace-ID and X-MP-Bootstrap: 1 are required. "
            "Wait for ready, then read private content through its authorized GET. "
            "A retained cursor below the floor requires a fresh bootstrap.",
        responses={410: {"description": "Cursor expired or below the retained floor; discard it and reconnect."},
            429: {"description": "Bounded stream connection capacity exceeded."},
            503: {"description": "Stream unavailable; retry within the supplied Retry-After."}})
    async def stream(account_id: UUID, request: Request, cursor: str | None = Query(default=None, max_length=CURSOR_LIMIT)):
        try:
            actor = await capture_actor(request, account_id)
            opened = await open_stream(request, actor, cursor)
        except TimeoutError:
            raise HTTPException(503, "inbox_stream_unavailable", headers={"Retry-After": "5"}) from None
        return InboxStreamResponse(request, opened)

    @routes.post("/v1/conversations/{conversation_id}/presence")
    async def presence(conversation_id: UUID, body: PresenceRequest, request: Request):
        try:
            actor = await capture_actor(request, conversation_id=conversation_id)
            return await heartbeat_presence(request, actor, conversation_id, body)
        except TimeoutError:
            raise HTTPException(503, "inbox_stream_unavailable", headers={"Retry-After": "5"}) from None

    @routes.get("/v1/conversations/{conversation_id}/presence")
    async def colleagues(conversation_id: UUID, request: Request):
        try:
            actor = await capture_actor(request, conversation_id=conversation_id)
            async with asyncio.timeout(2):
                return await list_presence(request, actor, conversation_id)
        except TimeoutError:
            raise HTTPException(503, "inbox_stream_unavailable", headers={"Retry-After": "5"}) from None

    return routes
