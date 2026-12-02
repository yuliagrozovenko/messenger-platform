"""The Telegram test account can only project synthetic direct text."""
from messenger_contracts.models import ConnectorType
from messenger_contracts.telegram import TelegramContractError, accepted_message_id, private_chat_id, send_message_body

TELEGRAM_BOT = ConnectorType.TELEGRAM_BOT_API.value


def telegram_test_available(settings):
    return settings.telegram_test_enabled and settings.environment in {"development", "test"}


def telegram_reply_ready(account_status, conversation, settings):
    if (not telegram_test_available(settings) or account_status != "connected"
            or conversation["destination_kind"] != "chat" or not conversation["synthetic"]
            or not conversation["last_inbound_live_sequence"]):
        return False
    try:
        private_chat_id(conversation["destination_id"])
    except TelegramContractError:
        return False
    return True


def synthetic_telegram_acceptance(message):
    sent = send_message_body(message["destination_id"], message["text"])
    reply = {"ok": True, "result": {"message_id": message["conversation_sequence"], "text": sent["text"],
             "chat": {"type": "private", "id": sent["chat_id"]}}}
    return f"telegram-test:{accepted_message_id(reply, sent)}"
