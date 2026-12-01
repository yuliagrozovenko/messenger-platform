"""Connector grants remain live after real owned ingress SQL waits.

Synthetic messages and credentials belong to the fixture. No real provider,
email, payment or network delivery is involved; root runs all PostgreSQL checks.
"""
import asyncio
from uuid import UUID, uuid4

import httpx
import pytest
from sqlalchemy import func, select, text, update
from sqlalchemy.ext.asyncio import AsyncSession

from messenger_platform_api import billing_models as bm, conversation_models as cm, models as m
from messenger_platform_api.connector_ingress import create_connector_app
from messenger_platform_api.db import tenant_session
from messenger_platform_api.inbox_models import connector_credentials, delivery_evidence, provider_inbox
from messenger_platform_api.provider_inbox import IncomingText
from messenger_platform_api.security import utcnow
from test_inbox_read_races import wait_for_key_deadline
from test_postgres import db_case as _database_fixture
from test_provider_inbox import grant_for, headers, status_body
from test_send_authorization_races import drain, sender, sender_context, wait_for_owned_lock

db_case = _database_fixture


def incoming_body(identifier):
    return IncomingText(provider_event_id=identifier, provider_message_id=identifier,
        provider_chat_id="same-provider-chat-id", occurred_at=utcnow(),
        text="Synthetic ingress deadline body").model_dump(mode="json")


async def intake_snapshot(case):
    tenant = UUID(case.a["tenant_id"])
    async with tenant_session(case.engine, tenant) as session:
        return {table.name: [dict(row) for row in (await session.execute(select(table).where(
            table.c.tenant_id == tenant).order_by(table.c.id if "id" in table.c else table.c.tenant_id))).mappings()]
            for table in (m.accounts, cm.contacts, cm.conversations, m.messages, m.outbox, m.attempts,
                provider_inbox, delivery_evidence, m.events, m.deliveries, m.usage, m.quotas, bm.periods, m.audit)}


async def prepared(case, client, kind):
    grant = await grant_for(case)
    accepted = None
    if kind == "status":
        initial = await client.post("/internal/v1/provider-events", headers=headers(grant),
            json=incoming_body("synthetic-before-status"))
        assert initial.status_code == 202
        response = await case.client.post("/v1/messages", headers=case.headers(idem="synthetic-deadline-outbound"),
            json=case.body())
        assert response.status_code == 202
        accepted = response.json()
    body = incoming_body("synthetic-delayed-incoming") if kind == "incoming" else status_body(
        accepted, event_id="synthetic-delayed-status", status="provider_accepted")
    return grant, body, accepted


def observe_ingress_wait(monkeypatch, phase):
    waiting, backend = asyncio.Event(), {}
    execute, scalar = AsyncSession.execute, AsyncSession.scalar

    async def capture(session, statement):
        sql = str(statement)
        lock = getattr(statement, "_for_update_arg", None)
        target = (phase == "account" and sql.startswith("SELECT messenger_accounts.") and lock is not None
            or phase == "outbox" and sql.startswith("SELECT outbox_jobs.") and lock is not None
            or phase == "message" and sql.startswith("SELECT messages.") and lock is not None
            or phase == "credential_fk" and sql.startswith("INSERT INTO provider_inbox_events ")
            or phase == "event_write" and sql.startswith("INSERT INTO event_log ")
            or phase == "duplicate" and sql.startswith("SELECT provider_inbox_events.")
            or phase == "deferred" and "SET CONSTRAINTS ALL IMMEDIATE" in sql)
        if sender_context.get() and target and not waiting.is_set():
            backend["pid"] = (await execute(session, text("SELECT pg_backend_pid()"))).scalar_one()
            waiting.set()

    async def observed(session, statement, *args, **kwargs):
        await capture(session, statement)
        return await execute(session, statement, *args, **kwargs)

    async def observed_scalar(session, statement, *args, **kwargs):
        await capture(session, statement)
        return await scalar(session, statement, *args, **kwargs)

    monkeypatch.setattr(AsyncSession, "execute", observed)
    monkeypatch.setattr(AsyncSession, "scalar", observed_scalar)
    return waiting, backend


async def arm_expiry(case, credential_id):
    async with case.admin.begin() as connection:
        deadline = await connection.scalar(select(func.clock_timestamp() + text("INTERVAL '2 seconds'")))
        await connection.execute(update(connector_credentials).where(connector_credentials.c.id == credential_id,
            connector_credentials.c.tenant_id == UUID(case.a["tenant_id"])).values(expires_at=deadline))
        return deadline


async def revoke(case, credential_id):
    async with case.admin.begin() as connection:
        await connection.execute(update(connector_credentials).where(connector_credentials.c.id == credential_id,
            connector_credentials.c.tenant_id == UUID(case.a["tenant_id"])).values(revoked_at=utcnow()))


async def take_blocker(connection, case, phase, grant, accepted=None):
    tenant = UUID(case.a["tenant_id"])
    if phase == "account":
        await connection.execute(select(m.accounts).where(m.accounts.c.tenant_id == tenant,
            m.accounts.c.id == UUID(case.a["account_id"])).with_for_update())
    elif phase in ("outbox", "message"):
        table = m.outbox if phase == "outbox" else m.messages
        field = table.c.message_id if phase == "outbox" else table.c.id
        await connection.execute(select(table).where(table.c.tenant_id == tenant,
            field == UUID(accepted["message_id"])).with_for_update())
    elif phase == "credential_fk":
        await connection.execute(select(connector_credentials).where(connector_credentials.c.tenant_id == tenant,
            connector_credentials.c.id == UUID(grant["credential_id"])).with_for_update())
    elif phase == "event_write":
        await connection.execute(text("LOCK TABLE public.event_log IN ACCESS EXCLUSIVE MODE"))
    elif phase == "duplicate":
        await connection.execute(text("LOCK TABLE public.provider_inbox_events IN ACCESS EXCLUSIVE MODE"))
    else:
        raise ValueError("unknown_fixture_blocker")


LATE_PHASES = [("incoming", phase) for phase in ("account", "credential_fk", "event_write")]
LATE_PHASES += [("status", phase) for phase in ("outbox", "message", "credential_fk")]


@pytest.mark.parametrize("kind,phase", LATE_PHASES)
@pytest.mark.parametrize("change", ["expiry", "revoke"])
async def test_invalid_connector_grant_after_real_projection_wait_rolls_back_every_fact(db_case, monkeypatch,
        kind, phase, change):
    case = db_case
    app = create_connector_app(case.settings, case.engine)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://internal.local") as client:
        grant, body, accepted = await prepared(case, client, kind)
        credential_id = UUID(grant["credential_id"])
        deadline = await arm_expiry(case, credential_id) if change == "expiry" else None
        before = await intake_snapshot(case)
        waiting, backend = observe_ingress_wait(monkeypatch, phase)
        pending = None
        try:
            async with case.admin.begin() as blocker:
                blocker_pid = await blocker.scalar(text("SELECT pg_backend_pid()"))
                await take_blocker(blocker, case, phase, grant, accepted)
                pending = asyncio.create_task(sender(client.post("/internal/v1/provider-events", headers=headers(grant), json=body)))
                await wait_for_owned_lock(case.admin, waiting, backend, blocker_pid)
                if change == "expiry":
                    await wait_for_key_deadline(case.admin, deadline)
                elif phase == "credential_fk":
                    await blocker.execute(update(connector_credentials).where(connector_credentials.c.id == credential_id)
                        .values(revoked_at=utcnow()))
                else:
                    await revoke(case, credential_id)
            response = await asyncio.wait_for(pending, 5)
            assert response.status_code == 401 and response.json()["error"]["code"] == "invalid_connector_credential"
            assert "receipt_id" not in response.json() and "message_id" not in response.json()
            assert await intake_snapshot(case) == before
        finally:
            if pending:
                await drain(pending)


@pytest.mark.parametrize("change", ["expiry", "revoke"])
async def test_duplicate_receipt_query_wait_still_revalidates_grant_before_ack(db_case, monkeypatch, change):
    case = db_case
    app = create_connector_app(case.settings, case.engine)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://internal.local") as client:
        grant, body, _ = await prepared(case, client, "incoming")
        accepted = await client.post("/internal/v1/provider-events", headers=headers(grant), json=body)
        assert accepted.status_code == 202
        credential_id = UUID(grant["credential_id"])
        deadline = await arm_expiry(case, credential_id) if change == "expiry" else None
        before = await intake_snapshot(case)
        waiting, backend = observe_ingress_wait(monkeypatch, "duplicate")
        pending = None
        try:
            async with case.admin.begin() as blocker:
                blocker_pid = await blocker.scalar(text("SELECT pg_backend_pid()"))
                await take_blocker(blocker, case, "duplicate", grant)
                pending = asyncio.create_task(sender(client.post("/internal/v1/provider-events", headers=headers(grant), json=body)))
                await wait_for_owned_lock(case.admin, waiting, backend, blocker_pid)
                if change == "expiry":
                    await wait_for_key_deadline(case.admin, deadline)
                else:
                    await revoke(case, credential_id)
            result = await asyncio.wait_for(pending, 5)
            assert result.status_code == 401 and result.json()["error"]["code"] == "invalid_connector_credential"
            assert await intake_snapshot(case) == before
        finally:
            if pending:
                await drain(pending)


@pytest.mark.parametrize("kind,phase", [("incoming", "event_write"), ("status", "outbox"), ("status", "message")])
async def test_current_connector_grant_after_same_wait_commits_once_and_duplicate_is_stable(db_case, monkeypatch, kind, phase):
    case = db_case
    app = create_connector_app(case.settings, case.engine)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://internal.local") as client:
        grant, body, accepted = await prepared(case, client, kind)
        waiting, backend = observe_ingress_wait(monkeypatch, phase)
        pending = None
        try:
            async with case.admin.begin() as blocker:
                blocker_pid = await blocker.scalar(text("SELECT pg_backend_pid()"))
                await take_blocker(blocker, case, phase, grant, accepted)
                pending = asyncio.create_task(sender(client.post("/internal/v1/provider-events", headers=headers(grant), json=body)))
                await wait_for_owned_lock(case.admin, waiting, backend, blocker_pid)
            first = await asyncio.wait_for(pending, 5)
            assert first.status_code == 202 and not first.json()["duplicate"]
            after = await intake_snapshot(case)
            replay = await client.post("/internal/v1/provider-events", headers=headers(grant), json=body)
            assert replay.status_code == 202 and replay.json()["duplicate"]
            assert replay.json()["receipt_id"] == first.json()["receipt_id"]
            assert replay.json()["message_id"] == first.json()["message_id"]
            assert await intake_snapshot(case) == after
            assert len(after[provider_inbox.name]) == (1 if kind == "incoming" else 2)
            if kind == "incoming":
                assert len(after[m.messages.name]) == len(after[m.events.name]) == 1
                assert not after[m.usage.name] and not after[m.outbox.name]
                assert after[cm.conversations.name][0]["last_inbound_live_sequence"] == 1
            else:
                assert after[cm.conversations.name][0]["last_answered_inbound_sequence"] == 1
                assert after[m.quotas.name][0]["committed"] == 1 and after[m.quotas.name][0]["reserved"] == 0
        finally:
            if pending:
                await drain(pending)


@pytest.mark.parametrize("kind", ["incoming", "status"])
async def test_final_connector_share_lock_reads_db_clock_after_actual_wait(db_case, monkeypatch, kind):
    case = db_case
    app = create_connector_app(case.settings, case.engine)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://internal.local") as client:
        grant, body, _ = await prepared(case, client, kind)
        before = await intake_snapshot(case)
        reached, proceed, waiting, backend = asyncio.Event(), asyncio.Event(), asyncio.Event(), {}
        execute = AsyncSession.execute

        async def paused_final_auth(session, statement, *args, **kwargs):
            lock = getattr(statement, "_for_update_arg", None)
            if (sender_context.get() and str(statement).startswith("SELECT connector_credentials.")
                    and lock is not None and lock.read and not reached.is_set()):
                reached.set()
                await proceed.wait()
                backend["pid"] = (await execute(session, text("SELECT pg_backend_pid()"))).scalar_one()
                waiting.set()
            return await execute(session, statement, *args, **kwargs)

        monkeypatch.setattr(AsyncSession, "execute", paused_final_auth)
        pending = asyncio.create_task(sender(client.post("/internal/v1/provider-events", headers=headers(grant), json=body)))
        try:
            await asyncio.wait_for(reached.wait(), 5)
            async with case.admin.begin() as blocker:
                blocker_pid = await blocker.scalar(text("SELECT pg_backend_pid()"))
                # FK KEY SHARE is compatible with this non-key update. Final
                # credential SHARE then waits for the owned revocation/expiry row.
                deadline = await blocker.scalar(select(func.clock_timestamp() + text("INTERVAL '2 seconds'")))
                await blocker.execute(update(connector_credentials).where(
                    connector_credentials.c.id == UUID(grant["credential_id"])).values(expires_at=deadline))
                proceed.set()
                await wait_for_owned_lock(case.admin, waiting, backend, blocker_pid)
                await wait_for_key_deadline(case.admin, deadline)
            response = await asyncio.wait_for(pending, 5)
            assert response.status_code == 401 and response.json()["error"]["code"] == "invalid_connector_credential"
            assert await intake_snapshot(case) == before
        finally:
            proceed.set()
            await drain(pending)


@pytest.mark.parametrize("kind", ["incoming", "status"])
@pytest.mark.parametrize("change", ["expiry", "revoke"])
async def test_grant_revalidated_after_actual_deferred_constraint_wait(db_case, monkeypatch, kind, change):
    case = db_case
    tenant, nonce = UUID(case.a["tenant_id"]), uuid4().hex[:16]
    function_name, trigger_name = "synthetic_ingress_deadline_" + nonce, "synthetic_ingress_deadline_" + nonce
    lock_key = uuid4().int % (2**63-1)
    app = create_connector_app(case.settings, case.engine)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://internal.local") as client:
        grant, body, _ = await prepared(case, client, kind)
        credential_id = UUID(grant["credential_id"])
        async with case.admin.begin() as connection:
            # The temporary test guard runs solely for this exact synthetic
            # tenant, and is removed before fixture cleanup or any later check.
            await connection.execute(text(f'CREATE FUNCTION public."{function_name}"() RETURNS trigger '
                f"LANGUAGE plpgsql SET search_path=pg_catalog,public AS $owned$ BEGIN IF NEW.tenant_id='{tenant}'::uuid "
                f"THEN PERFORM pg_advisory_xact_lock({lock_key}::bigint); END IF; RETURN NULL; END $owned$"))
            await connection.execute(text(f'REVOKE ALL ON FUNCTION public."{function_name}"() FROM PUBLIC'))
            await connection.execute(text(f'CREATE CONSTRAINT TRIGGER "{trigger_name}" AFTER INSERT '
                f'ON public.provider_inbox_events DEFERRABLE INITIALLY DEFERRED FOR EACH ROW '
                f'EXECUTE FUNCTION public."{function_name}"()'))
        pending = None
        try:
            deadline = await arm_expiry(case, credential_id) if change == "expiry" else None
            before = await intake_snapshot(case)
            waiting, backend = observe_ingress_wait(monkeypatch, "deferred")
            async with case.admin.begin() as blocker:
                blocker_pid = await blocker.scalar(text("SELECT pg_backend_pid()"))
                await blocker.execute(text("SELECT pg_advisory_xact_lock(:key)"), {"key": lock_key})
                pending = asyncio.create_task(sender(client.post("/internal/v1/provider-events", headers=headers(grant), json=body)))
                await wait_for_owned_lock(case.admin, waiting, backend, blocker_pid)
                if change == "expiry":
                    await wait_for_key_deadline(case.admin, deadline)
                else:
                    await revoke(case, credential_id)
            result = await asyncio.wait_for(pending, 5)
            assert result.status_code == 401 and result.json()["error"]["code"] == "invalid_connector_credential"
            assert await intake_snapshot(case) == before
        finally:
            if pending:
                await drain(pending)
            async with case.admin.begin() as connection:
                await connection.execute(text(f'DROP TRIGGER "{trigger_name}" ON public.provider_inbox_events'))
                await connection.execute(text(f'DROP FUNCTION public."{function_name}"()'))
