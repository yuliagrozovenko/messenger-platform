"""Normalize authenticated MAX text payloads; caller owns routing and durable ACK.

This function does not authenticate a webhook. A ProviderIdentity alone proves
neither the origin of raw bytes nor their tenant. No API route invokes it yet.
"""

from dataclasses import dataclass, field
from datetime import datetime

from messenger_contracts import ProviderIdentity

from .text_transport import (
    ChatDestination, Destination, MaxContractError, UserDestination, message_id,
    object_value, parse_payload, stable_hash, text_value, timestamp, verified_bot_id, wire_int64,
)


@dataclass(frozen=True)
class IncomingText:
    provider_event_id: str
    content_hash: str
    provider_account_id: str
    provider_message_id: str
    provider_sequence: str
    provider_chat_id: str | None
    sender_user_id: str
    reply_destination: Destination
    text: str = field(repr=False)
    occurred_at: datetime
    message_created_at: datetime


def normalize_message_created(raw: bytes, *, identity: ProviderIdentity) -> IncomingText:
    bot_id = verified_bot_id(identity)
    update = parse_payload(raw)
    if update.get("update_type") != "message_created":
        raise MaxContractError("unsupported_update_type")
    occurred_at = timestamp(update.get("timestamp"))
    message = object_value(update.get("message"))
    sender = object_value(message.get("sender"))
    sender_id = wire_int64(sender.get("user_id"))
    if sender_id == bot_id:
        raise MaxContractError("self_echo_not_incoming")
    if sender.get("is_bot") is not False:
        raise MaxContractError("unsupported_sender_identity")
    recipient = object_value(message.get("recipient"))
    if recipient.get("post_id") is not None:
        raise MaxContractError("unsupported_message_content")
    provider_chat_id = wire_int64(recipient["chat_id"]) if recipient.get("chat_id") is not None else None
    if recipient.get("chat_type") == "dialog":
        if wire_int64(recipient.get("user_id")) != bot_id:
            raise MaxContractError("recipient_identity_mismatch")
        destination = UserDestination(sender_id)
    elif recipient.get("chat_type") == "chat":
        if provider_chat_id is None or recipient.get("user_id") is not None:
            raise MaxContractError("recipient_identity_mismatch")
        destination = ChatDestination(provider_chat_id)
    else:
        raise MaxContractError("unsupported_chat_type")
    body = object_value(message.get("body"))
    if message.get("link") is not None or body.get("attachments") not in (None, []):
        raise MaxContractError("unsupported_message_content")
    mid = message_id(body.get("mid"))
    sequence = wire_int64(body.get("seq"))
    text = text_value(body.get("text"))
    created_at = timestamp(message.get("timestamp"))
    # Identity excludes mutable content/timestamps. Conflicting redeliveries have
    # the same key but a different semantic hash and must be quarantined by storage.
    event_id = "maxbc_v1_" + stable_hash([bot_id, "message_created", mid])
    content_hash = stable_hash({"bot_id": bot_id, "mid": mid, "seq": sequence, "chat_id": provider_chat_id,
        "sender_user_id": sender_id, "chat_type": recipient["chat_type"], "text": text,
        "occurred_at": occurred_at.isoformat(), "message_created_at": created_at.isoformat()})
    return IncomingText(event_id, content_hash, bot_id, mid, sequence, provider_chat_id, sender_id,
        destination, text, occurred_at, created_at)
