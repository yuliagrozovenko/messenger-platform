"""Protected MAX onboarding to queue, receipt and customer webhook on PostgreSQL.

Every provider operation uses an exact httpx.MockTransport. These tests prove
the local integration, and do not authorize or claim live MAX compatibility.
"""
import json
from uuid import UUID

import httpx
from sqlalchemy import func, select

from messenger_connector_max.text_transport import MaxBotTextTransport
from messenger_platform_api import max_ingress_models as mi, models as m
from messenger_platform_api import conversation_models as conv
from messenger_platform_api.db import tenant_session
from messenger_platform_api.main import create_app
from messenger_platform_api.max_raw_ingress import SECRET_HEADER, decrypt_receipt_raw, issue_webhook_route
from messenger_platform_api.security import sign_webhook
from messenger_platform_jobs.worker import Worker
from test_max_connections import (
    db_case as _database_fixture, identity_case as _identity_fixture, max_case as _max_fixture,
    path, start, verify,
)

db_case = _database_fixture
identity_case = _identity_fixture
max_case = _max_fixture
USER = "9007199254740993"
OBSERVED_CHAT = "-9007199254740995"
TEXT = "Synthetic protected MAX vertical"


def send_body(case, *, destination=None):
    return {"account_id": str(case.account_id), "destination": destination or {"kind": "user", "id": USER},
        "content": {"type": "text", "text": TEXT}}


def provider_receipt(request, bot_id):
    assert request.method == "POST" and request.url.path == "/messages"
    assert request.url.params["user_id"] == USER and "chat_id" not in request.url.params
    assert json.loads(request.content) == {"text": TEXT}
    return httpx.Response(200, json={"message": {
        "sender": {"user_id": bot_id, "is_bot": True}, "timestamp": 1791460000000,
        "recipient": {"chat_type": "dialog", "user_id": int(USER), "chat_id": int(OBSERVED_CHAT)},
        "body": {"mid": "synthetic-outgoing-mid", "seq": 1, "text": TEXT}}})


async def test_max_protected_identity_send_incoming_and_signed_customer_delivery(max_case):
    case, client = max_case, max_case.client
    tenant = case.tenants[-1]
    case.app.state.max_connection_service.verified_hook = issue_webhook_route
    webhook = await client.post("/v1/webhook-endpoints", json={"account_id": str(case.account_id),
        "url": "http://127.0.0.1:19151/synthetic-max-vertical"})
    assert webhook.status_code == 201
    customer_secret = webhook.json()["secret"]
    attempt = await start(case)
    verified = await verify(case, attempt)
    assert verified.status_code == 200
    connection = verified.json()
    assert connection["synthetic"] and connection["test_only"]
    assert len(case.probe.calls) == 1
    route = connection["webhook_route"]
    assert (await client.get(path(case, "/connection"))).json()["connection_id"] == connection["connection_id"]
    # Mock readiness must not advertise a verified production capability.
    capabilities = await client.get(f"/v1/accounts/{case.account_id}/capabilities")
    assert capabilities.status_code == 200 and capabilities.json()["availability"] == "prototype"
    assert capabilities.json()["features"]["send_text"]["support"] == "unverified"
    assert capabilities.json()["synthetic"] and capabilities.json()["test_only"]

    accepted = await client.post("/v1/messages", headers={"Idempotency-Key": "max-vertical-once"},
        json=send_body(case))
    assert accepted.status_code == 202
    message_id = UUID(accepted.json()["message_id"])
    replay = await client.post("/v1/messages", headers={"Idempotency-Key": "max-vertical-once"},
        json=send_body(case))
    assert replay.status_code == 202 and replay.json()["message_id"] == str(message_id)
    sends, customer_events = [], []

    async def send(request):
        sends.append(request.url.path)
        async with tenant_session(case.base.engine, tenant) as session:
            # The public admission snapshot is what the dispatcher actually uses.
            job = (await session.execute(select(m.outbox))).mappings().one()
            assert str(job["connection_id"]) == connection["connection_id"]
            assert job["generation"] == connection["generation"] and job["dispatch_phase"] == "started"
            await session.execute(select(m.accounts).with_for_update(key_share=True, nowait=True))
        return provider_receipt(request, case.probe.bot_id)

    async def customer(request):
        assert request.headers["X-MP-Signature"] == sign_webhook(customer_secret,
            int(request.headers["X-MP-Timestamp"]), request.content)
        event = json.loads(request.content)
        assert event["synthetic"] is True
        async with tenant_session(case.base.engine, tenant) as session:
            # Customer delivery follows the event/receipt transaction's commit.
            assert await session.scalar(select(m.events.c.id).where(m.events.c.id == UUID(event["event_id"])))
        customer_events.append(event)
        return httpx.Response(204)

    worker = Worker(case.base.engine, case.settings,
        max_adapter=MaxBotTextTransport(transport=httpx.MockTransport(send)),
        http_transport=httpx.MockTransport(customer))
    assert await worker.process_one(tenant) and not await worker.process_one(tenant)
    outgoing = await client.get(f"/v1/messages/{message_id}")
    assert outgoing.status_code == 200
    assert outgoing.json()["status"] == "provider_accepted"
    assert outgoing.json()["destination"] == {"kind": "user", "id": USER}
    assert outgoing.json()["observed_provider_chat_id"] == OBSERVED_CHAT and sends == ["/messages"]
    # Restarting with the ordinary disabled factory preserves stored provenance
    # and replay, without enabling a new MAX admission or physical dispatch.
    default_app = create_app(case.settings, case.base.engine, case.engine)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=default_app), base_url=str(client.base_url),
            cookies=client.cookies, headers=dict(client.headers)) as restarted:
        listed = await restarted.get("/v1/accounts")
        assert listed.status_code == 200 and listed.json()["items"][0]["synthetic"] is True
        persisted_capabilities = await restarted.get(f"/v1/accounts/{case.account_id}/capabilities")
        assert persisted_capabilities.json()["synthetic"] and persisted_capabilities.json()["test_only"]
        replay_after_restart = await restarted.post("/v1/messages", headers={"Idempotency-Key": "max-vertical-once"},
            json=send_body(case))
        assert replay_after_restart.status_code == 202 and replay_after_restart.json()["message_id"] == str(message_id)
        disabled = await restarted.post("/v1/messages", headers={"Idempotency-Key": "new-after-restart"},
            json=send_body(case))
        assert disabled.status_code == 409 and disabled.json()["error"]["code"] == "capability_not_supported"

    incoming = {"update_type": "message_created", "timestamp": 1791460000125,
        "message": {"sender": {"user_id": int(USER), "is_bot": False},
            "recipient": {"chat_type": "dialog", "chat_id": int(OBSERVED_CHAT), "user_id": case.probe.bot_id},
            "timestamp": 1791460000000, "body": {"mid": "synthetic-incoming-mid", "seq": 9007199254740995,
                "text": "Synthetic incoming vertical"}}}
    raw = json.dumps(incoming, separators=(",", ":")).encode()
    provider_headers = {SECRET_HEADER: route["secret"], "Content-Type": "application/json"}
    for _ in range(2):
        ack = await client.post(route["path"], content=raw, headers=provider_headers)
        assert ack.status_code == 200 and ack.json() == {"success": True, "synthetic": True}
    malformed = await client.post(route["path"], content=b'{"broken":', headers=provider_headers)
    assert malformed.status_code == 200  # Authenticated raw bytes are durably quarantined.
    async with tenant_session(case.base.engine, tenant) as session:
        receipts = (await session.execute(select(mi.raw_receipts))).mappings().all()
        assert len(receipts) == 2 and {r["state"] for r in receipts} == {"processed", "quarantined"}
        processed = next(row for row in receipts if row["state"] == "processed")
        assert decrypt_receipt_raw(processed, case.settings.encryption_key) == raw
        assert await session.scalar(select(func.count()).select_from(m.messages)) == 2
        assert await session.scalar(select(func.count()).select_from(m.outbox)) == 1
        assert await session.scalar(select(func.count()).select_from(m.events)) == 2
        quota = (await session.execute(select(m.quotas))).mappings().one()
        assert quota["reserved"] == 0 and quota["committed"] == 1
        inbound = (await session.execute(select(m.messages).where(m.messages.c.direction == "inbound"))).mappings().one()
        assert inbound["destination_kind"] == "user" and inbound["destination_id"] == USER and inbound["chat_id"] is None
        assert inbound["observed_provider_chat_id"] == OBSERVED_CHAT
        assert str(inbound["conversation_id"]) == accepted.json()["conversation_id"]
        assert inbound["conversation_sequence"] == 2
        thread = (await session.execute(select(conv.conversations))).mappings().one()
        contact = (await session.execute(select(conv.contacts))).mappings().one()
        assert thread["destination_kind"] == "user" and thread["destination_id"] == USER
        assert thread["next_sequence"] == thread["last_live_sequence"] == 2
        assert contact["identity_evidence"] == "authenticated_incoming" and contact["provider_user_id"] == USER
    assert await worker.deliver_one(tenant) and await worker.deliver_one(tenant)
    assert not await worker.deliver_one(tenant)
    assert len(customer_events) == 2
    assert {event["event_type"] for event in customer_events} == {"message.status_changed", "message.received"}
    status_event = next(event for event in customer_events if event["event_type"] == "message.status_changed")
    assert status_event["payload"]["status"] == "provider_accepted"
    async with tenant_session(case.base.engine, tenant) as session:
        assert (await session.execute(select(m.deliveries.c.state))).scalars().all() == ["delivered", "delivered"]


async def test_max_actual_reconnect_during_http_fences_old_result_and_retains_reserve(max_case):
    case = max_case
    original = (await verify(case, await start(case))).json()
    accepted = await case.client.post("/v1/messages", headers={"Idempotency-Key": "reconnect-during-send"},
        json=send_body(case))
    assert accepted.status_code == 202
    tenant, calls, new_attempt = case.tenants[-1], [], []

    async def rotate(request):
        calls.append(request.url.path)
        new_attempt.append(await start(case))
        return provider_receipt(request, case.probe.bot_id)

    worker = Worker(case.base.engine, case.settings,
        max_adapter=MaxBotTextTransport(transport=httpx.MockTransport(rotate)))
    assert await worker.process_one(tenant)
    replacement = await verify(case, new_attempt[0])
    assert replacement.status_code == 200 and replacement.json()["generation"] > original["generation"]
    message = (await case.client.get("/v1/messages/" + accepted.json()["message_id"])).json()
    assert message["status"] == "outcome_unknown" and message["provider_message_id"] is None
    replay = await case.client.post("/v1/messages", headers={"Idempotency-Key": "reconnect-during-send"},
        json=send_body(case))
    assert replay.status_code == 202 and replay.json()["message_id"] == accepted.json()["message_id"]
    assert not await worker.process_one(tenant) and calls == ["/messages"]
    async with tenant_session(case.base.engine, tenant) as session:
        assert await session.scalar(select(m.usage.c.state)) == "reserved"
        evidence = await session.scalar(select(m.attempts.c.result_evidence))
        assert evidence["provider_message_id"] == "synthetic-outgoing-mid"
        assert evidence["applied"] is False and evidence["fence_error"] == "stale_dispatch_result"
