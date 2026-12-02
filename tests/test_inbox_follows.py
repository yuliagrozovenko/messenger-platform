"""Private subscriptions track only newly persisted live inbound messages."""
from dataclasses import replace
import json
from uuid import uuid4

from sqlalchemy import text, update

from messenger_platform_api import models as m
from messenger_platform_api.db import tenant_session
from messenger_platform_api.identity_mail import LocalMailTransport
from messenger_platform_api.inbox_follow_mail import FollowMailDispatcher
from messenger_platform_api.inbox_views_schema import FOLLOW_MAIL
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


async def test_follow_email_is_opt_in_private_and_fences_retries(control_case, tmp_path):
    case = control_case
    first, second = case.operators
    scope = f"/v1/accounts/{case.account_id}"
    path = scope + "/inbox-follow-mail"
    app = case.owner._transport.app
    settings = replace(app.state.settings, inbox_follow_mail_enabled=True, development_mail_dir=str(tmp_path),
                       identity_mail_transport="local")
    assert (await first.put(path, json={"enabled": True, "expected_version": 0})).status_code == 503
    app.state.settings = settings
    dispatcher = FollowMailDispatcher(case.base.engine, settings, LocalMailTransport(tmp_path, settings.environment))
    grant = await connector(case)

    async def due(*, expire=False):
        async with case.base.admin.begin() as conn:
            await conn.execute(text(f"""
                UPDATE {FOLLOW_MAIL} SET due_at=clock_timestamp(),
                    claim_expires_at=CASE WHEN :expire THEN clock_timestamp() ELSE claim_expires_at END
                WHERE tenant_id=:tenant AND account_id=:account AND membership_id=:member
            """), {"tenant": case.tenant, "account": case.account_id, "member": case.operator_memberships[0], "expire": expire})

    assert (await first.put(f"{scope}/inbox-follows/{case.conversation_id}")).status_code == 204
    await incoming(case, grant)
    start = {"enabled": True, "expected_version": 0}
    assert (await first.put(path, json=start, headers={"X-CSRF-Token": "bad"})).status_code == 403
    assert (await first.put(path, json=start)).json() == {"enabled": True, "version": 1, "last_delivered_at": None}
    assert (await first.put(path, json=start)).status_code == 409
    assert (await second.get(path)).json() == {"enabled": False, "version": 0, "last_delivered_at": None}
    assert (await first.get(f"/v1/conversations?account_id={case.account_id}")).json()["follow_mail_available"] is True
    assert await dispatcher.deliver_one(case.tenant)
    assert not list(tmp_path.glob("*.json"))  # Earlier unread history predates the opt-in.

    await incoming(case, grant, source="history_import")
    await due()
    assert await dispatcher.deliver_one(case.tenant)
    assert not list(tmp_path.glob("*.json"))
    seen = await incoming(case, grant)
    await due()
    _, skipped = await dispatcher.claim_one(case.tenant)
    assert skipped is not None
    marked = await first.post(f"/v1/conversations/{case.conversation_id}/seen",
        json={"incoming_sequence": seen["conversation_sequence"]})
    assert marked.status_code == 200 and await dispatcher.payload_for_claim(skipped) is None
    assert not list(tmp_path.glob("*.json"))

    await incoming(case, grant)
    await due()
    _, claim = await dispatcher.claim_one(case.tenant)
    assert claim is not None
    await incoming(case, grant)  # A newer arrival must not hide an unseen message in the claimed range.
    payload = await dispatcher.payload_for_claim(claim)
    assert payload is not None and payload["recipient"] == case.operator_emails[0]
    new_file = tmp_path / f"{claim['mail_id']}.json"
    await dispatcher.transport.send(claim["mail_id"], payload)
    # A worker stopped after local accept. A new owner retries with the same mail ID.
    await due(expire=True)
    assert await dispatcher.deliver_one(case.tenant)
    assert list(tmp_path.glob("*.json")) == [new_file]
    persisted = json.loads(new_file.read_text())
    assert set(persisted) == {"recipient", "purpose", "inbox_url", "locale", "synthetic_delivery"}
    assert persisted["purpose"] == "inbox_follow_mail" and persisted["synthetic_delivery"] is True
    assert "/?workspace=" in persisted["inbox_url"] and "&view=inbox" in persisted["inbox_url"]
    delivered = (await first.get(path)).json()["last_delivered_at"]
    assert delivered is not None
    assert not await dispatcher.deliver_one(case.tenant)  # Account cooldown is stored on the preference.

    await incoming(case, grant)
    await due()
    _, canceled = await dispatcher.claim_one(case.tenant)
    assert canceled is not None
    stop = {"enabled": False, "expected_version": 1}
    assert (await first.put(path, json=stop)).json() == {"enabled": False, "version": 2, "last_delivered_at": delivered}
    assert await dispatcher.payload_for_claim(canceled) is None
    assert list(tmp_path.glob("*.json")) == [new_file]
    resumed = await first.put(path, json={"enabled": True, "expected_version": 2})
    assert resumed.status_code == 200 and not await dispatcher.deliver_one(case.tenant)

    await incoming(case, grant)
    await due()
    _, revoked = await dispatcher.claim_one(case.tenant)
    assert revoked is not None
    async with tenant_session(case.base.engine, case.tenant) as session:
        await session.execute(update(m.memberships).where(m.memberships.c.id == case.operator_memberships[0])
            .values(revoked_at=utcnow()))
    assert await dispatcher.payload_for_claim(revoked) is None
    assert list(tmp_path.glob("*.json")) == [new_file]
