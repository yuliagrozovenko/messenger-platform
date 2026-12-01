"""Real PostgreSQL; HTTPS is always injected synthetic transport, never public I/O."""
import asyncio
from dataclasses import replace
from datetime import timedelta
import hashlib
import hmac
import json
from uuid import UUID, uuid4

import httpx
import httpcore
import pytest
from sqlalchemy import func, insert, select, update
from sqlalchemy.exc import DBAPIError

from messenger_platform_api import models as m
from messenger_platform_api.connector_ingress import create_connector_app
from messenger_platform_api.db import tenant_session
from messenger_platform_api.main import create_app
from messenger_platform_api.security import utcnow
from messenger_platform_jobs.webhook_transport import SafeWebhookTransport, WebhookHTTPResult
from messenger_platform_jobs.worker import Worker
from test_postgres import db_case as _database_fixture
from test_provider_inbox import grant_for, incoming, headers as connector_headers
from test_webhook_management import create_delivery
from test_webhook_transport import certificate_pair, LocalTLSStream, PUBLIC

db_case = _database_fixture


@pytest.fixture
async def public_case(db_case):
    case = db_case
    settings, original = replace(case.settings, allow_public_webhooks=True), case.client
    case.settings = settings
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=create_app(settings, case.engine)), base_url="http://test.local") as client:
        case.client = client
        try:
            yield case
        finally:
            case.client = original


async def endpoint(case, demo=None):
    demo = demo or case.a
    response = await case.client.post("/v1/webhook-endpoints", headers=case.headers(demo),
        json={"account_id": demo["account_id"], "url": "https://receiver.example/hook"})
    assert response.status_code == 201
    assert response.json()["verification_state"] == "pending"
    return response.json()


class Receiver:
    def __init__(self, secret, *, valid=True):
        self.secret, self.valid, self.requests = secret, valid, []

    async def post(self, url, *, content, headers, verification=False):
        self.requests.append((url, json.loads(content), headers))
        if not verification:
            return WebhookHTTPResult(204)
        body = json.loads(content)
        assert set(body) == {"schema_version", "event_type", "synthetic", "endpoint_id", "verification_id", "challenge", "expires_at"}
        assert body["event_type"] == "webhook.verification" and body["synthetic"] is True
        signed = b"v1." + headers["X-MP-Timestamp"].encode() + b"." + content
        assert hmac.compare_digest(headers["X-MP-Signature"], "v1=" + hmac.new(self.secret.encode(), signed, hashlib.sha256).hexdigest())
        # Independent receiver implementation; no production proof helper used.
        message = "mp-webhook-verification-v1\n{}\n{}\n{}".format(body["endpoint_id"], body["verification_id"], body["challenge"])
        proof = "v1=" + hmac.new(self.secret.encode(), message.encode("ascii"), hashlib.sha256).hexdigest()
        return WebhookHTTPResult(204, verification_proof=proof if self.valid else None)


async def start(case, target, idem="verify"):
    return await case.client.post(f"/v1/webhook-endpoints/{target['id']}/verify", headers=case.headers(idem=idem))


async def test_default_off_and_dev_exemption_are_explicit(db_case):
    case = db_case
    target = await endpoint(case)
    result = await start(case, target)
    assert result.status_code == 503 and result.json()["error"]["code"] == "public_webhooks_disabled"
    # No database poll at all when public feature is disabled.
    assert not await Worker(None, case.settings).verify_one(uuid4())
    local = await case.client.post("/v1/webhook-endpoints", headers=case.headers(),
        json={"account_id": case.a["account_id"], "url": "http://127.0.0.1:19000/sink"})
    assert local.json()["verification_state"] == "development_exempt"
    assert (await start(case, local.json())).status_code == 409
    listing = (await case.client.get("/v1/webhook-endpoints", headers=case.headers())).json()["items"]
    assert all(row["verified_at"] is None for row in listing)


async def test_pending_gates_both_fanouts_and_verified_delivery_uses_safe_transport(public_case):
    case, tenant = public_case, UUID(public_case.a["tenant_id"])
    target = await endpoint(case)
    receiver = Receiver(target["secret"])
    worker = Worker(case.engine, case.settings, https_transport=receiver)
    assert (await case.client.post("/v1/messages", headers=case.headers(), json=case.body())).status_code == 202
    assert await worker.process_one(tenant)
    grant = await grant_for(case)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=create_connector_app(case.settings, case.engine)), base_url="http://internal.local") as client:
        assert (await client.post("/internal/v1/provider-events", headers=connector_headers(grant), json=incoming())).status_code == 202
    async with tenant_session(case.engine, tenant) as session:
        assert await session.scalar(select(func.count()).select_from(m.deliveries)) == 0
        assert await session.scalar(select(func.count()).select_from(m.events)) == 2
    jobs = await asyncio.gather(*(start(case, target) for _ in range(5)))
    assert {response.status_code for response in jobs} == {202}
    assert sum(not response.json()["duplicate"] for response in jobs) == 1
    assert (await start(case, target, idem="second-active")).status_code == 409
    assert await worker.verify_one(tenant)
    assert len(receiver.requests) == 1
    assert not await worker.verify_one(tenant)
    duplicate = await start(case, target)
    assert duplicate.status_code == 202 and duplicate.json()["duplicate"] and duplicate.json()["state"] == "succeeded"
    assert (await start(case, target, idem="verified-again")).status_code == 409
    async with tenant_session(case.engine, tenant) as session:
        row = (await session.execute(select(m.webhook_endpoints))).mappings().one()
        assert row["verification_state"] == "verified" and row["verified_at"] is not None
        assert await session.scalar(select(m.webhook_verifications.c.challenge_ciphertext)) is None
        assert await session.scalar(select(func.count()).select_from(m.deliveries)) == 0  # No history backfill.
    assert (await case.client.post("/v1/messages", headers=case.headers(idem="after-verify"), json=case.body())).status_code == 202
    assert await worker.process_one(tenant) and await worker.deliver_one(tenant)
    assert receiver.requests[-1][1]["event_type"] == "message.status_changed"
    async with tenant_session(case.engine, tenant) as session:
        assert await session.scalar(select(m.deliveries.c.state)) == "delivered"
        assert await session.scalar(select(m.quotas.c.committed)) == 2


async def test_generic_2xx_fails_and_workspace_rate_is_bounded(public_case):
    case, tenant = public_case, UUID(public_case.a["tenant_id"])
    target = await endpoint(case)
    receiver = Receiver(target["secret"], valid=False)
    worker = Worker(case.engine, case.settings, https_transport=receiver)
    for number in range(5):
        job = await start(case, target, idem=f"attempt-{number}")
        assert job.status_code == 202
        assert await worker.verify_one(tenant)
        result = await case.client.get(f"/v1/webhook-endpoints/{target['id']}/verifications/{job.json()['id']}", headers=case.headers())
        assert result.json()["state"] == "failed" and result.json()["last_error"] == "verification_proof_invalid"
        assert "challenge" not in json.dumps(result.json())
    assert (await start(case, target, idem="sixth")).status_code == 429
    async with tenant_session(case.engine, tenant) as session:
        assert await session.scalar(select(m.webhook_endpoints.c.verification_state)) == "pending"
        assert await session.scalar(select(func.count()).select_from(m.messages)) == 0


@pytest.mark.parametrize("mutation", ["rotate", "disable", "expire", "claim_expire"])
async def test_late_valid_proof_cannot_activate_superseded_or_expired_challenge(public_case, mutation):
    case, tenant = public_case, UUID(public_case.a["tenant_id"])
    target = await endpoint(case)
    assert (await start(case, target)).status_code == 202
    entered, release = asyncio.Event(), asyncio.Event()

    class PausedReceiver(Receiver):
        async def post(self, *args, **kwargs):
            result = await super().post(*args, **kwargs)
            entered.set()
            await release.wait()
            return result

    task = asyncio.create_task(Worker(case.engine, case.settings, https_transport=PausedReceiver(target["secret"])).verify_one(tenant))
    await asyncio.wait_for(entered.wait(), 5)
    try:
        if mutation == "rotate":
            result = await case.client.post(f"/v1/webhook-endpoints/{target['id']}/rotate-secret", headers=case.headers(), json={"overlap_seconds": 0})
            assert result.status_code == 200
        elif mutation == "disable":
            assert (await case.client.patch(f"/v1/webhook-endpoints/{target['id']}", headers=case.headers(), json={"enabled": False})).status_code == 200
        else:
            field = "expires_at" if mutation == "expire" else "claim_expires_at"
            async with tenant_session(case.engine, tenant) as session:
                await session.execute(update(m.webhook_verifications).values({field: utcnow() - timedelta(seconds=1)}))
    finally:
        release.set()
        await asyncio.wait_for(task, 5)
    async with tenant_session(case.engine, tenant) as session:
        assert await session.scalar(select(m.webhook_endpoints.c.verification_state)) == "pending"
        assert await session.scalar(select(m.webhook_verifications.c.state)) in ("cancelled", "expired")
        assert await session.scalar(select(m.webhook_verifications.c.challenge_ciphertext)) is None


async def test_verification_rls_scopes_and_composite_fk(public_case):
    case, tenant = public_case, UUID(public_case.a["tenant_id"])
    target = await endpoint(case)
    job = (await start(case, target)).json()
    path = f"/v1/webhook-endpoints/{target['id']}/verifications/{job['id']}"
    assert (await case.client.get(path, headers=case.headers(case.b))).status_code == 404
    assert (await case.client.post(f"/v1/webhook-endpoints/{target['id']}/verify", headers=case.headers(case.b))).status_code == 404
    async with tenant_session(case.engine, UUID(case.b["tenant_id"])) as session:
        assert (await session.execute(select(m.webhook_verifications))).all() == []
    with pytest.raises(DBAPIError):
        async with tenant_session(case.engine, tenant) as session:
            await session.execute(insert(m.webhook_verifications).values(id=uuid4(), tenant_id=tenant,
                account_id=UUID(case.b["account_id"]), endpoint_id=UUID(target["id"]), idempotency_key="foreign",
                generation=1, secret_version=1, state="failed", expires_at=utcnow()))


async def test_verification_list_is_bounded_scoped_and_secret_free(public_case):
    case, tenant = public_case, UUID(public_case.a["tenant_id"])
    target = await endpoint(case)
    first = (await start(case, target, idem="first")).json()
    assert await Worker(case.engine, case.settings, https_transport=Receiver(target["secret"], valid=False)).verify_one(tenant)
    second = (await start(case, target, idem="second")).json()
    path = f"/v1/webhook-endpoints/{target['id']}/verifications"
    result = await case.client.get(path, headers=case.headers())
    assert result.status_code == 200
    items = result.json()["items"]
    assert [item["id"] for item in items] == [second["id"], first["id"]]
    assert items[0]["state"] == "pending" and items[1]["state"] == "failed"
    expected = {"id", "endpoint_id", "state", "secret_version", "expires_at", "last_http_status", "last_error", "created_at", "finished_at"}
    assert all(set(item) == expected for item in items)
    assert target["secret"] not in result.text
    assert len((await case.client.get(path + "?limit=1", headers=case.headers())).json()["items"]) == 1
    assert (await case.client.get(path + "?limit=21", headers=case.headers())).status_code == 422
    assert (await case.client.get(path, headers=case.headers(case.b))).status_code == 404
    async with tenant_session(case.engine, tenant) as session:
        await session.execute(update(m.api_keys).values(account_ids=[]))
    assert (await case.client.get(path, headers=case.headers())).status_code == 404


async def test_unverified_endpoint_blocks_persisted_delivery_and_replay(public_case):
    case, tenant = public_case, UUID(public_case.a["tenant_id"])
    target = await endpoint(case)
    assert (await case.client.post("/v1/messages", headers=case.headers(), json=case.body())).status_code == 202
    receiver = Receiver(target["secret"])
    worker = Worker(case.engine, case.settings, https_transport=receiver)
    assert await worker.process_one(tenant)
    delivery_id = uuid4()
    async with tenant_session(case.engine, tenant) as session:
        event_id = await session.scalar(select(m.events.c.id))
        await session.execute(insert(m.deliveries).values(id=delivery_id, tenant_id=tenant,
            account_id=UUID(case.a["account_id"]), endpoint_id=UUID(target["id"]), event_id=event_id, state="pending"))
    assert (await case.client.patch(f"/v1/webhook-endpoints/{target['id']}", headers=case.headers(), json={"enabled": True})).status_code == 200
    assert await worker.deliver_one(tenant) and not receiver.requests
    replay = await case.client.post(f"/v1/webhook-deliveries/{delivery_id}/replay", headers=case.headers())
    assert replay.status_code == 409 and replay.json()["error"]["code"] == "endpoint_not_verified"
    async with tenant_session(case.engine, tenant) as session:
        row = (await session.execute(select(m.deliveries))).mappings().one()
        assert row["state"] == "dead_letter" and row["attempts"] == 0 and row["last_error"] == "endpoint_not_verified"


async def test_expired_challenge_and_lost_claim_never_retry_network(public_case):
    case, tenant = public_case, UUID(public_case.a["tenant_id"])
    target = await endpoint(case)
    receiver = Receiver(target["secret"])
    worker = Worker(case.engine, case.settings, https_transport=receiver)
    assert (await start(case, target)).status_code == 202
    async with tenant_session(case.engine, tenant) as session:
        await session.execute(update(m.webhook_verifications).values(expires_at=utcnow() - timedelta(seconds=1)))
    assert await worker.verify_one(tenant)
    assert (await start(case, target, idem="recover")).status_code == 202
    async with tenant_session(case.engine, tenant) as session:
        await session.execute(update(m.webhook_verifications).where(m.webhook_verifications.c.state == "pending").values(
            state="verifying", attempt_token=uuid4(), claim_expires_at=utcnow() - timedelta(seconds=1)))
    assert await worker.verify_one(tenant) and not receiver.requests
    async with tenant_session(case.engine, tenant) as session:
        rows = (await session.execute(select(m.webhook_verifications))).mappings().all()
        assert {row["last_error"] for row in rows} == {"verification_expired", "verification_worker_lost"}
        assert all(row["challenge_ciphertext"] is None for row in rows)


async def test_public_verification_through_actual_local_tls_and_safe_transport(public_case, tmp_path):
    case, tenant = public_case, UUID(public_case.a["tenant_id"])
    target = await endpoint(case)
    server_context, client_context = certificate_pair(tmp_path)
    receiver, calls, connections = Receiver(target["secret"]), [], []

    async def receive(reader, writer):
        task = asyncio.current_task()
        connections.append(task)
        try:
            raw_headers = await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), 3)
            lines = raw_headers.decode("ascii").split("\r\n")
            headers = dict(line.split(": ", 1) for line in lines[1:] if line)
            assert headers["Host"] == "receiver.example"
            assert not any(name.lower() == "cookie" for name in headers)
            raw = await reader.readexactly(int(headers["Content-Length"]))
            body = json.loads(raw)
            calls.append(body["event_type"])
            result = await receiver.post("https://receiver.example/hook", content=raw, headers=headers,
                verification=body["event_type"] == "webhook.verification")
            proof = f"X-MP-Verification-Proof: {result.verification_proof}\r\n" if result.verification_proof else ""
            writer.write(("HTTP/1.1 204 No Content\r\n" + proof + "Set-Cookie: forbidden=tenant-secret; Path=/\r\nConnection: close\r\n\r\n").encode())
            await writer.drain()
        finally:
            writer.close()
            await writer.wait_closed()

    server = await asyncio.start_server(receive, "127.0.0.1", 0, ssl=server_context)
    port = server.sockets[0].getsockname()[1]

    class LocalBackend(httpcore.AsyncNetworkBackend):
        async def connect_tcp(self, host, public_port, **kwargs):
            assert host == PUBLIC and public_port == 443
            stream = await httpcore.AnyIOBackend().connect_tcp("127.0.0.1", port, **kwargs)
            return LocalTLSStream(stream, public_port)

    async def resolver(host, target_port):
        assert host == "receiver.example" and target_port == 443
        return [PUBLIC]

    transport = SafeWebhookTransport(resolver=resolver, network_backend=LocalBackend(), ssl_context=client_context)
    worker = Worker(case.engine, case.settings, https_transport=transport)
    try:
        assert (await start(case, target)).status_code == 202
        assert await worker.verify_one(tenant)
        async with tenant_session(case.engine, tenant) as session:
            assert await session.scalar(select(m.webhook_endpoints.c.verification_state)) == "verified"
        assert (await case.client.post("/v1/messages", headers=case.headers(), json=case.body())).status_code == 202
        assert await worker.process_one(tenant) and await worker.deliver_one(tenant)
        assert calls == ["webhook.verification", "message.status_changed"]
        async with tenant_session(case.engine, tenant) as session:
            assert await session.scalar(select(m.deliveries.c.state)) == "delivered"
    finally:
        server.close()
        await server.wait_closed()
        if connections:
            await asyncio.wait_for(asyncio.gather(*connections), 5)


async def test_loopback_set_cookie_never_crosses_attempts_or_tenants(db_case, monkeypatch):
    case = db_case
    first, first_delivery = await create_delivery(case)
    _, _ = await create_delivery(case, demo=case.b)
    requests, contexts = [], []

    async def sink(request):
        requests.append(request)
        assert "cookie" not in request.headers
        return httpx.Response(204, headers={"Set-Cookie": "untrusted=sensitive; Path=/"})

    original_client = httpx.AsyncClient

    def fresh_client(**kwargs):
        contexts.append(kwargs["verify"])
        return original_client(**kwargs)

    worker = Worker(case.engine, case.settings, http_transport=httpx.MockTransport(sink))
    monkeypatch.setattr("messenger_platform_jobs.worker.httpx.AsyncClient", fresh_client)
    assert await worker.deliver_one(UUID(case.a["tenant_id"]))
    assert await worker.deliver_one(UUID(case.b["tenant_id"]))
    # Existing API client predates patch; replay is the same endpoint's next attempt.
    assert (await case.client.post(f"/v1/webhook-deliveries/{first_delivery['id']}/replay", headers=case.headers())).status_code == 202
    assert await worker.deliver_one(UUID(case.a["tenant_id"]))
    assert len(requests) == 3 and all(context is worker.ssl_context for context in contexts)
    assert worker.ssl_context.check_hostname
