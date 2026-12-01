"""Pure official backup routing/phase/preservation checks, never a DB rehearsal."""
import asyncio
from copy import deepcopy
import importlib.util
from pathlib import Path
import sys
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock
from uuid import uuid4

import asyncpg
import pytest


_SCRIPTS = Path(__file__).resolve().parents[1]/"scripts"
sys.path.insert(0, str(_SCRIPTS))
try:
    _SPEC = importlib.util.spec_from_file_location("backup_storage_routing_tests", _SCRIPTS/"backup_restore_check.py")
    backup = importlib.util.module_from_spec(_SPEC)
    _SPEC.loader.exec_module(backup)
finally:
    sys.path.remove(str(_SCRIPTS))

_REAL_SELECTOR = backup.select_storage_checker


class _Snapshot:
    def __init__(self, *, active=True, isolation="repeatable read", readonly="on", heads=("0029",)):
        self.active, self.isolation, self.readonly, self.heads = active, isolation, readonly, heads

    def is_in_transaction(self):
        return self.active

    async def fetchval(self, statement):
        return {"SHOW transaction_isolation": self.isolation, "SHOW transaction_read_only": self.readonly,
            "SELECT current_user": "synthetic_administrator"}[statement]

    async def fetch(self, statement):
        assert statement == "SELECT version_num FROM public.alembic_version ORDER BY version_num"
        return [{"version_num": head} for head in self.heads]


@pytest.fixture
def routed(monkeypatch):
    expected = {"schema_revision": "0029", "table_counts": {"synthetic_old": 1, "synthetic_new": 2},
        "table_fingerprints": {"synthetic_old": "a"*64, "synthetic_new": "b"*64},
        **{name+"_protections": {"constraints": [], "boundary": name}
            for name in ("storage", "payment", "financial", "collaboration", "realtime")}}
    checker = SimpleNamespace(schema_revision="0029", protected_tables=tuple(expected["table_counts"]),
        requires_readonly_snapshot=True, collect=AsyncMock(return_value=deepcopy(expected["storage_protections"])),
        validate=Mock(), verify_source=AsyncMock())
    selector = Mock(return_value=checker)
    monkeypatch.setattr(backup, "select_storage_checker", selector)
    functions = {}
    for name, result in (("counts", expected["table_counts"]), ("fingerprints", expected["table_fingerprints"]),
            *((name+"_protections", expected[name+"_protections"])
                for name in ("payment", "financial", "collaboration", "realtime"))):
        functions[name] = AsyncMock(return_value=deepcopy(result))
        monkeypatch.setattr(backup, name, functions[name])
    inbox, realtime = AsyncMock(), AsyncMock()
    monkeypatch.setattr(backup, "verify_collaboration_resource_meter", inbox)
    monkeypatch.setattr(backup, "verify_realtime_resource_meter", realtime)
    return SimpleNamespace(expected=expected, checker=checker, selector=selector, functions=functions,
        inbox=inbox, realtime=realtime, connection=_Snapshot(), roles=["synthetic_runtime"])


@pytest.mark.parametrize("settings", [{"active": False}, {"isolation": "read committed"}, {"readonly": "off"}])
async def test_official_selection_requires_readonly_stable_snapshot_before_dispatch(routed, settings):
    with pytest.raises(RuntimeError, match="^backup_storage_snapshot_required$"):
        await backup.storage_snapshot_checker(_Snapshot(**settings), manifest_revision="0029")
    routed.selector.assert_not_called()


@pytest.mark.parametrize("heads", [(), ("0028", "0029")])
async def test_official_selection_rejects_missing_or_multiple_heads(routed, heads):
    with pytest.raises(RuntimeError, match="^backup_storage_schema_revision_invalid$"):
        await backup.storage_snapshot_checker(_Snapshot(heads=heads), manifest_revision="0029")
    routed.selector.assert_not_called()


async def test_official_selection_binds_actual_head_to_manifest_without_relabeling(routed):
    await backup.storage_snapshot_checker(_Snapshot(heads=("0028",)), manifest_revision="0029")
    routed.selector.assert_called_once_with("0028", manifest_revision="0029")


@pytest.mark.parametrize("head", ["0028", "0030"])
async def test_actual_dispatch_rejects_mismatch_or_unknown_head_before_any_checker(routed, monkeypatch, head):
    monkeypatch.setattr(backup, "select_storage_checker", _REAL_SELECTOR)
    with pytest.raises(ValueError, match="^storage_schema_revision_(mismatch|unsupported)$"):
        await backup.storage_snapshot_checker(_Snapshot(heads=(head,)), manifest_revision="0029")
    routed.checker.collect.assert_not_called()


@pytest.mark.parametrize("missing", ["storage_protections", "realtime_protections"])
async def test_saved_protected_catalogue_cannot_be_omitted(routed, missing):
    routed.expected[missing] = None
    with pytest.raises(RuntimeError, match="^backup_(storage|realtime)_catalog_required$"):
        await backup.verify_snapshot_preservation(routed.connection, routed.roles, routed.expected)
    routed.checker.collect.assert_not_called()


@pytest.mark.parametrize("revision", [None, False, 29, "", "head", "0031", "0029\n"])
async def test_saved_revision_must_be_explicit_and_supported_before_any_checker_callback(routed, revision):
    routed.expected["schema_revision"] = revision
    with pytest.raises(RuntimeError, match="^backup_restore_revision_invalid$"):
        await backup.verify_snapshot_preservation(routed.connection, routed.roles, routed.expected)
    routed.selector.assert_not_called()
    routed.checker.collect.assert_not_called()
    routed.inbox.assert_not_called()


async def test_saved_catalogue_cannot_use_source_capture_none_revision_semantics(routed):
    with pytest.raises(RuntimeError, match="^backup_restore_revision_invalid$"):
        await backup.verify_storage_snapshot(routed.connection, routed.roles, routed.expected["table_counts"],
            saved=routed.expected["storage_protections"])
    routed.selector.assert_not_called()


@pytest.mark.parametrize("catalogue", [{}, False, [], 0, ""])
async def test_falsy_realtime_manifest_cannot_skip_the_fifth_catalogue_or_audit(routed, catalogue):
    routed.expected["realtime_protections"] = catalogue
    with pytest.raises(RuntimeError, match="^backup_realtime_catalog_required$"):
        await backup.verify_snapshot_preservation(routed.connection, routed.roles, routed.expected)
    routed.selector.assert_not_called()
    routed.checker.collect.assert_not_called()


@pytest.mark.parametrize("revision", ["0028", "0029"])
async def test_source_audit_keeps_original0028_signature_and_requires_nonempty0029(routed, revision):
    routed.checker.schema_revision = revision
    routed.checker.requires_readonly_snapshot = revision == "0029"
    await backup.verify_storage_snapshot(routed.connection, routed.roles, routed.expected["table_counts"])
    routed.inbox.assert_awaited_once_with(routed.connection)
    if revision == "0028":
        routed.checker.verify_source.assert_awaited_once_with(routed.connection)
    else:
        routed.checker.verify_source.assert_awaited_once_with(routed.connection, require_nonempty=True)
    routed.checker.collect.assert_awaited_once_with(routed.connection, routed.roles)
    routed.checker.validate.assert_called_once()


@pytest.mark.parametrize("table", ["synthetic_old", "synthetic_new"])
async def test_source_capture_requires_every_selected_protected_table_nonempty(routed, table):
    table_counts = {**routed.expected["table_counts"], table: 0}
    with pytest.raises(RuntimeError, match="^backup_storage_nonempty_evidence_required$"):
        await backup.verify_storage_snapshot(routed.connection, routed.roles, table_counts)
    routed.checker.collect.assert_not_called()
    routed.inbox.assert_not_called()


@pytest.mark.parametrize("stage", ["collect", "validate", "verify_source"])
async def test_selected_checker_failure_propagates_without_legacy_retry(routed, monkeypatch, stage):
    failure = ValueError("synthetic selected checker rejection")
    getattr(routed.checker, stage).side_effect = failure
    legacy = AsyncMock(side_effect=AssertionError("legacy_fallback_forbidden"))
    monkeypatch.setattr(backup, "storage_protections", legacy)
    monkeypatch.setattr(backup, "verify_storage_resource_meter", legacy)
    with pytest.raises(ValueError) as error:
        await backup.verify_storage_snapshot(routed.connection, routed.roles, routed.expected["table_counts"])
    assert error.value is failure
    legacy.assert_not_called()


async def test_preservation_checks_all_rows_all_five_catalogues_and_both_source_audits(routed):
    selected = await backup.verify_snapshot_preservation(routed.connection, routed.roles, routed.expected)
    assert selected is routed.checker
    routed.selector.assert_called_once_with("0029", manifest_revision="0029")
    for function in routed.functions.values():
        function.assert_awaited_once()
    routed.checker.collect.assert_awaited_once()
    routed.checker.verify_source.assert_awaited_once_with(routed.connection, require_nonempty=True)
    routed.inbox.assert_awaited_once()
    routed.realtime.assert_awaited_once()


@pytest.mark.parametrize("changed", ["counts", "fingerprints", "storage", "payment", "financial", "collaboration", "realtime"])
async def test_each_saved_row_or_catalogue_drift_fails_preservation(routed, changed):
    if changed == "storage":
        routed.checker.collect.return_value["boundary"] = "synthetic drift"
    else:
        key = changed if changed in {"counts", "fingerprints"} else changed+"_protections"
        routed.functions[key].return_value["synthetic_drift"] = True
    with pytest.raises(AssertionError):
        await backup.verify_snapshot_preservation(routed.connection, routed.roles, routed.expected)


@pytest.mark.parametrize("exact", [False, True])
async def test_only_restore_mode_normalizes_qualified_check_definitions(routed, exact):
    original = {"constraints": [{"contype": "c", "definition": "CHECK (((a >= 0 AND b >= 0) AND c >= 0))"}]}
    restored = {"constraints": [{"contype": "c", "definition": "CHECK (a >= 0 AND b >= 0 AND c >= 0)"}]}
    routed.expected["financial_protections"] = original
    routed.functions["financial_protections"].return_value = restored
    if exact:
        with pytest.raises(AssertionError):
            await backup.verify_snapshot_preservation(routed.connection, routed.roles, routed.expected, exact_catalogs=True)
    else:
        await backup.verify_snapshot_preservation(routed.connection, routed.roles, routed.expected)


class _ProbeConnection:
    def __init__(self):
        self.stack, self.events = [], []
        self.identifier, self.tenant = uuid4(), uuid4()

    def is_in_transaction(self):
        return bool(self.stack)

    def transaction(self, **options):
        connection, readonly = self, options.get("readonly", False)

        class Transaction:
            async def __aenter__(self):
                connection.stack.append(readonly)
                connection.events.append("readonly_enter" if readonly else "savepoint_enter")

            async def __aexit__(self, *_error):
                connection.stack.pop()
                connection.events.append("readonly_exit" if readonly else "savepoint_exit")

            async def start(self):
                connection.stack.append(False)
                connection.events.append("write_start")

            async def rollback(self):
                connection.stack.pop()
                connection.events.append("write_rollback")

        return Transaction()

    async def fetchval(self, statement):
        if statement == "SHOW transaction_isolation":
            return "repeatable read"
        if statement == "SHOW transaction_read_only":
            return "on" if self.stack[-1] else "off"
        assert statement == "SELECT to_regclass('public.media_resource_usage')"
        return "media_resource_usage"

    async def fetch(self, statement):
        assert statement == "SELECT version_num FROM public.alembic_version ORDER BY version_num"
        return [{"version_num": "0029"}]

    async def fetchrow(self, statement, *_values):
        if statement.startswith("SELECT * FROM public.inbox_purge_expired"):
            raise asyncpg.InsufficientPrivilegeError("synthetic runtime denial")
        assert statement.startswith(("SELECT * FROM inbox_notes", "SELECT * FROM inbox_note_revisions", "SELECT id FROM "))
        return {"id": self.identifier, "tenant_id": self.tenant}

    async def execute(self, _statement, *_values):
        assert self.is_in_transaction()


@pytest.mark.parametrize("revision", [False, "", "0031", "0029\n"])
async def test_explicit_invalid_rollback_revision_fails_before_transaction_or_probe(monkeypatch, revision):
    connection, phase = _ProbeConnection(), AsyncMock()
    monkeypatch.setattr(backup, "_verify_collaboration_rollback_phase", phase)
    with pytest.raises(RuntimeError, match="^backup_restore_revision_invalid$"):
        await backup.verify_collaboration_rollback_probes(connection, "synthetic_runtime", schema_revision=revision)
    assert connection.events == []
    phase.assert_not_called()


@pytest.mark.parametrize("revision", ["0028", "0029"])
async def test_old_phase_rolls_back_before0029_helper_and0028_keeps_original_helper(monkeypatch, revision):
    connection = _ProbeConnection()
    checker = SimpleNamespace(schema_revision=revision)
    monkeypatch.setattr(backup, "storage_snapshot_checker", AsyncMock(return_value=checker))
    rejected, storage_rejected = AsyncMock(), AsyncMock()
    monkeypatch.setattr(backup, "reject_financial_probe", rejected)
    monkeypatch.setattr(backup, "reject_storage_probe", storage_rejected)

    async def old_probe(*_arguments):
        assert connection.is_in_transaction()
        connection.events.append("old_purge")

    async def new_probe(*_arguments):
        assert not connection.is_in_transaction()
        connection.events.append("new_purge")

    old, new = AsyncMock(side_effect=old_probe), AsyncMock(side_effect=new_probe)
    monkeypatch.setattr(backup, "verify_storage_purge_rollback_probe", old)
    monkeypatch.setattr(backup, "verify_storage_purge_rollback_probe_0029", new)
    await backup.verify_collaboration_rollback_probes(connection, "synthetic_runtime", schema_revision=revision)
    assert rejected.await_count == 7  # Six immutable source probes and bad purge limit.
    assert storage_rejected.await_count == 2  # Both denied direct meter mutations.
    assert not connection.is_in_transaction()
    if revision == "0028":
        old.assert_awaited_once()
        new.assert_not_called()
        assert connection.events.index("old_purge") < connection.events.index("write_rollback")
    else:
        old.assert_not_called()
        new.assert_awaited_once()
        assert connection.events.index("write_rollback") < connection.events.index("new_purge")


@pytest.mark.parametrize("failure", [ValueError("synthetic immutable guard failure"), asyncio.CancelledError()])
async def test_ordinary_phase_failure_rolls_back_and_never_advances_to_purge(monkeypatch, failure):
    connection = _ProbeConnection()
    monkeypatch.setattr(backup, "storage_snapshot_checker", AsyncMock(return_value=SimpleNamespace(schema_revision="0029")))
    monkeypatch.setattr(backup, "reject_financial_probe", AsyncMock(side_effect=failure))
    new = AsyncMock()
    monkeypatch.setattr(backup, "verify_storage_purge_rollback_probe_0029", new)
    with pytest.raises(type(failure)) as error:
        await backup.verify_collaboration_rollback_probes(connection, "synthetic_runtime", schema_revision="0029")
    assert error.value is failure and not connection.is_in_transaction()
    assert connection.events[-1] == "write_rollback"
    new.assert_not_called()


async def test_storage_restore_denies_every_selected_table_for_all_four_actual_roles(monkeypatch):
    admin = _ProbeConnection()
    roles = [SimpleNamespace(fetchval=AsyncMock(return_value=name)) for name in
        ("synthetic_runtime", "synthetic_identity", "synthetic_fake", "synthetic_ingress")]
    tables = ("synthetic_old", "synthetic_media")

    async def preserved(connection, _roles, _expected):
        assert connection is admin and admin.stack == [True]
        return SimpleNamespace(protected_tables=tables)

    preservation = AsyncMock(side_effect=preserved)
    denied = AsyncMock()
    monkeypatch.setattr(backup, "verify_snapshot_preservation", preservation)
    monkeypatch.setattr(backup, "reject_storage_probe", denied)
    await backup.verify_storage_restore(admin, *roles, {})
    assert preservation.await_count == 2 and not admin.is_in_transaction()
    assert [(entry.args[0], entry.args[1], entry.kwargs) for entry in denied.await_args_list] == [
        (role, 'SELECT count(*) FROM "'+table+'"', {"state": "42501"}) for role in roles for table in tables]
