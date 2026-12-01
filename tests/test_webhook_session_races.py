import asyncio
from dataclasses import replace
from uuid import UUID

import httpx
import pytest
from sqlalchemy import event as sqlalchemy_event, func, select

from messenger_platform_api import models as m
from messenger_platform_api.db import tenant_session
from messenger_platform_api.main import create_app
from test_identity import identity_case as _identity_fixture, db_case as _db_fixture, ORIGIN

identity_case = _identity_fixture
db_case = _db_fixture


@pytest.mark.parametrize("operation", ["verify", "rotate-secret", "disable"])
async def test_cookie_mutation_waiting_for_endpoint_lock_rechecks_revoked_session(identity_case, operation):
    case = identity_case
    settings = replace(case.settings, allow_public_webhooks=True)
    app = create_app(settings, case.base.engine, case.engine)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url=ORIGIN,
            headers={"Origin": ORIGIN}) as client:
        await case.login(client, await case.register(client))
        await case.mfa(client)
        tenant = UUID(await case.workspace(client))
        account = await case.account(client)
        endpoint = await client.post("/v1/webhook-endpoints", json={"account_id": account, "url": "https://receiver.example/hook"})
        assert endpoint.status_code == 201
        endpoint_id = endpoint.json()["id"]
        waiting = asyncio.Event()

        def on_query(conn, cursor, statement, parameters, context, executemany):
            if statement.startswith("SELECT webhook_endpoints.") and "FOR UPDATE" in statement:
                waiting.set()

        async with tenant_session(case.base.engine, tenant) as blocker:
            await blocker.execute(select(m.webhook_endpoints).with_for_update())
            sqlalchemy_event.listen(case.base.engine.sync_engine, "before_cursor_execute", on_query)
            try:
                if operation == "disable":
                    pending = asyncio.create_task(client.patch(f"/v1/webhook-endpoints/{endpoint_id}", json={"enabled": False}))
                else:
                    body = {"overlap_seconds": 0} if operation == "rotate-secret" else None
                    pending = asyncio.create_task(client.post(f"/v1/webhook-endpoints/{endpoint_id}/{operation}",
                        headers={"Idempotency-Key": "while-locked"}, json=body))
                await asyncio.wait_for(waiting.wait(), 5)
                assert (await client.post("/v1/auth/logout")).status_code == 204
            finally:
                sqlalchemy_event.remove(case.base.engine.sync_engine, "before_cursor_execute", on_query)
        result = await asyncio.wait_for(pending, 5)
        assert result.status_code == 401 and result.json()["error"]["code"] == "session_invalid"
        async with tenant_session(case.base.engine, tenant) as session:
            row = (await session.execute(select(m.webhook_endpoints))).mappings().one()
            assert row["secret_version"] == 1 and row["enabled"] is True
            assert row["verification_state"] == "pending"
            assert await session.scalar(select(func.count()).select_from(m.webhook_verifications)) == 0
