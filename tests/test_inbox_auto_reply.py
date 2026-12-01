"""Deterministic simulator coverage for the opt-in automatic reply lifecycle."""
import asyncio
from datetime import timedelta
from uuid import UUID, uuid4

from sqlalchemy import select, text, update

from messenger_platform_api import models as m
from messenger_platform_api.db import tenant_session
from messenger_platform_api.inbox_calendar import default_calendar
from messenger_platform_api.inbox_views_schema import AUTO_REPLY_SENDS
from messenger_platform_api.provider_inbox import ingest_event
from messenger_platform_api.security import utcnow
from messenger_platform_jobs.worker import Worker
from test_identity import identity_case as _identity_case
from test_inbox_attention import connector, detail, incoming
from test_inbox_auto_routing import event
from test_inbox_control import control, control_case as _control_case
from test_postgres import db_case as _db_case

identity_case = _identity_case
control_case = _control_case
db_case = _db_case

_TEXT = "Спасибо! Мы получили ваше сообщение."


def policy_path(case):
    return f"/v1/accounts/{case.account_id}/inbox-auto-reply"


async def configured(case, *, version=0, schedule="always", enabled=True):
    return await case.owner.put(policy_path(case), json={"enabled": enabled, "schedule": schedule,
        "reply_text": _TEXT, "expected_version": version})


async def automation_messages(case):
    async with tenant_session(case.base.engine, case.tenant) as session:
        return (await session.execute(select(m.messages).where(m.messages.c.account_id == case.account_id,
            m.messages.c.actor_origin == "automation").order_by(m.messages.c.created_at))).mappings().all()


async def test_auto_reply_outside_calendar_is_once_and_leaves_agent_sla_running(control_case):
    case = control_case
    route = policy_path(case)
    grant = await connector(case)
    expected = {"enabled": False, "schedule": "outside", "reply_text": None, "version": 0, "supported": True}
    assert (await case.owner.get(route)).json() == expected
    assert (await case.operators[0].get(route)).status_code == 403
    body = {"enabled": True, "schedule": "outside", "reply_text": _TEXT, "expected_version": 0}
    assert (await case.operators[0].put(route, json=body)).status_code == 403
    assert (await case.owner.put(route, json={**body, "reply_text": " \n "})).status_code == 422
    assert (await configured(case, schedule="outside")).status_code == 200
    assert (await configured(case, schedule="outside")).status_code == 409
    assert (await case.owner.put(route.replace("inbox-auto-reply", "inbox-first-reply"),
        json={"working_minutes": 30, "expected_version": 0})).status_code == 200

    async def push(value):
        return await ingest_event(case.base.engine, case.settings, grant["token"], value)

    await push(event("during-business-hours"))
    assert await automation_messages(case) == []
    calendar = default_calendar().model_dump(mode="json")
    today = utcnow().date()
    calendar["exceptions"] = [
        {"date": (today+timedelta(days=offset)).isoformat(), "intervals": []} for offset in range(2)]
    assert (await case.owner.put(route.replace("inbox-auto-reply", "inbox-calendar"),
        json={"calendar": calendar, "expected_version": 0})).status_code == 200
    await incoming(case, grant, source="history_import")
    assert await automation_messages(case) == []
    first = event("synthetic-control-thread")
    results = await asyncio.gather(push(first), push(event("synthetic-control-thread")))
    assert all(result["state"] == "processed" for result in results)
    assert (await push(first))["duplicate"]
    assert (await push(first.model_copy(update={"provider_event_id": str(uuid4())})))["duplicate"]
    queued, = await automation_messages(case)
    assert queued["status"] == "queued" and queued["text"] == _TEXT and queued["synthetic"] is True
    assert queued["actor_user_id"] is None and queued["actor_membership_id"] is None and queued["api_key_id"] is None
    assert queued["reply_covers_incoming_sequence"] == 0
    before = await detail(case, case.operators[0])
    assert before["attention"]["needs_reply"] and before["first_reply_sla"]["state"] == "pending"
    worker = Worker(case.base.engine, case.settings)
    assert await worker.process_one(case.tenant)
    assert not await worker.process_one(case.tenant)
    sent, = await automation_messages(case)
    assert sent["status"] == "provider_accepted" and sent["reply_confirmed_at"] is not None
    after = await detail(case, case.operators[0])
    assert after["attention"]["needs_reply"] and after["attention"]["last_answered_inbound_sequence"] == 0
    assert after["first_reply_sla"]["state"] == "pending"
    async with tenant_session(case.base.engine, case.tenant) as session:
        receipt = (await session.execute(text(f"SELECT inbound_id, outbound_id, policy_version FROM {AUTO_REPLY_SENDS}"))).mappings().one()
        assert receipt["policy_version"] == 1 and receipt["outbound_id"] == sent["id"]
        assert str(receipt["inbound_id"]) in {result["message_id"] for result in results}
        assert await session.scalar(select(m.usage.c.state).where(m.usage.c.message_id == sent["id"])) == "committed"


async def test_auto_reply_rechecks_policy_manual_control_and_manager_generation(control_case):
    case = control_case
    grant = await connector(case)
    worker = Worker(case.base.engine, case.settings)
    assert (await configured(case)).status_code == 200
    await ingest_event(case.base.engine, case.settings, grant["token"], event("policy-changes"))
    assert (await configured(case, version=1, enabled=False)).status_code == 200
    assert await worker.process_one(case.tenant)
    assert (await configured(case, version=2)).status_code == 200
    await incoming(case, grant)
    assert (await control(case, case.owner, "claim", key="auto-reply-claim")).status_code == 200
    assert (await control(case, case.owner, "takeover", version=2, key="auto-reply-takeover")).status_code == 200
    assert await worker.process_one(case.tenant)
    supervisor_id = case.operator_memberships[0]
    management_path = f"/v1/memberships/{supervisor_id}"
    scope = {"role": "supervisor", "account_ids": [str(case.account_id)], "all_accounts": False, "revoked": False}
    assert (await case.owner.patch(management_path, json=scope)).status_code == 200
    assert (await case.operators[0].put(policy_path(case), json={"enabled": True, "schedule": "always",
        "reply_text": _TEXT, "expected_version": 3})).status_code == 200
    await ingest_event(case.base.engine, case.settings, grant["token"], event("manager-rights-changed"))
    assert (await case.owner.patch(management_path, json={**scope, "revoked": True})).status_code == 200
    assert (await case.owner.patch(management_path, json=scope)).status_code == 200
    assert await worker.process_one(case.tenant)
    await ingest_event(case.base.engine, case.settings, grant["token"], event("stale-manager-cannot-queue"))
    messages = await automation_messages(case)
    assert {row["destination_id"]: row["error_code"] for row in messages} == {
        "policy-changes": "authorization_revoked", "synthetic-control-thread": "automation_paused",
        "manager-rights-changed": "authorization_revoked"}
    assert {row["status"] for row in messages} == {"failed"}
    async with tenant_session(case.base.engine, case.tenant) as session:
        ledger = (await session.execute(select(m.usage.c.message_id, m.usage.c.state))).all()
        assert dict(ledger) == {row["id"]: "released" for row in messages}


async def test_an_exhausted_send_quota_does_not_discard_the_incoming_message(control_case):
    case = control_case
    grant = await connector(case)
    assert (await configured(case)).status_code == 200
    async with case.base.admin.begin() as conn:
        await conn.execute(update(m.quotas).where(m.quotas.c.tenant_id == case.tenant).values(send_limit=0))
    received = await incoming(case, grant)
    assert received["direction"] == "inbound"
    assert (await detail(case))["attention"]["needs_reply"] is True
    assert await automation_messages(case) == []
    async with tenant_session(case.base.engine, case.tenant) as session:
        assert await session.scalar(select(m.usage.c.id).where(m.usage.c.account_id == case.account_id)) is None
        assert await session.scalar(select(m.messages.c.status).where(m.messages.c.id == UUID(str(received["id"])))) == "received"
