"""Opt-in first-message acknowledgements through the synthetic send pipeline."""
from datetime import timedelta
from typing import Literal
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field, StrictInt, field_validator, model_validator
from sqlalchemy import func, select, text

from . import conversation_models as cm, models as m
from .billing_entitlements import lock_subscription, require_account_allocation, require_subscription_policy
from .billing_usage import reserve_send
from .destinations import send_request_hash
from .inbox import AUTO_REPLY_ORIGIN, read_deadlines, send_policy_error
from .inbox_calendar import account_is_working_time
from .inbox_catalog import bounded_text, catalog_read_scope
from .inbox_collaboration_core import finish_change, mutation_context, prepare_private_refresh
from .inbox_views_schema import AUTO_REPLY_POLICIES, AUTO_REPLY_SENDS
from .management import record
from .outbound_queue import enqueue_outbound
from .permissions import membership_can

_MAX_VERSION = 9007199254740991


class AutoReply(BaseModel):
    model_config = ConfigDict(extra="forbid")
    enabled: bool
    schedule: Literal["always", "outside"]
    reply_text: str | None = Field(max_length=4000)

    @field_validator("reply_text")
    @classmethod
    def clean_text(cls, value):
        return bounded_text(value, characters=4000, octets=16000).strip() if value is not None else None

    @model_validator(mode="after")
    def enabled_requires_text(self):
        if self.enabled and self.reply_text is None:
            raise ValueError("auto_reply_text_required")
        return self


class AutoReplyState(AutoReply):
    supported: bool
    version: int


class AutoReplyUpdate(AutoReply):
    expected_version: StrictInt = Field(ge=0, lt=_MAX_VERSION)


def auto_reply_supported(connector_type, settings):
    return connector_type == "simulator" and settings.environment in {"development", "test"}


async def auto_reply_installed(session):
    return await session.scalar(text(f"SELECT to_regclass('{AUTO_REPLY_SENDS}') IS NOT NULL"))


async def _policy(session, tenant_id, account_id):
    return (await session.execute(text(f"""
        SELECT enabled, schedule, reply_text, manager_id, manager_generation, version
        FROM {AUTO_REPLY_POLICIES} WHERE tenant_id=:tenant AND account_id=:account
    """), {"tenant": tenant_id, "account": account_id})).mappings().first()


async def _write_scope(session, account_id):
    await session.execute(text("SELECT set_config('app.inbox_auto_reply_account', :account, true)"),
                          {"account": str(account_id)})


async def _manager_can_send(session, tenant_id, account_id, grant, *, lock):
    query = select(m.memberships).where(m.memberships.c.tenant_id == tenant_id,
        m.memberships.c.id == grant["manager_id"], m.memberships.c.access_generation == grant["manager_generation"])
    if lock:
        query = query.with_for_update(read=True)
    member = (await session.execute(query)).mappings().first()
    return membership_can(member, "inbox:manage", account_id) and membership_can(member, "messages:send", account_id)


async def auto_reply_authorized(session, message, *, lock):
    """Revalidate the configured grant, policy revision and connector generation before I/O."""
    if not message["synthetic"] or message["api_key_id"] is not None or not await auto_reply_installed(session):
        return False
    tenant_id, account_id = message["tenant_id"], message["account_id"]
    grant = (await session.execute(text(f"""
        SELECT p.manager_id, p.manager_generation
        FROM {AUTO_REPLY_SENDS} s
        JOIN {AUTO_REPLY_POLICIES} p USING (tenant_id, account_id)
        JOIN public.messenger_accounts a ON (a.tenant_id, a.id)=(s.tenant_id, s.account_id)
        WHERE s.tenant_id=:tenant AND s.account_id=:account AND s.outbound_id=:message
            AND s.conversation_id=:conversation AND p.enabled AND p.version=s.policy_version
            AND a.connector_type='simulator' AND a.generation=s.account_generation
    """), {"tenant": tenant_id, "account": account_id, "message": message["id"],
           "conversation": message["conversation_id"]})).mappings().first()
    return grant is not None and await _manager_can_send(session, tenant_id, account_id, grant, lock=lock)


async def queue_first_auto_reply(session, account, incoming, settings):
    """Only new live inbound ingress calls this while holding account and conversation locks."""
    if (account["status"] != "connected" or not auto_reply_supported(account["connector_type"], settings)
            or not await auto_reply_installed(session)):
        return
    tenant_id, account_id = incoming["tenant_id"], incoming["account_id"]
    policy = await _policy(session, tenant_id, account_id)
    if policy is None or not policy["enabled"]:
        return
    conversation = (await session.execute(select(cm.conversations).where(cm.conversations.c.tenant_id == tenant_id,
        cm.conversations.c.account_id == account_id, cm.conversations.c.id == incoming["conversation_id"]))).mappings().one()
    if send_policy_error(conversation, actor_origin=AUTO_REPLY_ORIGIN):
        return
    if policy["schedule"] == "outside" and await account_is_working_time(
            session, tenant_id, account_id, conversation["last_activity_at"]):
        return
    if not await _manager_can_send(session, tenant_id, account_id, policy, lock=True):
        return
    try:
        async with session.begin_nested():
            subscription, period, now = await lock_subscription(session, tenant_id)
            await require_account_allocation(session, subscription, account_id, now, period=period)
            if not await reserve_send(session, subscription, period):
                return
            now = await session.scalar(select(func.clock_timestamp()))
            if billing_error := require_subscription_policy(subscription, period, now):
                raise HTTPException(409, billing_error)
            from .main import SendRequest
            body = SendRequest(account_id=account_id, destination={"chat_id": incoming["destination_id"]},
                               content={"type": "text", "text": policy["reply_text"]})
            message_id = uuid4()
            lifetime = min(settings.default_ttl_seconds, settings.max_ttl_seconds)
            values = dict(id=message_id, tenant_id=tenant_id, account_id=account_id, actor_origin=AUTO_REPLY_ORIGIN,
                operation_id=uuid4(), idempotency_key=f"inbox-auto-reply:{message_id}", request_hash=send_request_hash(body, 2),
                request_hash_version=2, idempotency_expires_at=now+timedelta(days=7), chat_id=incoming["destination_id"],
                destination_kind="chat", destination_id=incoming["destination_id"], synthetic=True,
                text=policy["reply_text"], status="queued", expires_at=now+timedelta(seconds=lifetime), not_before=now)
            await enqueue_outbound(session, conversation, values, period["id"], counts_as_reply=False)
            await _write_scope(session, account_id)
            await session.execute(text(f"""
                INSERT INTO {AUTO_REPLY_SENDS} (tenant_id, account_id, conversation_id, inbound_id, outbound_id,
                    account_generation, policy_version)
                VALUES (:tenant, :account, :conversation, :inbound, :outbound, :generation, :version)
            """), {"tenant": tenant_id, "account": account_id, "conversation": conversation["id"],
                   "inbound": incoming["id"], "outbound": message_id, "generation": account["generation"],
                   "version": policy["version"]})
    except HTTPException as error:
        if error.status_code != 409:
            raise
        # A billing rejection rolls back auto-reply admission, including any
        # side effects of the checks, while the incoming receipt still commits.


def router(authenticate):
    routes = APIRouter(prefix="/v1/accounts/{account_id}/inbox-auto-reply", tags=["Inbox automatic replies"])

    @routes.get("", response_model=AutoReplyState)
    async def get_auto_reply(account_id: UUID, request: Request, auth=Depends(authenticate)):
        key, member = await catalog_read_scope(auth, request, account_id, action="inbox:manage")
        connector = await auth.session.scalar(select(m.accounts.c.connector_type).where(m.accounts.c.id == account_id))
        installed = await auto_reply_installed(auth.session)
        supported = installed and auto_reply_supported(connector, request.app.state.settings)
        row = await _policy(auth.session, auth.tenant_id, account_id) if installed else None
        await read_deadlines(auth, request, key, member)
        values = {"enabled": False, "schedule": "outside", "reply_text": None, "version": 0}
        if row:
            values = {field: row[field] for field in values}
        return AutoReplyState(**values, supported=supported)

    @routes.put("", response_model=AutoReplyState)
    async def save_auto_reply(account_id: UUID, body: AutoReplyUpdate, request: Request, auth=Depends(authenticate)):
        async with mutation_context(auth, request, account_id, action="inbox:manage") as ctx:
            if not await auto_reply_installed(ctx.session):
                raise HTTPException(503, "inbox_auto_reply_not_installed")
            supported = auto_reply_supported(ctx.account["connector_type"], request.app.state.settings)
            if body.enabled and not supported:
                raise HTTPException(409, "inbox_auto_reply_channel_not_supported")
            if body.enabled and not membership_can(ctx.member, "messages:send", account_id):
                raise HTTPException(403, "action_not_allowed")
            await prepare_private_refresh(ctx, ("catalog",))
            await _write_scope(ctx.session, account_id)
            params = {**body.model_dump(), "tenant": ctx.tenant_id, "account": account_id,
                      "manager": ctx.member["id"], "manager_generation": ctx.member["access_generation"]}
            if body.expected_version == 0:
                sql = f"""
                    INSERT INTO {AUTO_REPLY_POLICIES} (tenant_id, account_id, enabled, schedule, reply_text,
                        manager_id, manager_generation, version)
                    VALUES (:tenant, :account, :enabled, :schedule, :reply_text, :manager, :manager_generation, 1)
                    ON CONFLICT DO NOTHING RETURNING version
                """
            else:
                sql = f"""
                    UPDATE {AUTO_REPLY_POLICIES} SET enabled=:enabled, schedule=:schedule, reply_text=:reply_text,
                        manager_id=:manager, manager_generation=:manager_generation, version=version+1
                    WHERE tenant_id=:tenant AND account_id=:account AND version=:expected_version RETURNING version
                """
            version = await ctx.session.scalar(text(sql), params)
            if version is None:
                raise HTTPException(409, "auto_reply_policy_version_conflict")
            await record(auth, "inbox.auto_reply_saved", account_id)
            await finish_change(ctx)
            return AutoReplyState(**body.model_dump(exclude={"expected_version"}), supported=supported, version=version)

    return routes
