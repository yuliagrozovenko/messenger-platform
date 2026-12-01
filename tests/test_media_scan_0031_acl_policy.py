"""Handwritten scanner ACL cases; no local work artifact or database required."""
from copy import deepcopy

import pytest

from messenger_platform_api._media_scan_0031.acl_policy import ScannerAclPolicyError, validate_scanner_local_acl


SCANNER = "messenger_media_scanner"
OWNER = "messenger_media_storage_owner"
ROLES = (SCANNER, OWNER, "messenger_media_maintenance", "messenger_media_supervisor")
# These independent fixture facts describe the captured interface, not a source
# or body copied from the SQL implementation under test.
RPC = (
    ("media_scan_capture", "tenant_uuid uuid, account_uuid uuid, job_uuid uuid, worker_uuid uuid, lease_uuid uuid, lease_secret bytea, lease_generation bigint, observation_uuid uuid, request_sha256 text, structural_result jsonb, antivirus_result jsonb", "pg_catalog.jsonb", "2c2e9cb9e12d7bca70f8a247d9abb099faef1b03039ffea37313dbf76d174e6b"),
    ("media_scan_claim", "tenant_uuid uuid, account_uuid uuid, job_uuid uuid, worker_uuid uuid, request_uuid uuid, lease_uuid uuid, lease_secret bytea, lookup_only boolean", "pg_catalog.jsonb", "1738c1aa4c94f0dc52eb4594f604e66d271520bd6db9207a30f0225aa5f9a73c"),
    ("media_scan_discover", "tenant_uuid uuid, account_uuid uuid, purpose text, after_created_at timestamp with time zone, after_job_uuid uuid, maximum integer", "pg_catalog.jsonb", "35598ffa5faf61f49988d843e3df6cffb2f9869b452d0ca0e266a0a21065fe3c"),
    ("media_scan_find_observation", "tenant_uuid uuid, account_uuid uuid, job_uuid uuid, lease_generation bigint, observation_uuid uuid, request_sha256 text", "pg_catalog.jsonb", "ccd68d421da17db24e3444b20b01ddd878d177b7e582bbf16f556b26ae4deaa3"),
    ("media_scan_finish", "tenant_uuid uuid, account_uuid uuid, job_uuid uuid, worker_uuid uuid, lease_uuid uuid, lease_secret bytea, lease_generation bigint, finish_uuid uuid, completion_code text", "pg_catalog.jsonb", "b1f56152fb3bf1dffa88692b8e2ecc3aa984ee54ba5258d963785da171f038d2"),
    ("media_scan_project", "tenant_uuid uuid, account_uuid uuid, job_uuid uuid, lease_generation bigint, observation_uuid uuid, request_sha256 text", "pg_catalog.jsonb", "270789dd5612ec4e36f6ee2cc2d287caeca68bd8440da8b8b05a3e96651a8714"),
    ("media_scan_read_envelope", "tenant_uuid uuid, account_uuid uuid, job_uuid uuid, worker_uuid uuid, lease_uuid uuid, lease_secret bytea, lease_generation bigint", "pg_catalog.record", "a426952030057461684854c8fdbcf59df71c4be58af4d4d4d5d43da5909da788"),
)
PUBLIC_TRIGGERS = (
    ("billing_catalog_immutable", "2870f963c52d2bc0f051debb6a61914b7e07fb3d0bdb3b24342ade9a8241047b"),
    ("billing_change_immutable", "59177afbdb004988dd42d625298f24f588db8b20cc6c2e3b42dd6002e499e78e"),
    ("billing_fake_event_guard", "d2be4a83216b14b01efb65d14924b708457cfc5f6296fdd39dfec60b01ff6c10"),
    ("billing_fake_object_guard", "4b7e6a80df14072581286696347921ee8ef0993cf8eedf18825b0b0aa2f5f110"),
    ("billing_payment_attempt_guard", "fba61fd8e842af015d9f004e5de68ed1814488b2880b3af393a0cf9a48290d4d"),
    ("billing_payment_evidence_immutable", "e79299c26b885259e28d1ade1af4fa1d9b37c5e2633479f2b9ae587c6c02a4e9"),
    ("billing_payment_raw_guard", "1af26b427fea27b01c3489d707bd4bd2741ff05af9d4d1910a7da5926a657040"),
    ("usage_billing_period_immutable", "0f979f0c0002bc908daf6075d29e6190cd5c2f905c8c6674bced76ce8ffd165f"),
)


@pytest.fixture
def local():
    names = """tables functions triggers policies constraints indexes columns privileges column_privileges
        function_privileges role_state function_acls table_acls column_acls default_acls schema_acls
        nonpublic_owner_acls principal_table_privileges principal_column_privileges principal_function_privileges
        principal_schema_privileges principal_default_acls principal_object_acls principal_ownership
        revision_protections table_storage parameter_acls ownership_boundary principal_sequence_privileges principal_extra_acls""".split()
    value = {name: [] for name in names}
    value["schema_head"] = "0031"
    value["tables"] = [{"relname": "sample", "owner": "postgres", "relrowsecurity": True, "relforcerowsecurity": True}]
    value["columns"] = [{"relname": "sample", "attname": "id", "attnum": 1, "attnotnull": True,
        "datatype": "uuid", "type_identity": "pg_catalog.uuid", "generated": "", "default_expression": None}]
    value["ownership_boundary"] = [{"role": SCANNER, "unexpected_owned_objects": 0}]
    for name, args, result, _ in RPC:
        value["functions"].append({"proname": name, "identity_arguments": args, "argument_types": [],
            "all_argument_types": [], "argument_modes": None, "return_type_identity": result,
            "result_definition": "fixture", "language": "plpgsql", "owner": OWNER, "prosecdef": True,
            "volatility": "v", "parallel": "u", "proconfig": ["search_path=pg_catalog"],
            "public_execute": False, "kind": "f", "argument_defaults": 0, "source": "fixture",
            "definition": "fixture", "function_schema": "public"})
        value["function_privileges"].append({"role": SCANNER, "proname": name,
            "identity_arguments": args, "allowed": True})
    for role in ROLES:
        for privilege in "SELECT INSERT UPDATE DELETE TRUNCATE REFERENCES TRIGGER MAINTAIN".split():
            value["principal_table_privileges"].append({"role": role, "schema": "public", "object": "sample",
                "privilege": privilege, "allowed": role == OWNER and privilege == "SELECT"})
            if role == SCANNER:
                value["privileges"].append({"role": role, "table": "sample", "privilege": privilege, "allowed": False})
        for privilege in "SELECT INSERT UPDATE REFERENCES".split():
            value["principal_column_privileges"].append({"role": role, "schema": "public", "object": "sample",
                "column": "id", "privilege": privilege, "allowed": role == OWNER and privilege == "SELECT"})
            if role == SCANNER:
                value["column_privileges"].append({"role": role, "table": "sample", "column": "id",
                    "privilege": privilege, "allowed": False})
        value["principal_schema_privileges"].append({"role": role, "schema": "public", "can_create": False, "can_use": True})
        value["principal_ownership"].append({"rolname": role, "owns_relation": False, "owns_schema": False,
            "owns_database": False, "function_count": 90 if role == OWNER else 0})
        for name, args, result, digest in RPC:
            value["principal_function_privileges"].append({"role": role, "schema": "public", "proname": name,
                "identity_arguments": args, "prosecdef": True, "return_type_identity": result, "owner": OWNER,
                "source_sha256": digest, "language": "plpgsql", "kind": "f", "allowed": role in {SCANNER, OWNER}})
        for name, digest in PUBLIC_TRIGGERS:
            value["principal_function_privileges"].append({"role": role, "schema": "public", "proname": name,
                "identity_arguments": "", "prosecdef": False, "return_type_identity": "pg_catalog.trigger",
                "owner": "postgres", "source_sha256": digest, "language": "plpgsql", "kind": "f", "allowed": True})
    for name, args, _, _ in RPC:
        value["function_acls"].append({"proname": name, "identity_arguments": args, "grantee": SCANNER,
            "grantor": OWNER, "privilege_type": "EXECUTE", "is_grantable": False})
        value["principal_object_acls"].append({"kind": "function", "schema": "public", "object": name,
            "column_name": args, "object_owner": OWNER, "grantee": SCANNER, "grantor": OWNER,
            "privilege_type": "EXECUTE", "is_grantable": False})
    value["principal_object_acls"].append({"kind": "schema", "schema": "public", "object": "public",
        "column_name": "", "object_owner": "pg_database_owner", "grantee": SCANNER,
        "grantor": "pg_database_owner", "privilege_type": "USAGE", "is_grantable": False})
    value["principal_extra_acls"] = [{"kind": "language", "object": name, "grantee": "PUBLIC",
        "grantor": "postgres", "privilege_type": "USAGE", "is_grantable": False}
        for name in ("c", "internal", "plpgsql", "sql")]
    return value


def invalid(local):
    with pytest.raises(ScannerAclPolicyError) as raised:
        validate_scanner_local_acl(local)
    assert str(raised.value) == "media_scan_scanner_local_acl_invalid"


def test_scanner_policy_accepts_exact_direct_and_effective_scope(local):
    original = deepcopy(local)
    assert validate_scanner_local_acl(local) is None
    assert local == original


@pytest.mark.parametrize("group", ["function_acls", "principal_object_acls", "principal_table_privileges",
    "principal_column_privileges", "principal_function_privileges", "principal_schema_privileges", "principal_ownership"])
def test_missing_or_duplicate_row_fails(local, group):
    missing = deepcopy(local)
    missing[group].pop(0)
    invalid(missing)
    duplicate = deepcopy(local)
    duplicate[group].append(deepcopy(duplicate[group][0]))
    invalid(duplicate)


@pytest.mark.parametrize("mutation", ["wrong_grantor", "grant_option", "missing_usage", "extra_table"])
def test_direct_grants_are_scoped(local, mutation):
    if mutation == "wrong_grantor":
        local["function_acls"][0]["grantor"] = "postgres"
    elif mutation == "grant_option":
        local["principal_object_acls"][0]["is_grantable"] = True
    elif mutation == "missing_usage":
        local["principal_object_acls"].pop()
    else:
        local["principal_object_acls"].append({"kind": "table", "schema": "public", "object": "sample",
            "column_name": "", "object_owner": "postgres", "grantee": SCANNER, "grantor": "postgres",
            "privilege_type": "SELECT", "is_grantable": False})
    invalid(local)


@pytest.mark.parametrize("kind", ["hash", "definer", "extra_function", "legacy_missing", "signature"])
def test_effective_function_identity_is_not_just_a_name(local, kind):
    scanner = [row for row in local["principal_function_privileges"] if row["role"] == SCANNER]
    if kind == "hash":
        scanner[0]["source_sha256"] = "0" * 64
    elif kind == "definer":
        scanner[0]["prosecdef"] = False
    elif kind == "extra_function":
        for role in ROLES:
            local["principal_function_privileges"].append({"role": role, "schema": "public", "proname": "unexpected",
                "identity_arguments": "", "prosecdef": True, "return_type_identity": "pg_catalog.jsonb",
                "owner": OWNER, "source_sha256": "0" * 64, "language": "plpgsql", "kind": "f", "allowed": True})
    elif kind == "legacy_missing":
        next(row for row in scanner if row["proname"] == "billing_catalog_immutable")["allowed"] = False
    else:
        scanner[0]["identity_arguments"] += ", extra text"
    invalid(local)


@pytest.mark.parametrize("group", ["principal_table_privileges", "principal_column_privileges"])
def test_scanner_effective_data_rights_and_type_spoofing_are_rejected(local, group):
    scanner = next(row for row in local[group] if row["role"] == SCANNER)
    scanner["allowed"] = True
    invalid(local)
    scanner["allowed"] = 0
    invalid(local)


def test_other_role_access_does_not_imply_scanner_access(local):
    row = next(row for row in local["principal_table_privileges"] if row["role"] == OWNER)
    row["allowed"] = True
    assert validate_scanner_local_acl(local) is None


def test_schema_create_and_ownership_are_rejected(local):
    next(row for row in local["principal_schema_privileges"] if row["role"] == SCANNER)["can_create"] = True
    invalid(local)
    local["principal_schema_privileges"][0]["can_create"] = False
    next(row for row in local["principal_ownership"] if row["rolname"] == SCANNER)["owns_database"] = True
    invalid(local)


def test_scanner_default_and_parameter_and_extra_rights_are_rejected(local):
    default = deepcopy(local)
    default["principal_default_acls"].append({"owner": "postgres", "schema": None, "object_type": "r",
        "grantee": SCANNER, "grantor": "postgres", "privilege_type": "SELECT", "is_grantable": False})
    invalid(default)
    parameter = deepcopy(local)
    parameter["parameter_acls"].append({"parameter_name": "work_mem", "grantee": SCANNER, "grantor": "postgres",
        "privilege_type": "SET", "is_grantable": False})
    invalid(parameter)
    extra = deepcopy(local)
    extra["principal_extra_acls"].append({"kind": "tablespace", "object": "other", "grantee": SCANNER,
        "grantor": "postgres", "privilege_type": "CREATE", "is_grantable": False})
    invalid(extra)


@pytest.mark.parametrize("group", ["privileges", "column_privileges", "function_privileges", "ownership_boundary"])
def test_protected_family_cannot_hide_scanner_scope(local, group):
    local[group].pop()
    invalid(local)


def test_protected_raw_column_acl_cannot_grant_scanner(local):
    local["column_acls"].append({"relname": "sample", "attname": "id", "grantee": SCANNER,
        "grantor": "postgres", "privilege_type": "SELECT", "is_grantable": False})
    invalid(local)


def test_public_raw_grant_cannot_contradict_false_effective_data_rights(local):
    local["table_acls"].append({"relname": "sample", "grantee": "PUBLIC", "grantor": "postgres",
        "privilege_type": "SELECT", "is_grantable": False})
    invalid(local)


@pytest.mark.parametrize("field,value", [("grantee", "PUBLIC"), ("grantee", "another_role"), ("kind", "unexpected")])
def test_broad_object_acl_must_match_collector_scope(local, field, value):
    row = deepcopy(local["principal_object_acls"][0])
    row[field] = value
    local["principal_object_acls"].append(row)
    invalid(local)


def test_scope_head_unknown_fields_and_ambiguous_booleans_are_rejected(local):
    wrong_head = deepcopy(local)
    wrong_head["schema_head"] = "0030"
    invalid(wrong_head)
    missing_group = deepcopy(local)
    del missing_group["parameter_acls"]
    invalid(missing_group)
    extra_field = deepcopy(local)
    extra_field["function_acls"][0]["unexpected"] = False
    invalid(extra_field)
    fake_bool = deepcopy(local)
    fake_bool["principal_schema_privileges"][0]["can_use"] = 1
    invalid(fake_bool)
