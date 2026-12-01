"""Ordered routing policy preview and live connector behavior on PostgreSQL."""
from datetime import timedelta
from uuid import uuid4

from sqlalchemy import select

from messenger_platform_api import models as m
from messenger_platform_api.db import tenant_session
from messenger_platform_api.inbox_calendar import default_calendar
from messenger_platform_api.provider_inbox import ingest_event
from messenger_platform_api.security import utcnow
from test_identity import identity_case as _identity_case
from test_inbox_attention import connector, detail, incoming
from test_inbox_auto_routing import event
from test_inbox_control import control_case as _control_case
from test_postgres import db_case as _db_case

identity_case = _identity_case
control_case = _control_case
db_case = _db_case


async def test_rules_preview_matches_ingress_without_rewriting_operator_choices(control_case):
    case = control_case
    root = f"/v1/accounts/{case.account_id}"
    path = root + "/inbox-routing-rules"
    owner, operator = case.owner, case.operators[0]
    grant = await connector(case)
    billing_team, default_team = str(uuid4()), str(uuid4())
    billing = {"name": "Биллинг", "member_ids": [str(case.operator_memberships[0])], "expected_version": 0}
    for team_id, payload in ((billing_team, billing), (default_team, {**billing, "name": "Приём", "member_ids": []})):
        assert (await owner.put(f"{root}/inbox-teams/{team_id}", json=payload)).status_code == 200
    assert (await owner.put(root + "/inbox-auto-routing/settings", json={"enabled": True,
        "default_team_id": default_team, "expected_version": 0})).status_code == 200
    assert (await operator.put(root + "/inbox-auto-routing/availability", json={"available": True,
        "capacity": 2, "expected_version": 0})).status_code == 200

    today = utcnow().date()
    calendar = default_calendar().model_dump(mode="json")
    calendar["exceptions"] = [
        {"date": (today+timedelta(days=offset)).isoformat(), "intervals": []} for offset in range(2)]
    assert (await owner.put(root + "/inbox-calendar", json={"calendar": calendar, "expected_version": 0})).status_code == 200
    match = {"id": str(uuid4()), "name": "Ночные счета", "enabled": True, "contains": "счёт",
             "schedule": "outside", "team_id": billing_team, "priority": "high"}
    disabled = {**match, "id": str(uuid4()), "name": "Отключено", "enabled": False, "priority": "urgent"}
    fallback = {**match, "id": str(uuid4()), "name": "Приём обращений", "contains": None, "schedule": "any",
                "team_id": None, "priority": "low"}
    rules = [disabled, match, fallback]
    draft = {"rules": rules, "expected_version": 0}
    sample = {"rules": rules, "message": "Где мой СЧЁТ?", "received_at": f"{today}T12:00:00Z"}
    assert (await operator.get(path)).status_code == 403
    assert (await operator.post(path + "/preview", json=sample)).status_code == 403
    assert (await operator.put(path, json=draft)).status_code == 403
    preview = await owner.post(path + "/preview", json=sample)
    assert preview.status_code == 200 and preview.json() == {"working_time": False, "rule_id": match["id"],
        "rule_name": match["name"], "team_name": billing["name"], "priority": "high"}
    working = await owner.post(path + "/preview", json={**sample, "received_at": f"{today+timedelta(days=2)}T12:00:00Z"})
    assert working.json()["rule_id"] == fallback["id"] and working.json()["working_time"] is True
    assert (await owner.get(path)).json() == {"rules": [], "version": 0}
    assert (await owner.put(path, json={**draft, "rules": [match, {**fallback, "name": "НОЧНЫЕ СЧЕТА"}]})).status_code == 422
    assert (await owner.put(path, json={**draft, "rules": [{**match, "team_id": str(uuid4())}]})).status_code == 422
    assert (await owner.put(path, json=draft)).json() == {"rules": rules, "version": 1}
    assert (await owner.put(path, json=draft)).status_code == 409

    async def push(value):
        return await ingest_event(case.base.engine, case.settings, grant["token"], value)

    async def listed():
        rows = (await operator.get(f"/v1/conversations?account_id={case.account_id}&queue=all")).json()["items"]
        return {row["destination"]["id"]: row for row in rows}

    original = event("new-billing").model_copy(update={"text": sample["message"], "occurred_at": utcnow()-timedelta(days=3)})
    await push(original.model_copy(update={"source": "history_import", "provider_event_id": str(uuid4()),
        "provider_message_id": str(uuid4())}))
    assert "routing_rule" not in (await listed())["new-billing"]
    await push(original)
    assert (await push(original))["duplicate"]
    routed = (await listed())["new-billing"]
    assert routed["team_assignment"]["team"]["id"] == billing_team and routed["priority"]["value"] == "high"
    assert routed["assignee_membership_id"] == str(case.operator_memberships[0])
    assert routed["routing_rule"]["name"] == match["name"] and routed["routing_rule"]["priority"] == "high"

    await incoming(case, grant, source="history_import")
    prior = str(case.conversation_id)
    assert (await owner.put(f"{root}/inbox-team-assignments/{prior}", json={"team_id": default_team,
        "expected_version": 0})).status_code == 200
    assert (await owner.put(f"{root}/inbox-priorities/{prior}", json={"priority": "urgent",
        "expected_version": 0})).status_code == 200
    chosen = event("synthetic-control-thread").model_copy(update={"text": sample["message"]})
    await push(chosen)
    preserved = await detail(case, operator)
    assert preserved["priority"]["value"] == "urgent" and preserved["team_assignment"]["team"]["id"] == default_team
    assert "routing_rule" not in preserved

    assert (await owner.put(f"{root}/inbox-teams/{billing_team}",
        json={**billing, "archived": True, "expected_version": 1})).status_code == 200
    archived = await owner.post(path + "/preview", json=sample)
    assert archived.json()["rule_id"] == fallback["id"]
    await push(event("archived-target").model_copy(update={"text": sample["message"]}))
    replacement = (await listed())["archived-target"]
    assert replacement["team_assignment"]["team"]["id"] == default_team and replacement["priority"]["value"] == "low"
    assert replacement["routing_rule"]["name"] == fallback["name"]
    assert (await owner.put(path, json={"rules": [], "expected_version": 1})).json() == {"rules": [], "version": 2}
    await push(event("new-billing"))
    assert (await listed())["new-billing"]["routing_rule"] == routed["routing_rule"]
    async with tenant_session(case.base.engine, case.tenant) as session:
        audits = (await session.execute(select(m.audit.c.object_id).where(
            m.audit.c.action == "conversation.routing_rule_applied"))).scalars().all()
        assert {str(row) for row in audits} == {routed["id"], replacement["id"]} and len(audits) == 2
