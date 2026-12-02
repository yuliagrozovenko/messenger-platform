"""Consent history and current campaign audience predicates on PostgreSQL."""
import asyncio
from uuid import UUID, uuid4

import pytest
from sqlalchemy import insert, select, text
from sqlalchemy.exc import DBAPIError

from messenger_platform_api import conversation_models as cm, models as m
from messenger_platform_api.db import tenant_session
from messenger_platform_api.inbox_views_schema import CONTACT_CONSENTS
from test_identity import identity_case as _identity_case
from test_inbox_control import control_case as _control_case
from test_postgres import db_case as _db_case

identity_case = _identity_case
control_case = _control_case
db_case = _db_case


async def test_consent_evidence_is_scoped_immutable_and_updates_saved_audiences(control_case):
    case = control_case
    owner = case.owner
    account = case.account_id
    other_result = await owner.post("/v1/accounts", json={"name": "Synthetic second account", "connector_type": "simulator"})
    assert other_result.status_code == 201
    other_account = UUID(other_result.json()["id"])
    contact, other_contact = uuid4(), uuid4()
    async with tenant_session(case.base.engine, case.tenant) as session:
        await session.execute(insert(cm.contacts), [
            {"id": identifier, "tenant_id": case.tenant, "account_id": scoped_account,
             "provider_user_id": "synthetic-contact", "synthetic": True}
            for identifier, scoped_account in ((contact, account), (other_contact, other_account))
        ])

    path = f"/v1/accounts/{account}/inbox-contact-consent/{contact}"
    other_path = f"/v1/accounts/{other_account}/inbox-contact-consent/{other_contact}"
    segments_path = f"/v1/accounts/{account}/inbox-contact-segments"
    segment_path = f"{segments_path}/{uuid4()}"
    filters = {"consent": "granted", "sample": "synthetic"}
    granted = {"expected_version": 0, "status": "granted", "source": "form", "reference": "  synthetic-form-17  "}
    empty = (await owner.get(path)).json()
    assert empty == {"contact_id": str(contact), "current": {"version": 0, "status": "unknown", "source": None,
                      "reference": None, "recorded_at": None}, "history": []}
    assert (await case.operators[0].get(path)).status_code == 403
    assert (await case.operators[0].put(path, json=granted)).status_code == 403
    assert (await owner.get(path.replace(str(contact), str(other_contact)))).status_code == 404
    assert (await owner.put(path, json={**granted, "reference": None})).status_code == 422
    assert (await owner.put(path, json={**granted, "source": None})).status_code == 422
    initial = (await owner.post(segments_path + "/preview", json={"filters": {}})).json()
    assert initial["consent_available"] and initial["with_consent"] == 0
    assert initial["items"][0]["consent"] == "unknown"
    segment = await owner.put(segment_path, json={"name": "Synthetic agreed audience",
        "filters": filters, "expected_version": 0})
    assert segment.status_code == 200 and segment.json()["filters"] == {
        "query": "", "organization": "", "attribute": None, "identity": None, **filters}

    race = await asyncio.gather(owner.put(path, json=granted), owner.put(path, json=granted))
    assert sorted(response.status_code for response in race) == [200, 409]
    latest = (await owner.get(path)).json()
    assert latest["current"]["reference"] == "synthetic-form-17" and latest["current"]["version"] == 1
    assert latest["current"]["status"] == "granted" and latest["history"] == [latest["current"]]
    assert (await owner.put(other_path, json=granted)).status_code == 200
    audience = (await owner.get(segment_path + "/members")).json()
    assert audience["total"] == audience["with_consent"] == 1
    assert audience["items"][0]["id"] == str(contact) and audience["items"][0]["consent"] == "granted"
    assert "reference" not in audience["items"][0] and "source" not in audience["items"][0]

    withdrawn = await owner.put(path, json={"expected_version": 1, "status": "withdrawn"})
    assert withdrawn.status_code == 200 and withdrawn.json()["current"]["status"] == "withdrawn"
    assert (await owner.get(segment_path + "/members")).json()["total"] == 0
    after = (await owner.post(segments_path + "/preview", json={"filters": {"consent": "withdrawn"}})).json()
    assert after["total"] == 1 and after["with_consent"] == 0 and after["items"][0]["consent"] == "withdrawn"
    grant_again = await owner.put(path, json={**granted, "expected_version": 2, "reference": "synthetic-form-19"})
    assert grant_again.status_code == 200
    assert [row["status"] for row in grant_again.json()["history"]] == ["granted", "withdrawn", "granted"]
    assert (await owner.get(segment_path + "/members")).json()["with_consent"] == 1

    with pytest.raises(DBAPIError):
        async with tenant_session(case.base.engine, case.tenant) as session:
            await session.execute(text("SELECT set_config('app.contact_consent_account', :account, true)"),
                                  {"account": str(account)})
            await session.execute(text(f"UPDATE {CONTACT_CONSENTS} SET reference='changed' WHERE contact_id=:contact"),
                                  {"contact": contact})
    async with tenant_session(case.base.engine, case.tenant) as session:
        actions = (await session.execute(select(m.audit.c.action).where(m.audit.c.object_id == contact))).scalars().all()
    assert sorted(actions) == ["contact_consent.granted", "contact_consent.granted", "contact_consent.withdrawn"]
