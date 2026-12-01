"""Saved view ownership and account scope on real PostgreSQL."""
from uuid import uuid4

from test_identity import identity_case as _identity_case
from test_inbox_control import control_case as _control_case
from test_postgres import db_case as _db_case

control_case = _control_case
identity_case = _identity_case
db_case = _db_case


async def test_personal_and_team_views_are_durable_and_role_scoped(control_case):
    case = control_case
    path = f"/v1/accounts/{case.account_id}/inbox-views"
    first, second = case.operators
    filters = {"queue": "mine", "status": "open", "sort": "oldest", "needs_reply": True}
    private = {"id": str(uuid4()), "name": "  My unanswered  ", "scope": "personal", **filters}
    shared = {"id": str(uuid4()), "name": "Team unanswered", "scope": "team", **filters, "snoozed": True}
    saved = await first.post(path, json=private)
    assert saved.status_code == 201
    assert saved.json()["name"] == "My unanswered"
    assert (await first.post(path, json=private)).json() == saved.json()
    assert (await first.post(path, json={**private, "name": "Wrong replay"})).status_code == 409
    assert (await first.post(path, json=shared)).status_code == 403
    unavailable_label = {**private, "id": str(uuid4()), "label_id": str(uuid4())}
    assert (await first.post(path, json=unavailable_label)).status_code == 422
    assert (await case.owner.post(path, json=shared)).status_code == 201

    await case.login(first, case.operator_emails[0])
    own_items = (await first.get(path)).json()
    assert own_items["can_share"] is False
    assert {view["id"] for view in own_items["items"]} == {private["id"], shared["id"]}
    visible = (await second.get(path)).json()["items"]
    assert [view["id"] for view in visible] == [shared["id"]]
    assert visible[0]["snoozed"] is True
    assert visible[0]["can_delete"] is False
    assert (await second.delete(f"{path}/{shared['id']}")).status_code == 204
    assert (await second.get(path)).json()["items"] == visible
    assert (await case.owner.delete(f"{path}/{shared['id']}")).status_code == 204
    assert (await second.get(path)).json()["items"] == []
    assert (await first.delete(f"{path}/{private['id']}")).status_code == 204
    assert (await first.get(path)).json()["items"] == []
    assert (await first.get(f"/v1/accounts/{uuid4()}/inbox-views")).status_code == 404


async def test_favorites_are_private_and_retry_safe(control_case):
    case = control_case
    first, second = case.operators
    path = f"/v1/accounts/{case.account_id}/inbox-favorites"
    favorite = f"{path}/{case.conversation_id}"
    assert (await first.put(favorite)).status_code == 204
    assert (await first.put(favorite)).status_code == 204
    await case.login(first, case.operator_emails[0])
    items = (await first.get(path)).json()["items"]
    assert [row["id"] for row in items] == [str(case.conversation_id)]
    assert (await second.get(path)).json()["items"] == []
    assert (await second.delete(favorite)).status_code == 204
    assert (await first.get(path)).json()["items"] == items
    assert (await first.delete(favorite)).status_code == 204
    assert (await first.delete(favorite)).status_code == 204
    assert (await first.get(path)).json()["items"] == []
