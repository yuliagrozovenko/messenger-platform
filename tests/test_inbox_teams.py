"""Account isolation, effective rosters and manual routing assignments."""
from uuid import uuid4

from test_identity import identity_case as _identity_case
from test_inbox_attention import detail
from test_inbox_control import control, control_case as _control_case
from test_postgres import db_case as _db_case

identity_case = _identity_case
control_case = _control_case
db_case = _db_case


async def test_account_routing_teams_preserve_member_access_and_personal_assignment(control_case):
    case = control_case
    member, foreign = case.operators
    member_id, foreign_id = map(str, case.operator_memberships)
    target_account = await case.account(case.owner)
    change = await case.owner.patch(f"/v1/memberships/{foreign_id}", json={
        "role": "operator", "all_accounts": False, "account_ids": [target_account], "revoked": False,
    })
    assert change.status_code == 200
    prefix = f"/v1/accounts/{case.account_id}"
    catalog = f"{prefix}/inbox-teams"
    team = str(uuid4())
    body = {"name": "  Доставка  ", "member_ids": [member_id], "expected_version": 0}
    assert (await member.put(f"{catalog}/{team}", json=body)).status_code == 403
    assert (await case.owner.put(f"{catalog}/{team}", json={**body, "member_ids": [foreign_id]})).status_code == 422
    assert (await case.owner.put(f"{catalog}/{team}", json={**body, "member_ids": [member_id] * 2})).status_code == 422
    created = await case.owner.put(f"{catalog}/{team}", json=body)
    assert created.status_code == 200
    assert created.json() == {"id": team, "name": "Доставка", "archived": False, "version": 1,
                              "mine": False, "member_ids": [member_id]}
    duplicate = await case.owner.put(f"{catalog}/{uuid4()}", json={**body, "name": "доставка"})
    assert duplicate.status_code == 409 and duplicate.json()["error"]["code"] == "routing_team_name_conflict"
    assert (await foreign.get(catalog)).status_code == 404
    assert (await member.get(catalog)).json()["items"] == [{**created.json(), "mine": True, "member_ids": None}]
    assignees = f"{prefix}/inbox-assignees"
    first = (await case.owner.get(assignees, params={"limit": 1})).json()
    second = (await case.owner.get(assignees, params={"limit": 1, "after": first["next_after"]})).json()
    assert {row["membership_id"] for row in first["items"] + second["items"]} == {member_id, str(case.owner_membership)}
    assert not second["has_more"]

    assigned = await control(case, case.owner, "assign", assignee_membership_id=member_id)
    assert assigned.status_code == 200
    path = f"{prefix}/inbox-team-assignments/{case.conversation_id}"
    assign = {"team_id": team, "expected_version": 0}
    assert (await member.put(path, json=assign)).status_code == 403
    assert (await case.owner.put(path, json={**assign, "team_id": str(uuid4())})).status_code == 422
    result = await case.owner.put(path, json=assign)
    assert result.status_code == 200
    assert result.json()["team"] == {"id": team, "name": "Доставка", "archived": False}
    assert (await case.owner.put(path, json=assign)).status_code == 409
    read = await detail(case, member)
    assert read["assignee_membership_id"] == member_id and read["control_version"] == 2
    assert read["team_assignment"] == {"team": result.json()["team"], "version": 1, "can_assign": False}
    route = f"/v1/conversations?account_id={case.account_id}&team_id="
    assert [row["id"] for row in (await member.get(route + team)).json()["items"]] == [str(case.conversation_id)]
    assert (await member.get(route + str(uuid4()))).json()["items"] == []

    view = {"id": str(uuid4()), "name": "Доставка", "scope": "personal", "queue": "all", "team_id": team}
    saved = await member.post(f"{prefix}/inbox-views", json=view)
    assert saved.status_code == 201 and saved.json()["team_id"] == team
    archived = await case.owner.put(f"{catalog}/{team}", json={**body, "archived": True, "expected_version": 1})
    assert archived.status_code == 200
    assert (await detail(case, member))["team_assignment"]["team"]["archived"]
    assert (await case.owner.put(path, json={**assign, "expected_version": 1})).status_code == 422
    assert (await case.owner.put(path, json={"team_id": None, "expected_version": 1})).status_code == 200
    assert (await member.get(route + team)).json()["items"] == []
    assert (await detail(case, member))["assignee_membership_id"] == member_id

    revoke = {"role": "operator", "all_accounts": False, "account_ids": [str(case.account_id)], "revoked": True}
    assert (await case.owner.patch(f"/v1/memberships/{member_id}", json=revoke)).status_code == 200
    assert (await case.owner.patch(f"/v1/memberships/{member_id}", json={**revoke, "revoked": False})).status_code == 200
    assert (await case.owner.get(catalog)).json()["items"][0]["member_ids"] == []
