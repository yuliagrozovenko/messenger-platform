"""Revocation while a send waits on owned PostgreSQL locks, without timing guesses."""
import asyncio
from contextvars import ContextVar
from datetime import timedelta
import json
from pathlib import Path
from uuid import UUID

import pytest
from sqlalchemy import func, select, text, update
from sqlalchemy.ext.asyncio import AsyncSession

from messenger_platform_api import models as m
from messenger_platform_api.db import tenant_session
from messenger_platform_api.security import utcnow
from test_identity import identity_case as _identity_fixture, PASSWORD
from test_postgres import db_case as _database_fixture

identity_case = _identity_fixture
db_case = _database_fixture
sender_context = ContextVar("send_authorization_race_sender", default=False)


async def sender(awaitable):
    context = sender_context.set(True)
    try:
        return await awaitable
    finally:
        sender_context.reset(context)


def observe_sender_lock(monkeypatch, kind):
    """Observe only this request and capture its actual backend before the wait."""
    waiting, backend = asyncio.Event(), {}
    execute = AsyncSession.execute

    async def observed(session, statement, *args, **kwargs):
        sql = str(statement)
        if kind == "advisory":
            target = "pg_advisory_xact_lock" in sql
        elif kind == "quota":
            target = sql.startswith("UPDATE workspace_quotas ")
        elif kind == "workspace":
            target = sql.startswith("SELECT workspaces.id") and any(
                lock in sql for lock in ("FOR UPDATE", "FOR NO KEY UPDATE"))
        else:
            target = sql.startswith("SELECT messenger_accounts.") and "FOR UPDATE" in sql
        if sender_context.get() and target and not waiting.is_set():
            backend["pid"] = (await execute(session, text("SELECT pg_backend_pid()"))).scalar_one()
            waiting.set()
        return await execute(session, statement, *args, **kwargs)

    monkeypatch.setattr(AsyncSession, "execute", observed)
    return waiting, backend


async def wait_for_owned_lock(admin, waiting, backend, blocker_pid):
    await asyncio.wait_for(waiting.wait(), 5)

    async def inspect():
        async with admin.connect() as connection:
            while True:
                # Stats readers can cache a snapshot for a transaction. Refresh
                # it while polling so an initially runnable backend becomes visible.
                await connection.execute(text("SELECT pg_stat_clear_snapshot()"))
                row = (await connection.execute(text(
                    "SELECT wait_event_type, pg_blocking_pids(pid) AS blockers "
                    "FROM pg_stat_activity WHERE pid=:pid"), backend)).mappings().first()
                if row and row["wait_event_type"] == "Lock" and blocker_pid in row["blockers"]:
                    return
                await asyncio.sleep(0.01)

    await asyncio.wait_for(inspect(), 5)


async def admission_snapshot(engine, tenant, account):
    async with tenant_session(engine, tenant) as session:
        result = {}
        for table in (m.messages, m.outbox, m.usage):
            result[table.name] = [dict(row) for row in (await session.execute(select(table)
                .where(table.c.account_id == account).order_by(table.c.id))).mappings()]
        result["message_acceptance_audit"] = [dict(row) for row in (await session.execute(select(m.audit)
            .where(m.audit.c.action == "message.accepted").order_by(m.audit.c.id))).mappings()]
        result["quota"] = dict((await session.execute(select(m.quotas))).mappings().one())
        return result


async def own_key(case):
    tenant, account = UUID(case.a["tenant_id"]), UUID(case.a["account_id"])
    async with tenant_session(case.engine, tenant) as session:
        await session.execute(update(m.api_keys).where(m.api_keys.c.id == UUID(case.a["api_key_id"]))
            .values(created_by_user_id=UUID(case.a["user_id"])))
        await session.execute(update(m.memberships).where(m.memberships.c.user_id == UUID(case.a["user_id"]))
            .values(all_accounts=False, account_ids=[account]))
    return tenant, account


async def revoke_key_access(case, tenant, revocation):
    async with tenant_session(case.engine, tenant) as session:
        table = m.api_keys if revocation == "key" else m.memberships
        predicate = (table.c.id == UUID(case.a["api_key_id"]) if revocation == "key" else
            table.c.user_id == UUID(case.a["user_id"]))
        await session.execute(update(table).where(predicate).values(revoked_at=utcnow()))


async def cookie_setup(case):
    email = await case.register(case.client)
    await case.login(case.client, email)
    await case.mfa(case.client)
    tenant = UUID(await case.workspace(case.client))
    account = UUID(await case.account(case.client))
    session = (await case.client.get("/v1/auth/me")).json()["session_id"]
    return email, tenant, account, session


async def revoke_cookie(case, email, session, revocation):
    if revocation == "logout":
        assert (await case.client.post("/v1/auth/logout")).status_code == 204
    elif revocation == "session":
        assert (await case.client.delete(f"/v1/auth/sessions/{session}")).status_code == 204
    else:
        assert (await case.client.post("/v1/auth/password-reset", json={"email": email})).status_code == 202
        files = (json.loads(path.read_text()) for path in Path(case.settings.development_mail_dir).glob("*.json"))
        token = next(mail["token"] for mail in files if mail["recipient"] == email and mail["purpose"] == "reset_password")
        completed = await case.client.post("/v1/auth/password-reset/complete",
            json={"token": token, "password": PASSWORD + "-send-race"})
        assert completed.status_code == 200


async def drain(task):
    # Failure of a barrier/assertion must not leave a request using a fixture
    # connection after its scoped rows are removed by teardown.
    if not task.done():
        task.cancel()
    await asyncio.gather(task, return_exceptions=True)


@pytest.mark.parametrize("revocation", ["key", "membership"])
async def test_key_replay_after_advisory_wait_rechecks_revocation(db_case, monkeypatch, revocation):
    case = db_case
    tenant, account = await own_key(case)
    idem = "owned-authorization-replay"
    first = await case.client.post("/v1/messages", headers=case.headers(idem=idem), json=case.body())
    assert first.status_code == 202
    before = await admission_snapshot(case.engine, tenant, account)
    waiting, backend = observe_sender_lock(monkeypatch, "advisory")
    pending = None
    try:
        async with tenant_session(case.engine, tenant) as blocker:
            blocker_pid = await blocker.scalar(text("SELECT pg_backend_pid()"))
            await blocker.execute(text("SELECT pg_advisory_xact_lock(hashtextextended(:scope, 0))"),
                {"scope": f"{tenant}:{account}:send:{idem}"})
            pending = asyncio.create_task(sender(case.client.post("/v1/messages",
                headers=case.headers(idem=idem), json=case.body())))
            await wait_for_owned_lock(case.admin, waiting, backend, blocker_pid)
            await revoke_key_access(case, tenant, revocation)
        response = await asyncio.wait_for(pending, 5)
        assert response.status_code == 401 and response.json()["error"]["code"] == "invalid_api_key"
        assert "message_id" not in response.json() and "status" not in response.json()
        assert await admission_snapshot(case.engine, tenant, account) == before
    finally:
        if pending:
            await drain(pending)


@pytest.mark.parametrize("revocation", ["logout", "reset"])
async def test_cookie_replay_after_advisory_wait_rechecks_original_session(identity_case, monkeypatch, revocation):
    case = identity_case
    email, tenant, account, session = await cookie_setup(case)
    idem, body = "owned-cookie-replay", case.body(str(account))
    first = await case.client.post("/v1/messages", headers={"Idempotency-Key": idem}, json=body)
    assert first.status_code == 202
    before = await admission_snapshot(case.base.engine, tenant, account)
    waiting, backend = observe_sender_lock(monkeypatch, "advisory")
    pending = None
    try:
        async with tenant_session(case.base.engine, tenant) as blocker:
            blocker_pid = await blocker.scalar(text("SELECT pg_backend_pid()"))
            await blocker.execute(text("SELECT pg_advisory_xact_lock(hashtextextended(:scope, 0))"),
                {"scope": f"{tenant}:{account}:send:{idem}"})
            pending = asyncio.create_task(sender(case.client.post("/v1/messages",
                headers={"Idempotency-Key": idem}, json=body)))
            await wait_for_owned_lock(case.base.admin, waiting, backend, blocker_pid)
            await revoke_cookie(case, email, session, revocation)
        response = await asyncio.wait_for(pending, 5)
        assert response.status_code == 401 and response.json()["error"]["code"] == "session_invalid"
        assert "message_id" not in response.json() and "status" not in response.json()
        assert await admission_snapshot(case.base.engine, tenant, account) == before
    finally:
        if pending:
            await drain(pending)


@pytest.mark.parametrize("revocation", ["key", "membership"])
async def test_key_new_admission_after_account_wait_rechecks_revocation(db_case, monkeypatch, revocation):
    case = db_case
    tenant, account = await own_key(case)
    before = await admission_snapshot(case.engine, tenant, account)
    waiting, backend = observe_sender_lock(monkeypatch, "account")
    pending = None
    try:
        async with tenant_session(case.engine, tenant) as blocker:
            blocker_pid = await blocker.scalar(text("SELECT pg_backend_pid()"))
            await blocker.execute(select(m.accounts.c.id).where(m.accounts.c.id == account).with_for_update(key_share=True))
            pending = asyncio.create_task(sender(case.client.post("/v1/messages",
                headers=case.headers(idem="owned-new-admission"), json=case.body())))
            await wait_for_owned_lock(case.admin, waiting, backend, blocker_pid)
            await revoke_key_access(case, tenant, revocation)
        response = await asyncio.wait_for(pending, 5)
        assert response.status_code == 401 and response.json()["error"]["code"] == "invalid_api_key"
        assert await admission_snapshot(case.engine, tenant, account) == before
    finally:
        if pending:
            await drain(pending)


@pytest.mark.parametrize("revocation", ["logout", "reset", "session"])
async def test_cookie_new_admission_after_account_wait_rechecks_original_session(identity_case, monkeypatch, revocation):
    case = identity_case
    email, tenant, account, session = await cookie_setup(case)
    before = await admission_snapshot(case.base.engine, tenant, account)
    waiting, backend = observe_sender_lock(monkeypatch, "account")
    pending = None
    try:
        async with tenant_session(case.base.engine, tenant) as blocker:
            blocker_pid = await blocker.scalar(text("SELECT pg_backend_pid()"))
            await blocker.execute(select(m.accounts.c.id).where(m.accounts.c.id == account).with_for_update(key_share=True))
            pending = asyncio.create_task(sender(case.client.post("/v1/messages",
                headers={"Idempotency-Key": "owned-cookie-new"}, json=case.body(str(account)))))
            await wait_for_owned_lock(case.base.admin, waiting, backend, blocker_pid)
            await revoke_cookie(case, email, session, revocation)
        response = await asyncio.wait_for(pending, 5)
        assert response.status_code == 401 and response.json()["error"]["code"] == "session_invalid"
        assert await admission_snapshot(case.base.engine, tenant, account) == before
    finally:
        if pending:
            await drain(pending)


@pytest.mark.parametrize("revocation", ["logout", "reset", "session"])
async def test_cookie_quota_wait_rechecks_session_and_rolls_back_reservation(identity_case, monkeypatch, revocation):
    case = identity_case
    email, tenant, account, session = await cookie_setup(case)
    before = await admission_snapshot(case.base.engine, tenant, account)
    waiting, backend = observe_sender_lock(monkeypatch, "quota")
    pending = None
    try:
        async with tenant_session(case.base.engine, tenant) as blocker:
            blocker_pid = await blocker.scalar(text("SELECT pg_backend_pid()"))
            await blocker.execute(select(m.quotas).where(m.quotas.c.tenant_id == tenant).with_for_update())
            pending = asyncio.create_task(sender(case.client.post("/v1/messages",
                headers={"Idempotency-Key": "owned-cookie-quota"}, json=case.body(str(account)))))
            await wait_for_owned_lock(case.base.admin, waiting, backend, blocker_pid)
            # The request already passed account/IAM checks; this later quota
            # wait must not extend the validity of its original identity session.
            await revoke_cookie(case, email, session, revocation)
        response = await asyncio.wait_for(pending, 5)
        assert response.status_code == 401 and response.json()["error"]["code"] == "session_invalid"
        assert await admission_snapshot(case.base.engine, tenant, account) == before
    finally:
        if pending:
            await drain(pending)


async def wait_for_database_deadline(admin, deadline):
    async def inspect():
        async with admin.connect() as connection:
            while await connection.scalar(select(func.clock_timestamp())) < deadline:
                await asyncio.sleep(0.01)

    await asyncio.wait_for(inspect(), 5)


@pytest.mark.parametrize("quota_exhausted", [False, True])
async def test_key_expiring_during_quota_wait_prevents_admission_even_without_reservation(db_case, monkeypatch, quota_exhausted):
    case = db_case
    tenant, account = await own_key(case)
    before = await admission_snapshot(case.engine, tenant, account)
    waiting, backend = observe_sender_lock(monkeypatch, "quota")
    pending = None
    try:
        async with tenant_session(case.engine, tenant) as blocker:
            blocker_pid = await blocker.scalar(text("SELECT pg_backend_pid()"))
            await blocker.execute(select(m.quotas).where(m.quotas.c.tenant_id == tenant).with_for_update())
            async with tenant_session(case.engine, tenant) as session:
                expires = await session.scalar(select(func.clock_timestamp())) + timedelta(seconds=3)
                await session.execute(update(m.api_keys).where(m.api_keys.c.id == UUID(case.a["api_key_id"]))
                    .values(expires_at=expires))
            pending = asyncio.create_task(sender(case.client.post("/v1/messages",
                headers=case.headers(idem="owned-key-quota-expiry"), json=case.body())))
            await wait_for_owned_lock(case.admin, waiting, backend, blocker_pid)
            if quota_exhausted:
                # The caller saw an available quota before blocking. PostgreSQL
                # rechecks UPDATE's condition after this commit, returning no row.
                await blocker.execute(update(m.quotas).where(m.quotas.c.tenant_id == tenant).values(send_limit=0))
                before["quota"]["send_limit"] = 0
            # Do not update the IAM row while the request holds its lock. Let
            # the actual PostgreSQL clock cross the pre-existing expiry instead.
            await wait_for_database_deadline(case.admin, expires)
        response = await asyncio.wait_for(pending, 5)
        assert response.status_code == 401 and response.json()["error"]["code"] == "invalid_api_key"
        assert await admission_snapshot(case.engine, tenant, account) == before
    finally:
        if pending:
            await drain(pending)


async def test_explicit_message_expiry_during_quota_wait_rolls_back_reservation(db_case, monkeypatch):
    case = db_case
    tenant, account = await own_key(case)
    before = await admission_snapshot(case.engine, tenant, account)
    waiting, backend = observe_sender_lock(monkeypatch, "quota")
    pending = None
    try:
        async with tenant_session(case.engine, tenant) as blocker:
            blocker_pid = await blocker.scalar(text("SELECT pg_backend_pid()"))
            await blocker.execute(select(m.quotas).where(m.quotas.c.tenant_id == tenant).with_for_update())
            expires = await blocker.scalar(select(func.clock_timestamp())) + timedelta(seconds=3)
            pending = asyncio.create_task(sender(case.client.post("/v1/messages",
                headers=case.headers(idem="owned-explicit-message-expiry"),
                json=case.body(expires_at=expires.isoformat()))))
            await wait_for_owned_lock(case.admin, waiting, backend, blocker_pid)
            await wait_for_database_deadline(case.admin, expires)
        response = await asyncio.wait_for(pending, 5)
        assert response.status_code == 422 and response.json()["error"]["code"] == "invalid_message_lifetime"
        assert await admission_snapshot(case.engine, tenant, account) == before
    finally:
        if pending:
            await drain(pending)
