"""Real identity waits, immutable stream sessions and unattended login expiry."""
import asyncio
from datetime import timedelta
from types import SimpleNamespace
from uuid import UUID

import pytest
from fastapi import HTTPException
from sqlalchemy import func, select, text, update
from sqlalchemy.ext.asyncio import AsyncConnection
from starlette.requests import Request

from messenger_platform_api import identity_models as im
from messenger_platform_api.identity import stream_cookie_user, stream_session_authority
from test_identity import identity_case as _identity_fixture, ORIGIN
from test_inbox_control import control_case as _control_fixture
from test_postgres import db_case as _database_fixture
from test_send_authorization_races import drain, sender, sender_context, wait_for_owned_lock

identity_case = _identity_fixture
db_case = _database_fixture
control_case = _control_fixture


def stream_request(case, *, method="GET", cookie=None, csrf=None):
    cookie = cookie or case.client.cookies.get("mp_dev_session")
    headers = [(b"cookie", ("mp_dev_session=" + cookie).encode()), (b"origin", ORIGIN.encode())]
    headers.append((b"x-csrf-token", (csrf or case.client.headers["X-CSRF-Token"]).encode()))
    return Request({"type": "http", "method": method, "path": "/", "headers": headers,
        "app": SimpleNamespace(state=SimpleNamespace(settings=case.settings, identity_engine=case.engine))})


async def login(case):
    email = await case.register(case.client)
    await case.login(case.client, email)
    return stream_request(case)


async def session_row(case, session_id):
    async with case.engine.connect() as connection:
        return dict((await connection.execute(select(im.sessions).where(im.sessions.c.id == session_id))).mappings().one())


async def test_stream_and_presence_authority_never_touch_login_idle_timer(identity_case):
    case = identity_case
    request = await login(case)
    original = await stream_cookie_user(request)
    before = await session_row(case, original["session_id"])
    for _ in range(3):
        assert await stream_cookie_user(request, original) == original
        batch = await stream_session_authority(request, [{"user_id": original["id"],
            **{key: original[key] for key in ("session_id", "mfa_generation", "recovery_generation")}}])
        assert batch == {original["session_id"]: {"user_id": original["id"], "mfa_verified": False,
            "mfa_generation": original["mfa_generation"], "recovery_generation": original["recovery_generation"]}}
    assert await session_row(case, original["session_id"]) == before
    invalid = stream_request(case, method="POST", csrf="invalid")
    with pytest.raises(HTTPException) as error:
        await stream_cookie_user(invalid, original)
    assert error.value.status_code == 403
    assert await session_row(case, original["session_id"]) == before


async def test_background_get_preserves_idle_timer_and_interactive_read_extends_it(identity_case):
    case = identity_case
    await login(case)
    session_id = UUID(case.client.cookies.get("mp_dev_session").split(".", 1)[0])
    async with case.engine.begin() as connection:
        now = await connection.scalar(select(func.clock_timestamp()))
        await connection.execute(update(im.sessions).where(im.sessions.c.id == session_id)
            .values(last_seen_at=now - timedelta(minutes=29)))
    before = await session_row(case, session_id)
    for _ in range(3):
        assert (await case.client.get("/v1/auth/me", headers={"X-MP-Background": "1"})).status_code == 200
    assert await session_row(case, session_id) == before
    assert (await case.client.get("/v1/auth/me")).status_code == 200
    after = await session_row(case, session_id)
    assert after["last_seen_at"] > before["last_seen_at"]
    async with case.engine.begin() as connection:
        await connection.execute(update(im.sessions).where(im.sessions.c.id == session_id)
            .values(last_seen_at=now - timedelta(minutes=31)))
    assert (await case.client.get("/v1/auth/me", headers={"X-MP-Background": "1"})).status_code == 401


@pytest.mark.parametrize("change", ["revocation", "absolute_expiry", "inactivity", "mfa_generation", "recovery_generation"])
async def test_stream_rechecks_original_authority_after_actual_identity_wait(identity_case, monkeypatch, change):
    case = identity_case
    request = await login(case)
    original_user = await stream_cookie_user(request)
    waiting, backend = asyncio.Event(), {}
    execute = AsyncConnection.execute

    async def observed(connection, statement, *args, **kwargs):
        sql = str(statement)
        table = "user_credentials" if change.endswith("generation") else "user_sessions"
        target = sql.startswith("SELECT " + table + ".") and getattr(statement, "_for_update_arg", None) is not None
        if sender_context.get() and target and not waiting.is_set():
            backend["pid"] = (await execute(connection, text("SELECT pg_backend_pid()"))).scalar_one()
            waiting.set()
        return await execute(connection, statement, *args, **kwargs)

    monkeypatch.setattr(AsyncConnection, "execute", observed)
    pending = None
    try:
        async with case.engine.begin() as blocker:
            blocker_pid = await blocker.scalar(text("SELECT pg_backend_pid()"))
            now = await blocker.scalar(select(func.clock_timestamp()))
            if change.endswith("generation"):
                await blocker.execute(update(im.credentials).where(im.credentials.c.user_id == original_user["id"])
                    .values(**{change: getattr(im.credentials.c, change) + 1}))
            else:
                values = {"revoked_at": now} if change == "revocation" else (
                    {"expires_at": now - timedelta(seconds=1)} if change == "absolute_expiry" else
                    {"last_seen_at": now - timedelta(minutes=31)})
                await blocker.execute(update(im.sessions).where(im.sessions.c.id == original_user["session_id"]).values(**values))
            pending = asyncio.create_task(sender(stream_cookie_user(request, original_user)))
            await wait_for_owned_lock(case.base.admin, waiting, backend, blocker_pid)
        with pytest.raises(HTTPException) as error:
            await asyncio.wait_for(pending, 5)
        assert error.value.status_code == 401
        batch = await stream_session_authority(request, [{"user_id": original_user["id"],
            **{key: original_user[key] for key in ("session_id", "mfa_generation", "recovery_generation")}}])
        assert batch == {}
    finally:
        if pending is not None:
            await drain(pending)


async def test_new_login_cannot_replace_original_stream_cookie(identity_case):
    case = identity_case
    request = await login(case)
    original = await stream_cookie_user(request)
    await case.login(case.client, (await case.client.get("/v1/auth/me")).json()["email"])
    with pytest.raises(HTTPException) as error:
        await stream_cookie_user(stream_request(case), original)
    assert error.value.status_code == 401


async def test_automatic_seen_post_keeps_idle_deadline_and_still_requires_csrf(control_case):
    case, client = control_case, control_case.operators[0]
    session_id = UUID(client.cookies.get("mp_dev_session").split(".", 1)[0])
    async with case.engine.begin() as connection:
        now = await connection.scalar(select(func.clock_timestamp()))
        await connection.execute(update(im.sessions).where(im.sessions.c.id == session_id)
            .values(last_seen_at=now - timedelta(minutes=29)))
    before = await session_row(case, session_id)
    route = f"/v1/conversations/{case.conversation_id}/seen"
    headers = {"X-MP-Background": "1"}
    assert (await client.post(route, headers=headers, json={"incoming_sequence": 0})).status_code == 200
    assert await session_row(case, session_id) == before
    denied = await client.post(route, headers={**headers, "X-CSRF-Token": "invalid"}, json={"incoming_sequence": 0})
    assert denied.status_code == 403 and denied.json()["error"]["code"] == "csrf_invalid"
    assert await session_row(case, session_id) == before
    async with case.engine.begin() as connection:
        await connection.execute(update(im.sessions).where(im.sessions.c.id == session_id)
            .values(last_seen_at=now - timedelta(minutes=31)))
    assert (await client.post(route, headers=headers, json={"incoming_sequence": 0})).status_code == 401
