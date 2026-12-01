"""Time-based deferral of open Inbox conversations."""
from datetime import timezone
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, StrictInt, field_validator
from sqlalchemy import and_, case, column, func, table, text

from . import conversation_models as cm
from .inbox_collaboration_core import finish_change, mutation_context, prepare_private_refresh
from .inbox_views_schema import SCHEMA, SNOOZES
from .management import record

_MAX_VERSION = 9007199254740991
_snoozes = table("conversation_snoozes", column("tenant_id"), column("account_id"), column("conversation_id"),
                column("wake_at"), column("inbound_sequence"), column("version"), schema=SCHEMA)


class SnoozeUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    until: AwareDatetime | None
    expected_version: StrictInt = Field(ge=0, lt=_MAX_VERSION)
    expected_inbound_sequence: StrictInt = Field(ge=0, le=_MAX_VERSION)

    @field_validator("until", mode="before")
    @classmethod
    def require_timestamp(cls, value):
        if value is not None and (not isinstance(value, str) or len(value) < 17 or value[10] not in "Tt "):
            raise ValueError("invalid_snooze_timestamp")
        return value

    @field_validator("until")
    @classmethod
    def normalize_timestamp(cls, value):
        if value is not None:
            try:
                return value.astimezone(timezone.utc)
            except OverflowError:
                raise ValueError("invalid_snooze_timestamp") from None
        return None


class ConversationSnooze(BaseModel):
    conversation_id: UUID
    until: AwareDatetime | None
    version: int
    can_edit: bool


async def snooze_installed(session):
    return await session.scalar(text(f"SELECT to_regclass('{SNOOZES}') IS NOT NULL"))


def select_snooze(query):
    conversation = cm.conversations.c
    state = _snoozes.c
    until = case((and_(conversation.status == "open",
        state.inbound_sequence == conversation.last_inbound_live_sequence,
        state.wake_at > func.statement_timestamp()), state.wake_at), else_=None)
    query = query.outerjoin(_snoozes, and_(conversation.tenant_id == state.tenant_id,
        conversation.account_id == state.account_id, conversation.id == state.conversation_id))
    return query.add_columns(until.label("snooze_until"), func.coalesce(state.version, 0).label("snooze_version")), until


def can_snooze(auth, row):
    return row["status"] == "open" and "inbox:write" in auth.actions and (
        "inbox:manage" in auth.actions or row["assignee_membership_id"] == auth.membership_id)


def snooze_view(auth, row):
    until = row["snooze_until"]
    return {"until": until.isoformat() if until is not None else None,
            "version": row["snooze_version"], "can_edit": can_snooze(auth, row)}


async def _write_scope(session, account_id):
    await session.execute(text("SELECT set_config('app.conversation_snooze_account', :account, true)"),
                          {"account": str(account_id)})


async def clear_on_resolve(session, tenant_id, account_id, conversation_id):
    if not await snooze_installed(session):
        return
    await _write_scope(session, account_id)
    await session.execute(text(f"""
        UPDATE {SNOOZES} SET wake_at=NULL, version=least(version+1, 9007199254740991)
        WHERE tenant_id=:tenant AND account_id=:account AND conversation_id=:conversation AND wake_at IS NOT NULL
    """), {"tenant": tenant_id, "account": account_id, "conversation": conversation_id})


def router(authenticate):
    routes = APIRouter(tags=["Inbox snoozes"])

    @routes.put("/v1/accounts/{account_id}/inbox-snoozes/{conversation_id}", response_model=ConversationSnooze)
    async def snooze(account_id: UUID, conversation_id: UUID, body: SnoozeUpdate, request: Request,
            auth=Depends(authenticate)):
        async with mutation_context(auth, request, account_id, conversation_id=conversation_id) as ctx:
            if not can_snooze(auth, ctx.conversation):
                raise HTTPException(409, "snooze_not_allowed")
            if not await snooze_installed(ctx.session):
                raise HTTPException(503, "inbox_snoozes_not_installed")
            incoming = ctx.conversation["last_inbound_live_sequence"]
            if body.expected_inbound_sequence != incoming:
                raise HTTPException(409, "snooze_incoming_changed")
            if body.until is not None and body.until <= ctx.now:
                raise HTTPException(422, "snooze_in_past")

            await prepare_private_refresh(ctx, ("list", "thread"))
            await _write_scope(ctx.session, account_id)
            params = {"tenant": ctx.tenant_id, "account": account_id, "conversation": conversation_id,
                      "until": body.until, "incoming": incoming, "version": body.expected_version}
            if body.expected_version == 0:
                statement = f"""
                    INSERT INTO {SNOOZES} (tenant_id, account_id, conversation_id, wake_at, inbound_sequence, version)
                    VALUES (:tenant, :account, :conversation, :until, :incoming, 1)
                    ON CONFLICT DO NOTHING RETURNING version
                """
            else:
                statement = f"""
                    UPDATE {SNOOZES} SET wake_at=:until, inbound_sequence=:incoming, version=version+1
                    WHERE tenant_id=:tenant AND account_id=:account AND conversation_id=:conversation AND version=:version
                    RETURNING version
                """
            version = await ctx.session.scalar(text(statement), params)
            if version is None:
                raise HTTPException(409, "snooze_version_conflict")
            await record(auth, "conversation.resumed" if body.until is None else "conversation.snoozed", conversation_id)
            await finish_change(ctx)
            return {"conversation_id": conversation_id, "until": body.until, "version": version, "can_edit": True}

    return routes
