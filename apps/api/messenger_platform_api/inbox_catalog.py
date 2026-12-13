"""Private account-scoped labels and retained operator reply snippets."""
import base64
import hashlib
import json
import unicodedata
from datetime import datetime
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends, Header, HTTPException, Query, Request
from pydantic import BaseModel, ConfigDict, Field, StrictInt, field_validator
from sqlalchemy import delete, func, insert, literal_column, select, tuple_, update

from . import conversation_models as cm, inbox_collaboration_models as ic, models as m
from .inbox import read_deadlines, revalidate_read
from .inbox_control import MANAGER_ROLES

# Team and segment writes hold the account lock. Respect their existing
# lower(name) indexes and also catch non-ASCII duplicates on C-locale clusters.
NAME_CONFLICT_SQL = """(lower(name) = lower(:name) OR
    lower(name COLLATE pg_catalog.pg_unicode_fast) = lower(:name COLLATE pg_catalog.pg_unicode_fast))"""


def bounded_text(value, *, characters, octets):
    if type(value) is not str or not value.strip() or "\0" in value or len(value) > characters:
        raise ValueError("invalid_text")
    try:
        if len(value.encode("utf-8")) > octets:
            raise ValueError("invalid_text")
    except UnicodeError:
        raise ValueError("invalid_text") from None
    return value


def label_name_key(value):
    key = unicodedata.normalize("NFKC", value.strip()).casefold()
    if not 1 <= len(key) <= 256 or len(key.encode("utf-8")) > 1024:
        raise ValueError("invalid_label_name")
    return key


def fingerprint(family, **filters):
    return hashlib.sha256(json.dumps({"family": family, **filters}, sort_keys=True,
        separators=(",", ":"), ensure_ascii=False).encode("utf-8")).hexdigest()


def page_cursor(row, query_hash, *, kind=None):
    values = [query_hash, row["created_at"].isoformat(), str(row["id"])]
    if kind is not None:
        values.append(kind)
    return base64.urlsafe_b64encode(json.dumps(values, separators=(",", ":")).encode()).decode().rstrip("=")


def parse_cursor(value, query_hash, *, typed=False):
    try:
        if not value or len(value) > 512 or not value.isascii():
            raise ValueError
        raw = base64.b64decode(value + "=" * (-len(value) % 4), altchars=b"-_", validate=True)
        data = json.loads(raw)
        if type(data) is not list or len(data) != (4 if typed else 3) or not all(type(v) is str for v in data):
            raise ValueError
        if data[0] != query_hash:
            raise HTTPException(422, "cursor_query_conflict")
        stamp, identifier = datetime.fromisoformat(data[1]), UUID(data[2])
        if stamp.tzinfo is None or stamp.utcoffset() is None or str(identifier) != data[2]:
            raise ValueError
        if typed and data[3] not in ("message", "note"):
            raise ValueError
        return (stamp, identifier, data[3]) if typed else (stamp, identifier)
    except HTTPException:
        raise
    except (ValueError, TypeError, UnicodeError, json.JSONDecodeError):
        raise HTTPException(422, "invalid_cursor") from None


def require_cookie(auth):
    if auth.key_id is not None or auth.user_id is None or auth.session_id is None:
        raise HTTPException(403, "cookie_session_required")


async def catalog_read_scope(auth, request, account_id=None, *, action="inbox:read"):
    require_cookie(auth)
    original_membership = auth.membership_id
    original_generation = getattr(auth, "membership_generation", 1)
    if account_id is not None:
        account = (await auth.session.execute(select(m.accounts).where(
            m.accounts.c.tenant_id == auth.tenant_id, m.accounts.c.id == account_id,
            m.accounts.c.id.in_(auth.account_ids)).with_for_update(read=True))).mappings().first()
        if account is None or account["status"] in ("deleted", "deleting"):
            raise HTTPException(404, "not_found")
    key, member = await revalidate_read(auth, request, account_id, action=action)
    if (member is None or member["id"] != original_membership
            or member["access_generation"] != original_generation):
        raise HTTPException(404, "not_found")
    return key, member


def label_view(row, member):
    manager = member["role"] in MANAGER_ROLES
    return {"id": str(row["id"]), "account_id": str(row["account_id"]), "name": row["name"],
        "color": row["color"], "version": row["version"],
        "archived_at": row["archived_at"].isoformat() if row["archived_at"] else None,
        "created_at": row["created_at"].isoformat(), "synthetic": row["synthetic"],
        "allowed_actions": ["edit", "archive"] if manager and row["archived_at"] is None else []}


def saved_reply_view(row, member, now):
    expired = row["body_purged_at"] is not None or (row["body_expires_at"] is not None
        and row["body_expires_at"] <= now)
    hidden = expired or row["archived_at"] is not None
    return {"id": str(row["id"]), "account_id": str(row["account_id"]), "version": row["version"],
        "title": None if hidden else row["title"], "body": None if hidden else row["body"],
        "archived_at": row["archived_at"].isoformat() if row["archived_at"] else None,
        "content_expired": expired, "synthetic": row["synthetic"],
        "created_at": row["created_at"].isoformat(), "allowed_actions": ["edit", "archive"]
            if member["role"] in MANAGER_ROLES and not hidden else []}


class LabelBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str = Field(min_length=1, max_length=64)
    color: str

    @field_validator("name")
    @classmethod
    def valid_name(cls, value):
        value = bounded_text(value, characters=64, octets=256)
        label_name_key(value)
        return value

    @field_validator("color")
    @classmethod
    def valid_color(cls, value):
        if value not in ic.COLOR_ALLOWLIST:
            raise ValueError("invalid_color")
        return value


class LabelEdit(LabelBody):
    expected_version: StrictInt = Field(ge=1, le=2**63-2)


class CatalogArchive(BaseModel):
    model_config = ConfigDict(extra="forbid")
    expected_version: StrictInt = Field(ge=1, le=2**63-2)


class SavedReplyBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    title: str = Field(min_length=1, max_length=120)
    body: str = Field(min_length=1, max_length=4000)

    @field_validator("title")
    @classmethod
    def valid_title(cls, value):
        return bounded_text(value, characters=120, octets=480)

    @field_validator("body")
    @classmethod
    def valid_body(cls, value):
        return bounded_text(value, characters=4000, octets=16000)


class SavedReplyEdit(SavedReplyBody):
    expected_version: StrictInt = Field(ge=1, le=2**63-2)


class ThreadLabels(BaseModel):
    model_config = ConfigDict(extra="forbid")
    expected_labels_version: StrictInt = Field(ge=1, le=2**63-2)
    label_ids: list[UUID] = Field(max_length=20)

    @field_validator("label_ids")
    @classmethod
    def distinct(cls, value):
        if len(set(value)) != len(value):
            raise ValueError("duplicate_labels")
        return value


async def _locator(auth, table, identifier):
    require_cookie(auth)
    auth.require("inbox:read")
    row = (await auth.session.execute(select(table.c.account_id).where(
        table.c.tenant_id == auth.tenant_id, table.c.id == identifier,
        table.c.account_id.in_(auth.account_ids)))).first()
    if row is None:
        raise HTTPException(404, "not_found")
    return row.account_id


def current_saved_replies():
    return select(ic.saved_replies, ic.saved_reply_revisions.c.title, ic.saved_reply_revisions.c.body,
        ic.saved_reply_revisions.c.body_expires_at, ic.saved_reply_revisions.c.body_purged_at).join(
        ic.saved_reply_revisions, (ic.saved_reply_revisions.c.tenant_id == ic.saved_replies.c.tenant_id)
        & (ic.saved_reply_revisions.c.account_id == ic.saved_replies.c.account_id)
        & (ic.saved_reply_revisions.c.saved_reply_id == ic.saved_replies.c.id)
        & (ic.saved_reply_revisions.c.version == ic.saved_replies.c.version))


def retained_reply_content(query):
    revision = ic.saved_reply_revisions.c
    return query.where(revision.body_purged_at.is_(None), revision.body_expires_at.is_(None)
                       | (revision.body_expires_at > func.clock_timestamp()))


def catalog_provenance(ctx):
    # Account catalog rows use the database's durable connector provenance.
    # Hosted demo message and refresh events keep their environment-based flag.
    if ctx.object is not None:
        return ctx.object["synthetic"]
    return ctx.account["connector_type"] != "web_chat" and ctx.synthetic


def router(authenticate):
    from .inbox_collaboration_core import (
        finish_change, mutation_context, prepare_change, record_change, reserve_resources,
    )
    routes = APIRouter(tags=["Private Inbox catalogs"])

    @routes.get("/v1/accounts/{account_id}/inbox-labels")
    async def labels(account_id: UUID, request: Request, archived: bool = False,
            cursor: str | None = None, limit: int = Query(50, ge=1, le=100), auth=Depends(authenticate)):
        key, member = await catalog_read_scope(auth, request, account_id)
        query_hash = fingerprint("labels", account_id=str(account_id), archived=archived)
        query = select(ic.labels).where(ic.labels.c.tenant_id == auth.tenant_id,
            ic.labels.c.account_id == account_id,
            ic.labels.c.archived_at.is_not(None) if archived else ic.labels.c.archived_at.is_(None))
        if cursor:
            query = query.where(tuple_(ic.labels.c.created_at, ic.labels.c.id) < parse_cursor(cursor, query_hash))
        rows = list((await auth.session.execute(query.order_by(ic.labels.c.created_at.desc(),
            ic.labels.c.id.desc()).limit(limit+1))).mappings())
        result = {"items": [label_view(row, member) for row in rows[:limit]], "has_more": len(rows) > limit,
            "next_cursor": page_cursor(rows[limit-1], query_hash) if len(rows) > limit else None}
        await read_deadlines(auth, request, key, member)
        return result

    @routes.get("/v1/inbox-labels/{label_id}")
    async def label(label_id: UUID, request: Request, auth=Depends(authenticate)):
        account_id = await _locator(auth, ic.labels, label_id)
        key, member = await catalog_read_scope(auth, request, account_id)
        row = (await auth.session.execute(select(ic.labels).where(ic.labels.c.tenant_id == auth.tenant_id,
            ic.labels.c.account_id == account_id, ic.labels.c.id == label_id))).mappings().one()
        result = label_view(row, member)
        await read_deadlines(auth, request, key, member)
        return result

    async def change_label(auth, request, account_id, identifier, body, idem, action):
        async with mutation_context(auth, request, account_id, object_table=ic.labels if identifier else None,
                object_id=identifier) as ctx:
            prior = await prepare_change(ctx, action, idem, body, manager=True)
            if prior is not None:
                return prior
            existing = ctx.object
            if existing is not None and existing["version"] != body.expected_version:
                raise HTTPException(409, "catalog_version_conflict")
            if existing is not None and existing["archived_at"] is not None:
                raise HTTPException(409, "catalog_archived")
            if action != "label_archive":
                name_key = label_name_key(body.name)
                collision = select(ic.labels.c.id).where(ic.labels.c.tenant_id == auth.tenant_id,
                    ic.labels.c.account_id == account_id, ic.labels.c.name_key == name_key,
                    ic.labels.c.archived_at.is_(None))
                if identifier:
                    collision = collision.where(ic.labels.c.id != identifier)
                if await ctx.session.scalar(collision):
                    raise HTTPException(409, "label_name_conflict")
            if existing is None:
                count = await ctx.session.scalar(select(func.count()).select_from(ic.labels).where(
                    ic.labels.c.tenant_id == auth.tenant_id, ic.labels.c.account_id == account_id))
                if count >= ic.LABELS_PER_ACCOUNT:
                    raise HTTPException(429, "inbox_labels_limit")
                identifier, version = uuid4(), 1
                await reserve_resources(ctx, 0, {"labels": 1})
                await ctx.session.execute(insert(ic.labels).values(id=identifier, tenant_id=auth.tenant_id,
                    account_id=account_id, name=body.name, name_key=name_key, color=body.color, version=version,
                    creator_user_id=auth.user_id, creator_membership_id=ctx.member["id"], synthetic=catalog_provenance(ctx)))
            else:
                version = existing["version"] + 1
                if action == "label_archive":
                    values = {"archived_at": ctx.now}
                    await reserve_resources(ctx, 0, {})
                else:
                    values = {"name": body.name, "name_key": name_key, "color": body.color}
                    await reserve_resources(ctx, 0, {})
                await ctx.session.execute(update(ic.labels).where(ic.labels.c.id == identifier,
                    ic.labels.c.tenant_id == auth.tenant_id).values(**values, version=version, updated_at=ctx.now))
            response = {"label": {"id": str(identifier), "account_id": str(account_id), "version": version}}
            await record_change(ctx, action, idem, body, response, label_id=identifier, object_version=version,
                resource_metadata={"label_name": body.name, "color": body.color}
                    if action != "label_archive" else None)
            await finish_change(ctx)
            return response

    @routes.post("/v1/accounts/{account_id}/inbox-labels", status_code=201)
    async def create_label(account_id: UUID, body: LabelBody, request: Request,
            idempotency_key: str | None = Header(None, alias="Idempotency-Key"), auth=Depends(authenticate)):
        return await change_label(auth, request, account_id, None, body, idempotency_key, "label_create")

    @routes.patch("/v1/inbox-labels/{label_id}")
    async def edit_label(label_id: UUID, body: LabelEdit, request: Request,
            idempotency_key: str | None = Header(None, alias="Idempotency-Key"), auth=Depends(authenticate)):
        return await change_label(auth, request, await _locator(auth, ic.labels, label_id), label_id,
            body, idempotency_key, "label_edit")

    @routes.post("/v1/inbox-labels/{label_id}/archive")
    async def archive_label(label_id: UUID, body: CatalogArchive, request: Request,
            idempotency_key: str | None = Header(None, alias="Idempotency-Key"), auth=Depends(authenticate)):
        return await change_label(auth, request, await _locator(auth, ic.labels, label_id), label_id,
            body, idempotency_key, "label_archive")

    @routes.get("/v1/conversations/{conversation_id}/labels")
    async def thread_labels(conversation_id: UUID, request: Request, auth=Depends(authenticate)):
        account_id = await _locator(auth, cm.conversations, conversation_id)
        key, member = await catalog_read_scope(auth, request, account_id)
        conversation = (await auth.session.execute(select(cm.conversations).where(
            cm.conversations.c.tenant_id == auth.tenant_id, cm.conversations.c.id == conversation_id,
            cm.conversations.c.account_id == account_id).with_for_update(read=True))).mappings().one()
        rows = list((await auth.session.execute(select(ic.labels).join(ic.conversation_labels,
            (ic.conversation_labels.c.tenant_id == ic.labels.c.tenant_id)
            & (ic.conversation_labels.c.account_id == ic.labels.c.account_id)
            & (ic.conversation_labels.c.label_id == ic.labels.c.id)).where(
            ic.conversation_labels.c.tenant_id == auth.tenant_id, ic.conversation_labels.c.account_id == account_id,
            ic.conversation_labels.c.conversation_id == conversation_id).order_by(ic.labels.c.id))).mappings())
        result = {"conversation_id": str(conversation_id), "labels_version": conversation["labels_version"],
            "items": [label_view(row, member) for row in rows]}
        await read_deadlines(auth, request, key, member)
        return result

    @routes.put("/v1/conversations/{conversation_id}/labels")
    async def set_labels(conversation_id: UUID, body: ThreadLabels, request: Request,
            idempotency_key: str | None = Header(None, alias="Idempotency-Key"), auth=Depends(authenticate)):
        account_id = await _locator(auth, cm.conversations, conversation_id)
        async with mutation_context(auth, request, account_id, conversation_id=conversation_id) as ctx:
            prior = await prepare_change(ctx, "labels_set", idempotency_key, body)
            if prior is not None:
                return prior
            if ctx.member["role"] not in MANAGER_ROLES and ctx.conversation["assignee_membership_id"] != ctx.member["id"]:
                raise HTTPException(409, "ownership_conflict")
            if ctx.conversation["labels_version"] != body.expected_labels_version:
                raise HTTPException(409, "labels_version_conflict")
            existing_ids = set((await ctx.session.execute(select(ic.conversation_labels.c.label_id).where(
                ic.conversation_labels.c.tenant_id == auth.tenant_id,
                ic.conversation_labels.c.account_id == account_id,
                ic.conversation_labels.c.conversation_id == conversation_id))).scalars())
            desired_ids = set(body.label_ids)
            labels = list((await ctx.session.execute(select(ic.labels).where(ic.labels.c.tenant_id == auth.tenant_id,
                ic.labels.c.account_id == account_id, ic.labels.c.id.in_(body.label_ids))
                .order_by(ic.labels.c.id).with_for_update(read=True))).mappings())
            if len(labels) != len(body.label_ids) or any(row["archived_at"] is not None
                    and row["id"] not in existing_ids for row in labels):
                raise HTTPException(404, "label_not_found")
            await reserve_resources(ctx, 0, {})
            if existing_ids - desired_ids:
                await ctx.session.execute(delete(ic.conversation_labels).where(
                    ic.conversation_labels.c.tenant_id == auth.tenant_id,
                    ic.conversation_labels.c.conversation_id == conversation_id,
                    ic.conversation_labels.c.label_id.in_(existing_ids - desired_ids)))
            for identifier in sorted(desired_ids - existing_ids, key=str):
                await ctx.session.execute(insert(ic.conversation_labels).values(id=uuid4(), tenant_id=auth.tenant_id,
                    account_id=account_id, conversation_id=conversation_id, label_id=identifier,
                    actor_user_id=auth.user_id, actor_membership_id=ctx.member["id"], synthetic=ctx.synthetic))
            version = ctx.conversation["labels_version"] + 1
            await ctx.session.execute(update(cm.conversations).where(cm.conversations.c.id == conversation_id,
                cm.conversations.c.tenant_id == auth.tenant_id).values(labels_version=version))
            response = {"conversation_id": str(conversation_id), "labels_version": version,
                "label_ids": sorted(str(value) for value in body.label_ids)}
            await record_change(ctx, "labels_set", idempotency_key, body, response,
                conversation_id=conversation_id, object_version=version)
            await finish_change(ctx)
            return response

    @routes.get("/v1/accounts/{account_id}/saved-replies")
    async def saved_replies(account_id: UUID, request: Request, archived: bool = False,
            q: str | None = None, cursor: str | None = None, limit: int = Query(50, ge=1, le=100),
            auth=Depends(authenticate)):
        from .inbox_search import search_terms
        key, member = await catalog_read_scope(auth, request, account_id)
        q = search_terms(q) if q is not None else None
        if q:
            from .inbox_search import _query_budget
            await _query_budget(auth.session)
        query_hash = fingerprint("saved_replies", account_id=str(account_id), archived=archived, q=q)
        query = current_saved_replies().where(ic.saved_replies.c.tenant_id == auth.tenant_id,
            ic.saved_replies.c.account_id == account_id,
            ic.saved_replies.c.archived_at.is_not(None) if archived else ic.saved_replies.c.archived_at.is_(None))
        if q:
            query = retained_reply_content(query).where(ic.saved_reply_revisions.c.search_vector.op("@@")(
                func.plainto_tsquery(literal_column("'simple'::regconfig"), q)))
        if cursor:
            query = query.where(tuple_(ic.saved_replies.c.created_at, ic.saved_replies.c.id)
                < parse_cursor(cursor, query_hash))
        rows = list((await auth.session.execute(query.order_by(ic.saved_replies.c.created_at.desc(),
            ic.saved_replies.c.id.desc()).limit(limit+1))).mappings())
        await read_deadlines(auth, request, key, member)
        now = await auth.session.scalar(select(func.clock_timestamp()))
        result = {"items": [saved_reply_view(row, member, now) for row in rows[:limit]],
            "has_more": len(rows) > limit,
            "next_cursor": page_cursor(rows[limit-1], query_hash) if len(rows) > limit else None}
        return result

    @routes.get("/v1/saved-replies/{reply_id}")
    async def saved_reply(reply_id: UUID, request: Request, auth=Depends(authenticate)):
        account_id = await _locator(auth, ic.saved_replies, reply_id)
        key, member = await catalog_read_scope(auth, request, account_id)
        row = (await auth.session.execute(current_saved_replies().where(ic.saved_replies.c.tenant_id == auth.tenant_id,
            ic.saved_replies.c.account_id == account_id, ic.saved_replies.c.id == reply_id))).mappings().one()
        await read_deadlines(auth, request, key, member)
        now = await auth.session.scalar(select(func.clock_timestamp()))
        result = saved_reply_view(row, member, now)
        return result

    async def change_reply(auth, request, account_id, identifier, body, idem, action):
        async with mutation_context(auth, request, account_id,
                object_table=ic.saved_replies if identifier else None, object_id=identifier) as ctx:
            prior = await prepare_change(ctx, action, idem, body, manager=True)
            if prior is not None:
                return prior
            existing = ctx.object
            if existing is not None and existing["version"] != body.expected_version:
                raise HTTPException(409, "catalog_version_conflict")
            if existing is not None and existing["archived_at"] is not None:
                raise HTTPException(409, "catalog_archived")
            if existing is None:
                count = await ctx.session.scalar(select(func.count()).select_from(ic.saved_replies).where(
                    ic.saved_replies.c.tenant_id == auth.tenant_id, ic.saved_replies.c.account_id == account_id))
                if count >= ic.REPLIES_PER_ACCOUNT:
                    raise HTTPException(429, "inbox_saved_replies_limit")
                identifier, version = uuid4(), 1
            else:
                version = existing["version"] + 1
            title, content = (None, None) if action == "saved_reply_archive" else (body.title, body.body)
            payload = json.dumps([title, content], ensure_ascii=False, separators=(",", ":")).encode("utf-8")
            payload_bytes = 0 if content is None else len(title.encode("utf-8")) + len(content.encode("utf-8"))
            synthetic = catalog_provenance(ctx)
            await reserve_resources(ctx, payload_bytes,
                {"revisions": 1, "saved_replies": 1} if existing is None else {"revisions": 1})
            if existing is None:
                await ctx.session.execute(insert(ic.saved_replies).values(id=identifier, tenant_id=auth.tenant_id,
                    account_id=account_id, version=version, creator_user_id=auth.user_id,
                    creator_membership_id=ctx.member["id"], synthetic=synthetic))
            else:
                await ctx.session.execute(update(ic.saved_replies).where(ic.saved_replies.c.id == identifier,
                    ic.saved_replies.c.tenant_id == auth.tenant_id).values(version=version, updated_at=ctx.now,
                        **({"archived_at": ctx.now} if content is None else {})))
            await ctx.session.execute(insert(ic.saved_reply_revisions).values(id=uuid4(), tenant_id=auth.tenant_id,
                account_id=account_id, saved_reply_id=identifier, version=version,
                action=action.removeprefix("saved_reply_"), title=title, body=content,
                actor_user_id=auth.user_id, actor_membership_id=ctx.member["id"], actor_session_id=auth.session_id,
                original_content_bytes=payload_bytes, content_hash=hashlib.sha256(payload).hexdigest(),
                occurred_at=ctx.now, synthetic=synthetic))
            response = {"saved_reply": {"id": str(identifier), "account_id": str(account_id), "version": version}}
            await record_change(ctx, action, idem, body, response, saved_reply_id=identifier, object_version=version)
            await finish_change(ctx)
            return response

    @routes.post("/v1/accounts/{account_id}/saved-replies", status_code=201)
    async def create_reply(account_id: UUID, body: SavedReplyBody, request: Request,
            idempotency_key: str | None = Header(None, alias="Idempotency-Key"), auth=Depends(authenticate)):
        return await change_reply(auth, request, account_id, None, body, idempotency_key, "saved_reply_create")

    @routes.patch("/v1/saved-replies/{reply_id}")
    async def edit_reply(reply_id: UUID, body: SavedReplyEdit, request: Request,
            idempotency_key: str | None = Header(None, alias="Idempotency-Key"), auth=Depends(authenticate)):
        return await change_reply(auth, request, await _locator(auth, ic.saved_replies, reply_id), reply_id,
            body, idempotency_key, "saved_reply_edit")

    @routes.post("/v1/saved-replies/{reply_id}/archive")
    async def archive_reply(reply_id: UUID, body: CatalogArchive, request: Request,
            idempotency_key: str | None = Header(None, alias="Idempotency-Key"), auth=Depends(authenticate)):
        return await change_reply(auth, request, await _locator(auth, ic.saved_replies, reply_id), reply_id,
            body, idempotency_key, "saved_reply_archive")

    return routes
