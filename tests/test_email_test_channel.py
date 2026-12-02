"""The Email test mailbox uses RFC 5322 threading and the normal durable queue."""
import asyncio
from dataclasses import replace
from email import policy
from email.message import EmailMessage
from uuid import UUID

import httpx
import pytest
from sqlalchemy import func, select

from messenger_contracts.email_text import EmailContractError, encode_reply, read_email, thread_destination, thread_parts
from messenger_platform_api import conversation_models as cm, models as m
from messenger_platform_api.connector_ingress import create_connector_app
from messenger_platform_api.db import tenant_session
from messenger_platform_api.main import create_app
from messenger_platform_api.provider_inbox import issue_connector_credential
from messenger_platform_api.security import utcnow
from messenger_platform_jobs.worker import Worker
from test_identity import ORIGIN, identity_case as _identity_case
from test_postgres import db_case as _db_case

identity_case = _identity_case
db_case = _db_case
INGRESS = "/internal/v1/email-test/messages"
SENDER = "buyer@example.com"
SUBJECT = "Доставка заказа"
ROOT = "<first@example.com>"
MAILBOX = "demo@inbox.example.test"


def specimen(*, mailbox=MAILBOX, sender=SENDER, msgid=ROOT, parent=None, subject=SUBJECT,
             text="Удобно принять заказ в пятницу после 15:00."):
    message = EmailMessage(policy=policy.SMTP)
    message["From"] = sender
    message["To"] = mailbox
    message["Message-ID"] = msgid
    message["Date"] = utcnow()
    if parent:
        message["In-Reply-To"] = parent
    if subject:
        message["Subject"] = subject
    message.set_content(text, cte="quoted-printable")
    return message.as_bytes()


def test_mail_contract_round_trips_cyrillic_and_keeps_header_ids():
    incoming = read_email(specimen(sender="Buyer <buyer@EXAMPLE.COM>"))
    assert incoming.sender == SENDER and incoming.mailbox == MAILBOX and incoming.subject == SUBJECT
    assert incoming.message_id == ROOT and incoming.reply_to is None
    conversation = thread_destination(incoming.sender, incoming.message_id)
    assert thread_parts(conversation) == (SENDER, ROOT)
    reply = read_email(encode_reply(mailbox=MAILBOX, recipient=SENDER, message_id="<reply@inbox.example.test>",
        parent=incoming.message_id, subject=incoming.subject, text="Курьер приедет после 15:00.", occurred_at=utcnow()))
    assert reply.sender == MAILBOX and reply.mailbox == SENDER and reply.reply_to == ROOT
    assert reply.subject == f"Re: {SUBJECT}" and reply.text == "Курьер приедет после 15:00."


@pytest.mark.parametrize("raw,code", [
    (specimen(sender="real@acme.com"), "invalid_email_address"),
    (specimen(sender="buyer@example.com, other@example.com"), "invalid_email_address"),
    (specimen(parent="<first@example.com> <other@example.com>"), "invalid_email_message_id"),
    (specimen().replace(b"Content-Type: text/plain", b"Content-Type: text/html"), "email_plain_text_required"),
    (specimen().replace(b"From:", b"From: another@example.com\r\nFrom:", 1), "invalid_email_headers"),
    (specimen().replace(b"quoted-printable", b"unknown", 1), "invalid_email_message"),
    (b"x" * 65537, "invalid_email_size"),
])
def test_mail_contract_rejects_ambiguous_or_out_of_scope_content(raw, code):
    with pytest.raises(EmailContractError, match=code):
        read_email(raw)


async def test_email_mailbox_threads_replies_and_fences_old_credentials(identity_case):
    case = identity_case
    await case.login(case.client, await case.register(case.client))
    await case.mfa(case.client)
    tenant = UUID(await case.workspace(case.client))
    create = {"name": "Synthetic email", "connector_type": "email"}
    assert (await case.client.post("/v1/accounts", json=create)).status_code == 409
    assert "email_test_available" not in (await case.client.get("/v1/accounts")).json()
    settings = replace(case.settings, email_test_enabled=True)
    public = create_app(settings, case.base.engine, case.engine)
    internal = create_connector_app(settings, case.base.engine)
    async with (
        httpx.AsyncClient(transport=httpx.ASGITransport(app=public), base_url=ORIGIN,
                          headers=case.client.headers, cookies=case.client.cookies) as owner,
        httpx.AsyncClient(transport=httpx.ASGITransport(app=internal), base_url="http://connector") as connector,
    ):
        created = await owner.post("/v1/accounts", json=create)
        assert created.status_code == 201
        account = UUID(created.json()["id"])
        prefix = f"/v1/accounts/{account}"
        started = await owner.post(prefix + "/start")
        assert started.status_code == 200 and started.json()["synthetic"]
        accounts = (await owner.get("/v1/accounts")).json()
        assert accounts["email_test_available"]
        mailbox = accounts["items"][0]["test_mailbox"]
        assert mailbox == f"{account}@inbox.example.test"
        caps = (await owner.get(prefix + "/capabilities")).json()
        assert caps["test_mailbox"] == mailbox and caps["availability"] == "simulator_only"
        assert caps["features"]["media"]["support"] == "unsupported"

        async def credential(generation):
            grant = await issue_connector_credential(case.base.engine, settings, tenant_id=tenant,
                account_id=account, generation=generation)
            return {"Authorization": "Connector " + grant["token"], "Content-Type": "message/rfc822"}

        async def receive(wire, headers):
            return await connector.post(INGRESS, content=wire, headers=headers)

        headers = await credential(started.json()["generation"])
        wire = specimen(mailbox=mailbox)
        assert (await owner.post(INGRESS, content=wire, headers=headers)).status_code == 404
        assert (await receive(wire, {})).status_code == 401
        assert (await receive(wire, {**headers, "Content-Type": "text/plain"})).status_code == 415
        assert (await receive(specimen(), headers)).json()["error"]["code"] == "email_mailbox_mismatch"
        assert (await receive(specimen(mailbox=mailbox, parent="<missing@example.com>"), headers)).status_code == 409
        assert (await receive(specimen(mailbox=mailbox, msgid="<fake@inbox.example.test>"), headers)).status_code == 422
        receipts = await asyncio.gather(receive(wire, headers), receive(wire, headers))
        assert all(result.status_code == 202 for result in receipts)
        assert sorted(result.json()["duplicate"] for result in receipts) == [False, True]
        first = receipts[0].json()
        changed = specimen(mailbox=mailbox, subject="Changed subject")
        assert (await receive(changed, headers)).json()["error"]["code"] == "provider_event_conflict"

        response = await owner.get(f"/v1/conversations?queue=all&account_id={account}")
        assert response.status_code == 200
        items = response.json()["items"]
        assert len(items) == 1
        thread = items[0]
        address_details = {"sender": SENDER, "subject": SUBJECT}
        assert thread["email"] == address_details and thread["attention"]["needs_reply"]
        assert thread["last_message"]["message_id"] == first["message_id"]
        route = f"/v1/conversations/{thread['id']}"
        detail = (await owner.get(route)).json()
        assert detail["email"] == address_details and "reply" in detail["allowed_actions"]

        reply = {"text": "Да, заказ доставят в пятницу.", "expected_control_version": thread["control_version"]}
        unknown = await owner.post("/v1/messages", headers={"Idempotency-Key": "email-unknown-thread"},
            json={"account_id": str(account), "destination": {"chat_id": thread_destination(SENDER, "<fake@example.com>")},
                  "content": {"type": "text", "text": reply["text"]}})
        assert unknown.status_code == 409 and unknown.json()["error"]["code"] == "email_thread_unavailable"
        reply_headers = {"Idempotency-Key": "email-reply"}
        queued = await owner.post(route + "/messages", json=reply, headers=reply_headers)
        assert queued.status_code == 202
        assert (await owner.post(route + "/messages", json=reply, headers=reply_headers)).json() == queued.json()
        worker = Worker(case.base.engine, settings)
        assert await worker.process_one(tenant)
        assert not await worker.process_one(tenant)
        outgoing_id = UUID(queued.json()["message_id"])
        async with tenant_session(case.base.engine, tenant) as session:
            message = (await session.execute(select(m.messages).where(m.messages.c.id == outgoing_id))).mappings().one()
            parent_id = message["provider_message_id"]
            assert parent_id == f"<{message['operation_id']}@inbox.example.test>"
            assert message["status"] == "provider_accepted" and message["synthetic"]
            assert await session.scalar(select(m.usage.c.state).where(m.usage.c.message_id == outgoing_id)) == "committed"
            assert await session.scalar(select(func.count()).select_from(cm.conversations).where(
                cm.conversations.c.account_id == account)) == 1

        response = await receive(specimen(mailbox=mailbox, sender="other@example.com", msgid="<other@example.com>",
            parent=parent_id, subject=f"Re: {SUBJECT}"), headers)
        assert response.status_code == 409 and response.json()["error"]["code"] == "email_thread_unavailable"
        followup = specimen(mailbox=mailbox, msgid="<next@example.com>", parent=parent_id, subject=f"Re: {SUBJECT}")
        assert (await receive(followup, headers)).status_code == 202
        rows = (await owner.get(route + "/messages")).json()["items"]
        assert [row["direction"] for row in rows] == ["inbound", "outbound", "inbound"]
        updated = (await owner.get(route)).json()
        assert updated["email"] == address_details and updated["attention"]["needs_reply"]

        pending = await owner.post(route + "/messages", json=reply, headers={"Idempotency-Key": "email-stale"})
        assert pending.status_code == 202
        restarted = await owner.post(prefix + "/restart")
        assert restarted.status_code == 200
        assert (await receive(wire, headers)).json()["error"]["code"] == "stale_generation"
        fresh = await credential(restarted.json()["generation"])
        duplicate = await receive(wire, fresh)
        assert duplicate.json()["duplicate"] and duplicate.json()["message_id"] == first["message_id"]
        assert await worker.process_one(tenant)
        stale_id = UUID(pending.json()["message_id"])
        async with tenant_session(case.base.engine, tenant) as session:
            stale = (await session.execute(select(m.messages).where(m.messages.c.id == stale_id))).mappings().one()
            assert stale["status"] == "failed" and stale["error_code"] == "stale_generation"
            assert await session.scalar(select(m.usage.c.state).where(m.usage.c.message_id == stale_id)) == "released"
        assert (await owner.post(prefix + "/stop")).status_code == 200
        assert "reply" not in (await owner.get(route)).json()["allowed_actions"]
