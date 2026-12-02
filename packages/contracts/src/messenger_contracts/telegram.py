"""Telegram Bot API text envelopes for direct chats, without network I/O."""
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

MAX_TELEGRAM_ID = 2**52 - 1


class TelegramContractError(ValueError):
    """Fixed contract error without the provider payload."""


@dataclass(frozen=True)
class TelegramIncomingText:
    update_id: int
    message_id: int
    chat_id: int
    occurred_at: datetime
    text: str


def _id(value, *, minimum=1):
    if type(value) is not int or not minimum <= value <= MAX_TELEGRAM_ID:
        raise TelegramContractError("invalid_telegram_identifier")
    return value


def private_chat_id(value):
    if type(value) is not str or not value.isascii() or not value.isdecimal() or len(value) > 16:
        raise TelegramContractError("invalid_telegram_identifier")
    parsed = _id(int(value))
    if str(parsed) != value:
        raise TelegramContractError("invalid_telegram_identifier")
    return parsed


def _text(value):
    if type(value) is not str or not value.strip() or len(value) > 4000 or "\0" in value:
        raise TelegramContractError("invalid_telegram_text")
    try:
        value.encode("utf-8")
    except UnicodeError:
        raise TelegramContractError("invalid_telegram_text") from None
    return value


def _chat(message):
    chat = message.get("chat")
    if type(chat) is not dict or chat.get("type") != "private":
        raise TelegramContractError("telegram_private_chat_required")
    return _id(chat.get("id"))


def read_update(body):
    if type(body) is not dict or type(body.get("message")) is not dict:
        raise TelegramContractError("telegram_text_message_required")
    message = body["message"]
    chat_id = _chat(message)
    sender = message.get("from")
    if (type(sender) is not dict or sender.get("is_bot") is not False or _id(sender.get("id")) != chat_id
            or any(field in message for field in ("business_connection_id", "sender_chat", "is_automatic_forward"))):
        raise TelegramContractError("telegram_direct_sender_required")
    stamp = message.get("date")
    if type(stamp) is not int or not 1 <= stamp <= 253402300799:
        raise TelegramContractError("invalid_telegram_date")
    occurred_at = datetime(1970, 1, 1, tzinfo=timezone.utc) + timedelta(seconds=stamp)
    return TelegramIncomingText(_id(body.get("update_id"), minimum=0), _id(message.get("message_id")),
        chat_id, occurred_at, _text(message.get("text")))


def send_message_body(chat_id: str, message: str):
    return {"chat_id": private_chat_id(chat_id), "text": _text(message), "link_preview_options": {"is_disabled": True}}


def accepted_message_id(body, sent):
    if type(body) is not dict or body.get("ok") is not True or type(body.get("result")) is not dict:
        raise TelegramContractError("telegram_result_unconfirmed")
    message = body["result"]
    if _chat(message) != sent["chat_id"] or message.get("text") != sent["text"]:
        raise TelegramContractError("telegram_result_unconfirmed")
    return _id(message.get("message_id"))
