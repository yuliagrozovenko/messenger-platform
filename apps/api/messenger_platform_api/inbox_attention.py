"""Panel read markers are personal; provider reply evidence is shared."""
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field, StrictInt
from sqlalchemy import insert, select, update

from . import conversation_models as cm, inbox_collaboration_models as ic, models as m
from .inbox_collaboration_core import (
    finish_change, mutation_context, prepare_private_refresh, prepare_resources, reserve_resources,
)
from .inbox_catalog import require_cookie


class SeenRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    incoming_sequence: StrictInt = Field(ge=0, le=2**63-1)


def attention_view(conversation, seen):
    incoming, answered = conversation["last_inbound_live_sequence"], conversation["last_answered_inbound_sequence"]
    return {"last_inbound_live_sequence": incoming, "last_answered_inbound_sequence": answered,
        "seen_inbound_sequence": seen, "unread": incoming > seen, "needs_reply": incoming > answered}


async def private_conversation_fields(auth, conversation):
    """Caller has current private-cookie authority; keys never call this branch."""
    return (await private_conversation_page_fields(auth, [conversation]))[conversation["id"]]


async def private_conversation_page_fields(auth, conversations):
    """Two bounded queries for a page, rather than two per conversation."""
    from .inbox_catalog import label_view
    member = {"role": auth.role}
    ids = [row["id"] for row in conversations]
    if not ids:
        return {}
    markers = (await auth.session.execute(select(ic.read_markers.c.conversation_id,
        ic.read_markers.c.seen_inbound_sequence).where(
        ic.read_markers.c.tenant_id == auth.tenant_id, ic.read_markers.c.account_id.in_(auth.account_ids),
        ic.read_markers.c.conversation_id.in_(ids),
        ic.read_markers.c.membership_id == auth.membership_id,
        ic.read_markers.c.membership_generation == auth.membership_generation))).all()
    seen = dict(markers)
    rows = (await auth.session.execute(select(ic.labels, ic.conversation_labels.c.conversation_id).join(ic.conversation_labels,
        (ic.conversation_labels.c.tenant_id == ic.labels.c.tenant_id)
        & (ic.conversation_labels.c.account_id == ic.labels.c.account_id)
        & (ic.conversation_labels.c.label_id == ic.labels.c.id)).where(
        ic.conversation_labels.c.tenant_id == auth.tenant_id,
        ic.conversation_labels.c.account_id.in_(auth.account_ids),
        ic.conversation_labels.c.conversation_id.in_(ids)).order_by(ic.labels.c.id))).mappings().all()
    labels = {}
    for row in rows:
        labels.setdefault(row["conversation_id"], []).append(label_view(row, member))
    return {row["id"]: {"attention": attention_view(row, seen.get(row["id"], 0)),
        "labels": {"labels_version": row["labels_version"], "items": labels.get(row["id"], [])}}
        for row in conversations}


def router(authenticate):
    routes = APIRouter(tags=["Private Inbox panel reads"])

    @routes.post("/v1/conversations/{conversation_id}/seen")
    async def seen(conversation_id: UUID, body: SeenRequest, request: Request, auth=Depends(authenticate)):
        require_cookie(auth)
        auth.require("inbox:write")
        located = (await auth.session.execute(select(cm.conversations.c.account_id).where(
            cm.conversations.c.tenant_id == auth.tenant_id, cm.conversations.c.id == conversation_id,
            cm.conversations.c.account_id.in_(auth.account_ids)))).first()
        if located is None:
            raise HTTPException(404, "not_found")
        marker = (await auth.session.execute(select(ic.read_markers.c.id).where(
            ic.read_markers.c.tenant_id == auth.tenant_id, ic.read_markers.c.account_id == located.account_id,
            ic.read_markers.c.conversation_id == conversation_id, ic.read_markers.c.membership_id == auth.membership_id,
            ic.read_markers.c.membership_generation == auth.membership_generation))).first()
        async with mutation_context(auth, request, located.account_id, conversation_id=conversation_id,
                object_table=ic.read_markers if marker else None, object_id=marker.id if marker else None) as ctx:
            # Two first reads may both prelocate no row. The account/thread mutex
            # closes that race before the authoritative marker lookup.
            current = ctx.object or (await ctx.session.execute(select(ic.read_markers).where(
                ic.read_markers.c.tenant_id == ctx.tenant_id, ic.read_markers.c.account_id == ctx.account_id,
                ic.read_markers.c.conversation_id == conversation_id,
                ic.read_markers.c.membership_id == ctx.member["id"],
                ic.read_markers.c.membership_generation == ctx.member["access_generation"]))).mappings().first()
            requested = body.incoming_sequence
            if requested > ctx.conversation["last_inbound_live_sequence"]:
                raise HTTPException(422, "invalid_incoming_sequence")
            if requested and not await ctx.session.scalar(select(m.messages.c.id).where(
                    m.messages.c.tenant_id == ctx.tenant_id, m.messages.c.account_id == ctx.account_id,
                    m.messages.c.conversation_id == conversation_id, m.messages.c.conversation_sequence == requested,
                    m.messages.c.direction == "inbound", m.messages.c.source == "live")):
                raise HTTPException(422, "invalid_incoming_sequence")
            value = max(requested, current["seen_inbound_sequence"] if current else 0)
            if value > (current["seen_inbound_sequence"] if current else 0):
                await prepare_private_refresh(ctx, ("list", "attention"), personal=True)
            if current is None and value:
                await reserve_resources(ctx, 0, {"markers": 1})
                await ctx.session.execute(insert(ic.read_markers).values(id=uuid4(), tenant_id=ctx.tenant_id,
                    account_id=ctx.account_id, conversation_id=conversation_id, membership_id=ctx.member["id"],
                    membership_generation=ctx.member["access_generation"], user_id=auth.user_id,
                    seen_inbound_sequence=value, synthetic=ctx.synthetic, created_at=ctx.now, updated_at=ctx.now))
            elif current and value > current["seen_inbound_sequence"]:
                await prepare_resources(ctx)
                await ctx.session.execute(update(ic.read_markers).where(ic.read_markers.c.id == current["id"],
                    ic.read_markers.c.tenant_id == ctx.tenant_id).values(seen_inbound_sequence=value, updated_at=ctx.now))
            result = {"conversation_id": str(conversation_id), "attention": attention_view(ctx.conversation, value)}
            await finish_change(ctx)
            return result

    return routes
