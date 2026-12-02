"""Private subscriptions track only newly persisted live inbound messages."""
from uuid import uuid4

from sqlalchemy import update

from messenger_platform_api import models as m
from messenger_platform_api.db import tenant_session
from messenger_platform_api.security import utcnow
from test_identity import identity_case as _identity_case
from test_inbox_attention import connector, incoming, send
from test_inbox_control import control_case as _control_case
from test_postgres import db_case as _db_case

control_case = _control_case
identity_case = _identity_case
db_case = _db_case


async def test_follows_are_personal_durable_and_track_unseen_live_inbound(control_case):
    case = control_case
    first, second = case.operators
    grant = await connector(case)
    original = await incoming(case, grant)
    base = f"/v1/accounts/{case.account_id}/inbox-follows"
    subscription = f"{base}/{case.conversation_id}"
    thread = f"/v1/conversations/{case.conversation_id}"

    assert (await first.get(f"/v1/conversations?account_id={case.account_id}")).json()["follows_available"] is True
    assert (await first.get(thread)).json()["following"] is False
    assert (await first.put(subscription, headers={"X-CSRF-Token": "bad"})).status_code == 403
    assert (await first.put(subscription)).status_code == 204
    await case.login(first, case.operator_emails[0])
    assert (await first.get(thread)).json()["following"] is True
    assert (await second.get(thread)).json()["following"] is False
    baseline = (await first.get(base)).json()["items"]
    assert len(baseline) == 1 and baseline[0]["id"] == str(case.conversation_id)
    assert baseline[0]["last_inbound_message_id"] == str(original["id"])
    assert baseline[0]["unseen"] is False
    assert (await second.get(base)).json() == {"items": []}
    assert (await second.delete(subscription)).status_code == 204
    assert (await first.get(base)).json()["items"] == baseline
    assert (await first.get(f"/v1/accounts/{uuid4()}/inbox-follows")).status_code == 404
    assert (await case.owner.put(f"{base}/{uuid4()}")).status_code == 404

    await incoming(case, grant, source="history_import")
    await send(case, "follow-outbound")
    assert (await first.get(base)).json()["items"] == baseline
    unseen = await incoming(case, grant)
    assert (await first.put(subscription)).status_code == 204
    item = (await first.get(base)).json()["items"][0]
    assert item["unseen"] is True and item["last_inbound_message_id"] == str(unseen["id"])
    assert set(item) == {"id", "destination", "unseen", "last_inbound_message_id", "last_inbound_at"}

    async def mark(client, message):
        response = await client.post(f"{thread}/seen", json={"incoming_sequence": message["conversation_sequence"]})
        assert response.status_code == 200
        return response.json()["attention"]

    await mark(second, unseen)
    await mark(first, original)
    assert (await first.get(base)).json()["items"][0]["unseen"] is True
    state = await mark(first, unseen)
    assert not state["unread"] and state["needs_reply"]
    assert (await first.get(base)).json()["items"][0]["unseen"] is False

    await incoming(case, grant)
    async with tenant_session(case.base.engine, case.tenant) as session:
        membership = update(m.memberships).where(m.memberships.c.id == case.operator_memberships[0])
        await session.execute(membership.values(revoked_at=utcnow()))
        await session.execute(membership.values(revoked_at=None, access_generation=m.memberships.c.access_generation + 1))
    assert (await first.get(base)).json() == {"items": []}
    assert (await first.get(thread)).json()["following"] is False
    assert (await first.put(subscription)).status_code == 204
    assert (await first.get(base)).json()["items"][0]["unseen"] is False
    assert (await first.delete(subscription)).status_code == 204
    assert (await first.delete(subscription)).status_code == 204
    assert (await first.get(base)).json() == {"items": []}
