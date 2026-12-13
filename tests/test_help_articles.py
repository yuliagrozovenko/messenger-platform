"""Published snapshots and account boundaries on the hosted help center."""
import asyncio
from uuid import uuid4

import httpx
from sqlalchemy import select, update

from messenger_platform_api import billing_models as bm, models as m
from messenger_platform_api.db import tenant_session
from test_identity import ORIGIN, identity_case as _identity_case
from test_inbox_control import control_case as _control_case
from test_postgres import db_case as _db_case

identity_case = _identity_case
control_case = _control_case
db_case = _db_case


async def test_articles_keep_public_copy_separate_and_revoke_access(control_case):
    case = control_case
    owner = case.owner
    async with tenant_session(case.base.engine, case.tenant) as session:
        await session.execute(update(bm.subscriptions).values(account_slot_limit=3))

    async def hosted_account(name):
        created = await owner.post("/v1/accounts", json={"name": name, "connector_type": "web_chat"})
        assert created.status_code == 201
        account = created.json()["id"]
        assert (await owner.post(f"/v1/accounts/{account}/start")).json()["status"] == "connected"
        settings = f"/v1/accounts/{account}/web-chat"
        published = await owner.put(settings, json={"enabled": True, "expected_version": 0})
        assert published.status_code == 200
        return account, settings, published.json()["publication_id"]

    account, settings, publication = await hosted_account("Доставка · демо")
    other, _, other_publication = await hosted_account("Other synthetic account")
    listing = f"/v1/accounts/{account}/help-articles"
    article_id = uuid4()
    editor = f"{listing}/{article_id}"
    public = f"/v1/public-help/{case.tenant}/{account}/{publication}/articles"
    public_article = f"{public}/{article_id}"
    draft = {"action": "draft", "expected_version": 0, "title": "Изменение доставки",
             "body": "Курьер приедет после 15:00.\n\nСвяжитесь с поддержкой."}

    async with case.base.admin.begin() as conn:
        await conn.execute(update(m.memberships).where(m.memberships.c.id == case.operator_memberships[0])
            .values(all_accounts=True, account_ids=[]))

    operator = case.operators[0]
    assert (await operator.get(listing)).status_code == 403
    assert (await operator.put(editor, json=draft)).status_code == 403
    assert (await owner.put(editor, json={**draft, "body": "   "})).status_code == 422
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=owner._transport.app), base_url=ORIGIN) as guest:
        assert (await guest.get(public)).json() == {"title": "Доставка · демо", "items": []}
        assert (await guest.get(editor)).status_code == 401
        created = await owner.put(editor, json=draft)
        assert created.status_code == 200 and created.json()["version"] == 1
        assert created.json()["published_at"] is None
        assert (await owner.get(editor)).json() == created.json()
        assert (await guest.get(public_article)).status_code == 404
        assert (await guest.get(public)).json()["items"] == []

        payload = {**draft, "action": "publish", "expected_version": 1}
        same_version = await asyncio.gather(owner.put(editor, json=payload), owner.put(editor, json=payload))
        assert sorted(response.status_code for response in same_version) == [200, 409]
        published = await guest.get(public_article)
        assert published.status_code == 200 and published.headers["Cache-Control"] == "no-store"
        assert published.json()["body"] == draft["body"]
        assert set(published.json()) == {"id", "title", "body", "published_at"}
        hits = (await guest.get(public, params={"q": "КУРЬЕР"})).json()["items"]
        assert [row["id"] for row in hits] == [str(article_id)]
        assert (await guest.get(public, params={"q": "изменение"})).json()["items"] == hits
        assert (await guest.get(public, params={"q": "%"})).json()["items"] == []

        revised = {**draft, "title": "Частный черновик", "body": "Текст для согласования", "expected_version": 2}
        assert (await owner.put(editor, json=revised)).status_code == 200
        assert (await owner.get(listing)).json()["items"][0]["title"] == revised["title"]
        assert (await guest.get(public_article)).json() == published.json()
        assert (await guest.get(public, params={"q": revised["title"]})).json()["items"] == []
        assert (await guest.get(f"/v1/public-help/{case.tenant}/{other}/{other_publication}/articles/{article_id}")).status_code == 404
        assert (await guest.get(public.replace(publication, other_publication))).status_code == 404
        assert (await guest.get(public.replace(str(case.tenant), str(uuid4())))).status_code == 404
        assert (await owner.get(editor.replace(account, other))).status_code == 404

        removed = await owner.put(editor, json={"action": "unpublish", "expected_version": 3})
        assert removed.status_code == 200 and removed.json()["body"] == revised["body"]
        assert (await guest.get(public_article)).status_code == 404
        assert (await guest.get(public)).json()["items"] == []
        assert (await owner.put(editor, json={**revised, "action": "publish", "expected_version": 4})).status_code == 200
        assert (await owner.put(settings, json={"enabled": False, "expected_version": 1})).status_code == 200
        assert (await guest.get(public)).status_code == 404
        assert (await guest.get(public_article)).status_code == 404
        assert (await owner.get(editor)).json()["version"] == 5

    async with tenant_session(case.base.engine, case.tenant) as session:
        audits = (await session.execute(select(m.audit.c.action).where(m.audit.c.object_id == article_id))).scalars().all()
        assert sorted(audits) == sorted(["help_article.draft"] * 2 + ["help_article.publish"] * 2 + ["help_article.unpublish"])
