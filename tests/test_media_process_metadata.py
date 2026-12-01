"""Complete 0030 metadata and the actual read-only migration check.

Root alone executes this source. Pure checks load a fresh package namespace so
earlier imports cannot accidentally register missing sidecars. The actual case
prepares a marked clone and runs the real --check CLI against it.
No source TEST/DEV database is migrated or used as the comparison target.
"""
from __future__ import annotations

import asyncio
import importlib
import importlib.util
import os
from pathlib import Path
import sys
from types import SimpleNamespace
from uuid import uuid4

import pytest
import sqlalchemy as sa
from sqlalchemy.ext import asyncio as sqlalchemy_asyncio

from messenger_platform_api import migrate
from media_scan_retained_fixture import RetainedScannerFixture
import test_media_process_storage as process
import test_media_storage_quarantine as quarantine
from test_media_storage_quarantine import _fingerprints, _table_names
from test_media_storage_runtime import _catalog_fingerprints


_PACKAGE = Path(__file__).resolve().parents[1] / 'apps/api/messenger_platform_api'
_PROCESS_TABLES = {'media_process_domain', 'media_process_owners', 'media_receive_ownership'}


@pytest.fixture
def fresh_schema(monkeypatch):
    # Each relative model import belongs to a new package and fresh registries.
    # Importing normal process_models before normal schema would mask the exact
    # missing-registration defect this test must detect.
    namespace = '_media_process_metadata_' + uuid4().hex
    spec = importlib.util.spec_from_file_location(namespace, _PACKAGE / '__init__.py',
        submodule_search_locations=[str(_PACKAGE)])
    package = importlib.util.module_from_spec(spec)
    sys.modules[namespace] = package

    def forbidden_engine(*args, **kwargs):
        raise AssertionError('media_process_metadata_import_created_engine')

    monkeypatch.setattr(sa, 'create_engine', forbidden_engine)
    monkeypatch.setattr(sqlalchemy_asyncio, 'create_async_engine', forbidden_engine)
    try:
        spec.loader.exec_module(package)
        combined = importlib.import_module(namespace + '.schema')
        yield SimpleNamespace(namespace=namespace, schema=combined,
            tenant=importlib.import_module(namespace + '.models'),
            identity=importlib.import_module(namespace + '.identity_models'))
    finally:
        # Delete only this fixture's unique namespace, never normal API modules.
        for name in tuple(sys.modules):
            if name == namespace or name.startswith(namespace + '.'):
                sys.modules.pop(name, None)


def test_pure_fresh_schema_entrypoint_registers_the_complete_head_without_prewarmed_sidecars(fresh_schema):
    combined = fresh_schema.schema.metadata
    assert fresh_schema.namespace + '.media_process_models' in sys.modules
    expected = set(fresh_schema.tenant.metadata.tables) | set(fresh_schema.identity.metadata.tables)
    assert set(combined.tables) == expected
    assert len(combined.tables) == 97 and _PROCESS_TABLES <= set(combined.tables)
    # Identity's one-column users reference must not replace the real tenant
    # user table while the two independently scoped registries are combined.
    assert 'email' in combined.tables['users'].c
    assert len(combined.sorted_tables) == len(combined.tables)
    for table in combined.tables.values():
        for foreign_key in table.foreign_keys:
            assert foreign_key.column.table.metadata is combined


def test_pure_process_binding_resolves_actual_identity_session_in_both_registries(fresh_schema):
    process = sys.modules[fresh_schema.namespace + '.media_process_models']
    source_fk = next(value for value in process.ownership.foreign_key_constraints
        if value.name == 'fk_media_receive_owner_session')
    assert source_fk.column_keys == ['user_id', 'session_id']
    assert all(value.column is target for value, target in zip(source_fk.elements, (
        fresh_schema.identity.sessions.c.user_id, fresh_schema.identity.sessions.c.id), strict=True))
    combined = fresh_schema.schema.metadata
    copied_fk = next(value for value in combined.tables['media_receive_ownership'].foreign_key_constraints
        if value.name == 'fk_media_receive_owner_session')
    assert all(value.column is target for value, target in zip(copied_fk.elements, (
        combined.tables['user_sessions'].c.user_id, combined.tables['user_sessions'].c.id), strict=True))
    birth = combined.tables['media_process_owners'].c.native_birth
    assert isinstance(birth.type, sa.Numeric) and birth.type.scale == 0 and not birth.nullable
    assert 10 ** birth.type.precision - 1 >= (1 << 64) - 1


async def _snapshot(fixture):
    async with fixture.admin.connect() as connection, connection.begin():
        await connection.execute(sa.text('SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY'))
        marker = (await connection.execute(sa.text("SELECT current_database(),shobj_description(oid,'pg_database') "
            'FROM pg_database WHERE datname=current_database()'))).one()
        if tuple(marker) != (fixture.database, fixture.marker):
            raise AssertionError('media_process_metadata_owned_clone_changed')
        tables = await _table_names(connection)
        rows = await _fingerprints(connection, tables=[*tables, 'alembic_version'])
        head = await connection.scalar(sa.text('SELECT version_num FROM public.alembic_version'))
        return {'head': head, 'rows': rows, 'catalog': await _catalog_fingerprints(connection)}


async def _settle_check(worker):
    # A cancelled test must not revert its engine hook or drop its owned clone
    # while the synchronous CLI is still using either one.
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


async def test_actual_owned_0030_real_migrate_check_is_read_only_has_no_upgrade_ops_and_preserves_all_rows(
    monkeypatch, capsys,
):
    values = [os.getenv(name) for name in quarantine.URL_NAMES]
    if not all(values):
        pytest.skip("Dedicated local PostgreSQL test roles required for isolated migration check")
    fixture = RetainedScannerFixture(values, quarantine_helpers=quarantine, process_helpers=process)
    source_engine = sqlalchemy_asyncio.create_async_engine
    witnesses, connections_closed = [], []

    def readonly_engine(url, **options):
        if sa.engine.make_url(url) != fixture.admin.url or options.get('hide_parameters') is not True:
            raise AssertionError('media_process_metadata_comparison_target_invalid')
        engine = source_engine(url, **options)

        def witness(connection, cursor, statement, parameters, context, executemany):
            if statement != "SET LOCAL lock_timeout = '1000ms'":
                return
            with connection.exec_driver_sql("SELECT current_database(), current_user, "
                "current_setting('transaction_read_only'), current_setting('transaction_isolation')") as result:
                value = tuple(result.one())
            if value != (fixture.database, fixture.admin.url.username, 'on', 'repeatable read'):
                raise AssertionError('media_process_metadata_comparison_not_read_only')
            witnesses.append(value)

        def closed(connection, record):
            connections_closed.append(1)

        sa.event.listen(engine.sync_engine, 'after_cursor_execute', witness)
        sa.event.listen(engine.sync_engine, 'close', closed)
        return engine

    def run_check():
        try:
            migrate.main(['--check'])
        except SystemExit:
            raise AssertionError('media_process_metadata_check_failed') from None

    try:
        # The retained fixture verifies pre/post-0030 data preservation during setup.
        await fixture.prepare_process()
        before = await _snapshot(fixture)
        assert before['head'] == '0030' and len(before['rows']) == 98
        settings = {'DATABASE_ADMIN_URL': fixture.admin.url.render_as_string(hide_password=False)}
        with monkeypatch.context() as hooks:
            hooks.setattr(migrate, 'os', SimpleNamespace(environ=settings, getenv=settings.get))
            hooks.setattr(sqlalchemy_asyncio, 'create_async_engine', readonly_engine)
            worker = asyncio.create_task(asyncio.to_thread(run_check), name='owned-media-process-migrate-check')
            await _settle_check(worker)
        assert len(witnesses) == len(connections_closed) == 1
        assert capsys.readouterr().out == 'No new upgrade operations detected\n'
        assert await _snapshot(fixture) == before, 'Read-only metadata comparison changed the owned0030 source'
        assert await fixture.close(role_absent=True)
    except BaseException as exc:
        fixture.retain("candidate_unsettled")
        exc.add_note(f'Owned test database {fixture.database}, OID {fixture.database_oid}, marker {fixture.marker}')
        raise
