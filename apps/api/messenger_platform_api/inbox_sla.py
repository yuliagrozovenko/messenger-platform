"""First operator reply deadlines for new Inbox conversations."""
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field, StrictInt
from sqlalchemy import and_, case, column, func, table, text
from starlette.concurrency import run_in_threadpool

from . import conversation_models as cm
from .inbox import read_deadlines
from .inbox_calendar import load_calendar, working_deadline
from .inbox_catalog import catalog_read_scope
from .inbox_collaboration_core import finish_change, mutation_context, prepare_private_refresh
from .inbox_escalations import escalation_view
from .inbox_views_schema import FIRST_REPLY_CLOCKS, FIRST_REPLY_POLICIES, SCHEMA
from .management import record

_MAX_VERSION = 9007199254740991
_clocks = table("conversation_first_replies", column("tenant_id"), column("account_id"), column("conversation_id"),
                column("working_minutes"), column("received_at"), column("starts_at"), column("due_at"),
                column("answered_at"), schema=SCHEMA)


class FirstReplyPolicy(BaseModel):
    working_minutes: StrictInt | None = Field(ge=1, le=10080)
    version: int
    can_manage: bool


class FirstReplyPolicyUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    working_minutes: StrictInt | None = Field(ge=1, le=10080)
    expected_version: StrictInt = Field(ge=0, lt=_MAX_VERSION)


async def sla_installed(session):
    return await session.scalar(text(f"SELECT to_regclass('{FIRST_REPLY_CLOCKS}') IS NOT NULL"))


async def _policy(session, params):
    return (await session.execute(text(f"""
        SELECT working_minutes, version FROM {FIRST_REPLY_POLICIES} WHERE tenant_id=:tenant AND account_id=:account
    """), params)).mappings().first()


async def _write_scope(session, account_id):
    await session.execute(text("SELECT set_config('app.inbox_first_reply_account', :account, true)"),
                          {"account": str(account_id)})


async def start_first_reply_clock(session, conversation):
    """Called for the first live incoming with the account mutex held."""
    if conversation["status"] != "open" or not await sla_installed(session):
        return
    tenant_id, account_id = conversation["tenant_id"], conversation["account_id"]
    params = {"tenant": tenant_id, "account": account_id}
    policy = await _policy(session, params)
    if policy is None or policy["working_minutes"] is None:
        return
    calendar, calendar_version = await load_calendar(session, tenant_id, account_id)
    received = conversation["last_activity_at"]
    due = await run_in_threadpool(working_deadline, calendar, received, policy["working_minutes"])
    await _write_scope(session, account_id)
    await session.execute(text(f"""
        INSERT INTO {FIRST_REPLY_CLOCKS} (tenant_id, account_id, conversation_id, inbound_sequence,
            working_minutes, policy_version, calendar_version, received_at, starts_at, due_at)
        VALUES (:tenant, :account, :conversation, :incoming, :minutes, :policy_version,
            :calendar_version, :received, :start, :due)
    """), {**params, "conversation": conversation["id"], "incoming": conversation["last_inbound_live_sequence"],
           "minutes": policy["working_minutes"], "policy_version": policy["version"],
           "calendar_version": calendar_version, "received": received, "start": due.available_at, "due": due.due_at})


async def confirm_first_reply(session, message):
    """Use stored provider evidence for the first qualifying operator response."""
    if (message["actor_origin"] != "operator" or not message["reply_covers_incoming_sequence"]
            or not await sla_installed(session)):
        return
    await _write_scope(session, message["account_id"])
    await session.execute(text(f"""
        UPDATE {FIRST_REPLY_CLOCKS} AS clock SET answered_at=reply.reply_confirmed_at, reply_message_id=reply.id
        FROM public.messages reply
        WHERE clock.tenant_id=:tenant AND clock.account_id=:account AND clock.conversation_id=:conversation
            AND clock.answered_at IS NULL AND (reply.tenant_id, reply.account_id, reply.conversation_id)
                = (clock.tenant_id, clock.account_id, clock.conversation_id)
            AND reply.id=:message AND reply.reply_covers_incoming_sequence>=clock.inbound_sequence
            AND reply.reply_confirmed_at>=clock.received_at
    """), {"tenant": message["tenant_id"], "account": message["account_id"],
           "conversation": message["conversation_id"], "message": message["id"]})


def select_first_reply(query):
    conversation, clock = cm.conversations.c, _clocks.c
    overdue = and_(clock.answered_at.is_(None), clock.due_at < func.statement_timestamp())
    state = case((clock.answered_at <= clock.due_at, "met"), (clock.answered_at.is_not(None), "missed"),
                 (overdue, "overdue"), else_="pending")
    query = query.outerjoin(_clocks, and_(conversation.tenant_id == clock.tenant_id,
        conversation.account_id == clock.account_id, conversation.id == clock.conversation_id))
    return query.add_columns(state.label("first_reply_state"), clock.working_minutes.label("first_reply_minutes"),
        clock.received_at.label("first_reply_received_at"), clock.starts_at.label("first_reply_starts_at"),
        clock.due_at.label("first_reply_due_at"), clock.answered_at.label("first_reply_answered_at"),
        func.statement_timestamp().label("first_reply_checked_at")), overdue


def first_reply_view(row):
    answered = row["first_reply_answered_at"]
    result = {"state": row["first_reply_state"], "working_minutes": row["first_reply_minutes"],
            "received_at": row["first_reply_received_at"].isoformat(), "starts_at": row["first_reply_starts_at"].isoformat(),
            "due_at": row["first_reply_due_at"].isoformat(), "answered_at": answered.isoformat() if answered else None,
            "checked_at": row["first_reply_checked_at"].isoformat()}
    escalation = escalation_view(row)
    if escalation is not None:
        result["escalation"] = escalation
    return result


def router(authenticate):
    routes = APIRouter(prefix="/v1/accounts/{account_id}/inbox-first-reply", tags=["Inbox first reply SLA"])

    @routes.get("", response_model=FirstReplyPolicy)
    async def get_policy(account_id: UUID, request: Request, auth=Depends(authenticate)):
        key, member = await catalog_read_scope(auth, request, account_id)
        installed = await sla_installed(auth.session)
        policy = await _policy(auth.session, {"tenant": auth.tenant_id, "account": account_id}) if installed else None
        await read_deadlines(auth, request, key, member)
        values = dict(policy) if policy else {"working_minutes": None, "version": 0}
        return FirstReplyPolicy(**values, can_manage=installed and "inbox:manage" in auth.actions)

    @routes.put("", response_model=FirstReplyPolicy)
    async def save_policy(account_id: UUID, body: FirstReplyPolicyUpdate, request: Request, auth=Depends(authenticate)):
        async with mutation_context(auth, request, account_id, action="inbox:manage") as ctx:
            if not await sla_installed(ctx.session):
                raise HTTPException(503, "inbox_first_reply_not_installed")
            await prepare_private_refresh(ctx, ("catalog",))
            await _write_scope(ctx.session, account_id)
            if body.expected_version == 0:
                sql = f"""
                    INSERT INTO {FIRST_REPLY_POLICIES} (tenant_id, account_id, working_minutes, version)
                    VALUES (:tenant, :account, :working_minutes, 1)
                    ON CONFLICT DO NOTHING RETURNING version
                """
            else:
                sql = f"""
                    UPDATE {FIRST_REPLY_POLICIES} SET working_minutes=:working_minutes, version=version+1
                    WHERE tenant_id=:tenant AND account_id=:account AND version=:expected_version RETURNING version
                """
            version = await ctx.session.scalar(text(sql), {**body.model_dump(), "tenant": ctx.tenant_id, "account": account_id})
            if version is None:
                raise HTTPException(409, "first_reply_policy_version_conflict")
            await record(auth, "inbox.first_reply_policy_saved", account_id)
            await finish_change(ctx)
            return FirstReplyPolicy(working_minutes=body.working_minutes, version=version, can_manage=True)

    return routes
