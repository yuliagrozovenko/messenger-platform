"""Account-scoped contact consent evidence for campaigns."""
from datetime import datetime
from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field, StrictInt, StringConstraints, model_validator
from sqlalchemy import select, text

from . import conversation_models as cm
from .inbox import read_deadlines
from .inbox_catalog import catalog_read_scope
from .inbox_collaboration_core import finish_change, mutation_context, prepare_private_refresh
from .inbox_views_schema import CONTACT_CONSENTS
from .management import record

ConsentStatus = Literal["unknown", "granted", "withdrawn"]
ConsentSource = Literal["conversation", "form", "written"]
EvidenceReference = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=200,
                                                      pattern=r"^[^\x00-\x1f\x7f]+$")]
_HISTORY_LIMIT = 10
_FIELDS = "version, status, source, reference, recorded_at"


class ConsentUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    status: Literal["granted", "withdrawn"]
    source: ConsentSource | None = None
    reference: EvidenceReference | None = None
    expected_version: StrictInt = Field(ge=0, lt=9007199254740991)

    @model_validator(mode="after")
    def evidence_for_grant(self):
        if self.status == "granted" and (self.source is None or self.reference is None):
            raise ValueError("contact_consent_evidence_required")
        return self


class ConsentRecord(BaseModel):
    version: int
    status: ConsentStatus
    source: ConsentSource | None
    reference: str | None
    recorded_at: datetime | None


class ContactConsent(BaseModel):
    contact_id: UUID
    current: ConsentRecord
    history: list[ConsentRecord]


async def bind_consent_scope(session, account, *, required=True):
    if not await session.scalar(text(f"SELECT to_regclass('{CONTACT_CONSENTS}') IS NOT NULL")):
        if required:
            raise HTTPException(503, "contact_consent_not_installed")
        return False
    await session.execute(text("SELECT set_config('app.contact_consent_account', :account, true)"),
                          {"account": str(account)})
    return True


def _contact(tenant, account, contact):
    row = cm.contacts.c
    return select(row.id, row.synthetic).where(row.tenant_id == tenant, row.account_id == account, row.id == contact)


async def _history(session, params, limit=_HISTORY_LIMIT):
    return (await session.execute(text(f"""
        SELECT {_FIELDS} FROM {CONTACT_CONSENTS}
        WHERE tenant_id=:tenant AND account_id=:account AND contact_id=:contact
        ORDER BY version DESC LIMIT :limit
    """), {**params, "limit": limit})).mappings().all()


def _view(contact, rows):
    history = [ConsentRecord.model_validate(row) for row in rows]
    current = history[0] if history else ConsentRecord(version=0, status="unknown", source=None,
                                                        reference=None, recorded_at=None)
    return ContactConsent(contact_id=contact, current=current, history=history)


def router(authenticate):
    routes = APIRouter(tags=["Inbox contact consent"])
    path = "/v1/accounts/{account_id}/inbox-contact-consent/{contact_id}"

    @routes.get(path, response_model=ContactConsent)
    async def consent(account_id: UUID, contact_id: UUID, request: Request, auth=Depends(authenticate)):
        key, member = await catalog_read_scope(auth, request, account_id, action="inbox:manage")
        contact = await auth.session.scalar(_contact(auth.tenant_id, account_id, contact_id))
        if contact is None:
            raise HTTPException(404, "not_found")
        await bind_consent_scope(auth.session, account_id)
        params = {"tenant": auth.tenant_id, "account": account_id, "contact": contact_id}
        rows = await _history(auth.session, params)
        await read_deadlines(auth, request, key, member)
        return _view(contact_id, rows)

    @routes.put(path, response_model=ContactConsent)
    async def save(account_id: UUID, contact_id: UUID, body: ConsentUpdate, request: Request, auth=Depends(authenticate)):
        async with mutation_context(auth, request, account_id, action="inbox:manage") as ctx:
            contact = (await ctx.session.execute(_contact(ctx.tenant_id, account_id, contact_id))).mappings().first()
            if contact is None:
                raise HTTPException(404, "not_found")
            await bind_consent_scope(ctx.session, account_id)
            params = {"tenant": ctx.tenant_id, "account": account_id, "contact": contact_id}
            current = await _history(ctx.session, params, 1)
            if body.expected_version != (current[0]["version"] if current else 0):
                raise HTTPException(409, "contact_consent_version_conflict")
            await prepare_private_refresh(ctx, ("catalog",))
            await ctx.session.execute(text(f"""
                INSERT INTO {CONTACT_CONSENTS} (tenant_id, account_id, contact_id, version, status, source,
                    reference, actor_membership_id, actor_user_id, synthetic)
                VALUES (:tenant, :account, :contact, :version, :status, :source, :reference, :member, :user, :synthetic)
            """), {**params, "version": body.expected_version + 1, "status": body.status, "source": body.source,
                   "reference": body.reference, "member": ctx.member["id"], "user": auth.user_id,
                   "synthetic": contact["synthetic"]})
            rows = await _history(ctx.session, params)
            await record(auth, f"contact_consent.{body.status}", contact_id)
            await finish_change(ctx)
            return _view(contact_id, rows)

    return routes
