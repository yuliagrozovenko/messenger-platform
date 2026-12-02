"""Shared priorities for account-scoped Inbox conversations."""
from typing import Literal
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field, StrictInt
from sqlalchemy import text

from .inbox_collaboration_core import finish_change, mutation_context, prepare_private_refresh
from .inbox_views_schema import PRIORITIES
from .management import record

Priority = Literal["low", "normal", "high", "urgent"]


class PriorityUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    priority: Priority
    expected_version: StrictInt = Field(ge=0, lt=9007199254740991)


class ConversationPriority(BaseModel):
    conversation_id: UUID
    value: Priority
    version: int
    can_edit: bool


async def available(session):
    return await session.scalar(text(f"SELECT to_regclass('{PRIORITIES}') IS NOT NULL"))


async def priorities_for_conversations(auth, rows):
    if not rows or not await available(auth.session):
        return {}
    priorities = (await auth.session.execute(text(f"""
        SELECT p.conversation_id, p.priority AS value, p.version
        FROM {PRIORITIES} p
        JOIN unnest(CAST(:accounts AS uuid[]), CAST(:conversations AS uuid[]))
            AS visible(account_id, conversation_id) USING (account_id, conversation_id)
        WHERE p.tenant_id = :tenant
    """), {"accounts": [row["account_id"] for row in rows],
           "conversations": [row["id"] for row in rows], "tenant": auth.tenant_id})).mappings()
    result = {row["conversation_id"]: {"value": row["value"], "version": row["version"]} for row in priorities}
    can_edit = "inbox:manage" in auth.actions
    return {row["id"]: {**result.get(row["id"], {"value": "normal", "version": 0}), "can_edit": can_edit}
            for row in rows}


def router(authenticate):
    routes = APIRouter(tags=["Inbox priorities"])

    @routes.put("/v1/accounts/{account_id}/inbox-priorities/{conversation_id}", response_model=ConversationPriority)
    async def set_priority(account_id: UUID, conversation_id: UUID, body: PriorityUpdate, request: Request,
            auth=Depends(authenticate)):
        async with mutation_context(auth, request, account_id, conversation_id=conversation_id,
                action="inbox:manage") as ctx:
            if not await available(ctx.session):
                raise HTTPException(503, "inbox_priorities_not_installed")
            await prepare_private_refresh(ctx, ("list", "thread"))
            await ctx.session.execute(text("SELECT set_config('app.conversation_priority_account', :account, true)"),
                                      {"account": str(account_id)})
            params = {**body.model_dump(), "tenant": ctx.tenant_id, "account": account_id,
                      "conversation": conversation_id}
            if body.expected_version == 0:
                statement = f"""
                    INSERT INTO {PRIORITIES} (tenant_id, account_id, conversation_id, priority, version)
                    VALUES (:tenant, :account, :conversation, :priority, 1)
                    ON CONFLICT DO NOTHING RETURNING version
                """
            else:
                statement = f"""
                    UPDATE {PRIORITIES} SET priority=:priority, version=version+1
                    WHERE tenant_id=:tenant AND account_id=:account AND conversation_id=:conversation
                        AND version=:expected_version
                    RETURNING version
                """
            version = await ctx.session.scalar(text(statement), params)
            if version is None:
                raise HTTPException(409, "priority_version_conflict")
            await record(auth, "conversation.priority_updated", conversation_id)
            await finish_change(ctx)
            return {"conversation_id": conversation_id, "value": body.priority, "version": version, "can_edit": True}

    return routes
