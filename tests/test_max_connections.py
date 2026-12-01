"""MAX connection fixture evidence on PostgreSQL; all provider I/O is mocked."""
import asyncio
from datetime import timedelta
from uuid import UUID, uuid4

import httpx
import pytest
from cryptography.fernet import Fernet
from fastapi import HTTPException
from sqlalchemy import insert, select, text, update
from sqlalchemy.exc import DBAPIError

from messenger_connector_max.bot_api import MaxBotIdentityClient
from messenger_platform_api import connection_models as cm, models as m
from messenger_platform_api.config import Settings
from messenger_platform_api.db import tenant_session
from messenger_platform_api.main import create_app
from messenger_platform_api.max_connections import (
    MaxConnectionService, connection_ready, decrypt_connection_token, validate_test_identity_probe,
)
from messenger_platform_api.security import utcnow
from test_identity import identity_case as _identity_fixture, ORIGIN
from test_postgres import db_case as _database_fixture

identity_case = _identity_fixture
db_case = _database_fixture
TOKEN = "synthetic-max-bot-token-not-a-real-provider-secret"


def options(environment="test"):
    return Settings(database_url="postgresql+asyncpg://runtime@localhost/test", environment=environment,
        encryption_key=Fernet.generate_key().decode())


def test_probe_injection_requires_exact_mock_transport_and_nonproduction():
    probe = MaxBotIdentityClient(transport=httpx.MockTransport(lambda request: httpx.Response(200)))
    assert validate_test_identity_probe(options(), probe) is probe
    assert validate_test_identity_probe(options(), None) is None
    with pytest.raises(ValueError, match="max_test_probe_invalid"):
        validate_test_identity_probe(options("production"), probe)
    with pytest.raises(ValueError, match="max_test_probe_invalid"):
        validate_test_identity_probe(options(), MaxBotIdentityClient())
    with pytest.raises(ValueError, match="max_test_probe_invalid"):
        validate_test_identity_probe(options(), object())
    disabled = MaxConnectionService(object(), options())
    with pytest.raises(HTTPException) as error:
        disabled.require_enabled()
    assert error.value.detail == "connector_disabled"
    enabled = MaxConnectionService(object(), options(), probe)
    assert enabled.synthetic_enabled
    probe._transport = object()  # Mutating a previously accepted DI cannot enable readiness.
    assert not enabled.synthetic_enabled


class ProbeState:
    def __init__(self):
        self.bot_id = 1 + uuid4().int % (2**63-2)
        self.status, self.is_bot = 200, True
        self.calls, self.on_probe = [], None

    async def handle(self, request):
        assert request.method == "GET" and request.url.path == "/me" and not request.url.query
        self.calls.append(request.headers["Authorization"])
        if self.on_probe:
            await self.on_probe()
        return httpx.Response(self.status, json={"user_id": self.bot_id, "is_bot": self.is_bot})


@pytest.fixture
async def max_case(identity_case):
    case, probe = identity_case, ProbeState()
    app = create_app(case.settings, case.base.engine, case.engine,
        max_identity_probe=MaxBotIdentityClient(transport=httpx.MockTransport(probe.handle)))
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url=ORIGIN,
        headers={"Origin": ORIGIN}) as client:
        case.client, case.app, case.probe = client, app, probe
        email = await case.register(client)
        await case.login(client, email)
        await case.mfa(client)
        await case.workspace(client)
        response = await client.post("/v1/accounts", json={"name": "Synthetic MAX fixture", "connector_type": "max_bot_api"})
        assert response.status_code == 201
        case.account_id = UUID(response.json()["id"])
        yield case


def path(case, suffix=""):
    return f"/v1/accounts/{case.account_id}/max-bot" + suffix


async def start(case, token=TOKEN):
    response = await case.client.post(path(case, "/attempts"), json={"token": token})
    assert response.status_code == 202
    return UUID(response.json()["attempt_id"])


async def verify(case, identifier):
    return await case.client.post(path(case, f"/attempts/{identifier}/verify"))


async def rows(case, table):
    async with tenant_session(case.base.engine, case.tenants[-1]) as session:
        return [dict(row) for row in (await session.execute(select(table).where(table.c.account_id == case.account_id))).mappings()]


async def test_verified_fixture_has_durable_bound_secret_and_synthetic_status(max_case):
    case = max_case
    identifier = await start(case)
    pending = (await rows(case, cm.attempts))[0]
    assert pending["state"] == "pending" and TOKEN not in pending["token_ciphertext"]
    assert case.probe.calls == []
    response = await verify(case, identifier)
    assert response.status_code == 200 and response.json()["synthetic"] and response.json()["test_only"]
    assert response.json()["provider_bot_id"] == str(case.probe.bot_id)
    assert TOKEN not in response.text and "ciphertext" not in response.text
    connection = (await rows(case, cm.connections))[0]
    assert decrypt_connection_token(connection, case.settings.encryption_key).get_secret_value() == TOKEN
    with pytest.raises(ValueError, match="connection_secret_invalid"):
        decrypt_connection_token({**connection, "synthetic": False}, case.settings.encryption_key)
    assert TOKEN not in connection["token_ciphertext"]
    assert (await rows(case, cm.attempts))[0]["token_ciphertext"] is None
    assert (await rows(case, cm.identity_owners))[0]["provider_bot_id"] == str(case.probe.bot_id)
    async with tenant_session(case.base.engine, case.tenants[-1]) as session:
        account = (await session.execute(select(m.accounts).where(m.accounts.c.id == case.account_id))).mappings().one()
        assert account["status"] == "test_connected"
        assert await connection_ready(session, account) is None  # Explicit DI permission is necessary.
        assert (await connection_ready(session, account, allow_synthetic=True))["id"] == connection["id"]
        audits = (await session.execute(select(m.audit).where(m.audit.c.object_id.in_([identifier, connection["id"]])))).mappings().all()
        assert audits and TOKEN not in str([dict(row) for row in audits])
        for table in (cm.attempts, cm.connections, cm.identity_owners):
            assert await session.scalar(text("SELECT relrowsecurity AND relforcerowsecurity FROM pg_class WHERE relname=:name"),
                {"name": table.name})
    with pytest.raises(DBAPIError):
        async with case.engine.connect() as connection:
            await connection.execute(select(cm.connections))
    polled = await case.client.get(path(case, "/connection"))
    assert polled.status_code == 200 and "token" not in polled.text


@pytest.mark.parametrize("status,is_bot,error", [(401, True, "provider_authorization_failed"),
    (429, True, "provider_rate_limited"), (200, False, "provider_bot_identity_required")])
async def test_failed_identity_never_claims_ownership_or_connection(max_case, status, is_bot, error):
    case = max_case
    case.probe.status, case.probe.is_bot = status, is_bot
    identifier = await start(case)
    response = await verify(case, identifier)
    assert response.status_code == 409 and response.json()["error"]["code"] == error
    assert not await rows(case, cm.connections) and not await rows(case, cm.identity_owners)
    attempt = (await rows(case, cm.attempts))[0]
    assert attempt["state"] == "failed" and attempt["token_ciphertext"] is None


async def test_probe_runs_without_open_dependency_transaction_or_account_lock(max_case):
    case = max_case

    async def inspect_sql_boundary():
        async with tenant_session(case.base.engine, case.tenants[-1]) as session:
            # A provider callback can acquire the same account lock; no intent
            # transaction is left open across GET/me and block this query.
            await session.execute(text("SET LOCAL lock_timeout='500ms'"))
            await session.execute(select(m.accounts.c.id).where(m.accounts.c.id == case.account_id).with_for_update())
            attempt = (await session.execute(select(cm.attempts))).mappings().one()
            assert attempt["state"] == "verifying" and attempt["claim_id"]

    case.probe.on_probe = inspect_sql_boundary
    assert (await verify(case, await start(case))).status_code == 200


@pytest.mark.parametrize("mutation", ["cancel", "supersede", "expire", "generation", "logout", "membership"])
async def test_stale_identity_result_cannot_install_connection(max_case, mutation):
    case = max_case
    reached, resume = asyncio.Event(), asyncio.Event()

    async def pause():
        reached.set()
        await resume.wait()

    case.probe.on_probe = pause
    identifier = await start(case)
    task = asyncio.create_task(verify(case, identifier))
    try:
        await asyncio.wait_for(reached.wait(), 5)
        if mutation == "cancel":
            assert (await case.client.post(path(case, f"/attempts/{identifier}/cancel"))).status_code == 200
        elif mutation == "supersede":
            await start(case, TOKEN + "-replacement")
        elif mutation == "logout":
            assert (await case.client.post("/v1/auth/logout")).status_code == 204
        else:
            async with tenant_session(case.base.engine, case.tenants[-1]) as session:
                if mutation == "expire":
                    await session.execute(update(cm.attempts).where(cm.attempts.c.id == identifier)
                        .values(expires_at=utcnow()-timedelta(seconds=1)))
                elif mutation == "generation":
                    await session.execute(update(m.accounts).where(m.accounts.c.id == case.account_id)
                        .values(generation=m.accounts.c.generation+1))
                else:
                    await session.execute(update(m.memberships).where(m.memberships.c.user_id == case.users[-1]).values(revoked_at=utcnow()))
    finally:
        resume.set()
    response = await asyncio.wait_for(task, 5)
    assert response.status_code in (401, 404, 409)
    assert not await rows(case, cm.connections) and not await rows(case, cm.identity_owners)


async def test_concurrent_verify_has_one_probe_and_idempotent_success(max_case):
    case = max_case
    reached, resume = asyncio.Event(), asyncio.Event()

    async def pause():
        reached.set()
        await resume.wait()

    case.probe.on_probe = pause
    identifier = await start(case)
    first = asyncio.create_task(verify(case, identifier))
    try:
        await asyncio.wait_for(reached.wait(), 5)
        duplicate = await verify(case, identifier)
        assert duplicate.status_code == 409 and duplicate.json()["error"]["code"] == "connection_verification_in_progress"
    finally:
        resume.set()
    assert (await first).status_code == 200
    replay = await verify(case, identifier)
    assert replay.status_code == 200 and len(case.probe.calls) == 1 and len(await rows(case, cm.connections)) == 1


async def test_connection_restart_fences_old_generation_and_prevents_identity_change(max_case):
    case = max_case
    first = await verify(case, await start(case))
    assert first.status_code == 200
    first_row = (await rows(case, cm.connections))[0]
    identifier = await start(case, TOKEN + "-new")
    old = (await rows(case, cm.connections))[0]
    assert old["state"] == "superseded" and old["token_ciphertext"] is None
    assert (await verify(case, identifier)).status_code == 200
    assert len(await rows(case, cm.connections)) == 2
    assert first_row["generation"] < max(row["generation"] for row in await rows(case, cm.connections))
    case.probe.bot_id += 1
    rejected = await verify(case, await start(case))
    assert rejected.status_code == 409 and rejected.json()["error"]["code"] == "provider_identity_conflict"
    assert len(await rows(case, cm.identity_owners)) == 1


async def test_context_swapped_ciphertext_fails_without_probe(max_case):
    case = max_case
    original = await start(case)
    original_row = (await rows(case, cm.attempts))[0]
    newer = await start(case)
    async with tenant_session(case.base.engine, case.tenants[-1]) as session:
        await session.execute(update(cm.attempts).where(cm.attempts.c.id == newer)
            .values(token_ciphertext=original_row["token_ciphertext"]))
    response = await verify(case, newer)
    assert response.status_code == 409 and response.json()["error"]["code"] == "connection_secret_invalid"
    assert case.probe.calls == [] and not await rows(case, cm.connections)
    assert (await case.client.get(path(case, f"/attempts/{original}"))).json()["state"] == "cancelled"


async def test_precommit_failure_rolls_back_verified_ownership_and_connection(max_case, monkeypatch):
    case = max_case
    service = case.app.state.max_connection_service
    identifier = await start(case)
    original = service._audit

    async def fail(session, actor, action, object_id):
        if action == "max.fixture_connection_verified":
            raise RuntimeError("synthetic_precommit_failure")
        await original(session, actor, action, object_id)

    monkeypatch.setattr(service, "_audit", fail)
    with pytest.raises(RuntimeError, match="synthetic_precommit_failure"):
        await verify(case, identifier)
    assert not await rows(case, cm.connections) and not await rows(case, cm.identity_owners)
    assert (await rows(case, cm.attempts))[0]["state"] == "verifying"


async def test_foreign_tenant_hidden_by_rls_fk_and_api(max_case):
    case = max_case
    identifier = await start(case)
    tenant, account = case.tenants[-1], case.account_id
    other = UUID(case.base.b["tenant_id"])
    async with tenant_session(case.base.engine, other) as session:
        assert (await session.execute(select(cm.attempts))).mappings().all() == []
    with pytest.raises(DBAPIError):
        async with tenant_session(case.base.engine, tenant) as session:
            await session.execute(insert(cm.identity_owners).values(provider_bot_id=str(case.probe.bot_id), tenant_id=tenant,
                account_id=UUID(case.base.b["account_id"])))
    case.client.headers["X-Workspace-ID"] = str(other)
    response = await case.client.get(f"/v1/accounts/{account}/max-bot/attempts/{identifier}")
    assert response.status_code == 404 and TOKEN not in response.text


async def test_expired_poll_clears_secret_and_latest_recovers_lost_start_response(max_case):
    case = max_case
    identifier = await start(case)
    latest = await case.client.get(path(case, "/attempts"))
    assert latest.status_code == 200 and latest.json()["attempt_id"] == str(identifier)
    async with tenant_session(case.base.engine, case.tenants[-1]) as session:
        await session.execute(update(cm.attempts).where(cm.attempts.c.id == identifier).values(expires_at=utcnow()-timedelta(seconds=1)))
    response = await case.client.get(path(case, f"/attempts/{identifier}"))
    assert response.status_code == 200 and response.json()["state"] == "expired"
    assert (await rows(case, cm.attempts))[0]["token_ciphertext"] is None and case.probe.calls == []


@pytest.mark.parametrize("scope", ["account", "tenant"])
async def test_verified_global_identity_cannot_be_claimed_by_another_account(max_case, scope):
    case = max_case
    first_tenant, first_account = case.tenants[-1], case.account_id
    first = await verify(case, await start(case))
    assert first.status_code == 200
    if scope == "tenant":
        await case.workspace(case.client, "Second synthetic MAX workspace")
    response = await case.client.post("/v1/accounts", json={"name": "Conflicting fixture", "connector_type": "max_bot_api"})
    assert response.status_code == 201
    case.account_id = UUID(response.json()["id"])
    rejected = await verify(case, await start(case))
    assert rejected.status_code == 409 and rejected.json()["error"]["code"] == "provider_identity_conflict"
    assert str(first_tenant) not in rejected.text and str(first_account) not in rejected.text
    assert not await rows(case, cm.connections) and not await rows(case, cm.identity_owners)
    async with tenant_session(case.base.engine, first_tenant) as session:
        owner = (await session.execute(select(cm.identity_owners).where(cm.identity_owners.c.account_id == first_account))).mappings().one()
        assert owner["provider_bot_id"] == str(case.probe.bot_id)
        assert (await session.execute(select(cm.connections.c.state).where(cm.connections.c.account_id == first_account))).scalar_one() == "ready"


async def test_default_factory_api_key_and_csrf_cannot_begin_connection(max_case):
    case = max_case
    original = case.app.state.max_connection_service
    case.app.state.max_connection_service = MaxConnectionService(case.base.engine, case.settings)
    denied = await case.client.post(path(case, "/attempts"), json={"token": TOKEN})
    assert denied.status_code == 409 and denied.json()["error"]["code"] == "connector_disabled"
    case.app.state.max_connection_service = original
    csrf = await case.client.post(path(case, "/attempts"), json={"token": TOKEN}, headers={"X-CSRF-Token": "invalid"})
    assert csrf.status_code == 403
    key = await case.client.post("/v1/api-keys", json={"label": "Synthetic connect restriction",
        "account_ids": [str(case.account_id)], "actions": ["accounts:connect"]})
    assert key.status_code == 201
    denied = await case.client.post(path(case, "/attempts"), json={"token": TOKEN},
        headers={"Authorization": "Bearer " + key.json()["secret"]})
    assert denied.status_code == 403 and denied.json()["error"]["code"] == "user_session_required"
    assert not await rows(case, cm.attempts) and case.probe.calls == []


@pytest.mark.parametrize("operation", ["latest", "verify"])
async def test_expired_attempt_is_terminal_and_disconnects_current_generation(max_case, operation):
    case = max_case
    identifier = await start(case)
    async with tenant_session(case.base.engine, case.tenants[-1]) as session:
        await session.execute(update(cm.attempts).where(cm.attempts.c.id == identifier)
            .values(expires_at=utcnow()-timedelta(seconds=1)))
    response = await case.client.get(path(case, "/attempts")) if operation == "latest" else await verify(case, identifier)
    assert response.status_code == (200 if operation == "latest" else 409)
    attempt = (await rows(case, cm.attempts))[0]
    assert attempt["state"] == "expired" and attempt["token_ciphertext"] is None
    async with tenant_session(case.base.engine, case.tenants[-1]) as session:
        account = (await session.execute(select(m.accounts).where(m.accounts.c.id == case.account_id))).mappings().one()
        assert account["status"] == "disconnected" and account["generation"] > attempt["generation"]
    assert not case.probe.calls


async def test_expired_probe_claim_is_recoverable_and_old_completion_fenced(max_case):
    case = max_case
    reached, resume = asyncio.Event(), asyncio.Event()

    async def pause():
        reached.set()
        await resume.wait()

    case.probe.on_probe = pause
    identifier = await start(case)
    old = asyncio.create_task(verify(case, identifier))
    try:
        await asyncio.wait_for(reached.wait(), 5)
        async with tenant_session(case.base.engine, case.tenants[-1]) as session:
            await session.execute(update(cm.attempts).where(cm.attempts.c.id == identifier)
                .values(claim_expires_at=utcnow()-timedelta(seconds=1)))
        case.probe.on_probe = None
        recovered = await verify(case, identifier)
        assert recovered.status_code == 200
    finally:
        resume.set()
    stale = await asyncio.wait_for(old, 5)
    assert stale.status_code == 409 and len(case.probe.calls) == 2
    assert len(await rows(case, cm.connections)) == 1


async def test_session_revoked_while_finalize_waits_for_account_lock(max_case, monkeypatch):
    case = max_case
    reached, resume, finalizing = asyncio.Event(), asyncio.Event(), asyncio.Event()

    async def pause():
        reached.set()
        await resume.wait()

    service = case.app.state.max_connection_service
    original, authorizations = service._authorize, 0

    async def observe(*args, **kwargs):
        nonlocal authorizations
        authorizations += 1
        if authorizations == 2:
            finalizing.set()
        return await original(*args, **kwargs)

    monkeypatch.setattr(service, "_authorize", observe)
    case.probe.on_probe = pause
    identifier = await start(case)
    authorizations = 0
    task = asyncio.create_task(verify(case, identifier))
    try:
        await asyncio.wait_for(reached.wait(), 5)
        async with tenant_session(case.base.engine, case.tenants[-1]) as session:
            await session.execute(select(m.accounts.c.id).where(m.accounts.c.id == case.account_id).with_for_update())
            resume.set()
            await asyncio.wait_for(finalizing.wait(), 5)
            assert (await case.client.post("/v1/auth/logout")).status_code == 204
    finally:
        resume.set()
    assert (await asyncio.wait_for(task, 5)).status_code == 401
    assert not await rows(case, cm.connections) and not await rows(case, cm.identity_owners)
