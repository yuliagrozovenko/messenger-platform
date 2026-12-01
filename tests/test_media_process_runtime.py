"""Strict0030 startup guard gates; root alone executes actual owned-clone tests.

The positive control uses the real restricted runtime login. Adversarial probes
are explicit admin transactions with LOCAL SESSION AUTHORIZATION, always rolled
back. They qualify catalogue rejection, not production credentials, readiness,
physical process death, full schema/source arithmetic or restore correctness.
"""
from __future__ import annotations

import asyncio
from uuid import uuid4

import pytest
import sqlalchemy as sa
from sqlalchemy.exc import SQLAlchemyError

from messenger_platform_api import media_process_runtime as guard
from test_media_process_storage import process_scratch as process_scratch
from test_media_storage_quarantine import quarantine_scratch as quarantine_scratch
from test_media_storage_runtime import (
    _ADVERSARIES as _OLD_ADVERSARIES, _apply_adversary as _old_adversary,
    _evidence, _identity, _owned_clone, _quoted_role,
)

_ERROR = "media_process_runtime_unsafe"
_OWNER = "messenger_media_storage_owner"
_SUPERVISOR = "messenger_media_supervisor"
_VERIFY = "public.media_process_owner_verify(uuid,uuid,text)"
_AUTH = "public.media_process_auth(uuid,uuid,text,boolean)"
_OLD_CLAIM = "public.media_receive_claim(uuid,uuid,uuid,jsonb,uuid,uuid,uuid)"
_NEW_ADVERSARIES = (
    "wrong-head", "api-unbound-claim", "api-supervisor-execute", "supervisor-old-execute",
    "supervisor-private-execute", "supervisor-owner-secret-column", "supervisor-foreign-table",
    "supervisor-login", "supervisor-membership", "supervisor-default-grant",
    "process-helper-forged-body", "process-helper-search-path", "process-protected-definer",
    "sidecar-unlogged", "sidecar-force-rls-disabled", "sidecar-policy-drift",
    "owner-sidecar-delete-revoked", "missing-process-rpc", "extra-process-overload",
)


async def _safe(connection):
    before = await _identity(connection)
    assert before[0] == before[1]
    assert await asyncio.wait_for(guard.assert_media_process_runtime_role(connection), 5) is None
    assert connection.in_transaction()
    assert await _identity(connection) == before


async def _unsafe(connection):
    before = await _identity(connection)
    with pytest.raises(RuntimeError) as error:
        await asyncio.wait_for(guard.assert_media_process_runtime_role(connection), 5)
    assert type(error.value) is RuntimeError and error.value.args == (_ERROR,)
    assert error.value.__cause__ is None
    assert connection.in_transaction()
    assert await _identity(connection) == before


async def _real_runtime_control(fixture):
    async with fixture.runtime.connect() as connection, connection.begin():
        await connection.execute(sa.text("SET LOCAL statement_timeout='2s'"))
        runtime, login = (await _identity(connection))[:2]
        assert runtime == login and runtime not in {_OWNER, _SUPERVISOR}
        assert (await connection.execute(sa.text("SELECT version_num FROM public.alembic_version"))).scalars().all() == ["0030"]
        await _safe(connection)
        return runtime


async def _adversary(connection, scenario, runtime):
    api, owner, supervisor = map(_quoted_role, (runtime, _OWNER, _SUPERVISOR))
    if scenario in _OLD_ADVERSARIES:
        await _old_adversary(connection, scenario, runtime)
    elif scenario == "wrong-head":
        await connection.execute(sa.text("UPDATE public.alembic_version SET version_num='0029'"))
        assert await connection.scalar(sa.text("SELECT version_num FROM public.alembic_version")) == "0029"
    elif scenario == "api-unbound-claim":
        await connection.execute(sa.text("GRANT EXECUTE ON FUNCTION "+_OLD_CLAIM+" TO "+api))
    elif scenario == "api-supervisor-execute":
        await connection.execute(sa.text("GRANT EXECUTE ON FUNCTION public.media_process_domain_activate(uuid,uuid) TO "+api))
    elif scenario == "supervisor-old-execute":
        await connection.execute(sa.text("GRANT EXECUTE ON FUNCTION "+_OLD_CLAIM+" TO "+supervisor))
    elif scenario == "supervisor-private-execute":
        await connection.execute(sa.text("GRANT EXECUTE ON FUNCTION "+_AUTH+" TO "+supervisor))
    elif scenario == "supervisor-owner-secret-column":
        await connection.execute(sa.text("GRANT SELECT(secret_verifier) ON public.media_process_owners TO "+supervisor))
    elif scenario == "supervisor-foreign-table":
        await connection.execute(sa.text("GRANT SELECT ON public.user_sessions TO "+supervisor))
    elif scenario == "supervisor-login":
        await connection.execute(sa.text("ALTER ROLE "+supervisor+" LOGIN"))
    elif scenario == "supervisor-membership":
        target = _quoted_role("mp_process_adversary_"+uuid4().hex)
        await connection.execute(sa.text("CREATE ROLE "+target+" NOLOGIN NOINHERIT"))
        await connection.execute(sa.text("GRANT "+supervisor+" TO "+target))
    elif scenario == "supervisor-default-grant":
        await connection.execute(sa.text("ALTER DEFAULT PRIVILEGES IN SCHEMA public GRANT SELECT ON TABLES TO "+supervisor))
    elif scenario == "process-helper-forged-body":
        await connection.execute(sa.text("CREATE OR REPLACE FUNCTION public.media_process_auth(domain_uuid uuid,owner_uuid uuid,"
            "owner_secret text,exclusive_owner boolean) RETURNS jsonb LANGUAGE plpgsql SECURITY DEFINER "
            "SET search_path=pg_catalog AS $$ BEGIN RETURN NULL; END $$"))
    elif scenario == "process-helper-search-path":
        await connection.execute(sa.text("ALTER FUNCTION "+_AUTH+" SET search_path=public,pg_catalog"))
    elif scenario == "process-protected-definer":
        await connection.execute(sa.text("ALTER FUNCTION public.media_process_protected_guard() SECURITY DEFINER"))
    elif scenario == "sidecar-unlogged":
        await connection.execute(sa.text("ALTER TABLE public.media_receive_ownership SET UNLOGGED"))
    elif scenario == "sidecar-force-rls-disabled":
        await connection.execute(sa.text("ALTER TABLE public.media_process_owners NO FORCE ROW LEVEL SECURITY"))
    elif scenario == "sidecar-policy-drift":
        await connection.execute(sa.text("ALTER POLICY media_process_owner ON public.media_receive_ownership USING(false)"))
    elif scenario == "owner-sidecar-delete-revoked":
        await connection.execute(sa.text("REVOKE DELETE ON public.media_receive_ownership FROM "+owner))
    elif scenario == "missing-process-rpc":
        await connection.execute(sa.text("DROP FUNCTION "+_VERIFY))
    elif scenario == "extra-process-overload":
        await connection.execute(sa.text("CREATE FUNCTION public.media_process_owner_verify(value text) RETURNS jsonb "
            "LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $$ BEGIN RETURN NULL; END $$"))
        await connection.execute(sa.text("ALTER FUNCTION public.media_process_owner_verify(text) OWNER TO "+owner))
    else:
        raise AssertionError("unknown_process_runtime_adversary")


async def test_actual_process_runtime_login_passes_and_admin_set_role_fail(process_scratch):  # noqa: F811
    fixture = process_scratch
    runtime = await _real_runtime_control(fixture)
    async with fixture.admin.connect() as connection:
        await _owned_clone(fixture, connection)
        before = await _evidence(connection)
        await _unsafe(connection)
        await connection.execute(sa.text("SET LOCAL ROLE "+_quoted_role(runtime)))
        assert (await _identity(connection))[:2] != (runtime, runtime)
        await _unsafe(connection)
        await connection.rollback()
        assert await _evidence(connection) == before
    assert await _real_runtime_control(fixture) == runtime


@pytest.mark.parametrize("scenario", (*_OLD_ADVERSARIES, *_NEW_ADVERSARIES))
async def test_actual_process_catalog_drift_rejected_without_repair(process_scratch, scenario):  # noqa: F811
    fixture = process_scratch
    runtime = await _real_runtime_control(fixture)
    async with fixture.admin.connect() as connection:
        transaction = await connection.begin()
        try:
            await _owned_clone(fixture, connection)
            before = await _evidence(connection)
            administrator = (await _identity(connection))[1]
            await connection.execute(sa.text("SET LOCAL statement_timeout='2s'"))
            await connection.execute(sa.text("SET LOCAL SESSION AUTHORIZATION "+_quoted_role(runtime)))
            await _safe(connection)
            await connection.execute(sa.text("RESET SESSION AUTHORIZATION"))
            await _adversary(connection, scenario, runtime)
            mutated = await _evidence(connection)
            assert mutated != before
            await connection.execute(sa.text("SET LOCAL SESSION AUTHORIZATION "+_quoted_role(runtime)))
            await _unsafe(connection)
            await connection.execute(sa.text("RESET SESSION AUTHORIZATION"))
            assert (await _identity(connection))[:2] == (administrator, administrator)
            assert await _evidence(connection) == mutated
        finally:
            await transaction.rollback()
        assert await _evidence(connection) == before
    assert await _real_runtime_control(fixture) == runtime


class _Result:
    def __init__(self, rows):
        self.rows = rows

    def scalars(self):
        return self

    def all(self):
        return self.rows


class _Connection:
    def __init__(self, revisions):
        self.revisions = revisions
        self.statements = []

    async def execute(self, statement):
        self.statements.append(str(statement))
        return _Result(self.revisions)


def _stages(monkeypatch, *, failure=None):
    calls = []

    async def roles(connection):
        calls.append("roles")
        if failure is not None:
            raise failure
        return "runtime", "administrator"

    def stage(name, result=None):
        async def invoke(*args):
            calls.append(name)
            return result
        return invoke

    monkeypatch.setattr(guard, "_check_roles", roles)
    monkeypatch.setattr(guard, "_check_revision", stage("revision"))
    monkeypatch.setattr(guard, "_check_tables", stage("tables"))
    monkeypatch.setattr(guard, "_check_owner_grants", stage("owner"))
    monkeypatch.setattr(guard, "_check_functions", stage("functions", {"maintenance": [1, 2], "supervisor": list(range(3, 9))}))
    monkeypatch.setattr(guard, "_check_isolated_role", stage("isolation"))
    return calls


async def test_pure_exact30_dispatch_uses_both_isolated_roles(monkeypatch):
    calls = _stages(monkeypatch)
    connection = _Connection(["0030"])
    assert await guard.assert_media_process_runtime_role(connection) is None
    assert calls == ["roles", "revision", "tables", "owner", "functions", "isolation", "isolation"]
    assert connection.statements == ["SELECT version_num FROM public.alembic_version"]


@pytest.mark.parametrize("revisions", [[], ["0029"], ["0031"], ["0030", "0030"], ["0030", "0029"]])
async def test_pure_unknown_or_inexact_head_has_no_fallback(monkeypatch, revisions):
    calls = _stages(monkeypatch)
    with pytest.raises(RuntimeError, match="^"+_ERROR+"$"):
        await guard.assert_media_process_runtime_role(_Connection(revisions))
    assert calls == ["roles", "revision"]


async def test_pure_sql_failure_is_fixed_and_private(monkeypatch):
    _stages(monkeypatch, failure=SQLAlchemyError("synthetic private SQL diagnostic"))
    with pytest.raises(RuntimeError) as error:
        await guard.assert_media_process_runtime_role(_Connection(["0030"]))
    assert error.value.args == (_ERROR,) and error.value.__cause__ is None


@pytest.mark.parametrize("failure", [asyncio.CancelledError(), TimeoutError("synthetic caller deadline")])
async def test_pure_external_cancellation_and_timeout_propagate(monkeypatch, failure):
    _stages(monkeypatch, failure=failure)
    with pytest.raises(type(failure)) as error:
        await guard.assert_media_process_runtime_role(_Connection(["0030"]))
    assert error.value is failure


def test_pure_process_function_contract_has_qualified_numeric_and_invoker_guard():
    pins = guard._new_function_pins()
    assert len(pins) == 47
    identity = guard._identity("public.media_process_owner_register(uuid,uuid,bytea,uuid,bigint,uuid,text,bigint,numeric)")
    assert identity in pins and identity[2][-1] == "pg_catalog.numeric"
    assert pins[("public", "media_process_protected_guard", ())][3] is False
    assert pins[("public", "media_process_equal_guard", ())][3] is True
