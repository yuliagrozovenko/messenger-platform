"""Rank approved account content against the current conversation."""
import re
import unicodedata
from datetime import datetime
from typing import Literal
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import DateTime, Text, cast, column, func, literal, literal_column, null, select, table, union_all
from sqlalchemy.exc import DBAPIError

from . import conversation_models as cm, inbox_collaboration_models as ic, models as m
from .help_articles import scope_articles
from .inbox import read_deadlines, send_policy_error
from .inbox_catalog import catalog_read_scope, current_saved_replies, require_cookie, retained_reply_content
from .inbox_search import _query_budget, search_terms
from .inbox_views_schema import SCHEMA

_LIMIT = 6
_DICTIONARY = literal_column("'russian'::regconfig")
_articles = table("help_articles", column("tenant_id"), column("account_id"), column("id"),
    column("published_at"), column("published_title"), column("published_body"), schema=SCHEMA).c
Source = Literal["saved_reply", "article"]


class SuggestionSearch(BaseModel):
    model_config = ConfigDict(extra="forbid")
    query: str | None = Field(default=None, max_length=160)


class SuggestionRef(BaseModel):
    model_config = ConfigDict(extra="forbid")
    source: Source
    id: UUID
    revision: str = Field(max_length=32, pattern=r"^\d+(?:\.\d{1,6})?$")


class Suggestion(SuggestionRef):
    title: str
    preview: str
    partial: bool


class SuggestedDraft(SuggestionRef):
    body: str
    partial: bool


class Suggestions(BaseModel):
    conversation_id: UUID
    items: list[Suggestion]


def _tsquery(value, *, contextual=False):
    minimum = 3 if contextual else 2
    words = re.findall(r"[^\W_]+", unicodedata.normalize("NFKC", value).casefold())
    keywords = dict.fromkeys(word for word in words if minimum <= len(word) <= 48
                             and (not contextual or not word.isdecimal()))
    return " OR ".join(f'"{word}"' for word in list(keywords)[:16])


async def _read_context(auth, request, conversation_id):
    require_cookie(auth)
    thread = cm.conversations.c
    query = select(cm.conversations).where(thread.tenant_id == auth.tenant_id, thread.id == conversation_id,
                                           thread.account_id.in_(auth.account_ids))
    account = await auth.session.scalar(query.with_only_columns(thread.account_id))
    if account is None:
        raise HTTPException(404, "not_found")
    key, member = await catalog_read_scope(auth, request, account)
    conversation = (await auth.session.execute(query)).mappings().one_or_none()
    if conversation is None:
        raise HTTPException(404, "not_found")
    if "messages:send" not in auth.actions or send_policy_error(conversation, actor_origin="operator",
            membership_id=member["id"], role=member["role"]) is not None:
        raise HTTPException(409, "reply_suggestions_unavailable")
    return conversation, key, member


async def _sources(session, tenant, account):
    reply, revision = ic.saved_replies.c, ic.saved_reply_revisions.c
    replies = retained_reply_content(current_saved_replies()).where(
        reply.tenant_id == tenant, reply.account_id == account, reply.archived_at.is_(None)
    ).with_only_columns(literal("saved_reply", type_=Text).label("source"), reply.id,
        cast(reply.version, Text).label("revision"), revision.title, revision.body, revision.body_expires_at)
    if not await scope_articles(session, account, optional=True):
        return replies.subquery()
    articles = select(literal("article", type_=Text), _articles.id,
        cast(func.extract("epoch", _articles.published_at), Text), _articles.published_title,
        _articles.published_body, cast(null(), DateTime(timezone=True))).where(
            _articles.tenant_id == tenant, _articles.account_id == account, _articles.published_at.is_not(None))
    return union_all(replies, articles).subquery()


async def _read_matches(session, sources, keywords):
    source = sources.c
    terms = func.websearch_to_tsquery(_DICTIONARY, keywords)
    # The C-locale text parser preserves Cyrillic capitals. Normalize before
    # stemming to match the lowercased terms produced by _tsquery.
    title = func.lower(source.title.collate("pg_unicode_fast"))
    body = func.lower(source.body.collate("pg_unicode_fast"))
    words = func.setweight(func.to_tsvector(_DICTIONARY, title), literal_column("'A'")).op("||")(
        func.setweight(func.to_tsvector(_DICTIONARY, body), literal_column("'D'")))
    query = select(source.source, source.id, source.revision, source.title,
        func.left(source.body, 240).label("preview"), (func.length(source.body) > 4000).label("partial"),
        source.body_expires_at).where(words.bool_op("@@")(terms)).order_by(
            func.ts_rank(words, terms, 32).desc(), source.title, source.source, source.id).limit(_LIMIT)
    await _query_budget(session)
    try:
        return (await session.execute(query)).mappings().all()
    except DBAPIError as error:
        if getattr(error.orig, "sqlstate", None) == "57014":
            raise HTTPException(503, "reply_suggestions_timed_out") from None
        raise


def _visible_at(row, now: datetime):
    return row["body_expires_at"] is None or row["body_expires_at"] > now


def router(authenticate):
    routes = APIRouter(tags=["Inbox reply suggestions"])
    path = "/v1/conversations/{conversation_id}/reply-suggestions"

    @routes.post(path, response_model=Suggestions)
    async def suggestions(conversation_id: UUID, body: SuggestionSearch, request: Request,
                          auth=Depends(authenticate)):
        thread, key, member = await _read_context(auth, request, conversation_id)
        account = thread["account_id"]
        if body.query is None:
            message = m.messages.c
            latest = await auth.session.scalar(select(message.text).where(message.tenant_id == auth.tenant_id,
                message.account_id == account, message.conversation_id == conversation_id,
                message.conversation_sequence == thread["last_inbound_live_sequence"],
                message.direction == "inbound", message.source == "live"))
            keywords = _tsquery(latest or "", contextual=True)
        else:
            keywords = _tsquery(search_terms(body.query))
        rows = []
        if keywords:
            sources = await _sources(auth.session, auth.tenant_id, account)
            rows = await _read_matches(auth.session, sources, keywords)
        await read_deadlines(auth, request, key, member)
        now = await auth.session.scalar(select(func.clock_timestamp()))
        return Suggestions(conversation_id=conversation_id,
            items=[Suggestion(**{field: row[field] for field in Suggestion.model_fields})
                   for row in rows if _visible_at(row, now)])

    @routes.post(path + "/resolve", response_model=SuggestedDraft)
    async def resolve(conversation_id: UUID, body: SuggestionRef, request: Request, auth=Depends(authenticate)):
        thread, key, member = await _read_context(auth, request, conversation_id)
        sources = await _sources(auth.session, auth.tenant_id, thread["account_id"])
        row = (await auth.session.execute(select(sources).where(sources.c.source == body.source,
            sources.c.id == body.id, sources.c.revision == body.revision))).mappings().first()
        await read_deadlines(auth, request, key, member)
        now = await auth.session.scalar(select(func.clock_timestamp()))
        if row is None or not _visible_at(row, now):
            raise HTTPException(409, "reply_suggestion_changed")
        return SuggestedDraft(**body.model_dump(), body=row["body"][:4000].rstrip(), partial=len(row["body"]) > 4000)

    return routes
