"""Account-scoped help articles with separate editable and public copies."""
from datetime import datetime
from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel, ConfigDict, Field, StrictInt, field_validator
from sqlalchemy import select, text

from . import models as m
from .db import tenant_session
from .inbox import read_deadlines
from .inbox_catalog import bounded_text, catalog_read_scope
from .inbox_collaboration_core import finish_change, mutation_context, prepare_private_refresh
from .inbox_views_schema import HELP_ARTICLES
from .management import record
from .web_chat import active_web_chat_site

_LIMIT = 100
_SCOPE = "tenant_id=:tenant AND account_id=:account"
_EDITOR_COLUMNS = "id, title, version, published_at, updated_at"
_EDITOR_STATE = _EDITOR_COLUMNS + ", body"


class ArticleSummary(BaseModel):
    id: UUID
    title: str
    version: int
    published_at: datetime | None
    updated_at: datetime


class Article(ArticleSummary):
    body: str


class ArticleList(BaseModel):
    items: list[ArticleSummary]


class ArticleCommand(BaseModel):
    model_config = ConfigDict(extra="forbid")
    expected_version: StrictInt = Field(ge=0, lt=9007199254740991)


class ArticleEdit(ArticleCommand):
    action: Literal["draft", "publish"]
    title: str = Field(max_length=120)
    body: str = Field(max_length=12000)

    @field_validator("title")
    @classmethod
    def clean_title(cls, value):
        return " ".join(bounded_text(value, characters=120, octets=480).split())

    @field_validator("body")
    @classmethod
    def clean_body(cls, value):
        return bounded_text(value, characters=12000, octets=48000).strip()


class ArticleUnpublish(ArticleCommand):
    action: Literal["unpublish"]


class PublicArticle(BaseModel):
    id: UUID
    title: str
    body: str
    published_at: datetime


class PublicArticleSummary(BaseModel):
    id: UUID
    title: str
    preview: str


class PublicHelp(BaseModel):
    title: str
    items: list[PublicArticleSummary]


async def scope_articles(session, account, *, editor=False, optional=False):
    if not await session.scalar(text(f"SELECT to_regclass('{HELP_ARTICLES}') IS NOT NULL")):
        if optional:
            return False
        raise HTTPException(503 if editor else 404, "help_articles_unavailable")
    await session.execute(text("""
        SELECT set_config('app.help_account', :account, true), set_config('app.help_editor', :editor, true)
    """), {"account": str(account), "editor": "1" if editor else "0"})
    return True


async def _editor_scope(auth, request, account):
    key, member = await catalog_read_scope(auth, request, account, action="inbox:manage")
    kind = await auth.session.scalar(select(m.accounts.c.connector_type).where(
        m.accounts.c.tenant_id == auth.tenant_id, m.accounts.c.id == account))
    if kind != "web_chat":
        raise HTTPException(404, "help_articles_unavailable")
    await scope_articles(auth.session, account, editor=True)
    return key, member


def router(authenticate):
    routes = APIRouter(tags=["Help center"])
    editor = "/v1/accounts/{account_id}/help-articles"
    public = "/v1/public-help/{workspace}/{account}/{publication}/articles"

    @routes.get(editor, response_model=ArticleList)
    async def articles(account_id: UUID, request: Request, auth=Depends(authenticate)):
        key, member = await _editor_scope(auth, request, account_id)
        rows = (await auth.session.execute(text(f"""
            SELECT {_EDITOR_COLUMNS} FROM {HELP_ARTICLES} WHERE {_SCOPE}
            ORDER BY updated_at DESC, id LIMIT {_LIMIT}
        """), {"tenant": auth.tenant_id, "account": account_id})).mappings().all()
        await read_deadlines(auth, request, key, member)
        return ArticleList(items=[ArticleSummary(**row) for row in rows])

    @routes.get(editor + "/{article_id}", response_model=Article)
    async def article(account_id: UUID, article_id: UUID, request: Request, auth=Depends(authenticate)):
        key, member = await _editor_scope(auth, request, account_id)
        row = (await auth.session.execute(text(f"""
            SELECT {_EDITOR_STATE} FROM {HELP_ARTICLES} WHERE {_SCOPE} AND id=:id
        """), {"tenant": auth.tenant_id, "account": account_id, "id": article_id})).mappings().first()
        await read_deadlines(auth, request, key, member)
        if row is None:
            raise HTTPException(404, "help_article_not_found")
        return Article(**row)

    @routes.put(editor + "/{article_id}", response_model=Article)
    async def save(account_id: UUID, article_id: UUID, request: Request,
                   body: Annotated[ArticleEdit | ArticleUnpublish, Field(discriminator="action")],
                   auth=Depends(authenticate)):
        async with mutation_context(auth, request, account_id, action="inbox:manage") as ctx:
            if ctx.account["connector_type"] != "web_chat":
                raise HTTPException(404, "help_articles_unavailable")
            await scope_articles(ctx.session, account_id, editor=True)
            params = {"tenant": ctx.tenant_id, "account": account_id, "id": article_id,
                      "version": body.expected_version + 1}
            current = (await ctx.session.execute(text(f"""
                SELECT version, published_at FROM {HELP_ARTICLES} WHERE {_SCOPE} AND id=:id
            """), params)).mappings().first()
            if body.expected_version != (current["version"] if current else 0):
                raise HTTPException(409, "help_article_version_conflict")
            if isinstance(body, ArticleUnpublish) and (current is None or current["published_at"] is None):
                raise HTTPException(409, "help_article_not_published")
            if current is None and await ctx.session.scalar(text(f"""
                SELECT count(*) FROM {HELP_ARTICLES} WHERE {_SCOPE}
            """), params) >= _LIMIT:
                raise HTTPException(429, "help_article_limit")

            await prepare_private_refresh(ctx, ("catalog",))
            if isinstance(body, ArticleEdit):
                params.update(title=body.title, body=body.body, publish=body.action == "publish")
            if current is None:
                query = f"""
                    INSERT INTO {HELP_ARTICLES} (tenant_id, account_id, id, version, title, body, updated_at,
                        published_title, published_body, published_at)
                    VALUES (:tenant, :account, :id, :version, :title, :body, statement_timestamp(),
                        CASE WHEN :publish THEN :title END, CASE WHEN :publish THEN :body END,
                        CASE WHEN :publish THEN statement_timestamp() END)
                """
            else:
                changes = {
                    "draft": "title=:title, body=:body",
                    "publish": "title=:title, body=:body, published_title=:title, published_body=:body, "
                               "published_at=statement_timestamp()",
                    "unpublish": "published_title=NULL, published_body=NULL, published_at=NULL",
                }[body.action]
                query = f"""
                    UPDATE {HELP_ARTICLES} SET {changes}, version=:version, updated_at=statement_timestamp()
                    WHERE {_SCOPE} AND id=:id
                """
            row = (await ctx.session.execute(text(query + f" RETURNING {_EDITOR_STATE}"), params)).mappings().one()
            await record(auth, f"help_article.{body.action}", article_id)
            await finish_change(ctx)
            return Article(**row)

    @routes.get(public, response_model=PublicHelp)
    async def public_articles(workspace: UUID, account: UUID, publication: UUID, request: Request,
                              q: str = Query(default="", max_length=120)):
        if "\0" in q:
            raise HTTPException(422, "invalid_search")
        async with tenant_session(request.app.state.engine, workspace) as session:
            site = await active_web_chat_site(session, workspace, account, publication)
            await scope_articles(session, account)
            rows = (await session.execute(text(f"""
                SELECT id, published_title AS title, left(published_body, 220) AS preview
                FROM {HELP_ARTICLES} WHERE {_SCOPE} AND published_at IS NOT NULL
                    AND (:q='' OR strpos(lower(published_title COLLATE pg_catalog.pg_unicode_fast),
                                         lower(:q COLLATE pg_catalog.pg_unicode_fast))>0
                               OR strpos(lower(published_body COLLATE pg_catalog.pg_unicode_fast),
                                         lower(:q COLLATE pg_catalog.pg_unicode_fast))>0)
                ORDER BY published_at DESC, id LIMIT {_LIMIT}
            """), {"tenant": workspace, "account": account, "q": q.strip()})).mappings().all()
            return PublicHelp(title=site["name"], items=[PublicArticleSummary(**row) for row in rows])

    @routes.get(public + "/{article_id}", response_model=PublicArticle)
    async def public_article(workspace: UUID, account: UUID, publication: UUID, article_id: UUID, request: Request):
        async with tenant_session(request.app.state.engine, workspace) as session:
            await active_web_chat_site(session, workspace, account, publication)
            await scope_articles(session, account)
            row = (await session.execute(text(f"""
                SELECT id, published_title AS title, published_body AS body, published_at
                FROM {HELP_ARTICLES} WHERE {_SCOPE} AND id=:id AND published_at IS NOT NULL
            """), {"tenant": workspace, "account": account, "id": article_id})).mappings().first()
            if row is None:
                raise HTTPException(404, "help_article_not_found")
            return PublicArticle(**row)

    return routes
