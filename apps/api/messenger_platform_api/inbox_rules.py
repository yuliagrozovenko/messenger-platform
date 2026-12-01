"""Ordered, account-scoped routing rules for the first live incoming message."""
import json
import unicodedata
from typing import Annotated, Literal
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, StrictInt, field_validator, model_validator
from sqlalchemy import and_, column, insert, table, text
from starlette.concurrency import run_in_threadpool

from . import conversation_models as cm, models as m
from .inbox import read_deadlines
from .inbox_calendar import load_calendar, working_deadline
from .inbox_catalog import bounded_text, catalog_read_scope
from .inbox_collaboration_core import finish_change, mutation_context, prepare_private_refresh
from .inbox_priorities import Priority
from .inbox_views_schema import PRIORITIES, RULE_HITS, RULE_SETS, SCHEMA, TEAM_ASSIGNMENTS, TEAMS
from .management import record

_MAX_VERSION = 9007199254740991
_hits = table("conversation_routing_rules", column("tenant_id"), column("account_id"), column("conversation_id"),
              column("rule_name"), column("team_name"), column("priority"), column("applied_at"), schema=SCHEMA)


def _normalize(value):
    return unicodedata.normalize("NFKC", value).casefold()


class RoutingRule(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: UUID
    name: str = Field(min_length=1, max_length=80)
    enabled: bool
    contains: str | None = Field(max_length=160)
    schedule: Literal["any", "working", "outside"]
    team_id: UUID | None
    priority: Priority | None

    @field_validator("name")
    @classmethod
    def clean_name(cls, value):
        value = bounded_text(value, characters=80, octets=320).strip()
        if any(ord(char) < 32 or ord(char) == 127 for char in value):
            raise ValueError("invalid_rule_name")
        return value

    @field_validator("contains")
    @classmethod
    def clean_condition(cls, value):
        return bounded_text(value, characters=160, octets=640).strip() if value is not None else None

    @model_validator(mode="after")
    def has_action(self):
        if self.team_id is None and self.priority is None:
            raise ValueError("routing_rule_requires_action")
        return self


Rules = Annotated[list[RoutingRule], Field(max_length=30)]


class RuleSet(BaseModel):
    model_config = ConfigDict(extra="forbid")
    rules: Rules

    @field_validator("rules")
    @classmethod
    def unique_rules(cls, value):
        if len({rule.id for rule in value}) != len(value) or len({_normalize(rule.name) for rule in value}) != len(value):
            raise ValueError("routing_rules_require_unique_ids_and_names")
        return value


class RuleSetState(RuleSet):
    version: int


class RuleSetUpdate(RuleSet):
    expected_version: StrictInt = Field(ge=0, lt=_MAX_VERSION)


class RulePreview(RuleSet):
    received_at: AwareDatetime
    message: str = Field(max_length=4096)

    @field_validator("message")
    @classmethod
    def valid_message(cls, value):
        return bounded_text(value, characters=4096, octets=16384)


class RulePreviewResult(BaseModel):
    working_time: bool
    rule_id: UUID | None
    rule_name: str | None
    team_name: str | None
    priority: Priority | None


async def rules_installed(session):
    return await session.scalar(text(f"SELECT to_regclass('{RULE_SETS}') IS NOT NULL"))


async def _load(session, tenant_id, account_id):
    stored = (await session.execute(text(f"""
        SELECT rules, version FROM {RULE_SETS} WHERE tenant_id=:tenant AND account_id=:account
    """), {"tenant": tenant_id, "account": account_id})).mappings().first()
    return RuleSetState(**stored) if stored is not None else RuleSetState(rules=[], version=0)


async def _referenced_teams(session, tenant_id, account_id, rules):
    ids = {rule.team_id for rule in rules if rule.team_id is not None}
    if not ids:
        return {}
    rows = (await session.execute(text(f"""
        SELECT id, name, archived FROM {TEAMS} WHERE tenant_id=:tenant AND account_id=:account AND id=ANY(:ids)
    """), {"tenant": tenant_id, "account": account_id, "ids": list(ids)})).mappings()
    return {row["id"]: row for row in rows}


def match_rule(rules, teams, message, working_time):
    haystack = _normalize(message)
    for rule in rules:
        if not rule.enabled or (rule.contains is not None and _normalize(rule.contains) not in haystack):
            continue
        if (rule.schedule == "working" and not working_time) or (rule.schedule == "outside" and working_time):
            continue
        if rule.team_id is not None and (rule.team_id not in teams or teams[rule.team_id]["archived"]):
            continue
        return rule
    return None


async def _working_time(session, tenant_id, account_id, received_at):
    calendar, _ = await load_calendar(session, tenant_id, account_id)
    return (await run_in_threadpool(working_deadline, calendar, received_at, 1)).is_open


async def _write_scope(session, account_id):
    await session.execute(text("SELECT set_config('app.inbox_routing_rule_account', :account, true)"),
                          {"account": str(account_id)})


async def apply_routing_rule(session, conversation, message):
    """Called for the first live incoming under the account mutex, before auto-assignment."""
    if (conversation["status"] != "open" or conversation["control_mode"] != "shared"
            or conversation["assignee_membership_id"] is not None or not await rules_installed(session)):
        return
    tenant_id, account_id = conversation["tenant_id"], conversation["account_id"]
    policy = await _load(session, tenant_id, account_id)
    rules = [rule for rule in policy.rules if rule.enabled]
    if not rules:
        return
    teams = await _referenced_teams(session, tenant_id, account_id, rules)
    working = await _working_time(session, tenant_id, account_id, conversation["last_activity_at"]) if any(
        rule.schedule != "any" for rule in rules) else True
    rule = match_rule(rules, teams, message, working)
    if rule is None:
        return
    params = {"tenant": tenant_id, "account": account_id, "conversation": conversation["id"],
              "team": rule.team_id, "priority": rule.priority}
    await session.execute(text("""
        SELECT set_config('app.routing_team_account', :account, true),
            set_config('app.conversation_priority_account', :account, true)
    """), {"account": str(account_id)})
    changed_team = None
    if rule.team_id is not None:
        changed_team = await session.scalar(text(f"""
            INSERT INTO {TEAM_ASSIGNMENTS} AS assigned (tenant_id, account_id, conversation_id, team_id, version)
            VALUES (:tenant, :account, :conversation, :team, 1)
            ON CONFLICT (tenant_id, account_id, conversation_id) DO UPDATE
                SET team_id=excluded.team_id, version=assigned.version+1
                WHERE assigned.team_id IS NULL AND assigned.version<{_MAX_VERSION}
            RETURNING team_id
        """), params)
    changed_priority = None
    if rule.priority is not None:
        changed_priority = await session.scalar(text(f"""
            INSERT INTO {PRIORITIES} (tenant_id, account_id, conversation_id, priority, version)
            VALUES (:tenant, :account, :conversation, :priority, 1)
            ON CONFLICT DO NOTHING RETURNING priority
        """), params)
    if changed_team is None and changed_priority is None:
        return
    await _write_scope(session, account_id)
    await session.execute(text(f"""
        INSERT INTO {RULE_HITS} (tenant_id, account_id, conversation_id, rule_id, rule_name, rule_version,
            inbound_sequence, team_name, priority)
        VALUES (:tenant, :account, :conversation, :rule_id, :name, :version, :inbound, :team_name, :priority)
    """), {**params, "rule_id": rule.id, "name": rule.name, "version": policy.version,
           "inbound": conversation["last_inbound_live_sequence"], "priority": changed_priority,
           "team_name": teams[changed_team]["name"] if changed_team is not None else None})
    await session.execute(insert(m.audit).values(id=uuid4(), tenant_id=tenant_id,
        action="conversation.routing_rule_applied", object_id=conversation["id"]))


def select_rule_hit(query):
    c, h = cm.conversations.c, _hits.c
    return query.outerjoin(_hits, and_(c.tenant_id == h.tenant_id, c.account_id == h.account_id,
        c.id == h.conversation_id)).add_columns(h.applied_at.label("rule_applied_at"), h.rule_name,
        h.team_name.label("rule_team_name"), h.priority.label("rule_priority"))


def rule_hit_view(row):
    return {"at": row["rule_applied_at"].isoformat(), "name": row["rule_name"],
            "team_name": row["rule_team_name"], "priority": row["rule_priority"]}


def router(authenticate):
    routes = APIRouter(prefix="/v1/accounts/{account_id}/inbox-routing-rules", tags=["Inbox routing rules"])

    @routes.get("", response_model=RuleSetState)
    async def get_rules(account_id: UUID, request: Request, auth=Depends(authenticate)):
        key, member = await catalog_read_scope(auth, request, account_id, action="inbox:manage")
        if not await rules_installed(auth.session):
            raise HTTPException(503, "inbox_rules_not_installed")
        state = await _load(auth.session, auth.tenant_id, account_id)
        await read_deadlines(auth, request, key, member)
        return state

    @routes.put("", response_model=RuleSetState)
    async def save_rules(account_id: UUID, body: RuleSetUpdate, request: Request, auth=Depends(authenticate)):
        async with mutation_context(auth, request, account_id, action="inbox:manage") as ctx:
            if not await rules_installed(ctx.session):
                raise HTTPException(503, "inbox_rules_not_installed")
            teams = await _referenced_teams(ctx.session, ctx.tenant_id, account_id, body.rules)
            if any(rule.team_id is not None and rule.team_id not in teams for rule in body.rules):
                raise HTTPException(422, "routing_team_unavailable")
            await prepare_private_refresh(ctx, ("catalog",))
            await _write_scope(ctx.session, account_id)
            if body.expected_version == 0:
                sql = f"""
                    INSERT INTO {RULE_SETS} (tenant_id, account_id, rules, version)
                    VALUES (:tenant, :account, CAST(:rules AS jsonb), 1)
                    ON CONFLICT DO NOTHING RETURNING version
                """
            else:
                sql = f"""
                    UPDATE {RULE_SETS} SET rules=CAST(:rules AS jsonb), version=version+1
                    WHERE tenant_id=:tenant AND account_id=:account AND version=:version RETURNING version
                """
            payload = json.dumps(body.model_dump(mode="json")["rules"], ensure_ascii=False)
            version = await ctx.session.scalar(text(sql), {"tenant": ctx.tenant_id, "account": account_id,
                "version": body.expected_version, "rules": payload})
            if version is None:
                raise HTTPException(409, "routing_rules_version_conflict")
            await record(auth, "inbox.routing_rules_saved", account_id)
            await finish_change(ctx)
            return RuleSetState(rules=body.rules, version=version)

    @routes.post("/preview", response_model=RulePreviewResult)
    async def preview_rules(account_id: UUID, body: RulePreview, request: Request, auth=Depends(authenticate)):
        key, member = await catalog_read_scope(auth, request, account_id, action="inbox:manage")
        if not await rules_installed(auth.session):
            raise HTTPException(503, "inbox_rules_not_installed")
        teams = await _referenced_teams(auth.session, auth.tenant_id, account_id, body.rules)
        try:
            working = await _working_time(auth.session, auth.tenant_id, account_id, body.received_at)
        except OverflowError:
            raise HTTPException(422, "working_calendar_date_out_of_range") from None
        rule = match_rule(body.rules, teams, body.message, working)
        await read_deadlines(auth, request, key, member)
        return RulePreviewResult(working_time=working, rule_id=rule.id if rule else None,
            rule_name=rule.name if rule else None, team_name=teams[rule.team_id]["name"] if rule and rule.team_id else None,
            priority=rule.priority if rule else None)

    return routes
