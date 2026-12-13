"""Account-scoped contact history and explicit chat links."""
from datetime import datetime
from typing import Literal
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel, ConfigDict, Field, StrictInt
from sqlalchemy import column, func, select, table, text, tuple_

from . import conversation_models as cm
from .inbox import decode_cursor, encode_cursor, read_deadlines
from .inbox_catalog import catalog_read_scope, fingerprint
from .inbox_collaboration_core import finish_change, mutation_context, prepare_private_refresh
from .inbox_views import inbox_account_storage_scope
from .inbox_views_schema import CONTACT_LINKS, CONTACT_PROFILES, SCHEMA
from .management import record

_links = table("conversation_contact_links", column("tenant_id"), column("account_id"), column("conversation_id"),
               column("contact_id"), schema=SCHEMA)


class ContactLinkUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    contact_id: UUID | None
    expected_version: StrictInt = Field(ge=0, lt=9007199254740991)


class ContactLink(BaseModel):
    conversation_id: UUID
    contact_id: UUID | None
    version: int


class ContactHistoryItem(BaseModel):
    id: UUID
    destination_kind: Literal["chat", "user"]
    destination_id: str
    status: Literal["open", "resolved"]
    activity_at: datetime


class ContactHistoryPage(BaseModel):
    contact_id: UUID
    items: list[ContactHistoryItem]
    next_cursor: str | None


class DirectoryContact(BaseModel):
    id: UUID
    provider_user_id: str
    name: str


class ContactDirectory(BaseModel):
    items: list[DirectoryContact]
    has_more: bool


async def _installed(session):
    return await session.scalar(text(f"SELECT to_regclass('{CONTACT_LINKS}') IS NOT NULL"))


async def load_contact_link(auth, conversation):
    if conversation["destination_kind"] != "chat" or not await _installed(auth.session):
        return None
    row = (await auth.session.execute(text(f"""
        SELECT contact_id, version FROM {CONTACT_LINKS}
        WHERE tenant_id=:tenant AND account_id=:account AND conversation_id=:conversation
    """), {"tenant": auth.tenant_id, "account": conversation["account_id"],
           "conversation": conversation["id"]})).mappings().first()
    link = {"contact_id": None, "version": 0} if row is None else dict(row)
    return {**link, "can_edit": "inbox:manage" in auth.actions}


def _find_contact(tenant_id, account_id, contact_id):
    contacts = cm.contacts.c
    return select(cm.contacts).where(contacts.tenant_id == tenant_id, contacts.account_id == account_id,
                                    contacts.id == contact_id)


def router(authenticate):
    routes = APIRouter(prefix="/v1/accounts/{account_id}", tags=["Inbox contact history"])

    @routes.get("/inbox-contact-history/{contact_id}", response_model=ContactHistoryPage)
    async def history(account_id: UUID, contact_id: UUID, request: Request,
            cursor: str | None = None, limit: int = Query(30, ge=1, le=100), auth=Depends(authenticate)):
        key, member = await catalog_read_scope(auth, request, account_id)
        provider_id = await auth.session.scalar(
            _find_contact(auth.tenant_id, account_id, contact_id).with_only_columns(cm.contacts.c.provider_user_id))
        if provider_id is None:
            raise HTTPException(404, "not_found")

        conversation = cm.conversations.c
        account_scope = (conversation.tenant_id == auth.tenant_id, conversation.account_id == account_id)
        direct = select(conversation.id).where(*account_scope, conversation.destination_kind == "user",
            conversation.destination_id == provider_id, conversation.primary_contact_id == contact_id)
        matches = direct
        if await _installed(auth.session):
            link = _links.c
            matches = direct.union_all(select(link.conversation_id).where(
                link.tenant_id == auth.tenant_id, link.account_id == account_id, link.contact_id == contact_id))
        activity = func.coalesce(conversation.last_activity_at, conversation.created_at)
        query = select(conversation.id, conversation.destination_kind, conversation.destination_id,
            conversation.status, conversation.last_activity_at, conversation.created_at).where(
                *account_scope, conversation.id.in_(matches))
        query_hash = fingerprint("contact_history", tenant=str(auth.tenant_id), account=str(account_id),
            contact=str(contact_id), membership=str(member["id"]), generation=member["access_generation"])
        if cursor is not None:
            stamp, identifier = decode_cursor(cursor, query_hash)
            query = query.where(tuple_(activity, conversation.id) < tuple_(stamp, identifier))
        rows = (await auth.session.execute(query.order_by(activity.desc(), conversation.id.desc())
            .limit(limit + 1))).mappings().all()
        await read_deadlines(auth, request, key, member)
        return {"contact_id": contact_id, "items": [
            {"id": row["id"], "destination_kind": row["destination_kind"], "destination_id": row["destination_id"],
             "status": row["status"], "activity_at": row["last_activity_at"] or row["created_at"]}
            for row in rows[:limit]
        ], "next_cursor": encode_cursor(rows[limit - 1], query_hash) if len(rows) > limit else None}

    @routes.get("/inbox-contact-directory", response_model=ContactDirectory)
    async def directory(account_id: UUID, request: Request,
            q: str = Query(min_length=1, max_length=512), auth=Depends(authenticate)):
        auth.require("inbox:manage", account_id)
        key, member, manager = await inbox_account_storage_scope(auth, request, account_id, resource=CONTACT_PROFILES)
        if not manager:
            raise HTTPException(403, "action_not_allowed")
        query = q.strip()
        if not query or "\0" in query:
            raise HTTPException(422, "invalid_contact_query")
        prefix = query.replace("/", "//").replace("%", "/%").replace("_", "/_") + "%"
        rows = (await auth.session.execute(text(f"""
            SELECT c.id, c.provider_user_id, coalesce(p.name, '') AS name
            FROM public.contacts c LEFT JOIN {CONTACT_PROFILES} p
              ON (p.tenant_id, p.account_id, p.contact_id) = (c.tenant_id, c.account_id, c.id)
            WHERE c.tenant_id=:tenant AND c.account_id=:account
              AND (c.provider_user_id LIKE :prefix ESCAPE '/'
                   OR p.name COLLATE pg_catalog.pg_unicode_fast ILIKE :prefix ESCAPE '/')
            ORDER BY (c.provider_user_id = :query) DESC, c.provider_user_id, c.id
            LIMIT 21
        """), {"tenant": auth.tenant_id, "account": account_id, "prefix": prefix, "query": query})).mappings().all()
        await read_deadlines(auth, request, key, member)
        return {"items": rows[:20], "has_more": len(rows) > 20}

    @routes.put("/inbox-contact-links/{conversation_id}", response_model=ContactLink)
    async def update_link(account_id: UUID, conversation_id: UUID, body: ContactLinkUpdate, request: Request,
            auth=Depends(authenticate)):
        async with mutation_context(auth, request, account_id, conversation_id=conversation_id,
                action="inbox:manage") as ctx:
            if ctx.conversation["destination_kind"] != "chat":
                raise HTTPException(409, "contact_link_requires_chat")
            if not await _installed(ctx.session):
                raise HTTPException(503, "inbox_contact_links_not_installed")
            if body.contact_id is not None and not await ctx.session.scalar(
                    _find_contact(ctx.tenant_id, account_id, body.contact_id).with_only_columns(cm.contacts.c.id)):
                raise HTTPException(422, "contact_link_target_unavailable")

            await prepare_private_refresh(ctx, ("thread", "list"))
            await ctx.session.execute(text("SELECT set_config('app.conversation_contact_link_account', :account, true)"),
                                      {"account": str(account_id)})
            params = {**body.model_dump(), "tenant": ctx.tenant_id, "account": account_id,
                      "conversation": conversation_id}
            if body.expected_version == 0:
                statement = f"""
                    INSERT INTO {CONTACT_LINKS} (tenant_id, account_id, conversation_id, contact_id, version)
                    VALUES (:tenant, :account, :conversation, :contact_id, 1)
                    ON CONFLICT DO NOTHING RETURNING version
                """
            else:
                statement = f"""
                    UPDATE {CONTACT_LINKS} SET contact_id=:contact_id, version=version+1
                    WHERE tenant_id=:tenant AND account_id=:account AND conversation_id=:conversation
                        AND version=:expected_version
                    RETURNING version
                """
            version = await ctx.session.scalar(text(statement), params)
            if version is None:
                raise HTTPException(409, "contact_link_version_conflict")
            await record(auth, "conversation.contact_unlinked" if body.contact_id is None
                         else "conversation.contact_linked", conversation_id)
            await finish_change(ctx)
            return {"conversation_id": conversation_id, "contact_id": body.contact_id, "version": version}

    return routes
