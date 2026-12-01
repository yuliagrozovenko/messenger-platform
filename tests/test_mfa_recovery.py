"""Recovery and factor replacement against the dedicated PostgreSQL identity role."""
import asyncio
import json
from datetime import timedelta
from pathlib import Path
from uuid import UUID

import httpx
import pyotp
import pytest
from sqlalchemy import delete, func, select, update
from sqlalchemy.exc import DBAPIError

from messenger_platform_api import identity, identity_models as im
from messenger_platform_api.main import create_app
from messenger_platform_api.security import decrypt_secret, utcnow
from test_identity import identity_case as _identity_fixture, ORIGIN, PASSWORD
from test_identity_races import mailed_token
from test_postgres import db_case as _database_fixture

identity_case = _identity_fixture
db_case = _database_fixture


def client_for(case, *, cookie=None, csrf=None):
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=create_app(
        case.settings, case.base.engine, case.engine)), base_url=ORIGIN,
        headers={"Origin": ORIGIN, **({"X-CSRF-Token": csrf} if csrf else {})},
        cookies={"mp_dev_session": cookie} if cookie else {})


async def enrolled(case):
    client = case.client
    email = await case.register(client)
    await case.login(client, email)
    enrollment = await client.post("/v1/auth/mfa/enroll")
    totp = pyotp.parse_uri(enrollment.json()["provisioning_uri"])
    response = await client.post("/v1/auth/mfa/confirm", json={"otp": totp.now()})
    assert response.status_code == 200
    body = response.json()
    client.headers["X-CSRF-Token"] = body["csrf_token"]
    return email, totp, body["recovery_codes"]


async def recovery_login(case, email, code, client=None):
    target = client or case.client
    response = await target.post("/v1/auth/login", json={"email": email, "password": PASSWORD, "recovery_code": code})
    if response.status_code == 200:
        target.headers["X-CSRF-Token"] = response.json()["csrf_token"]
    return response


async def start(case, **factor):
    return await case.client.post("/v1/auth/mfa/replacement/start", json={"password": PASSWORD, **factor})


async def test_enrollment_issues_digest_only_codes_and_metadata_never_reveals_them(identity_case):
    case = identity_case
    _, _, codes = await enrolled(case)
    assert len(codes) == len(set(codes)) == 10
    assert all(len(code) == 40 and code.startswith("mrc1-") for code in codes)
    summary = await case.client.get("/v1/auth/mfa/recovery-codes")
    assert summary.json()["remaining"] == summary.json()["total"] == 10
    assert summary.json()["generated_at"]
    bootstrap = await case.client.get("/v1/auth/session", headers={"X-MP-Bootstrap": "1"})
    assert bootstrap.json()["authentication_method"] == "totp"
    assert bootstrap.json()["recovery_codes_remaining"] == 10
    assert bootstrap.json()["recovery_replacement_expires_at"] is None
    assert bootstrap.json()["mfa_replacement"] is None
    async with case.engine.connect() as connection:
        rows = (await connection.execute(select(im.recovery_codes).where(
            im.recovery_codes.c.user_id == case.users[-1]))).mappings().all()
        assert len(rows) == 10 and {row["verifier"] for row in rows} == {
            identity.recovery_digest(case.users[-1], code) for code in codes}
        stored = str([dict(row) for row in rows])
    notices = [path.read_text() for path in Path(case.settings.development_mail_dir).glob("security-*.json")]
    assert len(notices) == 1 and json.loads(notices[0])["event"] == "mfa.enrolled"
    for code in codes:
        assert code not in summary.text + bootstrap.text + stored + "".join(notices)
    for table in (im.recovery_codes, im.replacements, im.notifications):
        with pytest.raises(DBAPIError):
            async with case.base.engine.connect() as connection:
                await connection.execute(select(table))


async def test_recovery_login_is_atomic_one_use_and_revokes_prior_sessions(identity_case):
    case = identity_case
    email, _, codes = await enrolled(case)
    old_cookie = case.client.cookies.get("mp_dev_session")
    async with client_for(case) as first, client_for(case) as second:
        responses = await asyncio.gather(recovery_login(case, email, codes[0].upper(), first),
            recovery_login(case, email, codes[0], second))
        assert sorted(response.status_code for response in responses) == [200, 401]
        successful = next(response for response in responses if response.status_code == 200)
        assert successful.json()["mfa_verified"] is True
        assert successful.json()["authentication_method"] == "recovery_code"
        assert successful.json()["recovery_codes_remaining"] == 9
        assert successful.json()["recovery_replacement_expires_at"]
    assert (await case.client.get("/v1/auth/me", headers={"Cookie": "mp_dev_session=" + old_cookie})).status_code == 401
    async with case.engine.connect() as connection:
        assert await connection.scalar(select(func.count()).select_from(im.recovery_codes).where(
            im.recovery_codes.c.user_id == case.users[-1], im.recovery_codes.c.used_at.is_not(None))) == 1
        assert await connection.scalar(select(func.count()).select_from(im.sessions).where(
            im.sessions.c.user_id == case.users[-1], im.sessions.c.revoked_at.is_(None))) == 1


async def test_password_and_exactly_one_factor_are_required_without_consuming_code(identity_case):
    case = identity_case
    email, totp, codes = await enrolled(case)
    for fields, status in (({"password": PASSWORD + "wrong", "recovery_code": codes[0]}, 401),
            ({"password": PASSWORD}, 401),
            ({"password": PASSWORD, "recovery_code": codes[0], "otp": totp.now()}, 422),
            ({"password": PASSWORD, "recovery_code": "mrc1-" + "!" * 35}, 401)):
        response = await case.client.post("/v1/auth/login", json={"email": email, **fields})
        assert response.status_code == status
        assert codes[0] not in response.text
    assert (await case.client.get("/v1/auth/mfa/recovery-codes")).json()["remaining"] == 10
    assert (await recovery_login(case, email, codes[0])).status_code == 200


async def test_last_recovery_code_can_replace_lost_device_without_lowering_owner_mfa(identity_case):
    case = identity_case
    email, old_totp, codes = await enrolled(case)
    tenant = await case.workspace(case.client)
    async with case.engine.begin() as connection:
        await connection.execute(update(im.recovery_codes).where(im.recovery_codes.c.user_id == case.users[-1],
            im.recovery_codes.c.verifier != identity.recovery_digest(case.users[-1], codes[0])).values(revoked_at=utcnow()))
    login = await recovery_login(case, email, codes[0])
    assert login.status_code == 200 and login.json()["recovery_codes_remaining"] == 0
    recovery_cookie = case.client.cookies.get("mp_dev_session")
    assert (await case.client.get("/v1/accounts", headers={"X-Workspace-ID": tenant})).status_code == 200
    response = await start(case)
    assert response.status_code == 200
    body = response.json()
    new_totp = pyotp.parse_uri(body["provisioning_uri"])
    assert new_totp.secret != old_totp.secret
    async with case.engine.connect() as connection:
        current = (await connection.execute(select(im.credentials).where(im.credentials.c.user_id == case.users[-1]))).mappings().one()
        assert decrypt_secret(current["totp_secret_ciphertext"], case.settings.encryption_key) == old_totp.secret
    bootstrap = await case.client.get("/v1/auth/session", headers={"X-MP-Bootstrap": "1"})
    assert bootstrap.json()["mfa_replacement"] == body["mfa_replacement"]
    assert "provisioning_uri" not in bootstrap.text and new_totp.secret not in bootstrap.text
    completed = await case.client.post("/v1/auth/mfa/replacement/confirm", json={
        "replacement_id": body["replacement_id"], "otp": new_totp.now()})
    assert completed.status_code == 200
    result = completed.json()
    assert result["mfa_verified"] and result["mfa_enrolled"] and result["authentication_method"] == "totp"
    assert len(result["recovery_codes"]) == result["recovery_codes_remaining"] == 10
    assert result["mfa_replacement"] is None and result["recovery_replacement_expires_at"] is None
    assert set(codes).isdisjoint(result["recovery_codes"])
    case.client.headers["X-CSRF-Token"] = result["csrf_token"]
    assert (await case.client.get("/v1/auth/me", headers={"Cookie": "mp_dev_session=" + recovery_cookie})).status_code == 401
    assert (await case.client.get("/v1/accounts", headers={"X-Workspace-ID": tenant})).status_code == 200
    async with case.engine.connect() as connection:
        current = (await connection.execute(select(im.credentials).where(im.credentials.c.user_id == case.users[-1]))).mappings().one()
        assert decrypt_secret(current["totp_secret_ciphertext"], case.settings.encryption_key) == new_totp.secret
        attempt = (await connection.execute(select(im.replacements).where(im.replacements.c.id == UUID(body["replacement_id"])))).mappings().one()
        assert attempt["state"] == "confirmed" and attempt["secret_ciphertext"] is None
    assert (await recovery_login(case, email, codes[1])).status_code == 401


async def test_recent_recovery_allowance_requires_fresh_password_and_does_not_rotate_codes(identity_case):
    case = identity_case
    email, _, codes = await enrolled(case)
    assert (await start(case)).status_code == 403  # A TOTP-authenticated cookie alone is insufficient.
    login = await recovery_login(case, email, codes[0])
    assert login.status_code == 200
    assert (await case.client.post("/v1/auth/mfa/replacement/start", json={"password": PASSWORD + "bad"})).status_code == 401
    assert (await case.client.post("/v1/auth/mfa/recovery-codes/rotate", json={"password": PASSWORD})).status_code == 403
    assert (await start(case, recovery_code=codes[0])).status_code == 401  # Explicit used factor cannot fall back to the session allowance.
    async with case.engine.begin() as connection:
        await connection.execute(update(im.sessions).where(im.sessions.c.id == UUID(login.json()["session_id"]))
            .values(created_at=utcnow() - timedelta(minutes=6)))
    assert (await start(case)).status_code == 403
    assert (await start(case, recovery_code=codes[1])).status_code == 200


async def test_code_rotation_requires_fresh_factor_and_invalidates_previous_set(identity_case):
    case = identity_case
    email, _, codes = await enrolled(case)
    wrong = await case.client.post("/v1/auth/mfa/recovery-codes/rotate", json={
        "password": PASSWORD + "bad", "recovery_code": codes[0]})
    assert wrong.status_code == 401
    response = await case.client.post("/v1/auth/mfa/recovery-codes/rotate", json={
        "password": PASSWORD, "recovery_code": codes[0]})
    assert response.status_code == 200
    assert response.json()["remaining"] == 10 and set(codes).isdisjoint(response.json()["recovery_codes"])
    assert (await recovery_login(case, email, codes[1])).status_code == 401
    assert (await recovery_login(case, email, response.json()["recovery_codes"][0])).status_code == 200


async def test_existing_enrolled_user_can_issue_first_set_with_password_and_fresh_totp(identity_case):
    case = identity_case
    _, totp, _ = await enrolled(case)
    async with case.base.admin.begin() as connection:
        await connection.execute(delete(im.recovery_codes).where(im.recovery_codes.c.user_id == case.users[-1]))
        await connection.execute(update(im.credentials).where(im.credentials.c.user_id == case.users[-1])
            .values(recovery_generation=0, last_totp_counter=-1))
    assert (await case.client.get("/v1/auth/mfa/recovery-codes")).json() == {"remaining": 0, "total": 10, "generated_at": None}
    submitted_otp = totp.now()
    response = await case.client.post("/v1/auth/mfa/recovery-codes/rotate", json={"password": PASSWORD, "otp": submitted_otp})
    assert response.status_code == 200 and len(response.json()["recovery_codes"]) == 10
    # Replay the exact submitted code even if the clock crosses a TOTP boundary
    # while the first request is processed; a fresh code is a different intent.
    assert (await start(case, otp=submitted_otp)).status_code == 401


async def test_replacement_is_session_bound_and_cancel_does_not_disable_existing_factor(identity_case):
    case = identity_case
    email, totp, codes = await enrolled(case)
    async with case.engine.begin() as connection:
        await connection.execute(update(im.credentials).where(im.credentials.c.user_id == case.users[-1]).values(last_totp_counter=-1))
    async with client_for(case) as other:
        login = await other.post("/v1/auth/login", json={"email": email, "password": PASSWORD, "otp": totp.now()})
        assert login.status_code == 200
        other.headers["X-CSRF-Token"] = login.json()["csrf_token"]
        body = (await start(case, recovery_code=codes[0])).json()
        new_totp = pyotp.parse_uri(body["provisioning_uri"])
        assert (await other.post("/v1/auth/mfa/replacement/confirm", json={
            "replacement_id": body["replacement_id"], "otp": new_totp.now()})).status_code == 404
        assert (await other.get("/v1/auth/session", headers={"X-MP-Bootstrap": "1"})).json()["mfa_replacement"] is None
    assert (await case.client.post("/v1/auth/mfa/replacement/cancel", json={"replacement_id": body["replacement_id"]})).status_code == 204
    assert (await case.client.post("/v1/auth/mfa/replacement/cancel", json={"replacement_id": body["replacement_id"]})).status_code == 204
    async with case.engine.connect() as connection:
        row = (await connection.execute(select(im.replacements).where(im.replacements.c.id == UUID(body["replacement_id"])))).mappings().one()
        assert row["state"] == "cancelled" and row["secret_ciphertext"] is None
        current = await connection.scalar(select(im.credentials.c.totp_secret_ciphertext).where(im.credentials.c.user_id == case.users[-1]))
        assert decrypt_secret(current, case.settings.encryption_key) == totp.secret


async def test_expired_and_superseded_replacement_cannot_change_factor(identity_case):
    case = identity_case
    _, _, codes = await enrolled(case)
    first = (await start(case, recovery_code=codes[0])).json()
    second = (await start(case, recovery_code=codes[1])).json()
    assert (await case.client.post("/v1/auth/mfa/replacement/confirm", json={
        "replacement_id": first["replacement_id"], "otp": pyotp.parse_uri(first["provisioning_uri"]).now()})).status_code == 404
    async with case.engine.begin() as connection:
        await connection.execute(update(im.replacements).where(im.replacements.c.id == UUID(second["replacement_id"]))
            .values(expires_at=utcnow() - timedelta(seconds=1)))
    result = await case.client.post("/v1/auth/mfa/replacement/confirm", json={
        "replacement_id": second["replacement_id"], "otp": pyotp.parse_uri(second["provisioning_uri"]).now()})
    assert result.status_code == 409 and result.json()["error"]["code"] == "mfa_replacement_expired"
    async with case.engine.connect() as connection:
        rows = (await connection.execute(select(im.replacements).where(im.replacements.c.user_id == case.users[-1]))).mappings().all()
        assert {row["state"] for row in rows} == {"cancelled", "expired"}
        assert all(row["secret_ciphertext"] is None for row in rows)


@pytest.mark.parametrize("operation", ["rotate", "start", "confirm"])
@pytest.mark.parametrize("revocation", ["logout", "reset"])
async def test_pending_recovery_mutation_rechecks_session_after_revocation(identity_case, monkeypatch, operation, revocation):
    case = identity_case
    email, _, codes = await enrolled(case)
    body = {"password": PASSWORD, "recovery_code": codes[0]}
    path = "/v1/auth/mfa/recovery-codes/rotate" if operation == "rotate" else "/v1/auth/mfa/replacement/" + operation
    if operation == "confirm":
        prepared = (await start(case, recovery_code=codes[1])).json()
        body = {"replacement_id": prepared["replacement_id"], "otp": pyotp.parse_uri(prepared["provisioning_uri"]).now()}
    entered, resume = asyncio.Event(), asyncio.Event()
    original = identity.throttle

    async def pause_after_dependency(request, *args, **kwargs):
        await original(request, *args, **kwargs)
        if request.url.path == path:
            entered.set()
            await resume.wait()

    monkeypatch.setattr(identity, "throttle", pause_after_dependency)
    pending = asyncio.create_task(case.client.post(path, json=body))
    try:
        await asyncio.wait_for(entered.wait(), 5)
        if revocation == "logout":
            assert (await case.client.post("/v1/auth/logout")).status_code == 204
        else:
            assert (await case.client.post("/v1/auth/password-reset", json={"email": email})).status_code == 202
            assert (await case.client.post("/v1/auth/password-reset/complete", json={
                "token": mailed_token(case, "reset_password"), "password": PASSWORD + "new"})).status_code == 200
    finally:
        resume.set()
    result = await asyncio.wait_for(pending, 5)
    assert result.status_code == 401
    async with case.engine.connect() as connection:
        assert await connection.scalar(select(im.credentials.c.mfa_generation).where(im.credentials.c.user_id == case.users[-1])) == 1
        assert await connection.scalar(select(im.credentials.c.recovery_generation).where(im.credentials.c.user_id == case.users[-1])) == 1
        assert await connection.scalar(select(im.recovery_codes.c.used_at).where(
            im.recovery_codes.c.user_id == case.users[-1], im.recovery_codes.c.verifier == identity.recovery_digest(case.users[-1], codes[0]))) is None


async def test_concurrent_confirm_creates_one_new_factor_and_one_recovery_set(identity_case):
    case = identity_case
    _, _, codes = await enrolled(case)
    body = (await start(case, recovery_code=codes[0])).json()
    payload = {"replacement_id": body["replacement_id"], "otp": pyotp.parse_uri(body["provisioning_uri"]).now()}
    responses = await asyncio.gather(*(case.client.post("/v1/auth/mfa/replacement/confirm", json=payload) for _ in range(2)))
    assert sorted(response.status_code for response in responses) == [200, 401]
    async with case.engine.connect() as connection:
        credential = (await connection.execute(select(im.credentials).where(im.credentials.c.user_id == case.users[-1]))).mappings().one()
        assert credential["mfa_generation"] == credential["recovery_generation"] == 2
        assert await connection.scalar(select(func.count()).select_from(im.recovery_codes).where(
            im.recovery_codes.c.user_id == case.users[-1], im.recovery_codes.c.revoked_at.is_(None))) == 10


async def test_failed_recovery_transaction_rolls_back_code_and_session_revocation(identity_case, monkeypatch):
    case = identity_case
    email, _, codes = await enrolled(case)
    original = identity.notify_security

    async def fail(connection, user_id, event, settings):
        if event == "mfa.recovery_login":
            raise RuntimeError("synthetic_precommit_failure")
        await original(connection, user_id, event, settings)

    monkeypatch.setattr(identity, "notify_security", fail)
    with pytest.raises(RuntimeError, match="synthetic_precommit_failure"):
        await recovery_login(case, email, codes[0])
    assert (await case.client.get("/v1/auth/me")).status_code == 200
    assert (await case.client.get("/v1/auth/mfa/recovery-codes")).json()["remaining"] == 10
    monkeypatch.setattr(identity, "notify_security", original)
    assert (await recovery_login(case, email, codes[0])).status_code == 200


async def test_notification_disk_failure_keeps_committed_recovery_and_durable_notice(identity_case, monkeypatch):
    case = identity_case
    email, _, codes = await enrolled(case)
    from messenger_platform_api.identity_mail import LocalMailTransport, MailDeliveryError
    original = LocalMailTransport.send

    async def fail_security_file(transport, mail_id, payload):
        if payload["purpose"] == "security_notification":
            raise MailDeliveryError("local_mail_unavailable")
        return await original(transport, mail_id, payload)

    monkeypatch.setattr(LocalMailTransport, "send", fail_security_file)
    result = await recovery_login(case, email, codes[0])
    assert result.status_code == 200 and result.json()["recovery_codes_remaining"] == 9
    async with case.engine.connect() as connection:
        assert await connection.scalar(select(func.count()).select_from(im.notifications).where(
            im.notifications.c.user_id == case.users[-1], im.notifications.c.local_delivered_at.is_(None))) == 1
    monkeypatch.setattr(LocalMailTransport, "send", original)
    # Durable delivery failures use backoff. Make this own fixture due rather
    # than removing the production retry bound from the implementation.
    async with case.engine.begin() as connection:
        await connection.execute(update(im.email_outbox).where(im.email_outbox.c.user_id == case.users[-1],
            im.email_outbox.c.state == "pending").values(next_attempt_at=utcnow()-timedelta(seconds=1)))
    # Another successful identity security action retries the queued notice.
    assert (await start(case)).status_code == 200
    async with case.engine.connect() as connection:
        assert await connection.scalar(select(func.count()).select_from(im.notifications).where(
            im.notifications.c.user_id == case.users[-1], im.notifications.c.local_delivered_at.is_(None))) == 0


async def test_recovery_codes_are_user_bound_and_cookie_mutations_require_csrf(identity_case):
    case = identity_case
    email_a, _, codes = await enrolled(case)
    user_a = case.users[-1]
    response = await case.client.post("/v1/auth/mfa/replacement/start",
        headers={"X-CSRF-Token": "invalid"}, json={"password": PASSWORD, "recovery_code": codes[0]})
    assert response.status_code == 403
    response = await case.client.post("/v1/auth/mfa/recovery-codes/rotate",
        headers={"Origin": "https://attacker.example"}, json={"password": PASSWORD, "recovery_code": codes[0]})
    assert response.status_code == 403
    async with client_for(case) as other:
        email_b = await case.register(other)
        await case.login(other, email_b)
        await case.mfa(other)
        attempted = await recovery_login(case, email_b, codes[0], other)
        assert attempted.status_code == 401
    async with case.engine.connect() as connection:
        assert await connection.scalar(select(im.recovery_codes.c.used_at).where(
            im.recovery_codes.c.user_id == user_a, im.recovery_codes.c.verifier == identity.recovery_digest(user_a, codes[0]))) is None
    assert (await recovery_login(case, email_a, codes[0])).status_code == 200
