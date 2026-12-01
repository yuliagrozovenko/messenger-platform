"""Identity revocation races against real PostgreSQL, using synthetic users only."""
import asyncio
import json
import secrets
from datetime import timedelta
from pathlib import Path
from uuid import uuid4

import pyotp
import pytest
from sqlalchemy import insert, select, func

from messenger_platform_api import identity, identity_models as im
from messenger_platform_api.security import utcnow
from test_identity import identity_case as _identity_fixture, PASSWORD
from test_postgres import db_case as _database_fixture

identity_case = _identity_fixture
db_case = _database_fixture


def mailed_token(case, purpose):
    messages = [json.loads(path.read_text()) for path in Path(case.settings.development_mail_dir).glob("*.json")]
    return next(message["token"] for message in messages if message["purpose"] == purpose)


@pytest.mark.parametrize("operation", ["enroll", "confirm"])
@pytest.mark.parametrize("revocation", ["reset", "logout", "revoke"])
async def test_inflight_mfa_cannot_outlive_session_revocation(identity_case, monkeypatch, operation, revocation):
    case, reached, resume = identity_case, asyncio.Event(), asyncio.Event()
    client = case.client
    email = await case.register(client)
    await case.login(client, email)
    session_id = (await client.get("/v1/auth/me")).json()["session_id"]
    body = None
    if operation == "confirm":
        enrollment = await client.post("/v1/auth/mfa/enroll")
        assert enrollment.status_code == 200
        body = {"otp": pyotp.parse_uri(enrollment.json()["provisioning_uri"]).now()}

    original_throttle = identity.throttle

    async def pause_after_dependency(request, discriminator, maximum=10):
        await original_throttle(request, discriminator, maximum)
        if request.url.path == f"/v1/auth/mfa/{operation}":
            reached.set()
            await resume.wait()

    monkeypatch.setattr(identity, "throttle", pause_after_dependency)
    inflight = asyncio.create_task(client.post(f"/v1/auth/mfa/{operation}", json=body))
    try:
        await asyncio.wait_for(reached.wait(), 5)
        if revocation == "reset":
            requested = await client.post("/v1/auth/password-reset", json={"email": email})
            assert requested.status_code == 202
            revoked = await client.post("/v1/auth/password-reset/complete", json={
                "token": mailed_token(case, "reset_password"), "password": PASSWORD + "new"})
            assert revoked.status_code == 200
        elif revocation == "logout":
            revoked = await client.post("/v1/auth/logout")
            assert revoked.status_code == 204
        else:
            revoked = await client.delete(f"/v1/auth/sessions/{session_id}")
            assert revoked.status_code == 204
    finally:
        resume.set()
    response = await asyncio.wait_for(inflight, 5)
    assert response.status_code == 401
    assert response.json()["error"]["code"] == "session_invalid"
    async with case.engine.connect() as connection:
        assert await connection.scalar(select(func.count()).select_from(im.sessions).where(
            im.sessions.c.user_id == case.users[-1], im.sessions.c.revoked_at.is_(None))) == 0
        credential = (await connection.execute(select(im.credentials).where(
            im.credentials.c.user_id == case.users[-1]))).mappings().one()
        assert credential["totp_secret_ciphertext"] is None
        if revocation == "reset":
            assert credential["pending_totp_ciphertext"] is None
            assert credential["pending_totp_expires_at"] is None


async def test_concurrent_reset_requests_leave_one_valid_token(identity_case, monkeypatch):
    case, first_mail, second_mail, resume = identity_case, asyncio.Event(), asyncio.Event(), asyncio.Event()
    second_issuing = asyncio.Event()
    email = await case.register(case.client)
    original_mail = identity.enqueue_token
    original_issue = identity.issue_token
    issued_tokens = []
    issuing = 0

    async def observe_issue(connection, user_id, purpose):
        nonlocal issuing
        issuing += 1
        if issuing == 2:
            second_issuing.set()
        return await original_issue(connection, user_id, purpose)

    async def slow_first_mail(connection, settings, recipient, purpose, token):
        if purpose == "reset_password":
            issued_tokens.append(token)
            if len(issued_tokens) == 1:
                first_mail.set()
                await resume.wait()
            else:
                second_mail.set()
        await original_mail(connection, settings, recipient, purpose, token)

    monkeypatch.setattr(identity, "enqueue_token", slow_first_mail)
    monkeypatch.setattr(identity, "issue_token", observe_issue)
    first = asyncio.create_task(case.client.post("/v1/auth/password-reset", json={"email": email}))
    second = None
    try:
        await asyncio.wait_for(first_mail.wait(), 5)
        second = asyncio.create_task(case.client.post("/v1/auth/password-reset", json={"email": email}))
        await asyncio.wait_for(second_issuing.wait(), 5)
        # The first transaction has created a token but has not committed its
        # encrypted outbox intent. No mail file is written in this transaction.
        # The second request must wait on the user lock, including when its
        # snapshot cannot yet see any prior reset token to invalidate.
        with pytest.raises(TimeoutError):
            await asyncio.wait_for(second_mail.wait(), 0.2)
    finally:
        resume.set()
        results = await asyncio.wait_for(asyncio.gather(*[task for task in (first, second) if task]), 5)
    assert [result.status_code for result in results] == [202, 202]
    assert len(issued_tokens) == 2
    async with case.engine.connect() as connection:
        assert await connection.scalar(select(func.count()).select_from(im.tokens).where(
            im.tokens.c.user_id == case.users[-1], im.tokens.c.purpose == "reset_password",
            im.tokens.c.used_at.is_(None))) == 1
    invalid = await case.client.post("/v1/auth/password-reset/complete", json={
        "token": issued_tokens[0], "password": PASSWORD + "old"})
    assert invalid.status_code == 400
    valid = await case.client.post("/v1/auth/password-reset/complete", json={
        "token": issued_tokens[1], "password": PASSWORD + "new"})
    assert valid.status_code == 200


async def test_reset_invalidates_preexisting_sibling_tokens(identity_case):
    case = identity_case
    await case.register(case.client)
    tokens = [f"{uuid4().hex}.{secrets.token_urlsafe(32)}" for _ in range(2)]
    # Reproduce the persisted state from concurrent requests before serialization.
    async with case.engine.begin() as connection:
        for token in tokens:
            await connection.execute(insert(im.tokens).values(id=token.split(".")[0],
                user_id=case.users[-1], purpose="reset_password", verifier=identity.digest(token),
                expires_at=utcnow()+timedelta(minutes=30)))
    first = await case.client.post("/v1/auth/password-reset/complete", json={
        "token": tokens[0], "password": PASSWORD + "first"})
    assert first.status_code == 200
    stale = await case.client.post("/v1/auth/password-reset/complete", json={
        "token": tokens[1], "password": PASSWORD + "stale"})
    assert stale.status_code == 400
