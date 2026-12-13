"""Failure-oriented storage restore validation against actual PostgreSQL catalogs."""
import asyncio
from copy import deepcopy
from pathlib import Path
import sys

from alembic import command
import pytest

from sqlalchemy import text
from test_inbox_collaboration_backup import backup, RESTRICTED_ROLES
from test_inbox_storage_authority_api import (control_case as _control_fixture, identity_case as _identity_fixture,
    db_case as _database_fixture, storage_snapshot)
from test_inbox_storage_authority_guards import legacy_storage_database
from test_inbox_catalog import label_create

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
try:
    from inbox_storage_check import OWNER, storage_protections, validate_storage_protections, verify_storage_resource_meter
finally:
    sys.path.pop(0)

control_case = _control_fixture
identity_case = _identity_fixture
db_case = _database_fixture


@pytest.fixture(scope="module")
async def storage_catalog():
    """Capture the pinned 0028 catalogs once, independently of the current application schema."""
    async with legacy_storage_database() as scratch:
        await scratch["admin"].dispose()
        await scratch["runtime"].dispose()
        await asyncio.to_thread(command.upgrade, scratch["config"], "0028")
        async with scratch["admin"].connect() as connection:
            assert await connection.scalar(text("SELECT version_num FROM alembic_version")) == "0028"
            administrator = await connection.scalar(text("SELECT current_user"))
            raw = await connection.get_raw_connection()
            actual = await storage_protections(raw.driver_connection, RESTRICTED_ROLES)
            assert actual is not None
            validate_storage_protections(actual, administrator, RESTRICTED_ROLES, normalize_check=backup.canonical_check_definition)
            collaboration = await backup.collaboration_protections(raw.driver_connection, RESTRICTED_ROLES)
    return actual, collaboration, administrator


def mutate(actual, defect):
    if defect == "owner_login":
        next(row for row in actual["role_state"] if row["rolname"] == OWNER)["rolcanlogin"] = True
    elif defect == "owner_empty_default_acl":
        next(row for row in actual["role_state"] if row["rolname"] == OWNER)["owns_default_acl"] = True
    elif defect == "runtime_shadow_read":
        next(row for row in actual["privileges"] if row["role"] == RESTRICTED_ROLES[0]
            and row["table"] == "media_resource_usage" and row["privilege"] == "SELECT")["allowed"] = True
    elif defect == "source_column_write":
        next(row for row in actual["column_privileges"] if row["role"] == OWNER
            and row["table"] == "inbox_labels" and row["column"] == "name" and row["privilege"] == "UPDATE")["allowed"] = True
    elif defect == "public_execute":
        next(row for row in actual["functions"] if row["proname"] == "inbox_storage_prepare")["public_execute"] = True
    elif defect == "unsealed_charge":
        next(row for row in actual["functions"] if row["proname"] == "inbox_storage_charge")["prosecdef"] = False
    elif defect == "source_body_changed":
        row = next(row for row in actual["functions"] if row["proname"] == "inbox_storage_charge")
        row["definition"] = row["definition"].replace("bytes_delta>0 AND NOT exempt", "false AND NOT exempt")
        row["source"] = row["source"].replace("bytes_delta>0 AND NOT exempt", "false AND NOT exempt")
    elif defect == "unforced_rls":
        actual["tables"][0]["relforcerowsecurity"] = False
    elif defect == "missing_current_guard":
        actual["triggers"] = [row for row in actual["triggers"] if
            (row["relname"], row["tgname"]) != ("inbox_resource_usage", "inbox_storage_equal_guard")]
    elif defect == "broad_owner_policy":
        actual["policies"][0]["roles"] = ["public"]
    elif defect == "missing_privilege_inventory":
        actual["privileges"] = []
    elif defect == "weakened_media_check":
        row = next(row for row in actual["constraints"] if row["conname"] == "ck_media_resource_bounds")
        row["definition"] = row["definition"].replace("media_payload_reserved_bytes = 0", "media_payload_reserved_bytes >= 0")
    elif defect == "wrong_scoped_fk_target":
        row = next(row for row in actual["constraints"] if row["conname"] == "fk_storage_cleanup_label")
        row["definition"] = row["definition"].replace("inbox_labels", "inbox_saved_replies")
    elif defect == "source_trigger_loses_insert":
        row = next(row for row in actual["triggers"] if row["relname"] == "inbox_changes"
            and row["tgname"] == "inbox_storage_source_delta")
        row["definition"] = row["definition"].replace("INSERT OR DELETE OR UPDATE", "UPDATE")
    elif defect == "owner_default_grants":
        actual["default_acls"] = [{"owner": OWNER, "grantee": RESTRICTED_ROLES[0], "privilege_type": "SELECT"}]
    elif defect == "comment_boundary_erases_flat_bound":
        row = next(row for row in actual["functions"] if row["proname"] == "storage_json_walk_v1")
        original = row["source"]
        start = original.index("    -- that seam. Parameter/deTOAST")
        end = original.index("    END IF;", start) + len("    END IF;")
        changed = original[:start] + original[start:end].replace("\n", " ") + original[end:]
        assert changed != original and " ".join(changed.split()) == " ".join(original.split())
        row["source"] = changed
        row["definition"] = row["definition"].replace(original, changed)
    elif defect == "foreign_trigger_function_schema":
        actual["triggers"][0]["function_schema"] = "postgres"
    elif defect == "foreign_fk_schema":
        next(row for row in actual["constraints"] if row["conname"] == "fk_storage_cleanup_label")["referenced_schema"] = "postgres"
    elif defect == "foreign_rpc_return_type":
        next(row for row in actual["functions"] if row["proname"] == "inbox_storage_prepare")["return_type_identity"] = "postgres.inbox_resource_usage"
    elif defect == "nonpublic_owner_grant":
        actual["nonpublic_owner_acls"] = [{"kind": "table", "nspname": "foreign", "privilege_type": "SELECT"}]
    else:
        raise AssertionError("Unknown synthetic catalog defect")


@pytest.mark.parametrize("defect", ["owner_login", "runtime_shadow_read", "source_column_write", "public_execute",
    "unsealed_charge", "source_body_changed", "unforced_rls", "missing_current_guard", "broad_owner_policy",
    "missing_privilege_inventory", "weakened_media_check", "wrong_scoped_fk_target", "source_trigger_loses_insert",
    "owner_default_grants", "owner_empty_default_acl", "comment_boundary_erases_flat_bound", "foreign_trigger_function_schema",
    "foreign_fk_schema", "foreign_rpc_return_type", "nonpublic_owner_grant"])
def test_restore_rejects_matching_but_weakened_source_and_restore(storage_catalog, defect):
    actual, _, administrator = storage_catalog
    weakened = deepcopy(actual)
    mutate(weakened, defect)
    assert weakened != actual
    with pytest.raises(AssertionError):
        validate_storage_protections(weakened, administrator, RESTRICTED_ROLES, normalize_check=backup.canonical_check_definition)


def test_0028_collaboration_catalog_requires_explicit_new_cutover(storage_catalog):
    _, actual, administrator = storage_catalog
    backup.validate_collaboration_protections(actual, administrator, RESTRICTED_ROLES, storage_authority=True)
    with pytest.raises(AssertionError):
        backup.validate_collaboration_protections(actual, administrator, RESTRICTED_ROLES)


async def test_source_tenant_cannot_disappear_from_both_usage_audits(control_case):
    case = control_case
    assert (await label_create(case, key="missing-both-meters")).status_code == 201
    before = await storage_snapshot(case)
    async with case.base.admin.connect() as connection:
        transaction = await connection.begin()
        try:
            raw = await connection.get_raw_connection()
            await verify_storage_resource_meter(raw.driver_connection)
            # Exact synthetic tenant, rollback-only corruption. Trigger DDL and
            # deleted rows are restored together before normal fixture teardown.
            await connection.execute(text("ALTER TABLE public.inbox_resource_usage DISABLE TRIGGER inbox_resource_guard"))
            await connection.execute(text("ALTER TABLE public.media_resource_usage DISABLE TRIGGER inbox_storage_protected_guard"))
            for table in ("inbox_resource_usage", "media_resource_usage"):
                await connection.execute(text('DELETE FROM public."' + table + '" WHERE tenant_id=:tenant'), {"tenant": case.tenant})
            with pytest.raises(AssertionError):
                await verify_storage_resource_meter(raw.driver_connection)
        finally:
            await transaction.rollback()
    assert await storage_snapshot(case) == before
