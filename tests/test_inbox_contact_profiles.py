"""Contact profile isolation and optimistic writes on PostgreSQL."""
import asyncio
from uuid import uuid4

from sqlalchemy import insert

from messenger_platform_api import conversation_models as cm
from messenger_platform_api.db import tenant_session
from test_identity import identity_case as _identity_case
from test_inbox_control import control_case as _control_case
from test_postgres import db_case as _db_case

identity_case = _identity_case
control_case = _control_case
db_case = _db_case


async def test_contact_profile_is_account_scoped_and_version_checked(control_case):
    case = control_case
    contact = uuid4()
    async with tenant_session(case.base.engine, case.tenant) as session:
        await session.execute(insert(cm.contacts).values(id=contact, tenant_id=case.tenant,
            account_id=case.account_id, provider_user_id="profile-fixture", synthetic=True))
    path = f"/v1/accounts/{case.account_id}/inbox-contact-profiles/{contact}"
    initial = await case.owner.get(path)
    assert initial.status_code == 200 and initial.json()["version"] == 0
    body = {"name": "  Test customer  ", "organization": "Test organization", "expected_version": 0}
    assert (await case.operators[0].put(path, json=body)).status_code == 403
    attributes = [{"label": " Регион ", "value": " Сибирь "}, {"label": "Сегмент", "value": "Демо"}]
    duplicate = [{"label": "Регион", "value": "Один"}, {"label": "регион ", "value": "Два"}]
    assert (await case.owner.put(path, json={**body, "attributes": duplicate})).status_code == 422
    assert (await case.owner.put(path, json={**body, "attributes": attributes * 5})).status_code == 422
    result = await case.owner.put(path, json={**body, "attributes": attributes})
    assert result.status_code == 200
    assert result.json() == {"contact_id": str(contact), "name": "Test customer",
        "organization": "Test organization", "version": 1, "can_edit": True,
        "attributes": [{"label": "Регион", "value": "Сибирь"}, {"label": "Сегмент", "value": "Демо"}]}
    assert (await case.owner.put(path, json=body)).status_code == 409
    await case.login(case.operators[0], case.operator_emails[0])
    assert (await case.operators[0].get(path)).json() == {**result.json(), "can_edit": False}
    assert (await case.owner.get(path.replace(str(contact), str(uuid4())))).status_code == 404

    # Two authenticated edits from the same base version must not both commit.
    changes = [{**body, "name": name, "expected_version": 1} for name in ("First update", "Second update")]
    responses = await asyncio.gather(*(case.owner.put(path, json=change) for change in changes))
    assert sorted(response.status_code for response in responses) == [200, 409]
    latest = (await case.owner.get(path)).json()
    assert latest["version"] == 2
    assert latest["name"] == next(response.json()["name"] for response in responses if response.status_code == 200)

    assert latest["attributes"] == result.json()["attributes"]
    cleared = await case.owner.put(path, json={**body, "expected_version": 2, "attributes": []})
    assert cleared.status_code == 200 and cleared.json()["attributes"] == []
