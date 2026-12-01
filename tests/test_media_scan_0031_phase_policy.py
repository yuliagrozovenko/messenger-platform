"""Inert metadata cases for actual-head0030 POST_DDL_PRE_STAMP policy.

The local structural fixture was independently captured after commit0031.
Only a fresh test copy's head is changed to model Alembic's pre-stamp phase;
production code never rewrites a head or receives a configurable expected one.
Shared/operational fixture rows are synthetic and do not qualify PostgreSQL,
transaction continuity, a migration, locks, scanner admission or role creation.
"""

from copy import deepcopy

import pytest

from messenger_platform_api._media_scan_0031 import catalog_policy
from messenger_platform_api._media_scan_0031.acl_policy import ScannerAclPolicyError, validate_scanner_local_acl
from messenger_platform_api._media_scan_0031.phase_policy import (
    ScannerPostDdlPreStampPolicyError,
    validate_post_ddl_pre_stamp_evidence,
)
from messenger_platform_api._media_scan_0031.supplement_policy import (
    ScannerSupplementPolicyError,
    validate_scanner_installation_supplement,
)

# Explicit fixture re-exports reuse the existing bounded/hash-verified inert
# source loader, not operational work artifacts or a new expected profile.
from test_media_scan_0031_catalog_policy import (
    captured_local as captured_local,
    shared as shared,
    supplement as supplement,
)


@pytest.fixture
def local(captured_local):
    value = deepcopy(captured_local)
    value["schema_head"] = "0030"
    return value


@pytest.fixture
def evidence(local, shared, supplement):
    return local, shared, supplement


def check(evidence, **overrides):
    return validate_post_ddl_pre_stamp_evidence(*evidence,
        **{"database_name": "isolated_clone", "database_oid": 42, **overrides})


def reject_unchanged(evidence, **overrides):
    before = deepcopy(evidence)
    with pytest.raises(ScannerPostDdlPreStampPolicyError) as raised:
        check(evidence, **overrides)
    assert type(raised.value) is ScannerPostDdlPreStampPolicyError
    assert raised.value.args == ("media_scan_post_ddl_pre_stamp_evidence_invalid",)
    assert raised.value.__cause__ is None
    assert evidence == before


def test_full_pre_stamp_profile_accepts_actual0030_without_mutating_inputs(evidence, captured_local):
    before = deepcopy(evidence)
    assert check(evidence) is None
    assert evidence == before
    assert evidence[0]["schema_head"] == "0030"
    assert captured_local["schema_head"] == "0031"


@pytest.mark.parametrize("entry", ["local", "catalogue", "evidence", "acl", "supplement"])
def test_committed_public_validators_still_reject_actual0030(evidence, entry):
    local, shared, supplement = evidence
    before = deepcopy(evidence)
    if entry == "acl":
        with pytest.raises(ScannerAclPolicyError, match="^media_scan_scanner_local_acl_invalid$"):
            validate_scanner_local_acl(local)
    elif entry == "supplement":
        with pytest.raises(ScannerSupplementPolicyError, match="^media_scan_installation_supplement_invalid$"):
            validate_scanner_installation_supplement(local, supplement, database_name="isolated_clone", database_oid=42)
    else:
        with pytest.raises(catalog_policy.ScannerCatalogPolicyError, match="^media_scan_installation_catalogue_invalid$"):
            if entry == "local":
                catalog_policy.validate_scanner_local_catalogue(local)
            elif entry == "catalogue":
                catalog_policy.validate_scanner_installation_catalogue(local, shared, database_name="isolated_clone", database_oid=42)
            else:
                catalog_policy.validate_scanner_installation_evidence(local, shared, supplement, database_name="isolated_clone", database_oid=42)
    assert evidence == before


@pytest.mark.parametrize("head", ["0031", "0029", "", "0030,0031", "private_unexpected_head", 30, True, None, ["0030"]])
def test_pre_stamp_entry_has_one_fixed_exact_actual_head(evidence, head):
    evidence[0]["schema_head"] = head
    reject_unchanged(evidence)


def test_committed0031_remains_accepted_by_existing_full_policy(evidence):
    evidence[0]["schema_head"] = "0031"
    before = deepcopy(evidence)
    assert catalog_policy.validate_scanner_installation_evidence(*evidence,
        database_name="isolated_clone", database_oid=42) is None
    assert evidence == before
    reject_unchanged(evidence)


@pytest.mark.parametrize("group", [
    "column_acls", "column_privileges", "columns", "constraints", "default_acls", "function_acls",
    "function_privileges", "functions", "indexes", "nonpublic_owner_acls", "ownership_boundary", "parameter_acls",
    "policies", "principal_column_privileges", "principal_default_acls", "principal_extra_acls",
    "principal_function_privileges", "principal_object_acls", "principal_ownership", "principal_schema_privileges",
    "principal_sequence_privileges", "principal_table_privileges", "privileges", "revision_protections",
    "role_state", "schema_acls", "table_acls", "table_storage", "tables", "triggers",
])
def test_all_thirty_non_head_local_families_remain_pinned(evidence, group):
    value = evidence[0][group]
    if type(value) is list:
        if value:
            value[0]["unexpected"] = True
        else:
            value.append({"unexpected": True})
    else:
        value["unexpected"] = True
    reject_unchanged(evidence)


@pytest.mark.parametrize("change", ["missing_group", "extra_group", "duplicate_object", "nested_order", "source_text", "head_subclass"])
def test_closed_shape_and_nested_profile_rules_are_not_weakened(evidence, change):
    local = evidence[0]
    if change == "missing_group":
        del local["columns"]
    elif change == "extra_group":
        local["unexpected"] = []
    elif change == "duplicate_object":
        local["tables"][1] = deepcopy(local["tables"][0])
    elif change == "nested_order":
        next(row for row in local["functions"] if row["proname"] == "media_scan_capture")["argument_types"].reverse()
    elif change == "source_text":
        local["functions"][0]["source"] += "\n"
    else:
        class Head(str):
            pass
        local["schema_head"] = Head("0030")
    reject_unchanged(evidence)


@pytest.mark.parametrize("change", ["raw_scanner_grantable", "raw_schema_create", "effective_table_select", "membership",
    "role_login", "owned_count", "database_oid", "system_grant", "missing_shared", "extra_shared"])
def test_acl_shared_identity_and_ownership_policies_still_apply(evidence, change):
    local, shared, _supplement = evidence
    if change == "raw_scanner_grantable":
        next(row for row in local["function_acls"] if row["grantee"] == "messenger_media_scanner")["is_grantable"] = True
    elif change == "raw_schema_create":
        next(row for row in local["principal_object_acls"] if row["grantee"] == "messenger_media_scanner"
            and row["kind"] == "schema")["privilege_type"] = "CREATE"
    elif change == "effective_table_select":
        next(row for row in local["principal_table_privileges"] if row["role"] == "messenger_media_scanner"
            and row["privilege"] == "SELECT")["allowed"] = True
    elif change == "membership":
        shared["membership_edges"].append({"unexpected": True})
    elif change == "role_login":
        next(row for row in shared["role_flags"] if row["rolname"] == "messenger_media_scanner")["rolcanlogin"] = True
    elif change == "owned_count":
        shared["global_ownership"][0]["owned_objects"] = 89
    elif change == "database_oid":
        shared["database_scope"]["database"]["database_oid"] = 43
    elif change == "system_grant":
        shared["system_functions"]["acls"].append({"unexpected": True})
    elif change == "missing_shared":
        del shared["membership_edges"]
    else:
        shared["unexpected"] = []
    reject_unchanged(evidence)


@pytest.mark.parametrize("change", ["dead_index", "extra_dependency", "foreign_dependency", "wrong_role_oid", "unsafe_setting",
    "different_setting_count", "missing_setting", "missing_supplement", "extra_supplement"])
def test_supplement_and_setting_crosslinks_still_apply(evidence, change):
    supplement = evidence[2]
    if change == "dead_index":
        supplement["index_states"][0]["indislive"] = False
    elif change == "extra_dependency":
        supplement["scanner_dependencies"].append(deepcopy(supplement["scanner_dependencies"][0]))
    elif change == "foreign_dependency":
        supplement["scanner_dependencies"][0]["database_oid"] = 43
    elif change == "wrong_role_oid":
        supplement["scanner_dependencies"][0]["role_oid"] = 301
    elif change == "unsafe_setting":
        supplement["setting_safety"][0]["only_allowed"] = False
    elif change == "different_setting_count":
        # Both counts are independently permitted; their disagreement is not.
        supplement["setting_safety"][0]["entry_count"] = 0
    elif change == "missing_setting":
        supplement["setting_safety"] = []
    elif change == "missing_supplement":
        del supplement["scanner_dependencies"]
    else:
        supplement["unexpected"] = []
    reject_unchanged(evidence)


@pytest.mark.parametrize("overrides", [{"administrator": "other_admin"}, {"database_name": "different_clone"},
    {"database_oid": 43}, {"database_oid": True}])
def test_phase_policy_uses_the_existing_fixed_administrator_and_exact_database(evidence, overrides):
    reject_unchanged(evidence, **overrides)


def test_entry_has_no_caller_selected_expected_head(evidence):
    before = deepcopy(evidence)
    with pytest.raises(TypeError):
        validate_post_ddl_pre_stamp_evidence(*evidence, database_name="isolated_clone", database_oid=42, expected_head="0030")
    assert evidence == before
