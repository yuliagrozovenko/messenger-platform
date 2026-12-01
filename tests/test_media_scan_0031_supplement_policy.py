"""Handwritten supplemental-scope cases, no database or ignored work files."""

from copy import deepcopy

import pytest

from messenger_platform_api._media_scan_0031.supplement_policy import (
    ScannerSupplementPolicyError,
    validate_scanner_installation_supplement,
)


RPC = (
    ("media_scan_capture", "tenant_uuid uuid, account_uuid uuid, job_uuid uuid, worker_uuid uuid, lease_uuid uuid, lease_secret bytea, lease_generation bigint, observation_uuid uuid, request_sha256 text, structural_result jsonb, antivirus_result jsonb"),
    ("media_scan_claim", "tenant_uuid uuid, account_uuid uuid, job_uuid uuid, worker_uuid uuid, request_uuid uuid, lease_uuid uuid, lease_secret bytea, lookup_only boolean"),
    ("media_scan_discover", "tenant_uuid uuid, account_uuid uuid, purpose text, after_created_at timestamp with time zone, after_job_uuid uuid, maximum integer"),
    ("media_scan_find_observation", "tenant_uuid uuid, account_uuid uuid, job_uuid uuid, lease_generation bigint, observation_uuid uuid, request_sha256 text"),
    ("media_scan_finish", "tenant_uuid uuid, account_uuid uuid, job_uuid uuid, worker_uuid uuid, lease_uuid uuid, lease_secret bytea, lease_generation bigint, finish_uuid uuid, completion_code text"),
    ("media_scan_project", "tenant_uuid uuid, account_uuid uuid, job_uuid uuid, lease_generation bigint, observation_uuid uuid, request_sha256 text"),
    ("media_scan_read_envelope", "tenant_uuid uuid, account_uuid uuid, job_uuid uuid, worker_uuid uuid, lease_uuid uuid, lease_secret bytea, lease_generation bigint"),
)


@pytest.fixture
def evidence():
    groups = """tables functions triggers policies constraints indexes columns privileges column_privileges
        function_privileges role_state function_acls table_acls column_acls default_acls schema_acls
        nonpublic_owner_acls principal_table_privileges principal_column_privileges principal_function_privileges
        principal_schema_privileges principal_default_acls principal_object_acls principal_ownership revision_protections
        table_storage parameter_acls ownership_boundary principal_sequence_privileges principal_extra_acls""".split()
    local = {group: [] for group in groups}
    local["schema_head"] = "0031"
    states = []
    # One synthetic 56-index universe contains 24 primary, 20 unique-constraint,
    # 12 separate indexes and three indexes on an outside source table. The
    # structural profile, not this fixture, authenticates the real universe.
    for index in range(56):
        table = "inbox_changes" if index >= 53 else "fixture_table_" + str(index // 4)
        name = "fixture_index_" + str(index)
        unique = index < 44 or index in {53, 54, 55}
        definition = "CREATE " + ("UNIQUE " if unique else "") + "INDEX " + name + " ON public." + table + " USING btree (id)"
        local["indexes"].append({"tablename": table, "indexname": name, "indexdef": definition})
        deferrable = index == 30
        if index < 44:
            local["constraints"].append({"relname": table, "conname": name, "kind": "p" if index < 24 else "u",
                "condeferrable": deferrable, "condeferred": False, "convalidated": True,
                "definition": "fixture constraint", "referenced_schema": None, "referenced_table": None})
        states.append({"table_name": table, "index_name": name, "indisvalid": True, "indisready": True,
            "indislive": True, "indisunique": unique, "indimmediate": not deferrable,
            "indisprimary": index < 24, "indisexclusion": False, "indcheckxmin": False})
    dependencies = [{"database_oid": 100, "class_identity": "pg_catalog.pg_proc", "objid": 200 + index,
        "objsubid": 0, "deptype": "a", "role_oid": 300, "local_object_name": "public." + name,
        "local_identity_arguments": arguments, "local_owner": "messenger_media_storage_owner"}
        for index, (name, arguments) in enumerate(RPC)]
    dependencies.append({"database_oid": 100, "class_identity": "pg_catalog.pg_namespace", "objid": 400,
        "objsubid": 0, "deptype": "a", "role_oid": 300, "local_object_name": "public",
        "local_identity_arguments": None, "local_owner": "pg_database_owner"})
    supplement = {"index_states": states, "scanner_dependencies": dependencies,
        "setting_safety": [{"database_oid": 100, "role_oid": 0, "entry_count": 2, "only_allowed": True}]}
    return local, supplement


def validate(evidence):
    local, supplement = evidence
    return validate_scanner_installation_supplement(local, supplement, database_name="owned_clone", database_oid=100)


def invalid(evidence):
    with pytest.raises(ScannerSupplementPolicyError) as raised:
        validate(evidence)
    assert str(raised.value) == "media_scan_installation_supplement_invalid"


@pytest.mark.parametrize("setting", [None, 0, 2])
def test_bounded_controlled_settings_and_index_constraint_mapping(evidence, setting):
    if setting is None:
        evidence[1]["setting_safety"] = []
    else:
        evidence[1]["setting_safety"][0]["entry_count"] = setting
    original = deepcopy(evidence)
    assert validate(evidence) is None
    assert evidence == original


@pytest.mark.parametrize("flag", ["indisvalid", "indisready", "indislive"])
def test_invalid_unready_or_dead_index_is_refused(evidence, flag):
    evidence[1]["index_states"][0][flag] = False
    invalid(evidence)


@pytest.mark.parametrize("flag", ["indisexclusion", "indcheckxmin"])
def test_exclusion_or_xmin_unsettled_index_is_refused(evidence, flag):
    evidence[1]["index_states"][0][flag] = True
    invalid(evidence)


@pytest.mark.parametrize("flag", ["indisunique", "indimmediate", "indisprimary"])
def test_index_flags_must_match_independent_index_and_constraint_metadata(evidence, flag):
    row = evidence[1]["index_states"][0]
    row[flag] = not row[flag]
    invalid(evidence)


def test_deferrable_constraint_requires_nonimmediate_index(evidence):
    evidence[1]["index_states"][30]["indimmediate"] = True
    invalid(evidence)


def test_outside_source_index_is_not_dropped_from_scope(evidence):
    evidence[1]["index_states"].pop()
    invalid(evidence)


def test_index_missing_duplicate_unknown_field_and_bool_spoof(evidence):
    duplicate = deepcopy(evidence)
    duplicate[1]["index_states"][-1] = deepcopy(duplicate[1]["index_states"][0])
    invalid(duplicate)
    unknown = deepcopy(evidence)
    unknown[1]["index_states"][0]["unexpected"] = False
    invalid(unknown)
    spoof = deepcopy(evidence)
    spoof[1]["index_states"][0]["indisvalid"] = 1
    invalid(spoof)


@pytest.mark.parametrize("field,value", [
    ("database_oid", 101), ("database_oid", 0), ("role_oid", 301), ("role_oid", False),
    ("objsubid", 1), ("deptype", "o"), ("class_identity", "pg_catalog.pg_class"),
    ("local_object_name", "public.other"), ("local_identity_arguments", ""),
    ("local_owner", "postgres"),
])
def test_foreign_or_widened_scanner_dependencies_are_refused(evidence, field, value):
    evidence[1]["scanner_dependencies"][0][field] = value
    invalid(evidence)


def test_duplicate_object_and_wrong_schema_owner_are_refused(evidence):
    duplicate = deepcopy(evidence)
    duplicate[1]["scanner_dependencies"][1]["objid"] = duplicate[1]["scanner_dependencies"][0]["objid"]
    invalid(duplicate)
    schema = deepcopy(evidence)
    schema[1]["scanner_dependencies"][-1]["local_owner"] = "postgres"
    invalid(schema)
    missing = deepcopy(evidence)
    missing[1]["scanner_dependencies"].pop()
    invalid(missing)


@pytest.mark.parametrize("changes", [
    {"database_oid": 0}, {"database_oid": 101}, {"role_oid": 300}, {"role_oid": False},
    {"entry_count": 1}, {"entry_count": 3}, {"entry_count": False}, {"only_allowed": False},
    {"only_allowed": 1}, {"unknown": True},
])
def test_global_scanner_or_untrusted_settings_are_refused(evidence, changes):
    evidence[1]["setting_safety"][0].update(changes)
    invalid(evidence)


def test_duplicate_setting_and_missing_supplement_group_are_refused(evidence):
    duplicate = deepcopy(evidence)
    duplicate[1]["setting_safety"].append(deepcopy(duplicate[1]["setting_safety"][0]))
    invalid(duplicate)
    missing = deepcopy(evidence)
    del missing[1]["scanner_dependencies"]
    invalid(missing)
