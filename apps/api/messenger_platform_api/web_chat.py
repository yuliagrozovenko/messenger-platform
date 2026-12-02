"""Hosted customer chat, scoped to a publication and an opaque visitor cookie."""
import hmac
import re
import secrets
from datetime import datetime, timedelta
from typing import Literal
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from pydantic import BaseModel, ConfigDict, Field, StrictInt, field_validator
from sqlalchemy import func, insert, or_, select, text

from . import models as m
from .db import tenant_session
from .identity import digest, require_origin
from .inbox import allocate_message_link, ensure_conversation, read_deadlines
from .inbox_catalog import bounded_text, catalog_read_scope
from .inbox_collaboration_core import finish_change, mutation_context, prepare_private_refresh
from .inbox_realtime import append_refresh, prepare_stream
from .inbox_views_schema import WEB_CHAT_REQUESTS, WEB_CHAT_SESSIONS, WEB_CHAT_SITES
from .management import record
from .provider_inbox import publish_event
from .web_chat_feedback import VisitorFeedback, feedback_offer

_COOKIE = "mp_web_chat"
_LIFETIME = timedelta(days=7)
_VISITOR_TOKEN = re.compile(r"[0-9a-f]{32}\.[a-zA-Z0-9_-]{43}")
_REQUEST_LIMIT = 20
_MESSAGE_PAGE = 100


class WebChatUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    enabled: bool
    expected_version: StrictInt = Field(ge=0, lt=9007199254740991)


class WebChatState(BaseModel):
    publication_id: UUID | None
    version: int
    ready: bool


class VisitorSend(BaseModel):
    model_config = ConfigDict(extra="forbid")
    message_id: UUID
    text: str = Field(max_length=4000)

    @field_validator("text")
    @classmethod
    def clean_text(cls, value):
        return bounded_text(value, characters=4000, octets=16000).strip()


class VisitorMessage(BaseModel):
    id: UUID
    direction: Literal["inbound", "outbound"]
    text: str
    created_at: datetime


class VisitorThread(BaseModel):
    title: str
    visitor: bool
    items: list[VisitorMessage]
    feedback: VisitorFeedback | None = None
    status: Literal["open", "resolved"] | None = None
    next_before_sequence: int | None = None


class VisitorRequestSummary(BaseModel):
    id: UUID
    status: Literal["open", "resolved"]
    subject: str
    updated_at: datetime


class VisitorRequests(BaseModel):
    title: str
    visitor: bool
    items: list[VisitorRequestSummary]
    can_create: bool


class VisitorRequestCreated(BaseModel):
    id: UUID


def web_chat_synthetic(settings):
    return settings.environment in {"development", "test"}


async def web_chat_installed(session):
    return await session.scalar(text(f"SELECT to_regclass('{WEB_CHAT_SITES}') IS NOT NULL"))


async def web_chat_requests_installed(session):
    return await session.scalar(text(f"SELECT to_regclass('{WEB_CHAT_REQUESTS}') IS NOT NULL"))


async def _write_scope(session, account_id):
    await session.execute(text("SELECT set_config('app.web_chat_account', :account, true)"), {"account": str(account_id)})


def web_chat_account_query(tenant_id, account_id):
    return select(m.accounts).where(m.accounts.c.tenant_id == tenant_id, m.accounts.c.id == account_id,
                                     m.accounts.c.connector_type == "web_chat")


async def _settings(session, tenant_id, account_id):
    return (await session.execute(text(f"""
        SELECT publication_id, generation, version FROM {WEB_CHAT_SITES}
        WHERE tenant_id=:tenant AND account_id=:account
    """), {"tenant": tenant_id, "account": account_id})).mappings().first()


async def active_web_chat_site(session, workspace, account, publication, *, write=False):
    query = web_chat_account_query(workspace, account)
    query = query.with_for_update(key_share=True) if write else query.with_for_update(read=True)
    row = (await session.execute(query)).mappings().first()
    if row is None or row["status"] != "connected" or not await web_chat_installed(session):
        raise HTTPException(404, "web_chat_unavailable")
    site = await _settings(session, workspace, account)
    if site is None or site["publication_id"] != publication or site["generation"] != row["generation"]:
        raise HTTPException(404, "web_chat_unavailable")
    return row


async def web_chat_visitor(session, request, params):
    cookie = request.cookies.get(_COOKIE, "")
    if not _VISITOR_TOKEN.fullmatch(cookie):
        return None
    row = (await session.execute(text(f"""
        SELECT id, verifier FROM {WEB_CHAT_SESSIONS}
        WHERE tenant_id=:tenant AND account_id=:account AND publication_id=:publication AND id=:id
            AND expires_at>statement_timestamp()
    """), {**params, "id": UUID(cookie.split(".", 1)[0])})).mappings().first()
    return row["id"] if row is not None and hmac.compare_digest(row["verifier"], digest(cookie)) else None


async def web_chat_request_destination(session, params, visitor, request_id):
    if request_id is None or request_id == visitor:
        return visitor
    if await web_chat_requests_installed(session) and await session.scalar(text(f"""
        SELECT 1 FROM {WEB_CHAT_REQUESTS}
        WHERE tenant_id=:tenant AND account_id=:account AND id=:id AND visitor_id=:visitor
    """), {**params, "id": request_id, "visitor": visitor}):
        return request_id
    raise HTTPException(404, "web_chat_request_unavailable")


async def web_chat_target_available(session, account, destination_kind, destination_id):
    if account["status"] != "connected" or destination_kind != "chat" or not await web_chat_installed(session):
        return False
    try:
        target = UUID(destination_id)
    except ValueError:
        return False
    if str(target) != destination_id:
        return False
    bindings = {"tenant": account["tenant_id"], "account": account["id"], "target": target,
                "generation": account["generation"]}
    active_sessions = f"""
        FROM {WEB_CHAT_SESSIONS} s JOIN {WEB_CHAT_SITES} p USING (tenant_id, account_id, publication_id)
        WHERE s.tenant_id=:tenant AND s.account_id=:account AND p.generation=:generation
            AND s.expires_at>statement_timestamp()
    """
    if await session.scalar(text(f"SELECT 1 {active_sessions} AND s.id=:target"), bindings):
        return True
    if not await web_chat_requests_installed(session):
        return False
    return bool(await session.scalar(text(f"""
        SELECT 1 {active_sessions} AND s.id=(
            SELECT visitor_id FROM {WEB_CHAT_REQUESTS} WHERE tenant_id=:tenant AND account_id=:account AND id=:target
        )
    """), bindings))


def _message_view(row):
    return VisitorMessage(id=row["id"], direction=row["direction"], text=row["text"], created_at=row["created_at"])


def _visitor_messages(workspace, account, destination):
    return select(m.messages).where(m.messages.c.tenant_id == workspace, m.messages.c.account_id == account,
        m.messages.c.destination_kind == "chat", m.messages.c.destination_id == str(destination), m.messages.c.source == "live")


def _public_messages(workspace, account, destination):
    return _visitor_messages(workspace, account, destination).where(or_(m.messages.c.direction == "inbound",
        m.messages.c.reply_confirmed_at.is_not(None)))


async def _original_inbound(session, params, destination, body):
    row = (await session.execute(_visitor_messages(params["tenant"], params["account"], destination).where(
        m.messages.c.direction == "inbound", m.messages.c.provider_message_id == f"web:{body.message_id}"
    ))).mappings().first()
    if row is not None and row["text"] != body.text:
        raise HTTPException(409, "idempotency_conflict")
    return row


async def _charge_visitor_message(session, params, visitor):
    await _write_scope(session, params["account"])
    for table, condition, duration, cap in (
        (WEB_CHAT_SITES, "", "1 hour", 300),
        (WEB_CHAT_SESSIONS, "AND id=:visitor", "1 minute", 30),
    ):
        reset = f"(inbound_window IS NULL OR inbound_window<=statement_timestamp()-interval '{duration}')"
        accepted = await session.scalar(text(f"""
            UPDATE {table} SET inbound_window=CASE WHEN {reset} THEN statement_timestamp() ELSE inbound_window END,
                inbound_count=CASE WHEN {reset} THEN 1 ELSE inbound_count+1 END
            WHERE tenant_id=:tenant AND account_id=:account {condition}
                AND ({reset} OR inbound_count<{cap}) RETURNING 1
        """), {**params, "visitor": visitor})
        if accepted is None:
            raise HTTPException(429, "web_chat_rate_limit", headers={"Retry-After": "60"})


async def _append_inbound(session, site, params, visitor, destination, body, settings):
    await _charge_visitor_message(session, params, visitor)
    workspace, account = params["tenant"], params["account"]
    synthetic = web_chat_synthetic(settings)
    chat_id = str(destination)
    provider_id = f"web:{body.message_id}"
    conversation = await ensure_conversation(session, tenant_id=workspace, account_id=account,
        destination_kind="chat", destination_id=chat_id, synthetic=synthetic, authenticated_incoming=True)
    realtime = await prepare_stream(session, workspace, account, synthetic=synthetic)
    linkage = await allocate_message_link(session, conversation, direction="inbound",
                                          incoming_text=body.text, reopen_resolved=True)
    message = (await session.execute(insert(m.messages).values(id=uuid4(), tenant_id=workspace,
        account_id=account, actor_origin="external_contact", direction="inbound", chat_id=chat_id,
        destination_kind="chat", destination_id=chat_id, synthetic=synthetic, text=body.text,
        status="received", provider_message_id=provider_id, **linkage).returning(m.messages))).mappings().one()
    await publish_event(session, message, generation=site["generation"], event_type="message.received",
        occurred_at=message["created_at"], payload={"message_id": str(message["id"]), "provider_message_id": provider_id,
            "destination": {"chat_id": chat_id}, "content": {"type": "text", "text": body.text},
            "direction": "inbound", "source": "live"})
    await append_refresh(session, realtime, ("list", "thread", "attention"))
    return _message_view(message)


def router(authenticate):
    routes = APIRouter(tags=["Web chat"])

    @routes.get("/v1/accounts/{account_id}/web-chat", response_model=WebChatState)
    async def get_settings(account_id: UUID, request: Request, auth=Depends(authenticate)):
        key, member = await catalog_read_scope(auth, request, account_id, action="inbox:manage")
        account = (await auth.session.execute(web_chat_account_query(auth.tenant_id, account_id))).mappings().first()
        if account is None:
            raise HTTPException(404, "web_chat_unavailable")
        installed = await web_chat_installed(auth.session)
        row = await _settings(auth.session, auth.tenant_id, account_id) if installed else None
        ready = installed and account["status"] == "connected"
        published = row["publication_id"] if ready and row and row["generation"] == account["generation"] else None
        await read_deadlines(auth, request, key, member)
        return WebChatState(publication_id=published, version=row["version"] if row else 0, ready=ready)

    @routes.put("/v1/accounts/{account_id}/web-chat", response_model=WebChatState)
    async def save_settings(account_id: UUID, body: WebChatUpdate, request: Request, auth=Depends(authenticate)):
        async with mutation_context(auth, request, account_id, action="inbox:manage") as ctx:
            if ctx.account["connector_type"] != "web_chat":
                raise HTTPException(404, "web_chat_unavailable")
            if not await web_chat_installed(ctx.session):
                raise HTTPException(503, "web_chat_not_installed")
            ready = ctx.account["status"] == "connected"
            if body.enabled and not ready:
                raise HTTPException(409, "web_chat_account_not_ready")
            current = await _settings(ctx.session, ctx.tenant_id, account_id)
            if body.expected_version != (current["version"] if current else 0):
                raise HTTPException(409, "web_chat_version_conflict")
            generation = ctx.account["generation"]
            publication = None
            if body.enabled:
                publication = current["publication_id"] if current and current["generation"] == generation else None
                publication = publication or uuid4()
            await prepare_private_refresh(ctx, ("catalog", "thread", "presence"))
            await _write_scope(ctx.session, account_id)
            version = body.expected_version + 1
            await ctx.session.execute(text(f"""
                INSERT INTO {WEB_CHAT_SITES} (tenant_id, account_id, publication_id, generation, version)
                VALUES (:tenant, :account, :publication, :generation, :version)
                ON CONFLICT (tenant_id, account_id) DO UPDATE SET publication_id=excluded.publication_id,
                    generation=excluded.generation, version=excluded.version
            """), {"tenant": ctx.tenant_id, "account": account_id, "publication": publication,
                   "generation": generation, "version": version})
            await record(auth, "web_chat.published" if body.enabled else "web_chat.unpublished", account_id)
            await finish_change(ctx)
            return WebChatState(publication_id=publication, version=version, ready=ready)

    base = "/v1/web-chat/{workspace}/{account}/{publication}"

    @routes.get(base + "/requests", response_model=VisitorRequests)
    async def guest_requests(workspace: UUID, account: UUID, publication: UUID, request: Request):
        async with tenant_session(request.app.state.engine, workspace) as session:
            site = await active_web_chat_site(session, workspace, account, publication)
            if not await web_chat_requests_installed(session):
                raise HTTPException(503, "web_chat_requests_not_installed")
            params = {"tenant": workspace, "account": account, "publication": publication}
            visitor = await web_chat_visitor(session, request, params)
            if visitor is None:
                return VisitorRequests(title=site["name"], visitor=False, items=[], can_create=True)
            rows = (await session.execute(text(f"""
                WITH targets AS (
                    SELECT CAST(:visitor AS uuid) AS id
                    UNION ALL SELECT id FROM {WEB_CHAT_REQUESTS}
                    WHERE tenant_id=:tenant AND account_id=:account AND visitor_id=:visitor
                )
                SELECT target.id, c.status, first_inbound.subject, public_message.created_at AS updated_at
                FROM targets target JOIN public.conversations c
                    ON c.tenant_id=:tenant AND c.account_id=:account AND c.destination_kind='chat'
                    AND c.destination_id=CAST(target.id AS text) AND c.last_inbound_live_sequence>0
                JOIN LATERAL (
                    SELECT left(text, 100) AS subject FROM public.messages
                    WHERE tenant_id=:tenant AND account_id=:account AND conversation_id=c.id
                        AND source='live' AND direction='inbound'
                    ORDER BY conversation_sequence LIMIT 1
                ) first_inbound ON true
                JOIN LATERAL (
                    SELECT created_at FROM public.messages
                    WHERE tenant_id=:tenant AND account_id=:account AND conversation_id=c.id AND source='live'
                        AND (direction='inbound' OR reply_confirmed_at IS NOT NULL)
                    ORDER BY conversation_sequence DESC LIMIT 1
                ) public_message ON true
                ORDER BY updated_at DESC, target.id DESC
            """), {**params, "visitor": visitor})).mappings().all()
            return VisitorRequests(title=site["name"], visitor=True,
                items=[VisitorRequestSummary.model_validate(row) for row in rows],
                can_create=sum(row["id"] != visitor for row in rows) < _REQUEST_LIMIT)

    @routes.post(base + "/requests", response_model=VisitorRequestCreated, status_code=201)
    async def guest_create_request(workspace: UUID, account: UUID, publication: UUID, body: VisitorSend, request: Request):
        require_origin(request)
        async with tenant_session(request.app.state.engine, workspace) as session:
            site = await active_web_chat_site(session, workspace, account, publication, write=True)
            if not await web_chat_requests_installed(session):
                raise HTTPException(503, "web_chat_requests_not_installed")
            params = {"tenant": workspace, "account": account, "publication": publication}
            visitor = await web_chat_visitor(session, request, params)
            if visitor is None:
                raise HTTPException(401, "web_chat_visitor_required")
            bindings = {**params, "visitor": visitor, "key": body.message_id}
            scope = "tenant_id=:tenant AND account_id=:account AND visitor_id=:visitor"
            existing = await session.scalar(text(f"""
                SELECT id FROM {WEB_CHAT_REQUESTS} WHERE {scope} AND creation_key=:key
            """), bindings)
            if existing is not None:
                if await _original_inbound(session, params, existing, body) is None:
                    raise HTTPException(409, "web_chat_message_unavailable")
                return VisitorRequestCreated(id=existing)
            if await session.scalar(text(f"SELECT count(*) FROM {WEB_CHAT_REQUESTS} WHERE {scope}"), bindings) >= _REQUEST_LIMIT:
                raise HTTPException(409, "web_chat_request_limit")
            request_id = uuid4()
            await _append_inbound(session, site, params, visitor, request_id, body, request.app.state.settings)
            await session.execute(text(f"""
                INSERT INTO {WEB_CHAT_REQUESTS} (tenant_id, account_id, id, visitor_id, creation_key)
                VALUES (:tenant, :account, :id, :visitor, :key)
            """), {**bindings, "id": request_id})
            return VisitorRequestCreated(id=request_id)

    @routes.get(base + "/messages", response_model=VisitorThread, response_model_exclude_unset=True)
    async def guest_messages(workspace: UUID, account: UUID, publication: UUID, request: Request,
                            request_id: UUID | None = None, before_sequence: int | None = Query(None, ge=1, le=2**63-1)):
        async with tenant_session(request.app.state.engine, workspace) as session:
            row = await active_web_chat_site(session, workspace, account, publication)
            params = {"tenant": workspace, "account": account, "publication": publication}
            visitor = await web_chat_visitor(session, request, params)
            if visitor is None:
                if request_id is not None:
                    raise HTTPException(404, "web_chat_request_unavailable")
                return VisitorThread(title=row["name"], visitor=False, items=[])
            destination = await web_chat_request_destination(session, params, visitor, request_id)
            query = _public_messages(workspace, account, destination)
            if before_sequence is not None:
                query = query.where(m.messages.c.conversation_sequence < before_sequence)
            paged = request_id is not None or before_sequence is not None
            query = query.order_by(m.messages.c.conversation_sequence.desc()).limit(_MESSAGE_PAGE + int(paged))
            messages = list((await session.execute(query)).mappings())
            page = messages[:_MESSAGE_PAGE]
            thread = VisitorThread(title=row["name"], visitor=True, items=[_message_view(message) for message in reversed(page)])
            if paged:
                thread.next_before_sequence = page[-1]["conversation_sequence"] if len(messages) > _MESSAGE_PAGE else None
            if request_id is not None:
                status = await session.scalar(text("""
                    SELECT status FROM public.conversations WHERE tenant_id=:tenant AND account_id=:account
                        AND destination_kind='chat' AND destination_id=:destination AND last_inbound_live_sequence>0
                """), {**params, "destination": str(destination)})
                if status is None:
                    raise HTTPException(404, "web_chat_request_unavailable")
                thread.status = status
            offer = await feedback_offer(session, workspace, account, destination)
            if offer is not None:
                thread.feedback = VisitorFeedback.model_validate(offer)
            return thread

    @routes.post(base + "/session", status_code=204)
    async def guest_session(workspace: UUID, account: UUID, publication: UUID, request: Request, response: Response):
        require_origin(request)
        async with tenant_session(request.app.state.engine, workspace) as session:
            await active_web_chat_site(session, workspace, account, publication, write=True)
            params = {"tenant": workspace, "account": account, "publication": publication}
            if await web_chat_visitor(session, request, params) is not None:
                return
            await _write_scope(session, account)
            await session.execute(text(f"""
                DELETE FROM {WEB_CHAT_SESSIONS} WHERE tenant_id=:tenant AND account_id=:account
                    AND expires_at<=statement_timestamp()
            """), params)
            recent = await session.scalar(text(f"""
                SELECT count(*) FROM {WEB_CHAT_SESSIONS} WHERE tenant_id=:tenant AND account_id=:account
                    AND created_at>statement_timestamp()-interval '1 hour'
            """), params)
            if recent >= 120:
                raise HTTPException(429, "web_chat_rate_limit", headers={"Retry-After": "60"})
            visitor = uuid4()
            secret = f"{visitor.hex}.{secrets.token_urlsafe(32)}"
            now = await session.scalar(select(func.clock_timestamp()))
            await session.execute(text(f"""
                INSERT INTO {WEB_CHAT_SESSIONS} (tenant_id, account_id, publication_id, id, verifier, created_at, expires_at)
                VALUES (:tenant, :account, :publication, :visitor, :verifier, :created, :expires)
            """), {**params, "visitor": visitor, "verifier": digest(secret), "created": now, "expires": now+_LIFETIME})
            response.set_cookie(_COOKIE, secret, httponly=True, samesite="strict", max_age=int(_LIFETIME.total_seconds()),
                secure=not web_chat_synthetic(request.app.state.settings), path=base.format(
                    workspace=workspace, account=account, publication=publication))

    @routes.post(base + "/messages", response_model=VisitorMessage, status_code=201)
    async def guest_send(workspace: UUID, account: UUID, publication: UUID, body: VisitorSend, request: Request,
                         request_id: UUID | None = None):
        require_origin(request)
        async with tenant_session(request.app.state.engine, workspace) as session:
            site = await active_web_chat_site(session, workspace, account, publication, write=True)
            params = {"tenant": workspace, "account": account, "publication": publication}
            visitor = await web_chat_visitor(session, request, params)
            if visitor is None:
                if request_id is not None:
                    raise HTTPException(404, "web_chat_request_unavailable")
                raise HTTPException(401, "web_chat_visitor_required")
            destination = await web_chat_request_destination(session, params, visitor, request_id)
            original = await _original_inbound(session, params, destination, body)
            if original is not None:
                return _message_view(original)
            return await _append_inbound(session, site, params, visitor, destination, body, request.app.state.settings)

    return routes
