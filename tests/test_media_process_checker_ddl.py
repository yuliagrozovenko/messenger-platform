"""Root-run committed0030 catalogue defects on fresh owned databases only.

Each parameter gets the marked quarantine fixture and an explicit0030 upgrade,
validates its actual baseline, then commits one own-database DDL defect. The
public independent checker reads the damaged catalogue in a new READ ONLY RR
snapshot and must reject its specific defect. All98 application/revision table
counts and fingerprints stay exact; the intended catalogue difference remains
until fixture cleanup drops that one owned database. No global role, membership,
parameter ACL, DEV/TEST database or previously qualified source is modified.

These definitions are source preparation, not executed DDL qualification. They
do not establish row-corruption, native recovery, restore or production safety.
"""
from __future__ import annotations

import re

import pytest
import sqlalchemy as sa

from test_media_process_checker import ROLES, _digest, _one, _validate, modules as _checker_modules
from test_media_process_metadata import _snapshot
from test_media_process_storage import _upgrade
from test_media_storage_quarantine import quarantine_scratch as _raw_quarantine_fixture


modules = _checker_modules
raw_quarantine_scratch = _raw_quarantine_fixture
_OLD_CLAIM = "public.media_receive_claim(uuid,uuid,uuid,jsonb,uuid,uuid,uuid)"
_SCHEMA = "media_process_ddl_probe"
_SEQUENCE = "media_process_ddl_sequence"
_CASES = (
    ("force-rls-disabled", "ALTER TABLE public.media_process_owners NO FORCE ROW LEVEL SECURITY", "media_table_rls"),
    ("unlogged-binding", "ALTER TABLE public.media_receive_ownership SET UNLOGGED", "media_relation_durability"),
    ("disabled-equality-trigger", "ALTER TABLE public.media_receive_controls DISABLE TRIGGER media_process_equal_guard", "media_catalog_triggers"),
    ("weakened-owner-check", "ALTER TABLE public.media_process_owners DROP CONSTRAINT ck_media_process_owner, "
        "ADD CONSTRAINT ck_media_process_owner CHECK (true)", "media_catalog_constraints"),
    ("public-owner-policy", "ALTER POLICY media_process_owner ON public.media_process_owners TO PUBLIC", "media_catalog_policies"),
    ("owner-verify-invoker", "ALTER FUNCTION public.media_process_owner_verify(uuid,uuid,text) SECURITY INVOKER", "media_function_header"),
    ("forged-owner-verify-body", "CREATE OR REPLACE FUNCTION public.media_process_owner_verify("
        "domain_uuid uuid,owner_uuid uuid,owner_secret text) RETURNS jsonb LANGUAGE plpgsql SECURITY DEFINER "
        "SET search_path=pg_catalog AS $$ BEGIN RETURN pg_catalog.jsonb_build_object("
        "'verified',true,'synthetic_process_ddl',true); END; $$", "media_function_body"),
    ("supervisor-blob-column", "GRANT SELECT(ciphertext) ON public.media_blobs TO messenger_media_supervisor", "media_column_privilege"),
    ("supervisor-old-rpc", "GRANT EXECUTE ON FUNCTION " + _OLD_CLAIM + " TO messenger_media_supervisor", "media_function_privilege"),
    ("runtime-unbound-rpc", "GRANT EXECUTE ON FUNCTION " + _OLD_CLAIM + " TO messenger_runtime", "media_function_privilege"),
    ("owner-extra-schema", "GRANT USAGE ON SCHEMA " + _SCHEMA + " TO messenger_media_storage_owner", "media_principal_schema"),
    ("owner-extra-sequence", "GRANT USAGE ON SEQUENCE public." + _SEQUENCE + " TO messenger_media_storage_owner", "media_process_sequence_capability"),
    ("supervisor-default-acl", "ALTER DEFAULT PRIVILEGES IN SCHEMA public GRANT SELECT ON TABLES TO messenger_media_supervisor", "media_unexpected_default_acl"),
)


async def _owned(connection, fixture):
    url = fixture.admin.url
    if (url.drivername != "postgresql+asyncpg" or url.host != "127.0.0.1" or url.port != 55432
            or url.query or url.database != fixture.database
            or re.fullmatch(r"mp_media_quarantine_[a-f0-9]{32}", fixture.database) is None):
        raise AssertionError("media_process_ddl_target_invalid")
    row = (await connection.execute(sa.text("SELECT current_database(),shobj_description(oid,'pg_database') "
        "FROM pg_database WHERE datname=current_database()"))).one()
    if tuple(row) != (fixture.database, fixture.marker):
        raise AssertionError("media_process_ddl_owned_database_marker_changed")


async def _limits(connection):
    await connection.execute(sa.text("SET LOCAL statement_timeout='5s'"))
    await connection.execute(sa.text("SET LOCAL lock_timeout='1s'"))


async def _prepare_neutral_objects(fixture, defect):
    # These prerequisites give no isolated principal a capability. Their actual
    # baseline must still pass the public checker before the one GRANT defect.
    if defect not in {"owner-extra-schema", "owner-extra-sequence"}:
        return
    statement = "CREATE SCHEMA " + _SCHEMA if defect == "owner-extra-schema" else "CREATE SEQUENCE public." + _SEQUENCE
    async with fixture.admin.begin() as connection:
        await _limits(connection)
        await _owned(connection, fixture)
        await connection.execute(sa.text(statement))


async def _catalogue(fixture, modules):
    async with fixture.admin.connect() as connection, connection.begin():
        await connection.execute(sa.text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY"))
        await _limits(connection)
        await _owned(connection, fixture)
        administrator = await connection.scalar(sa.text("SELECT current_user"))
        raw = await connection.get_raw_connection()
        driver = raw.driver_connection
        actual = await modules.checker.storage_protections(driver, ROLES)
        assert actual["schema_head"] == "0030" and len(actual) == 31
        assert await driver.fetchval("SHOW transaction_read_only") == "on"
        assert await driver.fetchval("SHOW transaction_isolation") == "repeatable read"
        return actual, administrator


def _witness(actual, baseline, defect, modules):
    checker = modules.checker
    if defect == "force-rls-disabled":
        assert _one(actual["tables"], relname="media_process_owners")["relforcerowsecurity"] is False
    elif defect == "unlogged-binding":
        assert _one(actual["table_storage"], relname="media_receive_ownership")["persistence"] == "u"
    elif defect == "disabled-equality-trigger":
        assert _one(actual["triggers"], relname="media_receive_controls", tgname="media_process_equal_guard")["enabled"] == "D"
    elif defect == "weakened-owner-check":
        row = _one(actual["constraints"], relname="media_process_owners", conname="ck_media_process_owner")
        assert modules.normalize(row["definition"]) == modules.normalize("CHECK (true)")
        assert row["definition"] != _one(baseline["constraints"], relname="media_process_owners", conname="ck_media_process_owner")["definition"]
    elif defect == "public-owner-policy":
        assert _one(actual["policies"], tablename="media_process_owners", policyname="media_process_owner")["roles"] == ["public"]
    elif defect in {"owner-verify-invoker", "forged-owner-verify-body"}:
        row = _one(actual["functions"], proname="media_process_owner_verify")
        if defect == "owner-verify-invoker":
            assert row["prosecdef"] is False
        else:
            assert "synthetic_process_ddl" in row["source"]
            assert row["source"] != _one(baseline["functions"], proname="media_process_owner_verify")["source"]
    elif defect == "supervisor-blob-column":
        assert _one(actual["column_privileges"], role=checker.SUPERVISOR, table="media_blobs",
            column="ciphertext", privilege="SELECT")["allowed"] is True
    elif defect in {"supervisor-old-rpc", "runtime-unbound-rpc"}:
        role = checker.SUPERVISOR if defect == "supervisor-old-rpc" else ROLES[0]
        assert _one(actual["function_privileges"], role=role, proname="media_receive_claim")["allowed"] is True
    elif defect == "owner-extra-schema":
        assert _one(actual["principal_schema_privileges"], role=checker.OWNER, schema=_SCHEMA)["can_use"] is True
    elif defect == "owner-extra-sequence":
        assert _one(actual["principal_sequence_privileges"], role=checker.OWNER, schema="public",
            object=_SEQUENCE, privilege="USAGE")["allowed"] is True
    else:
        assert defect == "supervisor-default-acl"
        assert any(row["grantee"] == checker.SUPERVISOR and row["schema"] == "public"
            and row["object_type"] == "r" and row["privilege_type"] == "SELECT"
            for row in actual["principal_default_acls"])


@pytest.mark.parametrize("defect,statement,expected_code", _CASES, ids=[case[0] for case in _CASES])
async def test_actual_committed_own_database_catalogue_defect_is_rejected_without_row_changes(
        raw_quarantine_scratch, modules, defect, statement, expected_code):
    fixture, checker = raw_quarantine_scratch, modules.checker
    assert checker.PINS_APPROVED is True, "media_process_ddl_requires_root_approved_literal_pins"
    # Only this fixture's newly owned0029 database is upgraded. No shared target
    # or generic head migration is selected by this test.
    await _upgrade(fixture)
    await _prepare_neutral_objects(fixture, defect)
    before = await _snapshot(fixture)
    assert before["head"] == "0030" and len(before["rows"]) == 98
    baseline, administrator = await _catalogue(fixture, modules)
    valid = _validate(modules, baseline, administrator)
    assert valid["tables"] == 19 and valid["functions"] == 59
    original = _digest(baseline)

    # Context exit acknowledges the committed defect before the independent
    # connection collects it. There is no rollback-only simulated catalogue.
    async with fixture.admin.begin() as connection:
        await _limits(connection)
        await _owned(connection, fixture)
        await connection.execute(sa.text(statement))

    damaged = await _snapshot(fixture)
    assert damaged["head"] == before["head"] and damaged["rows"] == before["rows"]
    assert damaged["catalog"] != before["catalog"], "media_process_ddl_change_not_committed"
    actual, same_administrator = await _catalogue(fixture, modules)
    assert same_administrator == administrator and _digest(actual) != original
    _witness(actual, baseline, defect, modules)
    with pytest.raises(checker.StorageValidationError) as error:
        _validate(modules, actual, administrator)
    assert type(error.value) is checker.StorageValidationError and error.value.args == (expected_code,), defect
    assert error.value.__cause__ is None
    # Validation/collection must not repair the intended catalogue corruption.
    # The raw fixture's finally block removes its exact marked database.
    assert await _snapshot(fixture) == damaged
