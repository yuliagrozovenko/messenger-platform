"""Pure0030 ordinary rollback control; no live database-fault qualification.

The real pinned paid-probe settlement helper runs against a scripted connection.
BEGIN-ACK uncertainty, original body errors, cancellation during rollback and
cleanup failure are controlled explicitly. No SQL predicate, encrypted restore,
native death, production credential or actual PostgreSQL fault is attested.
Independent catalogue approval is read unchanged and never patched True.
"""
from __future__ import annotations

import asyncio
import importlib
import importlib.util
from pathlib import Path
import sys
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock
from uuid import uuid4

import asyncpg
import pytest


ROOT = Path(__file__).resolve().parents[1]
ROLES = ("messenger_runtime", "messenger_identity", "messenger_billing_fake", "messenger_billing_ingress")
PRIVATE = "synthetic_ordinary_rollback_private_detail"
_PHASE = "backup_process_restore_ordinary_phase_invalid"
_ROLLBACK = "backup_process_restore_ordinary_rollback_failed"


class _Transaction:
    def __init__(self, connection, readonly):
        self.connection, self.readonly = connection, readonly

    async def __aenter__(self):
        self.previous_active = self.connection.active
        self.connection.active = True
        self.connection.events.append("readonly_enter")
        return self

    async def __aexit__(self, *_error):
        self.connection.active = self.previous_active
        self.connection.events.append("readonly_exit")

    async def start(self):
        connection = self.connection
        connection.events.append("begin_attempt")
        if connection.begin_reached_server:
            connection.active = True
        if connection.begin_error is not None:
            raise connection.begin_error
        connection.active = True
        connection.events.append("begin_ack")

    async def rollback(self):
        connection = self.connection
        connection.events.append("rollback_attempt")
        if connection.block_rollback:
            connection.rollback_entered.set()
            try:
                await connection.rollback_release.wait()
            except asyncio.CancelledError:
                connection.rollback_cancelled = True
                raise
        if connection.rollback_error is not None:
            raise connection.rollback_error
        connection.active = False
        connection.events.append("rollback_ack")


class _Connection:
    def __init__(self):
        self.active = False
        self.events = []
        self.identifier, self.tenant = uuid4(), uuid4()
        self.begin_reached_server, self.begin_error, self.rollback_error = True, None, None
        self.block_rollback = self.rollback_cancelled = False
        self.rollback_entered, self.rollback_release = asyncio.Event(), asyncio.Event()

    def is_in_transaction(self):
        return self.active

    def transaction(self, **options):
        return _Transaction(self, options.get("readonly", False))

    async def fetchval(self, statement):
        if statement == "SELECT current_user":
            return "synthetic_administrator"
        assert statement == "SELECT to_regclass('public.media_resource_usage')"
        return "media_resource_usage"

    async def fetchrow(self, statement, *_arguments):
        if statement.startswith("SELECT * FROM public.inbox_purge_expired"):
            raise asyncpg.InsufficientPrivilegeError("synthetic_runtime_denial")
        assert statement.startswith(("SELECT * FROM inbox_notes", "SELECT * FROM inbox_note_revisions", "SELECT id FROM "))
        return {"id": self.identifier, "tenant_id": self.tenant}

    async def execute(self, statement, *_arguments):
        if statement == "ROLLBACK":
            self.events.append("raw_rollback_attempt")
            if self.rollback_error is not None:
                raise self.rollback_error
            self.active = False
            self.events.append("raw_rollback_ack")
        else:
            assert self.active is True


@pytest.fixture
def boundary(monkeypatch):
    scripts, name = str(ROOT / "scripts"), "_ordinary_rollback_boundary_" + uuid4().hex
    sys.path.insert(0, scripts)
    try:
        spec = importlib.util.spec_from_file_location(name, ROOT / "scripts/backup_restore_check.py")
        backup = importlib.util.module_from_spec(spec)
        sys.modules[name] = backup
        spec.loader.exec_module(backup)
        probe = importlib.import_module("media_process_0030_restore_probe")
        assert probe.catalogue.PINS_APPROVED is True, "Genuine independent0030 catalogue required"
        connection = _Connection()
        state = SimpleNamespace(backup=backup, connection=connection, revision="0030", body_error=None,
            body_calls=0, settle_calls=0, original_settle=probe._settle_rollback)

        async def selector(*_arguments, **_options):
            return SimpleNamespace(schema_revision=state.revision)

        async def denied(*_arguments, **_options):
            state.body_calls += 1
            if state.body_error is not None:
                raise state.body_error

        async def settled(admin, transaction, started):
            state.settle_calls += 1
            connection.events.append("settle_enter")
            await state.original_settle(admin, transaction, started)
            connection.events.append("settle_return")

        async def paid(*_arguments, **_options):
            assert connection.active is False
            connection.events.append("paid30")

        async def old28(*_arguments):
            assert connection.active is True
            connection.events.append("paid28")

        async def old29(*_arguments):
            assert connection.active is False
            connection.events.append("paid29")

        state.paid = AsyncMock(side_effect=paid)
        state.old28, state.old29 = AsyncMock(side_effect=old28), AsyncMock(side_effect=old29)
        state.module = SimpleNamespace(verify_storage_purge_rollback_probe_0030=state.paid, _settle_rollback=settled)
        state.importer = Mock(return_value=state.module)
        monkeypatch.setattr(backup, "import_module", state.importer)
        monkeypatch.setattr(backup, "storage_snapshot_checker", selector)
        monkeypatch.setattr(backup, "reject_financial_probe", denied)
        monkeypatch.setattr(backup, "reject_storage_probe", AsyncMock())
        monkeypatch.setattr(backup, "verify_storage_purge_rollback_probe", state.old28)
        monkeypatch.setattr(backup, "verify_storage_purge_rollback_probe_0029", state.old29)
        yield state
    finally:
        sys.path.remove(scripts)
        sys.modules.pop(name, None)


async def _call(boundary):
    await boundary.backup.verify_collaboration_rollback_probes(boundary.connection, ROLES[0],
        schema_revision=boundary.revision, restricted_roles=ROLES)


def _failure(kind):
    return {"error": ValueError, "timeout": TimeoutError, "cancel": asyncio.CancelledError}[kind](PRIVATE)


def _no_paid(boundary):
    for callback in (boundary.paid, boundary.old28, boundary.old29):
        callback.assert_not_called()


async def _expect_error(boundary, failure):
    if isinstance(failure, (TimeoutError, asyncio.CancelledError)):
        with pytest.raises(type(failure)) as error:
            await _call(boundary)
        assert error.value is failure
    else:
        with pytest.raises(RuntimeError) as error:
            await _call(boundary)
        assert error.value.args == (_PHASE,) and error.value.__cause__ is None and error.value.__suppress_context__
        assert PRIVATE not in str(error.value)


async def test_30_paid_probe_runs_only_after_real_settlement_returns_idle(boundary):
    await _call(boundary)
    assert boundary.settle_calls == 1 and boundary.body_calls == 7
    assert boundary.connection.events.index("rollback_ack") < boundary.connection.events.index("settle_return")
    assert boundary.connection.events.index("settle_return") < boundary.connection.events.index("paid30")
    assert boundary.connection.active is False
    assert [call.args[0] for call in boundary.importer.call_args_list] == ["media_process_0030_restore_probe"] * 2
    boundary.old28.assert_not_called()
    boundary.old29.assert_not_called()


@pytest.mark.parametrize("reached_server", [False, True], ids=["before-begin", "ack-lost"])
@pytest.mark.parametrize("kind", ["error", "timeout", "cancel"])
async def test_30_begin_uncertainty_is_settled_before_failure_without_body_or_paid(boundary, reached_server, kind):
    connection, failure = boundary.connection, _failure(kind)
    connection.begin_reached_server, connection.begin_error = reached_server, failure
    await _expect_error(boundary, failure)
    assert connection.active is False and boundary.settle_calls == 1 and boundary.body_calls == 0
    assert ("raw_rollback_ack" in connection.events) is reached_server
    assert "rollback_attempt" not in connection.events
    _no_paid(boundary)


@pytest.mark.parametrize("kind", ["error", "timeout", "cancel"])
async def test_30_original_body_failure_rolls_back_and_timeout_cancel_identity_survives(boundary, kind):
    failure = boundary.body_error = _failure(kind)
    await _expect_error(boundary, failure)
    assert boundary.connection.active is False and boundary.settle_calls == 1 and boundary.body_calls == 1
    assert boundary.connection.events.count("rollback_ack") == 1
    _no_paid(boundary)


@pytest.mark.parametrize("kind", ["timeout", "cancel"])
async def test_30_repeated_cleanup_cancel_cannot_replace_original_body_timeout_or_cancel(boundary, kind):
    connection, failure = boundary.connection, _failure(kind)
    boundary.body_error, connection.block_rollback = failure, True
    task = asyncio.create_task(_call(boundary))
    try:
        await asyncio.wait_for(connection.rollback_entered.wait(), 1)
        task.cancel("later-cleanup-cancel")
        await asyncio.sleep(0)
        task.cancel("repeated-cleanup-cancel")
        await asyncio.sleep(0)
        assert not task.done() and not connection.rollback_cancelled
        connection.rollback_release.set()
        with pytest.raises(type(failure)) as error:
            await task
        assert error.value is failure and connection.active is False
        assert connection.events.count("rollback_ack") == 1
        _no_paid(boundary)
    finally:
        connection.rollback_release.set()
        await asyncio.gather(task, return_exceptions=True)


async def test_30_repeated_first_cancellation_during_normal_rollback_is_preserved_and_settled(boundary):
    connection = boundary.connection
    connection.block_rollback = True
    task = asyncio.create_task(_call(boundary))
    try:
        await asyncio.wait_for(connection.rollback_entered.wait(), 1)
        task.cancel("first")
        await asyncio.sleep(0)
        task.cancel("second")
        await asyncio.sleep(0)
        assert not task.done() and not connection.rollback_cancelled
        connection.rollback_release.set()
        with pytest.raises(asyncio.CancelledError) as error:
            await task
        assert error.value.args == ("first",) and connection.active is False
        _no_paid(boundary)
    finally:
        connection.rollback_release.set()
        await asyncio.gather(task, return_exceptions=True)


async def test_30_original_outer_deadline_waits_for_rollback_before_timeout_and_never_pays(boundary):
    connection = boundary.connection
    connection.block_rollback = True
    timer = asyncio.timeout(1)

    async def bounded():
        async with timer:
            await _call(boundary)

    task = asyncio.create_task(bounded())
    try:
        await asyncio.wait_for(connection.rollback_entered.wait(), 1)
        timer.reschedule(asyncio.get_running_loop().time())
        await asyncio.sleep(0.01)
        assert timer.expired() and not task.done() and not connection.rollback_cancelled
        connection.rollback_release.set()
        with pytest.raises(TimeoutError):
            await task
        assert connection.active is False
        _no_paid(boundary)
    finally:
        connection.rollback_release.set()
        await asyncio.gather(task, return_exceptions=True)


@pytest.mark.parametrize("primary", [None, "error", "timeout", "cancel"])
async def test_30_cleanup_failure_dominates_fixed_and_connection_must_be_discarded(boundary, primary):
    connection = boundary.connection
    if primary is not None:
        boundary.body_error = _failure(primary)
    connection.rollback_error = RuntimeError(PRIVATE)
    with pytest.raises(RuntimeError) as error:
        await _call(boundary)
    assert error.value.args == (_ROLLBACK,) and error.value.__cause__ is None and error.value.__suppress_context__
    assert PRIVATE not in str(error.value) and connection.active is True
    assert boundary.settle_calls == 1 and "rollback_ack" not in connection.events
    _no_paid(boundary)


async def test_30_uncertain_begin_raw_rollback_failure_is_fixed_and_never_retries(boundary):
    connection = boundary.connection
    connection.begin_error, connection.rollback_error = TimeoutError(PRIVATE), RuntimeError(PRIVATE)
    with pytest.raises(RuntimeError) as error:
        await _call(boundary)
    assert error.value.args == (_ROLLBACK,) and error.value.__cause__ is None
    assert connection.events.count("begin_attempt") == connection.events.count("raw_rollback_attempt") == 1
    assert connection.active is True and boundary.body_calls == 0
    _no_paid(boundary)


@pytest.mark.parametrize("kind", ["missing-module", "missing-callback"])
async def test_30_settlement_is_resolved_before_begin_or_any_ordinary_body_sql(boundary, kind):
    if kind == "missing-module":
        boundary.importer.side_effect = [boundary.module, ImportError(PRIVATE)]
        code = "backup_process_restore_helper_unavailable"
    else:
        del boundary.module._settle_rollback
        code = "backup_process_restore_helper_interface_invalid"
    with pytest.raises(RuntimeError) as error:
        await _call(boundary)
    assert error.value.args == (code,) and error.value.__cause__ is None
    assert PRIVATE not in str(error.value) and "begin_attempt" not in boundary.connection.events
    assert boundary.body_calls == 0 and boundary.connection.active is False
    _no_paid(boundary)


async def test_30_direct_ordinary_phase_cannot_claim_an_existing_caller_transaction(boundary):
    connection = boundary.connection
    connection.active = True
    with pytest.raises(RuntimeError) as error:
        await boundary.backup._verify_collaboration_rollback_phase(connection, ROLES[0], SimpleNamespace(schema_revision="0030"))
    assert error.value.args == ("backup_process_restore_ordinary_requires_idle_connection",)
    assert connection.active is True and not connection.events
    boundary.importer.assert_not_called()
    _no_paid(boundary)


@pytest.mark.parametrize("revision", ["0028", "0029"])
async def test_legacy_normal_begin_rollback_and_paid_order_are_unchanged_without_new_imports(boundary, revision):
    boundary.revision = revision
    await _call(boundary)
    events = boundary.connection.events
    assert boundary.settle_calls == 0 and boundary.connection.active is False
    boundary.importer.assert_not_called()
    assert events.index("paid28") < events.index("rollback_ack") if revision == "0028" else events.index("rollback_ack") < events.index("paid29")
    boundary.paid.assert_not_called()


@pytest.mark.parametrize("revision", ["0028", "0029"])
@pytest.mark.parametrize("kind", ["error", "cancel"])
async def test_legacy_body_error_identity_and_direct_rollback_remain_unchanged(boundary, revision, kind):
    boundary.revision = revision
    failure = boundary.body_error = _failure(kind)
    with pytest.raises(type(failure)) as error:
        await _call(boundary)
    assert error.value is failure and boundary.settle_calls == 0
    assert boundary.connection.active is False and boundary.connection.events.count("rollback_ack") == 1
    boundary.importer.assert_not_called()
    _no_paid(boundary)
