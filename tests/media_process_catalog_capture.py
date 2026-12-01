"""Root-run schema-only0030 capture while independent literal pins stay false.

This source does not approve, generate or edit a checker/literal module. Output
paths come only from the root controller and must be fresh inside this project's
work directory. Application rows reach evidence only as counts/hashes. pg_dump
uses the same exported read-only snapshot, keeps ownership/ACLs, and receives
the owned clone password only through its isolated child environment.
"""
from __future__ import annotations

import asyncio
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import re
import subprocess
import sys

import pytest
import sqlalchemy as sa

from test_media_process_metadata import _snapshot
from test_media_process_storage import _upgrade
from test_media_storage_quarantine import quarantine_scratch as _raw_quarantine_fixture


raw_quarantine_scratch = _raw_quarantine_fixture
ROOT = Path(__file__).resolve().parents[1]
_ROLES = ('messenger_runtime', 'messenger_identity', 'messenger_billing_fake', 'messenger_billing_ingress')
_PINS = ('tables', 'functions', 'triggers', 'policies', 'constraints', 'indexes', 'columns')
# The actual collector contract has31 top-level groups. An earlier proposed32
# count was a source-only assumption, corrected before this test was executed.
_GROUPS = frozenset((*_PINS, 'schema_head', 'privileges', 'column_privileges', 'function_privileges',
    'role_state', 'function_acls', 'table_acls', 'column_acls', 'default_acls', 'schema_acls',
    'nonpublic_owner_acls', 'principal_table_privileges', 'principal_column_privileges',
    'principal_function_privileges', 'principal_schema_privileges', 'principal_default_acls',
    'principal_object_acls', 'principal_ownership', 'revision_protections', 'table_storage',
    'parameter_acls', 'ownership_boundary', 'principal_sequence_privileges', 'principal_extra_acls'))
_SOURCES = (
    'tests/media_process_catalog_capture.py', 'tests/test_media_process_metadata.py',
    'tests/test_media_process_storage.py', 'tests/test_media_storage_quarantine.py',
    'tests/test_media_storage_runtime.py', 'scripts/media_process_0030_check.py',
    'scripts/media_process_0030_catalog.py', 'scripts/inbox_storage_0028_catalog.py',
    'scripts/media_storage_0029_catalog.py', 'apps/api/messenger_platform_api/media_process_0030_sql.py',
    'apps/api/messenger_platform_api/media_process_models.py', 'apps/api/messenger_platform_api/schema.py',
    'apps/api/migrations/versions/0030_media_process_ownership.py', 'pyproject.toml', 'uv.lock')


def _encoded(value):
    # No default=str coercion: unexpected driver bytes/Decimal/etc must be
    # inspected rather than silently converted into an approved-looking pin.
    return json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(',', ':'), allow_nan=False).encode('utf-8')


def _digest(value):
    return hashlib.sha256(_encoded(value)).hexdigest()


def _file_hash(path):
    digest = hashlib.sha256()
    with path.open('rb') as source:
        for part in iter(lambda: source.read(1024 * 1024), b''):
            digest.update(part)
    return digest.hexdigest()


def _source_hashes():
    return {name: _file_hash(ROOT / name) for name in _SOURCES}


def _fresh_path(variable, suffix):
    value = os.environ.get(variable)
    if type(value) is not str or not value:
        raise AssertionError('media_process_capture_output_required')
    path = Path(value)
    work = (ROOT / 'work').resolve(strict=True)
    if (not path.is_absolute() or path.suffix != suffix or not path.parent.is_dir()
            or not path.parent.resolve(strict=True).is_relative_to(work)):
        raise AssertionError('media_process_capture_output_outside_work')
    resolved = path.resolve(strict=False)
    if not resolved.is_relative_to(work) or resolved.exists() or path.is_symlink():
        raise AssertionError('media_process_capture_output_not_fresh')
    return resolved


def _checker():
    scripts = str(ROOT / 'scripts')
    sys.path.insert(0, scripts)
    try:
        spec = importlib.util.spec_from_file_location('_media_process_root_catalog_capture',
            ROOT / 'scripts/media_process_0030_check.py')
        checker = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(checker)
    finally:
        sys.path.remove(scripts)
    if checker.PINS_APPROVED is not False:
        raise AssertionError('media_process_capture_requires_unapproved_pins')
    return checker


def _literal_groups(actual):
    pins = {group: actual[group] for group in _PINS}
    pins['tables'] = [{name: value for name, value in row.items() if name != 'owner'} for row in actual['tables']]
    pins['functions'] = [{'header': {name: value for name, value in row.items() if name not in {'source', 'definition'}},
        'source_sha256': hashlib.sha256(row['source'].encode('utf-8')).hexdigest(),
        'definition_sha256': hashlib.sha256(row['definition'].encode('utf-8')).hexdigest()}
        for row in actual['functions']]
    return pins


def _dump_schema(fixture, output, snapshot):
    url = fixture.admin.url
    if (os.name != 'nt' or url.drivername != 'postgresql+asyncpg' or url.host != '127.0.0.1'
            or url.port != 55432 or url.database != fixture.database or url.query
            or not re.fullmatch(r'mp_media_quarantine_[a-f0-9]{32}', url.database)
            or not re.fullmatch(r'[a-z_][a-z0-9_]{0,62}', url.username or '')
            or type(url.password) is not str or not url.password
            or not re.fullmatch(r'[A-Fa-f0-9]{8}-[A-Fa-f0-9]{8}-[0-9]+', snapshot)):
        raise AssertionError('media_process_capture_dump_target_invalid')
    binary = (ROOT / 'work/postgres/pgsql/bin/pg_dump.exe').resolve(strict=True)
    if not binary.is_file() or binary.parent != (ROOT / 'work/postgres/pgsql/bin').resolve(strict=True):
        raise AssertionError('media_process_capture_dump_binary_invalid')
    binary_hash = _file_hash(binary)
    allowed = {'SYSTEMROOT', 'SYSTEMDRIVE', 'WINDIR', 'COMSPEC', 'PATH', 'PATHEXT', 'TEMP', 'TMP'}
    environment = {name: value for name, value in os.environ.items() if name.upper() in allowed}
    environment.update(PGPASSWORD=url.password, PGCONNECT_TIMEOUT='5', PGSSLMODE='disable',
        PGAPPNAME='synthetic_media_process_catalog_dump', PGPASSFILE=str(output) + '.no-pgpass',
        PGOPTIONS='-c default_transaction_read_only=on -c statement_timeout=5000 -c lock_timeout=1000')
    # Do not inherit profiles, PG service settings, SMTP or any other project's
    # credentials. No password, URL or application data enters argv or logs.
    try:
        with output.open('xb') as destination:
            result = subprocess.run([str(binary), '--schema-only', '--no-password', '--lock-wait-timeout=5s',
                '--snapshot=' + snapshot, '--host=127.0.0.1', '--port=55432', '--username=' + url.username,
                '--dbname=' + fixture.database], env=environment, cwd=ROOT,
                stdout=destination, stderr=subprocess.PIPE, timeout=30, check=False,
                creationflags=subprocess.CREATE_NO_WINDOW)
            if result.returncode != 0:
                raise AssertionError('media_process_capture_schema_dump_failed')
        size = output.stat().st_size
        with output.open('rb') as source:
            first = source.read(4096)
            source.seek(max(0, size - 4096))
            last = source.read(4096)
        if (not 0 < size <= 16 * 1024 * 1024 or b'PostgreSQL database dump' not in first
                or b'PostgreSQL database dump complete' not in last or _file_hash(binary) != binary_hash):
            raise AssertionError('media_process_capture_schema_dump_incomplete')
        return {'file_name': output.name, 'schema_only': True, 'owners_and_acls_retained': True,
            'shared_exported_snapshot': True, 'bytes': size, 'sha256': _file_hash(output),
            'binary': 'work/postgres/pgsql/bin/pg_dump.exe', 'binary_sha256': binary_hash}
    except Exception:
        raise AssertionError('media_process_capture_schema_dump_failed') from None


async def _settle_dump(worker):
    try:
        return await asyncio.shield(worker)
    except asyncio.CancelledError:
        while not worker.done():
            try:
                await asyncio.shield(worker)
            except asyncio.CancelledError:
                continue
            except Exception:
                break
        raise


async def test_actual_schema_only_0030_capture_preserves_owned_source_and_refuses_unapproved_validator(raw_quarantine_scratch):
    fixture = raw_quarantine_scratch
    capture = _fresh_path('MEDIA_PROCESS_CATALOG_CAPTURE_PATH', '.json')
    dump_path = _fresh_path('MEDIA_PROCESS_CATALOG_DUMP_PATH', '.sql')
    sources = _source_hashes()
    checker = _checker()
    await _upgrade(fixture)
    before = await _snapshot(fixture)
    if before['head'] != '0030' or len(before['rows']) != 98 or fixture.runtime.url.username != _ROLES[0]:
        raise AssertionError('media_process_capture_owned_head_invalid')
    async with fixture.admin.connect() as connection, connection.begin():
        await connection.execute(sa.text('SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY'))
        await connection.execute(sa.text("SET LOCAL statement_timeout='5s'"))
        await connection.execute(sa.text("SET LOCAL lock_timeout='1s'"))
        marker = (await connection.execute(sa.text("SELECT current_database(),shobj_description(oid,'pg_database') "
            'FROM pg_database WHERE datname=current_database()'))).one()
        if tuple(marker) != (fixture.database, fixture.marker):
            raise AssertionError('media_process_capture_owned_clone_changed')
        raw = await connection.get_raw_connection()
        driver = raw.driver_connection
        # These objects can embed external credentials in schema-only dumps.
        # They have no place in this newly created, local synthetic schema.
        if await driver.fetchval('SELECT (SELECT count(*) FROM pg_user_mapping) + '
                '(SELECT count(*) FROM pg_foreign_server) + (SELECT count(*) FROM pg_subscription)') != 0:
            raise AssertionError('media_process_capture_external_schema_objects_present')
        version = dict(await driver.fetchrow("SELECT version() AS full_version,current_setting('server_version') AS version,"
            "current_setting('server_version_num') AS version_num,current_setting('server_encoding') AS encoding"))
        administrator = await driver.fetchval('SELECT current_user')
        actual = await checker.storage_protections(driver, _ROLES)
        if type(actual) is not dict or set(actual) != _GROUPS or len(actual) != 31 or actual['schema_head'] != '0030':
            raise AssertionError('media_process_capture_raw_group_inventory_changed')
        pins = _literal_groups(actual)

        def forbidden_normalizer(value):
            raise AssertionError('media_process_capture_validator_passed_pin_gate')

        with pytest.raises(checker.StorageValidationError) as refused:
            checker.validate_storage_protections(actual, administrator, _ROLES, normalize_check=forbidden_normalizer)
        if refused.value.args != ('media_process_catalog_pins_not_approved',) or checker.PINS_APPROVED is not False:
            raise AssertionError('media_process_capture_validator_not_fail_closed')
        snapshot = await driver.fetchval('SELECT pg_export_snapshot()')
        worker = asyncio.create_task(asyncio.to_thread(_dump_schema, fixture, dump_path, snapshot),
            name='owned-media-process-schema-dump')
        dump = await _settle_dump(worker)
    after = await _snapshot(fixture)
    if after != before or _source_hashes() != sources or checker.PINS_APPROVED is not False:
        raise AssertionError('media_process_capture_source_preservation_failed')
    payload = {'format': 'media-process-0030-schema-capture-v1', 'schema_head': '0030', 'pins_approved': False,
        'postgresql': version, 'restricted_roles': list(_ROLES), 'source_sha256': sources,
        'raw_group_count': len(actual), 'raw_groups': actual, 'literal_pin_groups': pins,
        'raw_group_sha256': {name: _digest(value) for name, value in actual.items()},
        'pin_group_sha256': {name: _digest(value) for name, value in pins.items()},
        'pin_group_counts': {name: len(value) for name, value in pins.items()},
        'raw_group_counts': {name: len(value) if isinstance(value, (list, dict)) else 1 for name, value in actual.items()},
        'raw_catalog_sha256': _digest(actual), 'literal_pins_sha256': _digest(pins), 'schema_dump': dump,
        'preservation': {'read_only_repeatable_read': True, 'table_count': 98, 'unchanged': True,
            'before_sha256': _digest(before), 'after_sha256': _digest(after), 'table_count_and_sha256': before['rows'],
            'catalog_count_and_sha256': before['catalog']}}
    # Canonical encoding also rejects unsupported driver types before creating
    # the exclusive final JSON. No origin/pin approval file is written here.
    encoded = _encoded(payload) + b'\n'
    with capture.open('xb') as destination:
        destination.write(encoded)
    if capture.read_bytes() != encoded:
        raise AssertionError('media_process_capture_artifact_write_failed')
