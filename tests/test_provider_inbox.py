import asyncio
from dataclasses import replace
from datetime import timedelta
from uuid import UUID, uuid4

import httpx
import pytest
from sqlalchemy import event as sqlalchemy_event, func, insert, select, update
from sqlalchemy.exc import DBAPIError, OperationalError

from messenger_platform_api import models as m
from messenger_platform_api.connector_ingress import create_connector_app
from messenger_platform_api.db import tenant_session
from messenger_platform_api.inbox_models import connector_credentials, provider_inbox, delivery_evidence
from messenger_platform_api.provider_inbox import IncomingText, IngressError, issue_connector_credential
from messenger_platform_api.security import utcnow
from messenger_platform_jobs.worker import Worker
from test_postgres import db_case as _database_fixture

db_case = _database_fixture


async def grant_for(case, demo=None, generation=1):
    demo = demo or case.a
    return await issue_connector_credential(case.engine, case.settings, tenant_id=UUID(demo["tenant_id"]),
        account_id=UUID(demo["account_id"]), generation=generation)


def incoming(**overrides):
    return IncomingText(provider_event_id="same-event", provider_message_id="same-message",
        provider_chat_id="same-provider-chat-id", occurred_at=utcnow(), text="Synthetic incoming", **overrides).model_dump(mode="json")


def headers(grant):
    return {"Authorization": "Connector " + grant["token"]}


def status_body(accepted, *, event_id, status, provider_id="outbound-provider-id", proof_kind="simulator_fixture"):
    return {"kind": "message_status", "provider_event_id": event_id, "provider_message_id": provider_id,
        "provider_chat_id": "same-provider-chat-id", "occurred_at": utcnow().isoformat(),
        "command_id": accepted["operation_id"], "status": status,
        "evidence": {"kind": proof_kind, "provider_status": status, "reference": "synthetic-proof-reference"}}


async def test_concurrent_incoming_is_durable_and_deduplicated(db_case):
    case = db_case
    grant, body = await grant_for(case), incoming()
    app = create_connector_app(case.settings, case.engine)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://internal.local") as client:
        results = await asyncio.gather(*(client.post("/internal/v1/provider-events", headers=headers(grant), json=body) for _ in range(6)))
        assert {r.status_code for r in results} == {202}
        assert len({r.json()["receipt_id"] for r in results}) == 1
        assert sum(not r.json()["duplicate"] for r in results) == 1
        conflict = await client.post("/internal/v1/provider-events", headers=headers(grant), json={**body, "text": "different"})
        assert conflict.status_code == 409
        assert conflict.json()["error"]["code"] == "provider_event_conflict"
    public_result = await case.client.get("/v1/messages/" + results[0].json()["message_id"], headers=case.headers())
    assert public_result.status_code == 200
    assert public_result.json()["direction"] == "inbound"
    assert public_result.json()["operation_id"] is None and public_result.json()["expires_at"] is None
    async with tenant_session(case.engine, UUID(case.a["tenant_id"])) as session:
        for table in (m.messages, provider_inbox, m.events):
            assert await session.scalar(select(func.count()).select_from(table)) == 1
        for table in (m.usage, m.outbox):
            assert await session.scalar(select(func.count()).select_from(table)) == 0
        message = (await session.execute(select(m.messages))).mappings().one()
        assert message["direction"] == "inbound" and message["status"] == "received"
        assert message["operation_id"] is None and message["expires_at"] is None
        assert await session.scalar(select(m.quotas.c.committed)) == 0


async def test_two_tenants_same_incoming_ids_and_internal_auth_boundary(db_case):
    case = db_case
    grants = [await grant_for(case, demo) for demo in (case.a, case.b)]
    body = incoming()
    app = create_connector_app(case.settings, case.engine)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://internal.local") as client:
        results = [await client.post("/internal/v1/provider-events", headers=headers(grant), json=body) for grant in grants]
        assert all(r.status_code == 202 for r in results)
        assert results[0].json()["message_id"] != results[1].json()["message_id"]
        assert (await client.post("/internal/v1/provider-events", headers=case.headers(), json=body)).status_code == 401
        injected = {**body, "tenant_id": case.b["tenant_id"], "account_id": case.b["account_id"]}
        assert (await client.post("/internal/v1/provider-events", headers=headers(grants[0]), json=injected)).status_code == 422
    assert (await case.client.get("/v1/accounts", headers={"Authorization": "Bearer " + grants[0]["token"]})).status_code == 401
    assert (await case.client.get("/v1/accounts", headers=headers(grants[0]))).status_code == 401
    assert (await case.client.post("/internal/v1/provider-events", headers=headers(grants[0]), json=body)).status_code == 404
    assert (await case.client.get("/v1/messages/" + results[1].json()["message_id"], headers=case.headers())).status_code == 404
    for demo, grant in zip((case.a, case.b), grants, strict=True):
        async with tenant_session(case.engine, UUID(demo["tenant_id"])) as session:
            assert (await session.execute(select(provider_inbox.c.account_id))).scalars().all() == [UUID(demo["account_id"])]
            credential = (await session.execute(select(connector_credentials))).mappings().one()
            assert credential["verifier"] != grant["token"] and len(credential["verifier"]) == 64
            assert str(credential["grant_proof"]) == grant["grant_proof"]


async def test_generation_fencing_and_cross_generation_message_dedup(db_case):
    case = db_case
    grant, body = await grant_for(case), incoming()
    tenant = UUID(case.a["tenant_id"])
    app = create_connector_app(case.settings, case.engine)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://internal.local") as client:
        first = await client.post("/internal/v1/provider-events", headers=headers(grant), json=body)
        async with tenant_session(case.engine, tenant) as session:
            await session.execute(update(m.accounts).values(generation=2))
        stale = await client.post("/internal/v1/provider-events", headers=headers(grant), json=body)
        assert stale.status_code == 409 and stale.json()["error"]["code"] == "stale_generation"
        renewed = await grant_for(case, generation=2)
        repeat = await client.post("/internal/v1/provider-events", headers=headers(renewed), json=body)
        assert repeat.status_code == 202 and repeat.json()["state"] == "duplicate_message"
        assert repeat.json()["message_id"] == first.json()["message_id"]
        async with tenant_session(case.engine, tenant) as session:
            assert await session.scalar(select(func.count()).select_from(provider_inbox)) == 2
            assert await session.scalar(select(func.count()).select_from(m.messages)) == 1
            assert await session.scalar(select(func.count()).select_from(m.events)) == 1
            await session.execute(update(connector_credentials).values(revoked_at=utcnow()))
        assert (await client.post("/internal/v1/provider-events", headers=headers(renewed), json=body)).status_code == 401


async def test_history_import_emits_no_live_event_webhook_or_usage(db_case):
    case = db_case
    grant = await grant_for(case)
    endpoint = await case.client.post("/v1/webhook-endpoints", headers=case.headers(),
        json={"account_id": case.a["account_id"], "url": "http://127.0.0.1:19000/unused"})
    assert endpoint.status_code == 201
    app = create_connector_app(case.settings, case.engine)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://internal.local") as client:
        result = await client.post("/internal/v1/provider-events", headers=headers(grant), json=incoming(source="history_import"))
        assert result.status_code == 202
    async with tenant_session(case.engine, UUID(case.a["tenant_id"])) as session:
        assert await session.scalar(select(m.messages.c.source)) == "history_import"
        assert await session.scalar(select(provider_inbox.c.state)) == "processed"
        for table in (m.events, m.deliveries, m.outbox, m.usage):
            assert await session.scalar(select(func.count()).select_from(table)) == 0


async def test_synthetic_status_evidence_is_monotonic_and_commits_usage_once(db_case):
    case = db_case
    accepted = (await case.client.post("/v1/messages", headers=case.headers(), json=case.body())).json()
    grant = await grant_for(case)
    app = create_connector_app(case.settings, case.engine)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://internal.local") as client:
        for sequence, status in enumerate(("read", "delivered", "provider_accepted", "failed", "read")):
            result = await client.post("/internal/v1/provider-events", headers=headers(grant),
                json=status_body(accepted, event_id=f"status-{sequence}", status=status))
            assert result.status_code == 202
        # Missing or wrong provenance never silently upgrades a status.
        no_proof = status_body(accepted, event_id="no-proof", status="read")
        del no_proof["evidence"]
        assert (await client.post("/internal/v1/provider-events", headers=headers(grant), json=no_proof)).status_code == 422
    async with tenant_session(case.engine, UUID(case.a["tenant_id"])) as session:
        assert await session.scalar(select(m.messages.c.status)) == "read"
        assert await session.scalar(select(m.quotas.c.committed)) == 1
        assert await session.scalar(select(m.quotas.c.reserved)) == 0
        assert await session.scalar(select(func.count()).select_from(delivery_evidence)) == 5
        assert await session.scalar(select(func.count()).select_from(delivery_evidence).where(delivery_evidence.c.applied)) == 1
        assert await session.scalar(select(func.count()).select_from(m.events)) == 1
        event_body = await session.scalar(select(m.events.c.body))
        assert event_body["synthetic"] is True
    assert not await Worker(case.engine, case.settings).process_one(UUID(case.a["tenant_id"]))


async def test_unknown_reconciles_only_with_scoped_evidence(db_case):
    case = db_case
    a = (await case.client.post("/v1/messages", headers=case.headers(), json=case.body())).json()
    b = (await case.client.post("/v1/messages", headers=case.headers(case.b), json=case.body(case.b))).json()
    worker, tenant = Worker(case.engine, case.settings), UUID(case.a["tenant_id"])
    await worker.claim_one(tenant)
    async with tenant_session(case.engine, tenant) as session:
        await session.execute(update(m.outbox).values(claim_expires_at=utcnow() - timedelta(seconds=1)))
    assert await worker.recover_one(tenant)
    grant = await grant_for(case)
    app = create_connector_app(case.settings, case.engine)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://internal.local") as client:
        foreign = await client.post("/internal/v1/provider-events", headers=headers(grant),
            json=status_body(b, event_id="foreign-operation", status="read"))
        assert foreign.json()["state"] == "quarantined"
        wrong_proof = await client.post("/internal/v1/provider-events", headers=headers(grant),
            json=status_body(a, event_id="wrong-proof", status="read", proof_kind="authenticated_provider_receipt"))
        assert wrong_proof.json()["error_code"] == "evidence_kind_not_supported"
        confirmed = await client.post("/internal/v1/provider-events", headers=headers(grant),
            json=status_body(a, event_id="valid-proof", status="delivered"))
        assert confirmed.json()["state"] == "processed"
    async with tenant_session(case.engine, tenant) as session:
        assert await session.scalar(select(m.messages.c.status)) == "delivered"
        assert await session.scalar(select(m.usage.c.state)) == "committed"
        assert await session.scalar(select(func.count()).select_from(m.attempts)) == 1
    async with tenant_session(case.engine, UUID(case.b["tenant_id"])) as session:
        assert await session.scalar(select(m.messages.c.status)) == "queued"


async def test_receipt_projection_transaction_rolls_back_before_ack(db_case):
    case = db_case
    grant, body = await grant_for(case), incoming()
    app = create_connector_app(case.settings, case.engine)

    def storage_failure(conn, cursor, statement, parameters, context, executemany):
        if statement.startswith("INSERT INTO event_log"):
            raise OperationalError("synthetic storage failure", None, RuntimeError("fixture"))

    sqlalchemy_event.listen(case.engine.sync_engine, "before_cursor_execute", storage_failure)
    try:
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://internal.local") as client:
            result = await client.post("/internal/v1/provider-events", headers=headers(grant), json=body)
            assert result.status_code == 503
    finally:
        sqlalchemy_event.remove(case.engine.sync_engine, "before_cursor_execute", storage_failure)
    async with tenant_session(case.engine, UUID(case.a["tenant_id"])) as session:
        for table in (provider_inbox, m.messages, m.events):
            assert await session.scalar(select(func.count()).select_from(table)) == 0


async def test_real_provider_ingress_disabled_and_composite_receipt_fk(db_case):
    case = db_case
    grant = await grant_for(case)
    with pytest.raises(IngressError) as captured:
        await issue_connector_credential(case.engine, replace(case.settings, environment="production"),
            tenant_id=UUID(case.a["tenant_id"]), account_id=UUID(case.a["account_id"]), generation=1)
    assert captured.value.code == "connector_ingress_disabled"
    with pytest.raises(DBAPIError):
        async with tenant_session(case.engine, UUID(case.a["tenant_id"])) as session:
            await session.execute(insert(provider_inbox).values(id=uuid4(), tenant_id=UUID(case.a["tenant_id"]),
                account_id=UUID(case.b["account_id"]), generation=1, connector_type="simulator", credential_id=UUID(grant["credential_id"]),
                provider_event_id="bad-cross-reference", event_kind="incoming_text", payload_hash="0" * 64, payload={}, state="received"))
    async with tenant_session(case.engine, UUID(case.a["tenant_id"])) as session:
        await session.execute(update(m.accounts).values(connector_type="max_bot_api"))
    with pytest.raises(IngressError) as real_disabled:
        await grant_for(case)
    assert real_disabled.value.code == "connector_ingress_disabled"


async def test_internal_body_limit_and_inactive_account_grant(db_case):
    case = db_case
    grant = await grant_for(case)
    app = create_connector_app(case.settings, case.engine)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://internal.local") as client:
        oversized = await client.post("/internal/v1/provider-events", headers={**headers(grant), "Content-Type": "application/json"},
            content=b" " * 65537)
        assert oversized.status_code == 413
        assert oversized.headers["X-Content-Type-Options"] == "nosniff"
        assert oversized.headers["Cache-Control"] == "no-store"
    for state in ("suspended", "deleting", "deleted"):
        async with tenant_session(case.engine, UUID(case.a["tenant_id"])) as session:
            await session.execute(update(m.accounts).values(status=state))
        with pytest.raises(IngressError) as blocked:
            await grant_for(case)
        assert blocked.value.code == "account_ingress_disabled"


async def test_revocation_while_waiting_for_account_lock_is_rechecked(db_case, monkeypatch):
    from messenger_platform_api import provider_inbox as service
    case = db_case
    grant = await grant_for(case)
    app = create_connector_app(case.settings, case.engine)
    authenticated = asyncio.Event()
    original = service.authenticate_connector

    async def observed_auth(*args, **kwargs):
        result = await original(*args, **kwargs)
        authenticated.set()
        return result

    monkeypatch.setattr(service, "authenticate_connector", observed_auth)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://internal.local") as client:
        async with tenant_session(case.engine, UUID(case.a["tenant_id"])) as blocker:
            await blocker.execute(select(m.accounts).with_for_update())
            request = asyncio.create_task(client.post("/internal/v1/provider-events", headers=headers(grant), json=incoming()))
            await asyncio.wait_for(authenticated.wait(), timeout=5)
            async with tenant_session(case.engine, UUID(case.a["tenant_id"])) as session:
                await session.execute(update(connector_credentials).values(revoked_at=utcnow()))
        result = await asyncio.wait_for(request, timeout=5)
        assert result.status_code == 401
    async with tenant_session(case.engine, UUID(case.a["tenant_id"])) as session:
        assert await session.scalar(select(func.count()).select_from(provider_inbox)) == 0
