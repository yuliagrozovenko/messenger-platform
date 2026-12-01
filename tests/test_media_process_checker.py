"""Independent0030 catalogue checks; root alone executes this source.

One actual owned PostgreSQL capture supplies all31 schema-only groups. Named
negative subcases mutate Python deepcopy(catalogue), never DDL, cluster roles or
rows. Every function receives body/header defects; focused cases exercise the
new ownership boundary and retained0028/0029 catalogue groups. These are not
actual DDL adversaries or source-row corruption tests. Expected pins come only
from the separately root-approved literal catalogue, never application SQL or
runtime approval patching. The inherited fixture alone owns database creation.
"""
from __future__ import annotations

from copy import deepcopy
import hashlib
import importlib.util
import json
from pathlib import Path
import sys
from types import SimpleNamespace
from uuid import uuid4

import pytest
import sqlalchemy as sa

from test_media_process_metadata import _snapshot
from test_media_process_storage import process_scratch as _process_fixture
from test_media_storage_quarantine import quarantine_scratch as _quarantine_fixture


process_scratch = _process_fixture
quarantine_scratch = _quarantine_fixture
ROOT = Path(__file__).resolve().parents[1]
ROLES = ("messenger_runtime", "messenger_identity", "messenger_billing_fake", "messenger_billing_ingress")
_GROUPS = frozenset({"schema_head", "tables", "functions", "triggers", "policies", "constraints", "indexes", "columns",
    "privileges", "column_privileges", "function_privileges", "role_state", "function_acls", "table_acls",
    "column_acls", "default_acls", "schema_acls", "nonpublic_owner_acls", "principal_table_privileges",
    "principal_column_privileges", "principal_function_privileges", "principal_schema_privileges",
    "principal_default_acls", "principal_object_acls", "principal_ownership", "revision_protections",
    "table_storage", "parameter_acls", "ownership_boundary", "principal_sequence_privileges", "principal_extra_acls"})
_PROCESS = ("media_process_domain", "media_process_owners", "media_receive_ownership")
_UNBOUND = ("media_receive_claim", "media_receive_release", "media_bytes_commit")
_BOUND = ("media_process_owner_verify", "media_process_owner_lock", "media_process_receive_claim",
    "media_process_receive_release", "media_process_bytes_commit")
_SUPERVISOR = ("media_process_domain_activate", "media_process_owner_register", "media_process_owner_mark_dead",
    "media_process_owner_discover", "media_process_receive_reap", "media_process_owner_retire")


def _load(path, name):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


@pytest.fixture
def modules():
    # Only this unique checker module is patched by the approval-negative test.
    # Literal catalogue modules are shared read-only and are never patched True.
    suffix = uuid4().hex
    names = ("_media_process_checker_" + suffix, "_media_process_checker_backup_" + suffix)
    scripts_path = str(ROOT / "scripts")
    sys.path.insert(0, scripts_path)
    try:
        checker = _load(ROOT / "scripts/media_process_0030_check.py", names[0])
        backup = _load(ROOT / "scripts/backup_restore_check.py", names[1])
        yield SimpleNamespace(checker=checker, normalize=backup.canonical_check_definition)
    finally:
        sys.path.remove(scripts_path)
        for name in names:
            sys.modules.pop(name, None)


def _digest(value):
    encoded = json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":"), default=str).encode()
    return hashlib.sha256(encoded).hexdigest()


def _one(rows, **fields):
    selected = [row for row in rows if all(row.get(key) == value for key, value in fields.items())]
    assert len(selected) == 1, "media_process_checker_target_not_unique"
    return selected[0]


def _first(rows, **fields):
    selected = [row for row in rows if all(row.get(key) == value for key, value in fields.items())]
    assert selected, "media_process_checker_target_missing"
    return selected[0]


def _validate(modules, actual, administrator):
    return modules.checker.validate_storage_protections(actual, administrator, ROLES,
        normalize_check=modules.normalize)


def _reject(modules, actual, administrator, code, *, case="malformed-catalogue"):
    with pytest.raises(modules.checker.StorageValidationError) as error:
        _validate(modules, actual, administrator)
    assert type(error.value) is modules.checker.StorageValidationError and error.value.args == (code,), case
    assert error.value.__cause__ is None


def _function_defect(actual, name, kind):
    row = _one(actual["functions"], proname=name)
    if kind == "body":
        source = row["source"]
        assert source in row["definition"], "media_process_checker_body_definition_witness_missing"
        row["source"] = source + "\n-- Synthetic Python-only source mutation\n"
        row["definition"] = row["definition"].replace(source, row["source"], 1)
    else:
        assert kind == "header"
        row["function_schema"] = "synthetic_unapproved_namespace"


_CASES = (
    ("old-default-expression", "media_function_body"), ("old-default-count", "media_function_header"),
    ("old-walker-mode", "media_function_header"), ("old-walker-output-type", "media_function_header"),
    ("register-native-birth-namespace", "media_function_header"), ("register-native-birth-width", "media_function_header"),
    ("new-argument-modes", "media_function_header"), ("new-default-count", "media_function_header"),
    ("new-return-namespace", "media_function_header"), ("new-search-path", "media_function_header"),
    ("new-public-execute", "media_function_header"), ("new-kind", "media_function_header"),
    ("protected-definer", "media_function_header"), ("equal-invoker", "media_function_header"),
    ("process-force-rls", "media_table_rls"), ("process-rls", "media_table_rls"),
    ("process-owner", "media_table_owner"), ("process-unlogged", "media_relation_durability"),
    ("process-relation-kind", "media_relation_durability"),
    ("process-check", "media_catalog_constraints"), ("process-fk-schema", "media_catalog_constraints"),
    ("process-fk-immediate", "media_catalog_constraints"), ("process-fk-unvalidated", "media_catalog_constraints"),
    ("process-trigger-immediate", "media_catalog_triggers"), ("process-trigger-when", "media_catalog_triggers"),
    ("process-trigger-disabled", "media_catalog_triggers"), ("process-policy-public", "media_catalog_policies"),
    ("process-policy-filter", "media_catalog_policies"), ("process-numeric-column", "media_catalog_columns"),
    ("process-nullable-column", "media_catalog_columns"), ("process-index", "media_catalog_indexes"),
    ("supervisor-login", "media_owner_login"), ("supervisor-inherit", "media_role_capability"),
    ("supervisor-member", "media_role_capability"), ("supervisor-has-members", "media_role_capability"),
    ("supervisor-ownership-boundary", "media_unexpected_owned_capability"),
    ("supervisor-object-ownership", "media_principal_ownership"),
    ("supervisor-table-effective", "media_table_privilege"), ("supervisor-column-effective", "media_column_privilege"),
    ("supervisor-table-raw", "media_table_acl"), ("supervisor-column-raw", "media_column_acl_set"),
    ("supervisor-old-rpc-effective", "media_function_privilege"), ("supervisor-old-rpc-raw", "media_function_acl_set"),
    ("supervisor-private-rpc", "media_function_privilege"), ("supervisor-function-grant-option", "media_function_acl"),
    ("supervisor-sequence", "media_process_sequence_capability"), ("supervisor-sequence-coverage", "media_process_sequence_matrix"),
    ("supervisor-parameter", "media_parameter_capability"), ("supervisor-default-acl", "media_unexpected_default_acl"),
    ("supervisor-foreign-table", "media_principal_effective_data"),
    ("supervisor-foreign-column", "media_principal_effective_data"),
    ("supervisor-foreign-rpc", "media_unapproved_function_execute"),
    ("supervisor-foreign-schema", "media_principal_schema"), ("supervisor-foreign-raw", "media_principal_extra_acl"),
    ("supervisor-schema-grant-option", "media_principal_grant_option"),
    ("owner-old-delete", "media_table_privilege"), ("owner-new-delete-revoked", "media_table_privilege"),
    ("revision-revoke", "media_revision_column_acl"), ("revision-table-grant", "media_revision_table_acl"),
    ("revision-grant-option", "media_revision_column_acl"), ("revision-extra-column", "media_revision_columns"),
    ("revision-rls", "media_revision_table"),
    *(("supervisor-extra-" + kind, "media_process_extra_object_capability")
        for kind in ("language", "tablespace", "foreign_server", "foreign_data_wrapper", "large_object")),
    *(("runtime-unbound-" + name, "media_function_privilege") for name in _UNBOUND),
    *(("runtime-bound-revoked-" + name, "media_function_privilege") for name in _BOUND),
    *(("supervisor-approved-revoked-" + name, "media_function_privilege") for name in _SUPERVISOR),
    ("runtime-supervisor-rpc", "media_function_privilege"), ("runtime-unbound-raw", "media_function_acl_set"),
)


def _mutate(actual, defect, administrator, checker):
    supervisor, owner, runtime = checker.SUPERVISOR, checker.OWNER, ROLES[0]
    register = _one(actual["functions"], proname="media_process_owner_register")
    if defect == "old-default-expression":
        row = _one(actual["functions"], proname="inbox_storage_charge")
        assert "DEFAULT " in row["definition"], "media_process_checker_old_defaults_missing"
        row["definition"] = row["definition"].replace("DEFAULT ", "DEFAULT 1 + ", 1)
    elif defect == "old-default-count":
        _one(actual["functions"], proname="inbox_storage_charge")["argument_defaults"] = 7
    elif defect in {"old-walker-mode", "old-walker-output-type"}:
        row = _one(actual["functions"], proname="storage_json_walk_v1")
        if defect == "old-walker-mode":
            row["argument_modes"][-1] = "o"
        else:
            row["all_argument_types"][-1] = "pg_catalog.int8"
    elif defect in {"register-native-birth-namespace", "register-native-birth-width"}:
        register["argument_types"][-1] = "synthetic.numeric" if defect.endswith("namespace") else "pg_catalog.int8"
    elif defect == "new-argument-modes":
        register["argument_modes"] = ["i"] * len(register["argument_types"])
    elif defect == "new-default-count":
        register["argument_defaults"] = 1
    elif defect == "new-return-namespace":
        register["return_type_identity"] = "synthetic.jsonb"
    elif defect == "new-search-path":
        register["proconfig"] = ["search_path=public,pg_catalog"]
    elif defect == "new-public-execute":
        register["public_execute"] = True
    elif defect == "new-kind":
        register["kind"] = "p"
    elif defect in {"protected-definer", "equal-invoker"}:
        name = "media_process_protected_guard" if defect == "protected-definer" else "media_process_equal_guard"
        _one(actual["functions"], proname=name)["prosecdef"] = defect == "protected-definer"
    elif defect in {"process-force-rls", "process-rls", "process-owner"}:
        row = _one(actual["tables"], relname="media_process_owners")
        if defect == "process-owner":
            row["owner"] = "synthetic_wrong_owner"
        else:
            row["relforcerowsecurity" if defect == "process-force-rls" else "relrowsecurity"] = False
    elif defect in {"process-unlogged", "process-relation-kind"}:
        row = _one(actual["table_storage"], relname="media_receive_ownership")
        row["persistence" if defect == "process-unlogged" else "kind"] = "u" if defect == "process-unlogged" else "v"
    elif defect == "process-check":
        _one(actual["constraints"], relname="media_process_owners", conname="ck_media_process_owner")["definition"] = "CHECK (true)"
    elif defect in {"process-fk-schema", "process-fk-immediate", "process-fk-unvalidated"}:
        row = _one(actual["constraints"], relname="media_receive_ownership", conname="fk_media_receive_owner_upload")
        if defect == "process-fk-schema":
            row["referenced_schema"] = "synthetic"
        elif defect == "process-fk-immediate":
            row["condeferrable"], row["condeferred"] = False, False
        else:
            row["convalidated"] = False
    elif defect in {"process-trigger-immediate", "process-trigger-when", "process-trigger-disabled"}:
        row = _one(actual["triggers"], relname="media_receive_controls", tgname="media_process_equal_guard")
        if defect == "process-trigger-immediate":
            row["tgdeferrable"], row["tginitdeferred"] = False, False
        elif defect == "process-trigger-when":
            row["definition"] += " WHEN (false)"
        else:
            row["enabled"] = "D"
    elif defect in {"process-policy-public", "process-policy-filter"}:
        row = _one(actual["policies"], tablename="media_process_owners", policyname="media_process_owner")
        row["roles" if defect == "process-policy-public" else "qual"] = ["public"] if defect == "process-policy-public" else "false"
    elif defect in {"process-numeric-column", "process-nullable-column"}:
        row = _one(actual["columns"], relname="media_process_owners", attname="native_birth")
        row["datatype" if defect == "process-numeric-column" else "attnotnull"] = "numeric(18,0)" if defect == "process-numeric-column" else False
    elif defect == "process-index":
        _one(actual["indexes"], tablename="media_receive_ownership", indexname="ix_media_receive_owner_discovery")["indexdef"] += " WHERE false"
    elif defect in {"supervisor-login", "supervisor-inherit", "supervisor-member", "supervisor-has-members"}:
        field = {"supervisor-login": "rolcanlogin", "supervisor-inherit": "rolinherit",
            "supervisor-member": "member_of_role", "supervisor-has-members": "has_members"}[defect]
        _one(actual["role_state"], rolname=supervisor)[field] = True
    elif defect == "supervisor-ownership-boundary":
        _one(actual["ownership_boundary"], role=supervisor)["unexpected_owned_objects"] = 1
    elif defect == "supervisor-object-ownership":
        _one(actual["principal_ownership"], rolname=supervisor)["owns_relation"] = True
    elif defect in {"supervisor-table-effective", "owner-old-delete", "owner-new-delete-revoked"}:
        role, table, privilege, allowed = (supervisor, "media_process_owners", "SELECT", True)
        if defect == "owner-old-delete":
            role, table, privilege = owner, "media_uploads", "DELETE"
        elif defect == "owner-new-delete-revoked":
            role, table, privilege, allowed = owner, "media_receive_ownership", "DELETE", False
        _one(actual["privileges"], role=role, table=table, privilege=privilege)["allowed"] = allowed
    elif defect == "supervisor-column-effective":
        _one(actual["column_privileges"], role=supervisor, table="media_process_owners", column="secret_verifier", privilege="SELECT")["allowed"] = True
    elif defect == "supervisor-table-raw":
        actual["table_acls"].append({"relname": "media_process_owners", "grantee": supervisor, "grantor": administrator,
            "privilege_type": "SELECT", "is_grantable": False})
    elif defect == "supervisor-column-raw":
        actual["column_acls"].append({"relname": "media_process_owners", "attname": "secret_verifier",
            "grantee": supervisor, "grantor": administrator, "privilege_type": "SELECT", "is_grantable": False})
    elif defect in {"supervisor-old-rpc-effective", "supervisor-private-rpc", "runtime-supervisor-rpc"}:
        role, name = (supervisor, "media_receive_claim")
        if defect == "supervisor-private-rpc":
            name = "media_process_auth"
        elif defect == "runtime-supervisor-rpc":
            role, name = runtime, "media_process_domain_activate"
        _one(actual["function_privileges"], role=role, proname=name)["allowed"] = True
    elif defect.startswith("runtime-unbound-") and defect != "runtime-unbound-raw":
        _one(actual["function_privileges"], role=runtime, proname=defect.removeprefix("runtime-unbound-"))["allowed"] = True
    elif defect.startswith("runtime-bound-revoked-"):
        _one(actual["function_privileges"], role=runtime, proname=defect.removeprefix("runtime-bound-revoked-"))["allowed"] = False
    elif defect.startswith("supervisor-approved-revoked-"):
        _one(actual["function_privileges"], role=supervisor, proname=defect.removeprefix("supervisor-approved-revoked-"))["allowed"] = False
    elif defect in {"supervisor-old-rpc-raw", "runtime-unbound-raw"}:
        function = _one(actual["functions"], proname="media_receive_claim")
        actual["function_acls"].append({"proname": function["proname"], "identity_arguments": function["identity_arguments"],
            "grantee": supervisor if defect == "supervisor-old-rpc-raw" else runtime, "grantor": owner,
            "privilege_type": "EXECUTE", "is_grantable": False})
    elif defect == "supervisor-function-grant-option":
        _one(actual["function_acls"], proname="media_process_owner_register", grantee=supervisor)["is_grantable"] = True
    elif defect in {"supervisor-sequence", "supervisor-sequence-coverage"}:
        matrix = [{"role": role, "schema": "synthetic", "object": "owned_sequence", "privilege": privilege,
            "allowed": role == supervisor and privilege == "USAGE" and defect == "supervisor-sequence"}
            for role in checker.PRINCIPALS for privilege in ("SELECT", "UPDATE", "USAGE")]
        actual["principal_sequence_privileges"].extend(matrix[:-1] if defect.endswith("coverage") else matrix)
    elif defect == "supervisor-parameter":
        actual["parameter_acls"].append({"parameter_name": "session_replication_role", "grantee": supervisor,
            "grantor": administrator, "privilege_type": "SET", "is_grantable": False})
    elif defect == "supervisor-default-acl":
        actual["principal_default_acls"].append({"owner": administrator, "schema": "public", "object_type": "r",
            "grantee": supervisor, "grantor": administrator, "privilege_type": "SELECT", "is_grantable": False})
    elif defect in {"supervisor-foreign-table", "supervisor-foreign-column"}:
        group = "principal_table_privileges" if defect.endswith("table") else "principal_column_privileges"
        fields = {"role": supervisor, "schema": "public", "object": "user_sessions", "privilege": "SELECT"}
        if defect.endswith("column"):
            fields["column"] = "user_id"
        _one(actual[group], **fields)["allowed"] = True
    elif defect == "supervisor-foreign-rpc":
        actual["principal_function_privileges"].extend({"role": role, "schema": "synthetic", "proname": "foreign_rpc",
            "identity_arguments": "", "prosecdef": True, "return_type_identity": "pg_catalog.jsonb", "owner": administrator,
            "source_sha256": "0" * 64, "language": "plpgsql", "kind": "f", "allowed": role == supervisor}
            for role in checker.PRINCIPALS)
    elif defect == "supervisor-foreign-schema":
        actual["principal_schema_privileges"].extend({"role": role, "schema": "synthetic", "can_create": False,
            "can_use": role == supervisor} for role in checker.PRINCIPALS)
    elif defect == "supervisor-foreign-raw":
        actual["principal_object_acls"].append({"kind": "function", "schema": "synthetic", "object": "foreign_rpc",
            "column_name": "", "object_owner": administrator, "grantee": supervisor, "grantor": administrator,
            "privilege_type": "EXECUTE", "is_grantable": False})
    elif defect == "supervisor-schema-grant-option":
        _one(actual["principal_object_acls"], kind="schema", schema="public", grantee=supervisor)["is_grantable"] = True
    elif defect.startswith("supervisor-extra-"):
        actual["principal_extra_acls"].append({"kind": defect.removeprefix("supervisor-extra-"), "object": "synthetic",
            "grantee": supervisor, "grantor": administrator, "privilege_type": "USAGE", "is_grantable": False})
    elif defect.startswith("revision-"):
        revision = actual["revision_protections"]
        if defect == "revision-revoke":
            revision["column_acls"] = []
        elif defect == "revision-table-grant":
            revision["table_acls"].append({"grantee": supervisor, "grantor": administrator,
                "privilege_type": "SELECT", "is_grantable": False})
        elif defect == "revision-grant-option":
            revision["column_acls"][0]["is_grantable"] = True
        elif defect == "revision-extra-column":
            revision["columns"].append({"attname": "synthetic_extra"})
        else:
            assert defect == "revision-rls"
            revision["table"][0]["relrowsecurity"] = True
    else:
        raise AssertionError("media_process_checker_unknown_synthetic_defect")


def _historical_defect(actual, table, group):
    if group == "tables":
        _one(actual[group], relname=table)["relforcerowsecurity"] = False
    elif group == "constraints":
        _first(actual[group], relname=table, kind="c")["definition"] = "CHECK (true)"
    elif group == "triggers":
        _first(actual[group], relname=table)["enabled"] = "D"
    elif group == "policies":
        _first(actual[group], tablename=table)["qual"] = "false"
    elif group == "indexes":
        _first(actual[group], tablename=table)["indexdef"] += " WHERE false"
    else:
        assert group == "columns"
        row = _first(actual[group], relname=table)
        row["attnotnull"] = not row["attnotnull"]


async def test_actual_0030_catalogue_and_python_only_named_defects_preserve_all_98_tables(process_scratch, modules):
    checker, fixture = modules.checker, process_scratch
    assert checker.PINS_APPROVED is True, "media_process_checker_requires_root_approved_literal_pins"
    before = await _snapshot(fixture)
    assert before["head"] == "0030" and len(before["rows"]) == 98
    async with fixture.admin.connect() as connection, connection.begin():
        await connection.execute(sa.text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY"))
        await connection.execute(sa.text("SET LOCAL statement_timeout='5s'"))
        await connection.execute(sa.text("SET LOCAL lock_timeout='1s'"))
        administrator = await connection.scalar(sa.text("SELECT current_user"))
        raw = await connection.get_raw_connection()
        driver = raw.driver_connection
        assert driver.is_in_transaction()
        marker = await driver.fetchrow("SELECT current_database() AS name,shobj_description(oid,'pg_database') AS marker "
            "FROM pg_database WHERE datname=current_database()")
        assert (marker["name"], marker["marker"]) == (fixture.database, fixture.marker)
        actual = await checker.storage_protections(driver, ROLES)
        assert len(_GROUPS) == 31 and set(actual) == _GROUPS
        result = _validate(modules, actual, administrator)
        assert result["schema_head"] == "0030" and result["tables"] == 19 and result["functions"] == 59
        assert result["supervisor_login"] is False
        assert {row["relname"] for row in actual["tables"]} >= set(_PROCESS)
        for name in _UNBOUND:
            assert _one(actual["function_privileges"], role=ROLES[0], proname=name)["allowed"] is False
        for role, names in ((ROLES[0], _BOUND), (checker.SUPERVISOR, _SUPERVISOR)):
            for name in names:
                assert _one(actual["function_privileges"], role=role, proname=name)["allowed"] is True
        original = _digest(actual)
        names = [row["proname"] for row in actual["functions"]]
        assert len(names) == len(set(names)) == 59
        previous = {row["header"]["proname"] for row in checker.PREVIOUS_PINS["functions"]}
        assert len(previous) == 43 and len(set(names) - previous) == 16
        completed = []
        for name in names:
            for kind, code in (("body", "media_function_body"), ("header", "media_function_header")):
                defect = ("previous-" if name in previous else "process-") + kind + ":" + name
                changed = deepcopy(actual)
                _function_defect(changed, name, kind)
                assert _digest(changed) != original, defect
                _reject(modules, changed, administrator, code, case=defect)
                assert _digest(actual) == original, defect
                completed.append(defect)
        for defect, code in _CASES:
            changed = deepcopy(actual)
            _mutate(changed, defect, administrator, checker)
            assert _digest(changed) != original, defect
            _reject(modules, changed, administrator, code, case=defect)
            assert _digest(actual) == original, defect
            completed.append(defect)
        for table in ("inbox_storage_births", "media_uploads"):
            for group, code in (("tables", "media_table_rls"), ("constraints", "media_catalog_constraints"),
                    ("triggers", "media_catalog_triggers"), ("policies", "media_catalog_policies"),
                    ("indexes", "media_catalog_indexes"), ("columns", "media_catalog_columns")):
                defect = "historical:" + table + ":" + group
                changed = deepcopy(actual)
                _historical_defect(changed, table, group)
                assert _digest(changed) != original, defect
                _reject(modules, changed, administrator, code, case=defect)
                assert _digest(actual) == original, defect
                completed.append(defect)
        assert len(completed) == len(set(completed)) == 118 + len(_CASES) + 12
        assert await driver.fetchval("SHOW transaction_read_only") == "on"
        assert await driver.fetchval("SHOW transaction_isolation") == "repeatable read"
        assert _validate(modules, actual, administrator) == result
    assert await _snapshot(fixture) == before


class _Unreadable:
    def __iter__(self):
        raise AssertionError("approval_rejection_read_actual_catalogue")


def test_pure_unapproved_isolated_module_rejects_before_catalogue_or_normalizer(modules, monkeypatch):
    checker = modules.checker
    monkeypatch.setattr(checker, "PINS_APPROVED", False)

    def forbidden(*args):
        raise AssertionError("approval_rejection_called_normalizer")

    with pytest.raises(checker.StorageValidationError) as error:
        checker.validate_storage_protections(_Unreadable(), "synthetic_admin", ROLES, normalize_check=forbidden)
    assert error.value.args == ("media_process_catalog_pins_not_approved",)
    assert error.value.__cause__ is None


class _CatalogueReached(Exception):
    pass


class _GuardConnection:
    def __init__(self, *, active=True, isolation="repeatable read", readonly="on", heads=("0030",)):
        self.active, self.isolation, self.readonly, self.heads = active, isolation, readonly, heads
        self.calls = []

    def is_in_transaction(self):
        return self.active

    async def fetchval(self, statement, *parameters):
        self.calls.append(statement)
        if statement == "SHOW transaction_isolation":
            return self.isolation
        if statement == "SHOW transaction_read_only":
            return self.readonly
        if "SELECT count(*) FROM pg_class" in statement:
            raise _CatalogueReached
        raise AssertionError("unexpected_sql_before_catalogue_guard")

    async def fetch(self, statement, *parameters):
        self.calls.append(statement)
        if statement == "SELECT version_num FROM public.alembic_version ORDER BY version_num":
            return [{"version_num": head} for head in self.heads]
        raise AssertionError("unexpected_sql_before_catalogue_guard")


@pytest.mark.parametrize("settings", [
    {"active": False}, {"active": 1}, {"isolation": "read committed"},
    {"readonly": "off"}, {"isolation": "serializable", "readonly": "off"},
])
async def test_pure_collector_rejects_unstable_or_writable_snapshot_before_catalogue_queries(modules, settings):
    connection = _GuardConnection(**settings)
    with pytest.raises(modules.checker.StorageValidationError) as error:
        await modules.checker.storage_protections(connection, ROLES)
    assert error.value.args == ("media_process_catalog_snapshot_required",)
    assert all(statement.startswith("SHOW ") for statement in connection.calls)


@pytest.mark.parametrize("heads", [(), ("0029",), ("0028",), ("head",), ("0030\n",),
    (True,), (None,), (b"0030",), ("0030", "0030"), ("0030", "0029")])
async def test_pure_collector_requires_one_exact_0030_head_before_catalogue_queries(modules, heads):
    connection = _GuardConnection(heads=heads)
    with pytest.raises(modules.checker.StorageValidationError) as error:
        await modules.checker.storage_protections(connection, ROLES)
    assert error.value.args == ("media_process_catalog_schema_head",)
    assert len(connection.calls) == 3


@pytest.mark.parametrize("isolation", ["repeatable read", "serializable"])
async def test_pure_exact_0030_readonly_snapshot_reaches_catalogue_collection_without_approval_patch(modules, isolation):
    connection = _GuardConnection(isolation=isolation)
    with pytest.raises(_CatalogueReached):
        await modules.checker.storage_protections(connection, ROLES)
    assert len(connection.calls) == 4


@pytest.mark.parametrize("actual", [None, True, [], {}, {"schema_head": "0030"}, "synthetic_private_shape"])
def test_pure_malformed_catalogue_has_fixed_failure_with_root_approved_literal_pins(modules, actual):
    assert modules.checker.PINS_APPROVED is True, "media_process_checker_requires_root_approved_literal_pins"
    _reject(modules, actual, "synthetic_admin", "media_catalog_shape")
