"""Durable identity mail on real PostgreSQL; only synthetic/local transports."""
import asyncio
from datetime import timedelta
from pathlib import Path
from uuid import uuid4

import pytest
import pyotp
from sqlalchemy import func, select, update
from sqlalchemy.exc import DBAPIError

from messenger_platform_api import identity, identity_models as im, models as m
from messenger_platform_api.identity_mail import (
    IdentityMailDispatcher, LocalMailTransport, MailDeliveryError, decrypt_mail_payload, mail_context,
)
from messenger_platform_api.security import utcnow
from test_identity import identity_case as _identity_fixture, PASSWORD
from test_postgres import db_case as _database_fixture

identity_case = _identity_fixture
db_case = _database_fixture


class FakeTransport:
    def __init__(self, error=None):
        self.error, self.calls = error, []

    async def send(self, identifier, payload):
        self.calls.append((identifier, payload))
        if self.error:
            raise self.error


async def queue_reset(case, monkeypatch, email=None):
    if email is None:
        email = await case.register(case.client)

    async def leave_queued(*args):
        pass

    monkeypatch.setattr(identity, "flush_security_notifications", leave_queued)
    response = await case.client.post("/v1/auth/password-reset", json={"email": email})
    assert response.status_code == 202 and "token" not in response.json()
    async with case.engine.connect() as connection:
        user_id = await connection.scalar(select(m.users.c.id).where(m.users.c.email == email))
        row = (await connection.execute(select(im.email_outbox).where(im.email_outbox.c.user_id == user_id,
            im.email_outbox.c.purpose == "reset_password").order_by(im.email_outbox.c.created_at.desc()))).mappings().first()
    return user_id, dict(row)


async def mail_row(case, identifier):
    async with case.engine.connect() as connection:
        return dict((await connection.execute(select(im.email_outbox).where(
            im.email_outbox.c.id == identifier))).mappings().one())


async def test_registration_rollback_has_no_token_mail_or_user(identity_case, monkeypatch):
    case = identity_case
    email = f"synthetic-rollback-{uuid4().hex}@example.com"
    before = set(Path(case.settings.development_mail_dir).glob("*.json"))
    original = identity.audit

    async def fail_after_enqueue(connection, action, user_id=None):
        if action == "registration.requested":
            # Prove both objects exist in the uncommitted transaction.
            assert await connection.scalar(select(func.count()).select_from(im.email_outbox).where(
                im.email_outbox.c.user_id == user_id)) == 1
            raise RuntimeError("synthetic_precommit_failure")
        await original(connection, action, user_id)

    monkeypatch.setattr(identity, "audit", fail_after_enqueue)
    with pytest.raises(RuntimeError, match="synthetic_precommit_failure"):
        await case.client.post("/v1/auth/register", json={"email": email, "password": PASSWORD})
    async with case.engine.connect() as connection:
        assert await connection.scalar(select(m.users.c.id).where(m.users.c.email == email)) is None
    assert set(Path(case.settings.development_mail_dir).glob("*.json")) == before


async def test_identity_mail_encrypted_role_scoped_and_concurrent_claim(identity_case, monkeypatch):
    case = identity_case
    user_id, row = await queue_reset(case, monkeypatch)
    payload = decrypt_mail_payload(row["payload_ciphertext"], mail_context(row), case.settings.encryption_key)
    assert payload["recipient"] not in row["payload_ciphertext"]
    assert payload["token"] not in row["payload_ciphertext"]
    with pytest.raises(DBAPIError):
        async with case.base.engine.connect() as connection:
            await connection.execute(select(im.email_outbox))
    transport = FakeTransport()
    dispatcher = IdentityMailDispatcher(case.engine, case.settings, transport)
    worked = await asyncio.gather(dispatcher.deliver_one(user_id=user_id), dispatcher.deliver_one(user_id=user_id))
    assert sum(worked) == 1 and len(transport.calls) == 1
    final = await mail_row(case, row["id"])
    assert final["state"] == "delivered" and final["payload_ciphertext"] is None
    assert final["attempts"] == 1 and final["attempt_token"] is None


@pytest.mark.parametrize("reason", ["used", "expired", "superseded"])
async def test_identity_token_change_between_claim_and_send_prevents_dispatch(identity_case, monkeypatch, reason):
    case = identity_case
    user_id, row = await queue_reset(case, monkeypatch)
    transport = FakeTransport()
    dispatcher = IdentityMailDispatcher(case.engine, case.settings, transport)
    claim = await dispatcher.claim(user_id=user_id)
    async with case.engine.begin() as connection:
        if reason == "superseded":
            await identity.issue_token(connection, user_id, "reset_password")
        else:
            values = {"used_at": utcnow()} if reason == "used" else {"expires_at": utcnow()-timedelta(seconds=1)}
            await connection.execute(update(im.tokens).where(im.tokens.c.id == row["token_id"]).values(**values))
    await dispatcher.send_claim(claim)
    final = await mail_row(case, row["id"])
    assert final["state"] == "expired" and final["payload_ciphertext"] is None and not transport.calls


async def test_identity_mail_stale_claim_cannot_send_or_finalize(identity_case, monkeypatch):
    case = identity_case
    user_id, row = await queue_reset(case, monkeypatch)
    transport = FakeTransport()
    dispatcher = IdentityMailDispatcher(case.engine, case.settings, transport)
    old = await dispatcher.claim(user_id=user_id)
    async with case.engine.begin() as connection:
        await connection.execute(update(im.email_outbox).where(im.email_outbox.c.id == row["id"])
            .values(claim_expires_at=utcnow()-timedelta(seconds=1)))
    current = await dispatcher.claim(user_id=user_id)
    await dispatcher.send_claim(old)
    await dispatcher.finish(old)
    assert (await mail_row(case, row["id"]))["attempt_token"] == current["attempt_token"]
    assert transport.calls == []
    await dispatcher.send_claim(current)
    assert len(transport.calls) == 1 and (await mail_row(case, row["id"]))["attempts"] == 2


async def test_identity_mail_uncertain_retry_reuses_id_with_backoff(identity_case, monkeypatch):
    case = identity_case
    user_id, row = await queue_reset(case, monkeypatch)
    transport = FakeTransport(MailDeliveryError("smtp_transport_error", uncertain=True))
    dispatcher = IdentityMailDispatcher(case.engine, case.settings, transport)
    assert await dispatcher.deliver_one(user_id=user_id)
    pending = await mail_row(case, row["id"])
    assert pending["state"] == "pending" and pending["last_error"] == "smtp_outcome_uncertain"
    assert pending["payload_ciphertext"] and pending["next_attempt_at"] > utcnow()
    assert not await dispatcher.deliver_one(user_id=user_id)
    async with case.engine.begin() as connection:
        await connection.execute(update(im.email_outbox).where(im.email_outbox.c.id == row["id"])
            .values(next_attempt_at=utcnow()-timedelta(seconds=1)))
    transport.error = None
    await dispatcher.deliver_one(user_id=user_id)
    assert [value[0] for value in transport.calls] == [row["id"], row["id"]]
    assert (await mail_row(case, row["id"]))["state"] == "delivered"


@pytest.mark.parametrize("permanent", [True, False])
async def test_identity_mail_dead_letter_clears_secret(identity_case, monkeypatch, permanent):
    case = identity_case
    user_id, row = await queue_reset(case, monkeypatch)
    if not permanent:
        async with case.engine.begin() as connection:
            await connection.execute(update(im.email_outbox).where(im.email_outbox.c.id == row["id"]).values(attempts=5))
    transport = FakeTransport(MailDeliveryError("smtp_request_rejected", retryable=not permanent))
    await IdentityMailDispatcher(case.engine, case.settings, transport).deliver_one(user_id=user_id)
    final = await mail_row(case, row["id"])
    assert final["state"] == "dead_letter" and final["payload_ciphertext"] is None
    assert final["attempts"] == (1 if permanent else 6)


async def test_identity_mail_local_recovery_after_lost_finalize_has_one_file(identity_case, monkeypatch):
    case = identity_case
    user_id, row = await queue_reset(case, monkeypatch)
    dispatcher = IdentityMailDispatcher(case.engine, case.settings,
        LocalMailTransport(case.settings.development_mail_dir, case.settings.environment))
    original = dispatcher.finish

    async def lost_finalize(*args):
        raise RuntimeError("synthetic_after_delivery_failure")

    monkeypatch.setattr(dispatcher, "finish", lost_finalize)
    with pytest.raises(RuntimeError, match="synthetic_after_delivery_failure"):
        await dispatcher.deliver_one(user_id=user_id)
    assert (await mail_row(case, row["id"]))["state"] == "delivering"
    async with case.engine.begin() as connection:
        await connection.execute(update(im.email_outbox).where(im.email_outbox.c.id == row["id"])
            .values(claim_expires_at=utcnow()-timedelta(seconds=1)))
    monkeypatch.setattr(dispatcher, "finish", original)
    await dispatcher.deliver_one(user_id=user_id)
    final = await mail_row(case, row["id"])
    assert final["state"] == "delivered" and final["attempts"] == 2
    assert len(list(Path(case.settings.development_mail_dir).glob(f"{row['id']}.json"))) == 1


async def test_identity_mail_ciphertext_is_bound_to_user_and_token(identity_case, monkeypatch):
    case = identity_case
    email_a = await case.register(case.client)
    email_b = await case.register(case.client)
    _, first = await queue_reset(case, monkeypatch, email_a)
    user_b, second = await queue_reset(case, monkeypatch, email_b)
    async with case.engine.begin() as connection:
        await connection.execute(update(im.email_outbox).where(im.email_outbox.c.id == second["id"])
            .values(payload_ciphertext=first["payload_ciphertext"]))
    transport = FakeTransport()
    await IdentityMailDispatcher(case.engine, case.settings, transport).deliver_one(user_id=user_b)
    final = await mail_row(case, second["id"])
    assert final["state"] == "dead_letter" and final["last_error"] == "identity_mail_payload_invalid"
    assert final["payload_ciphertext"] is None and transport.calls == []


async def test_local_delivery_outage_acknowledges_committed_registration(identity_case, monkeypatch):
    case = identity_case

    async def unavailable(*args):
        raise MailDeliveryError("local_mail_unavailable")

    monkeypatch.setattr(LocalMailTransport, "send", unavailable)
    email = f"synthetic-outage-{uuid4().hex}@example.com"
    response = await case.client.post("/v1/auth/register", json={"email": email, "password": PASSWORD})
    assert response.status_code == 202 and "token" not in response.json()
    async with case.engine.connect() as connection:
        user_id = await connection.scalar(select(m.users.c.id).where(m.users.c.email == email))
        case.users.append(user_id)
        row = (await connection.execute(select(im.email_outbox).where(im.email_outbox.c.user_id == user_id))).mappings().one()
    assert row["state"] == "pending" and row["attempts"] == 1 and row["payload_ciphertext"]
    assert not list(Path(case.settings.development_mail_dir).glob("*.json"))


async def test_security_mutation_and_encrypted_mail_roll_back_together(identity_case, monkeypatch):
    case = identity_case
    email = await case.register(case.client)
    await case.login(case.client, email)
    enrollment = await case.client.post("/v1/auth/mfa/enroll")
    otp = pyotp.parse_uri(enrollment.json()["provisioning_uri"]).now()
    original = identity.enqueue_notification

    async def fail_after_enqueue(connection, settings, notification):
        await original(connection, settings, notification)
        assert await connection.scalar(select(im.email_outbox.c.id).where(
            im.email_outbox.c.notification_id == notification["id"])) is not None
        raise RuntimeError("synthetic_after_notification_enqueue")

    monkeypatch.setattr(identity, "enqueue_notification", fail_after_enqueue)
    with pytest.raises(RuntimeError, match="synthetic_after_notification_enqueue"):
        await case.client.post("/v1/auth/mfa/confirm", json={"otp": otp})
    async with case.engine.connect() as connection:
        credential = (await connection.execute(select(im.credentials).where(
            im.credentials.c.user_id == case.users[-1]))).mappings().one()
        assert credential["totp_secret_ciphertext"] is None and credential["pending_totp_ciphertext"]
        assert await connection.scalar(select(func.count()).select_from(im.notifications).where(
            im.notifications.c.user_id == case.users[-1])) == 0
        assert await connection.scalar(select(func.count()).select_from(im.email_outbox).where(
            im.email_outbox.c.user_id == case.users[-1], im.email_outbox.c.purpose == "security_notification")) == 0
    assert (await case.client.get("/v1/auth/me")).status_code == 200
    assert not list(Path(case.settings.development_mail_dir).glob("security-*.json"))
