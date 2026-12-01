"""Same-session CSRF recovery and revocation fencing against real PostgreSQL."""
import asyncio
from datetime import timedelta
from uuid import UUID

import pytest
from sqlalchemy import select, update

from messenger_platform_api import identity, identity_models as im
from messenger_platform_api.security import decrypt_secret, utcnow
from test_identity import identity_case as _identity_fixture, ORIGIN, PASSWORD
from test_identity_races import mailed_token
from test_postgres import db_case as _database_fixture

identity_case = _identity_fixture
db_case = _database_fixture
BOOTSTRAP = {"X-MP-Bootstrap": "1"}


async def test_bootstrap_recovers_stable_encrypted_csrf_without_renewing_session(identity_case):
    case, client = identity_case, identity_case.client
    anonymous = await client.get("/v1/auth/session", headers=BOOTSTRAP)
    assert anonymous.status_code == 401
    await case.login(client, await case.register(client))
    original_cookie = client.cookies.get("mp_dev_session")
    original_csrf = client.headers["X-CSRF-Token"]
    first, second = await asyncio.gather(*[
        client.get("/v1/auth/session", headers=BOOTSTRAP) for _ in range(2)])
    assert first.status_code == second.status_code == 200
    body = first.json()
    assert body == second.json()
    assert body["csrf_token"] == original_csrf
    assert not body["mfa_verified"] and not body["mfa_enrolled"]
    assert body["mfa_enrollment_expires_at"] is None
    assert client.cookies.get("mp_dev_session") == original_cookie
    for response in [anonymous, first, second]:
        assert response.headers["cache-control"] == "no-store"
        assert "set-cookie" not in response.headers
    async with case.engine.connect() as connection:
        sessions = (await connection.execute(select(im.sessions).where(
            im.sessions.c.user_id == case.users[-1]))).mappings().all()
    assert len(sessions) == 1
    row = sessions[0]
    assert row["expires_at"].isoformat() == body["expires_at"]
    assert row["created_at"].isoformat() == body["authenticated_at"]
    assert original_csrf not in row["csrf_ciphertext"]
    assert decrypt_secret(row["csrf_ciphertext"], case.settings.encryption_key) == original_csrf
    client.headers["X-CSRF-Token"] = second.json()["csrf_token"]
    assert (await client.post("/v1/auth/mfa/enroll")).status_code == 200
    pending = (await client.get("/v1/auth/session", headers=BOOTSTRAP)).json()
    assert pending["mfa_enrollment_expires_at"]
    assert not pending["mfa_verified"] and not pending["mfa_enrolled"]
    assert "provisioning_uri" not in pending and "ciphertext" not in str(pending)
    # Recovery in another tab leaves the original CSRF usable too.
    client.headers["X-CSRF-Token"] = original_csrf
    assert (await client.post("/v1/auth/logout")).status_code == 204


@pytest.mark.parametrize("mode", ["missing_header", "wrong_origin", "cross_site", "same_site", "null_origin", "wrong_referrer", "no_origin_evidence"])
async def test_bootstrap_rejects_untrusted_reads_before_touching_session(identity_case, mode):
    case, client = identity_case, identity_case.client
    await case.login(client, await case.register(client))
    session_id = UUID((await client.get("/v1/auth/me")).json()["session_id"])
    async with case.engine.connect() as connection:
        before = await connection.scalar(select(im.sessions.c.last_seen_at).where(im.sessions.c.id == session_id))
    request = client.build_request("GET", "/v1/auth/session", headers=BOOTSTRAP)
    if mode == "missing_header":
        del request.headers["X-MP-Bootstrap"]
    elif mode == "wrong_origin":
        request.headers["Origin"] = "https://attacker.example"
        request.headers["Sec-Fetch-Site"] = "same-origin"
    elif mode in ("cross_site", "same_site"):
        request.headers["Sec-Fetch-Site"] = mode.replace("_", "-")
    elif mode == "null_origin":
        request.headers["Origin"] = "null"
    else:
        del request.headers["Origin"]
        if mode == "wrong_referrer":
            request.headers["Referer"] = "https://attacker.example/" + ORIGIN
    response = await client.send(request)
    assert response.status_code == 403
    assert "csrf_token" not in response.text and "set-cookie" not in response.headers
    assert response.headers["cache-control"] == "no-store"
    async with case.engine.connect() as connection:
        assert await connection.scalar(select(im.sessions.c.last_seen_at).where(im.sessions.c.id == session_id)) == before


@pytest.mark.parametrize("evidence", ["metadata", "referrer"])
async def test_bootstrap_supports_browser_get_without_origin(identity_case, evidence):
    case, client = identity_case, identity_case.client
    await case.login(client, await case.register(client))
    request = client.build_request("GET", "/v1/auth/session", headers=BOOTSTRAP)
    del request.headers["Origin"]
    request.headers["Sec-Fetch-Site" if evidence == "metadata" else "Referer"] = "same-origin" if evidence == "metadata" else ORIGIN + "/?workspace=test"
    assert (await client.send(request)).status_code == 200


@pytest.mark.parametrize("state", ["revoked", "idle_expired", "absolute_expired"])
async def test_bootstrap_cannot_restore_invalid_sessions(identity_case, state):
    case, client = identity_case, identity_case.client
    await case.login(client, await case.register(client))
    session_id = UUID((await client.get("/v1/auth/me")).json()["session_id"])
    values = {"revoked_at": utcnow()} if state == "revoked" else (
        {"last_seen_at": utcnow() - timedelta(minutes=31)} if state == "idle_expired"
        else {"expires_at": utcnow() - timedelta(seconds=1)})
    async with case.engine.begin() as connection:
        await connection.execute(update(im.sessions).where(im.sessions.c.id == session_id).values(**values))
    response = await client.get("/v1/auth/session", headers=BOOTSTRAP)
    assert response.status_code == 401
    assert "csrf_token" not in response.text and "set-cookie" not in response.headers


async def test_legacy_session_explicitly_requires_login_without_claiming_logout(identity_case):
    case, client = identity_case, identity_case.client
    await case.login(client, await case.register(client))
    cookie = client.cookies.get("mp_dev_session")
    session_id = UUID((await client.get("/v1/auth/me")).json()["session_id"])
    async with case.engine.begin() as connection:
        await connection.execute(update(im.sessions).where(im.sessions.c.id == session_id).values(csrf_ciphertext=None))
    response = await client.get("/v1/auth/session", headers=BOOTSTRAP)
    assert response.status_code == 409
    assert response.json()["error"]["code"] == "session_reauthentication_required"
    assert "set-cookie" not in response.headers
    assert client.cookies.get("mp_dev_session") == cookie
    assert (await client.get("/v1/auth/me")).status_code == 200
    assert (await client.post("/v1/auth/logout")).status_code == 204


@pytest.mark.parametrize("revocation", ["logout", "revoke", "reset", "mfa"])
async def test_bootstrap_waiting_for_identity_lock_cannot_outlive_revocation(identity_case, monkeypatch, revocation):
    case, client = identity_case, identity_case.client
    email = await case.register(client)
    await case.login(client, email)
    session_id = (await client.get("/v1/auth/me")).json()["session_id"]
    if revocation == "mfa":
        import pyotp
        enrollment = await client.post("/v1/auth/mfa/enroll")
        totp = pyotp.parse_uri(enrollment.json()["provisioning_uri"])
    reached, resume = asyncio.Event(), asyncio.Event()
    original = identity.lock_current_identity

    async def pause_first_lock(connection, user):
        if not reached.is_set():
            reached.set()
            await resume.wait()
        return await original(connection, user)

    monkeypatch.setattr(identity, "lock_current_identity", pause_first_lock)
    inflight = asyncio.create_task(client.get("/v1/auth/session", headers=BOOTSTRAP))
    try:
        await asyncio.wait_for(reached.wait(), 5)
        if revocation == "logout":
            assert (await client.post("/v1/auth/logout")).status_code == 204
        elif revocation == "revoke":
            assert (await client.delete("/v1/auth/sessions/" + session_id)).status_code == 204
        elif revocation == "reset":
            assert (await client.post("/v1/auth/password-reset", json={"email": email})).status_code == 202
            assert (await client.post("/v1/auth/password-reset/complete", json={
                "token": mailed_token(case, "reset_password"), "password": PASSWORD + "new"})).status_code == 200
        else:
            response = await client.post("/v1/auth/mfa/confirm", json={"otp": totp.now()})
            assert response.status_code == 200
            client.headers["X-CSRF-Token"] = response.json()["csrf_token"]
    finally:
        resume.set()
    result = await asyncio.wait_for(inflight, 5)
    assert result.status_code == 401 and "csrf_token" not in result.text
    if revocation == "mfa":
        current = (await client.get("/v1/auth/session", headers=BOOTSTRAP)).json()
        assert current["mfa_verified"] and current["mfa_enrolled"]
        assert current["mfa_enrollment_expires_at"] is None
        assert current["csrf_token"] == client.headers["X-CSRF-Token"]
