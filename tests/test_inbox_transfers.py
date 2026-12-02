"""Transfer authorization, preserved history and ordered cross-account locks."""
import asyncio
from uuid import uuid4

from sqlalchemy import insert

from messenger_platform_api import conversation_models as cm
from messenger_platform_api.db import tenant_session
from test_identity import identity_case as _identity_case
from test_inbox_attention import connector, detail, incoming
from test_inbox_control import control_case as _control_case
from test_postgres import db_case as _db_case

identity_case = _identity_case
control_case = _control_case
db_case = _db_case


async def new_target(case):
    account, identifier = await case.account(case.owner), uuid4()
    async with tenant_session(case.base.engine, case.tenant) as session:
        await session.execute(insert(cm.conversations).values(id=identifier, tenant_id=case.tenant,
            account_id=account, destination_kind="chat", destination_id="synthetic-transfer-target", synthetic=True))
    return account, identifier


def intent(target_account, target, incoming_sequence=0):
    return {"id": str(uuid4()), "target_account_id": str(target_account), "target_id": str(target),
            "source_version": 1, "source_inbound_sequence": incoming_sequence, "target_version": 1}


async def test_transfer_requires_both_accounts_and_protects_source_history(control_case):
    case = control_case
    target_account, target = await new_target(case)
    original_user, target_user = case.operators
    for member, role, account in ((case.operator_memberships[0], "supervisor", case.account_id),
                                 (case.operator_memberships[1], "operator", target_account)):
        access = await case.owner.patch(f"/v1/memberships/{member}",
            json={"role": role, "all_accounts": False, "account_ids": [str(account)], "revoked": False})
        assert access.status_code == 200
    grant = await connector(case)
    original = await incoming(case, grant)
    body = intent(target_account, target, original["conversation_sequence"])
    url = f"/v1/accounts/{case.account_id}/inbox-transfers/{case.conversation_id}"
    choices = f"/v1/accounts/{case.account_id}/inbox-transfer-targets/{case.conversation_id}"
    source_timeline = f"/v1/conversations/{case.conversation_id}/messages"
    target_detail = f"/v1/conversations/{target}"
    sources = f"/v1/accounts/{target_account}/inbox-transfers/{target}/sources"
    unassigned = f"/v1/conversations?account_id={target_account}&queue=unassigned&status=open"
    assert (await original_user.get(choices, params={"target_account_id": target_account})).status_code == 404
    assert (await original_user.post(url, json=body)).status_code == 404
    assert (await case.owner.post(url, json={**body, "target_account_id": str(case.account_id)})).status_code == 422
    assert (await case.owner.post(url, json={**body, "source_inbound_sequence": 0})).status_code == 409
    assert (await target_user.get(unassigned)).json()["items"] == []
    assert (await case.owner.get(choices, params={"target_account_id": target_account})).json()["items"][0]["id"] == str(target)

    committed = await case.owner.post(url, json=body)
    assert committed.status_code == 201
    assert (await case.owner.post(url, json=body)).json() == committed.json()
    source_view = await detail(case, original_user)
    assert source_view["status"] == "resolved" and source_view["transfer"]["sent"]
    assert source_view["transfer"]["target"] is None
    assert (await detail(case))["transfer"]["target"] == {"account_id": target_account, "id": str(target)}
    assert (await target_user.get(source_timeline)).status_code == 404
    assert (await target_user.get(target_detail + "/messages")).json()["items"] == []
    assert [row["message_id"] for row in (await original_user.get(source_timeline)).json()["items"]] == [str(original["id"])]
    received = (await target_user.get(target_detail)).json()["transfer"]
    assert received == {"received": True, "has_visible_sources": False, "sent": False, "target": None,
                         "can_transfer": False}
    assert (await target_user.get(sources)).json() == {"items": [], "next_cursor": None}
    assert (await case.owner.get(sources)).json()["items"] == [{
        "account_id": str(case.account_id), "id": str(case.conversation_id),
    }]
    listed = (await target_user.get(unassigned)).json()["items"]
    assert len(listed) == 1 and listed[0]["id"] == str(target) and listed[0]["transfer_received"]

    latest = await incoming(case, grant)
    reopened = await detail(case, original_user)
    assert reopened["status"] == "open" and not reopened["transfer"]["sent"]
    assert reopened["last_message"]["message_id"] == str(latest["id"])
    assert not (await target_user.get(target_detail)).json()["transfer"]["received"]
    assert (await case.owner.post(url, json=body)).json() == committed.json()


async def test_opposite_transfers_serialize_without_deadlock(control_case):
    case = control_case
    target_account, target = await new_target(case)
    forward = f"/v1/accounts/{case.account_id}/inbox-transfers/{case.conversation_id}"
    backward = f"/v1/accounts/{target_account}/inbox-transfers/{target}"
    results = await asyncio.wait_for(asyncio.gather(
        case.owner.post(forward, json=intent(target_account, target)),
        case.owner.post(backward, json=intent(case.account_id, case.conversation_id)),
    ), 10)
    assert sorted(response.status_code for response in results) == [201, 409]
