"""Bounded private search and original-membership mention receipts.

Neither search nor notification acknowledgement creates a customer message,
provider operation, domain event, email or thread read marker.
"""
import re
import base64
import json
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel, ConfigDict
from sqlalchemy import String, cast, func, insert, literal, literal_column, or_, select, text, tuple_, union_all, update

from . import inbox_collaboration_models as ic, models as m
from .inbox import read_deadlines
from .inbox_catalog import (
    catalog_read_scope, fingerprint, page_cursor, parse_cursor, require_cookie,
)
from .inbox_control import MANAGER_ROLES
from .permissions import membership_can


def search_terms(value):
    try:
        if type(value) is not str or not value.strip() or len(value) > 160 or "\0" in value:
            raise ValueError
        if len(value.encode("utf-8")) > 640:
            raise ValueError
        terms = re.findall(r"\w+", value, flags=re.UNICODE)
        if not terms or len(terms) > 16:
            raise ValueError
        return value.strip()
    except (ValueError, UnicodeError):
        raise HTTPException(422, "invalid_search_query") from None


def target_cursor(identifier, query_hash):
    return base64.urlsafe_b64encode(json.dumps([query_hash, str(identifier)],
        separators=(",", ":")).encode()).decode().rstrip("=")


def parse_target_cursor(value, query_hash):
    try:
        if not value or len(value) > 256 or not value.isascii():
            raise ValueError
        data = json.loads(base64.b64decode(value + "=" * (-len(value) % 4), altchars=b"-_", validate=True))
        if type(data) is not list or len(data) != 2 or not all(type(item) is str for item in data):
            raise ValueError
        if data[0] != query_hash:
            raise HTTPException(422, "cursor_query_conflict")
        identifier = UUID(data[1])
        if str(identifier) != data[1]:
            raise ValueError
        return identifier
    except HTTPException:
        raise
    except (ValueError, TypeError, UnicodeError, json.JSONDecodeError):
        raise HTTPException(422, "invalid_cursor") from None


class SeenRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")


async def _scope(auth, request, account_id=None):
    require_cookie(auth)
    accounts = list((await auth.session.execute(select(m.accounts.c.id).where(
        m.accounts.c.tenant_id == auth.tenant_id, m.accounts.c.id.in_(auth.account_ids),
        m.accounts.c.status.not_in(("deleted", "deleting")),
        *((m.accounts.c.id == account_id,) if account_id is not None else ()))
        .order_by(m.accounts.c.id).with_for_update(read=True))).scalars())
    if account_id is not None and account_id not in accounts:
        raise HTTPException(404, "not_found")
    key, member = await catalog_read_scope(auth, request, action="inbox:read")
    return key, member, list(set(accounts) & set(auth.account_ids))


async def _query_budget(session):
    await session.execute(text("SELECT set_config('statement_timeout', '2000', true)"))


def _visible_mentions(auth, accounts, generation):
    # Membership, account and current-revision visibility constrain the source
    # before pagination, so unrelated data cannot influence a count or cursor.
    return select(ic.note_mentions, ic.mention_receipts.c.seen_at, ic.note_revisions.c.body,
        ic.note_revisions.c.body_expires_at, ic.note_revisions.c.body_purged_at).join(ic.notes,
        (ic.notes.c.tenant_id == ic.note_mentions.c.tenant_id)
        & (ic.notes.c.account_id == ic.note_mentions.c.account_id)
        & (ic.notes.c.conversation_id == ic.note_mentions.c.conversation_id)
        & (ic.notes.c.id == ic.note_mentions.c.note_id)
        & (ic.notes.c.version == ic.note_mentions.c.version)).join(ic.note_revisions,
        (ic.note_revisions.c.tenant_id == ic.note_mentions.c.tenant_id)
        & (ic.note_revisions.c.account_id == ic.note_mentions.c.account_id)
        & (ic.note_revisions.c.conversation_id == ic.note_mentions.c.conversation_id)
        & (ic.note_revisions.c.note_id == ic.note_mentions.c.note_id)
        & (ic.note_revisions.c.version == ic.note_mentions.c.version)).outerjoin(ic.mention_receipts,
        (ic.mention_receipts.c.tenant_id == ic.note_mentions.c.tenant_id)
        & (ic.mention_receipts.c.account_id == ic.note_mentions.c.account_id)
        & (ic.mention_receipts.c.mention_id == ic.note_mentions.c.id)
        & (ic.mention_receipts.c.target_membership_id == ic.note_mentions.c.target_membership_id)).where(
        ic.note_mentions.c.tenant_id == auth.tenant_id, ic.note_mentions.c.account_id.in_(accounts),
        ic.note_mentions.c.target_membership_id == auth.membership_id,
        ic.note_mentions.c.target_membership_generation == generation,
        ic.note_mentions.c.target_user_id == auth.user_id, ic.notes.c.redacted_at.is_(None),
        ic.note_revisions.c.action != "redact",
        ic.note_revisions.c.body.is_not(None), ic.note_revisions.c.body_purged_at.is_(None),
        ic.note_revisions.c.body_expires_at > func.clock_timestamp())


def router(authenticate):
    from .inbox_collaboration_core import (
        finish_change, mutation_context, prepare_private_refresh, prepare_resources, reserve_resources,
    )
    routes = APIRouter(tags=["Private Inbox search and mentions"])

    @routes.get("/v1/accounts/{account_id}/inbox-mention-targets")
    async def targets(account_id: UUID, request: Request, cursor: str | None = None,
            limit: int = Query(100, ge=1, le=100), auth=Depends(authenticate)):
        key, member = await catalog_read_scope(auth, request, account_id)
        query_hash = fingerprint("mention_targets", account_id=str(account_id),
            membership_id=str(member["id"]), membership_generation=member["access_generation"])
        query = select(m.memberships).where(m.memberships.c.tenant_id == auth.tenant_id,
            m.memberships.c.revoked_at.is_(None), m.memberships.c.role.in_(MANAGER_ROLES | {"operator"}),
            or_(m.memberships.c.all_accounts.is_(True), m.memberships.c.account_ids.contains([account_id])))
        if cursor:
            query = query.where(m.memberships.c.id > parse_target_cursor(cursor, query_hash))
        rows = list((await auth.session.execute(query.order_by(m.memberships.c.id)
            .limit(limit+1).with_for_update(read=True))).mappings())
        rows = [row for row in rows if membership_can(row, "inbox:read", account_id)]
        result = {"items": [{"membership_id": str(row["id"]), "user_id": str(row["user_id"]),
            "role": row["role"], "display_label": str(row["id"])} for row in rows[:limit]],
            "has_more": len(rows) > limit,
            "next_cursor": target_cursor(rows[limit-1]["id"], query_hash) if len(rows) > limit else None}
        await read_deadlines(auth, request, key, member)
        return result

    @routes.get("/v1/inbox-mentions")
    async def mentions(request: Request, account_id: UUID | None = None, unseen: bool = True,
            cursor: str | None = None, limit: int = Query(50, ge=1, le=100), auth=Depends(authenticate)):
        key, member, accounts = await _scope(auth, request, account_id)
        query_hash = fingerprint("mentions", account_id=str(account_id) if account_id else None,
            membership_id=str(member["id"]), membership_generation=member["access_generation"], unseen=unseen)
        query = _visible_mentions(auth, accounts, member["access_generation"])
        if unseen:
            query = query.where(ic.mention_receipts.c.seen_at.is_(None))
        if cursor:
            query = query.where(tuple_(ic.note_mentions.c.created_at, ic.note_mentions.c.id)
                < parse_cursor(cursor, query_hash))
        await _query_budget(auth.session)
        rows = list((await auth.session.execute(query.order_by(ic.note_mentions.c.created_at.desc(),
            ic.note_mentions.c.id.desc()).limit(limit+1))).mappings())
        await read_deadlines(auth, request, key, member)
        now = await auth.session.scalar(select(func.clock_timestamp()))
        rows = [row for row in rows if row["body_expires_at"] > now and row["body_purged_at"] is None]
        result = {"items": [{"id": str(row["id"]), "account_id": str(row["account_id"]),
            "conversation_id": str(row["conversation_id"]), "note_id": str(row["note_id"]),
            "note_version": row["version"], "preview": row["body"][:240],
            "seen_at": row["seen_at"].isoformat() if row["seen_at"] else None,
            "created_at": row["created_at"].isoformat()} for row in rows[:limit]],
            "has_more": len(rows) > limit,
            "next_cursor": page_cursor(rows[limit-1], query_hash) if len(rows) > limit else None}
        return result

    @routes.post("/v1/inbox-mentions/{mention_id}/seen")
    async def seen(mention_id: UUID, body: SeenRequest, request: Request, auth=Depends(authenticate)):
        require_cookie(auth)
        auth.require("inbox:write")
        located = (await auth.session.execute(select(ic.note_mentions).where(
            ic.note_mentions.c.tenant_id == auth.tenant_id, ic.note_mentions.c.id == mention_id,
            ic.note_mentions.c.account_id.in_(auth.account_ids),
            ic.note_mentions.c.target_membership_id == auth.membership_id,
            ic.note_mentions.c.target_user_id == auth.user_id))).mappings().first()
        if located is None:
            raise HTTPException(404, "not_found")
        receipt_id = await auth.session.scalar(select(ic.mention_receipts.c.id).where(
            ic.mention_receipts.c.tenant_id == auth.tenant_id, ic.mention_receipts.c.mention_id == mention_id,
            ic.mention_receipts.c.target_membership_id == auth.membership_id))
        async with mutation_context(auth, request, located["account_id"],
                conversation_id=located["conversation_id"],
                object_table=ic.mention_receipts if receipt_id else ic.notes,
                object_id=receipt_id or located["note_id"]) as ctx:
            row = (await ctx.session.execute(_visible_mentions(auth, [located["account_id"]],
                ctx.member["access_generation"])
                .where(ic.note_mentions.c.id == mention_id))).mappings().first()
            if row is None:
                raise HTTPException(404, "not_found")
            if row["seen_at"] is not None:
                stamp = row["seen_at"]
            else:
                await prepare_private_refresh(ctx, ("mentions",), personal=True)
                if receipt_id is None:
                    await reserve_resources(ctx, 0, {"markers": 1})
                    stamp = await ctx.session.scalar(select(func.clock_timestamp()))
                    await ctx.session.execute(insert(ic.mention_receipts).values(id=uuid4(),
                        tenant_id=auth.tenant_id, account_id=located["account_id"], mention_id=mention_id,
                        target_membership_id=ctx.member["id"], target_user_id=auth.user_id,
                        target_membership_generation=ctx.member["access_generation"],
                        seen_at=stamp, synthetic=ctx.synthetic))
                else:
                    await prepare_resources(ctx)
                    stamp = await ctx.session.scalar(select(func.clock_timestamp()))
                    await ctx.session.execute(update(ic.mention_receipts).where(
                        ic.mention_receipts.c.id == receipt_id, ic.mention_receipts.c.tenant_id == auth.tenant_id)
                        .values(seen_at=stamp))
            now = await ctx.session.scalar(select(func.clock_timestamp()))
            if row["body_expires_at"] <= now:
                raise HTTPException(404, "not_found")
            response = {"id": str(mention_id), "seen_at": stamp.isoformat()}
            await finish_change(ctx, content_expires_at=row["body_expires_at"], expiry_code="not_found")
            return response

    @routes.get("/v1/inbox-search")
    async def search(request: Request, q: str, account_id: UUID | None = None,
            scope: str = Query("all", pattern="^(messages|notes|all)$"), cursor: str | None = None,
            limit: int = Query(50, ge=1, le=50), auth=Depends(authenticate)):
        q = search_terms(q)
        key, member, accounts = await _scope(auth, request, account_id)
        query_hash = fingerprint("inbox_search", account_id=str(account_id) if account_id else None,
            scope=scope, q=q, membership_id=str(member["id"]), membership_generation=member["access_generation"])
        tsquery = func.plainto_tsquery(literal_column("'simple'::regconfig"), q)
        try:
            exact_id = UUID(q)
        except (ValueError, TypeError):
            exact_id = None
        sources = []
        if scope in ("messages", "all"):
            matches = m.messages.c.search_vector.op("@@")(tsquery)
            if exact_id:
                matches = or_(matches, m.messages.c.id == exact_id, m.messages.c.conversation_id == exact_id)
            sources.append(select(literal("message", String).label("kind"), m.messages.c.id,
                m.messages.c.account_id, m.messages.c.conversation_id, m.messages.c.created_at,
                m.messages.c.text.label("content"), cast(literal(None), ic.notes.c.version.type).label("note_version"),
                cast(literal(None), ic.note_revisions.c.body_expires_at.type).label("body_expires_at")).where(
                m.messages.c.tenant_id == auth.tenant_id, m.messages.c.account_id.in_(accounts), matches))
        if scope in ("notes", "all"):
            matches = ic.note_revisions.c.search_vector.op("@@")(tsquery)
            if exact_id:
                matches = or_(matches, ic.notes.c.id == exact_id, ic.notes.c.conversation_id == exact_id)
            sources.append(select(literal("note", String).label("kind"), ic.notes.c.id,
                ic.notes.c.account_id, ic.notes.c.conversation_id, ic.notes.c.created_at,
                ic.note_revisions.c.body.label("content"), ic.notes.c.version.label("note_version"),
                ic.note_revisions.c.body_expires_at).join(ic.note_revisions,
                (ic.note_revisions.c.tenant_id == ic.notes.c.tenant_id)
                & (ic.note_revisions.c.account_id == ic.notes.c.account_id)
                & (ic.note_revisions.c.conversation_id == ic.notes.c.conversation_id)
                & (ic.note_revisions.c.note_id == ic.notes.c.id)
                & (ic.note_revisions.c.version == ic.notes.c.version)).where(
                ic.notes.c.tenant_id == auth.tenant_id, ic.notes.c.account_id.in_(accounts),
                ic.notes.c.redacted_at.is_(None),
                ic.note_revisions.c.action != "redact", ic.note_revisions.c.body.is_not(None),
                ic.note_revisions.c.body_purged_at.is_(None),
                ic.note_revisions.c.body_expires_at > func.clock_timestamp(), matches))
        source = union_all(*sources).subquery() if len(sources) > 1 else sources[0].subquery()
        query = select(source)
        if cursor:
            query = query.where(tuple_(source.c.created_at, source.c.id, source.c.kind)
                < parse_cursor(cursor, query_hash, typed=True))
        await _query_budget(auth.session)
        rows = list((await auth.session.execute(query.order_by(source.c.created_at.desc(), source.c.id.desc(),
            source.c.kind.desc()).limit(limit+1))).mappings())
        await read_deadlines(auth, request, key, member)
        now = await auth.session.scalar(select(func.clock_timestamp()))
        rows = [row for row in rows if row["body_expires_at"] is None or row["body_expires_at"] > now]
        result = {"items": [{"kind": row["kind"], "id": str(row["id"]),
            "account_id": str(row["account_id"]), "conversation_id": str(row["conversation_id"]),
            "created_at": row["created_at"].isoformat(), "snippet": row["content"][:240],
            "note_version": row["note_version"]} for row in rows[:limit]], "has_more": len(rows) > limit,
            "next_cursor": page_cursor(rows[limit-1], query_hash, kind=rows[limit-1]["kind"])
                if len(rows) > limit else None}
        return result

    return routes
