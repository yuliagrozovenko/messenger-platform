"""Pure0030 routing extension; real literal approval is never patched True.

Scripted controller answers establish orchestration only. PostgreSQL, paid purge,
full encrypted restore and operational recovery have separate actual gates.
"""
import asyncio
import importlib
import importlib.util
from pathlib import Path
import sys
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock
from uuid import uuid4

import pytest

from test_backup_storage_dispatch import (
    _ProbeConnection, _Snapshot, backup, routed as routed,
)


ROLES = ('messenger_runtime', 'messenger_identity', 'messenger_billing_fake', 'messenger_billing_ingress')
PRIVATE = 'synthetic_process_routing_private_detail'


def _load(path, name):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


@pytest.fixture
def process_modules():
    root = Path(__file__).resolve().parents[1]
    scripts = str(root / 'scripts')
    names = tuple('_process_routing_' + part + '_' + uuid4().hex for part in ('dispatch', 'catalogue', 'source'))
    sys.path.insert(0, scripts)
    try:
        dispatch = _load(root / 'scripts/storage_schema_dispatch.py', names[0])
        catalogue = _load(root / 'scripts/media_process_0030_check.py', names[1])
        source = _load(root / 'scripts/media_process_0030_source.py', names[2])
        assert catalogue.PINS_APPROVED is True, 'Independent root-approved0030 catalogue required'
        assert source.catalog.PINS_APPROVED is True, 'Independent root-approved0030 source catalogue required'
        yield SimpleNamespace(dispatch=dispatch, catalogue=catalogue, source=source)
    finally:
        sys.path.remove(scripts)
        for name in names:
            sys.modules.pop(name, None)


def test_real0030_dispatch_uses_distinct_catalogue_and_source_modules_with_genuine_pins(process_modules):
    selected = process_modules.dispatch.select_storage_checker('0030', manifest_revision='0030')
    catalogue = importlib.import_module('media_process_0030_check')
    source = importlib.import_module('media_process_0030_source')
    assert catalogue.PINS_APPROVED is True and source.catalog.PINS_APPROVED is True
    assert selected.schema_revision == '0030' and selected.requires_readonly_snapshot is True
    assert len(selected.protected_tables) == 19 and selected.protected_tables == catalogue.TABLES
    assert selected.collect is catalogue.storage_protections
    assert selected.validate is catalogue.validate_storage_protections
    assert selected.verify_source is source.verify_media_process_storage_resource_meter
    assert not hasattr(catalogue, 'verify_media_process_storage_resource_meter')


@pytest.mark.parametrize('actual,manifest', [('0030', '0028'), ('0030', '0029'),
    ('0028', '0030'), ('0029', '0030'), ('0030', '0031'), ('0031', '0030')])
def test_new_manifest_mismatch_or_unknown_revision_never_imports_any_checker(process_modules, monkeypatch, actual, manifest):
    importer = Mock(side_effect=AssertionError('unexpected_checker_import'))
    monkeypatch.setattr(process_modules.dispatch, 'import_module', importer)
    with pytest.raises(process_modules.dispatch.StorageSchemaDispatchError):
        process_modules.dispatch.select_storage_checker(actual, manifest_revision=manifest)
    importer.assert_not_called()


@pytest.mark.parametrize('approved', [False, None, 1, 'true'])
def test_0030_unapproved_or_nonbool_flag_rejects_before_auditor_or_older_import(process_modules, monkeypatch, approved):
    monkeypatch.setattr(process_modules.catalogue, 'PINS_APPROVED', approved)
    importer = Mock(return_value=process_modules.catalogue)
    monkeypatch.setattr(process_modules.dispatch, 'import_module', importer)
    with pytest.raises(process_modules.dispatch.StorageSchemaDispatchError) as error:
        process_modules.dispatch.select_storage_checker('0030')
    assert error.value.args == ('media_process_catalog_pins_not_approved',)
    importer.assert_called_once_with('media_process_0030_check')


@pytest.mark.parametrize('stage', ['catalogue', 'source'])
def test_0030_missing_module_has_fixed_failure_and_no_older_retry(process_modules, monkeypatch, stage):
    failure = ImportError(PRIVATE)
    importer = Mock(side_effect=[failure] if stage == 'catalogue' else [process_modules.catalogue, failure])
    monkeypatch.setattr(process_modules.dispatch, 'import_module', importer)
    with pytest.raises(process_modules.dispatch.StorageSchemaDispatchError) as error:
        process_modules.dispatch.select_storage_checker('0030')
    assert error.value.args == ('storage_schema_checker_unavailable',)
    assert error.value.__cause__ is None and error.value.__suppress_context__
    assert [call.args[0] for call in importer.call_args_list] == (
        ['media_process_0030_check'] if stage == 'catalogue' else
        ['media_process_0030_check', 'media_process_0030_source'])


@pytest.mark.parametrize('defect', ['tables', 'validator', 'missing-source', 'invalid-source'])
def test_0030_complete_catalogue_and_separate_source_interfaces_are_mandatory(process_modules, monkeypatch, defect):
    if defect == 'tables':
        monkeypatch.setattr(process_modules.catalogue, 'TABLES', process_modules.catalogue.TABLES[:-1])
    elif defect == 'validator':
        monkeypatch.setattr(process_modules.catalogue, 'validate_storage_protections', None)
    elif defect == 'missing-source':
        monkeypatch.delattr(process_modules.source, 'verify_media_process_storage_resource_meter')
    else:
        monkeypatch.setattr(process_modules.source, 'verify_media_process_storage_resource_meter', False)
    importer = Mock(side_effect=[process_modules.catalogue, process_modules.source])
    monkeypatch.setattr(process_modules.dispatch, 'import_module', importer)
    with pytest.raises(process_modules.dispatch.StorageSchemaDispatchError) as error:
        process_modules.dispatch.select_storage_checker('0030')
    assert error.value.args == ('storage_schema_checker_interface_invalid',)
    assert importer.call_count == 2


def _route0030(routed, process_modules):
    routed.checker.schema_revision = '0030'
    routed.checker.requires_readonly_snapshot = True
    routed.checker.protected_tables = process_modules.catalogue.TABLES
    routed.connection = _Snapshot(heads=('0030',))
    routed.expected['schema_revision'] = '0030'
    routed.roles = list(ROLES)
    routed.expected['table_counts'] = {table: 1 for table in process_modules.catalogue.TABLES}
    routed.expected['table_fingerprints'] = {table: 'a' * 64 for table in process_modules.catalogue.TABLES}
    routed.functions['counts'].return_value = dict(routed.expected['table_counts'])
    routed.functions['fingerprints'].return_value = dict(routed.expected['table_fingerprints'])


async def test_0030_controller_retains_raw_catalogue_and_calls_frozen_helper_with_both_nonempty_gates(
        routed, process_modules, monkeypatch):
    _route0030(routed, process_modules)
    helper = AsyncMock()
    importer = Mock(return_value=SimpleNamespace(verify_storage_snapshot_0030=helper))
    monkeypatch.setattr(backup, 'import_module', importer)
    checker, raw = await backup.verify_storage_snapshot(routed.connection, routed.roles,
        routed.expected['table_counts'], manifest_revision='0030', saved=routed.expected['storage_protections'])
    assert checker is routed.checker and raw == routed.expected['storage_protections']
    importer.assert_called_once_with('media_process_0030_restore')
    helper.assert_awaited_once_with(routed.connection, routed.inbox, manifest_revision='0030',
        administrator='synthetic_administrator', restricted_roles=routed.roles,
        normalize_check=backup.canonical_check_definition, require_nonempty=True, require_ownership_nonempty=True)
    routed.inbox.assert_not_awaited()
    routed.checker.verify_source.assert_not_awaited()
    routed.checker.collect.assert_awaited_once()
    routed.checker.validate.assert_called_once()


@pytest.mark.parametrize('index', range(19))
async def test_0030_every_one_of19_protected_tables_must_be_nonempty_before_capture_or_helper(
        routed, process_modules, monkeypatch, index):
    _route0030(routed, process_modules)
    counts = dict(routed.expected['table_counts'])
    counts[process_modules.catalogue.TABLES[index]] = 0
    importer = Mock()
    monkeypatch.setattr(backup, 'import_module', importer)
    with pytest.raises(RuntimeError, match='^backup_storage_nonempty_evidence_required$'):
        await backup.verify_storage_snapshot(routed.connection, routed.roles, counts)
    routed.checker.collect.assert_not_called()
    importer.assert_not_called()


@pytest.mark.parametrize('failure', [ValueError(PRIVATE), TimeoutError(PRIVATE), asyncio.CancelledError(PRIVATE)])
async def test_0030_helper_failure_or_original_timeout_cancel_never_runs_legacy_source(
        routed, process_modules, monkeypatch, failure):
    _route0030(routed, process_modules)
    helper = AsyncMock(side_effect=failure)
    monkeypatch.setattr(backup, 'import_module', Mock(return_value=SimpleNamespace(verify_storage_snapshot_0030=helper)))
    with pytest.raises(type(failure)) as error:
        await backup.verify_storage_snapshot(routed.connection, routed.roles, routed.expected['table_counts'])
    assert error.value is failure
    helper.assert_awaited_once()
    routed.inbox.assert_not_awaited()
    routed.checker.verify_source.assert_not_awaited()


async def test_0030_preservation_still_checks_all_five_catalogues_and_every_saved_count_and_hash(
        routed, process_modules, monkeypatch):
    _route0030(routed, process_modules)
    helper = AsyncMock()
    monkeypatch.setattr(backup, 'import_module', Mock(return_value=SimpleNamespace(verify_storage_snapshot_0030=helper)))
    assert await backup.verify_snapshot_preservation(routed.connection, routed.roles, routed.expected) is routed.checker
    routed.selector.assert_called_once_with('0030', manifest_revision='0030')
    for callback in routed.functions.values():
        callback.assert_awaited_once()
    routed.functions['fingerprints'].assert_awaited_once_with(routed.connection, routed.expected['table_counts'])
    helper.assert_awaited_once()
    routed.realtime.assert_awaited_once()


class _ProcessProbeConnection(_ProbeConnection):
    async def fetchval(self, statement):
        if statement == 'SELECT current_user':
            return 'synthetic_administrator'
        return await super().fetchval(statement)


def _probe_seams(monkeypatch):
    connection = _ProcessProbeConnection()
    monkeypatch.setattr(backup, 'storage_snapshot_checker', AsyncMock(return_value=SimpleNamespace(schema_revision='0030')))
    denied = AsyncMock()
    monkeypatch.setattr(backup, 'reject_financial_probe', denied)
    monkeypatch.setattr(backup, 'reject_storage_probe', AsyncMock())
    old28, old29 = AsyncMock(), AsyncMock()
    monkeypatch.setattr(backup, 'verify_storage_purge_rollback_probe', old28)
    monkeypatch.setattr(backup, 'verify_storage_purge_rollback_probe_0029', old29)

    async def process_probe(*args, **kwargs):
        assert not connection.is_in_transaction()
        connection.events.append('process_purge')

    process = AsyncMock(side_effect=process_probe)
    scripts = str(Path(__file__).resolve().parents[1] / 'scripts')
    sys.path.insert(0, scripts)
    try:
        settle = importlib.import_module('media_process_0030_restore_probe')._settle_rollback
    finally:
        sys.path.remove(scripts)
    importer = Mock(return_value=SimpleNamespace(
        verify_storage_purge_rollback_probe_0030=process, _settle_rollback=settle))
    monkeypatch.setattr(backup, 'import_module', importer)
    return connection, process, old28, old29, denied, importer


async def test_0030_all_ordinary_probes_rollback_before_new_paid_probe_and_neither_old_purge_is_called(monkeypatch):
    connection, process, old28, old29, denied, importer = _probe_seams(monkeypatch)
    await backup.verify_collaboration_rollback_probes(connection, ROLES[0], schema_revision='0030', restricted_roles=ROLES)
    assert denied.await_count == 7 and not connection.is_in_transaction()
    assert connection.events.index('write_rollback') < connection.events.index('process_purge')
    old28.assert_not_called()
    old29.assert_not_called()
    assert [call.args[0] for call in importer.call_args_list] == ['media_process_0030_restore_probe'] * 2
    process.assert_awaited_once()
    call = process.await_args
    assert call.args[0] is connection and call.args[1] == ROLES[0]
    assert call.args[3] is backup.verify_collaboration_resource_meter
    assert call.kwargs == dict(manifest_revision='0030', administrator='synthetic_administrator',
        restricted_roles=ROLES, normalize_check=backup.canonical_check_definition)


@pytest.mark.parametrize('failure', [ValueError(PRIVATE), asyncio.CancelledError(PRIVATE)])
async def test_0030_ordinary_phase_failure_rolls_back_and_never_calls_any_paid_probe(monkeypatch, failure):
    connection, process, old28, old29, _, _ = _probe_seams(monkeypatch)
    monkeypatch.setattr(backup, 'reject_financial_probe', AsyncMock(side_effect=failure))
    original = isinstance(failure, (TimeoutError, asyncio.CancelledError))
    with pytest.raises(type(failure) if original else RuntimeError) as error:
        await backup.verify_collaboration_rollback_probes(connection, ROLES[0], schema_revision='0030', restricted_roles=ROLES)
    if original:
        assert error.value is failure
    else:
        assert error.value.args == ('backup_process_restore_ordinary_phase_invalid',)
        assert error.value.__cause__ is None and PRIVATE not in str(error.value)
    assert not connection.is_in_transaction()
    assert connection.events[-1] == 'write_rollback'
    for callback in (process, old28, old29):
        callback.assert_not_called()


async def test_0030_paid_probe_cannot_infer_missing_saved_revision_from_live_head(monkeypatch):
    connection, process, old28, old29, denied, importer = _probe_seams(monkeypatch)
    with pytest.raises(RuntimeError, match='^backup_restore_revision_invalid$'):
        await backup.verify_collaboration_rollback_probes(connection, ROLES[0], restricted_roles=ROLES)
    assert 'write_start' not in connection.events
    for callback in (process, old28, old29, denied, importer):
        callback.assert_not_called()


@pytest.mark.parametrize('roles', [None, ROLES[:3], (*ROLES[:3], ROLES[0]), (*ROLES[:3], 'unsafe role')])
async def test_0030_explicit_four_roles_required_before_ordinary_write_phase(monkeypatch, roles):
    connection, process, old28, old29, denied, importer = _probe_seams(monkeypatch)
    with pytest.raises(RuntimeError, match='^backup_process_restore_roles_invalid$'):
        await backup.verify_collaboration_rollback_probes(connection, ROLES[0], schema_revision='0030', restricted_roles=roles)
    assert 'write_start' not in connection.events
    for callback in (process, old28, old29, denied, importer):
        callback.assert_not_called()


@pytest.mark.parametrize('kind', ['missing', 'interface'])
async def test_0030_missing_or_invalid_helper_never_enters_ordinary_write_phase(monkeypatch, kind):
    connection, process, _, _, denied, importer = _probe_seams(monkeypatch)
    if kind == 'missing':
        importer.side_effect = ImportError(PRIVATE)
        code = 'backup_process_restore_helper_unavailable'
    else:
        importer.return_value = SimpleNamespace(verify_storage_purge_rollback_probe_0030=None)
        code = 'backup_process_restore_helper_interface_invalid'
    with pytest.raises(RuntimeError) as error:
        await backup.verify_collaboration_rollback_probes(connection, ROLES[0], schema_revision='0030', restricted_roles=ROLES)
    assert error.value.args == (code,) and error.value.__cause__ is None
    assert PRIVATE not in str(error.value) and 'write_start' not in connection.events
    denied.assert_not_called()
    process.assert_not_called()
