"""Account-scoped routing teams and conversation assignments."""
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel, ConfigDict, Field, StrictInt, field_validator
from sqlalchemy import and_, column, func, table, text

from . import conversation_models as cm
from .inbox import read_deadlines
from .inbox_catalog import NAME_CONFLICT_SQL, catalog_read_scope, fingerprint, page_cursor, parse_cursor
from .inbox_collaboration_core import finish_change, mutation_context, prepare_private_refresh
from .inbox_views_schema import SCHEMA, TEAM_ASSIGNMENTS, TEAM_MEMBERS, TEAMS
from .management import record
from .permissions import membership_can

_MAX_VERSION = 9007199254740991
_teams = table("routing_teams", column("tenant_id"), column("account_id"), column("id"), column("name"),
               column("archived"), schema=SCHEMA)
_assignments = table("conversation_team_assignments", column("tenant_id"), column("account_id"),
                     column("conversation_id"), column("team_id"), column("version"), schema=SCHEMA)


class RoutingTeamUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str = Field(min_length=1, max_length=80)
    member_ids: list[UUID] = Field(max_length=200)
    archived: bool = False
    expected_version: StrictInt = Field(ge=0, lt=_MAX_VERSION)

    @field_validator("name", mode="before")
    @classmethod
    def normalize_name(cls, value):
        if isinstance(value, str):
            if any(ord(char) < 32 or ord(char) == 127 for char in value):
                raise ValueError("invalid_team_name")
            return value.strip()
        return value

    @field_validator("member_ids")
    @classmethod
    def unique_members(cls, value):
        if len(set(value)) != len(value):
            raise ValueError("duplicate_team_member")
        return value


class TeamBadge(BaseModel):
    id: UUID
    name: str
    archived: bool


class RoutingTeam(TeamBadge):
    version: int
    mine: bool
    member_ids: list[UUID] | None = None


class RoutingTeamPage(BaseModel):
    items: list[RoutingTeam]
    next_cursor: str | None
    can_manage: bool


class TeamAssignmentUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    team_id: UUID | None
    expected_version: StrictInt = Field(ge=0, lt=_MAX_VERSION)


class TeamAssignment(BaseModel):
    conversation_id: UUID
    team: TeamBadge | None
    version: int
    can_assign: bool


async def teams_installed(session):
    return await session.scalar(text(f"SELECT to_regclass('{TEAMS}') IS NOT NULL"))


def select_team_assignment(query):
    conversation, assignment, team = cm.conversations.c, _assignments.c, _teams.c
    query = query.outerjoin(_assignments, and_(conversation.tenant_id == assignment.tenant_id,
        conversation.account_id == assignment.account_id, conversation.id == assignment.conversation_id))
    query = query.outerjoin(_teams, and_(assignment.tenant_id == team.tenant_id,
        assignment.account_id == team.account_id, assignment.team_id == team.id))
    return query.add_columns(team.id.label("routing_team_id"), team.name.label("routing_team_name"),
        team.archived.label("routing_team_archived"), func.coalesce(assignment.version, 0).label("routing_team_version")), team.id


def team_assignment_view(auth, row):
    team = {"id": row["routing_team_id"], "name": row["routing_team_name"], "archived": row["routing_team_archived"]}
    return {"team": team if team["id"] else None, "version": row["routing_team_version"],
            "can_assign": "inbox:manage" in auth.actions}


async def _write_scope(session, account_id):
    if not await teams_installed(session):
        raise HTTPException(503, "inbox_teams_not_installed")
    await session.execute(text("SELECT set_config('app.routing_team_account', :account, true)"),
                          {"account": str(account_id)})


def router(authenticate):
    routes = APIRouter(prefix="/v1/accounts/{account_id}", tags=["Inbox routing teams"])

    @routes.get("/inbox-teams", response_model=RoutingTeamPage)
    async def list_teams(account_id: UUID, request: Request,
            cursor: str | None = None, limit: int = Query(50, ge=1, le=100), auth=Depends(authenticate)):
        key, member = await catalog_read_scope(auth, request, account_id)
        can_manage = membership_can(member, "inbox:manage", account_id)
        if not await teams_installed(auth.session):
            return {"items": [], "next_cursor": None, "can_manage": False}
        query_hash = fingerprint("routing_teams", account=str(account_id), member=str(member["id"]),
                                 generation=member["access_generation"])
        params = {"tenant": auth.tenant_id, "account": account_id, "limit": limit + 1,
                  "can_manage": can_manage, "actor": member["id"]}
        boundary = ""
        if cursor is not None:
            params["stamp"], params["cursor_id"] = parse_cursor(cursor, query_hash)
            boundary = "AND (t.created_at, t.id) < (:stamp, :cursor_id)"
        rows = (await auth.session.execute(text(f"""
            SELECT t.id, t.name, t.archived, t.version, t.created_at, ARRAY(
                SELECT m.id FROM {TEAM_MEMBERS} tm JOIN public.memberships m
                    ON (m.tenant_id, m.id, m.access_generation)
                    = (tm.tenant_id, tm.membership_id, tm.membership_generation)
                WHERE (tm.tenant_id, tm.account_id, tm.team_id) = (t.tenant_id, t.account_id, t.id)
                    AND m.revoked_at IS NULL AND m.role IN ('owner', 'admin', 'supervisor', 'operator')
                    AND (m.all_accounts OR t.account_id = ANY(m.account_ids))
                    AND (:can_manage OR m.id = :actor)
                ORDER BY m.id
            ) AS members
            FROM {TEAMS} t WHERE t.tenant_id=:tenant AND t.account_id=:account {boundary}
            ORDER BY t.created_at DESC, t.id DESC LIMIT :limit
        """), params)).mappings().all()
        await read_deadlines(auth, request, key, member)
        return {"items": [{**row, "mine": member["id"] in row["members"],
                           "member_ids": row["members"] if can_manage else None} for row in rows[:limit]],
                "next_cursor": page_cursor(rows[limit - 1], query_hash) if len(rows) > limit else None,
                "can_manage": can_manage}

    @routes.put("/inbox-teams/{team_id}", response_model=RoutingTeam)
    async def save_team(account_id: UUID, team_id: UUID, body: RoutingTeamUpdate, request: Request,
            auth=Depends(authenticate)):
        async with mutation_context(auth, request, account_id, action="inbox:manage", target_ids=body.member_ids) as ctx:
            if any(not membership_can(ctx.targets.get(identifier), "messages:send", account_id)
                   for identifier in body.member_ids):
                raise HTTPException(422, "routing_team_member_unavailable")
            await _write_scope(ctx.session, account_id)
            params = {**body.model_dump(exclude={"member_ids"}), "tenant": ctx.tenant_id,
                      "account": account_id, "id": team_id}
            duplicate = await ctx.session.scalar(text(f"""
                SELECT id FROM {TEAMS} WHERE tenant_id=:tenant AND account_id=:account AND id<>:id
                    AND {NAME_CONFLICT_SQL}
            """), params)
            if duplicate is not None:
                raise HTTPException(409, "routing_team_name_conflict")
            await prepare_private_refresh(ctx, ("list", "thread", "catalog"))
            if body.expected_version == 0:
                statement = f"""
                    INSERT INTO {TEAMS} (tenant_id, account_id, id, name, archived, version)
                    VALUES (:tenant, :account, :id, :name, :archived, 1)
                    ON CONFLICT DO NOTHING RETURNING version
                """
            else:
                statement = f"""
                    UPDATE {TEAMS} SET name=:name, archived=:archived, version=version+1
                    WHERE tenant_id=:tenant AND account_id=:account AND id=:id AND version=:expected_version
                    RETURNING version
                """
            version = await ctx.session.scalar(text(statement), params)
            if version is None:
                raise HTTPException(409, "routing_team_version_conflict")
            await ctx.session.execute(text(f"""
                DELETE FROM {TEAM_MEMBERS} WHERE tenant_id=:tenant AND account_id=:account AND team_id=:id
            """), params)
            members = sorted(body.member_ids)
            if members:
                await ctx.session.execute(text(f"""
                    INSERT INTO {TEAM_MEMBERS} (tenant_id, account_id, team_id, membership_id, membership_generation)
                    VALUES (:tenant, :account, :id, :member, :generation)
                """), [{**params, "member": identifier, "generation": ctx.targets[identifier]["access_generation"]}
                        for identifier in members])
            await record(auth, "inbox.routing_team_saved", team_id)
            await finish_change(ctx)
            return {"id": team_id, "name": body.name, "archived": body.archived, "version": version,
                    "mine": ctx.member["id"] in members, "member_ids": members}

    @routes.put("/inbox-team-assignments/{conversation_id}", response_model=TeamAssignment)
    async def assign_team(account_id: UUID, conversation_id: UUID, body: TeamAssignmentUpdate, request: Request,
            auth=Depends(authenticate)):
        async with mutation_context(auth, request, account_id, conversation_id=conversation_id,
                action="inbox:manage") as ctx:
            await _write_scope(ctx.session, account_id)
            params = {**body.model_dump(), "tenant": ctx.tenant_id, "account": account_id,
                      "conversation": conversation_id}
            team = None
            if body.team_id is not None:
                team = (await ctx.session.execute(text(f"""
                    SELECT id, name, archived FROM {TEAMS} WHERE tenant_id=:tenant AND account_id=:account
                        AND id=:team_id AND NOT archived
                """), params)).mappings().first()
                if team is None:
                    raise HTTPException(422, "routing_team_unavailable")
            await prepare_private_refresh(ctx, ("list", "thread"))
            if body.expected_version == 0:
                statement = f"""
                    INSERT INTO {TEAM_ASSIGNMENTS} (tenant_id, account_id, conversation_id, team_id, version)
                    VALUES (:tenant, :account, :conversation, :team_id, 1)
                    ON CONFLICT DO NOTHING RETURNING version
                """
            else:
                statement = f"""
                    UPDATE {TEAM_ASSIGNMENTS} SET team_id=:team_id, version=version+1
                    WHERE tenant_id=:tenant AND account_id=:account AND conversation_id=:conversation
                        AND version=:expected_version RETURNING version
                """
            version = await ctx.session.scalar(text(statement), params)
            if version is None:
                raise HTTPException(409, "routing_team_assignment_conflict")
            await record(auth, "conversation.team_assigned" if team else "conversation.team_cleared", conversation_id)
            await finish_change(ctx)
            return {"conversation_id": conversation_id, "team": team, "version": version, "can_assign": True}

    return routes
