"""Saved contact segment filtering, versioning and account isolation."""
import asyncio
from uuid import UUID, uuid4

from sqlalchemy import insert, select, update

from messenger_platform_api import conversation_models as cm, models as m
from messenger_platform_api.db import tenant_session
from test_identity import identity_case as _identity_case
from test_inbox_control import control_case as _control_case
from test_postgres import db_case as _db_case

identity_case = _identity_case
control_case = _control_case
db_case = _db_case


async def test_segments_use_current_profiles_and_keep_members_in_account_scope(control_case):
    case = control_case
    owner = case.owner
    account = case.account_id
    other = await owner.post("/v1/accounts", json={"name": "Synthetic second account", "connector_type": "simulator"})
    assert other.status_code == 201
    other_account = UUID(other.json()["id"])
    path = f"/v1/accounts/{account}/inbox-contact-segments"
    ids = {label: uuid4() for label in ("north-a", "north-b", "south", "other")}
    async with tenant_session(case.base.engine, case.tenant) as session:
        await session.execute(insert(cm.contacts), [
            {"id": contact_id, "tenant_id": case.tenant, "account_id": other_account if label == "other" else account,
             "provider_user_id": f"synthetic-{label}", "synthetic": True,
             "identity_evidence": "requested_destination" if label == "south" else "authenticated_incoming"}
            for label, contact_id in ids.items()
        ])

    async def set_profile(label, region, version=0):
        profile_account = other_account if label == "other" else account
        route = f"/v1/accounts/{profile_account}/inbox-contact-profiles/{ids[label]}"
        result = await owner.put(route, json={"name": f"Демо {label}", "organization": "Логистика Север",
            "expected_version": version, "attributes": [{"label": "Регион", "value": region}]})
        assert result.status_code == 200

    for label in ids:
        await set_profile(label, "Юг" if label == "south" else "Сибирь")

    filters = {"organization": "  СЕВЕР ", "attribute": {"label": "регион", "value": "сибирь"},
               "identity": "authenticated_incoming", "sample": "synthetic"}
    preview = {"filters": filters, "limit": 1}
    assert (await case.operators[0].get(path)).status_code == 403
    assert (await case.operators[0].post(path + "/preview", json=preview)).status_code == 403
    assert (await owner.post(path + "/preview", json={"filters": {"attribute": {"label": "Регион"}}})).status_code == 422
    first = await owner.post(path + "/preview", json=preview)
    assert first.status_code == 200 and first.headers["Cache-Control"] == "no-store"
    page = first.json()
    assert page["account_id"] == str(account) and page["total"] == 2 and page["segment_id"] is None
    assert page["next_cursor"] is not None
    second = (await owner.post(path + "/preview", json={**preview, "cursor": page["next_cursor"]})).json()
    assert second["next_cursor"] is None and second["total"] == 2
    assert {row["id"] for row in page["items"] + second["items"]} == {str(ids["north-a"]), str(ids["north-b"])}
    assert (await owner.post(path + "/preview", json={**preview, "cursor": page["next_cursor"],
        "filters": {**filters, "query": "north-a"}})).status_code == 422
    by_id = (await owner.post(path + "/preview", json={"filters": {"query": "NORTH-B"}})).json()
    assert [row["id"] for row in by_id["items"]] == [str(ids["north-b"])]
    by_name = (await owner.post(path + "/preview", json={"filters": {"query": "дЕмО NORTH-A"}})).json()
    assert [row["id"] for row in by_name["items"]] == [str(ids["north-a"])]
    assert (await owner.post(path + "/preview", json={"filters": {**filters, "sample": "live"}})).json()["total"] == 0

    segment_id = uuid4()
    segment_path = f"{path}/{segment_id}"
    saved = {"name": "Сибирь", "filters": filters, "expected_version": 0}
    created = await owner.put(segment_path, json=saved)
    assert created.status_code == 200 and created.json()["version"] == 1
    assert created.json()["filters"]["organization"] == "СЕВЕР"
    assert (await owner.get(path)).json()["items"] == [created.json()]
    assert (await owner.put(f"{path}/{uuid4()}", json={**saved, "name": "сибирь"})).status_code == 409
    assert (await owner.put(segment_path, json=saved)).status_code == 409

    members_path = segment_path + "/members"
    stored = (await owner.get(members_path, params={"limit": 1})).json()
    assert stored["total"] == 2 and stored["segment_id"] == str(segment_id) and stored["version"] == 1
    await set_profile("north-b", "Урал", 1)
    assert (await owner.get(members_path)).json()["total"] == 1
    archive = {**saved, "archived": True, "expected_version": 1}
    race = await asyncio.gather(owner.put(segment_path, json=archive), owner.put(segment_path, json=archive))
    assert sorted(response.status_code for response in race) == [200, 409]
    archived = (await owner.get(path)).json()["items"][0]
    assert archived["archived_at"] and archived["version"] == 2
    assert (await owner.get(members_path, params={"cursor": stored["next_cursor"]})).status_code == 422
    restored = await owner.put(segment_path, json={**saved, "expected_version": 2})
    assert restored.status_code == 200 and restored.json()["archived_at"] is None
    assert (await owner.get(members_path.replace(str(account), str(other_account)))).status_code == 409

    async with case.base.admin.begin() as conn:
        await conn.execute(update(m.memberships).where(m.memberships.c.id == case.operator_memberships[0])
            .values(role="supervisor"))
    supervisor = case.operators[0]
    assert (await supervisor.get(members_path)).json()["total"] == 1
    assert (await supervisor.get(path.replace(str(account), str(other_account)))).status_code == 404
    async with tenant_session(case.base.engine, case.tenant) as session:
        actions = (await session.execute(select(m.audit.c.action).where(m.audit.c.object_id == segment_id))).scalars().all()
    assert set(actions) == {"contact_segment.created", "contact_segment.archived", "contact_segment.restored"}
