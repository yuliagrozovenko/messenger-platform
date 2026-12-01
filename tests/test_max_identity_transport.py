"""MAX GET /me checks use synthetic bytes and MockTransport only."""

import asyncio
import json
import ssl
from datetime import datetime, timedelta, timezone

import httpx
import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.x509.oid import NameOID
from pydantic import SecretStr

from messenger_connector_max import bot_api as identity_module
from messenger_connector_max.bot_api import IdentityVerificationError, MaxBotIdentityClient
from messenger_connector_max.provider_payload import MAX_RESPONSE_BYTES
from messenger_contracts import ConnectorType

TOKEN = SecretStr("mock-only-identity-token")
BOT = 9007199254740993


class Chunks(httpx.AsyncByteStream):
    def __init__(self, chunks):
        self.chunks = chunks
        self.reads = 0
        self.closed = False

    async def __aiter__(self):
        for chunk in self.chunks:
            self.reads += 1
            yield chunk

    async def aclose(self):
        self.closed = True


def response(status=200, *, raw=None, payload=None, headers=None, stream=None):
    if raw is None:
        raw = json.dumps(payload if payload is not None else {"user_id": BOT, "is_bot": True}).encode()
    return httpx.Response(status, headers=headers, stream=stream or Chunks([raw]))


async def verify(handler):
    client = MaxBotIdentityClient(transport=httpx.MockTransport(handler))
    return await client.verify_identity(TOKEN)


@pytest.mark.parametrize("bot_id", [1, 9007199254740993, 9223372036854775807])
async def test_identity_uses_one_read_only_request_and_keeps_exact_int64(bot_id):
    requests = []
    stream = Chunks([json.dumps({"user_id": bot_id, "is_bot": True}).encode()])

    def handler(request):
        requests.append(request)
        assert request.method == "GET" and str(request.url) == "https://platform-api2.max.ru/me"
        assert request.headers["Authorization"] == TOKEN.get_secret_value()
        assert request.headers["Accept-Encoding"] == "identity"
        assert not request.content
        return response(stream=stream)

    identity = await verify(handler)
    assert identity.provider_account_id == str(bot_id) and identity.is_bot is True
    assert identity.connector_type == ConnectorType.MAX_BOT_API and identity.evidence == "max_get_me"
    assert identity.verified_at.utcoffset() == timedelta(0)
    assert len(requests) == 1 and stream.closed
    assert TOKEN.get_secret_value() not in identity.model_dump_json()


@pytest.mark.parametrize("provider_id", [True, False, 1.0, "1", 0, -1, None])
async def test_identity_does_not_coerce_or_accept_nonpositive_user_id(provider_id):
    with pytest.raises(IdentityVerificationError, match="^provider_identity_missing$"):
        await verify(lambda _: response(payload={"user_id": provider_id, "is_bot": True}))


@pytest.mark.parametrize("is_bot", [False, 0, 1, "true", None, {}, []])
async def test_identity_requires_literal_bot_boolean(is_bot):
    with pytest.raises(IdentityVerificationError, match="^provider_bot_identity_required$"):
        await verify(lambda _: response(payload={"user_id": BOT, "is_bot": is_bot}))


@pytest.mark.parametrize("raw", [b"", b"not-json", b"[]", b"false", b"{}{}", b"\xff",
    b'{"user_id":1,"user_id":2,"is_bot":true}',
    b'{"user_id":1,"is_bot":true,"extra":{"same":1,"same":2}}',
    b'{"user_id":1,"is_bot":true,"extra":NaN}',
    b'{"user_id":1,"is_bot":true,"extra":Infinity}',
    b'{"user_id":1,"is_bot":true,"extra":-Infinity}',
    b'{"user_id":1,"is_bot":true,"extra":1e400}',
    b'{"user_id":9223372036854775808,"is_bot":true}',
    b'{"user_id":1,"is_bot":true,"extra":"\\ud800"}',
    b'{"user_id":1,"is_bot":true,"\\ud800":1}',
    b'{"user_id":1,"is_bot":true,"extra":' + b"[" * 80 + b"0" + b"]" * 80 + b"}",
    b'{"user_id":' + b"1" * 10000 + b',"is_bot":true}'],
    ids=["empty", "text", "array", "boolean", "trailing", "invalid_utf8", "duplicate_identity",
        "duplicate_nested", "nan", "infinity", "negative_infinity", "overflow_float", "overflow_int64",
        "surrogate_value", "surrogate_key", "deep_extension", "huge_integer"])
async def test_identity_rejects_malformed_json_including_ignored_fields(raw):
    with pytest.raises(IdentityVerificationError, match="^provider_response_invalid$") as caught:
        await verify(lambda _: response(raw=raw))
    assert TOKEN.get_secret_value() not in str(caught.value)


async def test_identity_allows_valid_extension_and_valid_unicode():
    identity = await verify(lambda _: response(payload={"user_id": BOT, "is_bot": True,
        "first_name": "Синтетический бот 🧪", "future": {"ratio": 1.25, "flags": [None, True]}}))
    assert identity.provider_account_id == str(BOT)


async def test_identity_body_limit_stops_reading_and_closes_stream():
    stream = Chunks([b" " * 4096] * (MAX_RESPONSE_BYTES // 4096 + 20))
    with pytest.raises(IdentityVerificationError, match="^provider_response_invalid$"):
        await verify(lambda _: response(stream=stream))
    assert stream.closed and stream.reads == MAX_RESPONSE_BYTES // 4096 + 1


async def test_identity_denies_compression_before_reading():
    stream = Chunks([b"must not be decoded or read"])
    with pytest.raises(IdentityVerificationError, match="^provider_response_invalid$"):
        await verify(lambda _: response(stream=stream, headers={"Content-Encoding": "gzip"}))
    assert stream.closed and stream.reads == 0


async def test_absolute_identity_deadline_interrupts_progressing_slow_body(monkeypatch):
    class SlowBody(Chunks):
        async def __aiter__(self):
            while True:
                self.reads += 1
                yield b" "
                await asyncio.sleep(.005)

    monkeypatch.setattr(identity_module, "TOTAL_TIMEOUT_SECONDS", .03)
    stream = SlowBody([])
    with pytest.raises(IdentityVerificationError, match="^provider_unavailable$"):
        await asyncio.wait_for(verify(lambda _: response(stream=stream)), timeout=1)
    assert stream.closed and stream.reads >= 1


async def test_absolute_identity_deadline_includes_waiting_for_headers(monkeypatch):
    count = 0

    async def handler(request):
        nonlocal count
        count += 1
        await asyncio.Event().wait()

    monkeypatch.setattr(identity_module, "TOTAL_TIMEOUT_SECONDS", .03)
    with pytest.raises(IdentityVerificationError, match="^provider_unavailable$"):
        await asyncio.wait_for(verify(handler), timeout=1)
    assert count == 1


@pytest.mark.parametrize("status,code", [(301, "provider_identity_check_failed"),
    (302, "provider_identity_check_failed"), (307, "provider_identity_check_failed"),
    (308, "provider_identity_check_failed"), (400, "provider_identity_check_failed"),
    (401, "provider_authorization_failed"), (403, "provider_authorization_failed"),
    (404, "provider_identity_check_failed"), (429, "provider_rate_limited"),
    (500, "provider_identity_check_failed"), (503, "provider_identity_check_failed")])
async def test_identity_error_status_never_reads_body_or_follows_redirect(status, code):
    requests = []

    class UnreadBody(Chunks):
        async def __aiter__(self):
            self.reads += 1
            raise AssertionError("irrelevant error body must not be read")
            yield b""

    stream = UnreadBody([])

    def handler(request):
        requests.append(request)
        return response(status, stream=stream, headers={"Content-Encoding": "gzip",
            "Location": "https://other.invalid/credential-theft"})

    with pytest.raises(IdentityVerificationError, match=f"^{code}$"):
        await verify(handler)
    assert len(requests) == 1 and requests[0].url.host == "platform-api2.max.ru"
    assert stream.closed and stream.reads == 0


@pytest.mark.parametrize("exception", [httpx.ReadTimeout, httpx.ConnectTimeout, httpx.ReadError,
    httpx.WriteError, httpx.RemoteProtocolError])
async def test_identity_network_errors_are_redacted_and_not_retried(exception):
    count = 0

    def handler(request):
        nonlocal count
        count += 1
        raise exception(TOKEN.get_secret_value() + " provider private body", request=request)

    with pytest.raises(IdentityVerificationError, match="^provider_unavailable$") as caught:
        await verify(handler)
    assert count == 1 and TOKEN.get_secret_value() not in str(caught.value)
    assert "private body" not in str(caught.value)


@pytest.mark.parametrize("token,code", [("plain-token", "secret_token_required"),
    (SecretStr(""), "invalid_token_format"), (SecretStr("x" * 4097), "invalid_token_format"),
    (SecretStr("bad\nheader"), "invalid_token_format"), (SecretStr("секрет"), "invalid_token_format"),
    (SecretStr(b"bad-type"), "invalid_token_format"), (SecretStr(123), "invalid_token_format")])
async def test_identity_token_validation_precedes_http(token, code):
    def handler(request):
        pytest.fail("invalid token must not reach transport")

    client = MaxBotIdentityClient(transport=httpx.MockTransport(handler))
    with pytest.raises(IdentityVerificationError, match=f"^{code}$"):
        await client.verify_identity(token)


async def test_verified_identity_survives_later_client_cleanup_error():
    class CloseErrorTransport(httpx.MockTransport):
        async def aclose(self):
            raise httpx.ReadError(TOKEN.get_secret_value())

    client = MaxBotIdentityClient(transport=CloseErrorTransport(lambda _: response()))
    assert (await client.verify_identity(TOKEN)).provider_account_id == str(BOT)


async def test_verified_identity_survives_bounded_client_cleanup_timeout(monkeypatch):
    class SlowCloseTransport(httpx.MockTransport):
        async def aclose(self):
            await asyncio.Event().wait()

    monkeypatch.setattr(identity_module, "TOTAL_TIMEOUT_SECONDS", .03)
    client = MaxBotIdentityClient(transport=SlowCloseTransport(lambda _: response()))
    identity = await asyncio.wait_for(client.verify_identity(TOKEN), timeout=1)
    assert identity.provider_account_id == str(BOT)


async def test_identity_stream_read_cleanup_error_before_validation_never_reports_success():
    class CloseErrorBody(Chunks):
        async def aclose(self):
            self.closed = True
            raise httpx.ReadError(TOKEN.get_secret_value())

    stream = CloseErrorBody([json.dumps({"user_id": BOT, "is_bot": True}).encode()])
    with pytest.raises(IdentityVerificationError, match="^provider_unavailable$"):
        await verify(lambda _: response(stream=stream))
    assert stream.closed


@pytest.mark.parametrize("status,code", [(401, "provider_authorization_failed"),
    (429, "provider_rate_limited"), (302, "provider_identity_check_failed")])
async def test_identity_observed_rejection_survives_stream_cleanup_error(status, code):
    class CloseErrorBody(Chunks):
        async def aclose(self):
            self.closed = True
            raise httpx.ReadError(TOKEN.get_secret_value())

    stream = CloseErrorBody([])
    with pytest.raises(IdentityVerificationError, match=f"^{code}$"):
        await verify(lambda _: response(status, stream=stream))
    assert stream.closed and stream.reads == 0


async def test_identity_cancellation_propagates_and_closes_pending_stream():
    started = asyncio.Event()

    class PendingBody(Chunks):
        async def __aiter__(self):
            started.set()
            await asyncio.Event().wait()
            yield b""

    stream = PendingBody([])
    task = asyncio.create_task(verify(lambda _: response(stream=stream)))
    await asyncio.wait_for(started.wait(), timeout=1)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert stream.closed


async def test_identity_http_options_keep_certificate_and_hostname_verification(monkeypatch):
    actual_client = httpx.AsyncClient
    captured = {}

    def client_factory(**kwargs):
        captured.update(kwargs)
        return actual_client(**kwargs)

    monkeypatch.setattr(identity_module.httpx, "AsyncClient", client_factory)
    await verify(lambda _: response())
    assert captured["verify"].verify_mode == ssl.CERT_REQUIRED and captured["verify"].check_hostname
    assert captured["base_url"] == "https://platform-api2.max.ru"
    assert captured["timeout"] == 15.0
    assert captured["follow_redirects"] is False and captured["trust_env"] is False


def test_explicit_operator_ca_adds_trust_without_disabling_tls(tmp_path):
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    subject = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "Synthetic MAX contract CA")])
    now = datetime.now(timezone.utc)
    certificate = (x509.CertificateBuilder().subject_name(subject).issuer_name(subject)
        .public_key(key.public_key()).serial_number(x509.random_serial_number())
        .not_valid_before(now - timedelta(days=1)).not_valid_after(now + timedelta(days=1))
        .add_extension(x509.BasicConstraints(ca=True, path_length=None), critical=True)
        .sign(key, hashes.SHA256()))
    ca_path = tmp_path / "synthetic-ca.pem"
    ca_path.write_bytes(certificate.public_bytes(serialization.Encoding.PEM))
    client = MaxBotIdentityClient(ca_bundle=ca_path, transport=httpx.MockTransport(lambda _: response()))
    assert client._tls.verify_mode == ssl.CERT_REQUIRED and client._tls.check_hostname
    subjects = [entry["subject"] for entry in client._tls.get_ca_certs()]
    assert ((('commonName', 'Synthetic MAX contract CA'),),) in subjects
