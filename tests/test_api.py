import asyncio
from datetime import timedelta
from uuid import UUID, uuid4

from sqlalchemy import event as sqlalchemy_event, func, insert, select, update
from sqlalchemy.exc import OperationalError
from sqlalchemy.ext.asyncio import AsyncSession

from messenger_platform_api import models as m
from messenger_platform_api.db import tenant_session
from messenger_platform_api.security import create_api_key, utcnow
from messenger_platform_jobs.worker import Worker
from messenger_contracts.simulator import DeterministicSimulator
from test_postgres import db_case as _database_fixture

db_case = _database_fixture


async def test_concurrent_idempotency_and_replay_before_readiness_quota(db_case):
    case = db_case
    responses = await asyncio.gather(*(case.client.post("/v1/messages", headers=case.headers(), json=case.body()) for _ in range(8)))
    assert {r.status_code for r in responses} == {202}
    assert len({r.json()["message_id"] for r in responses}) == 1
    async with tenant_session(case.engine, UUID(case.a["tenant_id"])) as session:
        for table in (m.messages, m.outbox, m.usage):
            assert await session.scalar(select(func.count()).select_from(table)) == 1
        await session.execute(update(m.accounts).values(status="disconnected"))
        await session.execute(update(m.quotas).values(send_limit=1))
    replay = await case.client.post("/v1/messages", headers=case.headers(), json=case.body())
    assert replay.status_code == 202
    conflict = await case.client.post("/v1/messages", headers=case.headers(), json=case.body(content={"type": "text", "text": "different"}))
    assert conflict.status_code == 409
    assert conflict.json()["error"]["code"] == "idempotency_conflict"
    blocked = await case.client.post("/v1/messages", headers=case.headers(idem="new"), json=case.body(queue_if_offline=True))
    assert blocked.status_code == 429


async def test_tenants_with_same_provider_ids_do_not_mix(db_case):
    case = db_case

    class SameProviderIds(DeterministicSimulator):
        def execute(self, *args, **kwargs):
            return super().execute(*args, **kwargs).model_copy(update={"provider_message_id": "same-provider-message-id"})

    worker = Worker(case.engine, case.settings, simulator=SameProviderIds())
    accepted = []
    for demo in (case.a, case.b):
        response = await case.client.post("/v1/messages", headers=case.headers(demo), json=case.body(demo))
        assert response.status_code == 202
        accepted.append(response.json())
        assert await worker.process_one(UUID(demo["tenant_id"]))
    own = await case.client.get("/v1/messages/" + accepted[0]["message_id"], headers=case.headers())
    assert own.json()["provider_message_id"] == "same-provider-message-id"
    foreign = await case.client.get("/v1/messages/" + accepted[1]["message_id"], headers=case.headers())
    assert foreign.status_code == 404
    assert (await case.client.post("/v1/messages", headers=case.headers(idem="foreign"), json=case.body(case.b))).status_code == 404
    for route in ("messages", "events", "webhook-deliveries"):
        assert (await case.client.get(f"/v1/{route}", params={"account_id": case.b["account_id"]}, headers=case.headers())).status_code == 404
    for demo in (case.a, case.b):
        events = await case.client.get("/v1/events", params={"account_id": demo["account_id"]}, headers=case.headers(demo))
        assert len(events.json()["items"]) == 1
        assert events.json()["items"][0]["workspace_id"] == demo["tenant_id"]
        usage = await case.client.get("/v1/usage", headers=case.headers(demo))
        assert usage.json()["committed"] == 1


async def test_key_revocation_and_scope_are_checked(db_case):
    case = db_case
    async with tenant_session(case.engine, UUID(case.a["tenant_id"])) as session:
        await session.execute(update(m.api_keys).values(actions=["accounts:read"]))
    assert (await case.client.post("/v1/messages", headers=case.headers(), json=case.body())).status_code == 403
    assert (await case.client.delete("/v1/api-keys/current", headers=case.headers())).status_code == 204
    assert (await case.client.get("/v1/accounts", headers=case.headers())).status_code == 401
    assert (await case.client.get("/v1/accounts", headers=case.headers(case.b))).status_code == 200


async def test_default_lifetime_bad_media_and_expired_idempotency(db_case):
    case = db_case
    start = utcnow()
    result = await case.client.post("/v1/messages", headers=case.headers(), json=case.body())
    assert result.status_code == 202
    from datetime import datetime
    assert start + timedelta(minutes=59) < datetime.fromisoformat(result.json()["expires_at"]) < start + timedelta(minutes=61)
    invalid = await case.client.post("/v1/messages", headers=case.headers(idem="bad-media"),
        json=case.body(content={"type": "image", "url": "http://169.254.169.254/latest/meta-data"}))
    assert invalid.status_code == 422
    assert invalid.json()["error"]["code"] == "capability_not_supported"
    too_long = await case.client.post("/v1/messages", headers=case.headers(idem="too-long"),
        json=case.body(expires_at=(start + timedelta(days=2)).isoformat()))
    assert too_long.status_code == 422
    oversized_text = await case.client.post("/v1/messages", headers=case.headers(idem="oversized-text"),
        json=case.body(content={"type": "text", "text": "x" * 4001}))
    assert oversized_text.status_code == 422
    async with tenant_session(case.engine, UUID(case.a["tenant_id"])) as session:
        await session.execute(update(m.messages).values(idempotency_expires_at=start - timedelta(days=1)))
    expired = await case.client.post("/v1/messages", headers=case.headers(), json=case.body())
    assert expired.status_code == 409
    assert expired.json()["error"]["code"] == "idempotency_key_expired"


async def test_request_body_limit_uses_received_bytes(db_case):
    async def body():
        yield b'{"x":"'
        for _ in range(8):
            yield b'x'*10000
        yield b'"}'
    response=await db_case.client.post('/v1/messages',headers={**db_case.headers(),"Content-Type":"application/json"},content=body())
    assert response.status_code==413
    assert response.json()["error"]["code"]=="request_too_large"
    assert response.headers["x-request-id"]


async def test_distinct_accounts_compete_for_the_last_workspace_quota_slots(db_case, monkeypatch):
    case = db_case
    tenant = UUID(case.a["tenant_id"])
    initial = await case.client.post("/v1/messages", headers=case.headers(idem="already-committed"), json=case.body())
    assert initial.status_code == 202
    assert await Worker(case.engine, case.settings).process_one(tenant)
    accounts = [uuid4() for _ in range(8)]
    credentials = []
    async with tenant_session(case.engine, tenant) as session:
        await session.execute(insert(m.accounts), [dict(id=account, tenant_id=tenant,
            name="Synthetic quota race", connector_type="simulator", status="connected") for account in accounts])
        from test_postgres import allocate_fixture_account
        for account in accounts:
            await allocate_fixture_account(session, tenant, account)
        await session.execute(update(m.api_keys).values(account_ids=[UUID(case.a["account_id"]), *accounts]))
        # Independent scoped integration keys allow all eight requests to reach
        # the workspace quota concurrently. Admission intentionally locks each
        # authorizing key until commit to fence revocation and last_used_at.
        for account in accounts:
            key_id = uuid4()
            token, verifier = create_api_key(tenant, key_id)
            credentials.append(token)
            await session.execute(insert(m.api_keys).values(id=key_id, tenant_id=tenant, verifier=verifier,
                prefix=key_id.hex[:12], label="Synthetic quota race", account_ids=[account],
                actions=["messages:send"], expires_at=utcnow() + timedelta(hours=1)))
        await session.execute(update(m.quotas).values(send_limit=3))
    all_admissions_ready, release_admissions = asyncio.Event(), asyncio.Event()
    reached = 0
    execute = AsyncSession.execute

    async def concurrent_admission(session, statement, *args, **kwargs):
        nonlocal reached
        if str(statement).startswith("SELECT billing_subscriptions.") and "FOR " in str(statement):
            reached += 1
            if reached == len(accounts):
                all_admissions_ready.set()
            await release_admissions.wait()
        return await execute(session, statement, *args, **kwargs)

    # Each request owns a different account/key mutex. All eight now contend at
    # the shared subscription guard before the atomic quota/period reservation.
    monkeypatch.setattr(AsyncSession, "execute", concurrent_admission)
    requests = [asyncio.create_task(case.client.post("/v1/messages", headers={
        "Authorization": "Bearer " + credentials[index], "Idempotency-Key": f"quota-race-{index}"},
        json=case.body(account_id=str(account)))) for index, account in enumerate(accounts)]
    try:
        await asyncio.wait_for(all_admissions_ready.wait(), timeout=5)
        release_admissions.set()
        responses = await asyncio.wait_for(asyncio.gather(*requests), timeout=10)
    finally:
        release_admissions.set()
        for request in requests:
            if not request.done():
                request.cancel()
        await asyncio.gather(*requests, return_exceptions=True)
    assert sorted(response.status_code for response in responses) == [202, 202, 429, 429, 429, 429, 429, 429]
    for response in responses:
        if response.status_code == 429:
            assert response.json()["error"]["code"] == "send_quota_exceeded"
            assert response.headers["Retry-After"] == "60"
    accepted_index = next(index for index, response in enumerate(responses) if response.status_code == 202)
    replay = await case.client.post("/v1/messages", headers=case.headers(idem=f"quota-race-{accepted_index}"),
        json=case.body(account_id=str(accounts[accepted_index])))
    assert replay.status_code == 202
    assert replay.json()["message_id"] == responses[accepted_index].json()["message_id"]
    async with tenant_session(case.engine, tenant) as session:
        quota = (await session.execute(select(m.quotas))).mappings().one()
        assert (quota["reserved"], quota["committed"]) == (2, 1)
        for table in (m.messages, m.outbox, m.usage):
            assert await session.scalar(select(func.count()).select_from(table)) == 3
        assert await session.scalar(select(func.count()).select_from(m.audit).where(m.audit.c.action == "message.accepted")) == 3
    async with tenant_session(case.engine, UUID(case.b["tenant_id"])) as session:
        quota = (await session.execute(select(m.quotas))).mappings().one()
        assert (quota["reserved"], quota["committed"]) == (0, 0)


async def test_storage_failure_after_admission_rolls_back_reservation_and_entire_command(db_case):
    case = db_case
    tenant = UUID(case.a["tenant_id"])
    async with tenant_session(case.engine, tenant) as session:
        await session.execute(update(m.quotas).values(send_limit=1))
    fault_triggered = False

    def fail_after_command_writes(connection, cursor, statement, parameters, context, executemany):
        nonlocal fault_triggered
        # last_used_at is written after message, outbox, usage and audit. Failure
        # here exercises rollback of the early reservation and every child row.
        if statement.startswith("UPDATE api_keys "):
            fault_triggered = True
            raise OperationalError("synthetic storage failure", None, RuntimeError("fixture"))

    sqlalchemy_event.listen(case.engine.sync_engine, "before_cursor_execute", fail_after_command_writes)
    try:
        failed = await case.client.post("/v1/messages", headers=case.headers(), json=case.body())
    finally:
        sqlalchemy_event.remove(case.engine.sync_engine, "before_cursor_execute", fail_after_command_writes)
    assert fault_triggered
    assert failed.status_code == 503 and failed.json()["error"]["code"] == "storage_unavailable"
    async with tenant_session(case.engine, tenant) as session:
        quota = (await session.execute(select(m.quotas))).mappings().one()
        assert (quota["reserved"], quota["committed"]) == (0, 0)
        for table in (m.messages, m.outbox, m.usage):
            assert await session.scalar(select(func.count()).select_from(table)) == 0
        assert await session.scalar(select(func.count()).select_from(m.audit).where(m.audit.c.action == "message.accepted")) == 0
        assert await session.scalar(select(m.api_keys.c.last_used_at)) is None
    retried = await case.client.post("/v1/messages", headers=case.headers(), json=case.body())
    assert retried.status_code == 202
    replay = await case.client.post("/v1/messages", headers=case.headers(), json=case.body())
    assert replay.status_code == 202 and replay.json()["message_id"] == retried.json()["message_id"]
    async with tenant_session(case.engine, tenant) as session:
        assert await session.scalar(select(m.quotas.c.reserved)) == 1
        for table in (m.messages, m.outbox, m.usage):
            assert await session.scalar(select(func.count()).select_from(table)) == 1
