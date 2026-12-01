"""Independent0029 catalogue and source arithmetic for backup/restore.

No migration/current authority SQL is imported. Literal pins originate in a
root-captured schema-only catalogue and remain fail-closed until reviewed.
This checker never reads/returns plaintext, ciphertext, object keys or cookies.
"""
from datetime import datetime, timedelta, timezone
import hashlib
import json
import re
from uuid import UUID

from inbox_storage_0028_catalog import (FUNCTION_DEFINITIONS as OLD_DEFINITIONS,
    CONSTRAINTS as OLD_CONSTRAINTS, TRIGGERS as OLD_TRIGGERS, INDEXES as OLD_INDEXES, COLUMNS as OLD_COLUMNS)
from media_storage_0029_catalog import CATALOG_PINS, PINS_APPROVED


OWNER = "messenger_media_storage_owner"
MAINTENANCE = "messenger_media_maintenance"
OLD_TABLES = ("media_resource_usage", "inbox_storage_births", "inbox_storage_receipt_charges", "storage_cleanup_transitions")
MEDIA_TABLES = ("media_uploads", "media_blobs", "media_scan_jobs", "media_metadata_slots",
    "media_storage_admissions", "media_storage_allocations", "media_storage_measurements", "media_source_usage",
    "media_tenant_usage", "media_account_usage", "media_receive_controls", "media_receive_sessions")
TABLES = (*OLD_TABLES, *MEDIA_TABLES)
CODECS = ("storage_json_quote_v1", "storage_json_walk_v1", "storage_canonical_json_v1", "inbox_change_metadata_v1")
SOURCE_TABLES = ("inbox_notes", "inbox_note_revisions", "inbox_note_mentions", "inbox_read_markers",
    "inbox_mention_receipts", "inbox_labels", "inbox_saved_replies", "inbox_saved_reply_revisions", "inbox_changes")
OLD_READ = (*SOURCE_TABLES, "inbox_resource_usage", "billing_subscriptions", "billing_periods")
LOCK_TABLES = ("messenger_accounts", "conversations", "memberships")
RUNTIME_FUNCTIONS = ("inbox_storage_prepare", "inbox_storage_charge", "media_scope_resolve", "media_intent_replay",
    "media_intent_create", "media_commit_replay", "media_receive_claim", "media_receive_release", "media_bytes_commit",
    "media_metadata_get", "media_metadata_list", "media_delete_replay", "media_delete")
MAINTENANCE_FUNCTIONS = ("media_expire_account", "media_purge_account")
DIMENSIONS = ("payload_reserved", "payload_retained", "metadata_reserved", "metadata_retained", "objects", "pending", "jobs", "receives")
SLOTS = {1, 2, 3, 4, 5, 21, 22, 23}
TABLE_PRIVILEGES = ("SELECT", "INSERT", "UPDATE", "DELETE", "TRUNCATE", "REFERENCES", "TRIGGER")
ALL_TABLE_PRIVILEGES = (*TABLE_PRIVILEGES, "MAINTAIN")
COLUMN_PRIVILEGES = ("SELECT", "INSERT", "UPDATE", "REFERENCES")
COUNTERS = ("notes", "revisions", "mentions", "markers", "labels", "saved_replies", "changes")
# Literal LF-normalized body snapshots of pre-existing0019/0020 PUBLIC INVOKER
# trigger functions. They cannot be called as RPC or bound without TRIGGER/DDL
# rights. These pins require root's actual catalogue confirmation before approval.
LEGACY_PUBLIC_TRIGGER_BODIES = {
    "billing_catalog_immutable": "2870f963c52d2bc0f051debb6a61914b7e07fb3d0bdb3b24342ade9a8241047b",
    "usage_billing_period_immutable": "0f979f0c0002bc908daf6075d29e6190cd5c2f905c8c6674bced76ce8ffd165f",
    "billing_change_immutable": "59177afbdb004988dd42d625298f24f588db8b20cc6c2e3b42dd6002e499e78e",
    "billing_payment_evidence_immutable": "e79299c26b885259e28d1ade1af4fa1d9b37c5e2633479f2b9ae587c6c02a4e9",
    "billing_payment_attempt_guard": "fba61fd8e842af015d9f004e5de68ed1814488b2880b3af393a0cf9a48290d4d",
    "billing_fake_object_guard": "4b7e6a80df14072581286696347921ee8ef0993cf8eedf18825b0b0aa2f5f110",
    "billing_fake_event_guard": "d2be4a83216b14b01efb65d14924b708457cfc5f6296fdd39dfec60b01ff6c10",
    "billing_payment_raw_guard": "1af26b427fea27b01c3489d707bd4bd2741ff05af9d4d1910a7da5926a657040",
}


class StorageValidationError(ValueError):
    """Fixed safe diagnostic code; no private source values in messages."""


def _require(condition, code):
    if not condition:
        raise StorageValidationError(code)


def _hash(value):
    _require(isinstance(value, str), "media_catalog_text_shape")
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def _encoded(value):
    return json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":"), allow_nan=False)


def _roles(restricted_roles):
    roles = [*restricted_roles, "messenger_inbox_maintenance", "messenger_inbox_realtime_maintenance", MAINTENANCE, OWNER]
    _require(len(restricted_roles) == 4 and restricted_roles[0] == "messenger_runtime"
        and len(roles) == len(set(roles)), "media_checker_roles_invalid")
    return roles


def _unique(rows, fields, code):
    _require(isinstance(rows, list), code)
    keys = [tuple(row[field] for field in fields) for row in rows]
    _require(len(keys) == len(set(keys)), code)
    return set(keys)


def _same_rows(actual, expected, fields, code):
    _require(_unique(actual, fields, code) == _unique(expected, fields, code), code)
    _require(sorted(map(_encoded, actual)) == sorted(map(_encoded, expected)), code)


def _table_allowed(role, table, privilege):
    return role == OWNER and (privilege == "SELECT" and table in {*TABLES, *OLD_READ, *LOCK_TABLES}
        or privilege == "INSERT" and table in {*TABLES, "inbox_resource_usage"}
        or privilege == "UPDATE" and table in TABLES)


def _column_allowed(role, table, column, privilege):
    return _table_allowed(role, table, privilege) or role == OWNER and privilege == "UPDATE" and (
        table == "inbox_resource_usage" and column in {*COUNTERS, "retained_content_bytes", "updated_at"}
        or table in {*LOCK_TABLES, "billing_subscriptions", "billing_periods"} and column == "id")


def _function_allowed(role, name):
    return role == OWNER or role == "messenger_runtime" and name in RUNTIME_FUNCTIONS or role == MAINTENANCE and name in MAINTENANCE_FUNCTIONS


def validate_storage_protections(actual, administrator, restricted_roles, *, normalize_check, maintenance_login=False):
    """Validate head0029 only. ``normalize_check`` must be the reviewed Boolean-tree parser.

    ``maintenance_login`` is the explicit expected provisioned state; neither
    value grants membership, ownership or data capability. Owner always NOLOGIN.
    No pin is calculated from current migration/authority source at validation.
    """
    _require(PINS_APPROVED is True, "media_catalog_pins_not_approved")
    _require(type(maintenance_login) is bool, "media_maintenance_login_expectation")
    roles = _roles(restricted_roles)
    _require(administrator not in roles and callable(normalize_check), "media_checker_roles_invalid")
    required = {"schema_head", "tables", "functions", "triggers", "policies", "constraints", "indexes", "columns",
        "privileges", "column_privileges", "function_privileges", "role_state", "function_acls", "table_acls",
        "column_acls", "default_acls", "schema_acls", "nonpublic_owner_acls", "principal_table_privileges",
        "principal_column_privileges", "principal_function_privileges", "principal_schema_privileges",
        "principal_default_acls", "principal_object_acls", "principal_ownership", "revision_protections",
        "table_storage", "parameter_acls", "ownership_boundary"}
    _require(isinstance(actual, dict) and set(actual) == required and actual["schema_head"] == "0029", "media_catalog_shape")
    shapes = {
        "role_state": "rolname rolcanlogin rolsuper rolcreatedb rolcreaterole rolinherit rolreplication rolbypassrls member_of_role has_members owns_table owns_namespace owns_database owns_foreign_function owns_default_acl schema_create",
        "privileges": "role table privilege allowed", "column_privileges": "role table column privilege allowed",
        "function_privileges": "role proname identity_arguments allowed", "function_acls": "proname identity_arguments grantee grantor privilege_type is_grantable",
        "table_acls": "relname grantee grantor privilege_type is_grantable", "column_acls": "relname attname grantee grantor privilege_type is_grantable",
        "schema_acls": "nspname grantor privilege_type is_grantable",
        "principal_table_privileges": "role schema object privilege allowed", "principal_column_privileges": "role schema object column privilege allowed",
        "principal_function_privileges": "role schema proname identity_arguments prosecdef return_type_identity owner source_sha256 language kind allowed", "principal_schema_privileges": "role schema can_create can_use",
        "principal_object_acls": "kind schema object column_name object_owner grantee grantor privilege_type is_grantable",
        "principal_ownership": "rolname owns_relation owns_schema owns_database function_count",
        "ownership_boundary": "role unexpected_owned_objects", "table_storage": "relname kind persistence"}
    for group, shape in shapes.items():
        _require(isinstance(actual[group], list) and all(isinstance(row, dict) and set(row) == set(shape.split()) for row in actual[group]), "media_catalog_row_shape_" + group)
    counts = {"tables": 16, "functions": 43, "triggers": 60, "policies": 31, "constraints": 240, "indexes": 33, "columns": 184}
    for group, count in counts.items():
        _require(len(actual[group]) == count == len(CATALOG_PINS[group]), "media_catalog_count_" + group)
    tables = []
    for row in actual["tables"]:
        _require(row["owner"] == administrator, "media_table_owner")
        tables.append({key: value for key, value in row.items() if key != "owner"})
    _same_rows(tables, CATALOG_PINS["tables"], ("relname",), "media_table_catalog")
    _require({row["relname"] for row in tables} == set(TABLES), "media_table_catalog")
    _same_rows(actual["table_storage"], [{"relname": table, "kind": "r", "persistence": "p"} for table in TABLES],
        ("relname",), "media_relation_durability")
    _require(actual["parameter_acls"] == [], "media_parameter_capability")
    _same_rows(actual["ownership_boundary"], [{"role": role, "unexpected_owned_objects": 0} for role in roles],
        ("role",), "media_unexpected_owned_capability")
    functions = actual["functions"]
    _unique(functions, ("proname", "identity_arguments"), "media_function_duplicate")
    pins = {row["header"]["proname"]: row for row in CATALOG_PINS["functions"]}
    _require({row["proname"] for row in functions} == set(pins), "media_function_set")
    for row in functions:
        pin = pins[row["proname"]]
        _require({key: value for key, value in row.items() if key not in {"source", "definition"}} == pin["header"], "media_function_header")
        _require(_hash(row["source"]) == pin["source_sha256"] and _hash(row["definition"]) == pin["definition_sha256"], "media_function_body")
        body = re.search(r"\bAS\s+(\$[A-Za-z0-9_]*\$)(.*?)\1", row["definition"], re.IGNORECASE | re.DOTALL)
        _require(bool(body) and body.group(2) == row["source"], "media_function_source_mismatch")
        _require(not re.search(r"\bEXECUTE\b|\bpg_temp\b", row["source"], re.IGNORECASE), "media_function_dynamic_sql")
        if row["proname"] in OLD_DEFINITIONS:
            _require(_hash(row["definition"]) == OLD_DEFINITIONS[row["proname"]], "media_previous_function_changed")
    for group, fields in (("triggers", ("relname", "tgname")), ("policies", ("tablename", "policyname")),
        ("indexes", ("tablename", "indexname")), ("columns", ("relname", "attnum"))):
        _same_rows(actual[group], CATALOG_PINS[group], fields, "media_catalog_" + group)
    constraints = [{**row, "definition": normalize_check(row["definition"]) if row["kind"] == "c" else row["definition"]}
        for row in actual["constraints"]]
    expected_constraints = [{**row, "definition": normalize_check(row["definition"]) if row["kind"] == "c" else row["definition"]}
        for row in CATALOG_PINS["constraints"]]
    _same_rows(constraints, expected_constraints, ("relname", "conname"), "media_catalog_constraints")
    # Additional independent0028 pins: the one explicitly replaced CHECK is
    # verified above against0029; no synthetic backwards projection is made.
    for row in actual["constraints"]:
        key = row["relname"] + ":" + row["conname"]
        if key in OLD_CONSTRAINTS and key != "media_resource_usage:ck_media_resource_bounds":
            value = [row["kind"], row["condeferrable"], row["condeferred"], row["convalidated"],
                normalize_check(row["definition"]) if row["kind"] == "c" else row["definition"]]
            _require(_hash(_encoded(value)) == OLD_CONSTRAINTS[key], "media_previous_constraint_changed")
    for row in actual["triggers"]:
        key = row["relname"] + ":" + row["tgname"]
        if key in OLD_TRIGGERS:
            _require(_hash(row["definition"]) == OLD_TRIGGERS[key], "media_previous_trigger_changed")
    for row in actual["indexes"]:
        key = row["tablename"] + ":" + row["indexname"]
        if key in OLD_INDEXES:
            _require(_hash(row["indexdef"]) == OLD_INDEXES[key], "media_previous_index_changed")
    for table, digest in OLD_COLUMNS.items():
        _require(_hash(_encoded([row for row in actual["columns"] if row["relname"] == table])) == digest, "media_previous_columns_changed")

    _require(_unique(actual["role_state"], ("rolname",), "media_role_duplicate") == {(role,) for role in roles}, "media_role_set")
    for row in actual["role_state"]:
        _require(type(row["rolcanlogin"]) is bool and all(value is False for key, value in row.items() if key not in {"rolname", "rolcanlogin"}), "media_role_capability")
        if row["rolname"] == OWNER:
            _require(row["rolcanlogin"] is False, "media_owner_login")
        if row["rolname"] == MAINTENANCE:
            _require(row["rolcanlogin"] is maintenance_login, "media_maintenance_login")
    _validate_effective_privileges(actual, roles, pins, administrator)
    _validate_raw_acls(actual, administrator, roles, pins)
    _validate_revision_protections(actual["revision_protections"], administrator, roles)
    maintenance = next(row for row in actual["role_state"] if row["rolname"] == MAINTENANCE)
    return {"schema_head": "0029", **counts, "maintenance_login": maintenance["rolcanlogin"]}


def _validate_revision_protections(actual, administrator, roles):
    """Explicit post-freeze delta; no change to16table/43function literal pins."""
    _require(isinstance(actual, dict) and set(actual) == {"table", "columns", "table_acls", "column_acls",
        "table_privileges", "column_privileges"}, "media_revision_catalog_shape")
    _require(actual["table"] == [{"owner": administrator, "kind": "r", "persistence": "p",
        "relrowsecurity": False, "relforcerowsecurity": False}], "media_revision_table")
    _require(actual["columns"] == [{"attname": "version_num"}], "media_revision_columns")
    expected_table = [{"grantee": administrator, "grantor": administrator, "privilege_type": privilege,
        "is_grantable": False} for privilege in ALL_TABLE_PRIVILEGES]
    _same_rows(actual["table_acls"], expected_table, ("grantee", "privilege_type"), "media_revision_table_acl")
    _require(actual["column_acls"] == [{"attname": "version_num", "grantee": "messenger_runtime", "grantor": administrator,
        "privilege_type": "SELECT", "is_grantable": False}], "media_revision_column_acl")
    expected_table_privileges = [{"role": role, "privilege": privilege, "allowed": False}
        for role in roles for privilege in ALL_TABLE_PRIVILEGES]
    expected_column_privileges = [{"role": role, "attname": "version_num", "privilege": privilege,
        "allowed": role == "messenger_runtime" and privilege == "SELECT"} for role in roles for privilege in COLUMN_PRIVILEGES]
    _same_rows(actual["table_privileges"], expected_table_privileges, ("role", "privilege"), "media_revision_table_privilege")
    _same_rows(actual["column_privileges"], expected_column_privileges, ("role", "attname", "privilege"), "media_revision_column_privilege")


def _validate_effective_privileges(actual, roles, pins, administrator):
    privileges = actual["privileges"]
    _unique(privileges, ("role", "table", "privilege"), "media_table_privilege_duplicate")
    expected = {(role, table, privilege) for role in roles if role != OWNER for table in TABLES for privilege in TABLE_PRIVILEGES}
    _require({(r["role"], r["table"], r["privilege"]) for r in privileges if r["role"] != OWNER} == expected, "media_table_privilege_coverage")
    owner_tables = {r["table"] for r in privileges if r["role"] == OWNER}
    _require({*TABLES, *OLD_READ, *LOCK_TABLES} <= owner_tables, "media_owner_table_coverage")
    _require(sum(r["role"] == OWNER for r in privileges) == len(owner_tables) * len(TABLE_PRIVILEGES), "media_owner_table_coverage")
    for row in privileges:
        _require(row["role"] in roles and row["privilege"] in TABLE_PRIVILEGES
            and row["allowed"] is _table_allowed(row["role"], row["table"], row["privilege"]), "media_table_privilege")
    columns = actual["column_privileges"]
    _unique(columns, ("role", "table", "column", "privilege"), "media_column_privilege_duplicate")
    protected_columns = {(r["relname"], r["attname"]) for r in actual["columns"]}
    required_columns = {(role, table, column, privilege) for role in roles for table, column in protected_columns for privilege in COLUMN_PRIVILEGES}
    _require(required_columns <= {(r["role"], r["table"], r["column"], r["privilege"]) for r in columns}, "media_column_privilege_coverage")
    for row in columns:
        _require(row["role"] in roles and row["privilege"] in COLUMN_PRIVILEGES and row["allowed"] is
            _column_allowed(row["role"], row["table"], row["column"], row["privilege"]), "media_column_privilege")
    expected_functions = {(role, name, pin["header"]["identity_arguments"]) for role in roles for name, pin in pins.items()}
    _require(_unique(actual["function_privileges"], ("role", "proname", "identity_arguments"), "media_function_privilege_duplicate") == expected_functions, "media_function_privilege_coverage")
    for row in actual["function_privileges"]:
        _require(row["allowed"] is _function_allowed(row["role"], row["proname"]), "media_function_privilege")

    # Owner/maintenance are additionally checked across every user namespace,
    # including effective PUBLIC grants, not merely direct protected-table ACLs.
    for group, is_column in (("principal_table_privileges", False), ("principal_column_privileges", True)):
        rows = actual[group]
        fields = ("role", "schema", "object", "column", "privilege") if is_column else ("role", "schema", "object", "privilege")
        _unique(rows, fields, "media_principal_privilege_duplicate")
        if is_column:
            objects = {(r["schema"], r["object"], r["column"]) for r in rows}
            expected_keys = {(role, schema, table, column, privilege) for role in (OWNER, MAINTENANCE)
                for schema, table, column in objects for privilege in COLUMN_PRIVILEGES}
        else:
            objects = {(r["schema"], r["object"]) for r in rows}
            expected_keys = {(role, schema, table, privilege) for role in (OWNER, MAINTENANCE)
                for schema, table in objects for privilege in ALL_TABLE_PRIVILEGES}
        _require({tuple(row[field] for field in fields) for row in rows} == expected_keys, "media_principal_privilege_matrix")
        for role in (OWNER, MAINTENANCE):
            _require(all(any(r["role"] == role and r["schema"] == "public" and r["object"] == table for r in rows) for table in TABLES), "media_principal_privilege_coverage")
        for row in rows:
            allowed = row["schema"] == "public" and (_column_allowed(row["role"], row["object"], row["column"], row["privilege"])
                if is_column else _table_allowed(row["role"], row["object"], row["privilege"]))
            _require(row["role"] in {OWNER, MAINTENANCE} and row["allowed"] is allowed, "media_principal_effective_data")
    schemas = actual["principal_schema_privileges"]
    _unique(schemas, ("role", "schema"), "media_principal_schema_duplicate")
    _require({(r["role"], r["schema"]) for r in schemas} == {(role, schema) for role in (OWNER, MAINTENANCE)
        for schema in {r["schema"] for r in schemas}}, "media_principal_schema_matrix")
    _require(all(any(r["role"] == role and r["schema"] == "public" for r in schemas) for role in (OWNER, MAINTENANCE)), "media_principal_schema_coverage")
    for row in schemas:
        _require(row["role"] in {OWNER, MAINTENANCE} and not row["can_create"] and row["can_use"] is (row["schema"] == "public"), "media_principal_schema")
    functions = actual["principal_function_privileges"]
    _unique(functions, ("role", "schema", "proname", "identity_arguments"), "media_principal_function_duplicate")
    _require({(r["role"], r["schema"], r["proname"], r["identity_arguments"]) for r in functions}
        == {(role, schema, name, args) for role in (OWNER, MAINTENANCE)
            for schema, name, args in {(r["schema"], r["proname"], r["identity_arguments"]) for r in functions}}, "media_principal_function_matrix")
    for role in (OWNER, MAINTENANCE):
        _require(all(any(r["role"] == role and r["schema"] == "public" and r["proname"] == name
            and r["identity_arguments"] == pin["header"]["identity_arguments"] for r in functions) for name, pin in pins.items()), "media_principal_function_coverage")
    for row in functions:
        _require(row["role"] in {OWNER, MAINTENANCE}, "media_principal_function_role")
        if row["schema"] == "public" and row["proname"] in pins:
            _require(row["identity_arguments"] == pins[row["proname"]]["header"]["identity_arguments"]
                and row["return_type_identity"] == pins[row["proname"]]["header"]["return_type_identity"]
                and row["owner"] == OWNER and row["prosecdef"] is pins[row["proname"]]["header"]["prosecdef"]
                and row["language"] == "plpgsql" and row["kind"] == "f"
                and row["source_sha256"] == pins[row["proname"]]["source_sha256"]
                and row["allowed"] is _function_allowed(row["role"], row["proname"]), "media_principal_function")
        elif row["schema"] == "public" and row["proname"] in LEGACY_PUBLIC_TRIGGER_BODIES and row["allowed"]:
            _require(row["identity_arguments"] == "" and row["prosecdef"] is False and row["return_type_identity"] == "pg_catalog.trigger"
                and row["language"] == "plpgsql" and row["kind"] == "f"
                and row["owner"] == administrator and row["source_sha256"] == LEGACY_PUBLIC_TRIGGER_BODIES[row["proname"]], "media_legacy_trigger_capability")
        else:
            _require(not row["allowed"], "media_unapproved_function_execute")
    _require(_unique(actual["principal_ownership"], ("rolname",), "media_principal_ownership_duplicate") == {(OWNER,), (MAINTENANCE,)}, "media_principal_ownership_coverage")
    for row in actual["principal_ownership"]:
        _require(not row["owns_relation"] and not row["owns_schema"] and not row["owns_database"]
            and row["function_count"] == (43 if row["rolname"] == OWNER else 0), "media_principal_ownership")


def _validate_raw_acls(actual, administrator, roles, pins):
    expected_functions = {(name, OWNER) for name in pins} | {(name, "messenger_runtime") for name in RUNTIME_FUNCTIONS} | {(name, MAINTENANCE) for name in MAINTENANCE_FUNCTIONS}
    _require(_unique(actual["function_acls"], ("proname", "grantee"), "media_function_acl_duplicate") == expected_functions, "media_function_acl_set")
    for row in actual["function_acls"]:
        _require(row["identity_arguments"] == pins[row["proname"]]["header"]["identity_arguments"]
            and row["grantor"] == OWNER and row["privilege_type"] == "EXECUTE" and not row["is_grantable"], "media_function_acl")
    expected_table = {(table, OWNER, privilege) for table in {*TABLES, *OLD_READ, *LOCK_TABLES}
        for privilege in TABLE_PRIVILEGES if _table_allowed(OWNER, table, privilege)}
    seen_table, seen_admin = set(), set()
    _unique(actual["table_acls"], ("relname", "grantee", "privilege_type"), "media_table_acl_duplicate")
    for row in actual["table_acls"]:
        if row["relname"] in TABLES and row["grantee"] == administrator:
            _require(row["grantor"] == administrator and not row["is_grantable"], "media_table_admin_acl")
            seen_admin.add((row["relname"], row["privilege_type"]))
            continue
        key = (row["relname"], row["grantee"], row["privilege_type"])
        _require(key in expected_table and row["grantor"] == administrator and not row["is_grantable"], "media_table_acl")
        seen_table.add(key)
    _require(seen_table == expected_table, "media_table_acl_coverage")
    _require(seen_admin == {(table, privilege) for table in TABLES for privilege in ALL_TABLE_PRIVILEGES}, "media_table_admin_acl_coverage")
    expected_column = {("inbox_resource_usage", column) for column in {*COUNTERS, "retained_content_bytes", "updated_at"}}
    expected_column |= {(table, "id") for table in {*LOCK_TABLES, "billing_subscriptions", "billing_periods"}}
    _require(_unique(actual["column_acls"], ("relname", "attname"), "media_column_acl_duplicate") == expected_column, "media_column_acl_set")
    for row in actual["column_acls"]:
        _require(row["grantee"] == OWNER and row["grantor"] == administrator and row["privilege_type"] == "UPDATE" and not row["is_grantable"], "media_column_acl")
    _require(actual["default_acls"] == actual["principal_default_acls"] == actual["nonpublic_owner_acls"] == [], "media_unexpected_default_acl")
    _require(len(actual["schema_acls"]) == 1 and actual["schema_acls"][0]["nspname"] == "public"
        and actual["schema_acls"][0]["privilege_type"] == "USAGE" and not actual["schema_acls"][0]["is_grantable"], "media_owner_schema_acl")
    rows = actual["principal_object_acls"]
    _unique(rows, ("kind", "schema", "object", "column_name", "grantee", "privilege_type"), "media_principal_acl_duplicate")
    expected_seen = {("table", "public", table, "", OWNER, privilege) for table, _, privilege in expected_table}
    expected_seen |= {("column", "public", table, column, OWNER, "UPDATE") for table, column in expected_column}
    expected_seen |= {("function", "public", name, pin["header"]["identity_arguments"], OWNER, "EXECUTE") for name, pin in pins.items()}
    expected_seen |= {("function", "public", name, pins[name]["header"]["identity_arguments"], MAINTENANCE, "EXECUTE") for name in MAINTENANCE_FUNCTIONS}
    expected_seen |= {("schema", "public", "public", "", role, "USAGE") for role in (OWNER, MAINTENANCE)}
    seen = set()
    for row in rows:
        key = tuple(row[k] for k in ("kind", "schema", "object", "column_name", "grantee", "privilege_type"))
        _require(not row["is_grantable"], "media_principal_grant_option")
        if row["kind"] == "database":
            _require(key == ("database", "", "current_database", "", MAINTENANCE, "CONNECT")
                and row["grantor"] == row["object_owner"] == administrator, "media_principal_database_acl")
            continue  # Optional explicit CONNECT from later local worker provision.
        _require(key in expected_seen, "media_principal_extra_acl")
        expected_grantor = OWNER if row["kind"] == "function" else row["object_owner"] if row["kind"] == "schema" else administrator
        _require(row["grantor"] == expected_grantor, "media_principal_acl_grantor")
        if row["kind"] == "schema":
            _require(row["object_owner"] in {administrator, "pg_database_owner"}, "media_principal_schema_owner")
        seen.add(key)
    _require(seen == expected_seen, "media_principal_acl_coverage")


async def storage_protections(connection, restricted_roles):
    """Capture schema-only data; role list excludes the three maintenance roles."""
    core = await _collect_core(connection, restricted_roles)
    if core is None:
        return None
    core["schema_head"] = await connection.fetchval("SELECT version_num FROM public.alembic_version")
    core["revision_protections"] = await _revision_protections(connection, _roles(restricted_roles))
    core["table_storage"] = [dict(row) for row in await connection.fetch("""SELECT relname,relkind::text AS kind,
        relpersistence::text AS persistence FROM pg_class WHERE relnamespace='public'::regnamespace
        AND relname=ANY($1::text[]) ORDER BY relname""", TABLES)]
    roles = _roles(restricted_roles)
    core["parameter_acls"] = [dict(row) for row in await connection.fetch("""SELECT p.parname AS parameter_name,
        CASE WHEN a.grantee=0 THEN 'PUBLIC' ELSE pg_get_userbyid(a.grantee) END AS grantee,
        pg_get_userbyid(a.grantor) AS grantor,a.privilege_type,a.is_grantable FROM pg_parameter_acl p,
        LATERAL aclexplode(p.paracl) a WHERE a.grantee=0 OR a.grantee=ANY(ARRAY(SELECT oid FROM pg_roles WHERE rolname=ANY($1::text[])))
        ORDER BY p.parname,grantee,a.privilege_type""", roles)]
    core["ownership_boundary"] = [dict(row) for row in await connection.fetch("""SELECT r.rolname AS role,
        (SELECT count(*) FROM pg_shdepend d WHERE d.refclassid='pg_authid'::regclass AND d.refobjid=r.oid AND d.deptype='o'
            AND NOT (d.classid='pg_proc'::regclass AND r.rolname=$2)) AS unexpected_owned_objects
        FROM pg_roles r WHERE r.rolname=ANY($1::text[]) ORDER BY r.rolname""", roles, OWNER)]
    for row in core["functions"]:
        # _collect_core's query explicitly selects public namespace only.
        row["function_schema"] = "public"
    principals = [OWNER, MAINTENANCE]
    core["principal_table_privileges"] = [dict(row) for row in await connection.fetch("""SELECT r.rolname AS role,
        n.nspname AS schema,c.relname AS object,p.privilege,
        CASE WHEN c.relkind IN('r','p','v','m','f') THEN has_table_privilege(r.oid,c.oid,p.privilege) ELSE false END AS allowed
        FROM pg_roles r CROSS JOIN pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace
        CROSS JOIN unnest(ARRAY['SELECT','INSERT','UPDATE','DELETE','TRUNCATE','REFERENCES','TRIGGER','MAINTAIN']) p(privilege)
        WHERE r.rolname=ANY($1::text[]) AND c.relkind IN('r','p','v','m','f') AND n.nspname NOT IN('pg_catalog','information_schema')
        AND n.nspname NOT LIKE 'pg_toast%' ORDER BY r.rolname,n.nspname,c.relname,p.privilege""", principals)]
    core["principal_column_privileges"] = [dict(row) for row in await connection.fetch("""SELECT r.rolname AS role,
        n.nspname AS schema,c.relname AS object,a.attname AS column,p.privilege,
        CASE WHEN c.relkind IN('r','p','v','m','f') AND a.attnum>0 AND NOT a.attisdropped
            THEN has_column_privilege(r.oid,c.oid,a.attnum,p.privilege) ELSE false END AS allowed
        FROM pg_roles r CROSS JOIN pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace JOIN pg_attribute a ON a.attrelid=c.oid
        CROSS JOIN unnest(ARRAY['SELECT','INSERT','UPDATE','REFERENCES']) p(privilege)
        WHERE r.rolname=ANY($1::text[]) AND c.relkind IN('r','p','v','m','f') AND n.nspname NOT IN('pg_catalog','information_schema')
        AND n.nspname NOT LIKE 'pg_toast%' AND a.attnum>0 AND NOT a.attisdropped
        ORDER BY r.rolname,n.nspname,c.relname,a.attnum,p.privilege""", principals)]
    core["principal_function_privileges"] = [dict(row) for row in await connection.fetch("""SELECT r.rolname AS role,
        n.nspname AS schema,p.proname,pg_get_function_identity_arguments(p.oid) AS identity_arguments,p.prosecdef,
        rn.nspname||'.'||rt.typname AS return_type_identity,pg_get_userbyid(p.proowner) AS owner,
        encode(sha256(convert_to(p.prosrc,'UTF8')),'hex') AS source_sha256,l.lanname AS language,p.prokind::text AS kind,
        CASE WHEN p.prokind IN('f','p','a','w') THEN has_function_privilege(r.oid,p.oid,'EXECUTE') ELSE false END AS allowed
        FROM pg_roles r CROSS JOIN pg_proc p
        JOIN pg_namespace n ON n.oid=p.pronamespace JOIN pg_type rt ON rt.oid=p.prorettype JOIN pg_namespace rn ON rn.oid=rt.typnamespace
        JOIN pg_language l ON l.oid=p.prolang
        WHERE r.rolname=ANY($1::text[])
        AND n.nspname NOT IN('pg_catalog','information_schema') AND n.nspname NOT LIKE 'pg_toast%'
        ORDER BY r.rolname,n.nspname,p.proname,identity_arguments""", principals)]
    core["principal_schema_privileges"] = [dict(row) for row in await connection.fetch("""SELECT r.rolname AS role,
        n.nspname AS schema,has_schema_privilege(r.oid,n.oid,'CREATE') AS can_create,
        has_schema_privilege(r.oid,n.oid,'USAGE') AS can_use FROM pg_roles r CROSS JOIN pg_namespace n
        WHERE r.rolname=ANY($1::text[]) AND n.nspname NOT IN('pg_catalog','information_schema')
        AND n.nspname NOT LIKE 'pg_toast%' ORDER BY r.rolname,n.nspname""", principals)]
    core["principal_default_acls"] = [dict(row) for row in await connection.fetch("""SELECT pg_get_userbyid(d.defaclrole) AS owner,
        n.nspname AS schema,d.defaclobjtype::text AS object_type,CASE WHEN a.grantee=0 THEN 'PUBLIC' ELSE pg_get_userbyid(a.grantee) END AS grantee,
        pg_get_userbyid(a.grantor) AS grantor,a.privilege_type,a.is_grantable FROM pg_default_acl d
        LEFT JOIN pg_namespace n ON n.oid=d.defaclnamespace CROSS JOIN LATERAL aclexplode(d.defaclacl) a
        WHERE d.defaclrole=ANY(ARRAY(SELECT oid FROM pg_roles WHERE rolname=ANY($1::text[])))
        OR a.grantee=ANY(ARRAY(SELECT oid FROM pg_roles WHERE rolname=ANY($1::text[])))
        ORDER BY owner,schema,object_type,grantee,privilege_type""", principals)]
    core["principal_object_acls"] = [dict(row) for row in await connection.fetch("""WITH grants AS(
        SELECT 'table'::text AS kind,n.nspname AS schema,c.relname AS object,''::text AS column_name,
            pg_get_userbyid(c.relowner) AS object_owner,a.* FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace,
            LATERAL aclexplode(c.relacl) a
        UNION ALL SELECT 'column',n.nspname,c.relname,b.attname,pg_get_userbyid(c.relowner),a.*
            FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace JOIN pg_attribute b ON b.attrelid=c.oid,LATERAL aclexplode(b.attacl) a
        UNION ALL SELECT 'function',n.nspname,p.proname,pg_get_function_identity_arguments(p.oid),pg_get_userbyid(p.proowner),a.*
            FROM pg_proc p JOIN pg_namespace n ON n.oid=p.pronamespace,LATERAL aclexplode(p.proacl) a
        UNION ALL SELECT 'schema',n.nspname,n.nspname,'',pg_get_userbyid(n.nspowner),a.*
            FROM pg_namespace n,LATERAL aclexplode(n.nspacl) a
        UNION ALL SELECT 'type',n.nspname,t.typname,'',pg_get_userbyid(t.typowner),a.*
            FROM pg_type t JOIN pg_namespace n ON n.oid=t.typnamespace,LATERAL aclexplode(t.typacl) a
        UNION ALL SELECT 'database','', 'current_database','',pg_get_userbyid(d.datdba),a.*
            FROM pg_database d,LATERAL aclexplode(d.datacl) a WHERE d.datname=current_database())
        SELECT kind,schema,object,column_name,object_owner,pg_get_userbyid(grantee) AS grantee,
            pg_get_userbyid(grantor) AS grantor,privilege_type,is_grantable FROM grants
        WHERE grantee=ANY(ARRAY(SELECT oid FROM pg_roles WHERE rolname=ANY($1::text[])))
        ORDER BY kind,schema,object,column_name,grantee,privilege_type""", principals)]
    core["principal_ownership"] = [dict(row) for row in await connection.fetch("""SELECT rolname,
        EXISTS(SELECT 1 FROM pg_class WHERE relowner=r.oid) AS owns_relation,
        EXISTS(SELECT 1 FROM pg_namespace WHERE nspowner=r.oid) AS owns_schema,
        EXISTS(SELECT 1 FROM pg_database WHERE datdba=r.oid) AS owns_database,
        (SELECT count(*) FROM pg_proc WHERE proowner=r.oid) AS function_count
        FROM pg_roles r WHERE rolname=ANY($1::text[]) ORDER BY rolname""", principals)]
    return core


async def _revision_protections(connection, roles):
    """Full raw all-grantee ACL and effective role matrix for revision column."""
    table = await connection.fetch("""SELECT pg_get_userbyid(c.relowner) AS owner,c.relkind::text AS kind,
        c.relpersistence::text AS persistence,c.relrowsecurity,c.relforcerowsecurity
        FROM pg_class c WHERE c.oid='public.alembic_version'::regclass""")
    columns = await connection.fetch("""SELECT attname FROM pg_attribute WHERE attrelid='public.alembic_version'::regclass
        AND attnum>0 AND NOT attisdropped ORDER BY attnum""")
    table_acls = await connection.fetch("""SELECT CASE WHEN a.grantee=0 THEN 'PUBLIC' ELSE pg_get_userbyid(a.grantee) END AS grantee,
        pg_get_userbyid(a.grantor) AS grantor,a.privilege_type,a.is_grantable FROM pg_class c,
        LATERAL aclexplode(coalesce(c.relacl,acldefault('r',c.relowner))) a WHERE c.oid='public.alembic_version'::regclass
        ORDER BY grantee,a.privilege_type""")
    column_acls = await connection.fetch("""SELECT c.attname,CASE WHEN a.grantee=0 THEN 'PUBLIC' ELSE pg_get_userbyid(a.grantee) END AS grantee,
        pg_get_userbyid(a.grantor) AS grantor,a.privilege_type,a.is_grantable FROM pg_attribute c,
        LATERAL aclexplode(c.attacl) a WHERE c.attrelid='public.alembic_version'::regclass ORDER BY c.attnum,grantee,a.privilege_type""")
    table_privileges = await connection.fetch("""SELECT r.rolname AS role,p.privilege,
        CASE WHEN c.relkind='r' THEN has_table_privilege(r.oid,c.oid,p.privilege) ELSE false END AS allowed
        FROM pg_roles r CROSS JOIN pg_class c
        CROSS JOIN unnest(ARRAY['SELECT','INSERT','UPDATE','DELETE','TRUNCATE','REFERENCES','TRIGGER','MAINTAIN']) p(privilege)
        WHERE r.rolname=ANY($1::text[]) AND c.oid='public.alembic_version'::regclass ORDER BY r.rolname,p.privilege""", roles)
    column_privileges = await connection.fetch("""SELECT r.rolname AS role,c.attname,p.privilege,
        CASE WHEN relation.relkind='r' AND c.attnum>0 AND NOT c.attisdropped
            THEN has_column_privilege(r.oid,c.attrelid,c.attnum,p.privilege) ELSE false END AS allowed FROM pg_roles r
        CROSS JOIN pg_attribute c JOIN pg_class relation ON relation.oid=c.attrelid
        CROSS JOIN unnest(ARRAY['SELECT','INSERT','UPDATE','REFERENCES']) p(privilege)
        WHERE r.rolname=ANY($1::text[]) AND c.attrelid='public.alembic_version'::regclass
        AND c.attnum>0 AND NOT c.attisdropped ORDER BY r.rolname,c.attnum,p.privilege""", roles)
    return {"table": [dict(row) for row in table], "columns": [dict(row) for row in columns],
        "table_acls": [dict(row) for row in table_acls], "column_acls": [dict(row) for row in column_acls],
        "table_privileges": [dict(row) for row in table_privileges], "column_privileges": [dict(row) for row in column_privileges]}


async def _collect_core(connection, restricted_roles):
    present = await connection.fetchval("""SELECT count(*) FROM pg_class WHERE relnamespace='public'::regnamespace
        AND relname=ANY($1::text[]) AND relkind='r'""", TABLES)
    if not present:
        return None
    _require(present == len(TABLES), "media_schema_incomplete")
    roles = _roles(restricted_roles)
    tables = await connection.fetch("""SELECT c.relname,r.rolname AS owner,c.relrowsecurity,c.relforcerowsecurity
        FROM pg_class c JOIN pg_roles r ON r.oid=c.relowner WHERE c.relnamespace='public'::regnamespace
        AND c.relname=ANY($1::text[]) ORDER BY c.relname""", TABLES)
    functions = await connection.fetch("""SELECT p.proname,p.prosecdef,p.provolatile::text AS volatility,
        p.proparallel::text AS parallel,p.proconfig,r.rolname AS owner,
        pg_get_function_identity_arguments(p.oid) AS identity_arguments,
        pg_get_function_result(p.oid) AS result_definition,l.lanname AS language,
        rn.nspname||'.'||rt.typname AS return_type_identity,
        ARRAY(SELECT tn.nspname||'.'||t.typname FROM unnest(p.proargtypes::oid[]) WITH ORDINALITY argument(type_id,position)
            JOIN pg_type t ON t.oid=argument.type_id JOIN pg_namespace tn ON tn.oid=t.typnamespace ORDER BY argument.position) AS argument_types,
        ARRAY(SELECT tn.nspname||'.'||t.typname FROM unnest(COALESCE(p.proallargtypes,p.proargtypes::oid[]))
            WITH ORDINALITY argument(type_id,position) JOIN pg_type t ON t.oid=argument.type_id
            JOIN pg_namespace tn ON tn.oid=t.typnamespace ORDER BY argument.position) AS all_argument_types,
        CASE WHEN p.prokind='f' THEN pg_get_functiondef(p.oid) ELSE NULL END AS definition,p.prosrc AS source,
        EXISTS (SELECT 1 FROM aclexplode(COALESCE(p.proacl,acldefault('f',p.proowner))) a
            WHERE a.grantee=0 AND a.privilege_type='EXECUTE') AS public_execute
        FROM pg_proc p JOIN pg_roles r ON r.oid=p.proowner JOIN pg_language l ON l.oid=p.prolang
        JOIN pg_type rt ON rt.oid=p.prorettype JOIN pg_namespace rn ON rn.oid=rt.typnamespace
        WHERE p.pronamespace='public'::regnamespace AND
        ((p.proname LIKE 'inbox_storage_%' OR p.proname LIKE 'media_%') OR p.proname=ANY($1::text[]) OR r.rolname=$2)
        ORDER BY p.proname,identity_arguments""", CODECS, OWNER)
    triggers = await connection.fetch("""SELECT c.relname,t.tgname,t.tgenabled::text AS enabled,
        t.tgdeferrable,t.tginitdeferred,pg_get_triggerdef(t.oid) AS definition,
        p.proname AS function_name,n.nspname AS function_schema FROM pg_trigger t JOIN pg_class c ON c.oid=t.tgrelid
        JOIN pg_proc p ON p.oid=t.tgfoid JOIN pg_namespace n ON n.oid=p.pronamespace
        WHERE c.relnamespace='public'::regnamespace AND NOT t.tgisinternal
        AND ((t.tgname LIKE 'inbox_storage_%' OR t.tgname LIKE 'media_%') OR c.relname=ANY($1::text[])) ORDER BY c.relname,t.tgname""", TABLES)
    policies = await connection.fetch("""SELECT tablename,policyname,permissive,roles,cmd,qual,with_check
        FROM pg_policies WHERE schemaname='public' AND ($1=ANY(roles::text[]) OR tablename=ANY($2::text[]))
        ORDER BY tablename,policyname""", OWNER, TABLES)
    constraints = await connection.fetch("""SELECT c.relname,k.conname,k.contype::text AS kind,
        k.condeferrable,k.condeferred,k.convalidated,pg_get_constraintdef(k.oid) AS definition,
        rn.nspname AS referenced_schema,reference.relname AS referenced_table
        FROM pg_constraint k JOIN pg_class c ON c.oid=k.conrelid LEFT JOIN pg_class reference ON reference.oid=k.confrelid
        LEFT JOIN pg_namespace rn ON rn.oid=reference.relnamespace WHERE c.relnamespace='public'::regnamespace
        AND c.relname=ANY($1::text[]) AND k.contype<>'t' ORDER BY c.relname,k.conname""", TABLES)
    indexes = await connection.fetch("""SELECT tablename,indexname,indexdef FROM pg_indexes
        WHERE schemaname='public' AND (tablename=ANY($1::text[]) OR indexname LIKE 'uq_inbox_storage_%')
        ORDER BY tablename,indexname""", TABLES)
    columns = await connection.fetch("""SELECT c.relname,a.attname,a.attnum,a.attnotnull,
        format_type(a.atttypid,a.atttypmod) AS datatype,a.attgenerated::text AS generated,
        pg_get_expr(d.adbin,d.adrelid) AS default_expression FROM pg_class c JOIN pg_attribute a ON a.attrelid=c.oid
        LEFT JOIN pg_attrdef d ON d.adrelid=c.oid AND d.adnum=a.attnum
        WHERE c.relnamespace='public'::regnamespace AND c.relname=ANY($1::text[])
        AND a.attnum>0 AND NOT a.attisdropped ORDER BY c.relname,a.attnum""", TABLES)
    privileges = await connection.fetch("""SELECT r.rolname AS role,c.relname AS table,p.privilege,
        CASE WHEN c.relkind IN('r','p') THEN has_table_privilege(r.oid,c.oid,p.privilege) ELSE false END AS allowed
        FROM pg_roles r CROSS JOIN pg_class c
        CROSS JOIN unnest(ARRAY['SELECT','INSERT','UPDATE','DELETE','TRUNCATE','REFERENCES','TRIGGER']) p(privilege)
        WHERE r.rolname=ANY($1::text[]) AND c.relnamespace='public'::regnamespace AND c.relkind IN ('r','p')
        AND (r.rolname=$2 OR c.relname=ANY($3::text[])) ORDER BY r.rolname,c.relname,p.privilege""", roles, OWNER, TABLES)
    column_privileges = await connection.fetch("""SELECT r.rolname AS role,c.relname AS table,a.attname AS column,
        p.privilege,CASE WHEN c.relkind IN('r','p') AND a.attnum>0 AND NOT a.attisdropped
            THEN has_column_privilege(r.oid,c.oid,a.attnum,p.privilege) ELSE false END AS allowed
        FROM pg_roles r CROSS JOIN pg_class c JOIN pg_attribute a ON a.attrelid=c.oid
        CROSS JOIN unnest(ARRAY['SELECT','INSERT','UPDATE','REFERENCES']) p(privilege)
        WHERE r.rolname=ANY($1::text[]) AND c.relnamespace='public'::regnamespace AND c.relkind IN ('r','p')
        AND a.attnum>0 AND NOT a.attisdropped AND (r.rolname=$2 OR c.relname=ANY($3::text[]))
        ORDER BY r.rolname,c.relname,a.attnum,p.privilege""", roles, OWNER, TABLES)
    function_privileges = await connection.fetch("""SELECT r.rolname AS role,p.proname,
        pg_get_function_identity_arguments(p.oid) AS identity_arguments,
        CASE WHEN p.prokind IN('f','p','a','w') THEN has_function_privilege(r.oid,p.oid,'EXECUTE') ELSE false END AS allowed
        FROM pg_roles r CROSS JOIN pg_proc p
        JOIN pg_roles o ON o.oid=p.proowner WHERE r.rolname=ANY($1::text[]) AND p.pronamespace='public'::regnamespace
        AND ((p.proname LIKE 'inbox_storage_%' OR p.proname LIKE 'media_%') OR p.proname=ANY($2::text[]) OR o.rolname=$3)
        ORDER BY r.rolname,p.proname,identity_arguments""", roles, CODECS, OWNER)
    role_state = await connection.fetch("""SELECT rolname,rolcanlogin,rolsuper,rolcreatedb,rolcreaterole,
        rolinherit,rolreplication,rolbypassrls,
        EXISTS (SELECT 1 FROM pg_auth_members WHERE member=pg_roles.oid) AS member_of_role,
        EXISTS (SELECT 1 FROM pg_auth_members WHERE roleid=pg_roles.oid) AS has_members,
        EXISTS (SELECT 1 FROM pg_class WHERE relowner=pg_roles.oid
            AND (rolname=$2 OR relnamespace='public'::regnamespace)) AS owns_table,
        EXISTS (SELECT 1 FROM pg_namespace WHERE nspowner=pg_roles.oid) AS owns_namespace,
        EXISTS (SELECT 1 FROM pg_database WHERE datdba=pg_roles.oid) AS owns_database,
        EXISTS (SELECT 1 FROM pg_proc WHERE proowner=pg_roles.oid AND pronamespace<>'public'::regnamespace) AS owns_foreign_function,
        EXISTS (SELECT 1 FROM pg_default_acl WHERE defaclrole=pg_roles.oid) AS owns_default_acl,
        has_schema_privilege(rolname,'public','CREATE') AS schema_create FROM pg_roles
        WHERE rolname=ANY($1::text[]) ORDER BY rolname""", roles, OWNER)
    function_acls = await connection.fetch("""SELECT p.proname,pg_get_function_identity_arguments(p.oid) AS identity_arguments,
        CASE WHEN a.grantee=0 THEN 'PUBLIC' ELSE pg_get_userbyid(a.grantee) END AS grantee,
        pg_get_userbyid(a.grantor) AS grantor,a.privilege_type,a.is_grantable FROM pg_proc p
        JOIN pg_roles o ON o.oid=p.proowner,
        LATERAL aclexplode(COALESCE(p.proacl,acldefault('f',p.proowner))) a
        WHERE p.pronamespace='public'::regnamespace AND ((p.proname LIKE 'inbox_storage_%' OR p.proname LIKE 'media_%')
            OR p.proname=ANY($1::text[]) OR o.rolname=$2)
        ORDER BY p.proname,identity_arguments,grantee,a.privilege_type""", CODECS, OWNER)
    table_acls = await connection.fetch("""SELECT c.relname,
        CASE WHEN a.grantee=0 THEN 'PUBLIC' ELSE pg_get_userbyid(a.grantee) END AS grantee,
        pg_get_userbyid(a.grantor) AS grantor,a.privilege_type,a.is_grantable FROM pg_class c,
        LATERAL aclexplode(COALESCE(c.relacl,acldefault('r',c.relowner))) a
        WHERE c.relnamespace='public'::regnamespace AND c.relkind IN ('r','p')
        AND (c.relname=ANY($1::text[]) OR a.grantee=$2::regrole::oid)
        ORDER BY c.relname,grantee,a.privilege_type""", TABLES, OWNER)
    column_acls = await connection.fetch("""SELECT c.relname,b.attname,
        CASE WHEN a.grantee=0 THEN 'PUBLIC' ELSE pg_get_userbyid(a.grantee) END AS grantee,
        pg_get_userbyid(a.grantor) AS grantor,a.privilege_type,a.is_grantable FROM pg_class c
        JOIN pg_attribute b ON b.attrelid=c.oid,LATERAL aclexplode(b.attacl) a
        WHERE c.relnamespace='public'::regnamespace AND c.relkind IN ('r','p')
        AND (c.relname=ANY($1::text[]) OR a.grantee=$2::regrole::oid)
        ORDER BY c.relname,b.attnum,grantee,a.privilege_type""", TABLES, OWNER)
    default_acls = await connection.fetch("""SELECT pg_get_userbyid(d.defaclrole) AS owner,
        n.nspname AS schema,d.defaclobjtype::text AS object_type,
        CASE WHEN a.grantee=0 THEN 'PUBLIC' ELSE pg_get_userbyid(a.grantee) END AS grantee,
        a.privilege_type,a.is_grantable FROM pg_default_acl d LEFT JOIN pg_namespace n ON n.oid=d.defaclnamespace,
        LATERAL aclexplode(d.defaclacl) a WHERE d.defaclrole=$1::regrole::oid OR a.grantee=$1::regrole::oid
        ORDER BY owner,schema,object_type,grantee,a.privilege_type""", OWNER)
    schema_acls = await connection.fetch("""SELECT n.nspname,pg_get_userbyid(a.grantor) AS grantor,
        a.privilege_type,a.is_grantable FROM pg_namespace n,LATERAL aclexplode(n.nspacl) a
        WHERE a.grantee=$1::regrole::oid ORDER BY n.nspname,a.privilege_type""", OWNER)
    nonpublic_owner_acls = await connection.fetch("""SELECT 'table'::text AS kind,n.nspname,c.relname AS object,
        ''::text AS column_name,a.privilege_type,a.is_grantable FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace,
        LATERAL aclexplode(c.relacl) a WHERE n.nspname<>'public' AND a.grantee=$1::regrole::oid
        UNION ALL SELECT 'column',n.nspname,c.relname,b.attname,a.privilege_type,a.is_grantable
        FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace JOIN pg_attribute b ON b.attrelid=c.oid,
        LATERAL aclexplode(b.attacl) a WHERE n.nspname<>'public' AND a.grantee=$1::regrole::oid
        UNION ALL SELECT 'function',n.nspname,p.proname,pg_get_function_identity_arguments(p.oid),a.privilege_type,a.is_grantable
        FROM pg_proc p JOIN pg_namespace n ON n.oid=p.pronamespace,LATERAL aclexplode(p.proacl) a
        WHERE n.nspname<>'public' AND a.grantee=$1::regrole::oid ORDER BY kind,nspname,object,column_name,privilege_type""", OWNER)
    return {"tables": [dict(row) for row in tables], "functions": [dict(row) for row in functions],
        "triggers": [dict(row) for row in triggers], "policies": [dict(row) for row in policies],
        "constraints": [dict(row) for row in constraints], "indexes": [dict(row) for row in indexes],
        "columns": [dict(row) for row in columns],
        "privileges": [dict(row) for row in privileges], "column_privileges": [dict(row) for row in column_privileges],
        "function_privileges": [dict(row) for row in function_privileges], "role_state": [dict(row) for row in role_state],
        "function_acls": [dict(row) for row in function_acls], "table_acls": [dict(row) for row in table_acls],
        "column_acls": [dict(row) for row in column_acls], "default_acls": [dict(row) for row in default_acls],
        "schema_acls": [dict(row) for row in schema_acls], "nonpublic_owner_acls": [dict(row) for row in nonpublic_owner_acls]}


ACTOR_FIELDS = {"user_id", "session_id", "membership_id", "membership_generation", "mfa_generation", "recovery_generation", "authenticated_at_us"}
UUID_PATTERN = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\Z")
HEX_PATTERN = re.compile(r"[0-9a-f]{64}\Z")
KEY_PATTERN = re.compile(r"[!-~]{1,64}\Z")
EPOCH = datetime(1970, 1, 1, tzinfo=timezone.utc)


def _json(value):
    return json.loads(value) if isinstance(value, str) else value


def _uuid(value):
    value = str(value)
    _require(bool(UUID_PATTERN.fullmatch(value)) and str(UUID(value)) == value, "media_source_uuid")
    return value


def _integer(value, minimum=0, maximum=9223372036854775807):
    _require(type(value) is int and minimum <= value <= maximum, "media_source_integer")
    return value


def _time(value):
    if isinstance(value, str):
        value = datetime.fromisoformat(value)
    _require(isinstance(value, datetime) and value.tzinfo is not None and value.utcoffset() is not None, "media_source_time")
    return value.astimezone(timezone.utc)


def _us(value):
    delta = _time(value) - EPOCH
    return (delta.days * 86400 + delta.seconds) * 1000000 + delta.microseconds


def _actor(value):
    value = _json(value)
    _require(isinstance(value, dict) and set(value) == ACTOR_FIELDS, "media_source_actor_shape")
    for key in ("user_id", "session_id", "membership_id"):
        _uuid(value[key])
    for key in ("membership_generation", "mfa_generation", "recovery_generation", "authenticated_at_us"):
        _integer(value[key], 1 if key == "membership_generation" else 0,
            253402300799999999 if key == "authenticated_at_us" else 9223372036854775807)
    return value


def _binding(value, upload):
    _require(isinstance(value, dict) and all(value.get(key) == upload[key] for key in ("tenant_id", "account_id", "conversation_id"))
        and value.get("upload_id") == upload["id"], "media_source_scope")


def _envelopes(u, actor, delete_actor, b, j, r):
    """Independent policy1 canonical metadata, never calls the SQL codec."""
    result = {}

    def add(slot, kind, at, data):
        result[slot] = {"account_id": u["account_id"], "at_us": _us(at), "conversation_id": u["conversation_id"],
            "data": data, "kind": kind, "policy": 1, "slot": slot, "tenant_id": u["tenant_id"], "upload_id": u["id"]}

    add(1, "upload_descriptor", u["created_at"], {"actor": actor, "blob_id": u["blob_id"], "declared_bytes": u["declared_bytes"],
        "sha256": u["plaintext_sha256"], "mime": u["declared_mime"], "filename": u["display_filename"],
        "intent_expires_us": _us(u["intent_expires_at"]), "payload_expires_us": _us(u["payload_expires_at"]),
        "idempotency_key": u["idempotency_key"], "request_hash": u["request_hash"]})
    add(4, "intent_receipt", u["created_at"], {"action": "intent", "request_hash": u["request_hash"], "version": 1, "state": "reserved"})
    if u["committed_at"] is not None:
        add(2, "blob_descriptor", u["committed_at"], {"blob_id": b["blob_id"], "declared_bytes": b["plaintext_bytes"],
            "sha256": b["plaintext_sha256"], "mime": b["declared_mime"], "aad_version": b["aad_version"], "cipher": "aes256_gcm_dek_v1"})
        add(3, "scan_job_descriptor", u["committed_at"], {"job_id": j["id"], "required_profile": j["required_profile"],
            "scan_expires_us": _us(j["scan_expires_at"]), "maximum_claims": 3})
        add(5, "byte_commit_receipt", u["committed_at"], {"action": "bytes_commit", "lease_id": r["lease_id"],
            "lease_generation": r["generation"], "declared_bytes": u["declared_bytes"], "sha256": u["plaintext_sha256"], "version": 2})
        if b["purged_at"] is not None:
            add(23, "physical_purge", b["purged_at"], {"blob_id": b["blob_id"], "removed_bytes": b["plaintext_bytes"], "sha256": b["plaintext_sha256"]})
    if u["terminal_at"] is not None:
        add(21, "terminal_fact", u["terminal_at"], {"reason": u["terminal_reason"], "version": u["terminal_version"]})
    if u["deleted_at"] is not None:
        add(22, "delete_receipt", u["deleted_at"], {"actor": delete_actor, "idempotency_key": u["delete_key"],
            "request_hash": u["delete_hash"], "version": u["delete_version"]})
    return result


def _verify_object(row, slot_rows):
    u = _json(row["upload"])
    actor = _actor(row["canonical_actor"])
    delete_actor = _actor(row["canonical_delete_actor"]) if row["canonical_delete_actor"] is not None else None
    _require(row["actor_control_valid"] is True and row["delete_control_valid"] is True and row["parents_valid"] is True, "media_source_control_binding")
    for key in ("id", "tenant_id", "account_id", "conversation_id", "blob_id", "uploader_user_id", "uploader_membership_id", "uploader_session_id"):
        _uuid(u[key])
    _require((u["uploader_user_id"], u["uploader_membership_id"], u["uploader_session_id"])
        == (actor["user_id"], actor["membership_id"], actor["session_id"]), "media_source_actor_binding")
    size = _integer(u["declared_bytes"], 1, 2097152)
    _require(bool(HEX_PATTERN.fullmatch(u["plaintext_sha256"])) and bool(HEX_PATTERN.fullmatch(u["request_hash"]))
        and bool(KEY_PATTERN.fullmatch(u["idempotency_key"])) and u["declared_mime"] in {"image/png", "text/plain"}
        and u["required_profile"] == 1 and type(u["synthetic"]) is bool, "media_source_descriptor")
    name = u["display_filename"]
    _require(isinstance(name, str) and 1 <= len(name.encode("utf-8")) <= 256
        and all(ord(c) > 31 and not 127 <= ord(c) <= 159 and c not in "/\\" for c in name), "media_source_filename")
    created, intent, payload = (_time(u[key]) for key in ("created_at", "intent_expires_at", "payload_expires_at"))
    _require(intent == created + timedelta(minutes=5) and payload == created + timedelta(days=7), "media_source_expiry")
    committed = _time(u["committed_at"]) if u["committed_at"] is not None else None
    terminal = _time(u["terminal_at"]) if u["terminal_at"] is not None else None
    deleted = _time(u["deleted_at"]) if u["deleted_at"] is not None else None
    _require(committed is None or created <= committed < intent, "media_source_commit_time")
    _integer(u["version"], 1)
    base_version = 2 if committed else 1
    if terminal is None:
        _require(u["terminal_reason"] is None and u["terminal_version"] is None and deleted is None
            and u["state"] == ("quarantined" if committed else "reserved") and u["version"] == base_version, "media_source_state")
    else:
        _require(terminal >= (committed or created) and u["terminal_version"] == base_version + 1
            and u["terminal_reason"] in {"deleted", "intent_expired", "quarantine_expired", "payload_expired"}, "media_source_terminal")
        if u["terminal_reason"] == "intent_expired":
            _require(committed is None and terminal >= intent, "media_source_terminal_expiry")
        if u["terminal_reason"] in {"quarantine_expired", "payload_expired"}:
            _require(committed is not None and terminal >= (payload if u["terminal_reason"] == "payload_expired" else min(payload, committed + timedelta(hours=1))), "media_source_terminal_expiry")
        if u["terminal_reason"] == "deleted":
            _require(deleted == terminal, "media_source_terminal_delete")
        _require(u["state"] == ("deleted" if deleted else "expired"), "media_source_state")
    if deleted is None:
        _require(delete_actor is None and all(u[key] is None for key in ("delete_key", "delete_hash", "delete_version")), "media_source_delete_binding")
        _require(u["version"] == (u["terminal_version"] if terminal else base_version), "media_source_version")
    else:
        _require(terminal is not None and deleted >= terminal and delete_actor is not None
            and bool(KEY_PATTERN.fullmatch(u["delete_key"])) and bool(HEX_PATTERN.fullmatch(u["delete_hash"]))
            and u["delete_version"] == u["terminal_version"] + (u["terminal_reason"] != "deleted")
            and u["version"] == u["delete_version"], "media_source_delete_binding")

    admission = _json(row["admission"])
    allocation, measurement = _json(row["allocation"]), _json(row["measurement"])
    receive, blob, job = _json(row["receive"]), _json(row["blob"]), _json(row["job"])
    for value in (admission, allocation, measurement, receive):
        _binding(value, u)
    _require(admission["declared_bytes"] == size and admission["metadata_budget"] == 65536
        and 1 <= admission["admitted_xid"] <= 18446744073709551615 and _time(admission["admitted_at"]) == created
        and admission["occupied_before"] >= 0 and admission["cap_bytes"] >= admission["occupied_before"] + size + 65536
        and 1 <= allocation["operation_xid"] <= 18446744073709551615, "media_source_admission")
    _uuid(admission["subscription_id"])
    _uuid(admission["period_id"])
    _require(receive["session_id"] == u["uploader_session_id"], "media_source_receive_session")
    _integer(receive["generation"], 0, 32)
    _require(receive["state"] in {"idle", "held", "committed"}, "media_source_receive_state")
    if receive["generation"] == 0:
        _require(receive["state"] == "idle" and all(receive[k] is None for k in ("lease_id", "acquired_at", "deadline")), "media_source_receive_lease")
    else:
        _uuid(receive["lease_id"])
        acquired, deadline = _time(receive["acquired_at"]), _time(receive["deadline"])
        _require(created <= acquired < deadline <= acquired + timedelta(seconds=15) and deadline <= intent, "media_source_receive_lease")
        if committed:
            _require(acquired <= committed < deadline, "media_source_receive_commit")
    if committed is None:
        _require(blob is None and job is None and receive["state"] != "committed", "media_source_uncommitted_children")
    else:
        _binding(blob, u)
        _binding(job, u)
        _require(receive["state"] == "committed" and receive["generation"] > 0, "media_source_committed_receive")
        _require((blob["blob_id"], blob["plaintext_bytes"], blob["plaintext_sha256"], blob["declared_mime"], _time(blob["created_at"]))
            == (u["blob_id"], size, u["plaintext_sha256"], u["declared_mime"], committed), "media_source_blob_binding")
        _require(blob["payload_nonce_length"] == blob["wrap_nonce_length"] == 12 and blob["aad_version"] == 1
            and bool(re.fullmatch(r"[a-z0-9][a-z0-9_-]{0,31}", blob["key_id"])), "media_source_cipher_descriptor")
        _integer(blob["wrap_version"], 1)
        if blob["ciphertext_length"] is None:
            _require(blob["wrapped_dek_length"] is None and blob["purged_at"] is not None and terminal is not None
                and _time(blob["purged_at"]) >= terminal, "media_source_purge")
        else:
            _require(blob["ciphertext_length"] == size + 16 and blob["wrapped_dek_length"] == 48 and blob["purged_at"] is None, "media_source_cipher_length")
        _uuid(job["id"])
        _require(job["required_profile"] == 1 and _time(job["created_at"]) == committed
            and _time(job["scan_expires_at"]) == min(payload, committed + timedelta(hours=1)), "media_source_job")
        if terminal is None:
            _require(job["state"] == "pending" and job["terminal_at"] is None, "media_source_job_state")
        else:
            _require(job["state"] == ("canceled" if u["terminal_reason"] == "deleted" else "expired")
                and _time(job["terminal_at"]) == terminal, "media_source_job_state")
    envelopes = _envelopes(u, actor, delete_actor, blob, job, receive)
    _require(_unique(slot_rows, ("slot",), "media_source_slot_duplicate") == {(slot,) for slot in envelopes}, "media_source_slot_set")
    retained = 0
    for slot in slot_rows:
        _binding(slot, u)
        expected = envelopes[slot["slot"]]
        length = len(_encoded(expected).encode("utf-8"))
        _require(_encoded(_json(slot["envelope"])) == _encoded(expected)
            and 1 <= length <= 2048 and slot["canonical_bytes"] == length, "media_source_slot_canonical")
        retained += length
    _require(retained <= 65536, "media_source_metadata_budget")
    pending = int(committed is None and terminal is None)
    dimensions = (size if pending else 0, size if blob and blob["ciphertext_length"] is not None else 0,
        65536 - retained, retained, 1, pending, int(job is not None), int(receive["state"] == "held"))
    for value in (allocation, measurement):
        _require(tuple(value[key] for key in DIMENSIONS) == dimensions, "media_source_allocation")
    return dimensions


# The sole original cookie is validated inside SQL and never crosses this
# collector boundary. Neither ciphertext nor any nonce/wrapped DEK is selected.
_SOURCE_PAGE = """SELECT to_jsonb(u)-ARRAY['actor','delete_actor','ticket_id'] AS upload,
    u.actor-'cookie_hash' AS canonical_actor,u.delete_actor-'cookie_hash' AS canonical_delete_actor,
    (jsonb_typeof(u.actor)='object' AND octet_length(u.actor::text)<=2048
        AND ARRAY(SELECT jsonb_object_keys(u.actor) ORDER BY 1)=ARRAY['authenticated_at_us','cookie_hash','membership_generation','membership_id','mfa_generation','recovery_generation','session_id','user_id']
        AND jsonb_typeof(u.actor->'cookie_hash')='string' AND u.actor->>'cookie_hash' ~ '^[0-9a-f]{64}$') AS actor_control_valid,
    (u.delete_actor IS NULL OR (jsonb_typeof(u.delete_actor)='object' AND octet_length(u.delete_actor::text)<=2048
        AND ARRAY(SELECT jsonb_object_keys(u.delete_actor) ORDER BY 1)=ARRAY['authenticated_at_us','cookie_hash','membership_generation','membership_id','mfa_generation','recovery_generation','session_id','user_id']
        AND jsonb_typeof(u.delete_actor->'cookie_hash')='string' AND u.delete_actor->>'cookie_hash' ~ '^[0-9a-f]{64}$')) AS delete_control_valid,
    (EXISTS(SELECT 1 FROM public.conversations c WHERE (c.tenant_id,c.account_id,c.id)=(u.tenant_id,u.account_id,u.conversation_id))
        AND EXISTS(SELECT 1 FROM public.memberships m WHERE (m.tenant_id,m.id,m.user_id)=(u.tenant_id,u.uploader_membership_id,u.uploader_user_id))
        AND EXISTS(SELECT 1 FROM public.user_sessions s WHERE (s.id,s.user_id)=(u.uploader_session_id,u.uploader_user_id))
        AND EXISTS(SELECT 1 FROM public.billing_subscriptions s WHERE (s.tenant_id,s.id)=(a.tenant_id,a.subscription_id))
        AND EXISTS(SELECT 1 FROM public.billing_periods p WHERE (p.tenant_id,p.subscription_id,p.id)=(a.tenant_id,a.subscription_id,a.period_id))) AS parents_valid,
    to_jsonb(a) AS admission,to_jsonb(l) AS allocation,to_jsonb(m) AS measurement,to_jsonb(r) AS receive,to_jsonb(j) AS job,
    CASE WHEN b.blob_id IS NOT NULL THEN jsonb_build_object('tenant_id',b.tenant_id,'account_id',b.account_id,
        'conversation_id',b.conversation_id,'upload_id',b.upload_id,'blob_id',b.blob_id,'plaintext_bytes',b.plaintext_bytes,
        'plaintext_sha256',b.plaintext_sha256,'declared_mime',b.declared_mime,'created_at',b.created_at,'purged_at',b.purged_at,
        'ciphertext_length',octet_length(b.ciphertext),'wrapped_dek_length',octet_length(b.wrapped_dek),
        'payload_nonce_length',octet_length(b.payload_nonce),'wrap_nonce_length',octet_length(b.wrap_nonce),
        'key_id',b.key_id,'aad_version',b.aad_version,'wrap_version',b.wrap_version) END AS blob
    FROM public.media_uploads u LEFT JOIN public.media_storage_admissions a ON a.upload_id=u.id
    LEFT JOIN public.media_storage_allocations l ON l.upload_id=u.id LEFT JOIN public.media_storage_measurements m ON m.upload_id=u.id
    LEFT JOIN public.media_receive_controls r ON r.upload_id=u.id LEFT JOIN public.media_blobs b ON b.upload_id=u.id
    LEFT JOIN public.media_scan_jobs j ON j.upload_id=u.id
    WHERE ($1::uuid IS NULL OR (u.tenant_id,u.id)>($1::uuid,$2::uuid)) ORDER BY u.tenant_id,u.id LIMIT 100"""


async def verify_media_storage_resource_meter(connection, *, require_nonempty=False):
    """Independent policy1 source audit in caller's READ ONLY stable snapshot.

    The caller must also run the existing complete Python Inbox reconstruction;
    the Inbox cache/shadow join below is additional evidence, never its replacement.
    Returned fields are counts only. No application authority helper is called.
    """
    await _require_source_snapshot(connection)
    count, tenant, upload = 0, None, None
    try:
        while True:
            rows = await connection.fetch(_SOURCE_PAGE, tenant, upload)
            if not rows:
                break
            for row in rows:
                u = _json(row["upload"])
                slots = [dict(slot) for slot in await connection.fetch("""SELECT tenant_id::text,account_id::text,conversation_id::text,
                    upload_id::text,slot,envelope,canonical_bytes FROM public.media_metadata_slots WHERE upload_id=$1::uuid ORDER BY slot LIMIT 33""", UUID(u["id"]))]
                _verify_object(row, slots)
                count += 1
            u = _json(rows[-1]["upload"])
            tenant, upload = UUID(u["tenant_id"]), UUID(u["id"])
        await _verify_aggregates(connection)
        await verify_inbox_storage_bindings_0029(connection)
    except StorageValidationError:
        raise
    except (KeyError, TypeError, ValueError, OverflowError):
        raise StorageValidationError("media_source_shape") from None
    _require(not require_nonempty or count > 0, "media_audit_nonempty_required")
    return {"schema_head": "0029", "objects_checked": count, "canonical_policy": 1}


async def _require_source_snapshot(connection):
    _require(PINS_APPROVED is True, "media_catalog_pins_not_approved")
    _require(connection.is_in_transaction(), "media_audit_snapshot_required")
    _require(await connection.fetchval("SHOW transaction_isolation") in {"repeatable read", "serializable"}
        and await connection.fetchval("SHOW transaction_read_only") == "on", "media_audit_snapshot_required")
    _require(await connection.fetchval("SELECT version_num FROM public.alembic_version") == "0029", "media_audit_schema_head")


async def verify_inbox_storage_bindings_0029(connection):
    """Keep the qualified0028 receipt/first-cleanup evidence on a0029 snapshot.

    These three independent read-only checks mirror the old checker's immutable
    codec bytes, charge receipt and terminal/birth/cleanup bindings. They impose
    no zero-media premise and do not call any storage mutation/admission RPC.
    The caller must separately reconstruct Inbox source bytes/counts in Python;
    the media source audit calls this after its own independent aggregate audit.
    No source body, cookie, ciphertext or canonical receipt leaves PostgreSQL.
    """
    await _require_source_snapshot(connection)
    _require(await connection.fetchval("""SELECT EXISTS(SELECT 1 FROM public.inbox_changes c
        WHERE octet_length(public.inbox_change_metadata_v1(c))<>c.retained_metadata_bytes)""") is False,
        "media_inbox_canonical_bytes")
    _require(await connection.fetchval("""SELECT EXISTS(SELECT 1 FROM public.inbox_storage_receipt_charges q
        LEFT JOIN public.inbox_changes c ON c.id=q.receipt_id WHERE c.id IS NULL OR NOT q.charged
        OR c.tenant_id<>q.tenant_id OR c.account_id<>q.account_id OR c.sequence<>q.receipt_sequence
        OR c.retained_metadata_bytes<>q.canonical_bytes
        OR octet_length(public.inbox_change_metadata_v1(c))<>q.canonical_bytes)""") is False,
        "media_inbox_receipt_binding")
    _require(await connection.fetchval("""SELECT EXISTS(SELECT 1 FROM public.storage_cleanup_transitions t
        LEFT JOIN public.inbox_changes c ON c.id=t.receipt_id
        LEFT JOIN public.inbox_storage_receipt_charges q ON q.receipt_id=t.receipt_id
        WHERE t.receipt_id IS NULL OR c.id IS NULL OR q.receipt_id IS NULL OR NOT q.charged
        OR t.transition_xid<>q.inserted_xid OR c.tenant_id<>t.tenant_id OR c.account_id<>t.account_id
        OR c.sequence<>t.receipt_sequence OR c.object_version<>t.terminal_version
        OR c.retained_metadata_bytes<>t.canonical_bytes OR t.canonical_bytes<>q.canonical_bytes
        OR c.resource_metadata<>'{}'::jsonb OR c.conversation_id IS DISTINCT FROM t.conversation_id
        OR c.note_id IS DISTINCT FROM t.note_id OR c.label_id IS DISTINCT FROM t.label_id
        OR c.saved_reply_id IS DISTINCT FROM t.saved_reply_id
        OR (t.family='note' AND (c.action<>'note_redact' OR c.note_id IS DISTINCT FROM t.note_id
            OR c.conversation_id IS DISTINCT FROM t.conversation_id))
        OR (t.family='label' AND (c.action<>'label_archive' OR c.label_id IS DISTINCT FROM t.label_id))
        OR (t.family='saved_reply' AND (c.action<>'saved_reply_archive' OR c.saved_reply_id IS DISTINCT FROM t.saved_reply_id))
        OR t.cleanup_exempt IS DISTINCT FROM (NOT EXISTS(SELECT 1 FROM public.inbox_storage_births b
            WHERE b.tenant_id=t.tenant_id AND b.family=t.family AND b.object_id=t.object_id AND b.born_xid=t.transition_xid))
        OR (t.family='note' AND (NOT EXISTS(SELECT 1 FROM public.inbox_notes n WHERE n.tenant_id=t.tenant_id
            AND n.account_id=t.account_id AND n.conversation_id=t.conversation_id AND n.id=t.note_id
            AND n.version=t.terminal_version AND n.redacted_at IS NOT NULL)
            OR NOT EXISTS(SELECT 1 FROM public.inbox_note_revisions r WHERE r.tenant_id=t.tenant_id AND r.account_id=t.account_id
                AND r.conversation_id=t.conversation_id AND r.note_id=t.note_id AND r.version=t.terminal_version
                AND r.action='redact' AND r.body IS NULL AND r.original_content_bytes=0)))
        OR (t.family='label' AND NOT EXISTS(SELECT 1 FROM public.inbox_labels l WHERE l.tenant_id=t.tenant_id
            AND l.account_id=t.account_id AND l.id=t.label_id AND l.version=t.terminal_version AND l.archived_at IS NOT NULL))
        OR (t.family='saved_reply' AND (NOT EXISTS(SELECT 1 FROM public.inbox_saved_replies s WHERE s.tenant_id=t.tenant_id
            AND s.account_id=t.account_id AND s.id=t.saved_reply_id AND s.version=t.terminal_version AND s.archived_at IS NOT NULL)
            OR NOT EXISTS(SELECT 1 FROM public.inbox_saved_reply_revisions r WHERE r.tenant_id=t.tenant_id AND r.account_id=t.account_id
                AND r.saved_reply_id=t.saved_reply_id AND r.version=t.terminal_version AND r.action='archive'
                AND r.title IS NULL AND r.body IS NULL AND r.original_content_bytes=0))))""") is False,
        "media_inbox_cleanup_binding")


# Only source relations and standard aggregate operators occur here. Slot
# lengths were independently re-encoded above in the same stable snapshot.
_OBJECT_DIMENSIONS = """WITH slots AS(
    SELECT upload_id,sum(canonical_bytes)::numeric AS retained FROM public.media_metadata_slots GROUP BY upload_id),
    expected_objects AS(SELECT u.tenant_id,u.account_id,u.id AS upload_id,u.uploader_session_id AS session_id,
        u.uploader_user_id AS user_id,
        CASE WHEN u.committed_at IS NULL AND u.terminal_at IS NULL THEN u.declared_bytes ELSE 0 END::numeric AS payload_reserved,
        CASE WHEN b.ciphertext IS NOT NULL THEN u.declared_bytes ELSE 0 END::numeric AS payload_retained,
        65536-coalesce(s.retained,0) AS metadata_reserved,coalesce(s.retained,0) AS metadata_retained,
        1::numeric AS objects,CASE WHEN u.committed_at IS NULL AND u.terminal_at IS NULL THEN 1 ELSE 0 END::numeric AS pending,
        CASE WHEN j.id IS NOT NULL THEN 1 ELSE 0 END::numeric AS jobs,
        CASE WHEN r.state='held' THEN 1 ELSE 0 END::numeric AS receives
    FROM public.media_uploads u LEFT JOIN public.media_blobs b ON b.upload_id=u.id
    LEFT JOIN public.media_scan_jobs j ON j.upload_id=u.id LEFT JOIN public.media_receive_controls r ON r.upload_id=u.id
    LEFT JOIN slots s ON s.upload_id=u.id)
"""


async def _verify_aggregates(connection):
    children = ("media_blobs", "media_scan_jobs", "media_metadata_slots", "media_storage_admissions",
        "media_storage_allocations", "media_storage_measurements", "media_receive_controls")
    # Catch sources whose cache AND shadow disappeared; never start solely from
    # a cache join. An orphan source child is separately rejected, too.
    child_ids = " UNION ".join("SELECT upload_id FROM public." + table for table in children)
    _require(not await connection.fetchval("SELECT EXISTS(SELECT 1 FROM (" + child_ids + ") child "
        "LEFT JOIN public.media_uploads u ON u.id=child.upload_id WHERE u.id IS NULL)"), "media_orphan_source")
    tenant_sums = ",".join("sum(" + dimension + ") AS " + dimension for dimension in DIMENSIONS)
    source_expected = ",".join("coalesce(e." + dimension + ",0)" for dimension in DIMENSIONS)
    source_actual = ",".join("s." + dimension for dimension in DIMENSIONS)
    resource_actual = ",".join("m.media_" + dimension + "_bytes" for dimension in DIMENSIONS[:4])
    resource_expected = ",".join("coalesce(e." + dimension + ",0)" for dimension in DIMENSIONS[:4])
    rows_actual = ",".join("t." + dimension for dimension in DIMENSIONS[4:])
    rows_expected = ",".join("coalesce(e." + dimension + ",0)" for dimension in DIMENSIONS[4:])
    tenant_query = _OBJECT_DIMENSIONS + ", expected AS(SELECT tenant_id," + tenant_sums + " FROM expected_objects GROUP BY tenant_id), "
    tenant_query += "tenants AS(SELECT tenant_id FROM expected UNION SELECT tenant_id FROM public.media_source_usage "
    tenant_query += "UNION SELECT tenant_id FROM public.media_tenant_usage UNION SELECT tenant_id FROM public.media_resource_usage) "
    tenant_query += "SELECT EXISTS(SELECT 1 FROM tenants x LEFT JOIN expected e USING(tenant_id) "
    tenant_query += "LEFT JOIN public.media_source_usage s USING(tenant_id) LEFT JOIN public.media_tenant_usage t USING(tenant_id) "
    tenant_query += "LEFT JOIN public.media_resource_usage m USING(tenant_id) WHERE m.tenant_id IS NULL "
    tenant_query += "OR (e.tenant_id IS NOT NULL AND (s.tenant_id IS NULL OR t.tenant_id IS NULL)) "
    tenant_query += "OR ((s.tenant_id IS NULL)<>(t.tenant_id IS NULL)) "
    tenant_query += "OR (s.tenant_id IS NOT NULL AND ROW(" + source_actual + ") IS DISTINCT FROM ROW(" + source_expected + ")) "
    tenant_query += "OR (t.tenant_id IS NOT NULL AND ROW(" + rows_actual + ") IS DISTINCT FROM ROW(" + rows_expected + ")) "
    tenant_query += "OR ROW(" + resource_actual + ") IS DISTINCT FROM ROW(" + resource_expected + ") "
    tenant_query += "OR coalesce(e.objects,0)>10000 OR coalesce(e.pending,0)>100 OR coalesce(e.jobs,0)>10000 OR coalesce(e.receives,0)>100)"
    _require(not await connection.fetchval(tenant_query), "media_tenant_source_totals")
    _require(not await connection.fetchval(_OBJECT_DIMENSIONS + """, expected AS(
        SELECT tenant_id,account_id,sum(pending) AS pending FROM expected_objects GROUP BY tenant_id,account_id)
        SELECT EXISTS(SELECT 1 FROM expected e FULL JOIN public.media_account_usage a USING(tenant_id,account_id)
        WHERE (e.tenant_id IS NOT NULL AND a.tenant_id IS NULL) OR a.pending IS DISTINCT FROM coalesce(e.pending,0)
            OR a.measured_pending IS DISTINCT FROM coalesce(e.pending,0) OR coalesce(e.pending,0)>20)"""), "media_account_source_totals")
    _require(not await connection.fetchval(_OBJECT_DIMENSIONS + """, expected AS(
        SELECT session_id,min(user_id::text) AS user_id,count(DISTINCT user_id) AS users,sum(receives) AS held
        FROM expected_objects GROUP BY session_id)
        SELECT EXISTS(SELECT 1 FROM expected e FULL JOIN public.media_receive_sessions s USING(session_id)
        WHERE (e.session_id IS NOT NULL AND s.session_id IS NULL) OR s.held IS DISTINCT FROM coalesce(e.held,0)
            OR s.measured_held IS DISTINCT FROM coalesce(e.held,0) OR coalesce(e.held,0)>2 OR e.users<>1
            OR (e.session_id IS NOT NULL AND s.user_id::text IS DISTINCT FROM e.user_id)
            OR NOT EXISTS(SELECT 1 FROM public.user_sessions original_session
                WHERE (original_session.id,original_session.user_id)=(s.session_id,s.user_id)))"""), "media_session_source_totals")
    source_tenants = " UNION ".join("SELECT tenant_id FROM public." + table for table in SOURCE_TABLES)
    _require(not await connection.fetchval("SELECT EXISTS(SELECT 1 FROM (" + source_tenants + ") source "
        "LEFT JOIN public.inbox_resource_usage i USING(tenant_id) LEFT JOIN public.media_resource_usage m USING(tenant_id) "
        "WHERE i.tenant_id IS NULL OR m.tenant_id IS NULL)"), "media_inbox_missing_meter")
    _require(not await connection.fetchval("""SELECT EXISTS(SELECT 1 FROM public.inbox_resource_usage i
        FULL JOIN public.media_resource_usage m USING(tenant_id) WHERE i.tenant_id IS NULL OR m.tenant_id IS NULL
        OR i.retained_content_bytes IS DISTINCT FROM m.inbox_measured_bytes OR i.notes IS DISTINCT FROM m.inbox_measured_notes
        OR i.revisions IS DISTINCT FROM m.inbox_measured_revisions OR i.mentions IS DISTINCT FROM m.inbox_measured_mentions
        OR i.markers IS DISTINCT FROM m.inbox_measured_markers OR i.labels IS DISTINCT FROM m.inbox_measured_labels
        OR i.saved_replies IS DISTINCT FROM m.inbox_measured_saved_replies OR i.changes IS DISTINCT FROM m.inbox_measured_changes
        OR m.policy_version<>1)"""), "media_inbox_shadow_totals")


