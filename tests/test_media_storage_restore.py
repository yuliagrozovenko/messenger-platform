"""Pure0029 restore-helper boundaries; no connection, environment or source rows."""
import asyncio
import importlib.util
from pathlib import Path
import sys
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock
from uuid import uuid4

import pytest


_SCRIPTS = Path(__file__).resolve().parents[1]/"scripts"
sys.path.insert(0, str(_SCRIPTS))
try:
    _SPEC = importlib.util.spec_from_file_location("media_storage_restore_tests", _SCRIPTS/"media_storage_0029_restore.py")
    restore = importlib.util.module_from_spec(_SPEC)
    _SPEC.loader.exec_module(restore)
finally:
    sys.path.remove(str(_SCRIPTS))


class _Snapshot:
    def __init__(self, *, active=True, isolation="repeatable read", readonly="on", heads=("0029",)):
        self.active, self.isolation, self.readonly, self.heads = active, isolation, readonly, heads
        self.statements = []

    def is_in_transaction(self):
        return self.active

    async def fetchval(self, statement):
        self.statements.append(statement)
        return {"SHOW transaction_isolation": self.isolation, "SHOW transaction_read_only": self.readonly}[statement]

    async def fetch(self, statement):
        self.statements.append(statement)
        assert statement == "SELECT version_num FROM public.alembic_version ORDER BY version_num"
        return [{"version_num": head} for head in self.heads]


@pytest.mark.parametrize("manifest", [None, False, 29, "0028", "0029\n", "head"])
async def test_manifest_is_exact_before_any_source_or_dispatch_io(monkeypatch, manifest):
    connection, reconstruct = _Snapshot(), AsyncMock()
    selector = Mock()
    monkeypatch.setattr(restore, "select_storage_checker", selector)
    with pytest.raises(restore.StorageRestore0029Error, match="^media_restore_schema_revision$"):
        await restore.verify_storage_snapshot_0029(connection, reconstruct, manifest_revision=manifest)
    assert connection.statements == []
    selector.assert_not_called()
    reconstruct.assert_not_called()


@pytest.mark.parametrize("settings", [{"active": False}, {"isolation": "read committed"}, {"readonly": "off"}])
async def test_snapshot_gate_precedes_source_reconstruction_and_selection(monkeypatch, settings):
    connection, reconstruct, selector = _Snapshot(**settings), AsyncMock(), Mock()
    monkeypatch.setattr(restore, "select_storage_checker", selector)
    with pytest.raises(restore.StorageRestore0029Error, match="^media_restore_snapshot_required$"):
        await restore.verify_storage_snapshot_0029(connection, reconstruct, manifest_revision="0029")
    reconstruct.assert_not_called()
    selector.assert_not_called()


@pytest.mark.parametrize("heads", [(), ("0028", "0029")])
async def test_missing_or_multiple_heads_fail_before_dispatch(monkeypatch, heads):
    connection, reconstruct, selector = _Snapshot(heads=heads), AsyncMock(), Mock()
    monkeypatch.setattr(restore, "select_storage_checker", selector)
    with pytest.raises(restore.StorageRestore0029Error, match="^media_restore_schema_revision$"):
        await restore.verify_storage_snapshot_0029(connection, reconstruct, manifest_revision="0029")
    reconstruct.assert_not_called()
    selector.assert_not_called()


async def test_valid_snapshot_uses_both_independent_audits_without_owning_transaction(monkeypatch):
    connection, reconstruct = _Snapshot(), AsyncMock()
    audit = AsyncMock(return_value={"schema_head": "0029", "objects_checked": 1})
    selector = Mock(return_value=SimpleNamespace(schema_revision="0029", verify_source=audit))
    monkeypatch.setattr(restore, "select_storage_checker", selector)
    result = await restore.verify_storage_snapshot_0029(connection, reconstruct, manifest_revision="0029", require_nonempty=True)
    selector.assert_called_once_with("0029", manifest_revision="0029")
    reconstruct.assert_awaited_once_with(connection)
    audit.assert_awaited_once_with(connection, require_nonempty=True)
    assert result == {"schema_head": "0029", "objects_checked": 1}
    assert connection.active


@pytest.mark.parametrize("role", [None, "", "runtime;RESET ROLE", "a"*64,
    "messenger_media_storage_owner", "messenger_media_maintenance", "messenger_inbox_maintenance"])
async def test_unsafe_or_privileged_role_is_rejected_before_transaction(role):
    connection = _Snapshot(active=False)
    with pytest.raises(restore.StorageRestore0029Error, match="^media_restore_runtime_role$"):
        await restore.verify_storage_purge_rollback_probe_0029(connection, role, {}, AsyncMock())
    assert connection.statements == []


async def test_write_probe_cannot_be_nested_in_the_old_write_transaction():
    with pytest.raises(restore.StorageRestore0029Error, match="^media_restore_probe_requires_idle_connection$"):
        await restore.verify_storage_purge_rollback_probe_0029(_Snapshot(), "messenger_runtime", {}, AsyncMock())


@pytest.mark.parametrize("failure", [RuntimeError("synthetic write failure"), asyncio.CancelledError()])
async def test_failure_or_cancellation_rolls_back_the_write_phase(monkeypatch, failure):
    events = []

    class Transaction:
        def __init__(self, connection, readonly):
            self.connection, self.readonly = connection, readonly

        async def __aenter__(self):
            events.append("readonly_enter")
            assert self.readonly
            self.connection.active = True

        async def __aexit__(self, *_details):
            events.append("readonly_exit")
            self.connection.active = False

        async def start(self):
            events.append("write_start")
            assert not self.readonly
            self.connection.active = True

        async def rollback(self):
            events.append("write_rollback")
            self.connection.active = False

    class Connection:
        active = False

        def is_in_transaction(self):
            return self.active

        def transaction(self, **options):
            return Transaction(self, options.get("readonly", False))

        async def execute(self, _statement, *_values):
            assert self.active
            raise failure

    audit = AsyncMock()
    monkeypatch.setattr(restore, "verify_storage_snapshot_0029", audit)
    monkeypatch.setattr(restore, "_media_dimensions", AsyncMock(return_value=(1, 2, 3, 4)))
    connection = Connection()
    with pytest.raises(type(failure)) as error:
        await restore.verify_storage_purge_rollback_probe_0029(connection, "messenger_runtime",
            {"tenant_id": uuid4()}, AsyncMock())
    assert error.value is failure
    assert events == ["readonly_enter", "readonly_exit", "write_start", "write_rollback"]
    assert not connection.active
    audit.assert_awaited_once()
