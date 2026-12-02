"""Time, new inbound messages and resolution return a snoozed thread to normal."""
from datetime import timedelta

from sqlalchemy import text

from messenger_platform_api.inbox_views_schema import SNOOZES
from messenger_platform_api.security import utcnow
from test_identity import identity_case as _identity_case
from test_inbox_attention import connector, detail, incoming
from test_inbox_control import control, control_case as _control_case
from test_postgres import db_case as _db_case

identity_case = _identity_case
control_case = _control_case
db_case = _db_case


async def test_snooze_ownership_queues_and_wake_conditions(control_case):
    case = control_case
    operator, observer = case.operators
    path = f"/v1/accounts/{case.account_id}/inbox-snoozes/{case.conversation_id}"
    listing = f"/v1/conversations?account_id={case.account_id}&status=open"
    grant = await connector(case)
    first = await incoming(case, grant)
    wake_at = (utcnow() + timedelta(hours=1)).isoformat()
    initial = {"until": wake_at, "expected_version": 0, "expected_inbound_sequence": first["conversation_sequence"]}
    assert (await detail(case, operator))["snooze"] == {"until": None, "version": 0, "can_edit": False}
    assert (await operator.put(path, json=initial)).status_code == 409
    assigned = await control(case, case.owner, "assign", assignee_membership_id=str(case.operator_memberships[0]))
    assert assigned.status_code == 200
    assert (await operator.put(path, json={**initial, "until": "2026-01-01T10:00:00"})).status_code == 422
    past = (utcnow() - timedelta(hours=1)).isoformat()
    assert (await operator.put(path, json={**initial, "until": past})).status_code == 422

    saved = await operator.put(path, json=initial)
    assert saved.status_code == 200
    assert saved.json()["version"] == 1
    assert (await case.owner.put(path, json=initial)).json()["error"]["code"] == "snooze_version_conflict"
    assert (await observer.get(listing)).json()["items"] == []
    snoozed = (await observer.get(listing + "&snoozed=true")).json()["items"]
    assert [row["id"] for row in snoozed] == [str(case.conversation_id)]
    assert snoozed[0]["snooze"] == {"until": wake_at, "version": 1, "can_edit": False}

    await incoming(case, grant, source="history_import")
    assert (await detail(case, observer))["snooze"]["until"] == wake_at
    new = await incoming(case, grant)
    assert (await detail(case, observer))["snooze"]["until"] is None
    assert (await observer.get(listing + "&snoozed=true")).json()["items"] == []
    assert len((await observer.get(listing)).json()["items"]) == 1
    stale = await operator.put(path, json={**initial, "expected_version": 1})
    assert stale.status_code == 409 and stale.json()["error"]["code"] == "snooze_incoming_changed"
    latest = {**initial, "expected_inbound_sequence": new["conversation_sequence"]}

    # Advance only this owned test deadline. Queue membership is computed by PostgreSQL time.
    assert (await operator.put(path, json={**latest, "expected_version": 1})).status_code == 200
    async with case.base.admin.begin() as connection:
        await connection.execute(text(f"""
            UPDATE {SNOOZES} SET wake_at=clock_timestamp()-interval '1 second'
            WHERE tenant_id=:tenant AND account_id=:account AND conversation_id=:conversation
        """), {"tenant": case.tenant, "account": case.account_id, "conversation": case.conversation_id})
    assert (await observer.get(listing + "&snoozed=true")).json()["items"] == []
    assert len((await observer.get(listing)).json()["items"]) == 1

    assert (await operator.put(path, json={**latest, "expected_version": 2})).status_code == 200
    resumed = await operator.put(path, json={**latest, "expected_version": 3, "until": None})
    assert resumed.status_code == 200 and resumed.json()["until"] is None
    assert (await operator.put(path, json={**latest, "expected_version": 4})).status_code == 200
    assert (await control(case, case.owner, "status", version=2, status="resolved")).status_code == 200
    assert (await control(case, case.owner, "status", version=3, status="open")).status_code == 200
    assert (await detail(case, observer))["snooze"] == {"until": None, "version": 6, "can_edit": False}
