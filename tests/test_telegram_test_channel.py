"""Exercise the Telegram text contract and the durable synthetic Inbox path."""
from dataclasses import replace
from uuid import UUID

import httpx
import pytest
from sqlalchemy import func, select

from messenger_contracts.telegram import MAX_TELEGRAM_ID, TelegramContractError, accepted_message_id, read_update, send_message_body
from messenger_platform_api import conversation_models as cm, models as m
from messenger_platform_api.connector_ingress import create_connector_app
from messenger_platform_api.db import tenant_session
from messenger_platform_api.main import create_app
from messenger_platform_api.provider_inbox import issue_connector_credential
from messenger_platform_api.security import utcnow
from messenger_platform_jobs.worker import Worker
from test_identity import ORIGIN, identity_case as _identity_case
from test_postgres import db_case as _db_case

identity_case = _identity_case
db_case = _db_case

CHAT_ID = MAX_TELEGRAM_ID
ROUTE = "/internal/v1/telegram-test/updates"


def incoming():
    return {"update_id": 0, "message": {"message_id": 7, "date": int(utcnow().timestamp()),
        "chat": {"type": "private", "id": CHAT_ID}, "from": {"is_bot": False, "id": CHAT_ID},
        "text": "Synthetic delivery question <plain text>"}}


def test_telegram_contract_preserves_numeric_ids_and_plain_text():
    update = incoming()
    parsed = read_update(update)
    sent = send_message_body(str(parsed.chat_id), parsed.text)
    assert parsed.update_id == 0 and parsed.message_id == 7
    assert sent == {"chat_id": CHAT_ID, "text": update["message"]["text"],
                    "link_preview_options": {"is_disabled": True}}
    result = {"message_id": 8, "chat": {"type": "private", "id": CHAT_ID}, "text": parsed.text}
    assert accepted_message_id({"ok": True, "result": result}, sent) == 8
    for chat_id in (str(CHAT_ID), CHAT_ID - 1, True):
        with pytest.raises(TelegramContractError):
            accepted_message_id({"ok": True, "result": {**result, "chat": {"type": "private", "id": chat_id}}}, sent)
    for chat_id in ("01", "0", str(CHAT_ID + 1), "١", "-1", "1\n"):
        with pytest.raises(TelegramContractError):
            send_message_body(chat_id, parsed.text)
    for sender in ({"is_bot": True, "id": CHAT_ID}, {"is_bot": False, "id": CHAT_ID - 1}):
        with pytest.raises(TelegramContractError):
            read_update({**update, "message": {**update["message"], "from": sender}})
    with pytest.raises(TelegramContractError):
        read_update({"update_id": 0, "edited_message": update["message"]})


async def test_telegram_round_trip_is_private_deduplicated_and_generation_fenced(identity_case):
    case = identity_case
    await case.login(case.client, await case.register(case.client))
    await case.mfa(case.client)
    tenant = UUID(await case.workspace(case.client))
    body = {"name": "Synthetic Telegram", "connector_type": "telegram_bot_api"}
    assert (await case.client.post("/v1/accounts", json=body)).status_code == 409
    assert "telegram_test_available" not in (await case.client.get("/v1/accounts")).json()
    simulator = UUID(await case.account(case.client))

    settings = replace(case.settings, telegram_test_enabled=True)
    public = create_app(settings, case.base.engine, case.engine)
    internal = create_connector_app(settings, case.base.engine)
    async with (
        httpx.AsyncClient(transport=httpx.ASGITransport(app=public), base_url=ORIGIN,
                          headers=case.client.headers, cookies=case.client.cookies) as owner,
        httpx.AsyncClient(transport=httpx.ASGITransport(app=internal), base_url="http://connector") as connector,
    ):
        assert (await owner.get("/v1/accounts")).json()["telegram_test_available"]
        created = await owner.post("/v1/accounts", json=body)
        assert created.status_code == 201
        account = UUID(created.json()["id"])
        prefix = f"/v1/accounts/{account}"
        started = await owner.post(prefix + "/start")
        assert started.status_code == 200 and started.json()["synthetic"]
        capabilities = (await owner.get(prefix + "/capabilities")).json()
        assert capabilities["availability"] == "simulator_only" and capabilities["synthetic"]
        assert capabilities["features"]["receive_text"]["support"] == "supported"
        assert capabilities["features"]["delivery_status"]["support"] == "unsupported"

        async def credential(account_id, generation):
            grant = await issue_connector_credential(case.base.engine, settings, tenant_id=tenant,
                account_id=account_id, generation=generation)
            return {"Authorization": "Connector " + grant["token"]}

        headers = await credential(account, started.json()["generation"])
        update = incoming()
        assert (await owner.post(ROUTE, json=update, headers=headers)).status_code == 404
        assert (await connector.post(ROUTE, json=update)).status_code == 401
        async with tenant_session(case.base.engine, tenant) as session:
            simulator_generation = await session.scalar(select(m.accounts.c.generation).where(m.accounts.c.id == simulator))
        assert (await connector.post(ROUTE, json=update, headers=await credential(simulator, simulator_generation))).status_code == 401
        group = {**update, "message": {**update["message"], "chat": {"type": "group", "id": -1}}}
        assert (await connector.post(ROUTE, json=group, headers=headers)).status_code == 422
        generic = {"kind": "incoming_text", "provider_event_id": "generic", "provider_message_id": "7",
            "provider_chat_id": str(CHAT_ID), "occurred_at": utcnow().isoformat(), "text": "Synthetic text"}
        assert (await connector.post("/internal/v1/provider-events", headers=headers, json=generic)).status_code == 401
        first = await connector.post(ROUTE, json=update, headers=headers)
        assert first.status_code == 202 and first.json()["state"] == "processed"
        repeat = await connector.post(ROUTE, json=update, headers=headers)
        assert repeat.json() == {**first.json(), "duplicate": True}
        changed = {**update, "message": {**update["message"], "text": "Synthetic conflict"}}
        assert (await connector.post(ROUTE, json=changed, headers=headers)).status_code == 409

        rows = (await owner.get(f"/v1/conversations?account_id={account}&queue=all")).json()["items"]
        assert len(rows) == 1
        thread = rows[0]
        assert thread["destination"]["id"] == str(CHAT_ID)
        assert thread["synthetic"] and thread["attention"]["needs_reply"]
        assert thread["last_message"]["message_id"] == first.json()["message_id"]
        detail_route = f"/v1/conversations/{thread['id']}"
        assert "reply" in (await owner.get(detail_route)).json()["allowed_actions"]
        route = f"/v1/conversations/{thread['id']}/messages"
        reply = {"text": "Synthetic operator answer", "expected_control_version": thread["control_version"]}
        unknown = await owner.post("/v1/messages", headers={"Idempotency-Key": "telegram-unknown-chat"},
            json={"account_id": str(account), "destination": {"chat_id": "123"},
                  "content": {"type": "text", "text": reply["text"]}})
        assert unknown.status_code == 409 and unknown.json()["error"]["code"] == "telegram_chat_unavailable"

        reply_headers = {"Idempotency-Key": "telegram-reply"}
        accepted = await owner.post(route, json=reply, headers=reply_headers)
        assert accepted.status_code == 202
        assert (await owner.post(route, json=reply, headers=reply_headers)).json() == accepted.json()
        worker = Worker(case.base.engine, settings)
        assert await worker.process_one(tenant)
        assert not await worker.process_one(tenant)
        message_id = UUID(accepted.json()["message_id"])
        async with tenant_session(case.base.engine, tenant) as session:
            message = (await session.execute(select(m.messages).where(m.messages.c.id == message_id))).mappings().one()
            assert message["status"] == "provider_accepted" and message["synthetic"]
            assert message["observed_provider_chat_id"] == str(CHAT_ID)
            assert message["provider_message_id"] == "telegram-test:2"
            assert await session.scalar(select(m.usage.c.state).where(m.usage.c.message_id == message_id)) == "committed"
            assert await session.scalar(select(func.count()).select_from(cm.conversations).where(
                cm.conversations.c.account_id == account)) == 1

        next_reply = await owner.post(route, json=reply, headers={"Idempotency-Key": "telegram-stale"})
        assert next_reply.status_code == 202
        restarted = await owner.post(prefix + "/restart")
        assert restarted.status_code == 200
        assert (await connector.post(ROUTE, json=update, headers=headers)).status_code == 409
        fresh = await credential(account, restarted.json()["generation"])
        duplicate = await connector.post(ROUTE, json=update, headers=fresh)
        assert duplicate.json()["state"] == "duplicate_message" and duplicate.json()["message_id"] == first.json()["message_id"]
        assert await worker.process_one(tenant)
        stale_id = UUID(next_reply.json()["message_id"])
        async with tenant_session(case.base.engine, tenant) as session:
            stale = (await session.execute(select(m.messages).where(m.messages.c.id == stale_id))).mappings().one()
            assert stale["status"] == "failed" and stale["error_code"] == "stale_generation"
            assert await session.scalar(select(m.usage.c.state).where(m.usage.c.message_id == stale_id)) == "released"

        stopped = await owner.post(prefix + "/stop")
        assert stopped.status_code == 200 and stopped.json()["status"] == "disconnected"
        assert "reply" not in (await owner.get(detail_route)).json()["allowed_actions"]
        assert (await connector.post(ROUTE, json=update, headers=fresh)).status_code == 409
        unavailable = await owner.post(route, json=reply, headers={"Idempotency-Key": "telegram-stopped"})
        assert unavailable.status_code == 409 and unavailable.json()["error"]["code"] == "account_not_ready"
