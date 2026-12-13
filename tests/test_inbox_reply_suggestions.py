"""Suggestions use the current authorized conversation and approved source versions."""
from uuid import UUID, uuid4

import httpx
from sqlalchemy import update

from messenger_platform_api import models as m
from test_identity import ORIGIN, identity_case as _identity_case
from test_inbox_control import control_case as _control_case
from test_postgres import db_case as _db_case

identity_case = _identity_case
control_case = _control_case
db_case = _db_case


async def test_contextual_suggestions_recheck_published_and_active_content(control_case):
    case = control_case
    owner = case.owner
    response = await owner.post("/v1/accounts", json={"name": "Synthetic support", "connector_type": "web_chat"})
    assert response.status_code == 201
    account = response.json()["id"]
    prefix = f"/v1/accounts/{account}"
    assert (await owner.post(prefix + "/start")).status_code == 200
    site = (await owner.put(prefix + "/web-chat", json={"enabled": True, "expected_version": 0})).json()
    public = f"/v1/web-chat/{case.tenant}/{account}/{site['publication_id']}"

    def command():
        return {"Idempotency-Key": str(uuid4())}

    label = await owner.post(prefix + "/inbox-labels", headers=command(), json={"name": "Демо", "color": "blue"})
    assert label.status_code == 201
    saved = await owner.post(prefix + "/saved-replies", headers=command(),
        json={"title": "Условия возврата", "body": "Пришлите номер заказа, и мы оформим возврат."})
    assert saved.status_code == 201
    saved_id = saved.json()["saved_reply"]["id"]
    foreign = await owner.post(f"/v1/accounts/{case.account_id}/saved-replies", headers=command(),
        json={"title": "Возврат чужого аккаунта", "body": "Скрытый текст соседнего аккаунта."})
    assert foreign.status_code == 201
    article_id = uuid4()
    article_path = f"{prefix}/help-articles/{article_id}"
    published = {"title": "Как вернуть заказ", "body": "Для возврата заказа обратитесь в чат поддержки."}
    assert (await owner.put(article_path, json={**published, "action": "publish", "expected_version": 0})).status_code == 200
    draft = {"title": "Черновик возврата", "body": "Служебное согласование возврата заказа."}
    assert (await owner.put(article_path, json={**draft, "action": "draft", "expected_version": 1})).status_code == 200
    secret = await owner.put(f"{prefix}/help-articles/{uuid4()}",
        json={**draft, "action": "draft", "expected_version": 0})
    assert secret.status_code == 200
    long_body = "Отслеживание отправления. " + "Проверяйте статус в письме. " * 200
    long_article = await owner.put(f"{prefix}/help-articles/{uuid4()}", json={
        "title": "Отслеживание", "body": long_body, "action": "publish", "expected_version": 0})
    assert long_article.status_code == 200

    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=owner._transport.app),
            base_url=ORIGIN, headers={"Origin": ORIGIN}) as guest:
        assert (await guest.post(public + "/session")).status_code == 204
        for inquiry in ("Сначала про отслеживание", "Как вернуть заказ?"):
            sent = await guest.post(public + "/messages", json={"message_id": str(uuid4()), "text": inquiry})
            assert sent.status_code == 201
        thread = (await owner.get(f"/v1/conversations?account_id={account}")).json()["items"][0]
        path = f"/v1/conversations/{thread['id']}/reply-suggestions"
        assert (await guest.post(path, json={})).status_code == 401
        assert (await case.operators[0].post(path, json={})).status_code == 404
        contextual = await owner.post(path, json={})
        assert contextual.status_code == 200
        assert contextual.headers["Cache-Control"] == "no-store"
        assert contextual.json()["conversation_id"] == thread["id"]
        rows = {row["source"]: row for row in contextual.json()["items"]}
        assert len(contextual.json()["items"]) == 2
        assert rows["article"]["title"] == published["title"] and rows["article"]["preview"] == published["body"]
        assert rows["saved_reply"]["id"] == saved_id
        assert (await owner.post(path, json={"query": "согласование"})).json()["items"] == []
        assert (await owner.post(path, json={"query": "!"})).status_code == 422

        def reference(row):
            return {key: row[key] for key in ("source", "id", "revision")}

        resolve_path = path + "/resolve"
        prepared = await owner.post(resolve_path, json=reference(rows["article"]))
        assert prepared.status_code == 200 and prepared.json()["body"] == published["body"]
        manual = (await owner.post(path, json={"query": "отслеживания"})).json()["items"]
        assert len(manual) == 1 and manual[0]["partial"] is True and manual[0]["id"] == long_article.json()["id"]
        assert (await owner.post(path, json={"query": "ОТСЛЕЖИВАНИЕ"})).json()["items"] == manual
        assert manual[0]["preview"] == long_body[:240]
        excerpt = (await owner.post(resolve_path, json=reference(manual[0]))).json()
        assert excerpt["partial"] is True and excerpt["body"] == long_body[:4000].rstrip()
        assert (await owner.put(article_path, json={"action": "unpublish", "expected_version": 2})).status_code == 200
        assert (await owner.post(resolve_path, json=reference(rows["article"]))).status_code == 409
        assert (await owner.post(f"/v1/saved-replies/{saved_id}/archive",
            json={"expected_version": 1}, headers=command())).status_code == 200
        assert (await owner.post(resolve_path, json=reference(rows["saved_reply"]))).status_code == 409
        assert (await owner.post(path, json={})).json()["items"] == []

        operator = case.operators[0]
        async with case.base.admin.begin() as conn:
            await conn.execute(update(m.memberships).where(m.memberships.c.id == case.operator_memberships[0])
                .values(account_ids=[UUID(account)]))
        assert (await operator.post(path, json={"query": "отслеживания"})).status_code == 409
        assigned = await owner.post(f"/v1/conversations/{thread['id']}/assign", headers=command(), json={
            "expected_control_version": thread["control_version"], "assignee_membership_id": str(case.operator_memberships[0]),
        })
        assert assigned.status_code == 200
        assert (await owner.post(path, json={})).status_code == 409
        assert (await operator.post(resolve_path, json=reference(manual[0]))).json() == excerpt
        assert len((await guest.get(public + "/messages")).json()["items"]) == 2
