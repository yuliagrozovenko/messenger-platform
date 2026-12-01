"""Current transcript authority after actual PostgreSQL IAM/data-query waits.

Every blocker, backend PID, identity, account and row belongs to these fixtures.
No provider I/O, arbitrary race sleep, or shared database cleanup is used.
"""
import asyncio
from uuid import UUID

import pytest
from sqlalchemy import func, select, text, update
from sqlalchemy.ext.asyncio import AsyncSession

from messenger_platform_api import models as m
from messenger_platform_api.db import tenant_session
from messenger_platform_api.security import utcnow
from messenger_platform_jobs.worker import Worker
from test_identity import identity_case as _identity_fixture
from test_postgres import db_case as _database_fixture
from test_send_authorization_races import drain, own_key, sender, sender_context, wait_for_owned_lock

identity_case = _identity_fixture
db_case = _database_fixture
ROUTES = ("inbox_list", "inbox_detail", "inbox_timeline", "legacy_list", "legacy_detail", "legacy_events")


class ReadCase:
    """Default object repr prevents credentials/client/settings fixture dumps."""
    def path(self, kind):
        return {
            "inbox_list": ("/v1/conversations", {"account_id": str(self.account)}),
            "inbox_detail": (f"/v1/conversations/{self.conversation}", {}),
            "inbox_timeline": (f"/v1/conversations/{self.conversation}/messages", {}),
            "legacy_list": ("/v1/messages", {"account_id": str(self.account)}),
            "legacy_detail": (f"/v1/messages/{self.message}", {}),
            "legacy_events": ("/v1/events", {"account_id": str(self.account)}),
        }[kind]

    async def read(self, kind):
        path, params = self.path(kind)
        return await self.client.get(path, params=params, headers=self.headers)


@pytest.fixture
async def key_read_case(db_case):
    case, base = ReadCase(), db_case
    case.tenant, case.account = await own_key(base)
    case.engine, case.admin, case.client, case.headers = base.engine, base.admin, base.client, base.headers()
    case.key_id = UUID(base.a["api_key_id"])
    async with tenant_session(case.engine, case.tenant) as session:
        case.membership_id = await session.scalar(select(m.memberships.c.id))
    sent = await base.client.post("/v1/messages", headers=base.headers(idem="synthetic-read-authority"), json=base.body())
    assert sent.status_code == 202
    case.message, case.conversation = UUID(sent.json()["message_id"]), UUID(sent.json()["conversation_id"])
    assert await Worker(base.engine, base.settings).process_one(case.tenant)
    yield case


@pytest.fixture
async def cookie_read_case(identity_case):
    case, base = ReadCase(), identity_case
    await base.login(base.client, await base.register(base.client))
    await base.mfa(base.client)
    case.tenant = UUID(await base.workspace(base.client))
    case.account = UUID(await base.account(base.client))
    case.engine, case.admin, case.client, case.headers = base.base.engine, base.base.admin, base.client, {}
    sent = await base.client.post("/v1/messages", headers={"Idempotency-Key": "synthetic-cookie-read-authority"},
        json=base.body(str(case.account)))
    assert sent.status_code == 202
    case.message, case.conversation = UUID(sent.json()["message_id"]), UUID(sent.json()["conversation_id"])
    assert await Worker(case.engine, base.settings).process_one(case.tenant)
    yield case


def observe_read(monkeypatch, table, *, iam=False):
    waiting, backend = asyncio.Event(), {}
    execute = AsyncSession.execute

    async def observed(session, statement, *args, **kwargs):
        lock = getattr(statement, "_for_update_arg", None)
        target = str(statement).startswith(f"SELECT {table.name}.")
        if iam:
            target = target and lock is not None and lock.read
        if sender_context.get() and target and not waiting.is_set():
            backend["pid"] = (await execute(session, text("SELECT pg_backend_pid()"))).scalar_one()
            waiting.set()
        return await execute(session, statement, *args, **kwargs)

    monkeypatch.setattr(AsyncSession, "execute", observed)
    return waiting, backend


IAM_CASES = [(route, revocation) for route in ROUTES for revocation in ("membership", "scope", "key")]
IAM_CASES += [("inbox_detail", "role"), ("legacy_events", "role")]


@pytest.mark.parametrize("route,revocation", IAM_CASES)
async def test_read_revalidates_current_key_role_and_scope_after_iam_wait(key_read_case, monkeypatch, route, revocation):
    case = key_read_case
    table = m.api_keys if revocation == "key" else m.memberships
    identifier = case.key_id if revocation == "key" else case.membership_id
    waiting, backend = observe_read(monkeypatch, table, iam=True)
    pending = None
    try:
        async with tenant_session(case.engine, case.tenant) as blocker:
            blocker_pid = await blocker.scalar(text("SELECT pg_backend_pid()"))
            await blocker.execute(select(table).where(table.c.id == identifier).with_for_update())
            pending = asyncio.create_task(sender(case.read(route)))
            await wait_for_owned_lock(case.admin, waiting, backend, blocker_pid)
            values = {"account_ids": []} if revocation == "scope" else {"role": "developer"} if revocation == "role" else {
                "revoked_at": utcnow()}
            await blocker.execute(update(table).where(table.c.id == identifier).values(**values))
        response = await asyncio.wait_for(pending, 5)
        expected = 404 if revocation == "scope" else 403 if revocation == "role" else 401
        assert response.status_code == expected
        assert set(response.json()) == {"error"}
        assert "items" not in response.json() and "content" not in response.json()
        if revocation in ("membership", "key"):
            assert response.json()["error"]["code"] == "invalid_api_key"
    finally:
        if pending:
            await drain(pending)


@pytest.mark.parametrize("route", ROUTES)
async def test_logout_during_actual_transcript_query_wait_returns_no_content(cookie_read_case, monkeypatch, route):
    case = cookie_read_case
    table = m.events if route == "legacy_events" else m.messages
    waiting, backend = observe_read(monkeypatch, table)
    pending = None
    try:
        async with case.admin.begin() as blocker:
            blocker_pid = await blocker.scalar(text("SELECT pg_backend_pid()"))
            await blocker.execute(text(f"LOCK TABLE {table.name} IN ACCESS EXCLUSIVE MODE"))
            pending = asyncio.create_task(sender(case.read(route)))
            await wait_for_owned_lock(case.admin, waiting, backend, blocker_pid)
            assert (await case.client.post("/v1/auth/logout")).status_code == 204
        response = await asyncio.wait_for(pending, 5)
        assert response.status_code == 401 and response.json()["error"]["code"] == "session_invalid"
        assert set(response.json()) == {"error"}
    finally:
        if pending:
            await drain(pending)


async def wait_for_key_deadline(admin, deadline):
    # A condition on the authoritative DB clock, rather than a guessed delay.
    async def inspect():
        async with admin.connect() as connection:
            while await connection.scalar(select(func.clock_timestamp())) <= deadline:
                await asyncio.sleep(0.01)
    await asyncio.wait_for(inspect(), 5)


@pytest.mark.parametrize("route", ["inbox_timeline", "legacy_detail"])
async def test_key_expiry_during_actual_data_query_wait_is_rechecked(key_read_case, monkeypatch, route):
    case = key_read_case
    async with tenant_session(case.engine, case.tenant) as session:
        deadline = await session.scalar(update(m.api_keys).where(m.api_keys.c.id == case.key_id)
            .values(expires_at=func.clock_timestamp() + text("INTERVAL '3 seconds'"))
            .returning(m.api_keys.c.expires_at))
    waiting, backend = observe_read(monkeypatch, m.messages)
    pending = None
    try:
        async with case.admin.begin() as blocker:
            blocker_pid = await blocker.scalar(text("SELECT pg_backend_pid()"))
            await blocker.execute(text("LOCK TABLE messages IN ACCESS EXCLUSIVE MODE"))
            pending = asyncio.create_task(sender(case.read(route)))
            await wait_for_owned_lock(case.admin, waiting, backend, blocker_pid)
            await wait_for_key_deadline(case.admin, deadline)
        response = await asyncio.wait_for(pending, 5)
        assert response.status_code == 401 and response.json()["error"]["code"] == "invalid_api_key"
        assert set(response.json()) == {"error"}
    finally:
        if pending:
            await drain(pending)
