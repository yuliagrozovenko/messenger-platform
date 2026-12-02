"""Visitor feedback uses the current chat, resolution and inbound sequence."""
import asyncio
import csv
from uuid import uuid4

import httpx
from sqlalchemy import update

from messenger_platform_api import models as m
from test_identity import ORIGIN, identity_case as _identity_case
from test_inbox_control import control_case as _control_case
from test_postgres import db_case as _db_case

identity_case = _identity_case
control_case = _control_case
db_case = _db_case


async def test_guest_rating_is_opt_in_idempotent_and_counted_only_in_scope(control_case):
    case = control_case
    owner = case.owner
    created = await owner.post("/v1/accounts", json={"name": "Synthetic web chat", "connector_type": "web_chat"})
    assert created.status_code == 201
    account = created.json()["id"]
    prefix = f"/v1/accounts/{account}"
    settings = prefix + "/web-chat-feedback"
    assert (await owner.get(settings)).json() == {"available": True, "enabled": False, "version": 0}
    assert (await owner.get(f"/v1/accounts/{case.account_id}/web-chat-feedback")).status_code == 404
    async with case.base.admin.begin() as conn:
        await conn.execute(update(m.memberships).where(m.memberships.c.id == case.operator_memberships[0])
            .values(all_accounts=True, account_ids=[]))
    operator = case.operators[0]
    enable = {"enabled": True, "expected_version": 0}
    assert (await operator.get(settings)).status_code == 403
    assert (await operator.put(settings, json=enable)).status_code == 403
    assert (await owner.post(prefix + "/start")).status_code == 200
    site = (await owner.put(prefix + "/web-chat", json={"enabled": True, "expected_version": 0})).json()
    public = f"/v1/web-chat/{case.tenant}/{account}/{site['publication_id']}"
    rating_path = public + "/feedback"
    transport = httpx.ASGITransport(app=owner._transport.app)

    async with (
        httpx.AsyncClient(transport=transport, base_url=ORIGIN, headers={"Origin": ORIGIN}) as visitor,
        httpx.AsyncClient(transport=transport, base_url=ORIGIN, headers={"Origin": ORIGIN}) as other,
    ):
        assert (await other.post(rating_path, json={"resolution_id": str(uuid4()), "score": 5})).status_code == 401
        assert (await visitor.post(public + "/session")).status_code == 204
        assert (await other.post(public + "/session")).status_code == 204
        first = {"message_id": str(uuid4()), "text": "Synthetic inquiry"}
        assert (await visitor.post(public + "/messages", json=first)).status_code == 201
        assert "feedback" not in (await visitor.get(public + "/messages")).json()
        conversation = (await owner.get(f"/v1/conversations?account_id={account}")).json()["items"][0]
        thread = f"/v1/conversations/{conversation['id']}"

        async def change_status(status):
            current = (await owner.get(thread)).json()
            result = await owner.patch(thread + "/status",
                json={"expected_control_version": current["control_version"], "status": status},
                headers={"Idempotency-Key": str(uuid4())})
            assert result.status_code == 200

        await change_status("resolved")
        assert "feedback" not in (await visitor.get(public + "/messages")).json()
        assert (await owner.put(settings, json=enable)).json() == {"available": True, "enabled": True, "version": 1}
        assert (await owner.put(settings, json=enable)).status_code == 409
        offer = (await visitor.get(public + "/messages")).json()["feedback"]
        assert offer["score"] is None
        rated = {**offer, "score": 5}
        assert (await visitor.post(rating_path, json={**rated, "score": True})).status_code == 422
        assert (await visitor.post(rating_path, json={**rated, "score": 6})).status_code == 422
        assert (await visitor.post(rating_path, json=rated, headers={"Origin": "https://other.example"})).status_code == 403
        assert (await other.post(rating_path, json=rated)).status_code == 409
        assert "feedback" not in (await other.get(public + "/messages")).json()

        responses = await asyncio.gather(visitor.post(rating_path, json=rated), visitor.post(rating_path, json=rated))
        assert all(response.status_code == 200 and response.json() == rated for response in responses)
        assert (await visitor.post(rating_path, json={**rated, "score": 2})).status_code == 409
        assert (await visitor.get(public + "/messages")).json()["feedback"] == rated
        assert (await owner.put(settings, json={"enabled": False, "expected_version": 1})).status_code == 200
        assert (await visitor.post(rating_path, json=rated)).status_code == 409
        assert "feedback" not in (await visitor.get(public + "/messages")).json()
        assert (await owner.put(settings, json={"enabled": True, "expected_version": 2})).status_code == 200

        await change_status("open")
        assert "feedback" not in (await visitor.get(public + "/messages")).json()
        await change_status("resolved")
        same_inquiry = (await visitor.get(public + "/messages")).json()["feedback"]
        assert same_inquiry["resolution_id"] != rated["resolution_id"] and same_inquiry["score"] == 5
        assert (await visitor.post(rating_path, json={**same_inquiry, "score": 1})).status_code == 409
        follow_up = {"message_id": str(uuid4()), "text": "Synthetic follow-up question"}
        assert (await visitor.post(public + "/messages", json=follow_up)).status_code == 201
        assert (await owner.get(thread)).json()["status"] == "open"
        assert "feedback" not in (await visitor.get(public + "/messages")).json()
        assert (await visitor.post(rating_path, json=same_inquiry)).status_code == 409
        await change_status("resolved")
        new_offer = (await visitor.get(public + "/messages")).json()["feedback"]
        assert new_offer["score"] is None and new_offer["resolution_id"] != same_inquiry["resolution_id"]
        assert (await visitor.post(rating_path, json={**new_offer, "score": 3})).status_code == 200

        assert (await owner.put(prefix + "/web-chat", json={"enabled": False, "expected_version": 1})).status_code == 200
        assert (await visitor.get(public + "/messages")).status_code == 404
        assert (await visitor.post(rating_path, json={**new_offer, "score": 3})).status_code == 404

    filters = f"?sample=synthetic&account_id={account}"
    snapshot = await owner.get("/v1/inbox-report" + filters)
    assert snapshot.status_code == 200
    assert snapshot.json()["csat"] == {"responses": 2, "positive": 1, "average": 4.0}
    assert (await operator.get("/v1/inbox-report" + filters)).status_code == 403
    empty = {"responses": 0, "positive": 0, "average": None}
    assert (await owner.get(f"/v1/inbox-report?account_id={account}")).json()["csat"] == empty
    assert (await owner.get(f"/v1/inbox-report?sample=synthetic&account_id={case.account_id}")).json()["csat"] == empty
    exported = await owner.get("/v1/inbox-report.csv" + filters)
    assert exported.status_code == 200
    row = next(csv.DictReader(exported.content.decode("utf-8-sig").splitlines()))
    assert [row["csat_responses"], row["csat_positive"], row["csat_average"]] == ["2", "1", "4.0"]
