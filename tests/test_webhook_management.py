import asyncio
import hashlib
import hmac
from datetime import timedelta
from uuid import UUID, uuid4

import httpx
from sqlalchemy import event as sqlalchemy_event, func, select, update

from messenger_platform_api import models as m
from messenger_platform_api.db import tenant_session
from messenger_platform_api.security import utcnow
from messenger_platform_jobs.worker import Worker
from test_postgres import db_case as _database_fixture
from test_worker import webhook_sink as _sink_fixture

db_case = _database_fixture
webhook_sink = _sink_fixture


async def create_delivery(case, *, url="http://127.0.0.1:19000/sink", demo=None):
    demo = demo or case.a
    endpoint = await case.client.post("/v1/webhook-endpoints", headers=case.headers(demo),
        json={"account_id": demo["account_id"], "url": url})
    assert endpoint.status_code == 201
    message = await case.client.post("/v1/messages", headers=case.headers(demo, idem=str(uuid4())), json=case.body(demo))
    assert message.status_code == 202
    assert await Worker(case.engine, case.settings).process_one(UUID(demo["tenant_id"]))
    async with tenant_session(case.engine, UUID(demo["tenant_id"])) as session:
        row = (await session.execute(select(m.deliveries).where(m.deliveries.c.endpoint_id == UUID(endpoint.json()["id"])))).mappings().one()
    return endpoint.json(), dict(row)


def assert_signature(secret, headers, raw, name):
    signed = b"v1." + headers["X-MP-Timestamp"].encode() + b"." + raw
    expected = "v1=" + hmac.new(secret.encode(), signed, hashlib.sha256).hexdigest()
    assert hmac.compare_digest(expected, headers[name])


async def test_rotation_dual_real_http_signatures_then_overlap_expires(db_case, webhook_sink):
    case = db_case
    server, requests, statuses = webhook_sink
    statuses[:] = [204, 204]
    endpoint, delivery = await create_delivery(case, url=f"http://127.0.0.1:{server.server_port}/sink")
    rotation = await case.client.post(f"/v1/webhook-endpoints/{endpoint['id']}/rotate-secret",
        headers=case.headers(), json={"overlap_seconds": 300})
    assert rotation.status_code == 200
    new = rotation.json()
    assert new["secret_version"] == 2 and new["secret"] != endpoint["secret"]
    repeated = await case.client.post(f"/v1/webhook-endpoints/{endpoint['id']}/rotate-secret",
        headers=case.headers(), json={"overlap_seconds": 300})
    assert repeated.status_code == 409
    too_long = await case.client.post(f"/v1/webhook-endpoints/{endpoint['id']}/rotate-secret",
        headers=case.headers(), json={"overlap_seconds": 3601})
    assert too_long.status_code == 422
    listing = (await case.client.get("/v1/webhook-endpoints", headers=case.headers())).json()["items"][0]
    assert listing["secret_version"] == 2 and listing["previous_secret_version"] == 1
    assert "secret" not in listing and "secret_ciphertext" not in listing and "previous_secret_ciphertext" not in listing
    tenant = UUID(case.a["tenant_id"])
    worker = Worker(case.engine, case.settings)
    assert await worker.deliver_one(tenant)
    headers1, raw1 = requests[0]
    assert headers1["X-MP-Secret-Version"] == "2" and headers1["X-MP-Previous-Secret-Version"] == "1"
    assert_signature(new["secret"], headers1, raw1, "X-MP-Signature")
    assert_signature(endpoint["secret"], headers1, raw1, "X-MP-Previous-Signature")
    async with tenant_session(case.engine, tenant) as session:
        await session.execute(update(m.webhook_endpoints).values(previous_secret_expires_at=utcnow() - timedelta(seconds=1)))
    replay = await case.client.post(f"/v1/webhook-deliveries/{delivery['id']}/replay", headers=case.headers(idem="after-overlap"))
    assert replay.status_code == 202
    assert await worker.deliver_one(tenant)
    headers2, raw2 = requests[1]
    assert "X-MP-Previous-Signature" not in headers2 and "X-MP-Previous-Secret-Version" not in headers2
    assert_signature(new["secret"], headers2, raw2, "X-MP-Signature")
    assert raw1 == raw2
    assert headers1["X-MP-Delivery-ID"] == headers2["X-MP-Delivery-ID"]
    async with tenant_session(case.engine, tenant) as session:
        row = (await session.execute(select(m.webhook_endpoints))).mappings().one()
        assert row["previous_secret_ciphertext"] is None
        assert row["secret_ciphertext"] != new["secret"]
        assert await session.scalar(select(m.quotas.c.committed)) == 1


async def test_concurrent_replay_starts_one_new_cycle_with_same_ids(db_case):
    case = db_case
    _, delivery = await create_delivery(case)
    tenant, start = UUID(case.a["tenant_id"]), utcnow()
    async with tenant_session(case.engine, tenant) as session:
        await session.execute(update(m.deliveries).values(state="dead_letter", attempts=12,
            created_at=start - timedelta(days=3), cycle_started_at=start - timedelta(days=3)))
    path = f"/v1/webhook-deliveries/{delivery['id']}/replay"
    results = await asyncio.gather(*(case.client.post(path, headers=case.headers(idem="same-click")) for _ in range(8)))
    assert {r.status_code for r in results} == {202}
    assert sum(not r.json()["duplicate"] for r in results) == 1
    assert {r.json()["event_id"] for r in results} == {str(delivery["event_id"])}
    assert {r.json()["id"] for r in results} == {str(delivery["id"])}
    async with tenant_session(case.engine, tenant) as session:
        row = (await session.execute(select(m.deliveries))).mappings().one()
        assert row["replay_count"] == 1 and row["attempts"] == 0
        assert row["cycle_started_at"] >= start and row["created_at"] < start - timedelta(days=2)
        assert await session.scalar(select(func.count()).select_from(m.webhook_replay_requests)) == 1
    requests = []

    async def sink(request):
        requests.append(request)
        return httpx.Response(204)

    assert await Worker(case.engine, case.settings, http_transport=httpx.MockTransport(sink)).deliver_one(tenant)
    # Original created_at is old; the new cycle still receives a real attempt.
    assert len(requests) == 1
    repeat = await case.client.post(path, headers=case.headers(idem="same-click"))
    assert repeat.status_code == 202 and repeat.json()["duplicate"] is True
    assert repeat.json()["state"] == "delivered"
    async with tenant_session(case.engine, tenant) as session:
        assert await session.scalar(select(m.deliveries.c.attempts)) == 1
        assert await session.scalar(select(m.quotas.c.committed)) == 1
        assert await session.scalar(select(func.count()).select_from(m.events)) == 1
        assert await session.scalar(select(func.count()).select_from(m.usage)) == 1


async def test_endpoint_disable_and_two_tenant_scopes(db_case):
    case = db_case
    endpoint, delivery = await create_delivery(case)
    foreign_headers = case.headers(case.b)
    for method, route, body in (
        ("PATCH", f"/v1/webhook-endpoints/{endpoint['id']}", {"enabled": False}),
        ("POST", f"/v1/webhook-endpoints/{endpoint['id']}/rotate-secret", {"overlap_seconds": 0}),
        ("POST", f"/v1/webhook-deliveries/{delivery['id']}/replay", None),
    ):
        result = await case.client.request(method, route, headers=foreign_headers, json=body)
        assert result.status_code == 404
    assert (await case.client.get(f"/v1/webhook-deliveries/{delivery['id']}", headers=foreign_headers)).status_code == 404
    assert (await case.client.get("/v1/webhook-endpoints", headers=foreign_headers)).json()["items"] == []
    disabled = await case.client.patch(f"/v1/webhook-endpoints/{endpoint['id']}", headers=case.headers(), json={"enabled": False})
    assert disabled.status_code == 200 and disabled.json()["enabled"] is False

    def forbidden_http(request):
        raise AssertionError("Disabled endpoint must not dispatch HTTP")

    tenant = UUID(case.a["tenant_id"])
    assert await Worker(case.engine, case.settings, http_transport=httpx.MockTransport(forbidden_http)).deliver_one(tenant)
    replay = await case.client.post(f"/v1/webhook-deliveries/{delivery['id']}/replay", headers=case.headers(idem="disabled"))
    assert replay.status_code == 409 and replay.json()["error"]["code"] == "endpoint_disabled"
    async with tenant_session(case.engine, tenant) as session:
        assert await session.scalar(select(m.deliveries.c.state)) == "dead_letter"
        assert await session.scalar(select(m.deliveries.c.attempts)) == 0
        await session.execute(update(m.api_keys).values(actions=["webhooks:read"]))
    assert (await case.client.patch(f"/v1/webhook-endpoints/{endpoint['id']}", headers=case.headers(), json={"enabled": True})).status_code == 403
    async with tenant_session(case.engine, tenant) as session:
        await session.execute(update(m.api_keys).values(actions=["webhooks:read", "webhooks:write"], account_ids=[]))
    assert (await case.client.get(f"/v1/webhook-deliveries/{delivery['id']}", headers=case.headers())).status_code == 404
    assert (await case.client.get("/v1/webhook-endpoints", headers=case.headers())).json()["items"] == []


async def test_replay_blocks_active_attempt_and_stale_completion_cannot_override_new_cycle(db_case):
    case = db_case
    _, delivery = await create_delivery(case)
    tenant = UUID(case.a["tenant_id"])
    started, release_old = asyncio.Event(), asyncio.Event()

    async def old_sink(request):
        started.set()
        await release_old.wait()
        return httpx.Response(500)

    old_worker = Worker(case.engine, case.settings, http_transport=httpx.MockTransport(old_sink))
    old_attempt = asyncio.create_task(old_worker.deliver_one(tenant))
    await asyncio.wait_for(started.wait(), timeout=5)
    path = f"/v1/webhook-deliveries/{delivery['id']}/replay"
    try:
        blocked = await case.client.post(path, headers=case.headers(idem="while-active"))
        assert blocked.status_code == 409 and blocked.json()["error"]["code"] == "delivery_in_progress"
        async with tenant_session(case.engine, tenant) as session:
            await session.execute(update(m.deliveries).values(claim_expires_at=utcnow() - timedelta(seconds=1)))
        healthy = Worker(case.engine, case.settings, http_transport=httpx.MockTransport(lambda request: httpx.Response(204)))
        assert await healthy.deliver_one(tenant)
        assert (await case.client.post(path, headers=case.headers(idem="new-cycle"))).status_code == 202
        assert await healthy.deliver_one(tenant)
    finally:
        release_old.set()
        await asyncio.wait_for(old_attempt, timeout=5)
    async with tenant_session(case.engine, tenant) as session:
        row = (await session.execute(select(m.deliveries))).mappings().one()
        assert row["state"] == "delivered" and row["attempts"] == 1 and row["replay_count"] == 1
        assert row["last_http_status"] == 204 and row["attempt_token"] is None
        assert await session.scalar(select(m.quotas.c.committed)) == 1


async def test_replay_limit_and_expired_cycle_are_bounded(db_case):
    case = db_case
    _, delivery = await create_delivery(case)
    tenant = UUID(case.a["tenant_id"])
    async with tenant_session(case.engine, tenant) as session:
        await session.execute(update(m.deliveries).values(cycle_started_at=utcnow() - timedelta(days=2)))

    def forbidden_http(request):
        raise AssertionError("Expired retry cycle must not dispatch")

    assert await Worker(case.engine, case.settings, http_transport=httpx.MockTransport(forbidden_http)).deliver_one(tenant)
    async with tenant_session(case.engine, tenant) as session:
        assert await session.scalar(select(m.deliveries.c.last_error)) == "retry_budget_exhausted"
        await session.execute(update(m.deliveries).values(replay_count=9))
    path = f"/v1/webhook-deliveries/{delivery['id']}/replay"
    last = await case.client.post(path, headers=case.headers(idem="last-replay"))
    assert last.status_code == 202 and last.json()["replay_count"] == 10
    async with tenant_session(case.engine, tenant) as session:
        await session.execute(update(m.deliveries).values(state="delivered"))
    exhausted = await case.client.post(path, headers=case.headers(idem="eleventh-replay"))
    assert exhausted.status_code == 409 and exhausted.json()["error"]["code"] == "webhook_replay_limit"
    duplicate = await case.client.post(path, headers=case.headers(idem="last-replay"))
    assert duplicate.status_code == 202 and duplicate.json()["duplicate"] is True


async def test_zero_overlap_rotation_has_no_previous_key(db_case):
    case = db_case
    endpoint, _ = await create_delivery(case)
    rotated = await case.client.post(f"/v1/webhook-endpoints/{endpoint['id']}/rotate-secret",
        headers=case.headers(), json={"overlap_seconds": 0})
    assert rotated.status_code == 200 and rotated.json()["previous_secret_expires_at"] is None
    async with tenant_session(case.engine, UUID(case.a["tenant_id"])) as session:
        row = (await session.execute(select(m.webhook_endpoints))).mappings().one()
        assert row["previous_secret_ciphertext"] is None and row["previous_secret_version"] is None


async def test_secret_cleanup_without_pending_delivery(db_case):
    case = db_case
    response = await case.client.post("/v1/webhook-endpoints", headers=case.headers(),
        json={"account_id": case.a["account_id"], "url": "http://127.0.0.1:19000/sink"})
    endpoint = response.json()
    rotation = await case.client.post(f"/v1/webhook-endpoints/{endpoint['id']}/rotate-secret",
        headers=case.headers(), json={"overlap_seconds": 300})
    assert rotation.status_code == 200
    tenant = UUID(case.a["tenant_id"])
    async with tenant_session(case.engine, tenant) as session:
        await session.execute(update(m.webhook_endpoints).values(previous_secret_expires_at=utcnow() - timedelta(seconds=1)))
    assert not await Worker(case.engine, case.settings).deliver_one(tenant)
    async with tenant_session(case.engine, tenant) as session:
        assert await session.scalar(select(m.webhook_endpoints.c.previous_secret_ciphertext)) is None


async def test_key_revocation_while_rotation_waits_for_lock(db_case):
    case = db_case
    endpoint, _ = await create_delivery(case)
    waiting = asyncio.Event()

    def on_query(conn, cursor, statement, parameters, context, executemany):
        if statement.startswith("SELECT webhook_endpoints.") and "FOR UPDATE" in statement:
            waiting.set()

    tenant = UUID(case.a["tenant_id"])
    async with tenant_session(case.engine, tenant) as blocker:
        await blocker.execute(select(m.webhook_endpoints).with_for_update())
        sqlalchemy_event.listen(case.engine.sync_engine, "before_cursor_execute", on_query)
        try:
            request = asyncio.create_task(case.client.post(f"/v1/webhook-endpoints/{endpoint['id']}/rotate-secret",
                headers=case.headers(), json={"overlap_seconds": 300}))
            await asyncio.wait_for(waiting.wait(), timeout=5)
            async with tenant_session(case.engine, tenant) as session:
                await session.execute(update(m.api_keys).values(revoked_at=utcnow()))
        finally:
            sqlalchemy_event.remove(case.engine.sync_engine, "before_cursor_execute", on_query)
    result = await asyncio.wait_for(request, timeout=5)
    assert result.status_code == 401
    async with tenant_session(case.engine, tenant) as session:
        assert await session.scalar(select(m.webhook_endpoints.c.secret_version)) == 1
