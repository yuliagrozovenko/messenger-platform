"""Private Inbox presets, bookmarks and subscriptions contain metadata only."""
from datetime import datetime
from typing import Literal
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field, field_validator
from sqlalchemy import select, text

from . import inbox_collaboration_models as ic
from .inbox import read_deadlines
from .inbox_catalog import catalog_read_scope
from .inbox_control import MANAGER_ROLES
from .inbox_sla import sla_installed
from .inbox_views_schema import FAVORITES, FOLLOWS, TABLE, TEAMS

_FIELDS = "id, name, queue, status, sort, unread, needs_reply, label_id, snoozed, team_id, membership_id"
_FOLLOW_LIMIT = 100


class SavedView(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: UUID
    name: str = Field(min_length=1, max_length=80)
    scope: Literal["personal", "team"]
    queue: Literal["unassigned", "mine", "all"]
    status: Literal["open", "resolved"] | None = None
    sort: Literal["newest", "oldest"] = "newest"
    unread: bool = False
    needs_reply: bool = False
    label_id: UUID | None = None
    snoozed: bool = False
    team_id: UUID | None = None
    sla_overdue: bool = False

    @field_validator("name", mode="before")
    @classmethod
    def normalize_name(cls, value):
        return value.strip() if isinstance(value, str) else value


class FollowDestination(BaseModel):
    kind: Literal["chat", "user"]
    id: str


class ConversationFollow(BaseModel):
    id: UUID
    destination: FollowDestination
    unseen: bool
    last_inbound_message_id: UUID | None
    last_inbound_at: datetime | None


class ConversationFollows(BaseModel):
    items: list[ConversationFollow]


def _view(row, manager):
    values = dict(row)
    owner = values.pop("membership_id")
    return {**values, "scope": "personal" if owner else "team", "can_delete": owner is not None or manager}


async def bind_inbox_account_storage(session, account_id, member, *, resource=TABLE):
    manager = member["role"] in MANAGER_ROLES
    if not await session.scalar(text(f"SELECT to_regclass('{resource}') IS NOT NULL")):
        raise HTTPException(503, "saved_views_not_installed")
    await session.execute(text("""
        SELECT set_config('app.saved_view_account', :account, true),
               set_config('app.saved_view_member', :member, true),
               set_config('app.saved_view_generation', :generation, true),
               set_config('app.saved_view_manager', :manager, true)
    """), {"account": str(account_id), "member": str(member["id"]), "generation": str(member["access_generation"]),
           "manager": "true" if manager else "false"})
    return manager


async def inbox_account_storage_scope(auth, request, account_id, *, resource=TABLE):
    key, member = await catalog_read_scope(auth, request, account_id)
    manager = await bind_inbox_account_storage(auth.session, account_id, member, resource=resource)
    return key, member, manager


async def follows_installed(session):
    return await session.scalar(text(f"SELECT to_regclass('{FOLLOWS}') IS NOT NULL"))


async def conversation_following(auth, member, conversation):
    await bind_inbox_account_storage(auth.session, conversation["account_id"], member, resource=FOLLOWS)
    return bool(await auth.session.scalar(text(f"SELECT 1 FROM {FOLLOWS} WHERE conversation_id=:id"),
                                          {"id": conversation["id"]}))


def router(authenticate):
    routes = APIRouter(prefix="/v1/accounts/{account_id}", tags=["Inbox views, favorites and subscriptions"])

    @routes.get("/inbox-views")
    async def list_views(account_id: UUID, request: Request, auth=Depends(authenticate)):
        key, member, manager = await inbox_account_storage_scope(auth, request, account_id)
        fields = _FIELDS + ", sla_overdue" if await sla_installed(auth.session) else _FIELDS
        rows = (await auth.session.execute(text(
            f"SELECT {fields} FROM {TABLE} ORDER BY lower(name), id"
        ))).mappings().all()
        await read_deadlines(auth, request, key, member)
        return {"items": [_view(row, manager) for row in rows], "can_share": manager}

    @routes.post("/inbox-views", status_code=201)
    async def save_view(account_id: UUID, body: SavedView, request: Request, auth=Depends(authenticate)):
        key, member, manager = await inbox_account_storage_scope(auth, request, account_id)
        team = body.scope == "team"
        if team and not manager:
            raise HTTPException(403, "saved_view_manager_required")
        has_sla_filter = await sla_installed(auth.session)
        if body.sla_overdue and not has_sla_filter:
            raise HTTPException(503, "inbox_first_reply_not_installed")
        fields = _FIELDS + ", sla_overdue" if has_sla_filter else _FIELDS
        values = body.model_dump(exclude={"scope"})
        values.update(tenant=auth.tenant_id, account=account_id,
                      membership_id=None if team else member["id"],
                      membership_generation=None if team else member["access_generation"])
        # Serialize the short create path so simultaneous saves cannot overrun the per-scope cap.
        await auth.session.execute(text("SELECT pg_advisory_xact_lock(hashtextextended(:resource, 173))"),
                                   {"resource": f"inbox-view:{auth.tenant_id}:{account_id}"})
        existing = (await auth.session.execute(text(f"SELECT {fields} FROM {TABLE} WHERE id=:id"),
                                               {"id": body.id})).mappings().first()
        if existing:
            if dict(existing) != {field: values[field] for field in existing}:
                raise HTTPException(409, "saved_view_conflict")
            await read_deadlines(auth, request, key, member)
            return _view(existing, manager)
        count = await auth.session.scalar(text(f"SELECT count(*) FROM {TABLE} WHERE (membership_id IS NULL)=:team"),
                                          {"team": team})
        if count >= 50:
            raise HTTPException(409, "saved_view_limit")
        if body.label_id is not None and not await auth.session.scalar(select(ic.labels.c.id).where(
            ic.labels.c.tenant_id == auth.tenant_id, ic.labels.c.account_id == account_id, ic.labels.c.id == body.label_id
        )):
            raise HTTPException(422, "saved_view_label_unavailable")
        if body.team_id is not None and not await auth.session.scalar(text(f"""
            SELECT 1 FROM {TEAMS} WHERE tenant_id=:tenant AND account_id=:account AND id=:team_id
        """), values):
            raise HTTPException(422, "saved_view_team_unavailable")
        row = (await auth.session.execute(text(f"""
            INSERT INTO {TABLE} (
                tenant_id, account_id, id, membership_id, membership_generation, name, queue, status,
                sort, unread, needs_reply, label_id, snoozed, team_id{', sla_overdue' if has_sla_filter else ''}
            ) VALUES (
                :tenant, :account, :id, :membership_id, :membership_generation, :name, :queue, :status,
                :sort, :unread, :needs_reply, :label_id, :snoozed, :team_id{', :sla_overdue' if has_sla_filter else ''}
            ) ON CONFLICT DO NOTHING RETURNING {fields}
        """), values)).mappings().first()
        if row is None:
            raise HTTPException(409, "saved_view_conflict")
        await read_deadlines(auth, request, key, member)
        await auth.session.commit()
        return _view(row, manager)

    @routes.delete("/inbox-views/{view_id}", status_code=204)
    async def delete_view(account_id: UUID, view_id: UUID, request: Request, auth=Depends(authenticate)):
        key, member, _ = await inbox_account_storage_scope(auth, request, account_id)
        await auth.session.execute(text(f"DELETE FROM {TABLE} WHERE id=:id"), {"id": view_id})
        await read_deadlines(auth, request, key, member)
        await auth.session.commit()

    @routes.get("/inbox-favorites")
    async def list_favorites(account_id: UUID, request: Request, auth=Depends(authenticate)):
        key, member, _ = await inbox_account_storage_scope(auth, request, account_id, resource=FAVORITES)
        rows = (await auth.session.execute(text(f"""
            SELECT c.id, c.destination_kind, c.destination_id
            FROM {FAVORITES} f JOIN public.conversations c
              ON (c.tenant_id, c.account_id, c.id) = (f.tenant_id, f.account_id, f.conversation_id)
            ORDER BY coalesce(c.last_activity_at, c.created_at) DESC, c.id DESC
        """))).mappings().all()
        await read_deadlines(auth, request, key, member)
        return {"items": [{"id": row["id"], "destination": {
            "kind": row["destination_kind"], "id": row["destination_id"]}} for row in rows]}

    @routes.put("/inbox-favorites/{conversation_id}", status_code=204)
    async def favorite(account_id: UUID, conversation_id: UUID, request: Request, auth=Depends(authenticate)):
        key, member, _ = await inbox_account_storage_scope(auth, request, account_id, resource=FAVORITES)
        params = {"tenant": auth.tenant_id, "account": account_id, "member": member["id"],
                  "generation": member["access_generation"], "conversation": conversation_id}
        await auth.session.execute(text("SELECT pg_advisory_xact_lock(hashtextextended(:resource, 181))"),
                                   {"resource": f"inbox-favorites:{auth.tenant_id}:{account_id}:{member['id']}"})
        existing = await auth.session.scalar(text(f"SELECT 1 FROM {FAVORITES} WHERE conversation_id=:conversation"),
                                             {"conversation": conversation_id})
        if not existing:
            if await auth.session.scalar(text(f"SELECT count(*) FROM {FAVORITES}")) >= 100:
                raise HTTPException(409, "inbox_favorites_limit")
            created = await auth.session.scalar(text(f"""
                INSERT INTO {FAVORITES} (tenant_id, account_id, membership_id, membership_generation, conversation_id)
                SELECT tenant_id, account_id, :member, :generation, id FROM public.conversations
                WHERE tenant_id=:tenant AND account_id=:account AND id=:conversation
                RETURNING conversation_id
            """), params)
            if created is None:
                raise HTTPException(404, "not_found")
        await read_deadlines(auth, request, key, member)
        await auth.session.commit()

    @routes.delete("/inbox-favorites/{conversation_id}", status_code=204)
    async def unfavorite(account_id: UUID, conversation_id: UUID, request: Request, auth=Depends(authenticate)):
        key, member, _ = await inbox_account_storage_scope(auth, request, account_id, resource=FAVORITES)
        await auth.session.execute(text(f"DELETE FROM {FAVORITES} WHERE conversation_id=:id"), {"id": conversation_id})
        await read_deadlines(auth, request, key, member)
        await auth.session.commit()

    @routes.get("/inbox-follows", response_model=ConversationFollows)
    async def list_follows(account_id: UUID, request: Request, auth=Depends(authenticate)):
        key, member, _ = await inbox_account_storage_scope(auth, request, account_id, resource=FOLLOWS)
        rows = (await auth.session.execute(text(f"""
            SELECT c.id, c.destination_kind, c.destination_id, inbound.id AS last_inbound_message_id,
                inbound.created_at AS last_inbound_at,
                c.last_inbound_live_sequence > greatest(f.after_inbound_sequence, coalesce(r.seen_inbound_sequence, 0))
                    AS unseen
            FROM {FOLLOWS} f JOIN public.conversations c
                ON (c.tenant_id, c.account_id, c.id) = (f.tenant_id, f.account_id, f.conversation_id)
            LEFT JOIN public.inbox_read_markers r
                ON (r.tenant_id, r.account_id, r.conversation_id, r.membership_id, r.membership_generation)
                   = (f.tenant_id, f.account_id, f.conversation_id, f.membership_id, f.membership_generation)
            LEFT JOIN public.messages inbound
                ON (inbound.tenant_id, inbound.account_id, inbound.conversation_id, inbound.conversation_sequence)
                   = (c.tenant_id, c.account_id, c.id, c.last_inbound_live_sequence)
            ORDER BY unseen DESC, inbound.created_at DESC NULLS LAST, c.id
        """))).mappings().all()
        await read_deadlines(auth, request, key, member)
        return ConversationFollows(items=[ConversationFollow(id=row["id"],
            destination=FollowDestination(kind=row["destination_kind"], id=row["destination_id"]),
            unseen=row["unseen"], last_inbound_message_id=row["last_inbound_message_id"],
            last_inbound_at=row["last_inbound_at"]) for row in rows])

    @routes.put("/inbox-follows/{conversation_id}", status_code=204)
    async def follow(account_id: UUID, conversation_id: UUID, request: Request, auth=Depends(authenticate)):
        key, member, _ = await inbox_account_storage_scope(auth, request, account_id, resource=FOLLOWS)
        params = {"tenant": auth.tenant_id, "account": account_id, "member": member["id"],
                  "generation": member["access_generation"], "conversation": conversation_id}
        await auth.session.execute(text("SELECT pg_advisory_xact_lock(hashtextextended(:resource, 181))"),
                                   {"resource": f"inbox-follows:{auth.tenant_id}:{account_id}:{member['id']}"})
        existing = await auth.session.scalar(text(f"SELECT 1 FROM {FOLLOWS} WHERE conversation_id=:conversation"), params)
        if not existing:
            if await auth.session.scalar(text(f"SELECT count(*) FROM {FOLLOWS}")) >= _FOLLOW_LIMIT:
                raise HTTPException(409, "inbox_follows_limit")
            created = await auth.session.scalar(text(f"""
                INSERT INTO {FOLLOWS} (tenant_id, account_id, membership_id, membership_generation,
                    conversation_id, after_inbound_sequence)
                SELECT tenant_id, account_id, :member, :generation, id, last_inbound_live_sequence
                FROM public.conversations WHERE tenant_id=:tenant AND account_id=:account AND id=:conversation
                RETURNING conversation_id
            """), params)
            if created is None:
                raise HTTPException(404, "not_found")
        await read_deadlines(auth, request, key, member)
        await auth.session.commit()

    @routes.delete("/inbox-follows/{conversation_id}", status_code=204)
    async def unfollow(account_id: UUID, conversation_id: UUID, request: Request, auth=Depends(authenticate)):
        key, member, _ = await inbox_account_storage_scope(auth, request, account_id, resource=FOLLOWS)
        await auth.session.execute(text(f"DELETE FROM {FOLLOWS} WHERE conversation_id=:id"), {"id": conversation_id})
        await read_deadlines(auth, request, key, member)
        await auth.session.commit()

    return routes
