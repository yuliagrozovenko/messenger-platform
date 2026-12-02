"""Opt-in routing of live, unassigned conversations to available team members."""
from datetime import datetime
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field, StrictInt
from sqlalchemy import insert, text, update

from . import conversation_models as cm, models as m
from .inbox import read_deadlines
from .inbox_catalog import catalog_read_scope
from .inbox_collaboration_core import finish_change, mutation_context, prepare_private_refresh
from .inbox_views_schema import ROUTING_OPERATORS, ROUTING_SETTINGS, TEAM_ASSIGNMENTS, TEAM_MEMBERS, TEAMS
from .management import record

_MAX_VERSION = 9007199254740991
_ACTIVE_ASSIGNEES = """SELECT assignee_membership_id, count(*) AS occupied FROM public.conversations
    WHERE tenant_id=:tenant AND account_id=:account AND status='open' AND assignee_membership_id IS NOT NULL
    GROUP BY assignee_membership_id"""


class RoutingSettingsUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    enabled: bool
    default_team_id: UUID | None
    expected_version: StrictInt = Field(ge=0, lt=_MAX_VERSION)


class RoutingSettings(BaseModel):
    enabled: bool
    default_team_id: UUID | None
    version: int


class AvailabilityUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    available: bool
    capacity: StrictInt = Field(ge=1, le=100)
    expected_version: StrictInt = Field(ge=0, lt=_MAX_VERSION)


class RoutingAvailability(BaseModel):
    available_until: datetime | None
    capacity: int
    occupied: int
    version: int


class RoutingState(BaseModel):
    settings: RoutingSettings
    availability: RoutingAvailability
    can_manage: bool


async def _installed(session):
    return await session.scalar(text(f"SELECT to_regclass('{ROUTING_SETTINGS}') IS NOT NULL"))


async def _write_account_scope(session, account_id):
    await session.execute(text("SELECT set_config('app.routing_team_account', :account, true)"),
                          {"account": str(account_id)})


async def _write_operator_scope(session, member):
    await session.execute(text("""
        SELECT set_config('app.routing_operator_member', :member, true),
               set_config('app.routing_operator_generation', :generation, true)
    """), {"member": str(member["id"]), "generation": str(member["access_generation"])})


async def _availability(session, params):
    return (await session.execute(text(f"""
        SELECT CASE WHEN p.available_until > clock_timestamp() THEN p.available_until END AS available_until,
            coalesce(p.capacity, 5) AS capacity, coalesce(p.version, 0) AS version, coalesce(w.occupied, 0) AS occupied
        FROM (SELECT CAST(:member AS uuid) AS id) member
        LEFT JOIN {ROUTING_OPERATORS} p ON p.tenant_id=:tenant AND p.account_id=:account
            AND p.membership_id=member.id AND p.membership_generation=:generation
        CROSS JOIN (SELECT count(*) AS occupied FROM public.conversations
            WHERE tenant_id=:tenant AND account_id=:account AND status='open' AND assignee_membership_id=:member) w
    """), params)).mappings().one()


async def route_live_incoming(session, conversation):
    """Caller owns the account mutex and just allocated a live incoming sequence."""
    if (conversation["status"] != "open" or conversation["assignee_membership_id"] is not None
            or conversation["control_mode"] != "shared" or conversation["control_version"] >= _MAX_VERSION):
        return
    if not await _installed(session):
        return
    params = {"tenant": conversation["tenant_id"], "account": conversation["account_id"],
              "conversation": conversation["id"]}
    route = (await session.execute(text(f"""
        SELECT t.id, a.team_id AS assigned_team
        FROM {ROUTING_SETTINGS} s
        LEFT JOIN {TEAM_ASSIGNMENTS} a ON a.tenant_id=s.tenant_id AND a.account_id=s.account_id
            AND a.conversation_id=:conversation
        JOIN {TEAMS} t ON t.tenant_id=s.tenant_id AND t.account_id=s.account_id
            AND t.id=coalesce(a.team_id, s.default_team_id) AND NOT t.archived
        WHERE s.tenant_id=:tenant AND s.account_id=:account AND s.enabled
    """), params)).mappings().first()
    if route is None:
        return
    params["team"] = route["id"]
    await _write_account_scope(session, conversation["account_id"])
    if route["assigned_team"] is None:
        await session.execute(text(f"""
            INSERT INTO {TEAM_ASSIGNMENTS} AS a (tenant_id, account_id, conversation_id, team_id, version)
            VALUES (:tenant, :account, :conversation, :team, 1)
            ON CONFLICT (tenant_id, account_id, conversation_id) DO UPDATE
                SET team_id=excluded.team_id, version=least(a.version+1, 9007199254740991)
        """), params)

    member = (await session.execute(text(f"""
        SELECT m.id, m.access_generation
        FROM {TEAM_MEMBERS} tm
        JOIN public.memberships m ON (m.tenant_id, m.id, m.access_generation)
            = (tm.tenant_id, tm.membership_id, tm.membership_generation)
        JOIN {ROUTING_OPERATORS} p ON (p.tenant_id, p.account_id, p.membership_id, p.membership_generation)
            = (tm.tenant_id, tm.account_id, tm.membership_id, tm.membership_generation)
        LEFT JOIN ({_ACTIVE_ASSIGNEES}) w ON w.assignee_membership_id=m.id
        WHERE tm.tenant_id=:tenant AND tm.account_id=:account AND tm.team_id=:team
            AND m.revoked_at IS NULL AND m.role IN ('owner', 'admin', 'supervisor', 'operator')
            AND (m.all_accounts OR :account=ANY(m.account_ids))
            AND p.available_until>clock_timestamp() AND coalesce(w.occupied, 0)<p.capacity
        ORDER BY coalesce(w.occupied, 0), p.last_assigned_at NULLS FIRST, m.id
        LIMIT 1 FOR SHARE OF m
    """), params)).mappings().first()
    if member is None:
        return
    await _write_operator_scope(session, member)
    # A membership fence may have waited. Check the availability deadline again
    # before the assignment, without moving the preference version.
    accepted = await session.scalar(text(f"""
        UPDATE {ROUTING_OPERATORS} SET last_assigned_at=clock_timestamp()
        WHERE tenant_id=:tenant AND account_id=:account AND membership_id=:member
            AND membership_generation=:generation AND available_until>clock_timestamp()
        RETURNING membership_id
    """), {**params, "member": member["id"], "generation": member["access_generation"]})
    if accepted is None:
        return
    await session.execute(update(cm.conversations).where(cm.conversations.c.id == conversation["id"],
        cm.conversations.c.tenant_id == conversation["tenant_id"]).values(
            assignee_membership_id=accepted, control_version=cm.conversations.c.control_version + 1))
    await session.execute(insert(m.audit).values(id=uuid4(), tenant_id=conversation["tenant_id"],
        action="conversation.auto_assigned", object_id=conversation["id"]))


def router(authenticate):
    routes = APIRouter(prefix="/v1/accounts/{account_id}/inbox-auto-routing", tags=["Inbox automatic routing"])

    @routes.get("", response_model=RoutingState)
    async def get_state(account_id: UUID, request: Request, auth=Depends(authenticate)):
        key, member = await catalog_read_scope(auth, request, account_id)
        state = {"enabled": False, "default_team_id": None, "version": 0}
        availability = {"available_until": None, "capacity": 5, "occupied": 0, "version": 0}
        installed = await _installed(auth.session)
        if installed:
            params = {"tenant": auth.tenant_id, "account": account_id, "member": member["id"],
                      "generation": member["access_generation"]}
            row = (await auth.session.execute(text(f"""
                SELECT enabled, default_team_id, version FROM {ROUTING_SETTINGS}
                WHERE tenant_id=:tenant AND account_id=:account
            """), params)).mappings().first()
            if row:
                state = dict(row)
            availability = await _availability(auth.session, params)
        await read_deadlines(auth, request, key, member)
        return {"settings": state, "availability": availability,
                "can_manage": installed and "inbox:manage" in auth.actions}

    @routes.put("/settings", response_model=RoutingSettings)
    async def save_settings(account_id: UUID, body: RoutingSettingsUpdate, request: Request, auth=Depends(authenticate)):
        async with mutation_context(auth, request, account_id, action="inbox:manage") as ctx:
            if not await _installed(ctx.session):
                raise HTTPException(503, "inbox_routing_not_installed")
            params = {**body.model_dump(), "tenant": ctx.tenant_id, "account": account_id}
            if body.default_team_id is not None and not await ctx.session.scalar(text(f"""
                SELECT 1 FROM {TEAMS} WHERE tenant_id=:tenant AND account_id=:account AND id=:default_team_id
                    AND (NOT :enabled OR NOT archived)
            """), params):
                raise HTTPException(422, "routing_team_unavailable")
            await prepare_private_refresh(ctx, ("catalog",))
            await _write_account_scope(ctx.session, account_id)
            if body.expected_version == 0:
                statement = f"""
                    INSERT INTO {ROUTING_SETTINGS} (tenant_id, account_id, enabled, default_team_id, version)
                    VALUES (:tenant, :account, :enabled, :default_team_id, 1)
                    ON CONFLICT DO NOTHING RETURNING version
                """
            else:
                statement = f"""
                    UPDATE {ROUTING_SETTINGS} SET enabled=:enabled, default_team_id=:default_team_id, version=version+1
                    WHERE tenant_id=:tenant AND account_id=:account AND version=:expected_version RETURNING version
                """
            version = await ctx.session.scalar(text(statement), params)
            if version is None:
                raise HTTPException(409, "routing_settings_version_conflict")
            await record(auth, "inbox.auto_routing_saved", account_id)
            await finish_change(ctx)
            return {"enabled": body.enabled, "default_team_id": body.default_team_id, "version": version}

    @routes.put("/availability", response_model=RoutingAvailability)
    async def save_availability(account_id: UUID, body: AvailabilityUpdate, request: Request, auth=Depends(authenticate)):
        async with mutation_context(auth, request, account_id, action="inbox:write") as ctx:
            if not await _installed(ctx.session):
                raise HTTPException(503, "inbox_routing_not_installed")
            params = {**body.model_dump(), "tenant": ctx.tenant_id, "account": account_id,
                      "member": ctx.member["id"], "generation": ctx.member["access_generation"]}
            await prepare_private_refresh(ctx, ("catalog",), personal=True)
            await _write_account_scope(ctx.session, account_id)
            await _write_operator_scope(ctx.session, ctx.member)
            expiry = "CASE WHEN :available THEN clock_timestamp()+interval '8 hours' END"
            if body.expected_version == 0:
                statement = f"""
                    INSERT INTO {ROUTING_OPERATORS} (tenant_id, account_id, membership_id, membership_generation,
                        available_until, capacity, version)
                    VALUES (:tenant, :account, :member, :generation, {expiry}, :capacity, 1)
                    ON CONFLICT DO NOTHING RETURNING version
                """
            else:
                statement = f"""
                    UPDATE {ROUTING_OPERATORS} SET available_until={expiry}, capacity=:capacity, version=version+1
                    WHERE tenant_id=:tenant AND account_id=:account AND membership_id=:member
                        AND membership_generation=:generation AND version=:expected_version RETURNING version
                """
            if await ctx.session.scalar(text(statement), params) is None:
                raise HTTPException(409, "routing_availability_version_conflict")
            availability = await _availability(ctx.session, params)
            await finish_change(ctx)
            return availability

    return routes
