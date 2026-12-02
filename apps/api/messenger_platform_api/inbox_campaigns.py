"""Versioned campaign drafts and consent-checked simulator runs."""
from datetime import datetime, timedelta
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field, StrictInt, field_validator
from sqlalchemy import func, select, text
from sqlalchemy.exc import DBAPIError

from . import conversation_models as cm, models as m
from .billing_entitlements import lock_subscription, require_account_allocation, require_subscription_policy
from .billing_usage import reserve_send
from .destinations import send_request_hash
from .inbox import CAMPAIGN_ORIGIN, read_deadlines
from .inbox_catalog import bounded_text, catalog_read_scope, fingerprint
from .inbox_collaboration_core import finish_change, manager_can_send, mutation_context, prepare_private_refresh
from .inbox_contact_consent import bind_consent_scope
from .inbox_contact_segments import ContactFilters, read_segment, segment_contacts_query
from .inbox_search import _query_budget
from .inbox_views import bind_inbox_account_storage
from .inbox_views_schema import CAMPAIGN_SENDS, CAMPAIGNS, CONTACT_CONSENTS, CONTACT_LINKS, CONTACT_PROFILES
from .management import record
from .outbound_queue import enqueue_outbound

_CAMPAIGN_LIMIT = 50
_RECIPIENT_LIMIT = 20
_SCOPE = "tenant_id=:tenant AND account_id=:account"


class CampaignUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    segment_id: UUID
    name: str = Field(max_length=80)
    body: str = Field(max_length=4000)
    expected_version: StrictInt = Field(ge=0, lt=9007199254740991)

    @field_validator("name")
    @classmethod
    def clean_name(cls, value):
        return " ".join(bounded_text(value, characters=80, octets=320).split())

    @field_validator("body")
    @classmethod
    def clean_body(cls, value):
        return bounded_text(value, characters=4000, octets=16000).strip()


class Campaign(BaseModel):
    id: UUID
    segment_id: UUID
    name: str
    body: str
    version: int
    updated_at: datetime
    launched_at: datetime | None
    queued: int
    accepted: int
    failed: int


class CampaignList(BaseModel):
    items: list[Campaign]
    simulator_ready: bool


class PreviewRecipient(BaseModel):
    id: UUID
    name: str
    provider_user_id: str


class CampaignPreview(BaseModel):
    campaign_id: UUID
    version: int
    segment_version: int
    total: int
    with_consent: int
    ready: int
    recipient_limit: int
    items: list[PreviewRecipient]
    preview_token: str | None


class CampaignLaunch(BaseModel):
    model_config = ConfigDict(extra="forbid")
    expected_version: StrictInt = Field(ge=1, lt=9007199254740991)
    preview_token: str = Field(pattern=r"^[0-9a-f]{64}$")


def _simulator_ready(account, settings):
    return (settings.environment in {"development", "test"}
            and account["connector_type"] == "simulator" and account["status"] == "connected")


async def _campaign_scope(session, account, *, required=True):
    if not await session.scalar(text(f"SELECT to_regclass('{CAMPAIGNS}') IS NOT NULL")):
        if required:
            raise HTTPException(503, "campaigns_not_installed")
        return False
    await session.execute(text("SELECT set_config('app.contact_campaign_account', :account, true)"),
                          {"account": str(account)})
    return True


async def _campaigns(session, tenant, account, campaign=None):
    return (await session.execute(text(f"""
        SELECT c.*, outcome.queued, outcome.accepted, outcome.failed
        FROM {CAMPAIGNS} c CROSS JOIN LATERAL (
            SELECT count(*) FILTER (WHERE m.status IN ('queued', 'sending')) AS queued,
                count(*) FILTER (WHERE m.status IN ('provider_accepted', 'delivered', 'read')) AS accepted,
                count(*) FILTER (WHERE m.status NOT IN ('queued', 'sending', 'provider_accepted', 'delivered', 'read')) AS failed
            FROM {CAMPAIGN_SENDS} s JOIN public.messages m ON (m.tenant_id,m.account_id,m.id)=(s.tenant_id,s.account_id,s.message_id)
            WHERE (s.tenant_id,s.account_id,s.campaign_id)=(c.tenant_id,c.account_id,c.id)
        ) outcome
        WHERE c.tenant_id=:tenant AND c.account_id=:account AND (CAST(:campaign AS uuid) IS NULL OR c.id=:campaign)
        ORDER BY c.updated_at DESC, c.id LIMIT {_CAMPAIGN_LIMIT}
    """), {"tenant": tenant, "account": account, "campaign": campaign})).mappings().all()


async def _campaign(session, tenant, account, campaign):
    rows = await _campaigns(session, tenant, account, campaign)
    return rows[0] if rows else None


async def _active_segment(session, tenant, account, segment_id):
    segment = await read_segment(session, tenant, account, segment_id)
    if segment is None or segment["archived_at"] is not None:
        raise HTTPException(409, "campaign_segment_unavailable")
    return segment


async def _preview(session, tenant, account, member, campaign, settings):
    account_id = account["id"]
    segment = await _active_segment(session, tenant, account_id, campaign["segment_id"])
    await bind_inbox_account_storage(session, account_id, member, resource=CONTACT_PROFILES)
    matched, params, _ = await segment_contacts_query(session, tenant, account_id,
        ContactFilters.model_validate(segment["filters"]), require_consent_storage=True)
    await _query_budget(session)
    try:
        rows = (await session.execute(text(f"""
            WITH matched AS MATERIALIZED ({matched}), eligible AS MATERIALIZED (
                SELECT contact.id, contact.name, contact.provider_user_id, contact.consent_version,
                    chat.id AS conversation_id, chat.destination_id
                FROM matched contact JOIN LATERAL (
                    SELECT c.id, c.destination_id
                    FROM {CONTACT_LINKS} l JOIN public.conversations c
                        ON (c.tenant_id,c.account_id,c.id)=(l.tenant_id,l.account_id,l.conversation_id)
                    WHERE l.tenant_id=:tenant AND l.account_id=:account AND l.contact_id=contact.id
                        AND c.synthetic AND c.destination_kind='chat' AND c.status='open' AND c.control_mode='shared'
                        AND c.last_live_sequence>0
                    ORDER BY c.last_activity_at DESC, c.id LIMIT 1
                ) chat ON true
                WHERE :simulate AND contact.synthetic AND contact.consent='granted'
            )
            SELECT count(*) AS total, count(*) FILTER (WHERE consent='granted') AS with_consent,
                (SELECT count(*) FROM eligible) AS ready,
                ARRAY(SELECT to_jsonb(e) FROM eligible e ORDER BY e.id LIMIT {_RECIPIENT_LIMIT}) AS recipients
            FROM matched
        """), {**params, "simulate": _simulator_ready(account, settings)})).mappings().one()
    except DBAPIError as error:
        if getattr(error.orig, "sqlstate", None) == "57014":
            raise HTTPException(503, "campaign_preview_timed_out") from None
        raise
    token = None
    if 0 < rows["ready"] <= _RECIPIENT_LIMIT:
        token = fingerprint("campaign_preview", campaign=str(campaign["id"]), version=campaign["version"],
            segment=str(segment["id"]), segment_version=segment["version"], account_generation=account["generation"],
            recipients=[[r["id"], r["conversation_id"], r["consent_version"]] for r in rows["recipients"]])
    return CampaignPreview(campaign_id=campaign["id"], version=campaign["version"], segment_version=segment["version"],
        total=rows["total"], with_consent=rows["with_consent"], ready=rows["ready"], recipient_limit=_RECIPIENT_LIMIT,
        items=[PreviewRecipient.model_validate(item) for item in rows["recipients"]], preview_token=token), rows["recipients"]


async def campaign_authorized(session, message, *, lock):
    """Recheck the exact grant and chat link inside the worker's account mutex."""
    tenant, account = message["tenant_id"], message["account_id"]
    if (not message["synthetic"] or message["api_key_id"] is not None
            or not await _campaign_scope(session, account, required=False)
            or not await bind_consent_scope(session, account, required=False)):
        return False
    grant = (await session.execute(text(f"""
        SELECT c.manager_id, c.manager_generation
        FROM {CAMPAIGN_SENDS} s JOIN {CAMPAIGNS} c
            ON (c.tenant_id,c.account_id,c.id)=(s.tenant_id,s.account_id,s.campaign_id)
        JOIN public.messenger_accounts a ON (a.tenant_id,a.id)=(s.tenant_id,s.account_id)
        JOIN public.contacts contact ON (contact.tenant_id,contact.account_id,contact.id)=(s.tenant_id,s.account_id,s.contact_id)
        JOIN {CONTACT_LINKS} l ON (l.tenant_id,l.account_id,l.conversation_id,l.contact_id)
            =(s.tenant_id,s.account_id,s.conversation_id,s.contact_id)
        JOIN LATERAL (
            SELECT entry.version, entry.status FROM {CONTACT_CONSENTS} entry
            WHERE (entry.tenant_id,entry.account_id,entry.contact_id)=(s.tenant_id,s.account_id,s.contact_id)
            ORDER BY entry.version DESC LIMIT 1
        ) consent ON consent.status='granted' AND consent.version=s.consent_version
        WHERE s.tenant_id=:tenant AND s.account_id=:account AND s.message_id=:message
            AND s.conversation_id=:conversation AND c.launched_at IS NOT NULL AND contact.synthetic
            AND a.connector_type='simulator' AND a.status='connected' AND a.generation=c.account_generation
    """), {"tenant": tenant, "account": account, "message": message["id"],
           "conversation": message["conversation_id"]})).mappings().first()
    return grant is not None and await manager_can_send(session, tenant, account,
        grant["manager_id"], grant["manager_generation"], lock=lock)


async def _enqueue(ctx, campaign, recipients, token):
    from .main import SendRequest

    settings = ctx.request.app.state.settings
    session = ctx.session
    identifiers = [UUID(row["conversation_id"]) for row in recipients]
    conversations = (await session.execute(select(cm.conversations).where(
        cm.conversations.c.tenant_id == ctx.tenant_id, cm.conversations.c.account_id == ctx.account_id,
        cm.conversations.c.id.in_(identifiers)).order_by(cm.conversations.c.id).with_for_update(key_share=True))).mappings()
    by_id = {row["id"]: row for row in conversations}
    if set(by_id) != set(identifiers):
        raise HTTPException(409, "campaign_preview_changed")
    await prepare_private_refresh(ctx, ("catalog", "list", "thread"))
    subscription, period, now = await lock_subscription(session, ctx.tenant_id)
    await require_account_allocation(session, subscription, ctx.account_id, now, period=period)
    if error := require_subscription_policy(subscription, period, now):
        raise HTTPException(409, error)
    expires_at = now + timedelta(seconds=min(settings.default_ttl_seconds, settings.max_ttl_seconds))
    for recipient in recipients:
        if not await reserve_send(session, subscription, period):
            raise HTTPException(429, "send_quota_exceeded", headers={"Retry-After": "60"})
        chat = by_id[UUID(recipient["conversation_id"])]
        body = SendRequest(account_id=ctx.account_id, destination={"chat_id": chat["destination_id"]},
                           content={"type": "text", "text": campaign["body"]})
        message_id = uuid4()
        # The launch record owns authorization. A worker without campaign support cannot send this message.
        values = dict(id=message_id, tenant_id=ctx.tenant_id, account_id=ctx.account_id, actor_origin=CAMPAIGN_ORIGIN,
            operation_id=uuid4(), idempotency_key=f"inbox-campaign:{message_id}",
            request_hash=send_request_hash(body, 2), request_hash_version=2, idempotency_expires_at=now+timedelta(days=7),
            chat_id=chat["destination_id"], destination_kind="chat", destination_id=chat["destination_id"], synthetic=True,
            text=campaign["body"], status="queued", expires_at=expires_at, not_before=now)
        await enqueue_outbound(session, chat, values, period["id"], counts_as_reply=False)
        await session.execute(text(f"""
            INSERT INTO {CAMPAIGN_SENDS} (tenant_id, account_id, campaign_id, contact_id, consent_version,
                conversation_id, message_id)
            VALUES (:tenant, :account, :campaign, :contact, :consent, :conversation, :message)
        """), {"tenant": ctx.tenant_id, "account": ctx.account_id, "campaign": campaign["id"],
               "contact": UUID(recipient["id"]), "consent": recipient["consent_version"], "conversation": chat["id"],
               "message": message_id})
    checked_at = await session.scalar(select(func.clock_timestamp()))
    if error := require_subscription_policy(subscription, period, checked_at):
        raise HTTPException(409, error)
    if expires_at <= checked_at:
        raise HTTPException(409, "campaign_admission_expired")
    await session.execute(text(f"""
        UPDATE {CAMPAIGNS} SET version=version+1, launched_at=statement_timestamp(), updated_at=statement_timestamp(),
            launch_token=:token, account_generation=:generation, manager_id=:member, manager_generation=:access
        WHERE {_SCOPE} AND id=:id
    """), {"tenant": ctx.tenant_id, "account": ctx.account_id, "id": campaign["id"], "token": token,
           "generation": ctx.account["generation"], "member": ctx.member["id"], "access": ctx.member["access_generation"]})


def router(authenticate):
    routes = APIRouter(prefix="/v1/accounts/{account_id}/inbox-campaigns", tags=["Inbox campaigns"])

    async def read_scope(auth, request, account_id):
        key, member = await catalog_read_scope(auth, request, account_id, action="inbox:manage")
        account = (await auth.session.execute(select(m.accounts).where(
            m.accounts.c.tenant_id == auth.tenant_id, m.accounts.c.id == account_id))).mappings().one()
        await _campaign_scope(auth.session, account_id)
        return key, member, account

    @routes.get("", response_model=CampaignList)
    async def list_campaigns(account_id: UUID, request: Request, auth=Depends(authenticate)):
        key, member, account = await read_scope(auth, request, account_id)
        rows = await _campaigns(auth.session, auth.tenant_id, account_id)
        await read_deadlines(auth, request, key, member)
        return CampaignList(items=[Campaign.model_validate(row) for row in rows],
                            simulator_ready=_simulator_ready(account, request.app.state.settings))

    @routes.put("/{campaign_id}", response_model=Campaign)
    async def save(account_id: UUID, campaign_id: UUID, body: CampaignUpdate, request: Request, auth=Depends(authenticate)):
        async with mutation_context(auth, request, account_id, action="inbox:manage") as ctx:
            await _campaign_scope(ctx.session, account_id)
            current = await _campaign(ctx.session, ctx.tenant_id, account_id, campaign_id)
            if body.expected_version != (current["version"] if current else 0):
                raise HTTPException(409, "campaign_version_conflict")
            if current is not None and current["launched_at"] is not None:
                raise HTTPException(409, "campaign_already_launched")
            await _active_segment(ctx.session, ctx.tenant_id, account_id, body.segment_id)
            params = {"tenant": ctx.tenant_id, "account": account_id, "id": campaign_id, "segment": body.segment_id,
                      "name": body.name, "body": body.body, "version": body.expected_version + 1}
            if current is None and await ctx.session.scalar(text(f"""
                SELECT count(*) FROM {CAMPAIGNS} WHERE {_SCOPE}
            """), params) >= _CAMPAIGN_LIMIT:
                raise HTTPException(429, "campaign_limit")
            await prepare_private_refresh(ctx, ("catalog",))
            await ctx.session.execute(text(f"""
                INSERT INTO {CAMPAIGNS} (tenant_id, account_id, id, segment_id, name, body, version, updated_at)
                VALUES (:tenant, :account, :id, :segment, :name, :body, :version, statement_timestamp())
                ON CONFLICT (tenant_id, account_id, id) DO UPDATE SET segment_id=excluded.segment_id,
                    name=excluded.name, body=excluded.body, version=excluded.version, updated_at=excluded.updated_at
            """), params)
            row = await _campaign(ctx.session, ctx.tenant_id, account_id, campaign_id)
            await record(auth, "campaign.created" if current is None else "campaign.updated", campaign_id)
            await finish_change(ctx)
            return Campaign.model_validate(row)

    @routes.get("/{campaign_id}/preview", response_model=CampaignPreview)
    async def preview(account_id: UUID, campaign_id: UUID, request: Request, auth=Depends(authenticate)):
        key, member, account = await read_scope(auth, request, account_id)
        campaign = await _campaign(auth.session, auth.tenant_id, account_id, campaign_id)
        if campaign is None or campaign["launched_at"] is not None:
            raise HTTPException(409, "campaign_draft_unavailable")
        result, _ = await _preview(auth.session, auth.tenant_id, account, member, campaign, request.app.state.settings)
        await read_deadlines(auth, request, key, member)
        return result

    @routes.post("/{campaign_id}/launch", response_model=Campaign)
    async def launch(account_id: UUID, campaign_id: UUID, body: CampaignLaunch, request: Request, auth=Depends(authenticate)):
        async with mutation_context(auth, request, account_id, action="inbox:manage") as ctx:
            await _campaign_scope(ctx.session, account_id)
            campaign = await _campaign(ctx.session, ctx.tenant_id, account_id, campaign_id)
            if campaign is None:
                raise HTTPException(409, "campaign_draft_unavailable")
            if campaign["launched_at"] is not None:
                if campaign["version"] == body.expected_version + 1 and campaign["launch_token"] == body.preview_token:
                    await read_deadlines(auth, request, None, ctx.member)
                    return Campaign.model_validate(campaign)
                raise HTTPException(409, "campaign_already_launched")
            if not _simulator_ready(ctx.account, request.app.state.settings) or "messages:send" not in auth.actions:
                raise HTTPException(409, "campaign_simulator_unavailable")
            if campaign["version"] != body.expected_version:
                raise HTTPException(409, "campaign_version_conflict")
            current, recipients = await _preview(ctx.session, ctx.tenant_id, ctx.account, ctx.member, campaign,
                                                  request.app.state.settings)
            if current.preview_token != body.preview_token:
                raise HTTPException(409, "campaign_preview_changed")
            await _enqueue(ctx, campaign, recipients, current.preview_token)
            row = await _campaign(ctx.session, ctx.tenant_id, account_id, campaign_id)
            await record(auth, "campaign.simulation_started", campaign_id)
            await finish_change(ctx)
            return Campaign.model_validate(row)

    return routes
