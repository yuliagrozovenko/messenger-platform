"""PostgreSQL coverage for first-reply SLA admission, evidence and queues."""
from datetime import UTC, datetime, time, timedelta
from uuid import UUID, uuid4

from sqlalchemy import select, text

from messenger_platform_api import models as m
from messenger_platform_api.db import tenant_session
from messenger_platform_api.inbox_calendar import default_calendar
from messenger_platform_api.inbox_views_schema import FIRST_REPLY_CLOCKS
from messenger_platform_api.provider_inbox import IncomingText, ReceiptProof, StatusReceipt, ingest_event
from messenger_platform_api.security import utcnow
from messenger_platform_jobs.worker import Worker
from test_identity import identity_case as _identity_case
from test_inbox_attention import connector, detail, incoming, send
from test_inbox_control import control_case as _control_case
from test_postgres import db_case as _db_case

identity_case = _identity_case
control_case = _control_case
db_case = _db_case


def first_reply_route(case):
    return f"/v1/accounts/{case.account_id}/inbox-first-reply"


def saved_clock(sla):
    return {field: value for field, value in sla.items() if field != "checked_at"}


async def test_first_reply_freezes_calendar_and_uses_verified_operator_evidence(control_case):
    case = control_case
    route = first_reply_route(case)
    grant = await connector(case)
    operator = case.operators[0]
    desired = {"working_minutes": 30, "expected_version": 0}
    assert (await operator.get(route)).json() == {"working_minutes": None, "version": 0, "can_manage": False}
    assert (await operator.put(route, json=desired)).status_code == 403
    assert (await case.owner.put(route, json={**desired, "working_minutes": True})).status_code == 422
    assert (await case.owner.put(route, json=desired)).status_code == 200
    assert (await case.owner.put(route, json=desired)).status_code == 409
    assert (await operator.get(route)).json() == {"working_minutes": 30, "version": 1, "can_manage": False}
    assert (await operator.get(f"/v1/accounts/{uuid4()}/inbox-first-reply")).status_code == 404
    today = utcnow().date()
    calendar = default_calendar().model_dump(mode="json")
    calendar["exceptions"] = [
        {"date": (today + timedelta(days=offset)).isoformat(), "intervals": []} for offset in range(2)]
    calendar_route = f"/v1/accounts/{case.account_id}/inbox-calendar"
    assert (await case.owner.put(calendar_route, json={"calendar": calendar, "expected_version": 0})).status_code == 200
    await incoming(case, grant, source="history_import")
    assert "first_reply_sla" not in await detail(case)
    event = IncomingText(provider_event_id=str(uuid4()), provider_message_id=str(uuid4()),
        provider_chat_id="synthetic-control-thread", occurred_at=utcnow()-timedelta(days=1), text="Synthetic first request")
    received = await ingest_event(case.base.engine, case.settings, grant["token"], event)
    current = (await detail(case, operator))["first_reply_sla"]
    assert datetime.fromisoformat(current["received_at"]) <= datetime.fromisoformat(current["checked_at"])
    state = saved_clock(current)
    starts = datetime.combine(today+timedelta(days=2), time.min, tzinfo=UTC)
    assert state == {"state": "pending", "working_minutes": 30, "received_at": state["received_at"],
                     "starts_at": starts.isoformat(), "due_at": (starts+timedelta(minutes=30)).isoformat(), "answered_at": None}
    assert datetime.fromisoformat(state["received_at"]) > event.occurred_at
    assert (await ingest_event(case.base.engine, case.settings, grant["token"], event))["duplicate"]
    assert (await case.owner.put(route, json={"working_minutes": None, "expected_version": 1})).status_code == 200
    assert (await case.owner.put(calendar_route, json={"calendar": default_calendar().model_dump(mode="json"),
                                                     "expected_version": 1})).status_code == 200
    await incoming(case, grant)
    assert saved_clock((await detail(case))["first_reply_sla"]) == state

    key = (await case.owner.post("/v1/api-keys", json={"label": "Synthetic integration", "account_ids": [str(case.account_id)],
        "actions": ["messages:read", "messages:send", "accounts:read"]})).json()["secret"]
    headers = {"Authorization": "Bearer " + key}
    filtered = await case.owner.get("/v1/conversations?sla_overdue=true", headers=headers)
    assert filtered.status_code == 403
    key_thread = await case.owner.get(f"/v1/conversations/{case.conversation_id}", headers=headers)
    assert key_thread.status_code == 200 and "first_reply_sla" not in key_thread.json()

    worker = Worker(case.base.engine, case.settings)
    integration = await case.owner.post("/v1/messages", headers={**headers, "Idempotency-Key": "integration-first-reply"},
        json={"account_id": str(case.account_id), "destination": {"chat_id": "synthetic-control-thread"},
              "content": {"type": "text", "text": "Synthetic automated acknowledgment"}})
    assert integration.status_code == 202
    assert await worker.process_one(case.tenant)
    assert saved_clock((await detail(case))["first_reply_sla"]) == state
    attempt = await send(case, "pending-first-reply")
    assert saved_clock((await detail(case))["first_reply_sla"]) == state
    assert await worker.process_one(case.tenant)
    async with tenant_session(case.base.engine, case.tenant) as session:
        confirmation = (await session.execute(select(m.messages).where(m.messages.c.id == UUID(attempt["message_id"]))))
        confirmed = confirmation.mappings().one()
        first = (await session.execute(text(f"SELECT * FROM {FIRST_REPLY_CLOCKS}"))).mappings().one()
        assert first["reply_message_id"] == confirmed["id"] and first["answered_at"] == confirmed["reply_confirmed_at"]
        original = await session.scalar(select(m.messages.c.conversation_sequence).where(
            m.messages.c.id == UUID(str(received["message_id"]))))
        assert first["policy_version"] == first["calendar_version"] == 1 and first["inbound_sequence"] == original
    completed = {**state, "state": "met", "answered_at": confirmed["reply_confirmed_at"].isoformat()}
    assert saved_clock((await detail(case))["first_reply_sla"]) == completed
    replay = await send(case, "pending-first-reply")
    assert replay["message_id"] == attempt["message_id"] and replay["status"] == "provider_accepted"
    assert saved_clock((await detail(case))["first_reply_sla"]) == completed


async def test_first_reply_overdue_queue_saved_view_and_late_receipt(control_case):
    case = control_case
    grant = await connector(case)
    await incoming(case, grant)
    assert "first_reply_sla" not in await detail(case)
    policy = await case.owner.put(first_reply_route(case), json={"working_minutes": 1, "expected_version": 0})
    assert policy.status_code == 200
    await incoming(case, grant)
    assert "first_reply_sla" not in await detail(case)
    event = IncomingText(provider_event_id=str(uuid4()), provider_message_id=str(uuid4()), provider_chat_id="synthetic-sla-late",
                         occurred_at=utcnow(), text="Synthetic late request")
    await ingest_event(case.base.engine, case.settings, grant["token"], event)
    listing = f"/v1/conversations?account_id={case.account_id}&status=open&queue=all"
    items = (await case.owner.get(listing)).json()["items"]
    fresh = next(item for item in items if item["destination"]["id"] == event.provider_chat_id)
    assert fresh["first_reply_sla"]["state"] == "pending"
    case.conversation_id = UUID(fresh["id"])
    async with case.base.admin.begin() as conn:
        await conn.execute(text(f"""
            UPDATE {FIRST_REPLY_CLOCKS} SET received_at=clock_timestamp()-interval '5 minutes',
                starts_at=clock_timestamp()-interval '5 minutes', due_at=clock_timestamp()-interval '4 minutes'
            WHERE tenant_id=:tenant AND account_id=:account AND conversation_id=:conversation
        """), {"tenant": case.tenant, "account": case.account_id, "conversation": case.conversation_id})
    operator = case.operators[0]
    overdue = await operator.get(listing + "&sla_overdue=true")
    assert overdue.status_code == 200
    assert overdue.json()["first_reply_sla_available"] is True
    assert [item["id"] for item in overdue.json()["items"]] == [fresh["id"]]
    assert overdue.json()["items"][0]["first_reply_sla"]["state"] == "overdue"
    view_route = f"/v1/accounts/{case.account_id}/inbox-views"
    saved = await operator.post(view_route, json={"id": str(uuid4()), "name": "Synthetic overdue", "scope": "personal",
                                                 "queue": "all", "status": "open", "sla_overdue": True})
    assert saved.status_code == 201 and saved.json()["sla_overdue"] is True
    assert (await operator.get(view_route)).json()["items"] == [saved.json()]

    worker = Worker(case.base.engine, case.settings)
    failed = await send(case, "failed-first-reply")
    async with tenant_session(case.base.engine, case.tenant) as session:
        row = await session.execute(select(m.messages).where(m.messages.c.id == UUID(failed["message_id"])))
        await worker.finish(session, row.mappings().one(), "failed")
    assert (await detail(case))["first_reply_sla"]["state"] == "overdue"
    accepted = await send(case, "late-first-reply")
    receipt = StatusReceipt(provider_event_id=str(uuid4()), provider_message_id="synthetic-late-provider",
        provider_chat_id=event.provider_chat_id, occurred_at=utcnow(), command_id=UUID(accepted["operation_id"]),
        status="delivered", evidence=ReceiptProof(kind="simulator_fixture", provider_status="delivered", reference="synthetic"))
    assert (await ingest_event(case.base.engine, case.settings, grant["token"], receipt))["state"] == "processed"
    late = saved_clock((await detail(case))["first_reply_sla"])
    assert late["state"] == "missed" and datetime.fromisoformat(late["answered_at"]) > datetime.fromisoformat(late["due_at"])
    assert (await ingest_event(case.base.engine, case.settings, grant["token"], receipt))["duplicate"]
    assert saved_clock((await detail(case))["first_reply_sla"]) == late
    assert (await operator.get(listing + "&sla_overdue=true")).json()["items"] == []
