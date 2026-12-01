"""Versioned private notes and structured mentions; never customer messages."""
import hashlib
from datetime import timedelta
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends, Header, HTTPException, Query, Request
from pydantic import BaseModel, ConfigDict, Field, StrictInt, field_validator
from sqlalchemy import func, insert, select, update

from . import conversation_models as cm, inbox_collaboration_models as ic
from .inbox import read_deadlines
from .inbox_catalog import bounded_text, catalog_read_scope, require_cookie
from .inbox_collaboration_core import (
    finish_change, mutation_context, prepare_change, record_change, reserve_resources,
)
from .inbox_control import MANAGER_ROLES
from .permissions import membership_can


class NoteBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    text: str = Field(min_length=1, max_length=4000)
    mention_membership_ids: list[UUID] = Field(default_factory=list, max_length=10)

    @field_validator("text")
    @classmethod
    def valid_text(cls, value):
        return bounded_text(value, characters=4000, octets=16000)

    @field_validator("mention_membership_ids")
    @classmethod
    def distinct_targets(cls, value):
        if len(set(value)) != len(value):
            raise ValueError("duplicate_mentions")
        return value


class NoteEdit(NoteBody):
    expected_version: StrictInt = Field(ge=1, le=2**63-2)


class NoteRedact(BaseModel):
    model_config = ConfigDict(extra="forbid")
    expected_version: StrictInt = Field(ge=1, le=2**63-2)


def note_expired(row, now):
    return row["body_purged_at"] is not None or row["body_expires_at"] <= now


def note_actions(row, member, now):
    if row["redacted_at"] is not None:
        return []
    if member["role"] not in MANAGER_ROLES and (row["author_membership_id"] != member["id"]
            or row["author_membership_generation"] != member["access_generation"]):
        return []
    return ["redact"] if note_expired(row, now) else ["edit", "redact"]


def note_view(row, member, now, mentions):
    expired, redacted = note_expired(row, now), row["redacted_at"] is not None
    return {"id": str(row["id"]), "account_id": str(row["account_id"]),
        "conversation_id": str(row["conversation_id"]), "note_sequence": row["note_sequence"],
        "version": row["version"], "text": None if expired or redacted else row["body"],
        "redacted": redacted, "content_expired": expired, "synthetic": row["synthetic"],
        "created_at": row["created_at"].isoformat(), "updated_at": row["updated_at"].isoformat(),
        "author": {"user_id": str(row["author_user_id"]), "membership_id": str(row["author_membership_id"])},
        "mentions": [] if expired or redacted else mentions,
        "allowed_actions": note_actions(row, member, now)}


def _current_select():
    return select(ic.notes, ic.note_revisions.c.body, ic.note_revisions.c.body_expires_at,
        ic.note_revisions.c.body_purged_at).join(ic.note_revisions,
        (ic.note_revisions.c.tenant_id == ic.notes.c.tenant_id)
        & (ic.note_revisions.c.account_id == ic.notes.c.account_id)
        & (ic.note_revisions.c.conversation_id == ic.notes.c.conversation_id)
        & (ic.note_revisions.c.note_id == ic.notes.c.id)
        & (ic.note_revisions.c.version == ic.notes.c.version))


async def _locate(auth, table, identifier):
    require_cookie(auth)
    auth.require("inbox:read")
    row = (await auth.session.execute(select(table).where(table.c.tenant_id == auth.tenant_id,
        table.c.id == identifier, table.c.account_id.in_(auth.account_ids)))).mappings().first()
    if row is None:
        raise HTTPException(404, "not_found")
    return row


async def _mentions(auth, rows, *, history=False):
    if not rows:
        return {}
    result = {}
    note_ids = [row["note_id"] if history else row["id"] for row in rows]
    versions = {(row["note_id"] if history else row["id"], row["version"]) for row in rows}
    query = select(ic.note_mentions).where(ic.note_mentions.c.tenant_id == auth.tenant_id,
        ic.note_mentions.c.account_id.in_(auth.account_ids), ic.note_mentions.c.note_id.in_(note_ids))
    # Bound by the requested versions, not the entire retained history of a note.
    from sqlalchemy import tuple_
    query = query.where(tuple_(ic.note_mentions.c.note_id, ic.note_mentions.c.version).in_(versions))
    for row in (await auth.session.execute(query.order_by(ic.note_mentions.c.target_membership_id))).mappings():
        result.setdefault((row["note_id"], row["version"]), []).append({
            "membership_id": str(row["target_membership_id"]), "user_id": str(row["target_user_id"])})
    return result


def router(authenticate):
    routes = APIRouter(tags=["Private Inbox notes"])

    @routes.get("/v1/conversations/{conversation_id}/notes")
    async def notes(conversation_id: UUID, request: Request,
            before_note_sequence: int | None = Query(None, ge=1, le=2**63-1),
            limit: int = Query(50, ge=1, le=100), auth=Depends(authenticate)):
        conversation = await _locate(auth, cm.conversations, conversation_id)
        key, member = await catalog_read_scope(auth, request, conversation["account_id"])
        query = _current_select().where(ic.notes.c.tenant_id == auth.tenant_id,
            ic.notes.c.account_id == conversation["account_id"], ic.notes.c.conversation_id == conversation_id)
        if before_note_sequence is not None:
            query = query.where(ic.notes.c.note_sequence < before_note_sequence)
        rows = list((await auth.session.execute(query.order_by(ic.notes.c.note_sequence.desc())
            .limit(limit+1))).mappings())
        mentions = await _mentions(auth, rows[:limit])
        await read_deadlines(auth, request, key, member)
        now = await auth.session.scalar(select(func.clock_timestamp()))
        return {"items": [note_view(row, member, now, mentions.get((row["id"], row["version"]), []))
                for row in rows[:limit]], "next_before_note_sequence": rows[limit-1]["note_sequence"]
                if len(rows) > limit else None}

    @routes.get("/v1/inbox-notes/{note_id}")
    async def detail(note_id: UUID, request: Request, auth=Depends(authenticate)):
        located = await _locate(auth, ic.notes, note_id)
        key, member = await catalog_read_scope(auth, request, located["account_id"])
        row = (await auth.session.execute(_current_select().where(ic.notes.c.tenant_id == auth.tenant_id,
            ic.notes.c.account_id == located["account_id"], ic.notes.c.id == note_id))).mappings().one()
        mentions = await _mentions(auth, [row])
        await read_deadlines(auth, request, key, member)
        now = await auth.session.scalar(select(func.clock_timestamp()))
        return note_view(row, member, now, mentions.get((row["id"], row["version"]), []))

    @routes.get("/v1/inbox-notes/{note_id}/revisions")
    async def revisions(note_id: UUID, request: Request,
            before_version: int | None = Query(None, ge=1, le=2**63-1),
            limit: int = Query(50, ge=1, le=100), auth=Depends(authenticate)):
        located = await _locate(auth, ic.notes, note_id)
        key, member = await catalog_read_scope(auth, request, located["account_id"])
        # Re-read current redaction after account/IAM waits, with the same mutex
        # held by note writers. Historical text has no independent resurrection.
        current = (await auth.session.execute(select(ic.notes).where(ic.notes.c.tenant_id == auth.tenant_id,
            ic.notes.c.account_id == located["account_id"], ic.notes.c.id == note_id))).mappings().one()
        query = select(ic.note_revisions).where(ic.note_revisions.c.tenant_id == auth.tenant_id,
            ic.note_revisions.c.account_id == located["account_id"], ic.note_revisions.c.note_id == note_id)
        if before_version is not None:
            query = query.where(ic.note_revisions.c.version < before_version)
        rows = list((await auth.session.execute(query.order_by(ic.note_revisions.c.version.desc())
            .limit(limit+1))).mappings())
        mentions = await _mentions(auth, rows[:limit], history=True)
        await read_deadlines(auth, request, key, member)
        now = await auth.session.scalar(select(func.clock_timestamp()))
        redacted = current["redacted_at"] is not None
        return {"items": [{"id": str(row["id"]), "note_id": str(note_id), "version": row["version"],
            "action": row["action"], "text": None if redacted or note_expired(row, now) else row["body"],
            "redacted": redacted, "content_expired": note_expired(row, now),
            "occurred_at": row["occurred_at"].isoformat(), "synthetic": row["synthetic"],
            "actor": {"user_id": str(row["actor_user_id"]), "membership_id": str(row["actor_membership_id"])},
            "mentions": [] if redacted or note_expired(row, now) else mentions.get((note_id, row["version"]), [])}
            for row in rows[:limit]], "next_before_version": rows[limit-1]["version"] if len(rows) > limit else None}

    async def change(auth, request, conversation_id, note_id, body, idem, action):
        located = await _locate(auth, ic.notes if note_id else cm.conversations, note_id or conversation_id)
        conversation_id = located["conversation_id"] if note_id else conversation_id
        targets = body.mention_membership_ids if action != "note_redact" else []
        async with mutation_context(auth, request, located["account_id"], conversation_id=conversation_id,
                object_table=ic.notes if note_id else None, object_id=note_id, target_ids=targets) as ctx:
            prior = await prepare_change(ctx, action, idem, body)
            if prior is not None:
                return prior
            existing = ctx.object
            if existing is not None:
                if existing["version"] != body.expected_version:
                    raise HTTPException(409, "note_version_conflict")
                if existing["redacted_at"] is not None:
                    raise HTTPException(409, "note_redacted")
                if (ctx.member["role"] not in MANAGER_ROLES
                        and (existing["author_membership_id"] != ctx.member["id"]
                            or existing["author_membership_generation"] != ctx.member["access_generation"])):
                    raise HTTPException(403, "action_not_allowed")
                current_revision = (await ctx.session.execute(select(ic.note_revisions).where(
                    ic.note_revisions.c.tenant_id == ctx.tenant_id, ic.note_revisions.c.account_id == ctx.account_id,
                    ic.note_revisions.c.note_id == note_id,
                    ic.note_revisions.c.version == existing["version"]))).mappings().one()
                if action == "note_edit" and note_expired(current_revision, ctx.now):
                    raise HTTPException(409, "note_content_expired")
            for identifier in targets:
                if not membership_can(ctx.targets.get(identifier), "inbox:read", ctx.account_id):
                    raise HTTPException(404, "mention_target_not_found")
            text = None if action == "note_redact" else body.text
            content_bytes = len(text.encode("utf-8")) if text is not None else 0
            await reserve_resources(ctx, content_bytes, {"revisions": 1, "mentions": len(targets),
                **({"notes": 1} if existing is None else {})})
            # Resource locks may wait past the current content's expiry.
            if existing is not None and action == "note_edit" and note_expired(current_revision, ctx.now):
                raise HTTPException(409, "note_content_expired")
            if existing is None:
                note_id, version = uuid4(), 1
                sequence = (await ctx.session.execute(update(cm.conversations).where(
                    cm.conversations.c.tenant_id == ctx.tenant_id, cm.conversations.c.id == conversation_id)
                    .values(next_note_sequence=cm.conversations.c.next_note_sequence + 1)
                    .returning(cm.conversations.c.next_note_sequence))).scalar_one()
                await ctx.session.execute(insert(ic.notes).values(id=note_id, tenant_id=ctx.tenant_id,
                    account_id=ctx.account_id, conversation_id=conversation_id, version=version,
                    note_sequence=sequence, author_user_id=auth.user_id, author_membership_id=ctx.member["id"],
                    author_membership_generation=ctx.member["access_generation"],
                    synthetic=ctx.synthetic, created_at=ctx.now, updated_at=ctx.now))
            else:
                version = existing["version"] + 1
                await ctx.session.execute(update(ic.notes).where(ic.notes.c.tenant_id == ctx.tenant_id,
                    ic.notes.c.id == note_id).values(version=version, updated_at=ctx.now,
                        **({"redacted_at": ctx.now} if action == "note_redact" else {})))
            await ctx.session.execute(insert(ic.note_revisions).values(id=uuid4(), tenant_id=ctx.tenant_id,
                account_id=ctx.account_id, conversation_id=conversation_id, note_id=note_id, version=version,
                action=action.removeprefix("note_"), body=text, actor_user_id=auth.user_id,
                actor_membership_id=ctx.member["id"], actor_session_id=auth.session_id,
                original_content_bytes=content_bytes, content_hash=hashlib.sha256((text or "").encode()).hexdigest(),
                body_expires_at=ctx.now + timedelta(days=30), occurred_at=ctx.now,
                synthetic=ctx.synthetic, created_at=ctx.now))
            for identifier in sorted(targets, key=str):
                await ctx.session.execute(insert(ic.note_mentions).values(id=uuid4(), tenant_id=ctx.tenant_id,
                    account_id=ctx.account_id, conversation_id=conversation_id, note_id=note_id, version=version,
                    target_membership_id=identifier, target_user_id=ctx.targets[identifier]["user_id"],
                    target_membership_generation=ctx.targets[identifier]["access_generation"],
                    synthetic=ctx.synthetic, created_at=ctx.now))
            response = {"id": str(note_id), "account_id": str(ctx.account_id), "conversation_id": str(conversation_id),
                "version": version, "synthetic": ctx.synthetic}
            await record_change(ctx, action, idem, body, response, conversation_id=conversation_id,
                note_id=note_id, object_version=version)
            await finish_change(ctx, content_expires_at=current_revision["body_expires_at"]
                if existing is not None and action == "note_edit" else None,
                expiry_status=409, expiry_code="note_content_expired")
            return response

    @routes.post("/v1/conversations/{conversation_id}/notes", status_code=201)
    async def create(conversation_id: UUID, body: NoteBody, request: Request,
            idempotency_key: str | None = Header(None, alias="Idempotency-Key"), auth=Depends(authenticate)):
        return await change(auth, request, conversation_id, None, body, idempotency_key, "note_create")

    @routes.patch("/v1/inbox-notes/{note_id}")
    async def edit(note_id: UUID, body: NoteEdit, request: Request,
            idempotency_key: str | None = Header(None, alias="Idempotency-Key"), auth=Depends(authenticate)):
        return await change(auth, request, None, note_id, body, idempotency_key, "note_edit")

    @routes.post("/v1/inbox-notes/{note_id}/redact")
    async def redact(note_id: UUID, body: NoteRedact, request: Request,
            idempotency_key: str | None = Header(None, alias="Idempotency-Key"), auth=Depends(authenticate)):
        return await change(auth, request, None, note_id, body, idempotency_key, "note_redact")

    return routes
