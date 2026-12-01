"""Bounded MAX Bot text HTTP contract; not wired to a live connection or worker."""

import asyncio
import hashlib
import json
import re
import ssl
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Literal

import httpx
from pydantic import SecretStr

from messenger_contracts import ConnectorType, ProviderIdentity

from .provider_payload import (
    INT64_MAX, INT64_MIN, MaxContractError, object_value, read_payload,
)
from .provider_payload import MAX_JSON_DEPTH as MAX_JSON_DEPTH
from .provider_payload import MAX_RESPONSE_BYTES as MAX_RESPONSE_BYTES
from .provider_payload import parse_payload as parse_payload

TOTAL_TIMEOUT_SECONDS = 20.0
EPOCH = datetime(1970, 1, 1, tzinfo=timezone.utc)


def opaque_int64(value: str) -> str:
    if (type(value) is not str or len(value) > 20
            or re.fullmatch(r"(?:0|-[1-9][0-9]*|[1-9][0-9]*)", value) is None
            or not INT64_MIN <= int(value) <= INT64_MAX):
        raise MaxContractError("invalid_provider_identifier")
    return value


def wire_int64(value) -> str:
    if type(value) is not int or not INT64_MIN <= value <= INT64_MAX:
        raise MaxContractError("invalid_provider_identifier")
    return str(value)


def timestamp(value) -> datetime:
    if type(value) is not int or value < 0 or value > INT64_MAX:
        raise MaxContractError("invalid_provider_timestamp")
    try:
        return EPOCH + timedelta(milliseconds=value)
    except OverflowError:
        raise MaxContractError("invalid_provider_timestamp") from None


def text_value(value) -> str:
    if type(value) is not str or not 1 <= len(value) <= 4000 or "\0" in value:
        raise MaxContractError("invalid_text")
    try:
        value.encode("utf-8")
    except UnicodeError:
        raise MaxContractError("invalid_text") from None
    return value


def message_id(value) -> str:
    if type(value) is not str or not 1 <= len(value) <= 512 or "\0" in value:
        raise MaxContractError("invalid_provider_message_id")
    try:
        value.encode("utf-8")
    except UnicodeError:
        raise MaxContractError("invalid_provider_message_id") from None
    return value


def verified_bot_id(identity: ProviderIdentity) -> str:
    if (not isinstance(identity, ProviderIdentity) or identity.connector_type != ConnectorType.MAX_BOT_API
            or identity.is_bot is not True or identity.evidence != "max_get_me"):
        raise MaxContractError("verified_bot_identity_required")
    bot_id = opaque_int64(identity.provider_account_id)
    # Keep this consistent with the GET /me identity handshake. The data object
    # itself is not an authorization proof and may have been constructed locally.
    if int(bot_id) <= 0:
        raise MaxContractError("verified_bot_identity_required")
    return bot_id


@dataclass(frozen=True)
class UserDestination:
    user_id: str

    def __post_init__(self):
        opaque_int64(self.user_id)


@dataclass(frozen=True)
class ChatDestination:
    chat_id: str

    def __post_init__(self):
        opaque_int64(self.chat_id)


Destination = UserDestination | ChatDestination


@dataclass(frozen=True)
class SendResult:
    status: Literal["provider_accepted", "failed", "outcome_unknown"]
    provider_message_id: str | None = None
    provider_chat_id: str | None = None
    occurred_at: datetime | None = None
    error_code: str | None = None
    http_status: int | None = None
    retry_after_seconds: int | None = None


def _retry_after(value):
    if value and len(value) <= 6 and value.isascii() and value.isdecimal():
        return min(3600, int(value))
    return None


def validate_sent_message(data: dict, bot_id: str, destination: Destination, text: str) -> SendResult:
    message = object_value(data.get("message"))
    recipient = object_value(message.get("recipient"))
    body = object_value(message.get("body"))
    provider_chat_id = wire_int64(recipient["chat_id"]) if recipient.get("chat_id") is not None else None
    if recipient.get("post_id") is not None:
        raise MaxContractError("provider_response_content_mismatch")
    if isinstance(destination, UserDestination):
        if recipient.get("chat_type") != "dialog" or wire_int64(recipient.get("user_id")) != destination.user_id:
            raise MaxContractError("provider_response_identity_mismatch")
    elif (recipient.get("chat_type") not in ("chat", "channel")
            or provider_chat_id != destination.chat_id or recipient.get("user_id") is not None):
        raise MaxContractError("provider_response_identity_mismatch")
    sender = message.get("sender")
    if sender is None and recipient.get("chat_type") != "channel":
        raise MaxContractError("provider_response_identity_mismatch")
    if sender is not None:
        sender = object_value(sender)
        if wire_int64(sender.get("user_id")) != bot_id or sender.get("is_bot") is not True:
            raise MaxContractError("provider_response_identity_mismatch")
    if text_value(body.get("text")) != text:
        raise MaxContractError("provider_response_content_mismatch")
    if message.get("link") is not None or body.get("attachments") not in (None, []):
        raise MaxContractError("provider_response_content_mismatch")
    wire_int64(body.get("seq"))
    return SendResult(status="provider_accepted", provider_message_id=message_id(body.get("mid")),
        provider_chat_id=provider_chat_id, occurred_at=timestamp(message.get("timestamp")), http_status=200)


class MaxBotTextTransport:
    API_ORIGIN = "https://platform-api2.max.ru"

    def __init__(self, *, ca_bundle: Path | None = None, transport: httpx.AsyncBaseTransport | None = None):
        self._tls = ssl.create_default_context()
        if ca_bundle is not None:
            self._tls.load_verify_locations(cafile=str(ca_bundle))
        self._transport = transport

    async def send_text(self, *, token: SecretStr, identity: ProviderIdentity,
                        destination: Destination, text: str) -> SendResult:
        bot_id = verified_bot_id(identity)
        text = text_value(text)
        if not isinstance(token, SecretStr):
            raise MaxContractError("secret_token_required")
        raw_token = token.get_secret_value()
        if (type(raw_token) is not str or not raw_token or len(raw_token) > 4096
                or any(not 33 <= ord(char) <= 126 for char in raw_token)):
            raise MaxContractError("invalid_token_format")
        if type(destination) is UserDestination:
            params = {"user_id": opaque_int64(destination.user_id)}
        elif type(destination) is ChatDestination:
            params = {"chat_id": opaque_int64(destination.chat_id)}
        else:
            raise MaxContractError("explicit_destination_required")
        # This adapter supports plain text only. MAX may otherwise generate a
        # media preview for a URL, making its receipt exceed that content scope.
        params["disable_link_preview"] = "true"
        status = None
        known_result = None
        try:
            # No HTTP retry: a response can be lost after MAX accepted the POST.
            async with asyncio.timeout(TOTAL_TIMEOUT_SECONDS), httpx.AsyncClient(
                    base_url=self.API_ORIGIN, verify=self._tls, timeout=15.0,
                    follow_redirects=False, trust_env=False, transport=self._transport) as client:
                async with client.stream("POST", "/messages", params=params, json={"text": text},
                        headers={"Authorization": raw_token, "Accept-Encoding": "identity"}) as response:
                    status = response.status_code
                    if status in {400, 401, 403, 429}:
                        # Published HTTP semantics establish rejection. Its body
                        # is irrelevant, potentially sensitive, and never read.
                        code = {400: "provider_request_rejected", 401: "provider_authorization_failed",
                            403: "provider_forbidden", 429: "provider_rate_limited"}[status]
                        known_result = SendResult("failed", error_code=code, http_status=status,
                            retry_after_seconds=_retry_after(response.headers.get("Retry-After")) if status == 429 else None)
                        return known_result
                    if status != 200:
                        return SendResult("outcome_unknown", error_code="provider_response_uncertain", http_status=status)
                    known_result = validate_sent_message(await read_payload(response), bot_id, destination, text)
                    return known_result
        except (TimeoutError, httpx.RequestError, httpx.StreamError):
            # Transport cleanup cannot erase a complete validated receipt or an
            # already observed HTTP rejection. Cancellation still propagates.
            if known_result is not None:
                return known_result
            return SendResult("outcome_unknown", error_code="provider_transport_uncertain", http_status=status)
        except MaxContractError:
            return SendResult("outcome_unknown", error_code="provider_response_invalid", http_status=status)


def stable_hash(value) -> str:
    raw = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()
