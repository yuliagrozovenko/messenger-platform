"""Shared Inbox priority permissions, persistence and concurrent updates."""
import asyncio
from uuid import uuid4

from sqlalchemy import select

from messenger_platform_api import inbox_realtime_models as rt
from messenger_platform_api.db import tenant_session
from messenger_platform_api.inbox_realtime import reload_mask
from test_identity import identity_case as _identity_case
from test_inbox_control import control_case as _control_case
from test_postgres import db_case as _db_case

identity_case = _identity_case
control_case = _control_case
db_case = _db_case


async def test_priority_is_shared_and_only_managers_can_change_it(control_case):
    case = control_case
    thread = f"/v1/conversations/{case.conversation_id}"
    path = f"/v1/accounts/{case.account_id}/inbox-priorities/{case.conversation_id}"
    initial = {"value": "normal", "version": 0, "can_edit": True}
    assert (await case.owner.get(thread)).json()["priority"] == initial
    body = {"priority": "high", "expected_version": 0}
    assert (await case.operators[0].put(path, json=body)).status_code == 403
    assert (await case.owner.put(path, json={**body, "priority": "unknown"})).status_code == 422
    assert (await case.owner.put(path, json={**body, "expected_version": False})).status_code == 422
    other_account = await case.account(case.owner)
    assert (await case.owner.put(path.replace(str(case.account_id), other_account), json=body)).status_code == 404
    assert (await case.owner.put(path.replace(str(case.conversation_id), str(uuid4())), json=body)).status_code == 404
    result = await case.owner.put(path, json=body)
    assert result.status_code == 200
    assert result.json() == {"conversation_id": str(case.conversation_id), "value": "high", "version": 1,
                             "can_edit": True}
    stale = await case.owner.put(path, json=body)
    assert stale.status_code == 409 and stale.json()["error"]["code"] == "priority_version_conflict"

    responses = await asyncio.gather(*(case.owner.put(path, json={"priority": value, "expected_version": 1})
        for value in ("low", "urgent")))
    assert sorted(response.status_code for response in responses) == [200, 409]
    saved = next(response.json() for response in responses if response.status_code == 200)
    await case.login(case.operators[0], case.operator_emails[0])
    expected = {"value": saved["value"], "version": 2, "can_edit": False}
    assert (await case.operators[0].get(thread)).json()["priority"] == expected
    listed = (await case.operators[0].get(f"/v1/conversations?account_id={case.account_id}")).json()["items"]
    assert [(item["id"], item["priority"]) for item in listed] == [(str(case.conversation_id), expected)]

    async with tenant_session(case.base.engine, case.tenant) as session:
        masks = (await session.execute(select(rt.events.c.reload_mask).where(
            rt.events.c.account_id == case.account_id))).scalars().all()
    assert masks.count(reload_mask(("list", "thread"))) == 2
