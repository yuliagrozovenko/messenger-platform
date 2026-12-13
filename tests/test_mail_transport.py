"""Local files and mocked SMTP only; no external network or real mail."""
import asyncio
from dataclasses import replace
import json
import smtplib
import ssl
import threading
from uuid import uuid4

import pytest

from messenger_platform_api.config import Settings
from messenger_platform_api import identity_mail as mail
from messenger_platform_jobs.scheduler import TenantScheduler


PAYLOAD = {"recipient": "synthetic@example.com", "purpose": "verify_email", "token": "synthetic-token"}


def config(**values):
    return mail.SMTPConfig(host="smtp.example.com", mail_from="platform@example.com", **values)


@pytest.mark.parametrize("environment", ["production", "staging"])
def test_local_transport_refuses_non_development_environment(tmp_path, environment):
    with pytest.raises(mail.MailDeliveryError, match="local_mail_not_allowed"):
        mail.LocalMailTransport(tmp_path, environment)


async def test_local_mail_publish_is_atomic_idempotent_and_conflicts_are_safe(tmp_path):
    identifier = uuid4()
    transport = mail.LocalMailTransport(tmp_path, "test")
    await transport.send(identifier, PAYLOAD)
    await transport.send(identifier, PAYLOAD)
    files = list(tmp_path.glob("*.json"))
    assert len(files) == 1 and not list(tmp_path.glob("*.tmp"))
    assert json.loads(files[0].read_text())["synthetic_delivery"] is True
    with pytest.raises(mail.MailDeliveryError, match="local_mail_file_conflict"):
        await transport.send(identifier, {**PAYLOAD, "token": "other-token"})
    assert json.loads(files[0].read_text())["token"] == "synthetic-token"


def test_smtp_is_default_off_and_configuration_requires_verified_tls():
    with pytest.raises(mail.MailDeliveryError, match="smtp_disabled"):
        mail.SMTPMailTransport(config())
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    context.check_hostname = False
    context.verify_mode = ssl.CERT_NONE
    with pytest.raises(mail.MailDeliveryError, match="smtp_configuration_invalid"):
        mail.SMTPMailTransport(config(), enabled=True, ssl_context=context)
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    with pytest.warns(DeprecationWarning, match="TLSv1_1"):
        context.minimum_version = ssl.TLSVersion.TLSv1_1
    with pytest.raises(mail.MailDeliveryError, match="smtp_configuration_invalid"):
        mail.SMTPMailTransport(config(), enabled=True, ssl_context=context)
    transport = mail.SMTPMailTransport(config(), enabled=True)
    assert transport.context.check_hostname and transport.context.verify_mode == ssl.CERT_REQUIRED
    assert transport.context.minimum_version >= ssl.TLSVersion.TLSv1_2


@pytest.mark.parametrize("values", [
    {"username": "credential", "password": ""}, {"port": 0}, {"timeout_seconds": 31},
    {"username": "u", "password": "x" * 1025},
])
def test_smtp_invalid_options_have_fixed_safe_error(values):
    with pytest.raises(mail.MailDeliveryError) as result:
        mail.SMTPMailTransport(config(**values), enabled=True)
    assert str(result.value) == "smtp_configuration_invalid"


def test_smtp_settings_factory_and_secret_representation(tmp_path, monkeypatch):
    settings = Settings(database_url="postgresql+asyncpg://identity@localhost/test", environment="production",
        encryption_key="key", development_mail_dir=str(tmp_path))
    with pytest.raises(mail.MailDeliveryError, match="email_delivery_not_configured"):
        mail.build_transport(settings)
    with pytest.raises(mail.MailDeliveryError, match="email_delivery_not_configured"):
        mail.build_transport(replace(settings, identity_mail_transport="smtp"))
    monkeypatch.setenv("IDENTITY_SMTP_HOST", "smtp.example.com")
    monkeypatch.setenv("IDENTITY_SMTP_FROM", "platform@example.com")
    monkeypatch.setenv("IDENTITY_SMTP_USERNAME", "synthetic-user-secret")
    monkeypatch.setenv("IDENTITY_SMTP_PASSWORD", "synthetic-password-secret")
    smtp = mail.build_transport(replace(settings, identity_mail_transport="smtp", allow_smtp_identity_email=True))
    assert isinstance(smtp, mail.SMTPMailTransport)
    assert "synthetic-user-secret" not in repr(smtp.config) and "synthetic-password-secret" not in repr(smtp.config)


def test_smtp_invalid_environment_value_is_a_safe_error(monkeypatch):
    monkeypatch.setenv("IDENTITY_SMTP_PORT", "synthetic-invalid-private-value")
    settings = Settings(database_url="postgresql+asyncpg://identity@localhost/test", encryption_key="key",
        identity_mail_transport="smtp", allow_smtp_identity_email=True)
    with pytest.raises(mail.MailDeliveryError) as result:
        mail.build_transport(settings)
    assert str(result.value) == "smtp_configuration_invalid"


@pytest.mark.parametrize(("locale", "subject"), [("ru", "Новые сообщения в Inbox"), ("en", "New messages in Inbox")])
async def test_follow_summary_renders_a_link_with_stable_message_id(monkeypatch, locale, subject):
    received = []

    class CaptureSMTP:
        def __init__(self, *args, **kwargs):
            assert kwargs["context"].check_hostname

        def set_debuglevel(self, value):
            assert value == 0

        def send_message(self, message, *, from_addr, to_addrs):
            assert from_addr == "platform@example.com" and to_addrs == ["synthetic@example.com"]
            received.append(message)

        def close(self):
            pass

    monkeypatch.setattr(mail, "_DeadlineSMTP", CaptureSMTP)
    transport = mail.SMTPMailTransport(config(), enabled=True)
    identifier = uuid4()
    url = "https://console.example.com/?workspace=synthetic&account=synthetic&view=inbox"
    await transport.send(identifier, {"recipient": "synthetic@example.com", "purpose": "inbox_follow_mail",
                                      "locale": locale, "inbox_url": url})
    assert len(received) == 1
    assert received[0]["Subject"] == subject and received[0]["Message-ID"] == f"<{identifier}@example.com>"
    assert received[0].get_content().splitlines()[-1] == url


class Clock:
    value = 0

    def __call__(self):
        return self.value


class FakeSocket:
    def __init__(self, raw, clock, read_duration=0, data_duration=0):
        self.raw, self.clock, self.read_duration, self.data_duration = bytearray(raw), clock, read_duration, data_duration
        self.sent, self.timeouts = [], []

    def recv(self, size):
        self.clock.value += self.read_duration
        if not self.raw:
            return b""
        value = bytes(self.raw[:size])
        del self.raw[:size]
        return value

    def settimeout(self, timeout):
        self.timeouts.append(timeout)

    def sendall(self, data):
        self.sent.append(data)
        if data != b"data\r\n":
            self.clock.value += self.data_duration


def deadline_client(monkeypatch, raw, **values):
    clock = Clock()
    monkeypatch.setattr(mail.time, "monotonic", clock)
    client = object.__new__(mail._DeadlineSMTP)
    client.sock = FakeSocket(raw, clock, **values)
    client.deadline, client.data_started, client.debuglevel = 1, False, 0
    client.command_encoding, client.file = "ascii", None
    return client


def test_smtp_partial_line_drip_cannot_extend_absolute_deadline(monkeypatch):
    client = deadline_client(monkeypatch, b"250 hello\r\n", read_duration=0.3)
    with pytest.raises(TimeoutError, match="smtp_deadline"):
        client.getreply()
    assert len(client.sock.raw) > 0 and client.sock.timeouts[-1] <= 1


def test_smtp_multiline_drip_cannot_extend_absolute_deadline(monkeypatch):
    client = deadline_client(monkeypatch, b"250-ok\r\n" * 10 + b"250 done\r\n", read_duration=0.03)
    with pytest.raises(TimeoutError, match="smtp_deadline"):
        client.getreply()
    assert len(client.sock.raw) > 0


@pytest.mark.parametrize("raw", [b"250-hello\r\n" * 33, b"250 " + b"a" * 2050 + b"\r\n",
    b"250-hello\r\n251 changed\r\n", b"garbage\r\n", (b"250-" + b"a" * 1500 + b"\r\n") * 12])
def test_smtp_replies_are_bounded_and_structurally_checked(monkeypatch, raw):
    client = deadline_client(monkeypatch, raw)
    with pytest.raises(smtplib.SMTPServerDisconnected):
        client.getreply()


def test_smtp_valid_multiline_reply_leaves_next_reply_for_next_command(monkeypatch):
    client = deadline_client(monkeypatch, b"250-first\r\n250 second\r\n221 bye\r\n")
    assert client.getreply() == (250, b"first\nsecond")
    assert client.getreply() == (221, b"bye")


def test_smtp_data_deadline_and_uncertainty_start_after_354(monkeypatch):
    client = deadline_client(monkeypatch, b"354 send\r\n250 accepted\r\n", data_duration=2)
    with pytest.raises(TimeoutError, match="smtp_deadline"):
        client.data(b".first\r\nbody\r\n")
    assert client.data_started and client.sock.sent == [b"data\r\n", b"..first\r\nbody\r\n.\r\n"]
    refused = deadline_client(monkeypatch, b"550 refuse\r\n")
    with pytest.raises(smtplib.SMTPDataError):
        refused.data(b"body")
    assert refused.data_started is False and refused.sock.sent == [b"data\r\n"]


@pytest.mark.parametrize("failure, expected, retryable, uncertain", [
    (smtplib.SMTPRecipientsRefused({"synthetic@example.com": (550, b"private text")}), "smtp_recipient_rejected", False, False),
    (smtplib.SMTPDataError(451, b"private text"), "smtp_request_rejected", True, False),
    (ssl.SSLCertVerificationError("private certificate"), "smtp_configuration_invalid", False, False),
    (TimeoutError("private timeout"), "smtp_transport_error", True, True),
])
async def test_smtp_delivery_errors_never_include_server_text(monkeypatch, failure, expected, retryable, uncertain):
    class Client:
        data_started = True

        def __init__(self, *args, **kwargs):
            pass

        def set_debuglevel(self, level):
            assert level == 0

        def send_message(self, *args, **kwargs):
            raise failure

        def close(self):
            pass

    monkeypatch.setattr(mail, "_DeadlineSMTP", Client)
    transport = mail.SMTPMailTransport(config(), enabled=True)
    with pytest.raises(mail.MailDeliveryError) as result:
        await transport.send(uuid4(), PAYLOAD)
    assert str(result.value) == expected and result.value.retryable == retryable and result.value.uncertain == uncertain
    assert "private" not in str(result.value) and "synthetic@example.com" not in str(result.value)


async def test_cancelled_smtp_keeps_concurrency_slot_until_physical_thread_finishes(monkeypatch):
    entered, release = threading.Event(), threading.Event()
    calls, active, peak = [], 0, 0

    def blocked(self, identifier, payload):
        nonlocal active, peak
        active += 1
        peak = max(peak, active)
        calls.append(identifier)
        if len(calls) == 1:
            entered.set()
            assert release.wait(5)
        active -= 1

    monkeypatch.setattr(mail.SMTPMailTransport, "_send", blocked)
    transport = mail.SMTPMailTransport(config(), enabled=True)
    slot = asyncio.Semaphore(1)

    async def turn():
        async with slot:
            await transport.send(uuid4(), PAYLOAD)

    first = asyncio.create_task(turn())
    second = None
    try:
        assert await asyncio.to_thread(entered.wait, 5)
        first.cancel()
        await asyncio.sleep(0.03)
        second = asyncio.create_task(turn())
        first.cancel()
        await asyncio.sleep(0.03)
        assert not first.done() and not second.done() and len(calls) == 1 and active == 1
    finally:
        release.set()
        results = await asyncio.gather(*[task for task in (first, second) if task], return_exceptions=True)
    assert isinstance(results[0], asyncio.CancelledError) and results[1] is None
    assert len(calls) == 2 and peak == 1 and active == 0


async def test_assignment_change_waits_for_actual_smtp_thread_before_reusing_scheduler_slot(monkeypatch):
    first_entered, second_entered = threading.Event(), threading.Event()
    first_release, second_release = threading.Event(), threading.Event()
    latest, calls = {"first"}, []
    active, peak = 0, 0

    def blocked(self, identifier, payload):
        nonlocal active, peak
        active += 1
        peak = max(peak, active)
        calls.append(payload["tenant"])
        event, release = (first_entered, first_release) if payload["tenant"] == "first" else (second_entered, second_release)
        event.set()
        assert release.wait(5)
        active -= 1

    monkeypatch.setattr(mail.SMTPMailTransport, "_send", blocked)
    transport = mail.SMTPMailTransport(config(), enabled=True)

    async def discover():
        return set(latest)

    async def turn(tenant):
        await transport.send(uuid4(), {"tenant": tenant})
        return True

    scheduler = TenantScheduler(discover, turn, concurrency=1, tick=0.01, refresh=0.01, max_idle=0.05)
    runner = asyncio.create_task(scheduler.run())
    try:
        assert await asyncio.to_thread(first_entered.wait, 5)
        latest.clear()
        latest.add("second")
        await asyncio.sleep(0.05)
        assert calls == ["first"] and active == 1 and not second_entered.is_set()
        first_release.set()
        assert await asyncio.to_thread(second_entered.wait, 5)
        assert calls == ["first", "second"] and peak == 1
        runner.cancel()
        await asyncio.sleep(0.03)
        assert not runner.done() and active == 1
    finally:
        first_release.set()
        second_release.set()
        runner.cancel()
        await asyncio.gather(runner, return_exceptions=True)
    assert peak == 1 and active == 0
