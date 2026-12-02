"""Opt-in live routing, limits, original-provider replay and manual fences."""
import asyncio
from uuid import uuid4

from sqlalchemy import select, text

from messenger_platform_api import conversation_models as cm, models as m
from messenger_platform_api.db import tenant_session
from messenger_platform_api.inbox_views_schema import ROUTING_OPERATORS
from messenger_platform_api.provider_inbox import IncomingText, ingest_event
from messenger_platform_api.security import utcnow
from test_identity import identity_case as _identity_case
from test_inbox_attention import connector
from test_inbox_control import control_case as _control_case
from test_postgres import db_case as _db_case

identity_case = _identity_case
control_case = _control_case
db_case = _db_case


def event(chat, *, source="live"):
    identifier = str(uuid4())
    return IncomingText(provider_event_id=identifier, provider_message_id=identifier, provider_chat_id=chat,
        occurred_at=utcnow(), text="Synthetic routing request", source=source)


async def test_live_routing_respects_capacity_replay_and_operator_choice(control_case):
    case = control_case
    operators = [str(identifier) for identifier in case.operator_memberships]
    account_path = f"/v1/accounts/{case.account_id}"
    routing = account_path + "/inbox-auto-routing"
    team = str(uuid4())
    created = await case.owner.put(f"{account_path}/inbox-teams/{team}",
        json={"name": "Доставка", "member_ids": operators, "expected_version": 0})
    assert created.status_code == 200
    initial = {"available": True, "capacity": 1, "expected_version": 0}
    for operator in case.operators:
        updated = await operator.put(routing + "/availability", json=initial)
        assert updated.status_code == 200 and updated.json()["available_until"]
        assert updated.json()["occupied"] == 0
    settings = {"enabled": True, "default_team_id": team, "expected_version": 0}
    assert (await case.operators[0].put(routing + "/settings", json=settings)).status_code == 403
    assert (await case.owner.put(routing + "/settings", json={**settings, "default_team_id": str(uuid4())})).status_code == 422
    grant = await connector(case)

    async def push(value):
        return await ingest_event(case.base.engine, case.settings, grant["token"], value)

    async def conversations():
        result = await case.owner.get(f"/v1/conversations?account_id={case.account_id}&queue=all")
        return {row["destination"]["id"]: row for row in result.json()["items"]}

    await push(event("disabled-routing"))
    manual = (await conversations())["disabled-routing"]
    assert manual["team_assignment"]["team"] is None
    for version, action in enumerate(("claim", "takeover", "release"), start=1):
        response = await case.owner.post(f"/v1/conversations/{manual['id']}/{action}",
            headers={"Idempotency-Key": f"manual-routing-{action}"}, json={"expected_control_version": version})
        assert response.status_code == 200
    assert (await case.owner.put(routing + "/settings", json=settings)).status_code == 200
    assert (await case.owner.put(routing + "/settings", json=settings)).status_code == 409
    await push(event("disabled-routing"))
    manual = (await conversations())["disabled-routing"]
    assert manual["control_mode"] == "manual" and manual["assignee_membership_id"] is None
    assert manual["team_assignment"]["team"] is None
    await push(event("historical-routing", source="history_import"))
    historical = (await conversations())["historical-routing"]
    assert historical["assignee_membership_id"] is None and historical["team_assignment"]["team"] is None

    live = [event(f"live-routing-{index}") for index in range(3)]
    results = await asyncio.gather(*(push(value) for value in live))
    assert all(result["state"] == "processed" for result in results)
    rows = await conversations()
    live_rows = [rows[value.provider_chat_id] for value in live]
    assert {row["assignee_membership_id"] for row in live_rows} == {*operators, None}
    assert all(row["team_assignment"]["team"]["id"] == team for row in live_rows)
    duplicate = await push(live[0])
    assert duplicate["duplicate"] and duplicate["message_id"] == results[0]["message_id"]
    assert await conversations() == rows
    for operator in case.operators:
        assert (await operator.get(routing)).json()["availability"]["occupied"] == 1

    future_owner = operators[0]
    owned = next(row for row in live_rows if row["assignee_membership_id"] == future_owner)
    paused = await case.operators[1].put(routing + "/availability",
        json={"available": False, "capacity": 1, "expected_version": 1})
    assert paused.status_code == 200 and paused.json()["available_until"] is None
    await push(event(owned["destination"]["id"]))
    assert (await conversations())[owned["destination"]["id"]]["assignee_membership_id"] == future_owner
    closed = await case.owner.patch(f"/v1/conversations/{owned['id']}/status",
        headers={"Idempotency-Key": "close-routing-fixture"}, json={"status": "resolved", "expected_control_version": 2})
    assert closed.status_code == 200

    # A manually selected team takes precedence over the account default.
    alternate = str(uuid4())
    assert (await case.owner.put(f"{account_path}/inbox-teams/{alternate}",
        json={"name": "Вторая линия", "member_ids": [operators[1]], "expected_version": 0})).status_code == 200
    waiting = next(row for row in live_rows if row["assignee_membership_id"] is None)
    changed = await case.owner.put(f"{account_path}/inbox-team-assignments/{waiting['id']}",
        json={"team_id": alternate, "expected_version": waiting["team_assignment"]["version"]})
    assert changed.status_code == 200
    await push(event(waiting["destination"]["id"]))
    assert (await conversations())[waiting["destination"]["id"]]["assignee_membership_id"] is None
    await push(event("new-on-default-team"))
    reassigned = (await conversations())["new-on-default-team"]
    assert reassigned["assignee_membership_id"] == future_owner
    assert (await case.owner.patch(f"/v1/conversations/{reassigned['id']}/status",
        headers={"Idempotency-Key": "clear-capacity-fixture"},
        json={"status": "resolved", "expected_control_version": 2})).status_code == 200

    # Expiry affects eligibility and the operator's displayed state.
    async with case.base.admin.begin() as connection:
        await connection.execute(text(f"""
            UPDATE {ROUTING_OPERATORS} SET available_until=clock_timestamp()-interval '1 second'
            WHERE tenant_id=:tenant AND account_id=:account AND membership_id=:member
        """), {"tenant": case.tenant, "account": case.account_id, "member": case.operator_memberships[0]})
    availability = (await case.operators[0].get(routing)).json()["availability"]
    assert availability["available_until"] is None and availability["occupied"] == 0
    await push(event("after-availability-expired"))
    assert (await conversations())["after-availability-expired"]["assignee_membership_id"] is None
    async with tenant_session(case.base.engine, case.tenant) as session:
        records = (await session.execute(select(m.audit.c.object_id)
            .where(m.audit.c.action == "conversation.auto_assigned"))).scalars().all()
        memberships = (await session.execute(select(cm.conversations.c.assignee_membership_id)
            .where(cm.conversations.c.id.in_(records)))).scalars().all()
    assert len(records) == len(set(records)) == 3 and {str(identifier) for identifier in memberships} == set(operators)
