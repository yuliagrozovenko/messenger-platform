"""Pure policy checks; no ignored work files or PostgreSQL are required."""

from copy import deepcopy

import pytest

from messenger_platform_api._media_scan_0031 import ScannerIdentityPolicyError, validate_scanner_installation_identity


@pytest.fixture
def evidence():
    # Handwritten scoped fixture shaped like the independently captured metadata;
    # these small examples are not a complete 0031 catalogue or ACL policy.
    local_scanner = {
        "rolname": "messenger_media_scanner", "rolcanlogin": False, "rolsuper": False,
        "rolcreatedb": False, "rolcreaterole": False, "rolinherit": False,
        "rolreplication": False, "rolbypassrls": False, "member_of_role": False,
        "has_members": False, "owns_table": False, "owns_namespace": False,
        "owns_database": False, "owns_foreign_function": False, "owns_default_acl": False,
        "schema_create": False, "role_setting_rows": 0,
    }
    local_runtime = {**local_scanner, "rolname": "messenger_runtime", "rolcanlogin": True}
    shared_scanner = {
        "rolname": "messenger_media_scanner", "rolcanlogin": False, "rolsuper": False,
        "rolcreatedb": False, "rolcreaterole": False, "rolinherit": False,
        "rolreplication": False, "rolbypassrls": False, "rolconnlimit": -1, "has_valid_until": False,
    }
    shared_runtime = {**shared_scanner, "rolname": "messenger_runtime", "rolcanlogin": True}
    return {
        "local_role_state": [local_runtime, local_scanner],
        "shared_role_flags": [shared_runtime, shared_scanner],
        "membership_edges": [],
        # An ALL ROLES database setting is distinct from a scanner role GUC.
        # Only counts, not contents, are in the observed evidence.
        "role_setting_counts": [{"role": None, "all_roles": True, "database_name": "owned_clone",
            "all_databases": False, "setting_rows": 1, "setting_count": 2}],
        "global_ownership": [],
    }


def invalid(evidence):
    with pytest.raises(ScannerIdentityPolicyError) as raised:
        validate_scanner_installation_identity(**evidence)
    assert str(raised.value) == "media_scan_scanner_installation_identity_invalid"


def test_nologin_identity_and_all_roles_setting_are_accepted(evidence):
    assert validate_scanner_installation_identity(**evidence) is None


@pytest.mark.parametrize("flag", ["rolcanlogin", "rolsuper", "rolcreatedb", "rolcreaterole", "rolinherit",
    "rolreplication", "rolbypassrls", "member_of_role", "has_members", "owns_table", "owns_namespace",
    "owns_database", "owns_foreign_function", "owns_default_acl", "schema_create"])
def test_any_local_scanner_capability_is_rejected(evidence, flag):
    evidence["local_role_state"][1][flag] = True
    invalid(evidence)


@pytest.mark.parametrize("flag", ["rolcanlogin", "rolsuper", "rolcreatedb", "rolcreaterole", "rolinherit",
    "rolreplication", "rolbypassrls", "has_valid_until"])
def test_any_shared_scanner_flag_is_rejected(evidence, flag):
    evidence["shared_role_flags"][1][flag] = True
    invalid(evidence)


@pytest.mark.parametrize("group", ["local_role_state", "shared_role_flags"])
def test_missing_duplicate_and_unknown_role_fields_fail_closed(evidence, group):
    missing = deepcopy(evidence)
    del missing[group][1]["rolcanlogin"]
    invalid(missing)
    duplicate = deepcopy(evidence)
    duplicate[group].append(deepcopy(duplicate[group][1]))
    invalid(duplicate)
    unknown = deepcopy(evidence)
    unknown[group][1]["unexpected"] = False
    invalid(unknown)
    no_scanner = deepcopy(evidence)
    no_scanner[group].pop()
    invalid(no_scanner)


def test_independent_local_shared_snapshots_must_agree(evidence):
    evidence["shared_role_flags"][0]["rolcanlogin"] = False
    invalid(evidence)


def test_settings_and_membership_crosslinks_are_required(evidence):
    missing_setting = deepcopy(evidence)
    missing_setting["local_role_state"][0]["role_setting_rows"] = 1
    invalid(missing_setting)
    missing_membership = deepcopy(evidence)
    missing_membership["local_role_state"][0]["member_of_role"] = True
    invalid(missing_membership)


def test_consistent_unrelated_membership_is_not_scanner_membership(evidence):
    evidence["local_role_state"][0]["member_of_role"] = True
    evidence["membership_edges"].append({"role": "other", "member": "messenger_runtime", "grantor": "postgres",
        "admin_option": False, "inherit_option": False, "set_option": True})
    assert validate_scanner_installation_identity(**evidence) is None


@pytest.mark.parametrize("group,key,value", [
    ("local_role_state", "rolsuper", 0),
    ("local_role_state", "role_setting_rows", False),
    ("local_role_state", "role_setting_rows", 1),
    ("shared_role_flags", "rolconnlimit", False),
    ("shared_role_flags", "rolconnlimit", 1),
])
def test_types_and_nonzero_role_settings_are_rejected(evidence, group, key, value):
    evidence[group][1][key] = value
    invalid(evidence)


@pytest.mark.parametrize("parent,member", [("messenger_media_scanner", "other"),
    ("other", "messenger_media_scanner")])
def test_membership_in_either_direction_is_rejected(evidence, parent, member):
    evidence["membership_edges"].append({"role": parent, "member": member, "grantor": "postgres",
        "admin_option": False, "inherit_option": False, "set_option": True})
    invalid(evidence)


def test_scanner_specific_settings_are_not_all_roles_settings(evidence):
    evidence["role_setting_counts"].append({"role": "messenger_media_scanner", "all_roles": False,
        "database_name": None, "all_databases": True, "setting_rows": 1, "setting_count": 1})
    invalid(evidence)


@pytest.mark.parametrize("database_oid,database_name,shared", [(512, "foreign_database", False), (0, None, True)])
def test_scanner_global_or_foreign_ownership_is_rejected(evidence, database_oid, database_name, shared):
    evidence["global_ownership"].append({"role": "messenger_media_scanner", "database_oid": database_oid,
        "database_name": database_name, "shared_object": shared, "dependency_class": "pg_catalog.pg_proc",
        "owned_objects": 1})
    invalid(evidence)


def test_other_role_ownership_is_not_misattributed(evidence):
    evidence["global_ownership"].append({"role": "messenger_runtime", "database_oid": 512,
        "database_name": "foreign_database", "shared_object": False, "dependency_class": "pg_catalog.pg_proc",
        "owned_objects": 59})
    assert validate_scanner_installation_identity(**evidence) is None


def test_malformed_duplicate_settings_and_edge_evidence_are_rejected(evidence):
    duplicate = deepcopy(evidence)
    duplicate["role_setting_counts"].append(deepcopy(duplicate["role_setting_counts"][0]))
    invalid(duplicate)
    wrong_all = deepcopy(evidence)
    wrong_all["role_setting_counts"][0]["role"] = "messenger_media_scanner"
    invalid(wrong_all)
    bad_edge = deepcopy(evidence)
    bad_edge["membership_edges"].append({"role": "other", "member": "other2", "grantor": "postgres",
        "admin_option": 0, "inherit_option": False, "set_option": False})
    invalid(bad_edge)


def test_ownership_duplicate_and_unknown_scope_are_rejected(evidence):
    row = {"role": "messenger_runtime", "database_oid": 512,
        "database_name": "foreign_database", "shared_object": False, "dependency_class": "pg_catalog.pg_proc",
        "owned_objects": 59}
    duplicate = deepcopy(evidence)
    duplicate["global_ownership"] = [row, deepcopy(row)]
    invalid(duplicate)
    unknown = deepcopy(evidence)
    unknown["global_ownership"] = [{**row, "database_name": None}]
    invalid(unknown)
