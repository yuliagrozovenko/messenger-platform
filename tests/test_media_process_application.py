"""Synthetic API ownership wiring seams; root owns all execution and SQL proof.

No database, child process or physical receiver is started by these fakes. SQL
authority requires the separate actual PostgreSQL gates. This file checks which
guard, capability, transaction and original budget the application actually
uses; its static synthetic capability is never an operating-system attestation.
"""
from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
from dataclasses import replace
import importlib.util
import json
from pathlib import Path
from types import SimpleNamespace
from uuid import UUID, uuid4

from fastapi import HTTPException
import pytest

from messenger_platform_api import (
    main, media_auth, media_process_owner, media_process_runtime, media_storage_runtime,
    media_uploads as uploads,
)
from messenger_platform_api.config import Settings
from messenger_platform_api.media_process_owner import MediaProcessOwner
from test_media_application_wiring import BASE, KEY_RING
from test_media_upload_orchestration import DATA, actor, body, request_for, scene as scene


_DOMAIN = UUID("57c1086c-6582-422b-93d5-09c4c2019118")
_OWNER_ID = UUID("19c9799f-d66e-4cfe-9b6a-f702cc8f2388")
_SECRET = b"C" * 32
_OWNER = MediaProcessOwner(_DOMAIN, _OWNER_ID, _SECRET)
_FIELDS = ("media_recovery_domain_id", "media_process_owner_id", "media_process_owner_secret")
_ENV = ("MEDIA_RECOVERY_DOMAIN_ID", "MEDIA_PROCESS_OWNER_ID", "MEDIA_PROCESS_OWNER_SECRET")
_VALUES = (str(_DOMAIN), str(_OWNER_ID), _SECRET.hex())


def _settings(**changes):
    return replace(BASE, **{**dict(zip(_FIELDS, _VALUES, strict=True)), **changes})


class _Connection:
    def __init__(self):
        self.transaction = False
        self.calls = []

    def in_transaction(self):
        return self.transaction

    async def scalar(self, statement, parameters=None):
        self.transaction = True
        self.calls.append((str(statement), dict(parameters or {})))
        return {"verified": True}


class _Engine:
    def __init__(self):
        self.connection = _Connection()
        self.connections = self.disposed = 0

    @asynccontextmanager
    async def connect(self):
        self.connections += 1
        try:
            yield self.connection
        finally:
            self.connection.transaction = False

    async def dispose(self):
        self.disposed += 1


def _app(settings=None):
    return main.create_app(settings or _settings(), engine=_Engine(), identity_engine=_Engine())


def test_owner_configuration_is_default_absent_and_private_in_settings_service_and_openapi():
    empty = Settings(database_url="synthetic")
    assert all(getattr(empty, name) == "" for name in _FIELDS)
    app = _app()
    service = app.state.media_upload_service
    assert type(service._process_owner) is MediaProcessOwner
    assert service._process_owner._sql_parameters() == _OWNER._sql_parameters()
    public = repr(app.state.settings) + repr(service) + json.dumps(app.openapi())
    assert all(value not in public for value in _VALUES)


@pytest.mark.parametrize("enabled", (None, "0", "false", "true", "1"))
def test_only_explicit_media_opt_in_reads_all_three_owner_environment_fields(monkeypatch, enabled):
    seen = []
    values = {**dict(zip(_ENV, _VALUES, strict=True)), "MEDIA_UPLOADS_ENABLED": enabled,
        "MEDIA_KEY_RING_JSON": KEY_RING, "DATABASE_URL": BASE.database_url}

    def getenv(name, default=None):
        seen.append(name)
        return values.get(name, default)

    monkeypatch.setattr("os.getenv", getenv)
    settings = Settings.from_env()
    assert settings.media_uploads_enabled is (enabled == "1")
    assert tuple(getattr(settings, field) for field in _FIELDS) == (_VALUES if enabled == "1" else ("", "", ""))
    assert all((name in seen) is (enabled == "1") for name in _ENV)


def test_disabled_media_does_not_parse_even_invalid_owner_configuration(monkeypatch):
    def forbidden(*args, **kwargs):
        raise AssertionError("disabled_media_must_not_parse_owner")

    monkeypatch.setattr(media_process_owner, "parse_media_process_owner", forbidden)
    settings = _settings(media_uploads_enabled=False, media_key_ring_json="invalid",
        media_recovery_domain_id="invalid", media_process_owner_id=True, media_process_owner_secret=object())
    assert _app(settings).state.media_upload_service is None


@pytest.mark.parametrize("changes", (
    {"media_process_owner_id": ""},
    {"media_recovery_domain_id": str(_DOMAIN).upper()},
    {"media_process_owner_secret": "private-invalid-secret"},
), ids=("partial", "noncanonical-domain", "invalid-secret"))
def test_invalid_owner_configuration_fails_privately_before_any_engine_creation(monkeypatch, changes):
    def forbidden(*args, **kwargs):
        raise AssertionError("invalid_owner_configuration_created_engine")

    monkeypatch.setattr(main, "make_engine", forbidden)
    with pytest.raises(ValueError) as error:
        main.create_app(_settings(**changes))
    assert error.value.args == ("media_process_owner_configuration_invalid",)
    assert error.value.__cause__ is None
    assert all(value not in str(error.value) for value in (*_VALUES, "private-invalid-secret"))


@pytest.mark.parametrize("value", (object(), {"domain_id": _DOMAIN, "owner_id": _OWNER_ID, "secret": _SECRET}),
    ids=("unrelated-object", "duck-mapping"))
def test_service_rejects_non_typed_process_owner(value):
    ring = uploads.MediaKeyRing("synthetic", {"synthetic": b"S" * 32})
    with pytest.raises(ValueError, match="^media_process_owner_invalid$"):
        uploads.MediaUploadService(ring, process_owner=value)


def _startup(monkeypatch, app, *, failure=None, verify_wait=None, short_budget=False):
    events, budgets = [], []
    real_timeout, real_verify = asyncio.timeout, media_process_owner.verify_media_process_owner
    active = []

    @asynccontextmanager
    async def timeout(delay):
        assert delay == 10
        budget = real_timeout(0.02 if short_budget else delay)
        budgets.append(budget)
        async with budget:
            active.append(budget)
            try:
                yield budget
            finally:
                active.pop()

    async def runtime(connection):
        assert connection is app.state.engine.connection
        connection.transaction = True  # Existing runtime guard's SQL autobegins.
        events.append("runtime")

    async def guard(connection, name):
        assert connection is app.state.engine.connection and connection.in_transaction()
        assert len(active) == 1
        events.append(name)
        if failure == name:
            raise RuntimeError("media_process_runtime_unsafe" if name == "process" else "media_storage_runtime_unsafe")

    async def legacy(connection):
        await guard(connection, "legacy")

    async def process(connection):
        await guard(connection, "process")

    async def verify(connection, owner):
        assert connection is app.state.engine.connection and len(active) == 1
        assert owner._sql_parameters() == _OWNER._sql_parameters()
        events.append("verify")
        if failure == "verify":
            raise RuntimeError("media_process_owner_unavailable")
        if verify_wait is not None:
            verify_wait.set()
            await asyncio.Event().wait()
        await real_verify(connection, owner)

    async def identity(connection):
        assert connection is app.state.identity_engine.connection
        events.append("identity")

    monkeypatch.setattr(main, "assert_runtime_role", runtime)
    monkeypatch.setattr(main, "assert_identity_role", identity)
    monkeypatch.setattr(media_storage_runtime, "assert_media_storage_runtime_role", legacy)
    monkeypatch.setattr(media_process_runtime, "assert_media_process_runtime_role", process)
    monkeypatch.setattr(media_process_owner, "verify_media_process_owner", verify)
    monkeypatch.setattr(main.asyncio, "timeout", timeout)
    return events, budgets


@pytest.mark.parametrize("bound", (False, True), ids=("legacy0029", "process0030"))
async def test_startup_selects_exact_schema_guard_and_verifies_on_same_connection_and_budget(monkeypatch, bound):
    settings = _settings() if bound else replace(BASE)
    app = _app(settings)
    events, budgets = _startup(monkeypatch, app)
    async with app.router.lifespan_context(app):
        assert app.state.media_cleanup_healthy is True
        assert events == (["runtime", "process", "verify", "identity"] if bound else ["runtime", "legacy", "identity"])
    assert len(budgets) == 1
    assert app.state.engine.disposed == app.state.identity_engine.disposed == 1
    calls = app.state.engine.connection.calls
    assert len(calls) == int(bound)
    if bound:
        assert calls[0][0] == "SELECT public.media_process_owner_verify(:domain_uuid,:owner_uuid,:owner_secret)"
        assert calls[0][1] == _OWNER._sql_parameters()


@pytest.mark.parametrize("failure", ("legacy", "process", "verify"))
async def test_startup_guard_or_capability_failure_never_falls_back_or_serves(monkeypatch, failure):
    app = _app(replace(BASE) if failure == "legacy" else _settings())
    events, budgets = _startup(monkeypatch, app, failure=failure)
    code = {"legacy": "media_storage_runtime_unsafe", "process": "media_process_runtime_unsafe",
        "verify": "media_process_owner_unavailable"}[failure]
    with pytest.raises(RuntimeError, match="^" + code + "$"):
        async with app.router.lifespan_context(app):
            raise AssertionError("failed_owner_startup_served")
    assert events == {"legacy": ["runtime", "legacy"], "process": ["runtime", "process"],
        "verify": ["runtime", "process", "verify"]}[failure]
    assert len(budgets) == 1 and app.state.media_cleanup_healthy is False
    assert app.state.identity_engine.connections == 0
    assert app.state.engine.disposed == app.state.identity_engine.disposed == 1


async def test_process_verification_timeout_uses_the_schema_guard_budget_and_fails_privately(monkeypatch):
    app, verifying = _app(), asyncio.Event()
    events, budgets = _startup(monkeypatch, app, verify_wait=verifying, short_budget=True)
    with pytest.raises(RuntimeError, match="^media_process_runtime_unsafe$"):
        async with app.router.lifespan_context(app):
            raise AssertionError("timed_out_owner_startup_served")
    assert verifying.is_set() and events == ["runtime", "process", "verify"]
    assert len(budgets) == 1 and budgets[0].expired()
    assert app.state.media_cleanup_healthy is False and app.state.identity_engine.connections == 0
    assert app.state.engine.disposed == app.state.identity_engine.disposed == 1


def _scope_seam(monkeypatch, *, bound=True, failure=None):
    captured, events, budgets = actor(), [], []
    request = request_for(captured)
    real_timeout = asyncio.timeout

    class Session:
        configured = transaction = False

        async def __aenter__(self):
            events.append("session")
            return self

        async def __aexit__(self, *args):
            self.transaction = False
            events.append("closed")

        def in_transaction(self):
            return self.transaction

        async def execute(self, statement):
            table = statement.get_final_froms()[0].name
            assert getattr(statement, "_for_update_arg", None) is not None
            assert "identity" in events and (not bound or "owner" in events)
            events.append({"messenger_accounts": "account", "conversations": "conversation", "memberships": "member"}[table])
            row = {"id": captured.account_id, "status": "active"}
            return SimpleNamespace(mappings=lambda: SimpleNamespace(first=lambda: row))

    session = Session()

    def timeout(delay):
        assert delay == 2
        budget = real_timeout(0.01 if failure == "timeout" else delay)
        budgets.append(budget)
        return budget

    async def configure(current, tenant):
        assert current is session and tenant == captured.tenant_id
        session.configured = session.transaction = True
        events.append("configure")

    async def lock(current, owner):
        assert current is session and session.configured and session.in_transaction()
        assert owner is _OWNER and events == ["session", "configure"]
        events.append("owner")
        if failure == "unavailable":
            raise RuntimeError("synthetic-private-owner-failure")
        if failure == "cancel":
            raise asyncio.CancelledError
        if failure == "timeout":
            await asyncio.Event().wait()

    async def identity(current_request, original):
        assert current_request is request and original == media_auth._original_identity(captured)
        assert session.configured and (not bound or events[-1] == "owner")
        events.append("identity")

    async def fresh(current_request, ctx):
        assert current_request is request and ctx.session is session and ctx.actor is captured
        assert events[-3:] == ["account", "conversation", "member"]
        events.append("fresh")
        return captured.authenticated_at

    monkeypatch.setattr(media_auth, "AsyncSession", lambda engine: session)
    monkeypatch.setattr(media_auth, "_configure", configure)
    monkeypatch.setattr(media_auth, "lock_media_process_owner", lock)
    monkeypatch.setattr(media_auth, "stream_cookie_user", identity)
    monkeypatch.setattr(media_auth, "_fresh_gate", fresh)
    monkeypatch.setattr(media_auth.asyncio, "timeout", timeout)
    return request, captured, session, events, budgets


@pytest.mark.parametrize("bound", (False, True), ids=("legacy", "owner-prelude"))
async def test_media_scope_owner_prelude_uses_configured_same_session_before_identity_and_parent_locks(monkeypatch, bound):
    request, captured, session, events, budgets = _scope_seam(monkeypatch, bound=bound)
    async with media_auth.media_scope(request, captured, process_owner=_OWNER if bound else None) as ctx:
        assert ctx.session is session and ctx._active is True
        events.append("yield")
    assert ctx._active is False
    assert events == ["session", "configure", *(["owner"] if bound else []), "identity", "account",
        "conversation", "member", "fresh", "yield", "closed"]
    assert len(budgets) == 1 and not budgets[0].expired()


@pytest.mark.parametrize("failure", ("unavailable", "timeout"))
async def test_owner_prelude_failure_or_original_scope_timeout_prevents_identity_and_parent_locks(monkeypatch, failure):
    request, captured, _, events, budgets = _scope_seam(monkeypatch, failure=failure)
    with pytest.raises(HTTPException) as error:
        async with media_auth.media_scope(request, captured, process_owner=_OWNER):
            raise AssertionError("failed_owner_prelude_yielded_authority")
    assert (error.value.status_code, error.value.detail) == (503, "media_authority_unavailable")
    assert events == ["session", "configure", "owner", "closed"]
    assert len(budgets) == 1 and budgets[0].expired() is (failure == "timeout")


async def test_owner_prelude_cancellation_is_preserved_and_does_not_enter_identity_or_parent_locks(monkeypatch):
    request, captured, _, events, budgets = _scope_seam(monkeypatch, failure="cancel")
    with pytest.raises(asyncio.CancelledError):
        async with media_auth.media_scope(request, captured, process_owner=_OWNER):
            raise AssertionError("cancelled_owner_prelude_yielded_authority")
    assert events == ["session", "configure", "owner", "closed"]
    assert len(budgets) == 1 and not budgets[0].expired()


def _receive_values(name):
    values = {}
    for field, kind in uploads._RPC_ARGS[name]:
        values[field] = {"uuid": uuid4(), "bigint": 1, "integer": 1, "text": "synthetic", "bytea": b"synthetic",
            "jsonb": {"synthetic": True}}[kind]
    return values


@pytest.mark.parametrize("bound", (False, True), ids=("legacy", "owner-bound"))
@pytest.mark.parametrize("name", ("media_receive_claim", "media_bytes_commit", "media_receive_release"))
async def test_service_mutator_rpc_binds_exact_owner_prefix_and_preserves_legacy_contract(bound, name):
    service = uploads.MediaUploadService(uploads.MediaKeyRing("synthetic", {"synthetic": b"S" * 32}),
        process_owner=_OWNER if bound else None)
    calls = []

    class Session:
        async def scalar(self, statement, parameters):
            calls.append((str(statement), dict(parameters)))
            return {"synthetic": True}

    values = _receive_values(name)
    assert await service._receive_rpc(Session(), name, **values) == {"synthetic": True}
    assert len(calls) == 1
    statement, parameters = calls[0]
    effective = "media_process_" + name.removeprefix("media_") if bound else name
    expected_prefix = ("domain_uuid=>CAST(:domain_uuid AS uuid),owner_uuid=>CAST(:owner_uuid AS uuid),"
        "owner_secret=>CAST(:owner_secret AS text),") if bound else ""
    assert statement.startswith("SELECT public." + effective + "(" + expected_prefix + "tenant_uuid=>")
    expected = {**(_OWNER._sql_parameters() if bound else {}), **values, "actor": uploads._canonical(values["actor"]).decode()}
    assert parameters == expected
    assert list(parameters)[:3] == (["domain_uuid", "owner_uuid", "owner_secret"] if bound else list(values)[:3])
    assert _SECRET.hex() not in statement and str(_DOMAIN) not in statement and str(_OWNER_ID) not in statement


async def test_service_mutator_helper_rejects_read_rpc_or_owner_override_before_sql():
    service = uploads.MediaUploadService(uploads.MediaKeyRing("synthetic", {"synthetic": b"S" * 32}), process_owner=_OWNER)

    class Session:
        async def scalar(self, *args, **kwargs):
            raise AssertionError("invalid_receive_binding_reached_sql")

    with pytest.raises(ValueError, match="^media_rpc_arguments_invalid$"):
        await service._receive_rpc(Session(), "media_commit_replay", **_receive_values("media_commit_replay"))
    with pytest.raises(ValueError, match="^media_rpc_arguments_invalid$"):
        await service._receive_rpc(Session(), "media_receive_claim", **_receive_values("media_receive_claim"),
            owner_secret="00" * 32)


def _owned_scene(scene, monkeypatch, *, fail_release=False):
    original_scope, original_rpc = uploads.media_auth.media_scope, uploads._rpc
    scene.service = uploads.MediaUploadService(scene.ring, process_owner=_OWNER)
    calls, scopes = [], []

    @asynccontextmanager
    async def scope(request, captured, *, parent_write=False, process_owner=None):
        assert process_owner is _OWNER
        scopes.append((captured, parent_write))
        async with original_scope(request, captured, parent_write=parent_write) as ctx:
            yield ctx

    async def rpc(session, name, **parameters):
        values = dict(parameters)
        if name in {"media_process_receive_claim", "media_process_receive_release", "media_process_bytes_commit"}:
            calls.append(name)
            assert {key: values.pop(key) for key in ("domain_uuid", "owner_uuid", "owner_secret")} == _OWNER._sql_parameters()
            if fail_release and name == "media_process_receive_release":
                raise RuntimeError("synthetic-bound-release-unavailable")
            name = "media_" + name.removeprefix("media_process_")
        else:
            calls.append(name)
            assert not {"domain_uuid", "owner_uuid", "owner_secret"}.intersection(values)
        return await original_rpc(session, name, **values)

    monkeypatch.setattr(uploads.media_auth, "media_scope", scope)
    monkeypatch.setattr(uploads, "_rpc", rpc)
    return calls, scopes


@pytest.fixture
async def draining_scene(scene):
    try:
        yield scene
    finally:
        # Even an assertion failure settles only this synthetic service's
        # cleanup before its fake SQL/session monkeypatches are removed.
        await scene.service.drain_cleanup()


@pytest.mark.parametrize("operation", ("reserve", "metadata", "listing", "delete"))
async def test_other_service_operations_forward_owner_scope_and_keep_their_existing_rpcs(draining_scene, monkeypatch, operation):
    scene = draining_scene
    calls, scopes = _owned_scene(scene, monkeypatch)
    request = request_for(scene.actor, upload_id=scene.upload_id,
        method="GET" if operation in {"metadata", "listing"} else "POST")
    if operation == "reserve":
        await scene.service.reserve(request, body(conversation_id=str(scene.actor.conversation_id)), "synthetic-owner-intent")
    elif operation == "metadata":
        await scene.service.metadata(request, scene.upload_id)
    elif operation == "listing":
        scene.list_items = [scene.command]
        await scene.service.listing(request, scene.actor.conversation_id)
    else:
        await scene.service.delete(request, scene.upload_id, uploads.DeleteUpload(expected_version=1), "synthetic-owner-delete")
    assert calls == {"reserve": ["media_intent_replay", "media_intent_create"], "metadata": ["media_metadata_get"],
        "listing": ["media_metadata_list"], "delete": ["media_delete_replay", "media_delete"]}[operation]
    assert len(scopes) == 1 and scopes[0][1] is (operation in {"metadata", "listing"})
    assert scene.active == 0 and scene.service._admission.stats.active == 0


async def test_owner_content_claim_and_commit_are_bound_while_readonly_replay_remains_old_rpc(draining_scene, monkeypatch):
    scene = draining_scene
    calls, scopes = _owned_scene(scene, monkeypatch)

    async def receive():
        return {"type": "http.request", "body": DATA, "more_body": False}

    result = await scene.service.content(request_for(scene.actor, upload_id=scene.upload_id,
        ticket=scene.ticket, receive=receive), scene.upload_id)
    assert result["state"] == "quarantined"
    assert calls == ["media_commit_replay", "media_commit_replay", "media_process_receive_claim",
        "media_commit_replay", "media_process_bytes_commit"]
    assert len(scopes) == 3 and all(not parent_write for _, parent_write in scopes)
    assert scene.active == 0 and scene.service._admission.stats.active == 0
    assert scene.service.cleanup_quiescent and not scene.releases
    assert all(value not in json.dumps(result) for value in _VALUES)


@pytest.mark.parametrize("fail_release", (False, True), ids=("released", "bound-release-fails"))
async def test_owner_hash_failure_cleanup_uses_bound_release_without_legacy_fallback(draining_scene, monkeypatch, fail_release):
    scene = draining_scene
    calls, scopes = _owned_scene(scene, monkeypatch, fail_release=fail_release)

    async def receive():
        return {"type": "http.request", "body": b"X" * len(DATA), "more_body": False}

    with pytest.raises(HTTPException) as error:
        await scene.service.content(request_for(scene.actor, upload_id=scene.upload_id,
            ticket=scene.ticket, receive=receive), scene.upload_id)
    assert (error.value.status_code, error.value.detail) == (422, "upload_digest_mismatch")
    assert await scene.service.drain_cleanup() is (not fail_release)
    assert calls == ["media_commit_replay", "media_commit_replay", "media_process_receive_claim", "media_process_receive_release"]
    assert len(scopes) == 2 and scene.active == 0
    assert len(scene.releases) == int(not fail_release)
    assert scene.service.cleanup_failures == int(fail_release)
    assert scene.service.cleanup_quiescent and scene.service._admission.stats.active == 0
    assert "media_bytes_commit" not in scene.events and "encrypt" not in scene.events


async def test_owner_committed_replay_takes_no_new_receive_binding_or_body(draining_scene, monkeypatch):
    scene = draining_scene
    calls, scopes = _owned_scene(scene, monkeypatch)
    scene.commit_replay = {**scene.command, "state": "quarantined", "version": 2}
    result = await scene.service.content(request_for(scene.actor, upload_id=scene.upload_id,
        ticket=scene.ticket), scene.upload_id)
    assert result["state"] == "quarantined" and calls == ["media_commit_replay"]
    assert len(scopes) == 1 and scene.claims == 0 and not scene.releases
    assert scene.service._admission.stats.active == 0 and scene.service.cleanup_quiescent


@pytest.mark.parametrize("role", ("api", "jobs", "console", "identitymail", "invitationmail"))
def test_local_children_preserve_process_capability_only_for_api_case_insensitively(role):
    path = Path(__file__).resolve().parents[1] / "scripts/local.py"
    spec = importlib.util.spec_from_file_location("media_process_local_wiring", path)
    launcher = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(launcher)
    environment = {"PATH": "synthetic-path", "MEDIA_UPLOADS_ENABLED": "1", "MEDIA_KEY_RING_JSON": KEY_RING}
    for name, value in zip(_ENV, _VALUES, strict=True):
        environment[name] = environment[name.lower()] = environment[name.title()] = value
    original = dict(environment)
    child = launcher.local_child_environment(environment, role)
    assert environment == original
    for name in _ENV:
        matching = {key: value for key, value in child.items() if key.upper() == name}
        assert matching == ({key: value for key, value in environment.items() if key.upper() == name} if role == "api" else {})
