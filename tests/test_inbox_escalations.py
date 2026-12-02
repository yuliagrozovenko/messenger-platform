"""Exercise SLA escalation through the normal account and worker boundaries."""
import asyncio
from datetime import timedelta
from uuid import UUID, uuid4

from sqlalchemy import select, text

from messenger_platform_api import models as m
from messenger_platform_api.db import tenant_session
from messenger_platform_api.inbox_views_schema import ESCALATIONS, FIRST_REPLY_CLOCKS
from messenger_platform_api.provider_inbox import ingest_event
from messenger_platform_api.security import utcnow
from messenger_platform_jobs.worker import Worker
from test_identity import identity_case as _identity_case
from test_inbox_attention import connector, detail, incoming, send
from test_inbox_auto_routing import event
from test_inbox_control import control, control_case as _control_case
from test_postgres import db_case as _db_case

identity_case = _identity_case
control_case = _control_case
db_case = _db_case


async def test_sla_escalation_is_durable_scoped_and_respects_conversation_control(control_case):
    case = control_case
    root = f"/v1/accounts/{case.account_id}"
    route = root + "/inbox-first-reply/escalation"
    driver = case.owner
    operator = case.operators[0]
    grant = await connector(case)
    original_id = case.conversation_id
    team = str(uuid4())
    team_route = f"{root}/inbox-teams/{team}"
    team_payload = {"name": "Вторая линия", "member_ids": [], "expected_version": 0}
    assert (await driver.put(team_route, json=team_payload)).status_code == 200
    target = {"team_id": team, "delay_minutes": 60, "expected_version": 0}
    assert (await operator.get(route)).json() == {"team_id": None, "delay_minutes": 0, "version": 0, "can_manage": False}
    assert (await operator.put(route, json=target)).status_code == 403
    assert (await operator.get(f"/v1/accounts/{uuid4()}/inbox-first-reply/escalation")).status_code == 404
    assert (await driver.put(route, json={**target, "team_id": str(uuid4())})).status_code == 422
    assert (await driver.put(route, json={**target, "delay_minutes": True})).status_code == 422
    assert (await driver.put(route, json=target)).status_code == 200
    assert (await driver.put(route, json=target)).status_code == 409
    assert (await driver.put(root + "/inbox-first-reply", json={"working_minutes": 1, "expected_version": 0})).status_code == 200

    await incoming(case, grant)
    chats = ["synthetic-pending", "synthetic-manual", "synthetic-resolved", "synthetic-snoozed", "synthetic-answered"]
    for chat in chats:
        await ingest_event(case.base.engine, case.settings, grant["token"], event(chat))
    listing = f"/v1/conversations?account_id={case.account_id}&queue=all"
    rows = (await driver.get(listing)).json()["items"]
    identifiers = {row["destination"]["id"]: UUID(row["id"]) for row in rows}
    assert (await control(case, driver, "assign", assignee_membership_id=str(case.operator_memberships[0]))).status_code == 200
    assert (await driver.put(f"{root}/inbox-priorities/{original_id}",
        json={"priority": "urgent", "expected_version": 0})).status_code == 200
    case.conversation_id = identifiers["synthetic-manual"]
    assert (await control(case, driver, "claim")).status_code == 200
    assert (await control(case, driver, "takeover", version=2)).status_code == 200
    case.conversation_id = identifiers["synthetic-resolved"]
    assert (await control(case, driver, "status", status="resolved")).status_code == 200
    snoozed_id = identifiers["synthetic-snoozed"]
    wake = (utcnow() + timedelta(hours=1)).isoformat()
    snoozed = await driver.put(f"{root}/inbox-snoozes/{snoozed_id}", json={"until": wake,
        "expected_version": 0, "expected_inbound_sequence": 1})
    assert snoozed.status_code == 200
    case.conversation_id = identifiers["synthetic-answered"]
    await send(case, "answer-before-escalation")
    assert await Worker(case.base.engine, case.settings).process_one(case.tenant)

    async with case.base.admin.begin() as conn:
        await conn.execute(text(f"""
            UPDATE {FIRST_REPLY_CLOCKS} SET received_at=statement_timestamp()-interval '5 minutes',
                starts_at=statement_timestamp()-interval '5 minutes',
                due_at=CASE WHEN conversation_id=:pending THEN statement_timestamp()+interval '1 hour'
                    ELSE statement_timestamp()-interval '4 minutes' END
            WHERE tenant_id=:tenant AND account_id=:account
        """), {"tenant": case.tenant, "account": case.account_id, "pending": identifiers["synthetic-pending"]})

    async def turn():
        return await Worker(case.base.engine, case.settings).maintain_first_reply(case.tenant)

    assert not await turn()
    assert (await driver.put(route, json={**target, "delay_minutes": 0, "expected_version": 1})).status_code == 200
    archive = {**team_payload, "archived": True, "expected_version": 1}
    assert (await driver.put(team_route, json=archive)).status_code == 200
    assert not await turn()
    assert (await driver.put(route, json={**target, "expected_version": 2})).status_code == 422
    assert (await driver.put(team_route, json={**team_payload, "expected_version": 2})).status_code == 200
    assert sorted(await asyncio.gather(turn(), turn())) == [False, True]
    assert not await turn()
    case.conversation_id = original_id
    escalated = await detail(case, operator)
    assert escalated["assignee_membership_id"] == str(case.operator_memberships[0])
    assert escalated["control_version"] == 2 and escalated["priority"]["value"] == "urgent"
    assert escalated["team_assignment"]["team"]["id"] == team
    assert escalated["first_reply_sla"]["escalation"]["team_name"] == team_payload["name"]
    assert (await driver.put(team_route, json={**team_payload, "name": "Команда контроля", "expected_version": 3})).status_code == 200
    assert (await detail(case))["first_reply_sla"]["escalation"] == escalated["first_reply_sla"]["escalation"]
    listed = (await operator.get(listing + f"&team_id={team}")).json()["items"]
    assert [row["id"] for row in listed] == [str(original_id)]
    for chat in chats:
        case.conversation_id = identifiers[chat]
        current = await detail(case)
        assert "escalation" not in current["first_reply_sla"]
        assert current["team_assignment"]["team"] is None

    case.conversation_id = snoozed_id
    assert (await driver.put(f"{root}/inbox-snoozes/{snoozed_id}", json={"until": None,
        "expected_version": 1, "expected_inbound_sequence": 1})).status_code == 200
    assert await turn() and not await turn()
    resumed = await detail(case)
    assert resumed["priority"]["value"] == "high"
    assert resumed["first_reply_sla"]["escalation"]["team_name"] == "Команда контроля"
    async with tenant_session(case.base.engine, case.tenant) as session:
        events = (await session.execute(text(f"SELECT conversation_id, policy_version FROM {ESCALATIONS}"))).mappings()
        assert {event["conversation_id"]: event["policy_version"] for event in events} == {original_id: 2, snoozed_id: 2}
        audit = (await session.execute(select(m.audit.c.object_id).where(
            m.audit.c.action == "conversation.first_reply_escalated"))).scalars().all()
        assert sorted(audit) == sorted([original_id, snoozed_id])
