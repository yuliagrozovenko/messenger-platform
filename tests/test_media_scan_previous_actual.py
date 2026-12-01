"""Real PG transaction identity negatives on fresh owned marked0030 clones.

Raw COMMIT/BEGIN below commits no application DML/DDL. It only releases and
reacquires the owned transaction's locks, preserving SQLAlchemy's RootTransaction
object to exercise the server xid8 fence. No scanner role or schema31 is created.
"""
import json

import pytest
import sqlalchemy as sa

from messenger_platform_api._media_scan_previous import collect_0030, checks, validate_0030
from test_media_process_storage import _evidence, process_scratch as process_scratch
from test_media_storage_quarantine import quarantine_scratch as quarantine_scratch
from test_media_scan_sql_prototype import LOCKS, ROLES, catalogue, require


def locked_scope(connection, *, omit=None):
    connection.exec_driver_sql("SET LOCAL search_path=pg_catalog,public")
    connection.exec_driver_sql("SET LOCAL statement_timeout='15s'")
    connection.exec_driver_sql("SET LOCAL lock_timeout='5s'")
    for table in LOCKS:
        if table != omit:
            connection.exec_driver_sql("LOCK TABLE public." + table + " IN ACCESS EXCLUSIVE MODE")


@pytest.mark.parametrize("validator_fails", [False, True])
async def test_actual_raw_restart_relock_same_root_cannot_hide_changed_xid(process_scratch, tmp_path, validator_fails):
    fixture = process_scratch
    before, before_catalogue = await _evidence(fixture), await catalogue(fixture)
    await fixture.runtime.dispose()
    await fixture.admin.dispose()
    diagnostic = {"raw_restart_relocked": False, "same_sqlalchemy_root": False, "server_xid_changed": False}
    async with fixture.admin.connect() as connection:
        transaction = await connection.begin()
        try:
            def exercise(sync):
                locked_scope(sync)
                root = sync.get_transaction()
                xid = sync.scalar(sa.text("SELECT pg_current_xact_id()::text"))

                def callback(actual, *args, **kwargs):
                    summary = validate_0030.validate_storage_protections(actual, *args, **kwargs)
                    # Own source-free transaction only; no DML/DDL was staged.
                    sync.exec_driver_sql("COMMIT")
                    sync.exec_driver_sql("BEGIN")
                    locked_scope(sync)
                    diagnostic.update(raw_restart_relocked=True, same_sqlalchemy_root=sync.get_transaction() is root,
                        server_xid_changed=sync.scalar(sa.text("SELECT pg_current_xact_id()::text")) != xid)
                    require(all(diagnostic.values()), "previous_actual_restart_probe")
                    if validator_fails:
                        raise ValueError("synthetic_original_validator_failure")
                    return summary

                with pytest.raises(collect_0030.PreviousCatalogError) as caught:
                    collect_0030.verify_previous_catalog(sync, ROLES, administrator="postgres",
                        expected_database=fixture.database, validate_catalog=callback,
                        normalize_check=checks.canonical_check_definition)
                require(caught.value.args == ("media_scan_previous_scope_changed",), "previous_actual_xid_rejection")

            await connection.run_sync(exercise)
        finally:
            await transaction.rollback()
    require(await _evidence(fixture) == before and await catalogue(fixture) == before_catalogue,
        "previous_actual_restart_source_preservation")
    diagnostic.update(scope_change_rejected=True, validator_failure_was_overridden=validator_fails,
        all_98_data_and_31_catalogue_groups_unchanged=True, application_or_role_ddl_committed=False)
    (tmp_path / "previous-actual-restart.json").write_text(json.dumps(diagnostic, indent=2) + "\n", encoding="utf-8")


async def test_actual_missing_domain_cutover_lock_is_rejected_before_validation(process_scratch, tmp_path):
    fixture = process_scratch
    before, before_catalogue = await _evidence(fixture), await catalogue(fixture)
    async with fixture.admin.connect() as connection, connection.begin():
        def exercise(sync):
            locked_scope(sync, omit="media_process_domain")
            with pytest.raises(collect_0030.PreviousCatalogError) as caught:
                collect_0030.assert_previous_catalog(sync, ROLES, administrator="postgres", expected_database=fixture.database)
            require(caught.value.args == ("media_scan_previous_cutover_locks_required",), "previous_actual_missing_lock_rejection")
        await connection.run_sync(exercise)
    require(await _evidence(fixture) == before and await catalogue(fixture) == before_catalogue,
        "previous_actual_missing_lock_source_preservation")
    (tmp_path / "previous-actual-missing-lock.json").write_text(json.dumps({"missing_domain_lock_rejected": True,
        "all_98_data_and_31_catalogue_groups_unchanged": True, "application_or_role_ddl_committed": False}, indent=2)
        + "\n", encoding="utf-8")
