"""Independent0030 catalogue capture and validation for backup/restore.

No migration/current authority SQL is imported. Literal pins originate in a
root-captured schema-only catalogue and remain fail-closed until reviewed.
The separate0030 source auditor reconstructs retained rows and ownership. This
module reads schema catalogues only, without application SQL/migration/model
imports. Capture is allowed before pin approval; validation is not. The caller
owns its stable read-only snapshot. Historical0028/0029 checkers stay unchanged.
"""
import hashlib
import json
import re

from inbox_storage_0028_catalog import (FUNCTION_DEFINITIONS as OLD_DEFINITIONS,
    CONSTRAINTS as OLD_CONSTRAINTS, TRIGGERS as OLD_TRIGGERS, INDEXES as OLD_INDEXES, COLUMNS as OLD_COLUMNS)
from media_storage_0029_catalog import CATALOG_PINS as PREVIOUS_PINS
from media_process_0030_catalog import CATALOG_PINS, PINS_APPROVED


OWNER = "messenger_media_storage_owner"
MAINTENANCE = "messenger_media_maintenance"
SUPERVISOR = "messenger_media_supervisor"
PRINCIPALS = (OWNER, MAINTENANCE, SUPERVISOR)
OLD_TABLES = ("media_resource_usage", "inbox_storage_births", "inbox_storage_receipt_charges", "storage_cleanup_transitions")
MEDIA_TABLES = ("media_uploads", "media_blobs", "media_scan_jobs", "media_metadata_slots",
    "media_storage_admissions", "media_storage_allocations", "media_storage_measurements", "media_source_usage",
    "media_tenant_usage", "media_account_usage", "media_receive_controls", "media_receive_sessions")
PROCESS_TABLES = ("media_process_domain", "media_process_owners", "media_receive_ownership")
TABLES = (*OLD_TABLES, *MEDIA_TABLES, *PROCESS_TABLES)
CODECS = ("storage_json_quote_v1", "storage_json_walk_v1", "storage_canonical_json_v1", "inbox_change_metadata_v1")
SOURCE_TABLES = ("inbox_notes", "inbox_note_revisions", "inbox_note_mentions", "inbox_read_markers",
    "inbox_mention_receipts", "inbox_labels", "inbox_saved_replies", "inbox_saved_reply_revisions", "inbox_changes")
OLD_READ = (*SOURCE_TABLES, "inbox_resource_usage", "billing_subscriptions", "billing_periods")
LOCK_TABLES = ("messenger_accounts", "conversations", "memberships")
RUNTIME_FUNCTIONS = ("inbox_storage_prepare", "inbox_storage_charge", "media_scope_resolve", "media_intent_replay",
    "media_intent_create", "media_commit_replay", "media_metadata_get", "media_metadata_list", "media_delete_replay", "media_delete",
    "media_process_owner_verify", "media_process_owner_lock", "media_process_receive_claim",
    "media_process_receive_release", "media_process_bytes_commit")
MAINTENANCE_FUNCTIONS = ("media_expire_account", "media_purge_account")
SUPERVISOR_FUNCTIONS = ("media_process_domain_activate", "media_process_owner_register", "media_process_owner_mark_dead",
    "media_process_owner_discover", "media_process_receive_reap", "media_process_owner_retire")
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

# These interfaces are literal contract expectations, not application imports.
# The three bound mutators preserve the independently pinned0029 argument tail.
_AUTH_ARGUMENTS = "domain_uuid uuid, owner_uuid uuid, owner_secret text"
_PROCESS_ARGUMENTS = {
    "media_process_require_rc": "",
    "media_process_auth": _AUTH_ARGUMENTS + ", exclusive_owner boolean",
    "media_process_owner_verify": _AUTH_ARGUMENTS,
    "media_process_owner_lock": _AUTH_ARGUMENTS,
    "media_process_domain_activate": "expected_domain_uuid uuid, new_domain_uuid uuid",
    "media_process_owner_register": "domain_uuid uuid, owner_uuid uuid, owner_secret_verifier bytea, supervisor_uuid uuid, supervisor_epoch bigint, host_uuid uuid, driver text, native_pid bigint, native_birth numeric",
    "media_process_owner_mark_dead": "domain_uuid uuid, owner_uuid uuid, supervisor_uuid uuid, supervisor_epoch bigint, host_uuid uuid, driver text, native_pid bigint, native_birth numeric, exit_code bigint",
    "media_process_owner_discover": "domain_uuid uuid, owner_uuid uuid, after_upload_uuid uuid, maximum integer",
    "media_process_owner_retire": "domain_uuid uuid, owner_uuid uuid",
    "media_process_receive_reap": "domain_uuid uuid, owner_uuid uuid, upload_uuid uuid, lease_uuid uuid, lease_generation bigint",
    "media_process_verify_binding": "upload_uuid uuid",
    "media_process_equal_guard": "",
    "media_process_protected_guard": "",
}
_BOUND_MUTATORS = {"media_process_receive_claim": "media_receive_claim",
    "media_process_receive_release": "media_receive_release", "media_process_bytes_commit": "media_bytes_commit"}
_TYPE_IDENTITIES = {"uuid": "pg_catalog.uuid", "text": "pg_catalog.text", "bytea": "pg_catalog.bytea",
    "bigint": "pg_catalog.int8", "numeric": "pg_catalog.numeric", "integer": "pg_catalog.int4",
    "boolean": "pg_catalog.bool"}
_PIN_GROUPS = ("tables", "functions", "triggers", "policies", "constraints", "indexes", "columns")


class StorageValidationError(ValueError):
    """Fixed safe diagnostic code; no private source values in messages."""


def _require(condition, code):
    if condition is not True:
        raise StorageValidationError(code)


def _hash(value):
    _require(isinstance(value, str), "media_catalog_text_shape")
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def _encoded(value):
    return json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":"), allow_nan=False)


def _roles(restricted_roles):
    _require(type(restricted_roles) in (list, tuple), "media_checker_roles_invalid")
    roles = [*restricted_roles, "messenger_inbox_maintenance", "messenger_inbox_realtime_maintenance", *PRINCIPALS]
    _require(len(restricted_roles) == 4 and restricted_roles[0] == "messenger_runtime"
        and all(type(role) is str and re.fullmatch(r"[a-z_][a-z0-9_]{0,62}", role) for role in roles)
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
        or privilege == "UPDATE" and table in TABLES
        or privilege == "DELETE" and table in PROCESS_TABLES)


def _column_allowed(role, table, column, privilege):
    return _table_allowed(role, table, privilege) or role == OWNER and privilege == "UPDATE" and (
        table == "inbox_resource_usage" and column in {*COUNTERS, "retained_content_bytes", "updated_at"}
        or table in {*LOCK_TABLES, "billing_subscriptions", "billing_periods"} and column == "id")


def _function_allowed(role, name):
    return (role == OWNER or role == "messenger_runtime" and name in RUNTIME_FUNCTIONS
        or role == MAINTENANCE and name in MAINTENANCE_FUNCTIONS
        or role == SUPERVISOR and name in SUPERVISOR_FUNCTIONS)


def validate_storage_protections(actual, administrator, restricted_roles, *, normalize_check, maintenance_login=False):
    """Validate only0030 with approved independent literal catalogue evidence."""
    try:
        return _validate_storage_protections(actual, administrator, restricted_roles,
            normalize_check=normalize_check, maintenance_login=maintenance_login)
    except StorageValidationError:
        raise
    except (KeyError, TypeError, ValueError, OverflowError, RecursionError):
        raise StorageValidationError("media_process_catalog_shape") from None


def _validate_storage_protections(actual, administrator, restricted_roles, *, normalize_check, maintenance_login=False):
    """``normalize_check`` must be the reviewed Boolean-tree parser.

    ``maintenance_login`` is the explicit expected provisioned state; neither
    value grants membership, ownership or data capability. Owner always NOLOGIN.
    No pin is calculated from current migration/authority source at validation.
    """
    _require(PINS_APPROVED is True, "media_process_catalog_pins_not_approved")
    _require(type(CATALOG_PINS) is dict and set(CATALOG_PINS) == set(_PIN_GROUPS)
        and all(type(CATALOG_PINS[group]) is list and CATALOG_PINS[group] for group in _PIN_GROUPS),
        "media_process_catalog_pins_invalid")
    _require(type(maintenance_login) is bool, "media_maintenance_login_expectation")
    roles = _roles(restricted_roles)
    _require(administrator not in roles and callable(normalize_check), "media_checker_roles_invalid")
    required = {"schema_head", "tables", "functions", "triggers", "policies", "constraints", "indexes", "columns",
        "privileges", "column_privileges", "function_privileges", "role_state", "function_acls", "table_acls",
        "column_acls", "default_acls", "schema_acls", "nonpublic_owner_acls", "principal_table_privileges",
        "principal_column_privileges", "principal_function_privileges", "principal_schema_privileges",
        "principal_default_acls", "principal_object_acls", "principal_ownership", "revision_protections",
        "table_storage", "parameter_acls", "ownership_boundary", "principal_sequence_privileges", "principal_extra_acls"}
    _require(isinstance(actual, dict) and set(actual) == required and actual["schema_head"] == "0030", "media_catalog_shape")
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
        "ownership_boundary": "role unexpected_owned_objects", "table_storage": "relname kind persistence",
        "principal_sequence_privileges": "role schema object privilege allowed"}
    for group, shape in shapes.items():
        _require(isinstance(actual[group], list) and all(isinstance(row, dict) and set(row) == set(shape.split()) for row in actual[group]), "media_catalog_row_shape_" + group)
    # Root has not yet confirmed the non-interface group cardinalities. Their
    # approved literal rowsets determine counts; no proposed count is accepted
    # as actual catalogue evidence. Tables/functions also have fixed contracts.
    counts = {group: len(CATALOG_PINS[group]) for group in _PIN_GROUPS}
    _require(counts["tables"] == 19 and counts["functions"] == 59, "media_process_catalog_contract_count")
    for group, count in counts.items():
        _require(len(actual[group]) == count == len(CATALOG_PINS[group]), "media_catalog_count_" + group)
    tables = []
    for row in actual["tables"]:
        _require(row["owner"] == administrator, "media_table_owner")
        _require(row["relrowsecurity"] is True and row["relforcerowsecurity"] is True, "media_table_rls")
        tables.append({key: value for key, value in row.items() if key != "owner"})
    _same_rows(tables, CATALOG_PINS["tables"], ("relname",), "media_table_catalog")
    _require({row["relname"] for row in tables} == set(TABLES), "media_table_catalog")
    _same_rows(actual["table_storage"], [{"relname": table, "kind": "r", "persistence": "p"} for table in TABLES],
        ("relname",), "media_relation_durability")
    _require(actual["parameter_acls"] == [], "media_parameter_capability")
    _require(actual["principal_extra_acls"] == [], "media_process_extra_object_capability")
    sequence_rows = actual["principal_sequence_privileges"]
    _unique(sequence_rows, ("role", "schema", "object", "privilege"), "media_process_sequence_duplicate")
    sequences = {(row["schema"], row["object"]) for row in sequence_rows}
    _require({(row["role"], row["schema"], row["object"], row["privilege"]) for row in sequence_rows}
        == {(role, schema, name, privilege) for role in PRINCIPALS for schema, name in sequences
            for privilege in ("SELECT", "UPDATE", "USAGE")}, "media_process_sequence_matrix")
    _require(all(row["allowed"] is False for row in sequence_rows), "media_process_sequence_capability")
    _same_rows(actual["ownership_boundary"], [{"role": role, "unexpected_owned_objects": 0} for role in roles],
        ("role",), "media_unexpected_owned_capability")
    functions = actual["functions"]
    _unique(functions, ("proname", "identity_arguments"), "media_function_duplicate")
    pins = {row["header"]["proname"]: row for row in CATALOG_PINS["functions"]}
    previous = {row["header"]["proname"]: row for row in PREVIOUS_PINS["functions"]}
    _require(len(pins) == 59 and len(previous) == 43
        and set(pins) == set(previous) | set(_PROCESS_ARGUMENTS) | set(_BOUND_MUTATORS), "media_process_function_contract")
    _require({row["proname"] for row in functions} == set(pins), "media_function_set")
    for row in functions:
        pin = pins[row["proname"]]
        _require({key: value for key, value in row.items() if key not in {"source", "definition"}} == pin["header"], "media_function_header")
        _require(_hash(row["source"]) == pin["source_sha256"] and _hash(row["definition"]) == pin["definition_sha256"], "media_function_body")
        body = re.search(r"\bAS\s+(\$[A-Za-z0-9_]*\$)(.*?)\1", row["definition"], re.IGNORECASE | re.DOTALL)
        _require(bool(body) and body.group(2) == row["source"], "media_function_source_mismatch")
        _require(not re.search(r"\bEXECUTE\b|\bpg_temp\b", row["source"], re.IGNORECASE), "media_function_dynamic_sql")
        _require(row["kind"] == "f" and type(row["argument_defaults"]) is int
            and row["argument_defaults"] == (8 if row["proname"] == "inbox_storage_charge" else 0),
            "media_process_function_kind_defaults")
        _require(row["argument_modes"] == (["i", "i", "i", "i", "t", "t", "t"]
            if row["proname"] == "storage_json_walk_v1" else None), "media_process_function_argument_modes")
        if row["proname"] not in previous:
            _validate_process_function(row, previous)
        if row["proname"] in OLD_DEFINITIONS:
            _require(_hash(row["definition"]) == OLD_DEFINITIONS[row["proname"]], "media_previous_function_changed")
    for group, fields in (("triggers", ("relname", "tgname")), ("policies", ("tablename", "policyname")),
        ("indexes", ("tablename", "indexname")), ("columns", ("relname", "attnum"))):
        _same_rows(actual[group], CATALOG_PINS[group], fields, "media_catalog_" + group)
    _validate_process_triggers_and_policies(actual)
    constraints = [{**row, "definition": normalize_check(row["definition"]) if row["kind"] == "c" else row["definition"]}
        for row in actual["constraints"]]
    expected_constraints = [{**row, "definition": normalize_check(row["definition"]) if row["kind"] == "c" else row["definition"]}
        for row in CATALOG_PINS["constraints"]]
    _same_rows(constraints, expected_constraints, ("relname", "conname"), "media_catalog_constraints")
    _validate_previous_catalog(actual, previous, normalize_check)
    # Retain the independent0028 pins as an additional historical boundary.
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
        if row["rolname"] in {OWNER, SUPERVISOR}:
            _require(row["rolcanlogin"] is False, "media_owner_login")
        if row["rolname"] == MAINTENANCE:
            _require(row["rolcanlogin"] is maintenance_login, "media_maintenance_login")
    _validate_effective_privileges(actual, roles, pins, administrator)
    _validate_raw_acls(actual, administrator, roles, pins)
    _validate_revision_protections(actual["revision_protections"], administrator, roles)
    maintenance = next(row for row in actual["role_state"] if row["rolname"] == MAINTENANCE)
    return {"schema_head": "0030", **counts, "maintenance_login": maintenance["rolcanlogin"], "supervisor_login": False}


def _validate_process_function(row, previous):
    name = row["proname"]
    if name in _BOUND_MUTATORS:
        old = previous[_BOUND_MUTATORS[name]]["header"]
        arguments = _AUTH_ARGUMENTS + ", " + old["identity_arguments"]
        types = ["pg_catalog.uuid", "pg_catalog.uuid", "pg_catalog.text", *old["argument_types"]]
    else:
        arguments = _PROCESS_ARGUMENTS[name]
        types = [_TYPE_IDENTITIES[argument.strip().split(" ", 1)[1]] for argument in arguments.split(",") if argument]
    trigger = name in {"media_process_equal_guard", "media_process_protected_guard"}
    _require(row["identity_arguments"] == arguments and row["argument_types"] == row["all_argument_types"] == types
        and row["argument_modes"] is None and row["prosecdef"] is (name != "media_process_protected_guard")
        and row["owner"] == OWNER and row["language"] == "plpgsql" and row["function_schema"] == "public"
        and row["public_execute"] is False and row["proconfig"] == ["search_path=pg_catalog"]
        and row["volatility"] == "v" and row["parallel"] == "u"
        and row["return_type_identity"] == ("pg_catalog.trigger" if trigger else "pg_catalog.jsonb")
        and row["result_definition"] == ("trigger" if trigger else "jsonb"), "media_process_function_interface")


def _validate_process_triggers_and_policies(actual):
    expected = {(table, "media_process_protected_guard") for table in PROCESS_TABLES}
    expected |= {(table, "media_process_equal_guard") for table in ("media_receive_controls", "media_receive_ownership")}
    rows = [row for row in actual["triggers"] if row["tgname"].startswith("media_process_")]
    _require(_unique(rows, ("relname", "tgname"), "media_process_trigger_duplicate") == expected,
        "media_process_trigger_set")
    for row in rows:
        deferred = row["tgname"] == "media_process_equal_guard"
        _require(row["enabled"] == "O" and row["tgdeferrable"] is deferred and row["tginitdeferred"] is deferred
            and row["function_name"] == row["tgname"] and row["function_schema"] == "public", "media_process_trigger")
    policies = [row for row in actual["policies"] if row["tablename"] in PROCESS_TABLES]
    _require(_unique(policies, ("tablename", "policyname"), "media_process_policy_duplicate")
        == {(table, "media_process_owner") for table in PROCESS_TABLES}, "media_process_policy_set")
    for row in policies:
        _require(row["permissive"] == "PERMISSIVE" and row["roles"] == [OWNER] and row["cmd"] == "ALL"
            and row["qual"] == row["with_check"] == "true", "media_process_policy")


def _validate_previous_catalog(actual, previous, normalize_check):
    """Require the real old rowsets unchanged; never synthesize a0029 head."""
    functions = {row["proname"]: row for row in actual["functions"]}
    for name, pin in previous.items():
        row = functions[name]
        _require({field: row[field] for field in pin["header"]} == pin["header"]
            and _hash(row["source"]) == pin["source_sha256"]
            and _hash(row["definition"]) == pin["definition_sha256"], "media_process_previous_function_changed")
    previous_tables = set(OLD_TABLES) | set(MEDIA_TABLES)
    for group, fields, table_field in (("tables", ("relname",), "relname"),
            ("constraints", ("relname", "conname"), "relname"),
            ("indexes", ("tablename", "indexname"), "tablename"),
            ("columns", ("relname", "attnum"), "relname"),
            ("policies", ("tablename", "policyname"), "tablename")):
        expected = PREVIOUS_PINS[group]
        if group == "indexes":
            keys = {(row["tablename"], row["indexname"]) for row in expected}
            rows = [row for row in actual[group] if row[table_field] in previous_tables
                or (row["tablename"], row["indexname"]) in keys]
        elif group == "policies":
            tables = {row[table_field] for row in expected}
            rows = [row for row in actual[group] if row[table_field] in tables]
        else:
            rows = [row for row in actual[group] if row[table_field] in previous_tables]
        if group == "tables":
            rows = [{key: value for key, value in row.items() if key != "owner"} for row in rows]
        if group == "constraints":
            rows = [{**row, "definition": normalize_check(row["definition"]) if row["kind"] == "c" else row["definition"]} for row in rows]
            expected = [{**row, "definition": normalize_check(row["definition"]) if row["kind"] == "c" else row["definition"]} for row in expected]
        _same_rows(rows, expected, fields, "media_process_previous_" + group + "_changed")
    triggers = {(row["relname"], row["tgname"]): row for row in actual["triggers"]}
    for row in PREVIOUS_PINS["triggers"]:
        _require(triggers.get((row["relname"], row["tgname"])) == row, "media_process_previous_trigger_changed")


def _validate_revision_protections(actual, administrator, roles):
    """Retain the exact administrator-owned revision-column capability boundary."""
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

    # All three principals are checked across every user namespace,
    # including effective PUBLIC grants, not merely direct protected-table ACLs.
    for group, is_column in (("principal_table_privileges", False), ("principal_column_privileges", True)):
        rows = actual[group]
        fields = ("role", "schema", "object", "column", "privilege") if is_column else ("role", "schema", "object", "privilege")
        _unique(rows, fields, "media_principal_privilege_duplicate")
        if is_column:
            objects = {(r["schema"], r["object"], r["column"]) for r in rows}
            expected_keys = {(role, schema, table, column, privilege) for role in PRINCIPALS
                for schema, table, column in objects for privilege in COLUMN_PRIVILEGES}
        else:
            objects = {(r["schema"], r["object"]) for r in rows}
            expected_keys = {(role, schema, table, privilege) for role in PRINCIPALS
                for schema, table in objects for privilege in ALL_TABLE_PRIVILEGES}
        _require({tuple(row[field] for field in fields) for row in rows} == expected_keys, "media_principal_privilege_matrix")
        for role in PRINCIPALS:
            _require(all(any(r["role"] == role and r["schema"] == "public" and r["object"] == table for r in rows) for table in TABLES), "media_principal_privilege_coverage")
        for row in rows:
            allowed = row["schema"] == "public" and (_column_allowed(row["role"], row["object"], row["column"], row["privilege"])
                if is_column else _table_allowed(row["role"], row["object"], row["privilege"]))
            _require(row["role"] in set(PRINCIPALS) and row["allowed"] is allowed, "media_principal_effective_data")
    schemas = actual["principal_schema_privileges"]
    _unique(schemas, ("role", "schema"), "media_principal_schema_duplicate")
    _require({(r["role"], r["schema"]) for r in schemas} == {(role, schema) for role in PRINCIPALS
        for schema in {r["schema"] for r in schemas}}, "media_principal_schema_matrix")
    _require(all(any(r["role"] == role and r["schema"] == "public" for r in schemas) for role in PRINCIPALS), "media_principal_schema_coverage")
    for row in schemas:
        _require(row["role"] in set(PRINCIPALS) and not row["can_create"] and row["can_use"] is (row["schema"] == "public"), "media_principal_schema")
    functions = actual["principal_function_privileges"]
    _unique(functions, ("role", "schema", "proname", "identity_arguments"), "media_principal_function_duplicate")
    _require({(r["role"], r["schema"], r["proname"], r["identity_arguments"]) for r in functions}
        == {(role, schema, name, args) for role in PRINCIPALS
            for schema, name, args in {(r["schema"], r["proname"], r["identity_arguments"]) for r in functions}}, "media_principal_function_matrix")
    for role in PRINCIPALS:
        _require(all(any(r["role"] == role and r["schema"] == "public" and r["proname"] == name
            and r["identity_arguments"] == pin["header"]["identity_arguments"] for r in functions) for name, pin in pins.items()), "media_principal_function_coverage")
    for row in functions:
        _require(row["role"] in set(PRINCIPALS), "media_principal_function_role")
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
    _require(_unique(actual["principal_ownership"], ("rolname",), "media_principal_ownership_duplicate")
        == {(role,) for role in PRINCIPALS}, "media_principal_ownership_coverage")
    for row in actual["principal_ownership"]:
        _require(not row["owns_relation"] and not row["owns_schema"] and not row["owns_database"]
            and row["function_count"] == (len(pins) if row["rolname"] == OWNER else 0), "media_principal_ownership")


def _validate_raw_acls(actual, administrator, roles, pins):
    expected_functions = ({(name, OWNER) for name in pins} | {(name, "messenger_runtime") for name in RUNTIME_FUNCTIONS}
        | {(name, MAINTENANCE) for name in MAINTENANCE_FUNCTIONS} | {(name, SUPERVISOR) for name in SUPERVISOR_FUNCTIONS})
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
    expected_seen |= {("function", "public", name, pins[name]["header"]["identity_arguments"], SUPERVISOR, "EXECUTE") for name in SUPERVISOR_FUNCTIONS}
    expected_seen |= {("schema", "public", "public", "", role, "USAGE") for role in PRINCIPALS}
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
    """Capture raw schema-only groups, even while independent pins are unapproved.

    The supplied four roles are runtime/identity/fake/ingress. This collector
    adds the isolated maintenance, owner and supervisor principals itself.
    It never creates a snapshot, performs DDL or reads operational source rows.
    """
    _require(connection.is_in_transaction(), "media_process_catalog_snapshot_required")
    _require(await connection.fetchval("SHOW transaction_isolation") in {"repeatable read", "serializable"}
        and await connection.fetchval("SHOW transaction_read_only") == "on", "media_process_catalog_snapshot_required")
    revisions = await connection.fetch("SELECT version_num FROM public.alembic_version ORDER BY version_num")
    _require(len(revisions) == 1 and revisions[0]["version_num"] == "0030", "media_process_catalog_schema_head")
    core = await _collect_core(connection, restricted_roles)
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
    principals = list(PRINCIPALS)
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
    core["principal_sequence_privileges"] = [dict(row) for row in await connection.fetch("""SELECT r.rolname AS role,
        n.nspname AS schema,c.relname AS object,p.privilege,
        CASE WHEN c.relkind='S' THEN has_sequence_privilege(r.oid,c.oid,p.privilege) ELSE false END AS allowed
        FROM pg_roles r CROSS JOIN pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace
        CROSS JOIN unnest(ARRAY['SELECT','UPDATE','USAGE']) p(privilege)
        WHERE r.rolname=ANY($1::text[]) AND c.relkind='S' AND n.nspname NOT IN('pg_catalog','information_schema')
        AND n.nspname NOT LIKE 'pg_toast%' ORDER BY r.rolname,n.nspname,c.relname,p.privilege""", principals)]
    core["principal_extra_acls"] = [dict(row) for row in await connection.fetch("""WITH grants AS(
        SELECT 'language'::text AS kind,c.lanname::text AS object,a.* FROM pg_language c,LATERAL aclexplode(c.lanacl) a
        UNION ALL SELECT 'tablespace',c.spcname::text,a.* FROM pg_tablespace c,LATERAL aclexplode(c.spcacl) a
        UNION ALL SELECT 'foreign_server',c.srvname::text,a.* FROM pg_foreign_server c,LATERAL aclexplode(c.srvacl) a
        UNION ALL SELECT 'foreign_data_wrapper',c.fdwname::text,a.* FROM pg_foreign_data_wrapper c,LATERAL aclexplode(c.fdwacl) a
        UNION ALL SELECT 'large_object',c.oid::text,a.* FROM pg_largeobject_metadata c,LATERAL aclexplode(c.lomacl) a)
        SELECT kind,object,pg_get_userbyid(grantee) AS grantee,pg_get_userbyid(grantor) AS grantor,
            privilege_type,is_grantable FROM grants
        WHERE grantee=ANY(ARRAY(SELECT oid FROM pg_roles WHERE rolname=ANY($1::text[])))
        ORDER BY kind,object,grantee,privilege_type""", principals)]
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
    _require(present == len(TABLES), "media_schema_incomplete")
    roles = _roles(restricted_roles)
    tables = await connection.fetch("""SELECT c.relname,r.rolname AS owner,c.relrowsecurity,c.relforcerowsecurity
        FROM pg_class c JOIN pg_roles r ON r.oid=c.relowner WHERE c.relnamespace='public'::regnamespace
        AND c.relname=ANY($1::text[]) ORDER BY c.relname""", TABLES)
    functions = await connection.fetch("""SELECT p.proname,p.prosecdef,p.provolatile::text AS volatility,
        p.proparallel::text AS parallel,p.proconfig,r.rolname AS owner,
        p.prokind::text AS kind,p.proargmodes::text[] AS argument_modes,p.pronargdefaults AS argument_defaults,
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
