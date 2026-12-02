"""Mailbox identity and threading for the opt-in synthetic Email channel."""
from pydantic import AwareDatetime, BaseModel, ConfigDict
from sqlalchemy import and_, or_, select, tuple_

from messenger_contracts.email_text import EmailContractError, encode_reply, read_email, thread_destination, thread_parts
from messenger_contracts.models import ConnectorType

from . import models as m
from .inbox_models import provider_inbox

EMAIL = ConnectorType.EMAIL.value
EMAIL_DOMAIN = "inbox.example.test"


class IncomingEmail(BaseModel):
    model_config = ConfigDict(frozen=True)
    sender: str
    mailbox: str
    message_id: str
    reply_to: str | None
    subject: str
    occurred_at: AwareDatetime
    text: str

    @property
    def kind(self):
        return "incoming_text"

    @property
    def provider_event_id(self):
        return self.message_id


def email_test_available(settings):
    return settings.email_test_enabled and settings.environment in {"development", "test"}


def email_test_mailbox(account_id):
    return f"{account_id}@{EMAIL_DOMAIN}"


def email_reply_ready(account_status, conversation, settings):
    if (not email_test_available(settings) or account_status != "connected"
            or conversation["destination_kind"] != "chat" or not conversation["synthetic"]
            or not conversation["last_inbound_live_sequence"]):
        return False
    try:
        thread_parts(conversation["destination_id"])
    except EmailContractError:
        return False
    return True


async def incoming_email_destination(session, account_id, event):
    if event.reply_to is None:
        return thread_destination(event.sender, event.message_id)
    matches = (await session.execute(select(m.messages.c.destination_id).where(
        m.messages.c.account_id == account_id, m.messages.c.destination_kind == "chat",
        m.messages.c.synthetic.is_(True), m.messages.c.source == "live",
        m.messages.c.provider_message_id == event.reply_to,
        or_(m.messages.c.direction == "inbound",
            and_(m.messages.c.direction == "outbound", m.messages.c.status == "provider_accepted")))
        .limit(2))).scalars().all()
    if len(matches) != 1 or thread_parts(matches[0])[0] != event.sender:
        return None
    return matches[0]


async def email_thread_contexts(session, rows):
    scopes = {}
    for row in rows:
        destination = row["destination_id"]
        if row["synthetic"] and row["destination_kind"] == "chat" and destination.startswith("email:"):
            try:
                sender, root = thread_parts(destination)
            except EmailContractError:
                continue
            scopes[(row["account_id"], root)] = (row["id"], sender)
    if not scopes:
        return {}
    roots = (await session.execute(select(provider_inbox.c.account_id, provider_inbox.c.provider_event_id,
        provider_inbox.c.payload["subject"].astext).where(
        provider_inbox.c.connector_type == EMAIL, provider_inbox.c.event_kind == "incoming_text",
        provider_inbox.c.state == "processed",
        tuple_(provider_inbox.c.account_id, provider_inbox.c.provider_event_id).in_(list(scopes))))).all()
    return {scopes[(account, root)][0]: {"sender": scopes[(account, root)][1], "subject": subject}
            for account, root, subject in roots}


async def synthetic_email_acceptance(session, message):
    # The queued command freezes the incoming sequence it answers.
    source = (await session.execute(select(m.messages.c.provider_message_id).where(
        m.messages.c.account_id == message["account_id"], m.messages.c.conversation_id == message["conversation_id"],
        m.messages.c.conversation_sequence == message["reply_covers_incoming_sequence"],
        m.messages.c.direction == "inbound", m.messages.c.source == "live"))).scalar_one_or_none()
    if source is None:
        raise EmailContractError("email_thread_unavailable")
    subject = await session.scalar(select(provider_inbox.c.payload["subject"].astext).where(
        provider_inbox.c.account_id == message["account_id"], provider_inbox.c.connector_type == EMAIL,
        provider_inbox.c.event_kind == "incoming_text", provider_inbox.c.state == "processed",
        provider_inbox.c.provider_event_id == source))
    if subject is None:
        raise EmailContractError("email_thread_unavailable")
    sender, _ = thread_parts(message["destination_id"])
    message_id = f"<{message['operation_id']}@{EMAIL_DOMAIN}>"
    return read_email(encode_reply(mailbox=email_test_mailbox(message["account_id"]), recipient=sender,
        message_id=message_id, parent=source, subject=subject, text=message["text"],
        occurred_at=message["created_at"])).message_id
