import asyncio
import json
import ssl
from datetime import datetime, timezone

import httpx
import pytest
from pydantic import SecretStr

from messenger_connector_max import text_transport as transport_module
from messenger_connector_max.incoming import normalize_message_created
from messenger_connector_max.text_transport import (
    MAX_RESPONSE_BYTES, ChatDestination, MaxBotTextTransport, MaxContractError,
    UserDestination, parse_payload,
)
from messenger_contracts import ConnectorType, ProviderIdentity

BOT = "9007199254740993"
USER = "9223372036854775807"
CHAT = "-9223372036854775808"
TOKEN = SecretStr("mock-only-contract-token")
TEXT = "Локальный текст, без внешней отправки 🧪"


def identity(bot_id=BOT):
    return ProviderIdentity(connector_type=ConnectorType.MAX_BOT_API, provider_account_id=bot_id,
        verified_at=datetime.now(timezone.utc), is_bot=True, evidence="max_get_me")


def message(*, incoming=False, chat_type="dialog"):
    return {"sender": {"user_id": int(USER if incoming else BOT), "is_bot": not incoming},
        "recipient": {"chat_type": chat_type, "chat_id": int(CHAT),
            "user_id": int(BOT if incoming else USER) if chat_type == "dialog" else None},
        "timestamp": 1791460000123, "body": {"mid": "mid.mock-001", "seq": 9, "text": TEXT}}


class Chunks(httpx.AsyncByteStream):
    def __init__(self, chunks):
        self.chunks, self.closed, self.reads = chunks, False, 0

    async def __aiter__(self):
        for chunk in self.chunks:
            self.reads += 1
            yield chunk

    async def aclose(self):
        self.closed = True


def response(status=200, payload=None, *, raw=None, headers=None, stream=None):
    if raw is None:
        raw = json.dumps(payload if payload is not None else {"message": message()}, ensure_ascii=False).encode()
    return httpx.Response(status, headers=headers, stream=stream or Chunks([raw]))


async def send(handler, *, destination=None, **kwargs):
    adapter = MaxBotTextTransport(transport=httpx.MockTransport(handler))
    return await adapter.send_text(token=TOKEN, identity=identity(),
        destination=destination or UserDestination(USER), text=TEXT, **kwargs)


@pytest.mark.parametrize("kind", ["user", "chat", "channel"])
async def test_send_preserves_int64_and_explicit_destination_and_exact_provider_receipt(kind):
    requests = []
    target = UserDestination(USER) if kind == "user" else ChatDestination(CHAT)

    def handler(request):
        requests.append(request)
        assert request.method == "POST"
        assert request.url.scheme == "https" and request.url.host == "platform-api2.max.ru"
        assert request.url.path == "/messages"
        params = {"user_id": USER} if kind == "user" else {"chat_id": CHAT}
        assert dict(request.url.params) == {**params, "disable_link_preview": "true"}
        assert request.headers["Authorization"] == TOKEN.get_secret_value()
        assert request.headers["Accept-Encoding"] == "identity"
        assert json.loads(request.content) == {"text": TEXT}
        sent = message(chat_type="dialog" if kind == "user" else kind)
        if kind == "channel":
            sent.pop("sender")
        return response(payload={"message": sent})

    result = await send(handler, destination=target)
    assert result.status == "provider_accepted" and result.provider_message_id == "mid.mock-001"
    assert result.provider_chat_id == CHAT and result.http_status == 200
    assert result.occurred_at.microsecond == 123000
    assert len(requests) == 1
    assert "delivered" not in repr(result) and "read" not in repr(result)


@pytest.mark.parametrize("value", [True, 12, 1.0, "1.0", "1e3", "+1", "01", "-0", " 1", "١", "",
    "9223372036854775808", "-9223372036854775809", "1" * 10000, None],
    ids=["bool", "int", "float", "decimal", "exponent", "plus", "leading_zero", "negative_zero",
        "space", "unicode", "empty", "overflow", "underflow", "huge", "null"])
@pytest.mark.parametrize("kind", [UserDestination, ChatDestination])
def test_destination_rejects_coercion_and_int64_overflow(value, kind):
    with pytest.raises(MaxContractError, match="^invalid_provider_identifier$"):
        kind(value)


@pytest.mark.parametrize("status,code", [(400, "provider_request_rejected"),
    (401, "provider_authorization_failed"), (403, "provider_forbidden"), (429, "provider_rate_limited")])
async def test_documented_rejections_are_redacted_and_not_retried(status, code):
    count = 0

    def handler(request):
        nonlocal count
        count += 1
        return response(status, payload={"code": "arbitrary", "message": TOKEN.get_secret_value() + TEXT},
            headers={"Retry-After": "9000"})

    result = await send(handler)
    assert result.status == "failed" and result.error_code == code and count == 1
    assert result.retry_after_seconds == (3600 if status == 429 else None)
    assert TOKEN.get_secret_value() not in repr(result) and TEXT not in repr(result)


@pytest.mark.parametrize("status", [400, 401, 403, 429, 307, 500])
async def test_non_success_status_does_not_read_or_decode_irrelevant_error_body(status):
    class UnreadBody(Chunks):
        async def __aiter__(self):
            self.reads += 1
            raise AssertionError("irrelevant provider body must not be read")
            yield b""  # Make this an async generator without producing body bytes.

    stream = UnreadBody([])
    result = await send(lambda _: response(status, stream=stream, headers={"Content-Encoding": "gzip"}))
    assert result.status == ("failed" if status in {400, 401, 403, 429} else "outcome_unknown")
    assert result.http_status == status and stream.closed and stream.reads == 0


@pytest.mark.parametrize("status", [400, 401, 403, 429, 500])
async def test_stream_close_error_cannot_erase_known_rejection(status):
    class CloseError(Chunks):
        async def aclose(self):
            self.closed = True
            raise httpx.ReadError(TOKEN.get_secret_value() + TEXT)

    stream = CloseError([json.dumps({"message": message()}).encode()])
    result = await send(lambda _: response(status, stream=stream))
    expected = "failed" if status != 500 else "outcome_unknown"
    assert result.status == expected and result.http_status == status and stream.closed
    assert result.provider_message_id is None
    assert TOKEN.get_secret_value() not in repr(result) and TEXT not in repr(result)


async def test_client_cleanup_error_after_validated_receipt_keeps_acknowledgement():
    class CloseTransport(httpx.MockTransport):
        async def aclose(self):
            raise httpx.ReadError(TOKEN.get_secret_value() + TEXT)

    adapter = MaxBotTextTransport(transport=CloseTransport(lambda _: response()))
    result = await adapter.send_text(token=TOKEN, identity=identity(), destination=UserDestination(USER), text=TEXT)
    assert result.status == "provider_accepted" and result.provider_message_id == "mid.mock-001"
    assert TOKEN.get_secret_value() not in repr(result) and TEXT not in repr(result)


@pytest.mark.parametrize("value", ["-1", "1.5", "9999999999", "١٢", "Wed, 21 Oct 2015 07:28:00 GMT"])
async def test_retry_after_unrecognized_values_are_not_guessed(value):
    result = await send(lambda _: response(429, headers={b"Retry-After": value.encode("utf-8")}))
    assert result.retry_after_seconds is None


@pytest.mark.parametrize("status", [201, 202, 204, 301, 302, 307, 308, 404, 408, 422, 500, 502, 503])
async def test_uncertain_status_or_redirect_never_retries_or_follows(status):
    count = 0

    def handler(request):
        nonlocal count
        count += 1
        return response(status, headers={"Location": "https://other.invalid/token-steal"})

    result = await send(handler)
    assert result.status == "outcome_unknown" and count == 1
    assert result.provider_message_id is None


@pytest.mark.parametrize("exception", [httpx.ReadTimeout, httpx.WriteTimeout, httpx.ConnectTimeout,
    httpx.ReadError, httpx.WriteError, httpx.RemoteProtocolError])
async def test_ambiguous_transport_failure_is_unknown_once(exception):
    count = 0

    def handler(request):
        nonlocal count
        count += 1
        raise exception(TOKEN.get_secret_value() + TEXT, request=request)

    result = await send(handler)
    assert result.status == "outcome_unknown" and count == 1
    assert result.error_code == "provider_transport_uncertain"
    assert TOKEN.get_secret_value() not in repr(result) and TEXT not in repr(result)


async def test_response_and_total_time_bounded_and_stream_closed(monkeypatch):
    stream = Chunks([b"x" * 4096] * (MAX_RESPONSE_BYTES // 4096 + 20))
    result = await send(lambda _: response(stream=stream))
    assert result.status == "outcome_unknown" and stream.closed
    assert stream.reads == MAX_RESPONSE_BYTES // 4096 + 1

    class Slow(Chunks):
        async def __aiter__(self):
            while True:
                await asyncio.sleep(.005)
                yield b" "

    monkeypatch.setattr(transport_module, "TOTAL_TIMEOUT_SECONDS", .03)
    slow = Slow([])
    result = await send(lambda _: response(stream=slow))
    assert result.status == "outcome_unknown" and slow.closed


@pytest.mark.parametrize("raw", [b"", b"not-json secret", b"[]", b"{}{}", b'{"x":NaN}',
    b'{"x":1,"x":2}', b'{"x":9223372036854775808}', b'\xff', b"[" * 2000,
    b'{"message":"\\ud800"}', b"x" * (MAX_RESPONSE_BYTES + 1)],
    ids=["empty", "text", "array", "trailing", "nan", "duplicate", "int_overflow", "invalid_utf8",
        "depth", "surrogate", "size"])
async def test_malformed_response_is_unknown_without_payload_disclosure(raw):
    result = await send(lambda _: response(raw=raw))
    assert result.status == "outcome_unknown" and result.error_code == "provider_response_invalid"
    assert result.provider_message_id is None


async def test_compressed_response_denied_before_read():
    stream = Chunks([b"must not be decoded"])
    result = await send(lambda _: response(stream=stream, headers={"Content-Encoding": "gzip"}))
    assert result.status == "outcome_unknown" and stream.closed and stream.reads == 0


@pytest.mark.parametrize("extension", [b'{"extra":1e400}', b'{"extra":-1e400}',
    b'{"extra":"\\ud800"}', b'{"\\ud800":1}', b'{"extra":' + b"[" * 80 + b"0" + b"]" * 80 + b"}"],
    ids=["positive_overflow", "negative_overflow", "surrogate_value", "surrogate_key", "deep_extension"])
async def test_invalid_ignored_extension_rejected_for_send_and_incoming(extension):
    outgoing = json.dumps({"message": message()}).encode()
    outgoing = outgoing[:-1] + b"," + extension[1:]
    result = await send(lambda _: response(raw=outgoing))
    assert result.status == "outcome_unknown" and result.error_code == "provider_response_invalid"
    incoming = incoming_raw()
    incoming = incoming[:-1] + b"," + extension[1:]
    with pytest.raises(MaxContractError, match="^invalid_provider_payload$"):
        normalize_message_created(incoming, identity=identity())


def test_valid_unknown_extension_does_not_change_incoming_identity_or_semantics():
    original = normalize_message_created(incoming_raw(), identity=identity())
    payload = json.loads(incoming_raw())
    payload["future_field"] = {"version": 1.25, "label": "🧪", "metadata": [None, True, {}]}
    assert normalize_message_created(incoming_raw(payload), identity=identity()) == original


@pytest.mark.parametrize("field,value", [("sender", None), ("sender.user_id", int(BOT) + 1),
    ("sender.is_bot", 1), ("recipient.user_id", True), ("recipient.user_id", float(int(USER))),
    ("recipient.user_id", int(USER) - 1), ("recipient.chat_type", "chat"), ("body.mid", ""),
    ("body.seq", True), ("body.text", "changed"), ("timestamp", 10**18), ("timestamp", -1),
    ("body.attachments", [{"type": "image"}]), ("link", {"type": "forward"}),
    ("recipient.post_id", "mid.comment-parent")])
async def test_success_requires_matching_bot_destination_and_valid_message(field, value):
    payload = message()
    if "." in field:
        outer, inner = field.split(".")
        payload[outer][inner] = value
    else:
        payload[field] = value
    result = await send(lambda _: response(payload={"message": payload}))
    assert result.status == "outcome_unknown" and result.provider_message_id is None


async def test_validation_happens_before_http_and_tls_always_required(monkeypatch):
    called = False

    def handler(request):
        nonlocal called
        called = True
        return response()

    adapter = MaxBotTextTransport(transport=httpx.MockTransport(handler))
    assert adapter._tls.verify_mode == ssl.CERT_REQUIRED and adapter._tls.check_hostname
    options = {"token": TOKEN, "identity": identity(), "destination": UserDestination(USER), "text": TEXT}
    for key, value in [("token", "plain-secret"), ("destination", {"user_id": USER}),
            ("text", "x" * 4001), ("text", "bad\0text"), ("text", "\ud800"),
            ("identity", identity().model_copy(update={"is_bot": False})),
            ("token", SecretStr("secret\nheader")), ("token", SecretStr(b"invalid-secret-type")),
            ("token", SecretStr(123))]:
        with pytest.raises(MaxContractError):
            await adapter.send_text(**{**options, key: value})
    assert not called


@pytest.mark.parametrize("bot_id", ["0", "-1"])
async def test_bot_identity_matches_positive_get_me_handshake_before_any_http(bot_id):
    called = False

    def handler(request):
        nonlocal called
        called = True
        return response()

    adapter = MaxBotTextTransport(transport=httpx.MockTransport(handler))
    with pytest.raises(MaxContractError, match="^verified_bot_identity_required$"):
        await adapter.send_text(token=TOKEN, identity=identity(bot_id), destination=UserDestination(USER), text=TEXT)
    with pytest.raises(MaxContractError, match="^verified_bot_identity_required$"):
        normalize_message_created(incoming_raw(), identity=identity(bot_id))
    assert not called


async def test_url_text_explicitly_suppresses_generated_preview():
    url_text = "Документация https://example.invalid/contract"

    def handler(request):
        assert request.url.params["disable_link_preview"] == "true"
        assert json.loads(request.content) == {"text": url_text}
        sent = message()
        sent["body"]["text"] = url_text
        return response(payload={"message": sent})

    adapter = MaxBotTextTransport(transport=httpx.MockTransport(handler))
    result = await adapter.send_text(token=TOKEN, identity=identity(), destination=UserDestination(USER), text=url_text)
    assert result.status == "provider_accepted"


async def test_cancellation_after_dispatch_propagates_once_and_closes_stream():
    started = asyncio.Event()
    count = 0

    class PendingBody(Chunks):
        async def __aiter__(self):
            started.set()
            await asyncio.Event().wait()
            yield b""

    stream = PendingBody([])

    def handler(request):
        nonlocal count
        count += 1
        return response(stream=stream)

    task = asyncio.create_task(send(handler))
    await asyncio.wait_for(started.wait(), timeout=1)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert stream.closed and count == 1


def incoming_raw(payload=None):
    return json.dumps(payload or {"update_type": "message_created", "timestamp": 1791460000125,
        "message": message(incoming=True)}, ensure_ascii=False).encode()


def test_incoming_stable_identity_not_payload_hash_and_reply_uses_sender_user_id():
    raw = incoming_raw()
    original = normalize_message_created(raw, identity=identity())
    assert original.reply_destination == UserDestination(USER)
    assert original.provider_chat_id == CHAT and original.sender_user_id == USER
    assert original.provider_account_id == BOT and original.text == TEXT
    assert original.provider_sequence == "9" and TEXT not in repr(original)
    assert original.occurred_at != original.message_created_at
    payload = json.loads(raw)
    payload["message"]["body"]["text"] = "changed text"
    changed = normalize_message_created(incoming_raw(payload), identity=identity())
    assert original.provider_event_id == changed.provider_event_id
    assert original.content_hash != changed.content_hash
    payload["message"]["recipient"]["user_id"] = int(BOT) + 1
    other = normalize_message_created(incoming_raw(payload), identity=identity(str(int(BOT) + 1)))
    assert other.provider_event_id != original.provider_event_id
    assert normalize_message_created(raw, identity=identity()) == original


def test_dialog_without_chat_id_does_not_invent_id_and_group_uses_chat_destination():
    payload = json.loads(incoming_raw())
    payload["message"]["recipient"].pop("chat_id")
    normalized = normalize_message_created(incoming_raw(payload), identity=identity())
    assert normalized.provider_chat_id is None and normalized.reply_destination == UserDestination(USER)
    payload["message"] = message(incoming=True, chat_type="chat")
    normalized = normalize_message_created(incoming_raw(payload), identity=identity())
    assert normalized.reply_destination == ChatDestination(CHAT)


@pytest.mark.parametrize("field,value,code", [("sender.user_id", int(BOT), "self_echo_not_incoming"),
    ("sender.is_bot", True, "unsupported_sender_identity"),
    ("recipient.user_id", int(USER), "recipient_identity_mismatch"),
    ("recipient.user_id", True, "invalid_provider_identifier"),
    ("recipient.chat_id", float(2**53), "invalid_provider_identifier"),
    ("recipient.chat_type", "channel", "unsupported_chat_type"),
    ("recipient.post_id", "mid.comment-parent", "unsupported_message_content"),
    ("body.attachments", [{"type": "image"}], "unsupported_message_content"),
    ("link", {"type": "forward"}, "unsupported_message_content"),
    ("body.text", None, "invalid_text"), ("body.text", "bad\0text", "invalid_text"),
    ("body.mid", True, "invalid_provider_message_id"), ("body.seq", False, "invalid_provider_identifier"),
    ("timestamp", True, "invalid_provider_timestamp")])
def test_incoming_never_projects_other_identity_unsupported_content_or_coerced_ids(field, value, code):
    payload = json.loads(incoming_raw())
    if "." in field:
        outer, inner = field.split(".")
        payload["message"][outer][inner] = value
    else:
        payload["message"][field] = value
    with pytest.raises(MaxContractError, match=f"^{code}$"):
        normalize_message_created(incoming_raw(payload), identity=identity())


@pytest.mark.parametrize("kind", ["message_edited", "message_removed", "message_delivered", "message_read",
    "bot_started", "unknown_future_type"])
def test_no_invented_status_or_unsupported_event_projection(kind):
    payload = json.loads(incoming_raw())
    payload["update_type"] = kind
    with pytest.raises(MaxContractError, match="^unsupported_update_type$"):
        normalize_message_created(incoming_raw(payload), identity=identity())


def test_json_parser_rejects_duplicate_nested_identity_keys_and_does_not_leak_them():
    with pytest.raises(MaxContractError, match="^invalid_provider_payload$"):
        parse_payload(b'{"recipient":{"user_id":1,"user_id":2}}')


async def test_http_client_options_explicitly_disable_env_and_redirects(monkeypatch):
    actual_client = httpx.AsyncClient
    captured = {}

    def client_factory(**kwargs):
        captured.update(kwargs)
        return actual_client(**kwargs)

    monkeypatch.setattr(transport_module.httpx, "AsyncClient", client_factory)
    assert (await send(lambda _: response())).status == "provider_accepted"
    assert captured["follow_redirects"] is False and captured["trust_env"] is False
    assert captured["base_url"] == "https://platform-api2.max.ru" and captured["timeout"] == 15.0
    assert captured["verify"].verify_mode == ssl.CERT_REQUIRED and captured["verify"].check_hostname


async def test_optional_dialog_chat_id_is_preserved_as_unknown_on_send():
    sent = message()
    sent["recipient"].pop("chat_id")
    result = await send(lambda _: response(payload={"message": sent}))
    assert result.status == "provider_accepted" and result.provider_chat_id is None


def test_incoming_semantic_hash_catches_sequence_conflict_but_ignores_locale_and_json_layout():
    raw = incoming_raw()
    first = normalize_message_created(raw, identity=identity())
    payload = json.loads(raw)
    payload["user_locale"] = "en-US"
    same = normalize_message_created(json.dumps(payload, indent=4).encode(), identity=identity())
    assert first == same
    payload["message"]["body"]["seq"] += 1
    changed = normalize_message_created(incoming_raw(payload), identity=identity())
    assert changed.provider_event_id == first.provider_event_id and changed.content_hash != first.content_hash
