"""Account-scoped contact attributes for the operator workspace."""
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field, StrictInt, field_validator
from sqlalchemy import select, text

from . import conversation_models as cm
from .inbox import read_deadlines
from .inbox_views import inbox_account_storage_scope
from .inbox_views_schema import CONTACT_PROFILES
from .management import record

_MAX_VERSION = 9007199254740991


class ProfileUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str = Field(max_length=120)
    organization: str = Field(max_length=120)
    expected_version: StrictInt = Field(ge=0, lt=_MAX_VERSION)

    @field_validator("name", "organization")
    @classmethod
    def clean(cls, value):
        if any(ord(char) < 32 or ord(char) == 127 for char in value):
            raise ValueError("invalid_contact_profile_text")
        return value.strip()


def router(authenticate):
    routes = APIRouter(prefix="/v1/accounts/{account_id}/inbox-contact-profiles", tags=["Inbox contact profiles"])

    async def authorize(auth, request, account_id, contact_id):
        key, member, manager = await inbox_account_storage_scope(auth, request, account_id, resource=CONTACT_PROFILES)
        contact = await auth.session.scalar(select(cm.contacts.c.id).where(
            cm.contacts.c.tenant_id == auth.tenant_id, cm.contacts.c.account_id == account_id,
            cm.contacts.c.id == contact_id).with_for_update(read=True))
        if contact is None:
            raise HTTPException(404, "not_found")
        return key, member, manager

    @routes.get("/{contact_id}")
    async def get_profile(account_id: UUID, contact_id: UUID, request: Request, auth=Depends(authenticate)):
        key, member, manager = await authorize(auth, request, account_id, contact_id)
        row = (await auth.session.execute(text(f"""
            SELECT name, organization, version FROM {CONTACT_PROFILES} WHERE contact_id=:contact
        """), {"contact": contact_id})).mappings().first()
        await read_deadlines(auth, request, key, member)
        result = dict(row) if row is not None else {"name": "", "organization": "", "version": 0}
        return {"contact_id": contact_id, "can_edit": manager, **result}

    @routes.put("/{contact_id}")
    async def update_profile(account_id: UUID, contact_id: UUID, body: ProfileUpdate, request: Request,
            auth=Depends(authenticate)):
        key, member, manager = await authorize(auth, request, account_id, contact_id)
        if not manager:
            raise HTTPException(403, "contact_profile_manager_required")
        values = {**body.model_dump(), "tenant": auth.tenant_id, "account": account_id, "contact": contact_id}
        if body.expected_version == 0:
            statement = f"""
                INSERT INTO {CONTACT_PROFILES} (tenant_id, account_id, contact_id, name, organization, version)
                VALUES (:tenant, :account, :contact, :name, :organization, 1)
                ON CONFLICT DO NOTHING RETURNING name, organization, version
            """
        else:
            statement = f"""
                UPDATE {CONTACT_PROFILES} SET name=:name, organization=:organization, version=version+1
                WHERE contact_id=:contact AND version=:expected_version
                RETURNING name, organization, version
            """
        row = (await auth.session.execute(text(statement), values)).mappings().first()
        if row is None:
            raise HTTPException(409, "contact_profile_version_conflict")
        await read_deadlines(auth, request, key, member)
        await record(auth, "contact_profile.updated", contact_id)
        await auth.session.commit()
        return {"contact_id": contact_id, "can_edit": True, **dict(row)}

    return routes
