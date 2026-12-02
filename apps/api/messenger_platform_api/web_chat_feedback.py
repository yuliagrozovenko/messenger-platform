"""Opt-in feedback for the visitor who owns a resolved web chat."""
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field, StrictBool, StrictInt
from sqlalchemy import text

from .db import tenant_session
from .identity import require_origin
from .inbox import read_deadlines
from .inbox_catalog import catalog_read_scope
from .inbox_collaboration_core import finish_change, mutation_context, prepare_private_refresh
from .inbox_views_schema import MERGES, TRANSFERS, WEB_CHAT_FEEDBACK, WEB_CHAT_RATINGS
from .management import record


class FeedbackSettings(BaseModel):
    available: bool
    enabled: bool
    version: int


class FeedbackUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    enabled: StrictBool
    expected_version: StrictInt = Field(ge=0, lt=9007199254740991)


class VisitorFeedback(BaseModel):
    resolution_id: UUID
    score: int | None


class FeedbackSubmission(BaseModel):
    model_config = ConfigDict(extra="forbid")
    resolution_id: UUID
    score: StrictInt = Field(ge=1, le=5)


async def feedback_installed(session):
    return await session.scalar(text(f"SELECT to_regclass('{WEB_CHAT_RATINGS}') IS NOT NULL"))


async def _settings(session, tenant, account):
    return (await session.execute(text(f"""
        SELECT enabled, version FROM {WEB_CHAT_FEEDBACK}
        WHERE tenant_id=:tenant AND account_id=:account
    """), {"tenant": tenant, "account": account})).mappings().first()


async def feedback_offer(session, tenant, account, destination):
    if not await feedback_installed(session):
        return None
    return (await session.execute(text(f"""
        SELECT r.id AS resolution_id, r.control_version AS resolution_version,
            c.id AS conversation_id, c.last_inbound_live_sequence AS inbound_sequence, c.synthetic, rating.score
        FROM {WEB_CHAT_FEEDBACK} p
        JOIN public.conversations c ON (c.tenant_id, c.account_id)=(p.tenant_id, p.account_id)
        JOIN LATERAL (
            SELECT j.id, j.control_version FROM public.conversation_changes j
            WHERE (j.tenant_id, j.account_id, j.conversation_id)=(c.tenant_id, c.account_id, c.id)
                AND j.action='status' AND j.old_status='open' AND j.new_status='resolved'
                AND j.occurred_at>=c.last_activity_at
            ORDER BY j.control_version DESC LIMIT 1
        ) r ON true
        LEFT JOIN {WEB_CHAT_RATINGS} rating ON (
            rating.tenant_id, rating.account_id, rating.conversation_id, rating.inbound_sequence
        )=(c.tenant_id, c.account_id, c.id, c.last_inbound_live_sequence)
        WHERE p.tenant_id=:tenant AND p.account_id=:account AND p.enabled
            AND c.status='resolved' AND c.last_inbound_live_sequence>0
            AND c.destination_kind='chat' AND c.destination_id=:destination
            AND NOT EXISTS (
                SELECT 1 FROM {MERGES} m WHERE (m.tenant_id, m.account_id, m.source_id)=(c.tenant_id, c.account_id, c.id)
                    AND m.released_at IS NULL
            )
            AND NOT EXISTS (
                SELECT 1 FROM {TRANSFERS} x
                WHERE (x.tenant_id, x.source_account_id, x.source_id)=(c.tenant_id, c.account_id, c.id)
                    AND x.released_at IS NULL
            )
    """), {"tenant": tenant, "account": account, "destination": str(destination)})).mappings().first()


def router(authenticate):
    from .web_chat import active_web_chat_site, web_chat_account_query, web_chat_request_destination, web_chat_visitor

    routes = APIRouter(tags=["Web chat feedback"])
    settings_path = "/v1/accounts/{account_id}/web-chat-feedback"

    @routes.get(settings_path, response_model=FeedbackSettings)
    async def get_settings(account_id: UUID, request: Request, auth=Depends(authenticate)):
        key, member = await catalog_read_scope(auth, request, account_id, action="inbox:manage")
        if await auth.session.scalar(web_chat_account_query(auth.tenant_id, account_id)) is None:
            raise HTTPException(404, "web_chat_unavailable")
        available = await feedback_installed(auth.session)
        current = await _settings(auth.session, auth.tenant_id, account_id) if available else None
        await read_deadlines(auth, request, key, member)
        return FeedbackSettings(available=available, enabled=current["enabled"] if current else False,
                                version=current["version"] if current else 0)

    @routes.put(settings_path, response_model=FeedbackSettings)
    async def save_settings(account_id: UUID, body: FeedbackUpdate, request: Request, auth=Depends(authenticate)):
        async with mutation_context(auth, request, account_id, action="inbox:manage") as ctx:
            if ctx.account["connector_type"] != "web_chat":
                raise HTTPException(404, "web_chat_unavailable")
            if not await feedback_installed(ctx.session):
                raise HTTPException(503, "web_chat_feedback_not_installed")
            current = await _settings(ctx.session, ctx.tenant_id, account_id)
            if body.expected_version != (current["version"] if current else 0):
                raise HTTPException(409, "web_chat_feedback_version_conflict")
            version = body.expected_version + 1
            await prepare_private_refresh(ctx, ("catalog",))
            await ctx.session.execute(text("SELECT set_config('app.web_chat_feedback_account', :account, true)"),
                                      {"account": str(account_id)})
            await ctx.session.execute(text(f"""
                INSERT INTO {WEB_CHAT_FEEDBACK} (tenant_id, account_id, enabled, version)
                VALUES (:tenant, :account, :enabled, :version)
                ON CONFLICT (tenant_id, account_id) DO UPDATE SET enabled=excluded.enabled, version=excluded.version
            """), {"tenant": ctx.tenant_id, "account": account_id, "enabled": body.enabled, "version": version})
            await record(auth, "web_chat.feedback_enabled" if body.enabled else "web_chat.feedback_disabled", account_id)
            await finish_change(ctx)
            return FeedbackSettings(available=True, enabled=body.enabled, version=version)

    @routes.post("/v1/web-chat/{workspace}/{account}/{publication}/feedback", response_model=VisitorFeedback)
    async def submit(workspace: UUID, account: UUID, publication: UUID, body: FeedbackSubmission, request: Request,
                     request_id: UUID | None = None):
        require_origin(request)
        async with tenant_session(request.app.state.engine, workspace) as session:
            await active_web_chat_site(session, workspace, account, publication, write=True)
            params = {"tenant": workspace, "account": account, "publication": publication}
            visitor = await web_chat_visitor(session, request, params)
            if visitor is None:
                if request_id is not None:
                    raise HTTPException(404, "web_chat_request_unavailable")
                raise HTTPException(401, "web_chat_visitor_required")
            destination = await web_chat_request_destination(session, params, visitor, request_id)
            offer = await feedback_offer(session, workspace, account, destination)
            if offer is None or offer["resolution_id"] != body.resolution_id:
                raise HTTPException(409, "web_chat_feedback_unavailable")
            if offer["score"] is not None:
                if offer["score"] != body.score:
                    raise HTTPException(409, "web_chat_feedback_already_rated")
            else:
                await session.execute(text("SELECT set_config('app.web_chat_rating_account', :account, true)"),
                                      {"account": str(account)})
                await session.execute(text(f"""
                    INSERT INTO {WEB_CHAT_RATINGS} (tenant_id, account_id, conversation_id, inbound_sequence,
                        resolution_version, score, synthetic)
                    VALUES (:tenant, :account, :conversation_id, :inbound_sequence, :resolution_version, :score, :synthetic)
                """), {**params, **offer, "score": body.score})
            return VisitorFeedback(resolution_id=body.resolution_id, score=body.score)

    return routes
