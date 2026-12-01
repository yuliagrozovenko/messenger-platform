"""Root-run qualification of the explicit0030 read-only restore helper.

Pure cases prove orchestration and failure channels, not PostgreSQL predicates.
The actual case owns one marked clone and one independent raw connection; it
reuses paid Inbox/AEAD and genuinely elapsed dead/held historical source evidence.
It checks catalogue/source preservation and transaction continuity, without
claiming encrypted restoration, paid purge rollback or operational readiness.
Independent catalogue approval is required and is never patched True.
"""
from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
from copy import deepcopy
import importlib.util
from pathlib import Path
import re
import sys
from types import SimpleNamespace
from uuid import uuid4

import asyncpg
import pytest

from test_media_process_metadata import _settle_check, _snapshot
from test_media_process_source import _positive_historical_source, backup
from test_media_process_storage import (
    process_scratch as process_scratch, quarantine_scratch as quarantine_scratch,
)


ROOT = Path(__file__).resolve().parents[1]
ROLES = ('messenger_runtime', 'messenger_identity', 'messenger_billing_fake', 'messenger_billing_ingress')
PRIVATE = 'synthetic_restore_private_detail_must_not_escape'
_ADMIN = 'synthetic_restore_admin'
_CATALOGUE = {'schema_head': '0030', 'tables': 19, 'functions': 59, 'triggers': 65,
    'policies': 34, 'constraints': 279, 'indexes': 41, 'columns': 217,
    'maintenance_login': False, 'supervisor_login': False}
_SOURCE = {'schema_head': '0030', 'objects_checked': 2, 'canonical_policy': 1,
    'process_owners_checked': 2, 'receive_bindings_checked': 1, 'recovery_domains_checked': 1}


def _load(path, name):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


@pytest.fixture
def modules():
    # All seams are confined to unique modules. Shared literal approval is read
    # unchanged, and the actual case uses these real collector/auditor functions.
    suffix = uuid4().hex
    names = tuple('_media_process_restore_' + part + '_' + suffix for part in ('helper', 'catalogue', 'source'))
    scripts = str(ROOT / 'scripts')
    sys.path.insert(0, scripts)
    try:
        helper = _load(ROOT / 'scripts/media_process_0030_restore.py', names[0])
        catalogue = _load(ROOT / 'scripts/media_process_0030_check.py', names[1])
        source = _load(ROOT / 'scripts/media_process_0030_source.py', names[2])
        helper.catalogue, helper.source = catalogue, source
        yield SimpleNamespace(helper=helper, catalogue=catalogue, source=source)
    finally:
        sys.path.remove(scripts)
        for name in names:
            sys.modules.pop(name, None)


@pytest.fixture
def approved_catalogue(modules):
    assert modules.catalogue.PINS_APPROVED is True, 'Root-approved independent0030 catalogue required'
    assert modules.source.catalog.PINS_APPROVED is True, 'Root-approved independent0030 source catalogue required'


class _Connection:
    """Only snapshot protocol answers, never a source-integrity SQL oracle."""

    def __init__(self, *, active=True, isolation='repeatable read', readonly='on', heads=None):
        self.active, self.isolation, self.readonly = active, isolation, readonly
        self.heads = [{'version_num': '0030'}] if heads is None else heads
        self.identity = [{'backend_pid': 181, 'administrator': _ADMIN, 'virtual_transaction': '11/100'}]
        self.calls, self.failure = [], None

    def is_in_transaction(self):
        self.calls.append('active')
        return self.active

    async def fetchval(self, statement):
        self.calls.append(statement)
        if self.failure is not None:
            raise self.failure
        assert statement in {'SHOW transaction_isolation', 'SHOW transaction_read_only'}, 'unexpected_restore_query'
        return self.isolation if statement == 'SHOW transaction_isolation' else self.readonly

    async def fetch(self, statement):
        self.calls.append(statement)
        if statement == 'SELECT version_num FROM public.alembic_version ORDER BY version_num':
            return self.heads
        assert 'FROM pg_catalog.pg_locks' in statement and "l.locktype='virtualxid'" in statement
        return self.identity


@pytest.fixture
def pipeline(modules, approved_catalogue, monkeypatch):
    state = SimpleNamespace(events=[], failures={}, catalogue=deepcopy(_CATALOGUE), source=deepcopy(_SOURCE),
        raw=object(), inbox_result=None, inbox_action=None, source_action=None)

    def enter(name):
        state.events.append(name)
        if name in state.failures:
            raise state.failures[name]

    async def collect(connection, roles):
        enter('collect')
        assert type(roles) is tuple and roles == ROLES
        return state.raw

    def validate(captured, administrator, roles, *, normalize_check, maintenance_login):
        enter('validate')
        assert captured is state.raw and administrator == _ADMIN and roles == ROLES
        assert normalize_check is backup.canonical_check_definition
        assert type(maintenance_login) is bool
        return deepcopy(state.catalogue)

    async def inbox(connection):
        enter('inbox')
        if state.inbox_action is not None:
            await state.inbox_action(connection)
        return state.inbox_result

    async def source(connection, *, require_nonempty):
        enter('source')
        state.source_flag = require_nonempty
        if state.source_action is not None:
            await state.source_action(connection)
        return deepcopy(state.source)

    def forbidden(*args, **kwargs):
        raise AssertionError('old_public_storage_wrapper_was_called')

    monkeypatch.setattr(modules.catalogue, 'storage_protections', collect)
    monkeypatch.setattr(modules.catalogue, 'validate_storage_protections', validate)
    monkeypatch.setattr(modules.source, 'verify_media_process_storage_resource_meter', source)
    # A switch to a public0029 wrapper must fail, even if its head guard would
    # otherwise be accidentally hidden by an orchestration seam.
    for name in ('_require_source_snapshot', 'verify_media_storage_resource_meter',
            'verify_inbox_storage_bindings_0029'):
        monkeypatch.setattr(modules.source.legacy, name, forbidden)
    state.inbox = inbox
    return state


def _options():
    return dict(manifest_revision='0030', administrator=_ADMIN, restricted_roles=ROLES,
        normalize_check=backup.canonical_check_definition, require_nonempty=True, require_ownership_nonempty=True)


async def _call(modules, pipeline, connection, **changes):
    return await modules.helper.verify_storage_snapshot_0030(connection, pipeline.inbox, **(_options() | changes))


async def _reject(modules, pipeline, connection, code, **changes):
    with pytest.raises(modules.helper.StorageRestore0030Error) as error:
        await _call(modules, pipeline, connection, **changes)
    assert type(error.value) is modules.helper.StorageRestore0030Error and error.value.args == (code,)
    assert PRIVATE not in str(error.value) and error.value.__cause__ is None
    return error.value


@pytest.mark.parametrize('isolation', ['repeatable read', 'serializable'])
@pytest.mark.parametrize('maintenance_login', [False, True])
async def test_pure_direct_pipeline_qualifies_one_snapshot_and_returns_counts_only(
        modules, pipeline, isolation, maintenance_login):
    pipeline.catalogue['maintenance_login'] = maintenance_login
    connection = _Connection(isolation=isolation)
    result = await _call(modules, pipeline, connection, maintenance_login=maintenance_login)
    assert pipeline.events == ['collect', 'validate', 'inbox', 'source']
    assert pipeline.source_flag is True
    assert result == {**_SOURCE, **{'catalog_' + name + '_checked': _CATALOGUE[name]
        for name in ('tables', 'functions', 'triggers', 'policies', 'constraints', 'indexes', 'columns')}}
    assert all(type(value) in {int, str} for value in result.values())
    assert connection.calls.count('active') == 3
    assert sum('FROM pg_catalog.pg_locks' in query for query in connection.calls) == 3


async def test_pure_unapproved_catalogue_rejects_before_sql_or_callbacks(modules, pipeline, monkeypatch):
    monkeypatch.setattr(modules.catalogue, 'PINS_APPROVED', False)
    connection = _Connection()
    await _reject(modules, pipeline, connection, 'media_process_catalog_pins_not_approved')
    assert not connection.calls and not pipeline.events


@pytest.mark.parametrize('revision', [None, 30, True, '0029', '0031', '0030 '])
async def test_pure_only_exact_explicit_manifest0030_has_any_sql(modules, pipeline, revision):
    connection = _Connection()
    await _reject(modules, pipeline, connection, 'media_process_restore_schema_revision', manifest_revision=revision)
    assert not connection.calls and not pipeline.events


@pytest.mark.parametrize('flag', ['require_nonempty', 'require_ownership_nonempty'])
async def test_pure_both_nonempty_flags_must_be_explicit(modules, pipeline, flag):
    options = _options()
    del options[flag]
    connection = _Connection()
    with pytest.raises(TypeError):
        await modules.helper.verify_storage_snapshot_0030(connection, pipeline.inbox, **options)
    assert not connection.calls and not pipeline.events


@pytest.mark.parametrize('flag', ['require_nonempty', 'require_ownership_nonempty', 'maintenance_login'])
@pytest.mark.parametrize('value', [None, 1, 'true'])
async def test_pure_bool_options_reject_truthy_coercion_before_sql(modules, pipeline, flag, value):
    connection = _Connection()
    await _reject(modules, pipeline, connection, 'media_process_restore_arguments_invalid', **{flag: value})
    assert not connection.calls and not pipeline.events


@pytest.mark.parametrize('change', [
    {'restricted_roles': ROLES[:3]}, {'restricted_roles': ('messenger_identity', *ROLES[1:])},
    {'restricted_roles': ('messenger_runtime', 'messenger_media_supervisor', *ROLES[2:])},
    {'restricted_roles': (*ROLES[:3], 'unsafe role')}, {'administrator': ROLES[0]},
    {'administrator': 'messenger_media_storage_owner'}, {'administrator': ''},
    {'administrator': 'a' * 64}, {'normalize_check': None},
])
async def test_pure_invalid_roles_and_normalizer_are_rejected_without_sql(modules, pipeline, change):
    connection = _Connection()
    await _reject(modules, pipeline, connection, 'media_process_restore_arguments_invalid', **change)
    assert not connection.calls and not pipeline.events


@pytest.mark.parametrize('settings,code', [
    ({'active': False}, 'media_process_restore_snapshot_required'),
    ({'active': 1}, 'media_process_restore_snapshot_required'),
    ({'isolation': 'read committed'}, 'media_process_restore_snapshot_required'),
    ({'readonly': 'off'}, 'media_process_restore_snapshot_required'),
    ({'heads': []}, 'media_process_restore_schema_revision'),
    ({'heads': [{'version_num': '0029'}]}, 'media_process_restore_schema_revision'),
    ({'heads': [{'version_num': '0030'}, {'version_num': '0030'}]}, 'media_process_restore_schema_revision'),
])
async def test_pure_snapshot_and_single_head_gate_precedes_all_catalogue_reads(modules, pipeline, settings, code):
    await _reject(modules, pipeline, _Connection(**settings), code)
    assert not pipeline.events


@pytest.mark.parametrize('defect', ['absent', 'duplicate', 'bool-pid', 'zero-pid', 'null-vxid', 'invalid-vxid', 'admin'])
async def test_pure_snapshot_identity_is_typed_single_and_owned_by_expected_administrator(modules, pipeline, defect):
    connection = _Connection()
    if defect == 'absent':
        connection.identity = []
    elif defect == 'duplicate':
        connection.identity *= 2
    else:
        field, value = {'bool-pid': ('backend_pid', True), 'zero-pid': ('backend_pid', 0),
            'null-vxid': ('virtual_transaction', None), 'invalid-vxid': ('virtual_transaction', PRIVATE),
            'admin': ('administrator', PRIVATE)}[defect]
        connection.identity[0][field] = value
    await _reject(modules, pipeline, connection, 'media_process_restore_snapshot_identity')
    assert not pipeline.events


@pytest.mark.parametrize('stage', ['inbox', 'source'])
@pytest.mark.parametrize('field,value', [('virtual_transaction', '11/101'), ('backend_pid', 182)])
async def test_pure_reopened_transaction_or_replaced_backend_cannot_mix_qualified_snapshots(
        modules, pipeline, stage, field, value):
    async def change(connection):
        connection.identity[0][field] = value

    setattr(pipeline, stage + '_action', change)
    await _reject(modules, pipeline, _Connection(), 'media_process_restore_snapshot_changed')
    assert pipeline.events == ['collect', 'validate', 'inbox'] + (['source'] if stage == 'source' else [])


@pytest.mark.parametrize('stage,kind,code', [
    ('collect', 'catalogue', 'media_process_restore_catalogue_invalid'),
    ('validate', 'catalogue', 'media_process_restore_catalogue_invalid'),
    ('inbox', 'private', 'media_process_restore_inbox_source_invalid'),
    ('source', 'source', 'media_process_restore_source_invalid'),
    ('collect', 'private', 'media_process_restore_unavailable'),
    ('source', 'private', 'media_process_restore_unavailable'),
])
async def test_pure_catalogue_inbox_source_and_unexpected_errors_have_fixed_private_channels(
        modules, pipeline, stage, kind, code):
    error_type = {'catalogue': modules.catalogue.StorageValidationError,
        'source': modules.source.SourceValidationError, 'private': RuntimeError}[kind]
    pipeline.failures[stage] = error_type(PRIVATE)
    error = await _reject(modules, pipeline, _Connection(), code)
    assert error.__suppress_context__ and pipeline.events.count(stage) == 1
    assert pipeline.events[-1] == stage


@pytest.mark.parametrize('stage', ['snapshot', 'collect', 'validate', 'inbox', 'source'])
@pytest.mark.parametrize('kind', ['timeout', 'cancel'])
async def test_pure_original_timeout_and_cancellation_are_preserved_without_retry(modules, pipeline, stage, kind):
    failure = TimeoutError(PRIVATE) if kind == 'timeout' else asyncio.CancelledError(PRIVATE)
    connection = _Connection()
    if stage == 'snapshot':
        connection.failure = failure
    else:
        pipeline.failures[stage] = failure
    with pytest.raises(type(failure)) as error:
        await _call(modules, pipeline, connection)
    assert error.value is failure
    assert pipeline.events.count(stage) == (0 if stage == 'snapshot' else 1)
    assert not pipeline.events if stage == 'snapshot' else pipeline.events[-1] == stage


async def test_pure_outer_deadline_cancels_blocked_inbox_once_without_starting_a_fresh_budget(modules, pipeline):
    entered, cancelled = asyncio.Event(), asyncio.Event()

    async def block(connection):
        entered.set()
        try:
            await asyncio.Event().wait()
        finally:
            cancelled.set()

    pipeline.inbox_action = block
    deadline = asyncio.timeout(0.05)
    with pytest.raises(TimeoutError):
        async with deadline:
            await _call(modules, pipeline, _Connection())
    assert deadline.expired() and entered.is_set() and cancelled.is_set()
    assert pipeline.events == ['collect', 'validate', 'inbox']


@pytest.mark.parametrize('defect,code', [
    ('source-bool', 'media_process_restore_source_result'),
    ('source-negative', 'media_process_restore_source_result'),
    ('source-extra', 'media_process_restore_source_result'),
    ('source-policy', 'media_process_restore_source_result'),
    ('empty-media', 'media_process_restore_nonempty_required'),
    ('empty-owners', 'media_process_restore_ownership_nonempty_required'),
    ('empty-bindings', 'media_process_restore_ownership_nonempty_required'),
    ('catalogue-bool', 'media_process_restore_catalogue_result'),
    ('catalogue-login', 'media_process_restore_catalogue_result'),
    ('catalogue-extra', 'media_process_restore_catalogue_result'),
    ('inbox-value', 'media_process_restore_inbox_source_result'),
])
async def test_pure_result_shapes_and_independent_nonempty_gates_are_fail_closed(modules, pipeline, defect, code):
    if defect == 'source-bool':
        pipeline.source['objects_checked'] = True
    elif defect == 'source-negative':
        pipeline.source['objects_checked'] = -1
    elif defect == 'source-extra':
        pipeline.source['private'] = PRIVATE
    elif defect == 'source-policy':
        pipeline.source['canonical_policy'] = 2
    elif defect in {'empty-media', 'empty-owners', 'empty-bindings'}:
        field = {'empty-media': 'objects_checked', 'empty-owners': 'process_owners_checked',
            'empty-bindings': 'receive_bindings_checked'}[defect]
        pipeline.source[field] = 0
    elif defect == 'catalogue-bool':
        pipeline.catalogue['tables'] = True
    elif defect == 'catalogue-login':
        pipeline.catalogue['supervisor_login'] = True
    elif defect == 'catalogue-extra':
        pipeline.catalogue['private'] = PRIVATE
    else:
        pipeline.inbox_result = PRIVATE
    await _reject(modules, pipeline, _Connection(), code)
    if defect.startswith('catalogue'):
        assert pipeline.events == ['collect', 'validate']
    elif defect == 'inbox-value':
        assert pipeline.events == ['collect', 'validate', 'inbox']


@pytest.mark.parametrize('media,ownership', [(False, True), (True, False), (False, False)])
async def test_pure_explicit_source_only_nonempty_choices_remain_independent(modules, pipeline, media, ownership):
    if media is False:
        pipeline.source['objects_checked'] = 0
    if ownership is False:
        pipeline.source['process_owners_checked'] = 0
        pipeline.source['receive_bindings_checked'] = 0
    result = await _call(modules, pipeline, _Connection(), require_nonempty=media, require_ownership_nonempty=ownership)
    assert result['objects_checked'] == (2 if media else 0)
    assert result['receive_bindings_checked'] == (1 if ownership else 0)
    assert pipeline.source_flag is media


async def _finish_owned_driver(driver):
    try:
        if driver.is_in_transaction():
            await driver.execute('ROLLBACK')
    finally:
        await driver.close(timeout=5)


@asynccontextmanager
async def _owned_driver(fixture):
    url = fixture.admin.url
    if (url.drivername != 'postgresql+asyncpg' or url.host != '127.0.0.1' or url.port != 55432 or url.query
            or url.database != fixture.database or not re.fullmatch(r'mp_media_quarantine_[a-f0-9]{32}', fixture.database)
            or not re.fullmatch(r'synthetic-media-[a-f0-9]{32}', fixture.marker)
            or type(url.username) is not str or not re.fullmatch(r'[a-z_][a-z0-9_]{0,62}', url.username)):
        raise AssertionError('media_process_restore_owned_target_invalid')
    driver = await asyncpg.connect(host='127.0.0.1', port=55432, database=fixture.database,
        user=url.username, password=url.password, timeout=5, command_timeout=5, server_settings={
            'default_transaction_read_only': 'on', 'statement_timeout': '5000ms', 'lock_timeout': '1000ms'})
    try:
        row = await driver.fetchrow("SELECT current_database(),shobj_description(oid,'pg_database'),current_user "
            'FROM pg_database WHERE datname=current_database()')
        assert tuple(row) == (fixture.database, fixture.marker, url.username), 'media_process_restore_owned_marker_invalid'
        yield driver
    finally:
        # Settle cleanup before the inherited fixture can remove its own clone.
        cleanup = asyncio.create_task(_finish_owned_driver(driver), name='owned-media-process-restore-close')
        await _settle_check(cleanup)


async def _actual_restore_reads(modules, fixture, before):
    options = _options() | {'administrator': fixture.admin.url.username}
    callback_calls = []
    async with _owned_driver(fixture) as driver:
        async def nested_inbox(connection):
            # Genuine savepoints are permitted; the full canonical/count audit
            # itself also uses a nested transaction while walking its cursor.
            async with connection.transaction():
                await backup.verify_collaboration_resource_meter(connection)
            callback_calls.append('nested')

        async with driver.transaction(isolation='repeatable_read', readonly=True):
            result = await modules.helper.verify_storage_snapshot_0030(driver, nested_inbox, **options)
            assert result == {**_SOURCE, **{'catalog_' + name + '_checked': _CATALOGUE[name]
                for name in ('tables', 'functions', 'triggers', 'policies', 'constraints', 'indexes', 'columns')}}
            assert await driver.fetchval('SHOW transaction_read_only') == 'on'
        assert callback_calls == ['nested'] and not driver.is_in_transaction()
        assert await _snapshot(fixture) == before

        # This raw connection is independently owned, not borrowed from a
        # SQLAlchemy transaction. Each real asyncpg.Transaction is explicitly
        # closed by its owner, including the deliberately replaced original.
        transactions = [driver.transaction(isolation='repeatable_read', readonly=True)]
        await transactions[-1].start()
        async def replace_inbox_transaction(connection):
            await transactions[-1].rollback()
            transactions.append(connection.transaction(isolation='repeatable_read', readonly=True))
            await transactions[-1].start()
            await backup.verify_collaboration_resource_meter(connection)
            callback_calls.append('reopened')

        try:
            with pytest.raises(modules.helper.StorageRestore0030Error) as error:
                await modules.helper.verify_storage_snapshot_0030(driver, replace_inbox_transaction, **options)
            assert error.value.args == ('media_process_restore_snapshot_changed',)
            assert driver.is_in_transaction() and callback_calls == ['nested', 'reopened']
            assert await driver.fetchval('SHOW transaction_isolation') == 'repeatable read'
            assert await driver.fetchval('SHOW transaction_read_only') == 'on'
        finally:
            if driver.is_in_transaction():
                await transactions[-1].rollback()


async def _actual_restore_gate(modules, fixture):
    await _positive_historical_source(fixture)
    before = await _snapshot(fixture)
    assert before['head'] == '0030' and len(before['rows']) == 98
    try:
        await _actual_restore_reads(modules, fixture, before)
    finally:
        assert await _snapshot(fixture) == before, 'media_process_restore_readonly_source_changed'


async def test_actual_paid_aead_historical_ownership_snapshot_allows_savepoints_rejects_real_reopen_and_preserves_98(
        modules, process_scratch, approved_catalogue):
    try:
        await _actual_restore_gate(modules, process_scratch)
    except asyncio.CancelledError:
        raise
    except Exception:
        raise AssertionError('media_process_restore_actual_gate_failed') from None
