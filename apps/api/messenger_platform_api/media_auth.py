"""Original cookie authority for short media SQL phases on existing conversations.

This component has no media routes, tables, body/storage/native I/O or readiness
claim. Carry only MediaActor across I/O; MediaScope and its session must remain
inside the bounded context. Authorization is repeated for the captured action.
"""
from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from datetime import datetime
from typing import Literal
from uuid import UUID

from fastapi import HTTPException, Request
from sqlalchemy import func, select, text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncSession

from . import conversation_models as cm, models as m
from .db import set_tenant
from .identity import require_bootstrap_origin, stream_cookie_user
from .permissions import membership_can
from .media_process_owner import MediaProcessOwner, lock_media_process_owner


MediaAction = Literal["inbox:read", "inbox:write", "inbox:manage"]
MEDIA_ACTIONS = frozenset({"inbox:read", "inbox:write", "inbox:manage"})
AUTHORITY_SECONDS = 2


@dataclass(frozen=True)
class MediaActor:
    tenant_id: UUID
    account_id: UUID
    conversation_id: UUID
    user_id: UUID
    session_id: UUID
    membership_id: UUID
    membership_generation: int
    mfa_generation: int
    recovery_generation: int
    authenticated_at: datetime
    session_expires_at: datetime
    session_idle_expires_at: datetime
    cookie_digest: str = field(repr=False)
    action: MediaAction

    def __post_init__(self):
        if type(self.action) is not str or self.action not in MEDIA_ACTIONS:
            raise ValueError("media_action_invalid")
        identifiers = (self.tenant_id, self.account_id, self.conversation_id,
                       self.user_id, self.session_id, self.membership_id)
        if any(not isinstance(value, UUID) for value in identifiers):
            raise ValueError("media_actor_invalid")
        # asyncpg's native UUID is a subclass. Keep the exact integer identity
        # while handing strict ticket/crypto contracts standard-library UUIDs.
        for name, value in zip(("tenant_id", "account_id", "conversation_id",
                "user_id", "session_id", "membership_id"), identifiers, strict=True):
            object.__setattr__(self, name, UUID(int=value.int))
        if (type(self.membership_generation) is not int or self.membership_generation < 1
                or any(type(value) is not int or value < 0
                       for value in (self.mfa_generation, self.recovery_generation))):
            raise ValueError("media_actor_invalid")
        if (type(self.cookie_digest) is not str or len(self.cookie_digest) != 64
                or any(value not in "0123456789abcdef" for value in self.cookie_digest)):
            raise ValueError("media_actor_invalid")
        for value in (self.authenticated_at, self.session_expires_at, self.session_idle_expires_at):
            if type(value) is not datetime or value.utcoffset() is None:
                raise ValueError("media_actor_invalid")


@dataclass
class MediaScope:
    session: AsyncSession = field(repr=False)
    actor: MediaActor
    account: object = field(repr=False)
    conversation: object = field(repr=False)
    member: object = field(repr=False)
    now: datetime
    _active: bool = field(default=True, repr=False)


def _unavailable():
    return HTTPException(503, "media_authority_unavailable", headers={"Retry-After": "5"})


def _unique_header(request, name, maximum, status, code):
    values = [value for key, value in request.scope.get("headers", ()) if key.lower() == name]
    if (len(values) > 1 or any(len(value) > maximum or not value.isascii()
                              or any(char in value for char in (b"\0", b"\r", b"\n")) for value in values)):
        raise HTTPException(status, code)
    return values[0] if values else None


def _request_gate(request, action):
    if type(action) is not str or action not in MEDIA_ACTIONS:
        raise ValueError("media_action_invalid")
    if any(name.lower() == b"authorization" for name, _ in request.scope.get("headers", ())):
        raise HTTPException(403, "cookie_session_required")
    _unique_header(request, b"origin", 2048, 403, "origin_not_allowed")
    _unique_header(request, b"referer", 2048, 403, "origin_not_allowed")
    _unique_header(request, b"sec-fetch-site", 32, 403, "origin_not_allowed")
    _unique_header(request, b"x-mp-bootstrap", 1, 403, "bootstrap_header_required")
    _unique_header(request, b"x-csrf-token", 128, 403, "csrf_invalid")
    _unique_header(request, b"cookie", 4096, 401, "session_invalid")
    if action != "inbox:read" and request.method not in {"POST", "PUT", "PATCH", "DELETE"}:
        raise HTTPException(403, "action_not_allowed")
    if request.method in {"GET", "HEAD", "OPTIONS"}:
        require_bootstrap_origin(request)
    supplied = _unique_header(request, b"x-workspace-id", 36, 400, "workspace_required")
    supplied = supplied.decode("ascii") if supplied is not None else ""
    if len(supplied) != 36:
        raise HTTPException(400, "workspace_required")
    try:
        tenant = UUID(supplied)
    except ValueError:
        raise HTTPException(400, "workspace_required") from None
    if str(tenant) != supplied:
        raise HTTPException(400, "workspace_required")
    return tenant


def _original_identity(actor):
    # A transient mapping for the existing primitive, never stored in repr/Auth.
    return {"id": actor.user_id, "session_id": actor.session_id,
            "mfa_generation": actor.mfa_generation, "recovery_generation": actor.recovery_generation,
            "_cookie_digest": actor.cookie_digest}


def _member_gate(actor, member, user):
    if (not member or member["id"] != actor.membership_id or member["user_id"] != actor.user_id
            or member["access_generation"] != actor.membership_generation or member["revoked_at"]):
        raise HTTPException(404, "not_found")
    if not membership_can(member, actor.action):
        raise HTTPException(403, "action_not_allowed")
    if not membership_can(member, actor.action, actor.account_id):
        raise HTTPException(404, "not_found")
    if member["role"] == "owner" and not user["mfa_verified"]:
        raise HTTPException(403, "mfa_required")


async def _configure(session, tenant_id):
    await set_tenant(session, tenant_id)
    await session.execute(text("SET LOCAL statement_timeout='2s'"))
    await session.execute(text("SET LOCAL lock_timeout='2s'"))


async def _fresh_gate(request, ctx, *, deadline=None):
    if _request_gate(request, ctx.actor.action) != ctx.actor.tenant_id:
        raise HTTPException(404, "not_found")
    user = await stream_cookie_user(request, _original_identity(ctx.actor))
    # These rows are already locked in account -> conversation -> IAM order.
    # Re-read current values, including writes made in this same SQL phase.
    account = (await ctx.session.execute(select(m.accounts).where(
        m.accounts.c.tenant_id == ctx.actor.tenant_id,
        m.accounts.c.id == ctx.actor.account_id))).mappings().first()
    if not account or account["status"] in {"deleting", "deleted"}:
        raise HTTPException(404, "not_found")
    conversation = (await ctx.session.execute(select(cm.conversations).where(
        cm.conversations.c.tenant_id == ctx.actor.tenant_id,
        cm.conversations.c.account_id == ctx.actor.account_id,
        cm.conversations.c.id == ctx.actor.conversation_id))).mappings().first()
    if conversation is None:
        raise HTTPException(404, "not_found")
    member = (await ctx.session.execute(select(m.memberships).where(
        m.memberships.c.tenant_id == ctx.actor.tenant_id,
        m.memberships.c.id == ctx.actor.membership_id))).mappings().first()
    _member_gate(ctx.actor, member, user)
    now = await ctx.session.scalar(select(func.clock_timestamp()))
    if user["session_expires_at"] <= now or user["session_idle_expires_at"] <= now:
        raise HTTPException(401, "session_invalid")
    if deadline is not None and deadline <= now:
        raise HTTPException(410, "media_authority_expired")
    ctx.account, ctx.conversation, ctx.member, ctx.now = account, conversation, member, now
    return now


async def capture_media_actor(request: Request, conversation_id: UUID, *,
                              action: MediaAction = "inbox:read") -> MediaActor:
    """Capture a scoped parent. Read-authorized POST (e.g. future tickets) still
    passes the identity primitive's normal mutating Origin and CSRF checks.
    """
    tenant_id = _request_gate(request, action)
    if type(conversation_id) is not UUID:
        raise ValueError("media_conversation_invalid")
    try:
        async with asyncio.timeout(AUTHORITY_SECONDS):
            user = await stream_cookie_user(request)
            async with AsyncSession(request.app.state.engine) as session:
                await _configure(session, tenant_id)
                member = (await session.execute(select(m.memberships).where(
                    m.memberships.c.tenant_id == tenant_id,
                    m.memberships.c.user_id == user["id"]))).mappings().first()
                if not member or member["revoked_at"]:
                    raise HTTPException(404, "not_found")
                if not membership_can(member, action):
                    raise HTTPException(403, "action_not_allowed")
                filters = [cm.conversations.c.tenant_id == tenant_id,
                           cm.conversations.c.id == conversation_id,
                           m.accounts.c.status.not_in(("deleting", "deleted"))]
                if not member["all_accounts"]:
                    filters.append(cm.conversations.c.account_id.in_(member["account_ids"]))
                account_id = await session.scalar(select(cm.conversations.c.account_id)
                    .join(m.accounts, (m.accounts.c.tenant_id == cm.conversations.c.tenant_id)
                          & (m.accounts.c.id == cm.conversations.c.account_id)).where(*filters))
                if account_id is None:
                    raise HTTPException(404, "not_found")
                actor = MediaActor(tenant_id, account_id, conversation_id, user["id"], user["session_id"],
                    member["id"], member["access_generation"], user["mfa_generation"], user["recovery_generation"],
                    user["authenticated_at"], user["session_expires_at"], user["session_idle_expires_at"],
                    user["_cookie_digest"], action)
            # No provisional ID/actor escapes until fresh ordered authority passes.
            async with media_scope(request, actor) as ctx:
                await final_media_gate(request, ctx)
            return actor
    except (TimeoutError, DBAPIError):
        raise _unavailable() from None


@asynccontextmanager
async def media_scope(request: Request, actor: MediaActor, *, parent_write: bool = False,
                      process_owner: MediaProcessOwner | None = None):
    """A <=2s SQL phase; authorization always uses the captured action.

    Read-authorized mutations still take the account/domain write mutexes, so a
    future download-ticket POST need not upgrade locks after taking IAM locks.
    parent_write also takes those mutexes before IAM for read RPCs that acquire
    them internally. It changes lock strength only; actor.action is unchanged.
    """
    if type(actor) is not MediaActor:
        raise ValueError("media_actor_invalid")
    if type(parent_write) is not bool:
        raise ValueError("media_parent_write_invalid")
    if process_owner is not None and type(process_owner) is not MediaProcessOwner:
        raise ValueError("media_process_owner_invalid")
    if _request_gate(request, actor.action) != actor.tenant_id:
        raise HTTPException(404, "not_found")
    try:
        async with asyncio.timeout(AUTHORITY_SECONDS), AsyncSession(request.app.state.engine) as session:
            await _configure(session, actor.tenant_id)
            if process_owner is not None:
                # This exact transaction must own domain/process locks before
                # identity and parent-account locks; a separate preflight does
                # not establish the required order for the bound mutators.
                try:
                    await lock_media_process_owner(session, process_owner)
                except RuntimeError:
                    raise _unavailable() from None
            await stream_cookie_user(request, _original_identity(actor))
            query = select(m.accounts).where(m.accounts.c.tenant_id == actor.tenant_id,
                                             m.accounts.c.id == actor.account_id)
            write = parent_write or actor.action != "inbox:read" or request.method not in {"GET", "HEAD", "OPTIONS"}
            account = (await session.execute(query.with_for_update(key_share=True) if write
                                             else query.with_for_update(read=True))).mappings().first()
            if not account or account["status"] in {"deleting", "deleted"}:
                raise HTTPException(404, "not_found")
            query = select(cm.conversations).where(cm.conversations.c.tenant_id == actor.tenant_id,
                cm.conversations.c.account_id == actor.account_id, cm.conversations.c.id == actor.conversation_id)
            conversation = (await session.execute(query.with_for_update(key_share=True) if write
                                                  else query.with_for_update(read=True))).mappings().first()
            if conversation is None:
                raise HTTPException(404, "not_found")
            member = (await session.execute(select(m.memberships).where(
                m.memberships.c.tenant_id == actor.tenant_id, m.memberships.c.id == actor.membership_id)
                .with_for_update(read=True))).mappings().first()
            ctx = MediaScope(session, actor, account, conversation, member, actor.authenticated_at)
            try:
                # Identity must be fresh after parent/IAM waits, before yielding.
                await _fresh_gate(request, ctx)
                yield ctx
            finally:
                ctx._active = False
    except (TimeoutError, DBAPIError):
        raise _unavailable() from None


async def final_media_gate(request: Request, ctx: MediaScope, *, deadline: datetime | None = None,
                           commit: bool = False) -> datetime:
    """Flush deferred checks, then original identity/current action/last DB clock."""
    if type(ctx) is not MediaScope or not ctx._active:
        raise ValueError("media_scope_closed")
    if type(commit) is not bool:
        raise ValueError("media_commit_invalid")
    if deadline is not None and (type(deadline) is not datetime or deadline.utcoffset() is None):
        raise ValueError("media_deadline_invalid")
    await ctx.session.execute(text("SET CONSTRAINTS ALL IMMEDIATE"))
    now = await _fresh_gate(request, ctx, deadline=deadline)
    if commit:
        await ctx.session.commit()
        ctx._active = False
    return now
