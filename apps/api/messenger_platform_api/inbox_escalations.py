"""Account settings and durable, one-time escalation of first-reply SLA breaches."""
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field, StrictInt
from sqlalchemy import and_, column, insert, table, text

from . import conversation_models as cm, models as m
from .inbox import read_deadlines
from .inbox_catalog import catalog_read_scope
from .inbox_collaboration_core import finish_change, mutation_context, prepare_private_refresh
from .inbox_realtime import append_refresh, prepare_stream
from .inbox_views_schema import (
    ESCALATION_POLICIES, ESCALATIONS, FIRST_REPLY_CLOCKS, PRIORITIES, SCHEMA, SNOOZES, TEAM_ASSIGNMENTS, TEAMS,
)
from .management import record

_MAX_VERSION = 9007199254740991
_events = table("first_reply_escalations", column("tenant_id"), column("account_id"), column("conversation_id"),
                column("team_name"), column("escalated_at"), schema=SCHEMA)

_DUE = f"""
    FROM {FIRST_REPLY_CLOCKS} clock
    JOIN {ESCALATION_POLICIES} p USING (tenant_id, account_id)
    JOIN {TEAMS} team ON (team.tenant_id, team.account_id, team.id)=(p.tenant_id, p.account_id, p.team_id)
    JOIN public.messenger_accounts a ON (a.tenant_id, a.id)=(clock.tenant_id, clock.account_id)
    JOIN public.conversations c ON (c.tenant_id, c.account_id, c.id)
        =(clock.tenant_id, clock.account_id, clock.conversation_id)
    WHERE clock.tenant_id=:tenant AND clock.answered_at IS NULL AND NOT team.archived
        AND clock.due_at < statement_timestamp() - make_interval(mins => p.delay_minutes)
        AND a.status NOT IN ('deleting', 'deleted') AND c.status='open' AND c.control_mode='shared'
        AND NOT EXISTS (SELECT 1 FROM {ESCALATIONS} e WHERE (e.tenant_id, e.account_id, e.conversation_id)
            =(clock.tenant_id, clock.account_id, clock.conversation_id))
        AND NOT EXISTS (SELECT 1 FROM {SNOOZES} s WHERE (s.tenant_id, s.account_id, s.conversation_id)
            =(clock.tenant_id, clock.account_id, clock.conversation_id)
            AND s.inbound_sequence=c.last_inbound_live_sequence AND s.wake_at>statement_timestamp())
        AND NOT EXISTS (SELECT 1 FROM {TEAM_ASSIGNMENTS} ta WHERE (ta.tenant_id, ta.account_id, ta.conversation_id)
            =(clock.tenant_id, clock.account_id, clock.conversation_id) AND ta.version>={_MAX_VERSION}
            AND ta.team_id IS DISTINCT FROM team.id)
"""


class EscalationPolicy(BaseModel):
    team_id: UUID | None
    delay_minutes: StrictInt = Field(ge=0, le=1440)
    version: int
    can_manage: bool


class EscalationPolicyUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    team_id: UUID | None
    delay_minutes: StrictInt = Field(ge=0, le=1440)
    expected_version: StrictInt = Field(ge=0, lt=_MAX_VERSION)


async def escalations_installed(session):
    return await session.scalar(text(f"SELECT to_regclass('{ESCALATIONS}') IS NOT NULL"))


def select_escalation(query):
    c, e = cm.conversations.c, _events.c
    return query.outerjoin(_events, and_(c.tenant_id == e.tenant_id, c.account_id == e.account_id,
        c.id == e.conversation_id)).add_columns(e.escalated_at, e.team_name.label("escalation_team_name"))


def escalation_view(row):
    stamp = row.get("escalated_at")
    return {"at": stamp.isoformat(), "team_name": row["escalation_team_name"]} if stamp is not None else None


async def _write_scope(session, account_id):
    await session.execute(text("SELECT set_config('app.inbox_escalation_account', :account, true)"),
                          {"account": str(account_id)})


async def escalate_one(session, tenant_id):
    """Lock one account without blocking other worker turns, then recheck its oldest breach."""
    if not await escalations_installed(session):
        return False
    params = {"tenant": tenant_id}
    account = await session.scalar(text(f"""
        SELECT a.id {_DUE}
        ORDER BY clock.due_at, clock.conversation_id LIMIT 1 FOR NO KEY UPDATE OF a SKIP LOCKED
    """), params)
    if account is None:
        return False
    params["account"] = account
    row = (await session.execute(text(f"""
        SELECT c.id, c.synthetic, team.id AS team_id, team.name AS team_name, p.version {_DUE}
        AND a.id=:account ORDER BY clock.due_at, clock.conversation_id LIMIT 1 FOR NO KEY UPDATE OF c
    """), params)).mappings().first()
    if row is None:
        return False
    params.update(conversation=row["id"], team_id=row["team_id"], team_name=row["team_name"], version=row["version"])
    realtime = await prepare_stream(session, tenant_id, account, synthetic=row["synthetic"])
    await _write_scope(session, account)
    await session.execute(text("""
        SELECT set_config('app.routing_team_account', :account, true),
            set_config('app.conversation_priority_account', :account, true)
    """), {"account": str(account)})
    await session.execute(text(f"""
        INSERT INTO {TEAM_ASSIGNMENTS} AS assigned (tenant_id, account_id, conversation_id, team_id, version)
        VALUES (:tenant, :account, :conversation, :team_id, 1)
        ON CONFLICT (tenant_id, account_id, conversation_id) DO UPDATE
            SET team_id=excluded.team_id, version=assigned.version+1
            WHERE assigned.team_id IS DISTINCT FROM excluded.team_id
    """), params)
    await session.execute(text(f"""
        INSERT INTO {PRIORITIES} AS existing (tenant_id, account_id, conversation_id, priority, version)
        VALUES (:tenant, :account, :conversation, 'high', 1)
        ON CONFLICT (tenant_id, account_id, conversation_id) DO UPDATE
            SET priority=excluded.priority, version=existing.version+1
            WHERE existing.priority IN ('low', 'normal') AND existing.version<{_MAX_VERSION}
    """), params)
    await session.execute(text(f"""
        INSERT INTO {ESCALATIONS} (tenant_id, account_id, conversation_id, team_id, team_name, policy_version)
        VALUES (:tenant, :account, :conversation, :team_id, :team_name, :version)
    """), params)
    await session.execute(insert(m.audit).values(id=uuid4(), tenant_id=tenant_id,
        action="conversation.first_reply_escalated", object_id=row["id"]))
    await append_refresh(session, realtime, ("list", "thread"))
    return True


def router(authenticate):
    routes = APIRouter(prefix="/v1/accounts/{account_id}/inbox-first-reply/escalation", tags=["Inbox first reply escalation"])

    @routes.get("", response_model=EscalationPolicy)
    async def get_policy(account_id: UUID, request: Request, auth=Depends(authenticate)):
        key, member = await catalog_read_scope(auth, request, account_id)
        installed = await escalations_installed(auth.session)
        values = {"team_id": None, "delay_minutes": 0, "version": 0}
        if installed:
            row = (await auth.session.execute(text(f"""
                SELECT team_id, delay_minutes, version FROM {ESCALATION_POLICIES}
                WHERE tenant_id=:tenant AND account_id=:account
            """), {"tenant": auth.tenant_id, "account": account_id})).mappings().first()
            if row:
                values = dict(row)
        await read_deadlines(auth, request, key, member)
        return EscalationPolicy(**values, can_manage=installed and "inbox:manage" in auth.actions)

    @routes.put("", response_model=EscalationPolicy)
    async def save_policy(account_id: UUID, body: EscalationPolicyUpdate, request: Request, auth=Depends(authenticate)):
        async with mutation_context(auth, request, account_id, action="inbox:manage") as ctx:
            if not await escalations_installed(ctx.session):
                raise HTTPException(503, "inbox_escalation_not_installed")
            params = {**body.model_dump(), "tenant": ctx.tenant_id, "account": account_id}
            if body.team_id is not None and not await ctx.session.scalar(text(f"""
                SELECT 1 FROM {TEAMS} WHERE tenant_id=:tenant AND account_id=:account AND id=:team_id AND NOT archived
            """), params):
                raise HTTPException(422, "routing_team_unavailable")
            await prepare_private_refresh(ctx, ("catalog",))
            await _write_scope(ctx.session, account_id)
            if body.expected_version == 0:
                statement = f"""
                    INSERT INTO {ESCALATION_POLICIES} (tenant_id, account_id, team_id, delay_minutes, version)
                    VALUES (:tenant, :account, :team_id, :delay_minutes, 1)
                    ON CONFLICT DO NOTHING RETURNING version
                """
            else:
                statement = f"""
                    UPDATE {ESCALATION_POLICIES} SET team_id=:team_id, delay_minutes=:delay_minutes, version=version+1
                    WHERE tenant_id=:tenant AND account_id=:account AND version=:expected_version RETURNING version
                """
            version = await ctx.session.scalar(text(statement), params)
            if version is None:
                raise HTTPException(409, "escalation_policy_version_conflict")
            await record(auth, "inbox.first_reply_escalation_saved", account_id)
            await finish_change(ctx)
            return EscalationPolicy(team_id=body.team_id, delay_minutes=body.delay_minutes, version=version, can_manage=True)

    return routes
