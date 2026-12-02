"""Cookie authority, immutable command receipts and logical Inbox occupancy.

One account mutex serializes all private commands for that account. Workspace
subscription/usage locks serialize the shared storage budget across accounts.
No request payload is copied into the command or customer event journals.
"""
import hashlib
import json
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from datetime import timedelta
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends, HTTPException, Request
from sqlalchemy import func, insert, select, text, update
from sqlalchemy.exc import DBAPIError

from . import conversation_models as cm, inbox_collaboration_models as ic, models as m
from .billing_entitlements import lock_subscription
from .inbox import read_deadlines
from .permissions import ROLE_ACTIONS, membership_can


RESOURCE_LIMITS = {"notes": 100_000, "revisions": 500_000, "mentions": 1_000_000,
    "markers": 200_000, "changes": 1_000_000}
RESOURCE_COUNTERS = frozenset({*RESOURCE_LIMITS, "labels", "saved_replies"})


def canonical_metadata(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")


def require_cookie(auth):
    if auth.key_id is not None or auth.user_id is None or auth.session_id is None:
        raise HTTPException(403, "cookie_session_required")


async def manager_can_send(session, tenant_id, account_id, manager_id, generation, *, lock):
    query = select(m.memberships).where(m.memberships.c.tenant_id == tenant_id, m.memberships.c.id == manager_id,
                                       m.memberships.c.access_generation == generation)
    if lock:
        query = query.with_for_update(read=True)
    member = (await session.execute(query)).mappings().first()
    return membership_can(member, "inbox:manage", account_id) and membership_can(member, "messages:send", account_id)


def command_scope(action):
    if action.startswith("saved_reply_"):
        return "saved_reply"
    if action.startswith("label_"):
        return "label"
    if action == "labels_set":
        return "conversation_labels"
    if action.startswith("note_"):
        return "note"
    raise ValueError("unknown_inbox_command")


def request_fingerprint(ctx, action, body):
    payload = body.model_dump(mode="json") if hasattr(body, "model_dump") else body
    value = {"action": action, "tenant_id": str(ctx.tenant_id), "account_id": str(ctx.account_id),
        "conversation_id": str(ctx.conversation["id"]) if ctx.conversation else None,
        "object_id": str(ctx.object["id"]) if ctx.object else None,
        "actor_user_id": str(ctx.auth.user_id), "actor_membership_id": str(ctx.member["id"]),
        "actor_membership_generation": ctx.member["access_generation"],
        "body": payload}
    # The original session is evidence; a new session for the same membership
    # must be able to recover a committed command with a lost HTTP response.
    return hashlib.sha256(canonical_metadata(value)).hexdigest()


@dataclass
class MutationContext:
    auth: object
    request: Request
    tenant_id: UUID
    account_id: UUID
    account: object
    conversation: object | None
    object: object | None
    member: object
    targets: dict
    now: object
    synthetic: bool
    accounts: dict = field(default_factory=dict)
    key: object = None
    subscription: object = None
    period: object = None
    usage: object = None
    added_content_bytes: int = 0
    prepared: dict = field(default_factory=dict)
    realtime: object = None
    realtime_reload: tuple = ()
    realtime_personal_target: tuple | None = None

    @property
    def session(self):
        return self.auth.session


@asynccontextmanager
async def mutation_context(auth, request, account_id, *, conversation_id=None,
        object_table=None, object_id=None, action="inbox:write", target_ids=(), other_account_ids=()):
    require_cookie(auth)
    account_ids = {account_id, *other_account_ids}
    for identifier in account_ids:
        auth.require(action, identifier)
    rows = (await auth.session.execute(select(m.accounts).where(
        m.accounts.c.tenant_id == auth.tenant_id, m.accounts.c.id.in_(account_ids))
        .order_by(m.accounts.c.id).with_for_update(key_share=True))).mappings().all()
    accounts = {row["id"]: row for row in rows if row["status"] not in ("deleting", "deleted")}
    if accounts.keys() != account_ids:
        raise HTTPException(404, "not_found")
    account = accounts[account_id]
    conversation = None
    if conversation_id is not None:
        conversation = (await auth.session.execute(select(cm.conversations).where(
            cm.conversations.c.tenant_id == auth.tenant_id, cm.conversations.c.account_id == account_id,
            cm.conversations.c.id == conversation_id).with_for_update(key_share=True))).mappings().first()
        if conversation is None:
            raise HTTPException(404, "not_found")
    obj = None
    if object_table is not None:
        if object_id is None:
            raise ValueError("inbox_object_id_required")
        query = select(object_table).where(object_table.c.tenant_id == auth.tenant_id,
            object_table.c.account_id == account_id, object_table.c.id == object_id)
        if conversation is not None and "conversation_id" in object_table.c:
            query = query.where(object_table.c.conversation_id == conversation_id)
        # Immutable mention/journal rows have SELECT+INSERT only. PostgreSQL
        # requires UPDATE privilege even for SELECT FOR SHARE; the account mutex
        # and immutable guard make a plain read sufficient for these snapshots.
        if object_table not in ic.IMMUTABLE_TENANT_TABLES:
            query = query.with_for_update(key_share=True)
        obj = (await auth.session.execute(query)).mappings().first()
        if obj is None:
            raise HTTPException(404, "not_found")
    member_ids = sorted({auth.membership_id, *target_ids} - {None}, key=str)
    members = (await auth.session.execute(select(m.memberships).where(
        m.memberships.c.tenant_id == auth.tenant_id, m.memberships.c.id.in_(member_ids))
        .order_by(m.memberships.c.id).with_for_update(read=True))).mappings().all()
    targets = {row["id"]: row for row in members}
    member = targets.get(auth.membership_id)
    if (member is None or member["user_id"] != auth.user_id or member["revoked_at"]
            or member["access_generation"] != getattr(auth, "membership_generation", 1)):
        raise HTTPException(404, "not_found")
    if not membership_can(member, action):
        raise HTTPException(403, "action_not_allowed")
    if any(not membership_can(member, action, identifier) for identifier in account_ids):
        raise HTTPException(404, "not_found")
    auth.role = member["role"]
    auth.actions = list(set(auth.actions) & ROLE_ACTIONS.get(member["role"], set()))
    if not member["all_accounts"]:
        auth.account_ids = list(set(auth.account_ids) & set(member["account_ids"]))
    await read_deadlines(auth, request, None, member)
    now = await auth.session.scalar(select(func.clock_timestamp()))
    if conversation is not None:
        synthetic = conversation["synthetic"]
    elif account["connector_type"] == "simulator":
        synthetic = True
    elif account["connector_type"] == "web_chat":
        from .web_chat import web_chat_synthetic
        synthetic = web_chat_synthetic(request.app.state.settings)
    else:
        from .main import synthetic_max_accounts
        synthetic = account_id in await synthetic_max_accounts(auth.session, [account])
    ctx = MutationContext(auth, request, auth.tenant_id, account_id, account, conversation, obj,
        member, targets, now, synthetic, accounts=accounts)
    try:
        yield ctx
    except BaseException:
        await auth.session.rollback()
        raise


async def prepare_change(ctx, action, idempotency_key, body, *, manager=False):
    if (type(idempotency_key) is not str or not 1 <= len(idempotency_key) <= 128
            or not idempotency_key.isascii() or any(ord(ch) < 33 or ord(ch) > 126 for ch in idempotency_key)):
        raise HTTPException(422, "invalid_idempotency_key")
    scope = command_scope(action)
    digest = request_fingerprint(ctx, action, body)
    ctx.prepared = {"scope": scope, "hash": digest, "key": idempotency_key, "action": action}
    prior = (await ctx.session.execute(select(ic.changes).where(
        ic.changes.c.tenant_id == ctx.tenant_id, ic.changes.c.account_id == ctx.account_id,
        ic.changes.c.command_scope == scope, ic.changes.c.idempotency_key == idempotency_key))).mappings().first()
    await read_deadlines(ctx.auth, ctx.request, None, ctx.member)
    ctx.now = await ctx.session.scalar(select(func.clock_timestamp()))
    if prior is not None:
        if (prior["action"] != action or prior["request_hash"] != digest
                or prior["actor_user_id"] != ctx.auth.user_id
                or prior["actor_membership_id"] != ctx.member["id"]):
            raise HTTPException(409, "idempotency_conflict")
        if prior["idempotency_expires_at"] <= ctx.now:
            raise HTTPException(409, "idempotency_expired")
        # Metadata receipt remains stable after redaction, expiry and a new role
        # policy; it cannot resurrect the original private text.
        return prior["response_snapshot"]
    if manager and not membership_can(ctx.member, "inbox:manage", ctx.account_id):
        raise HTTPException(403, "action_not_allowed")
    await prepare_private_refresh(ctx, ("list", "thread", "notes", "catalog", "mentions", "attention"))
    return None


async def prepare_private_refresh(ctx, reload, *, personal=False):
    """Prepare stream mutexes before any workspace subscription/usage locks."""
    from .inbox_realtime import prepare_stream
    target = (ctx.member["id"], ctx.auth.user_id, ctx.member["access_generation"]) if personal else None
    ctx.realtime = await prepare_stream(ctx.session, ctx.tenant_id, ctx.account_id,
        synthetic=ctx.synthetic, personal_targets=(target,) if target else (), include_shared=not personal)
    ctx.realtime_reload = tuple(reload)
    ctx.realtime_personal_target = target


async def _storage_rpc(ctx, statement, parameters):
    try:
        return (await ctx.session.execute(text(statement), parameters)).mappings().one()
    except DBAPIError as error:
        # asyncpg exposes the server's primary message on its original cause.
        # Never interpret arbitrary exception text or return database details.
        message = getattr(getattr(error.orig, "__cause__", None), "message", None)
        if getattr(error.orig, "sqlstate", None) == "23514":
            if message == "inbox_storage_limit":
                raise HTTPException(409, "inbox_storage_limit") from None
            if message == "inbox_resource_limit":
                raise HTTPException(429, "inbox_resource_limit") from None
        raise


async def prepare_resources(ctx):
    """Lock sealed meters before source hooks, after domain/IAM and stream locks."""
    if ctx.usage is None:
        if ctx.subscription is None:
            ctx.subscription, ctx.period, _ = await lock_subscription(ctx.session, ctx.tenant_id)
        ctx.usage = await _storage_rpc(ctx,
            "SELECT * FROM public.inbox_storage_prepare(:tenant_id)", {"tenant_id": ctx.tenant_id})
    await read_deadlines(ctx.auth, ctx.request, None, ctx.member)
    ctx.now = await ctx.session.scalar(select(func.clock_timestamp()))


async def reserve_resources(ctx, bytes_delta, counters, *, receipt_id=None):
    if (type(bytes_delta) is not int or bytes_delta < 0 or not set(counters) <= RESOURCE_COUNTERS
            or any(type(value) is not int or value < 0 for value in counters.values())
            or receipt_id is not None and type(receipt_id) is not UUID):
        raise ValueError("invalid_inbox_resource_delta")
    await prepare_resources(ctx)
    if bytes_delta or any(counters.values()):
        ctx.usage = await _storage_rpc(ctx, """SELECT * FROM public.inbox_storage_charge(
            :tenant_id, :bytes_delta, :notes, :revisions, :mentions, :markers,
            :labels, :saved_replies, :changes, :receipt_id)""",
            {"tenant_id": ctx.tenant_id, "bytes_delta": bytes_delta, "receipt_id": receipt_id,
                **{name: counters.get(name, 0) for name in RESOURCE_COUNTERS}})
        ctx.added_content_bytes += bytes_delta
        await read_deadlines(ctx.auth, ctx.request, None, ctx.member)
        ctx.now = await ctx.session.scalar(select(func.clock_timestamp()))


async def record_change(ctx, action, idempotency_key, body, snapshot, *, conversation_id=None,
        note_id=None, label_id=None, saved_reply_id=None, object_version=None, resource_metadata=None):
    prepared = ctx.prepared
    if prepared != {"scope": command_scope(action), "hash": request_fingerprint(ctx, action, body),
            "key": idempotency_key, "action": action}:
        raise ValueError("inbox_command_not_prepared")
    await prepare_resources(ctx)
    change_id = uuid4()
    sequence = (await ctx.session.execute(update(m.accounts).where(m.accounts.c.id == ctx.account_id,
        m.accounts.c.tenant_id == ctx.tenant_id).values(next_inbox_sequence=m.accounts.c.next_inbox_sequence + 1)
        .returning(m.accounts.c.next_inbox_sequence))).scalar_one()
    metadata = {"change_id": str(change_id), "tenant_id": str(ctx.tenant_id), "account_id": str(ctx.account_id),
        "sequence": sequence, "command_scope": prepared["scope"], "idempotency_key": idempotency_key,
        "request_hash": prepared["hash"], "action": action, "object_version": object_version,
        "actor_user_id": str(ctx.auth.user_id), "actor_membership_id": str(ctx.member["id"]),
        "actor_session_id": str(ctx.auth.session_id),
        **{name: str(value) if value is not None else None for name, value in {
            "conversation_id": conversation_id, "note_id": note_id,
            "label_id": label_id, "saved_reply_id": saved_reply_id}.items()},
        "response_snapshot": snapshot, "resource_metadata": resource_metadata or {}}
    metadata_bytes = len(canonical_metadata(metadata))
    if metadata_bytes > 16_384:
        raise ValueError("inbox_metadata_too_large")
    await ctx.session.execute(insert(ic.changes).values(id=change_id, tenant_id=ctx.tenant_id,
        account_id=ctx.account_id, sequence=sequence, command_scope=prepared["scope"],
        idempotency_key=idempotency_key, request_hash=prepared["hash"], action=action,
        object_version=object_version, actor_user_id=ctx.auth.user_id,
        actor_membership_id=ctx.member["id"], actor_session_id=ctx.auth.session_id,
        conversation_id=conversation_id, note_id=note_id, label_id=label_id, saved_reply_id=saved_reply_id,
        response_snapshot=snapshot, resource_metadata=resource_metadata or {}, retained_metadata_bytes=metadata_bytes,
        occurred_at=ctx.now, idempotency_expires_at=ctx.now + timedelta(days=7), synthetic=ctx.synthetic))
    # The database derives exact bytes from this immutable receipt. An over-cap
    # cleanup needs its own first terminal transition; no caller bypass flag.
    await reserve_resources(ctx, metadata_bytes, {"changes": 1}, receipt_id=change_id)
    await ctx.session.execute(insert(m.audit).values(id=uuid4(), tenant_id=ctx.tenant_id,
        actor_user_id=ctx.auth.user_id, action="inbox." + action,
        object_id=note_id or label_id or saved_reply_id or conversation_id or change_id))


async def finish_change(ctx, *, content_expires_at=None, expiry_status=404, expiry_code="content_expired"):
    # Child FK/journal/usage locks and deferred revision constraints may wait.
    # Check original identity after the last statement, then commit before ACK.
    if ctx.realtime is not None:
        from .inbox_realtime import append_refresh
        await append_refresh(ctx.session, ctx.realtime, ctx.realtime_reload,
            personal_target=ctx.realtime_personal_target, shared=ctx.realtime_personal_target is None)
    await ctx.session.execute(text("SET CONSTRAINTS ALL IMMEDIATE"))
    await read_deadlines(ctx.auth, ctx.request, None, ctx.member)
    if content_expires_at is not None:
        now = await ctx.session.scalar(select(func.clock_timestamp()))
        if content_expires_at <= now:
            raise HTTPException(expiry_status, expiry_code)
    await ctx.session.commit()


def router(authenticate):
    routes = APIRouter(tags=["Private Inbox resources"])

    @routes.get("/v1/inbox-resources")
    async def resources(request: Request, auth=Depends(authenticate)):
        from .inbox_catalog import catalog_read_scope
        key, member = await catalog_read_scope(auth, request, action="inbox:manage")
        if member["role"] not in {"owner", "admin"} or not member["all_accounts"]:
            raise HTTPException(403, "action_not_allowed")
        from . import billing_models as bm
        cap = await auth.session.scalar(select(bm.subscriptions.c.storage_bytes_limit).where(
            bm.subscriptions.c.tenant_id == auth.tenant_id))
        row = (await auth.session.execute(select(ic.resource_usage).where(
            ic.resource_usage.c.tenant_id == auth.tenant_id))).mappings().first()
        result = {"policy_version": 1, "meter": "retained_inbox_logical_utf8",
            "retained_content_bytes": row["retained_content_bytes"] if row else 0,
            "storage_bytes_limit": cap, "counters": {name: row[name] if row else 0
                for name in sorted(RESOURCE_COUNTERS)}, "limits": RESOURCE_LIMITS,
            "partial_meter": True}
        await read_deadlines(auth, request, key, member)
        return result

    return routes
