"""Hosted visitor sessions and the normal Inbox send boundary on PostgreSQL."""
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
