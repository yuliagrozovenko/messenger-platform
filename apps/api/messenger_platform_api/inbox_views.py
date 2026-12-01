"""Personal and team Inbox presets contain settings, never conversation bodies."""
from typing import Literal
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field, field_validator
from sqlalchemy import select, text

from . import inbox_collaboration_models as ic
from .inbox import read_deadlines
from .inbox_catalog import catalog_read_scope
from .inbox_control import MANAGER_ROLES
from .inbox_views_schema import TABLE

_FIELDS = "id, name, queue, status, sort, unread, needs_reply, label_id, membership_id"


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

    @field_validator("name", mode="before")
    @classmethod
    def normalize_name(cls, value):
        return value.strip() if isinstance(value, str) else value


def _view(row, manager):
    values = dict(row)
    owner = values.pop("membership_id")
    return {**values, "scope": "personal" if owner else "team", "can_delete": owner is not None or manager}


async def _scope(auth, request, account_id):
    key, member = await catalog_read_scope(auth, request, account_id)
    manager = member["role"] in MANAGER_ROLES
    if not await auth.session.scalar(text(f"SELECT to_regclass('{TABLE}') IS NOT NULL")):
        raise HTTPException(503, "saved_views_not_installed")
    await auth.session.execute(text("""
        SELECT set_config('app.saved_view_account', :account, true),
               set_config('app.saved_view_member', :member, true),
               set_config('app.saved_view_generation', :generation, true),
               set_config('app.saved_view_manager', :manager, true)
    """), {"account": str(account_id), "member": str(member["id"]), "generation": str(member["access_generation"]),
           "manager": "true" if manager else "false"})
    return key, member, manager


def router(authenticate):
    routes = APIRouter(prefix="/v1/accounts/{account_id}/inbox-views", tags=["Inbox saved views"])

    @routes.get("")
    async def list_views(account_id: UUID, request: Request, auth=Depends(authenticate)):
        key, member, manager = await _scope(auth, request, account_id)
        rows = (await auth.session.execute(text(
            f"SELECT {_FIELDS} FROM {TABLE} ORDER BY lower(name), id"
        ))).mappings().all()
        await read_deadlines(auth, request, key, member)
        return {"items": [_view(row, manager) for row in rows], "can_share": manager}

    @routes.post("", status_code=201)
    async def save_view(account_id: UUID, body: SavedView, request: Request, auth=Depends(authenticate)):
        key, member, manager = await _scope(auth, request, account_id)
        team = body.scope == "team"
        if team and not manager:
            raise HTTPException(403, "saved_view_manager_required")
        values = body.model_dump(exclude={"scope"})
        values.update(tenant=auth.tenant_id, account=account_id,
                      membership_id=None if team else member["id"],
                      membership_generation=None if team else member["access_generation"])
        # Serialize the short create path so simultaneous saves cannot overrun the per-scope cap.
        await auth.session.execute(text("SELECT pg_advisory_xact_lock(hashtextextended(:resource, 173))"),
                                   {"resource": f"inbox-view:{auth.tenant_id}:{account_id}"})
        existing = (await auth.session.execute(text(f"SELECT {_FIELDS} FROM {TABLE} WHERE id=:id"),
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
        row = (await auth.session.execute(text(f"""
            INSERT INTO {TABLE} (
                tenant_id, account_id, id, membership_id, membership_generation, name, queue, status,
                sort, unread, needs_reply, label_id
            ) VALUES (
                :tenant, :account, :id, :membership_id, :membership_generation, :name, :queue, :status,
                :sort, :unread, :needs_reply, :label_id
            ) ON CONFLICT DO NOTHING RETURNING {_FIELDS}
        """), values)).mappings().first()
        if row is None:
            raise HTTPException(409, "saved_view_conflict")
        await read_deadlines(auth, request, key, member)
        await auth.session.commit()
        return _view(row, manager)

    @routes.delete("/{view_id}", status_code=204)
    async def delete_view(account_id: UUID, view_id: UUID, request: Request, auth=Depends(authenticate)):
        key, member, _ = await _scope(auth, request, account_id)
        await auth.session.execute(text(f"DELETE FROM {TABLE} WHERE id=:id"), {"id": view_id})
        await read_deadlines(auth, request, key, member)
        await auth.session.commit()

    return routes
