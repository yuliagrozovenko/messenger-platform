"""Support-side conversation merges preserve original provider destinations and transcripts."""
from datetime import datetime
from typing import Literal
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel, ConfigDict, Field, StrictInt
from sqlalchemy import select, text, update

from . import conversation_models as cm
from .inbox import decode_cursor, encode_cursor, read_deadlines
from .inbox_catalog import catalog_read_scope, fingerprint
from .inbox_collaboration_core import finish_change, mutation_context, prepare_private_refresh
from .inbox_snoozes import clear_snooze
from .inbox_views_schema import MERGES
from .management import record

_MAX_VERSION = 9007199254740991


class MergeIntent(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: UUID
    target_id: UUID
    source_version: StrictInt = Field(ge=1, lt=_MAX_VERSION)
    source_inbound_sequence: StrictInt = Field(ge=0, le=_MAX_VERSION)
    target_version: StrictInt = Field(ge=1, le=_MAX_VERSION)


class MergeReceipt(BaseModel):
    id: UUID
    source_id: UUID
    target_id: UUID
    merged_at: datetime


class MergeSource(BaseModel):
    id: UUID
    destination_kind: Literal["chat", "user"]
    destination_id: str
    merged_at: datetime


class MergeSources(BaseModel):
    items: list[MergeSource]
    next_cursor: str | None


class MergeTarget(BaseModel):
    id: UUID
    destination_kind: Literal["chat", "user"]
    destination_id: str
    control_version: int


class MergeTargets(BaseModel):
    items: list[MergeTarget]
    has_more: bool


async def _installed(session):
    return await session.scalar(text(f"SELECT to_regclass('{MERGES}') IS NOT NULL"))


async def _write_scope(session, account_id):
    await session.execute(text("SELECT set_config('app.conversation_merge_account', :account, true)"),
                          {"account": str(account_id)})


async def end_merge(session, tenant_id, account_id, source_id, reason):
    """Caller owns the account mutex and the source. Keep the durable merge receipt."""
    if not await _installed(session):
        return False
    await _write_scope(session, account_id)
    released = await session.scalar(text(f"""
        UPDATE {MERGES} SET released_at=clock_timestamp(), release_reason=:reason
        WHERE tenant_id=:tenant AND account_id=:account AND source_id=:source AND released_at IS NULL
        RETURNING id
    """), {"tenant": tenant_id, "account": account_id, "source": source_id, "reason": reason})
    return released is not None


async def _active_links(session, tenant_id, account_id, conversation_id):
    return (await session.execute(text(f"""
        SELECT (SELECT target_id FROM {MERGES} WHERE tenant_id=:tenant AND account_id=:account
            AND source_id=:id AND released_at IS NULL) AS merged_into,
            EXISTS (SELECT 1 FROM {MERGES} WHERE tenant_id=:tenant AND account_id=:account
            AND target_id=:id AND released_at IS NULL) AS has_sources
    """), {"tenant": tenant_id, "account": account_id, "id": conversation_id})).mappings().one()


async def merge_summary(auth, conversation):
    if not await _installed(auth.session):
        return None
    links = await _active_links(auth.session, auth.tenant_id, conversation["account_id"], conversation["id"])
    return {**links, "can_merge": "inbox:manage" in auth.actions and conversation["control_version"] < _MAX_VERSION
            and links["merged_into"] is None and not links["has_sources"]}


def _conversation(tenant_id, account_id, identifier):
    row = cm.conversations.c
    return select(cm.conversations).where(row.tenant_id == tenant_id, row.account_id == account_id, row.id == identifier)


def _receipt(row):
    return {name: row[name] for name in ("id", "source_id", "target_id", "merged_at")}


async def find_targets(auth, account_id, source_id, synthetic, q):
    if "\0" in q:
        raise HTTPException(422, "invalid_conversation_query")
    prefix = q.strip().replace("/", "//").replace("%", "/%").replace("_", "/_") + "%"
    rows = (await auth.session.execute(text("""
        SELECT id, destination_kind, destination_id, control_version
        FROM public.conversations
        WHERE tenant_id=:tenant AND account_id=:account AND id<>:source AND status='open'
            AND synthetic=:synthetic AND destination_id LIKE :prefix ESCAPE '/'
        ORDER BY coalesce(last_activity_at, created_at) DESC, id DESC
        LIMIT 21
    """), {"tenant": auth.tenant_id, "account": account_id, "source": source_id,
           "synthetic": synthetic, "prefix": prefix})).mappings().all()
    return {"items": rows[:20], "has_more": len(rows) > 20}


def router(authenticate):
    routes = APIRouter(prefix="/v1/accounts/{account_id}", tags=["Inbox conversation merges"])

    @routes.get("/inbox-merge-targets/{source_id}", response_model=MergeTargets)
    async def targets(account_id: UUID, source_id: UUID, request: Request,
            q: str = Query("", max_length=512), auth=Depends(authenticate)):
        key, member = await catalog_read_scope(auth, request, account_id, action="inbox:manage")
        source = (await auth.session.execute(_conversation(auth.tenant_id, account_id, source_id))).mappings().first()
        if source is None:
            raise HTTPException(404, "not_found")
        result = await find_targets(auth, account_id, source_id, source["synthetic"], q)
        await read_deadlines(auth, request, key, member)
        return result

    @routes.get("/inbox-merges/{conversation_id}/sources", response_model=MergeSources)
    async def sources(account_id: UUID, conversation_id: UUID, request: Request,
            cursor: str | None = None, limit: int = Query(30, ge=1, le=100), auth=Depends(authenticate)):
        key, member = await catalog_read_scope(auth, request, account_id)
        if not await auth.session.scalar(_conversation(auth.tenant_id, account_id, conversation_id)
                                         .with_only_columns(cm.conversations.c.id)):
            raise HTTPException(404, "not_found")
        if not await _installed(auth.session):
            return {"items": [], "next_cursor": None}
        query_hash = fingerprint("merge_sources", tenant=str(auth.tenant_id), account=str(account_id),
            target=str(conversation_id), member=str(member["id"]), generation=member["access_generation"])
        params = {"tenant": auth.tenant_id, "account": account_id, "target": conversation_id, "limit": limit + 1}
        boundary = ""
        if cursor is not None:
            params["stamp"], params["cursor_id"] = decode_cursor(cursor, query_hash)
            boundary = "AND (merges.merged_at, merges.id) < (:stamp, :cursor_id)"
        rows = (await auth.session.execute(text(f"""
            SELECT merges.id AS merge_id, merges.merged_at, c.id, c.destination_kind, c.destination_id
            FROM {MERGES} merges JOIN public.conversations c
                ON (c.tenant_id, c.account_id, c.id) = (merges.tenant_id, merges.account_id, merges.source_id)
            WHERE merges.tenant_id=:tenant AND merges.account_id=:account AND merges.target_id=:target
                AND merges.released_at IS NULL {boundary}
            ORDER BY merges.merged_at DESC, merges.id DESC LIMIT :limit
        """), params)).mappings().all()
        await read_deadlines(auth, request, key, member)
        next_cursor = None
        if len(rows) > limit:
            last = rows[limit - 1]
            next_cursor = encode_cursor({"last_activity_at": last["merged_at"], "id": last["merge_id"]}, query_hash)
        return {"items": rows[:limit], "next_cursor": next_cursor}

    @routes.post("/inbox-merges/{source_id}", response_model=MergeReceipt, status_code=201)
    async def merge(account_id: UUID, source_id: UUID, body: MergeIntent, request: Request,
            auth=Depends(authenticate)):
        async with mutation_context(auth, request, account_id, conversation_id=source_id,
                action="inbox:manage") as ctx:
            if not await _installed(ctx.session):
                raise HTTPException(503, "inbox_merges_not_installed")
            params = {**body.model_dump(), "tenant": ctx.tenant_id, "account": account_id,
                      "source_id": source_id, "actor_user_id": auth.user_id, "actor_membership_id": ctx.member["id"]}
            receipt = (await ctx.session.execute(text(f"""
                SELECT id, source_id, target_id, source_version, source_inbound_sequence, target_version,
                       actor_user_id, actor_membership_id, merged_at
                FROM {MERGES} WHERE tenant_id=:tenant AND account_id=:account AND id=:id
            """), params)).mappings().first()
            if receipt is not None:
                await read_deadlines(auth, request, None, ctx.member)
                if any(value != params[name] for name, value in receipt.items() if name != "merged_at"):
                    raise HTTPException(409, "merge_idempotency_conflict")
                return _receipt(receipt)

            if body.target_id == source_id:
                raise HTTPException(422, "merge_same_conversation")
            if ctx.account["status"] == "suspended":
                raise HTTPException(409, "account_state_conflict")
            target = (await ctx.session.execute(_conversation(ctx.tenant_id, account_id, body.target_id)
                .with_for_update(key_share=True))).mappings().first()
            if target is None:
                raise HTTPException(404, "not_found")
            if (ctx.conversation["control_version"] != body.source_version
                    or ctx.conversation["last_inbound_live_sequence"] != body.source_inbound_sequence
                    or target["control_version"] != body.target_version):
                raise HTTPException(409, "merge_version_conflict")
            if target["status"] != "open" or target["synthetic"] != ctx.synthetic:
                raise HTTPException(409, "merge_target_unavailable")
            links = await _active_links(ctx.session, ctx.tenant_id, account_id, source_id)
            from .inbox_transfers import transfer_active
            if (links["merged_into"] is not None or links["has_sources"]
                    or await transfer_active(ctx.session, ctx.tenant_id, account_id, source_id)):
                raise HTTPException(409, "merge_source_unavailable")

            await prepare_private_refresh(ctx, ("list", "thread", "attention", "presence"))
            await _write_scope(ctx.session, account_id)
            receipt = (await ctx.session.execute(text(f"""
                INSERT INTO {MERGES} (tenant_id, account_id, id, source_id, target_id, source_version,
                    source_inbound_sequence, target_version, actor_user_id, actor_membership_id)
                VALUES (:tenant, :account, :id, :source_id, :target_id, :source_version,
                    :source_inbound_sequence, :target_version, :actor_user_id, :actor_membership_id)
                RETURNING id, source_id, target_id, merged_at
            """), params)).mappings().one()
            await ctx.session.execute(update(cm.conversations).where(cm.conversations.c.tenant_id == ctx.tenant_id,
                cm.conversations.c.account_id == account_id, cm.conversations.c.id == source_id)
                .values(status="resolved", control_version=body.source_version + 1))
            await clear_snooze(ctx.session, ctx.tenant_id, account_id, source_id)
            await record(auth, "conversation.merged", source_id)
            await finish_change(ctx)
            return _receipt(receipt)

    return routes
