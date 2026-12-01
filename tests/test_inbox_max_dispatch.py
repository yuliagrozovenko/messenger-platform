"""Takeover fences MAX prepared work, without erasing started transport results."""
from uuid import UUID

from sqlalchemy import select, update

from messenger_platform_api import conversation_models as cm, models as m
from messenger_platform_api.db import tenant_session
from messenger_platform_jobs.worker import Worker
from test_max_dispatch import adapter, receipt, seed
from test_postgres import db_case as _fixture

db_case = _fixture


async def manual(case, tenant, message):
    async with tenant_session(case.engine, tenant) as session:
        await session.execute(select(m.accounts).with_for_update(key_share=True, nowait=True))
        conversation_id = await session.scalar(select(m.messages.c.conversation_id).where(m.messages.c.id == message))
        await session.execute(update(cm.conversations).where(cm.conversations.c.id == conversation_id)
            .values(control_mode="manual", control_version=cm.conversations.c.control_version + 1))


async def test_prepared_max_is_failed_before_post_after_manual_takeover(db_case):
    case = db_case
    tenant, message, _ = await seed(case, kind="user", identifier="9007199254740995")
    calls = []
    worker = Worker(case.engine, case.settings, max_adapter=adapter(lambda request: calls.append(request) or receipt(request)))
    claim = await worker.max_dispatcher.claim_one(tenant)
    assert claim is not None and claim is not True
    await manual(case, tenant, message)
    assert await worker.max_dispatcher.prepare_dispatch(claim) is None
    assert not calls
    async with tenant_session(case.engine, tenant) as session:
        row = (await session.execute(select(m.messages).where(m.messages.c.id == message))).mappings().one()
        assert row["status"] == "failed" and row["error_code"] == "automation_paused"
        assert await session.scalar(select(m.usage.c.state)) == "released"
        assert await session.scalar(select(m.attempts.c.dispatch_phase)) == "prepared"


async def test_started_max_result_survives_takeover_during_mock_post(db_case):
    case = db_case
    tenant, message, _ = await seed(case, kind="user", identifier="9007199254740995")
    calls = []
    async def post(request):
        # Provider I/O runs outside SQL; changing only conversation policy can
        # commit now. It cannot cancel an effect that may already be in flight.
        calls.append(request.url.path)
        await manual(case, tenant, message)
        return receipt(request)
    worker = Worker(case.engine, case.settings, max_adapter=adapter(post))
    assert await worker.process_one(tenant)
    assert calls == ["/messages"]
    async with tenant_session(case.engine, tenant) as session:
        row = (await session.execute(select(m.messages).where(m.messages.c.id == message))).mappings().one()
        assert row["status"] == "provider_accepted" and row["error_code"] is None
        assert await session.scalar(select(cm.conversations.c.control_mode)) == "manual"
        assert await session.scalar(select(m.usage.c.state)) == "committed"
        assert await session.scalar(select(m.quotas.c.reserved)) == 0
        assert await session.scalar(select(m.quotas.c.committed)) == 1
        evidence = await session.scalar(select(m.attempts.c.result_evidence))
        assert evidence["applied"] and evidence["status"] == "provider_accepted"
    replay = await case.client.post("/v1/messages", headers=case.headers(idem="max-test"),
        json=case.body(destination={"chat_id": "9007199254740995"}))
    assert replay.status_code == 202 and UUID(replay.json()["message_id"]) == message
