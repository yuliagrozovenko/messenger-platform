"""Transfer work between account-scoped threads without changing provider addresses."""
from datetime import datetime
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel
from sqlalchemy import column, select, table, text, update

from . import conversation_models as cm, models as m
from .inbox import decode_cursor, encode_cursor, read_deadlines
from .inbox_catalog import catalog_read_scope, fingerprint
from .inbox_collaboration_core import finish_change, mutation_context, prepare_private_refresh
from .inbox_merges import MergeIntent, MergeTargets, find_targets
from .inbox_realtime import append_refresh, prepare_stream
from .inbox_snoozes import clear_snooze
from .inbox_views_schema import SCHEMA, TRANSFERS
from .management import record

_RELOAD = ("list", "thread", "attention", "presence")
_transfers = table("conversation_transfers", column("tenant_id"), column("target_account_id"), column("target_id"),
                   column("released_at"), schema=SCHEMA)


class TransferIntent(MergeIntent):
    target_account_id: UUID


class TransferReceipt(BaseModel):
    id: UUID
    source_id: UUID
    target_account_id: UUID
    target_id: UUID
    transferred_at: datetime


class TransferReference(BaseModel):
    account_id: UUID
    id: UUID


class TransferSources(BaseModel):
    items: list[TransferReference]
    next_cursor: str | None


async def transfers_installed(session):
    return await session.scalar(text(f"SELECT to_regclass('{TRANSFERS}') IS NOT NULL"))


async def _write_scope(session, source_account, target_account=None):
    await session.execute(text("""
        SELECT set_config('app.conversation_transfer_source', :source, true),
               set_config('app.conversation_transfer_target', :target, true)
    """), {"source": str(source_account), "target": str(target_account) if target_account else ""})


async def end_transfer(session, tenant_id, account_id, source_id, reason):
    if not await transfers_installed(session):
        return False
    await _write_scope(session, account_id)
    released = await session.scalar(text(f"""
        UPDATE {TRANSFERS} SET released_at=clock_timestamp(), release_reason=:reason
        WHERE tenant_id=:tenant AND source_account_id=:account AND source_id=:source AND released_at IS NULL
        RETURNING id
    """), {"tenant": tenant_id, "account": account_id, "source": source_id, "reason": reason})
    return released is not None


async def transfer_active(session, tenant_id, account_id, source_id):
    if not await transfers_installed(session):
        return False
    return await session.scalar(text(f"""
        SELECT EXISTS (SELECT 1 FROM {TRANSFERS}
            WHERE tenant_id=:tenant AND source_account_id=:account AND source_id=:source AND released_at IS NULL)
    """), {"tenant": tenant_id, "account": account_id, "source": source_id})


def received_transfer():
    transfer, conversation = _transfers.c, cm.conversations.c
    return select(transfer.target_id).where(transfer.tenant_id == conversation.tenant_id,
        transfer.target_account_id == conversation.account_id, transfer.target_id == conversation.id,
        transfer.released_at.is_(None)).exists()


async def transfer_summary(auth, conversation):
    if not await transfers_installed(auth.session):
        return None
    params = {"tenant": auth.tenant_id, "account": conversation["account_id"], "conversation": conversation["id"],
              "visible_accounts": auth.account_ids}
    incoming = (await auth.session.execute(text(f"""
        SELECT EXISTS (SELECT 1 FROM {TRANSFERS}
            WHERE tenant_id=:tenant AND target_account_id=:account AND target_id=:conversation
                AND released_at IS NULL) AS received,
            EXISTS (SELECT 1 FROM {TRANSFERS} t JOIN public.messenger_accounts a
                ON (a.tenant_id, a.id) = (t.tenant_id, t.source_account_id)
            WHERE t.tenant_id=:tenant AND t.target_account_id=:account AND t.target_id=:conversation
                AND t.released_at IS NULL AND (t.source_account_id=ANY(CAST(:visible_accounts AS uuid[])))
                AND a.status NOT IN ('deleting', 'deleted')) AS has_visible_sources
    """), params)).mappings().one()
    outgoing = (await auth.session.execute(text(f"""
        SELECT t.target_account_id AS account_id, t.target_id AS id,
            (t.target_account_id=ANY(CAST(:visible_accounts AS uuid[]))
                AND a.status NOT IN ('deleting', 'deleted')) AS visible
        FROM {TRANSFERS} t JOIN public.messenger_accounts a
            ON (a.tenant_id, a.id) = (t.tenant_id, t.target_account_id)
        WHERE t.tenant_id=:tenant AND t.source_account_id=:account AND t.source_id=:conversation
            AND t.released_at IS NULL
    """), params)).mappings().first()
    return {
        **incoming, "sent": outgoing is not None,
        "target": {"account_id": outgoing["account_id"], "id": outgoing["id"]} if outgoing and outgoing["visible"] else None,
        "can_transfer": conversation["status"] == "open" and conversation["control_version"] < 9007199254740991
            and outgoing is None and "inbox:manage" in auth.actions
            and any(identifier != conversation["account_id"] for identifier in auth.account_ids),
    }


def _conversation(tenant_id, account_id, identifier):
    row = cm.conversations.c
    return select(cm.conversations).where(row.tenant_id == tenant_id, row.account_id == account_id, row.id == identifier)


def _receipt(row):
    return {key: row[key] for key in ("id", "source_id", "target_account_id", "target_id", "transferred_at")}


def router(authenticate):
    routes = APIRouter(prefix="/v1/accounts/{account_id}", tags=["Inbox conversation transfers"])

    @routes.get("/inbox-transfer-targets/{source_id}", response_model=MergeTargets)
    async def targets(account_id: UUID, source_id: UUID, target_account_id: UUID, request: Request,
            q: str = Query("", max_length=512), auth=Depends(authenticate)):
        if target_account_id == account_id:
            raise HTTPException(422, "transfer_requires_other_account")
        key, member = await catalog_read_scope(auth, request, account_id, action="inbox:manage")
        auth.require("inbox:manage", target_account_id)
        target_status = await auth.session.scalar(select(m.accounts.c.status).where(
            m.accounts.c.tenant_id == auth.tenant_id, m.accounts.c.id == target_account_id))
        if target_status is None or target_status in ("deleting", "deleted"):
            raise HTTPException(404, "not_found")
        if target_status == "suspended":
            raise HTTPException(409, "account_state_conflict")
        source = (await auth.session.execute(_conversation(auth.tenant_id, account_id, source_id))).mappings().first()
        if source is None:
            raise HTTPException(404, "not_found")
        result = await find_targets(auth, target_account_id, source_id, source["synthetic"], q)
        await read_deadlines(auth, request, key, member)
        return result

    @routes.get("/inbox-transfers/{conversation_id}/sources", response_model=TransferSources)
    async def sources(account_id: UUID, conversation_id: UUID, request: Request,
            cursor: str | None = None, limit: int = Query(30, ge=1, le=100), auth=Depends(authenticate)):
        key, member = await catalog_read_scope(auth, request, account_id)
        if not await auth.session.scalar(_conversation(auth.tenant_id, account_id, conversation_id)
                                         .with_only_columns(cm.conversations.c.id)):
            raise HTTPException(404, "not_found")
        if not await transfers_installed(auth.session):
            return {"items": [], "next_cursor": None}
        query_hash = fingerprint("transfer_sources", tenant=str(auth.tenant_id), account=str(account_id),
            target=str(conversation_id), member=str(member["id"]), generation=member["access_generation"],
            visible=sorted(map(str, auth.account_ids)))
        params = {"tenant": auth.tenant_id, "account": account_id, "target": conversation_id, "limit": limit + 1,
                  "visible_accounts": auth.account_ids}
        boundary = ""
        if cursor is not None:
            params["stamp"], params["cursor_id"] = decode_cursor(cursor, query_hash)
            boundary = "AND (t.transferred_at, t.source_id) < (:stamp, :cursor_id)"
        rows = (await auth.session.execute(text(f"""
            SELECT t.source_account_id AS account_id, t.source_id AS id, t.transferred_at
            FROM {TRANSFERS} t JOIN public.messenger_accounts a
                ON (a.tenant_id, a.id) = (t.tenant_id, t.source_account_id)
            WHERE t.tenant_id=:tenant AND t.target_account_id=:account AND t.target_id=:target
                AND t.released_at IS NULL AND t.source_account_id=ANY(CAST(:visible_accounts AS uuid[]))
                AND a.status NOT IN ('deleting', 'deleted') {boundary}
            ORDER BY t.transferred_at DESC, t.source_id DESC LIMIT :limit
        """), params)).mappings().all()
        await read_deadlines(auth, request, key, member)
        next_cursor = None
        if len(rows) > limit:
            last = rows[limit - 1]
            next_cursor = encode_cursor({"last_activity_at": last["transferred_at"], "id": last["id"]}, query_hash)
        return {"items": rows[:limit], "next_cursor": next_cursor}

    @routes.post("/inbox-transfers/{source_id}", response_model=TransferReceipt, status_code=201)
    async def transfer(account_id: UUID, source_id: UUID, body: TransferIntent, request: Request,
            auth=Depends(authenticate)):
        if account_id == body.target_account_id:
            raise HTTPException(422, "transfer_requires_other_account")
        async with mutation_context(auth, request, account_id, conversation_id=source_id,
                action="inbox:manage", other_account_ids=(body.target_account_id,)) as ctx:
            if not await transfers_installed(ctx.session):
                raise HTTPException(503, "inbox_transfers_not_installed")
            params = {**body.model_dump(), "tenant": ctx.tenant_id, "source_account_id": account_id,
                      "source_id": source_id, "actor_user_id": auth.user_id, "actor_membership_id": ctx.member["id"]}
            receipt = (await ctx.session.execute(text(f"""
                SELECT id, source_id, target_account_id, target_id, source_version, source_inbound_sequence,
                       target_version, actor_user_id, actor_membership_id, transferred_at
                FROM {TRANSFERS}
                WHERE tenant_id=:tenant AND source_account_id=:source_account_id AND id=:id
            """), params)).mappings().first()
            if receipt is not None:
                await read_deadlines(auth, request, None, ctx.member)
                if any(value != params[name] for name, value in receipt.items() if name != "transferred_at"):
                    raise HTTPException(409, "transfer_idempotency_conflict")
                return _receipt(receipt)
            if any(account["status"] == "suspended" for account in ctx.accounts.values()):
                raise HTTPException(409, "account_state_conflict")
            target = (await ctx.session.execute(_conversation(ctx.tenant_id, body.target_account_id, body.target_id)
                .with_for_update(key_share=True))).mappings().first()
            if target is None:
                raise HTTPException(404, "not_found")
            if (ctx.conversation["control_version"] != body.source_version
                    or ctx.conversation["last_inbound_live_sequence"] != body.source_inbound_sequence
                    or target["control_version"] != body.target_version):
                raise HTTPException(409, "transfer_version_conflict")
            if ctx.conversation["status"] != "open" or target["status"] != "open" or target["synthetic"] != ctx.synthetic:
                raise HTTPException(409, "transfer_conversation_unavailable")

            await prepare_private_refresh(ctx, _RELOAD)
            target_stream = await prepare_stream(ctx.session, ctx.tenant_id, body.target_account_id,
                                                 synthetic=target["synthetic"])
            await _write_scope(ctx.session, account_id, body.target_account_id)
            receipt = (await ctx.session.execute(text(f"""
                INSERT INTO {TRANSFERS} (tenant_id, source_account_id, id, source_id, target_account_id, target_id,
                    source_version, source_inbound_sequence, target_version, actor_user_id, actor_membership_id)
                VALUES (:tenant, :source_account_id, :id, :source_id, :target_account_id, :target_id,
                    :source_version, :source_inbound_sequence, :target_version, :actor_user_id, :actor_membership_id)
                RETURNING id, source_id, target_account_id, target_id, transferred_at
            """), params)).mappings().one()
            await ctx.session.execute(update(cm.conversations).where(cm.conversations.c.tenant_id == ctx.tenant_id,
                cm.conversations.c.account_id == account_id, cm.conversations.c.id == source_id)
                .values(status="resolved", control_version=body.source_version + 1))
            await clear_snooze(ctx.session, ctx.tenant_id, account_id, source_id)
            await clear_snooze(ctx.session, ctx.tenant_id, body.target_account_id, body.target_id)
            await record(auth, "conversation.transferred", source_id)
            await append_refresh(ctx.session, target_stream, _RELOAD)
            await finish_change(ctx)
            return _receipt(receipt)

    return routes
