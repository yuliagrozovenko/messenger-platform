"""Saved contact filters and account-scoped audience previews."""
from datetime import datetime
from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel, ConfigDict, Field, StrictBool, StrictInt, StringConstraints
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError

from .inbox import read_deadlines
from .inbox_catalog import NAME_CONFLICT_SQL, catalog_read_scope, fingerprint, page_cursor, parse_cursor
from .inbox_collaboration_core import finish_change, mutation_context, prepare_private_refresh
from .inbox_contact_consent import ConsentStatus, bind_consent_scope
from .inbox_contact_profiles import ProfileAttribute
from .inbox_search import _query_budget
from .inbox_views import inbox_account_storage_scope
from .inbox_views_schema import CONTACT_CONSENTS, CONTACT_PROFILES, CONTACT_SEGMENTS
from .management import record

_LIMIT = 100
_SCOPE = "tenant_id=:tenant AND account_id=:account"
_FIELDS = "id, name, filters, version, archived_at, updated_at"
IdentityEvidence = Literal["requested_destination", "authenticated_incoming"]
FilterText = Annotated[str, StringConstraints(strip_whitespace=True, max_length=120, pattern=r"^[^\x00-\x1f\x7f]*$")]


class ContactFilters(BaseModel):
    model_config = ConfigDict(extra="forbid")
    query: FilterText = ""
    organization: FilterText = ""
    attribute: ProfileAttribute | None = None
    identity: IdentityEvidence | None = None
    sample: Literal["all", "live", "synthetic"] = "all"
    consent: ConsentStatus | None = None


class SegmentUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=80,
                                          pattern=r"^[^\x00-\x1f\x7f]+$")]
    filters: ContactFilters
    expected_version: StrictInt = Field(ge=0, lt=9007199254740991)
    archived: StrictBool = False


class Segment(BaseModel):
    id: UUID
    name: str
    filters: ContactFilters
    version: int
    archived_at: datetime | None
    updated_at: datetime


class SegmentList(BaseModel):
    items: list[Segment]


class PreviewRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    filters: ContactFilters
    cursor: str | None = Field(default=None, max_length=512)
    limit: StrictInt = Field(default=30, ge=1, le=100)


class SegmentContact(BaseModel):
    id: UUID
    provider_user_id: str
    name: str
    organization: str
    identity: IdentityEvidence
    synthetic: bool
    created_at: datetime
    consent: ConsentStatus


class SegmentMembers(BaseModel):
    account_id: UUID
    segment_id: UUID | None
    version: int | None
    total: int
    with_consent: int
    consent_available: bool
    items: list[SegmentContact]
    next_cursor: str | None


async def _segment_scope(session, account):
    if not await session.scalar(text(f"SELECT to_regclass('{CONTACT_SEGMENTS}') IS NOT NULL")):
        raise HTTPException(503, "contact_segments_not_installed")
    await session.execute(text("SELECT set_config('app.contact_segment_account', :account, true)"),
                          {"account": str(account)})


async def read_segment(session, tenant, account, segment_id):
    await _segment_scope(session, account)
    return (await session.execute(text(f"""
        SELECT {_FIELDS} FROM {CONTACT_SEGMENTS} WHERE {_SCOPE} AND id=:id
    """), {"tenant": tenant, "account": account, "id": segment_id})).mappings().first()


async def segment_contacts_query(session, tenant, account, filters, *, require_consent_storage=False):
    attribute = filters.attribute
    consent_available = await bind_consent_scope(session, account, required=require_consent_storage or filters.consent is not None)
    consent_value = "COALESCE(consent.status, 'unknown')" if consent_available else "'unknown'::text"
    consent_version = "consent.version" if consent_available else "NULL::bigint"
    consent_join = f"""
        LEFT JOIN LATERAL (
            SELECT s.status, s.version FROM {CONTACT_CONSENTS} s
            WHERE (s.tenant_id, s.account_id, s.contact_id)=(c.tenant_id, c.account_id, c.id)
            ORDER BY s.version DESC LIMIT 1
        ) consent ON true
    """ if consent_available else ""
    sql = f"""
                SELECT c.id, c.provider_user_id, COALESCE(p.name, '') AS name,
                    COALESCE(p.organization, '') AS organization, c.identity_evidence AS identity,
                    c.synthetic, c.created_at, {consent_value} AS consent, {consent_version} AS consent_version
                FROM public.contacts c LEFT JOIN {CONTACT_PROFILES} p
                    ON (p.tenant_id, p.account_id, p.contact_id)=(c.tenant_id, c.account_id, c.id)
                {consent_join}
                WHERE c.tenant_id=:tenant AND c.account_id=:account
                  AND (:query='' OR strpos(lower(c.provider_user_id COLLATE pg_catalog.pg_unicode_fast),
                                           lower(:query COLLATE pg_catalog.pg_unicode_fast))>0
                       OR strpos(lower(p.name COLLATE pg_catalog.pg_unicode_fast),
                                 lower(:query COLLATE pg_catalog.pg_unicode_fast))>0)
                  AND (:organization='' OR strpos(lower(p.organization COLLATE pg_catalog.pg_unicode_fast),
                                                  lower(:organization COLLATE pg_catalog.pg_unicode_fast))>0)
                  AND (CAST(:identity AS text) IS NULL OR c.identity_evidence=:identity)
                  AND (:sample='all' OR c.synthetic=(:sample='synthetic'))
                  AND (CAST(:consent AS text) IS NULL OR {consent_value}=:consent)
                  AND (CAST(:attribute AS text) IS NULL OR EXISTS (
                      SELECT 1 FROM jsonb_array_elements(p.attributes) AS field
                      WHERE lower((field->>'label') COLLATE pg_catalog.pg_unicode_fast)
                            =lower(CAST(:attribute AS text) COLLATE pg_catalog.pg_unicode_fast)
                        AND lower((field->>'value') COLLATE pg_catalog.pg_unicode_fast)
                            =lower(CAST(:value AS text) COLLATE pg_catalog.pg_unicode_fast)
                  ))
    """
    params = {"tenant": tenant, "account": account, "query": filters.query,
              "organization": filters.organization, "identity": filters.identity, "sample": filters.sample,
              "attribute": attribute.label if attribute else None, "value": attribute.value if attribute else None,
              "consent": filters.consent}
    return sql, params, consent_available


async def _members(auth, account, member, filters, cursor, limit, segment=None):
    identifier = segment.id if segment else None
    version = segment.version if segment else None
    filters_key = filters.model_dump()
    if filters.consent is None:
        filters_key.pop("consent")
    key = fingerprint("contact_segment_members", workspace=str(auth.tenant_id), account=str(account),
        membership=str(member["id"]), generation=member["access_generation"], filters=filters_key,
        segment=str(identifier) if identifier else None, version=version)
    stamp, after = parse_cursor(cursor, key) if cursor is not None else (None, None)
    matched, params, consent_available = await segment_contacts_query(auth.session, auth.tenant_id, account, filters)
    await _query_budget(auth.session)
    try:
        result = (await auth.session.execute(text(f"""
            WITH matched AS MATERIALIZED ({matched})
            SELECT count(*) AS total, count(*) FILTER (WHERE consent='granted') AS with_consent, ARRAY(
                SELECT to_jsonb(row) FROM matched row
                WHERE CAST(:stamp AS timestamptz) IS NULL OR (row.created_at, row.id)<(:stamp, CAST(:after AS uuid))
                ORDER BY row.created_at DESC, row.id DESC LIMIT :limit
            ) AS items FROM matched
        """), {**params, "stamp": stamp, "after": after, "limit": limit + 1})).mappings().one()
    except DBAPIError as error:
        if getattr(error.orig, "sqlstate", None) == "57014":
            raise HTTPException(503, "contact_segment_query_timed_out") from None
        raise
    items = [SegmentContact.model_validate(row) for row in result["items"][:limit]]
    next_cursor = page_cursor(items[-1].model_dump(), key) if len(result["items"]) > limit else None
    return SegmentMembers(account_id=account, segment_id=identifier, version=version,
                          total=result["total"], with_consent=result["with_consent"], consent_available=consent_available,
                          items=items, next_cursor=next_cursor)


def router(authenticate):
    routes = APIRouter(prefix="/v1/accounts/{account_id}/inbox-contact-segments", tags=["Inbox contact segments"])

    @routes.get("", response_model=SegmentList)
    async def segments(account_id: UUID, request: Request, auth=Depends(authenticate)):
        key, member = await catalog_read_scope(auth, request, account_id, action="inbox:manage")
        await _segment_scope(auth.session, account_id)
        rows = (await auth.session.execute(text(f"""
            SELECT {_FIELDS} FROM {CONTACT_SEGMENTS} WHERE {_SCOPE} ORDER BY lower(name), id LIMIT {_LIMIT}
        """), {"tenant": auth.tenant_id, "account": account_id})).mappings().all()
        await read_deadlines(auth, request, key, member)
        return SegmentList(items=[Segment.model_validate(row) for row in rows])

    @routes.put("/{segment_id}", response_model=Segment)
    async def save(account_id: UUID, segment_id: UUID, body: SegmentUpdate, request: Request,
                   auth=Depends(authenticate)):
        async with mutation_context(auth, request, account_id, action="inbox:manage") as ctx:
            current = await read_segment(ctx.session, ctx.tenant_id, account_id, segment_id)
            if body.expected_version != (current["version"] if current else 0):
                raise HTTPException(409, "contact_segment_version_conflict")
            if current is None and body.archived:
                raise HTTPException(409, "contact_segment_not_found")
            params = {"tenant": ctx.tenant_id, "account": account_id, "id": segment_id, "name": body.name,
                      "filters": body.filters.model_dump_json(), "archived": body.archived,
                      "version": body.expected_version + 1}
            if current is None and await ctx.session.scalar(text(f"""
                SELECT count(*) FROM {CONTACT_SEGMENTS} WHERE {_SCOPE}
            """), params) >= _LIMIT:
                raise HTTPException(429, "contact_segment_limit")
            if not body.archived and await ctx.session.scalar(text(f"""
                SELECT 1 FROM {CONTACT_SEGMENTS} WHERE {_SCOPE} AND id<>:id
                    AND archived_at IS NULL AND {NAME_CONFLICT_SQL}
            """), params):
                raise HTTPException(409, "contact_segment_name_conflict")
            await prepare_private_refresh(ctx, ("catalog",))
            row = (await ctx.session.execute(text(f"""
                INSERT INTO {CONTACT_SEGMENTS} (tenant_id, account_id, id, name, filters, version, updated_at)
                VALUES (:tenant, :account, :id, :name, CAST(:filters AS jsonb), :version, statement_timestamp())
                ON CONFLICT (tenant_id, account_id, id) DO UPDATE SET
                    name=excluded.name, filters=excluded.filters, version=excluded.version, updated_at=excluded.updated_at,
                    archived_at=CASE WHEN :archived THEN COALESCE({CONTACT_SEGMENTS}.archived_at, statement_timestamp()) END
                RETURNING {_FIELDS}
            """), params)).mappings().one()
            previous_archived = current is not None and current["archived_at"] is not None
            action = ("archived" if body.archived else "restored") if body.archived != previous_archived else (
                "created" if current is None else "updated")
            await record(auth, f"contact_segment.{action}", segment_id)
            await finish_change(ctx)
            return Segment.model_validate(row)

    @routes.post("/preview", response_model=SegmentMembers)
    async def preview(account_id: UUID, body: PreviewRequest, request: Request, auth=Depends(authenticate)):
        key, member, manager = await inbox_account_storage_scope(auth, request, account_id, resource=CONTACT_PROFILES)
        if not manager:
            raise HTTPException(403, "action_not_allowed")
        result = await _members(auth, account_id, member, body.filters, body.cursor, body.limit)
        await read_deadlines(auth, request, key, member)
        return result

    @routes.get("/{segment_id}/members", response_model=SegmentMembers)
    async def members(account_id: UUID, segment_id: UUID, request: Request, cursor: str | None = Query(None, max_length=512),
                      limit: int = Query(30, ge=1, le=100), auth=Depends(authenticate)):
        key, member, manager = await inbox_account_storage_scope(auth, request, account_id, resource=CONTACT_PROFILES)
        if not manager:
            raise HTTPException(403, "action_not_allowed")
        row = await read_segment(auth.session, auth.tenant_id, account_id, segment_id)
        if row is None:
            raise HTTPException(409, "contact_segment_not_found")
        segment = Segment.model_validate(row)
        result = await _members(auth, account_id, member, segment.filters, cursor, limit, segment)
        await read_deadlines(auth, request, key, member)
        return result

    return routes
