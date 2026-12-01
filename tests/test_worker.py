import hashlib
import hmac
import json
import threading
from dataclasses import replace
from datetime import timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from uuid import UUID, uuid4

import pytest
from sqlalchemy import select, update, insert

from messenger_platform_api import models as m
from messenger_platform_api.db import tenant_session
from messenger_platform_api.security import utcnow, validate_webhook_url
from messenger_platform_jobs.worker import Worker
from test_postgres import db_case as _database_fixture, allocate_fixture_account

db_case = _database_fixture


async def test_expiry_and_revoked_authorization_release_reservations(db_case):
    case = db_case
    await case.client.post("/v1/messages", headers=case.headers(idem="expired"), json=case.body())
    async with tenant_session(case.engine, UUID(case.a["tenant_id"])) as session:
        await session.execute(update(m.messages).values(expires_at=utcnow() - timedelta(seconds=1)))
        await session.execute(update(m.accounts).values(status="disconnected"))
    worker = Worker(case.engine, case.settings)
    assert await worker.process_one(UUID(case.a["tenant_id"]))
    async with tenant_session(case.engine, UUID(case.a["tenant_id"])) as session:
        assert await session.scalar(select(m.messages.c.status)) == "expired"
        assert await session.scalar(select(m.usage.c.state)) == "released"
        await session.execute(update(m.accounts).values(status="connected"))
    await case.client.post("/v1/messages", headers=case.headers(idem="revoked"), json=case.body())
    await case.client.delete("/v1/api-keys/current", headers=case.headers())
    assert await worker.process_one(UUID(case.a["tenant_id"]))
    async with tenant_session(case.engine, UUID(case.a["tenant_id"])) as session:
        row = (await session.execute(select(m.messages).where(m.messages.c.idempotency_key == "revoked"))).mappings().one()
        assert row["status"] == "failed" and row["error_code"] == "authorization_revoked"
        assert await session.scalar(select(m.quotas.c.reserved)) == 0


async def test_crash_after_durable_claim_becomes_unknown_without_resend(db_case):
    case = db_case
    response = await case.client.post("/v1/messages", headers=case.headers(), json=case.body())
    worker = Worker(case.engine, case.settings)
    claimed = await worker.claim_one(UUID(case.a["tenant_id"]))
    assert claimed and not claimed["completed"]
    async with tenant_session(case.engine, UUID(case.a["tenant_id"])) as session:
        await session.execute(update(m.outbox).values(claim_expires_at=utcnow() - timedelta(seconds=1)))
    assert await worker.process_one(UUID(case.a["tenant_id"]))
    assert not await worker.process_one(UUID(case.a["tenant_id"]))
    result = await case.client.get("/v1/messages/" + response.json()["message_id"], headers=case.headers())
    assert result.json()["status"] == "outcome_unknown"
    async with tenant_session(case.engine, UUID(case.a["tenant_id"])) as session:
        assert await session.scalar(select(m.usage.c.state)) == "reserved"
        assert await session.scalar(select(m.outbox.c.state)) == "quarantined"
        assert await session.scalar(select(m.attempts.c.status)) == "outcome_unknown"
        # Late queued/failed results do not undo unknown or add another event/charge.
        assert not await worker.finish(session, claimed["message"], "failed")


async def test_fencing_generation_checked_before_simulator_action(db_case):
    case = db_case
    await case.client.post("/v1/messages", headers=case.headers(), json=case.body())

    class GenerationChanges(Worker):
        async def claim_one(self, tenant):
            claimed = await super().claim_one(tenant)
            async with tenant_session(self.engine, tenant) as session:
                await session.execute(update(m.accounts).values(generation=m.accounts.c.generation + 1))
            return claimed

    assert await GenerationChanges(case.engine, case.settings).process_one(UUID(case.a["tenant_id"]))
    async with tenant_session(case.engine, UUID(case.a["tenant_id"])) as session:
        assert await session.scalar(select(m.messages.c.error_code)) == "stale_generation"
        assert await session.scalar(select(m.usage.c.state)) == "released"


async def test_disconnected_or_busy_account_does_not_block_healthy_account(db_case):
    case = db_case
    tenant, slow_account, healthy_account = UUID(case.a["tenant_id"]), UUID(case.a["account_id"]), uuid4()
    async with tenant_session(case.engine, tenant) as session:
        await session.execute(insert(m.accounts).values(id=healthy_account, tenant_id=tenant,
            name="Synthetic healthy account", connector_type="simulator", status="connected"))
        await allocate_fixture_account(session, tenant, healthy_account)
        await session.execute(update(m.api_keys).values(account_ids=[slow_account, healthy_account]))
    await case.client.post("/v1/messages", headers=case.headers(idem="slow"), json=case.body())
    await case.client.post("/v1/messages", headers=case.headers(idem="healthy"), json=case.body(account_id=str(healthy_account)))
    async with tenant_session(case.engine, tenant) as session:
        await session.execute(update(m.accounts).where(m.accounts.c.id == slow_account).values(status="disconnected"))
    worker = Worker(case.engine, case.settings)
    assert await worker.process_one(tenant)
    async with tenant_session(case.engine, tenant) as session:
        assert await session.scalar(select(m.messages.c.status).where(m.messages.c.account_id == healthy_account)) == "provider_accepted"
        assert await session.scalar(select(m.messages.c.status).where(m.messages.c.account_id == slow_account)) == "queued"
        await session.execute(update(m.accounts).where(m.accounts.c.id == slow_account).values(status="connected"))
    assert await worker.claim_one(tenant)
    await case.client.post("/v1/messages", headers=case.headers(idem="healthy2"), json=case.body(account_id=str(healthy_account)))
    assert await worker.process_one(tenant)


@pytest.fixture
def webhook_sink():
    requests, statuses = [], [500, 204]

    class Sink(BaseHTTPRequestHandler):
        def do_POST(self):
            raw = self.rfile.read(int(self.headers["Content-Length"]))
            requests.append((dict(self.headers), raw))
            self.send_response(statuses.pop(0) if statuses else 204)
            self.end_headers()

        def log_message(self, *_):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Sink)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield server, requests, statuses
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)


async def test_real_http_signed_webhook_retry_and_no_extra_usage(db_case, webhook_sink):
    case = db_case
    server, requests, statuses = webhook_sink
    endpoint = await case.client.post("/v1/webhook-endpoints", headers=case.headers(), json={
        "account_id": case.a["account_id"], "url": f"http://127.0.0.1:{server.server_port}/sink"})
    assert endpoint.status_code == 201
    secret = endpoint.json()["secret"]
    await case.client.post("/v1/messages", headers=case.headers(), json=case.body())
    tenant = UUID(case.a["tenant_id"])
    worker = Worker(case.engine, case.settings)
    assert await worker.process_one(tenant)
    assert await worker.deliver_one(tenant)
    async with tenant_session(case.engine, tenant) as session:
        assert await session.scalar(select(m.deliveries.c.state)) == "pending"
        await session.execute(update(m.deliveries).values(next_attempt_at=utcnow() - timedelta(seconds=1)))
    assert await worker.deliver_one(tenant)
    assert not await worker.deliver_one(tenant)
    assert len(requests) == 2
    for headers, raw in requests:
        signed = b"v1." + headers["X-MP-Timestamp"].encode() + b"." + raw
        expected = "v1=" + hmac.new(secret.encode(), signed, hashlib.sha256).hexdigest()
        assert hmac.compare_digest(expected, headers["X-MP-Signature"])
        assert json.loads(raw)["synthetic"] is True
    assert requests[0][1] == requests[1][1]
    assert requests[0][0]["X-MP-Delivery-ID"] == requests[1][0]["X-MP-Delivery-ID"]
    async with tenant_session(case.engine, tenant) as session:
        assert await session.scalar(select(m.deliveries.c.state)) == "delivered"
        assert await session.scalar(select(m.deliveries.c.attempts)) == 2
        assert await session.scalar(select(m.quotas.c.committed)) == 1
        assert "secret" not in str((await session.execute(select(m.events.c.body))).scalar_one())


def test_webhook_transport_is_closed_by_default():
    from messenger_platform_api.config import Settings
    settings = Settings("postgresql+asyncpg://unused")
    with pytest.raises(ValueError):
        validate_webhook_url("http://127.0.0.1:9000/sink", settings)
    development = replace(settings, environment="development", allow_loopback_webhooks=True)
    assert validate_webhook_url("http://127.0.0.1:9000/sink", development)
    for url in ("http://localhost:9000", "http://169.254.169.254:9000", "http://10.0.0.1:9000",
                "https://example.com/sink", "http://user:secret@127.0.0.1:9000", "http://[::ffff:127.0.0.1]:9000"):
        with pytest.raises(ValueError):
            validate_webhook_url(url, development)


def test_retry_after_is_bounded_and_ascii_only():
    from messenger_platform_jobs.worker import retry_after_seconds
    assert retry_after_seconds("20") == 20
    assert retry_after_seconds("999999") == 3600
    for invalid in (None, "9" * 5000, "²", "１２", "-1", "1.5", "unexpected"):
        assert retry_after_seconds(invalid) is None


async def test_malformed_stored_command_fails_before_simulator(db_case):
    case = db_case
    await case.client.post("/v1/messages", headers=case.headers(), json=case.body())
    async with tenant_session(case.engine, UUID(case.a["tenant_id"])) as session:
        await session.execute(update(m.messages).values(text="x" * 4001))
    assert await Worker(case.engine, case.settings).process_one(UUID(case.a["tenant_id"]))
    async with tenant_session(case.engine, UUID(case.a["tenant_id"])) as session:
        assert await session.scalar(select(m.messages.c.error_code)) == "invalid_stored_command"
        assert await session.scalar(select(m.usage.c.state)) == "released"
