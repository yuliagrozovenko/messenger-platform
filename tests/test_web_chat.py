"""Hosted visitor sessions and the normal Inbox send boundary on PostgreSQL."""
import asyncio
from uuid import UUID, uuid4

import httpx
from sqlalchemy import select, text

from messenger_platform_api import models as m
from messenger_platform_api.db import tenant_session
from messenger_platform_api.inbox_views_schema import WEB_CHAT_SESSIONS, WEB_CHAT_SITES
from messenger_platform_jobs.worker import Worker
from test_identity import ORIGIN, identity_case as _identity_case
from test_inbox_control import control_case as _control_case
from test_postgres import db_case as _db_case

identity_case = _identity_case
control_case = _control_case
db_case = _db_case


async def test_hosted_web_chat_is_private_idempotent_and_revocable(control_case):
    case = control_case
    owner = case.owner
    created = await owner.post("/v1/accounts", json={"name": "Synthetic customer chat", "connector_type": "web_chat"})
    assert created.status_code == 201
    account = created.json()["id"]
    settings = f"/v1/accounts/{account}/web-chat"
    enable = {"enabled": True, "expected_version": 0}
    assert (await owner.put(settings, json=enable)).status_code == 409
    assert (await owner.post(f"/v1/accounts/{account}/start")).json()["status"] == "connected"
    flags = (await owner.get(f"/v1/accounts/{account}/capabilities")).json()
    assert flags["availability"] == "hosted" and flags["features"]["receive_text"]["support"] == "supported"
    publication = await owner.put(settings, json=enable)
    assert publication.status_code == 200 and publication.json()["version"] == 1
    assert (await owner.put(settings, json=enable)).status_code == 409
    route = f"/v1/web-chat/{case.tenant}/{account}/{publication.json()['publication_id']}"
    key = {"message_id": str(uuid4()), "text": "Synthetic help request"}
    transport = httpx.ASGITransport(app=owner._transport.app)
    async with httpx.AsyncClient(transport=transport, base_url=ORIGIN, headers={"Origin": ORIGIN}) as a, \
            httpx.AsyncClient(transport=transport, base_url=ORIGIN, headers={"Origin": ORIGIN}) as b:
        initial = await a.get(route + "/messages")
        assert initial.json() == {"title": "Synthetic customer chat", "visitor": False, "items": []}
        assert (await a.post(route + "/messages", json=key)).status_code == 401
        assert (await a.post(route + "/session", headers={"Origin": "https://different.example"})).status_code == 403
        started = await a.post(route + "/session")
        assert started.status_code == 204 and "HttpOnly" in started.headers["set-cookie"]
        assert "SameSite=strict" in started.headers["set-cookie"] and f"Path={route}" in started.headers["set-cookie"]
        assert (await a.post(route + "/session")).status_code == 204
        message = await a.post(route + "/messages", json=key)
        assert message.status_code == 201
        assert (await a.post(route + "/messages", json=key)).json() == message.json()
        assert (await a.post(route + "/messages", json={**key, "text": "Changed replay"})).status_code == 409
        assert (await b.get(route + "/messages")).json() == initial.json()
        assert (await b.post(route + "/session")).status_code == 204
        second = await b.post(route + "/messages", json=key)
        assert second.status_code == 201 and second.json()["id"] != message.json()["id"]
        assert (await b.get(route + "/messages")).json()["items"] == [second.json()]

        rows = (await owner.get(f"/v1/conversations?account_id={account}&queue=all")).json()["items"]
        first = next(row for row in rows if row["last_message"]["message_id"] == message.json()["id"])
        assert first["attention"]["needs_reply"] and first["synthetic"]
        thread = f"/v1/conversations/{first['id']}/messages"
        reply = {"text": "Synthetic operator answer", "expected_control_version": first["control_version"]}
        queued = await owner.post(thread, json=reply, headers={"Idempotency-Key": "hosted-first-reply"})
        assert queued.status_code == 202
        assert (await a.get(route + "/messages")).json()["items"] == [message.json()]
        worker = Worker(case.base.engine, case.settings)
        assert await worker.process_one(case.tenant)
        assert not await worker.process_one(case.tenant)
        history = (await a.get(route + "/messages")).json()["items"]
        assert [row["direction"] for row in history] == ["inbound", "outbound"]
        assert history[1]["id"] == queued.json()["message_id"] and history[1]["text"] == reply["text"]
        assert (await b.get(route + "/messages")).json()["items"] == [second.json()]

        async with case.base.admin.begin() as conn:
            await conn.execute(text(f"""
                UPDATE {WEB_CHAT_SESSIONS} SET inbound_window=statement_timestamp(), inbound_count=30
                WHERE tenant_id=:tenant AND account_id=:account AND id=:id
            """), {"tenant": case.tenant, "account": UUID(account), "id": UUID(first["destination"]["id"])})
        limited = await a.post(route + "/messages", json={**key, "message_id": str(uuid4())})
        assert limited.status_code == 429
        assert (await a.post(route + "/messages", json=key)).json() == message.json()
        async with tenant_session(case.base.engine, case.tenant) as session:
            assert await session.scalar(text(f"SELECT inbound_count FROM {WEB_CHAT_SITES}")) == 2

        next_reply = await owner.post(thread, json=reply, headers={"Idempotency-Key": "hosted-after-revocation"})
        assert next_reply.status_code == 202
        assert (await owner.put(settings, json={"enabled": False, "expected_version": 1})).status_code == 200
        assert (await a.get(route + "/messages")).status_code == 404
        assert (await a.post(route + "/messages", json=key)).status_code == 404
        assert await worker.process_one(case.tenant)
        message_id = UUID(next_reply.json()["message_id"])
        async with tenant_session(case.base.engine, case.tenant) as session:
            failed = (await session.execute(select(m.messages).where(m.messages.c.id == message_id))).mappings().one()
            assert failed["status"] == "failed" and failed["error_code"] == "web_chat_visitor_unavailable"
            assert await session.scalar(select(m.usage.c.state).where(m.usage.c.message_id == message_id)) == "released"
        republished = (await owner.put(settings, json={"enabled": True, "expected_version": 2})).json()
        assert republished["publication_id"] != publication.json()["publication_id"]
        new_route = f"/v1/web-chat/{case.tenant}/{account}/{republished['publication_id']}"
        assert (await a.get(new_route + "/messages")).json() == initial.json()
        assert (await owner.post(f"/v1/accounts/{account}/restart")).status_code == 200
        assert (await b.get(new_route + "/messages")).status_code == 404
        assert (await owner.get(settings)).json() == {"publication_id": None, "version": 3, "ready": True}


async def test_portal_requests_are_private_independent_and_revocable(control_case, monkeypatch):
    case = control_case
    owner = case.owner
    created = await owner.post("/v1/accounts", json={"name": "Synthetic support portal", "connector_type": "web_chat"})
    account = created.json()["id"]
    prefix = f"/v1/accounts/{account}"
    assert (await owner.post(prefix + "/start")).status_code == 200
    settings = prefix + "/web-chat"
    site = (await owner.put(settings, json={"enabled": True, "expected_version": 0})).json()
    assert (await owner.put(prefix + "/web-chat-feedback", json={"enabled": True, "expected_version": 0})).status_code == 200
    base = f"/v1/web-chat/{case.tenant}/{account}/{site['publication_id']}"
    transport = httpx.ASGITransport(app=owner._transport.app)

    def message(value):
        return {"message_id": str(uuid4()), "text": value}

    async with (
        httpx.AsyncClient(transport=transport, base_url=ORIGIN, headers={"Origin": ORIGIN}) as a,
        httpx.AsyncClient(transport=transport, base_url=ORIGIN, headers={"Origin": ORIGIN}) as b,
    ):
        assert (await a.get(base + "/requests")).json() == {
            "title": "Synthetic support portal", "visitor": False, "items": [], "can_create": True}
        inquiry = message("Synthetic delivery question")
        assert (await a.post(base + "/requests", json=inquiry)).status_code == 401
        assert (await a.post(base + "/session")).status_code == 204
        assert (await a.post(base + "/requests", json=inquiry, headers={"Origin": "https://different.example"})).status_code == 403
        legacy = message("Synthetic original web chat")
        assert (await a.post(base + "/messages", json=legacy)).status_code == 201
        legacy_id = (await a.get(base + "/requests")).json()["items"][0]["id"]
        results = await asyncio.gather(*(a.post(base + "/requests", json=inquiry) for _ in range(2)))
        assert results[0].status_code == results[1].status_code == 201 and results[0].json() == results[1].json()
        first = results[0].json()["id"]
        assert (await a.post(base + "/requests", json={**inquiry, "text": "Changed replay"})).status_code == 409
        second = (await a.post(base + "/requests", json=message("Synthetic refund question"))).json()["id"]
        directory = (await a.get(base + "/requests")).json()
        assert [item["id"] for item in directory["items"]] == [second, first, legacy_id]
        assert [item["subject"] for item in directory["items"]] == [
            "Synthetic refund question", inquiry["text"], legacy["text"]]
        assert (await a.get(base + "/messages")).json()["items"][0]["text"] == legacy["text"]
        assert (await a.get(base + f"/messages?request_id={legacy_id}")).json()["status"] == "open"

        request_path = base + f"/messages?request_id={first}"
        assert (await b.get(request_path)).status_code == 404
        assert (await b.post(base + "/session")).status_code == 204
        assert (await b.get(base + "/requests")).json()["items"] == []
        assert (await b.get(request_path)).status_code == 404
        assert (await b.post(request_path, json=message("Wrong visitor"))).status_code == 404
        assert (await b.get(base + f"/messages?request_id={legacy_id}")).status_code == 404

        threads = (await owner.get(f"/v1/conversations?account_id={account}&queue=all")).json()["items"]
        opened = next(row for row in threads if row["destination"]["id"] == first)
        thread = f"/v1/conversations/{opened['id']}"
        reply = "Synthetic answer from an operator"
        response = await owner.post(thread + "/messages",
            json={"text": reply, "expected_control_version": opened["control_version"]},
            headers={"Idempotency-Key": "support-portal-reply"})
        assert response.status_code == 202
        assert [row["text"] for row in (await a.get(request_path)).json()["items"]] == [inquiry["text"]]
        assert await Worker(case.base.engine, case.settings).process_one(case.tenant)
        assert [row["text"] for row in (await a.get(request_path)).json()["items"]] == [inquiry["text"], reply]

        closed = await owner.patch(thread + "/status",
            json={"status": "resolved", "expected_control_version": opened["control_version"]},
            headers={"Idempotency-Key": "support-portal-resolve"})
        assert closed.status_code == 200
        resolved = (await a.get(request_path)).json()
        assert resolved["status"] == "resolved"
        feedback = {**resolved["feedback"], "score": 5}
        assert (await b.post(base + f"/feedback?request_id={first}", json=feedback)).status_code == 404
        assert (await a.post(base + f"/feedback?request_id={first}", json=feedback)).status_code == 200
        follow_up = message("Synthetic update to delivery")
        assert (await a.post(request_path, json=follow_up)).status_code == 201
        monkeypatch.setattr("messenger_platform_api.web_chat._MESSAGE_PAGE", 2)
        recent = (await a.get(request_path)).json()
        assert recent["status"] == "open" and "feedback" not in recent
        assert [row["text"] for row in recent["items"]] == [reply, follow_up["text"]]
        older = (await a.get(request_path + f"&before_sequence={recent['next_before_sequence']}")).json()
        assert [row["text"] for row in older["items"]] == [inquiry["text"]] and older["next_before_sequence"] is None
        monkeypatch.setattr("messenger_platform_api.web_chat._REQUEST_LIMIT", 2)
        assert (await a.get(base + "/requests")).json()["can_create"] is False
        assert (await a.post(base + "/requests", json=message("One request too many"))).status_code == 409
        assert (await a.post(base + "/requests", json=inquiry)).json() == {"id": first}

        version = (await owner.get(thread)).json()["control_version"]
        waiting = await owner.post(thread + "/messages", json={"text": reply, "expected_control_version": version},
            headers={"Idempotency-Key": "support-portal-expiring-session"})
        assert waiting.status_code == 202
        async with case.base.admin.begin() as conn:
            await conn.execute(text(f"""
                UPDATE {WEB_CHAT_SESSIONS} SET expires_at=clock_timestamp()
                WHERE tenant_id=:tenant AND account_id=:account AND id=:id
            """), {"tenant": case.tenant, "account": UUID(account), "id": UUID(legacy_id)})
        assert (await a.get(base + "/requests")).json()["items"] == []
        assert (await a.get(request_path)).status_code == 404
        assert await Worker(case.base.engine, case.settings).process_one(case.tenant)
        async with tenant_session(case.base.engine, case.tenant) as session:
            error = await session.scalar(select(m.messages.c.error_code).where(
                m.messages.c.id == UUID(waiting.json()["message_id"])))
            assert error == "web_chat_visitor_unavailable"

        assert (await owner.put(settings, json={"enabled": False, "expected_version": 1})).status_code == 200
        assert (await a.get(base + "/requests")).status_code == 404
        assert (await a.get(request_path)).status_code == 404
        republished = (await owner.put(settings, json={"enabled": True, "expected_version": 2})).json()
        new_base = base.rsplit("/", 1)[0] + "/" + republished["publication_id"]
        assert (await a.post(new_base + "/session")).status_code == 204
        assert (await a.get(new_base + "/requests")).json()["items"] == []
        assert (await a.get(new_base + f"/messages?request_id={first}")).status_code == 404
