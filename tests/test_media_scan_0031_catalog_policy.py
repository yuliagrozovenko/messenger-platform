"""Actual inert catalogue fixture and independent mutation boundaries; no I/O to PostgreSQL."""

from copy import deepcopy
import gzip
import hashlib
from io import BytesIO
import json
from pathlib import Path

import pytest

from messenger_platform_api._media_scan_0031 import catalog_policy as policy


FIXTURES = Path(__file__).parent/"fixtures"
MANIFEST_SHA = "9894205ad837d9f0e52e745adf68b759f6dade4b4054adf8a7b6af5f3314e397"


@pytest.fixture(scope="module")
def captured_local():
    manifest_bytes = (FIXTURES/"media_scan_0031_local_catalogue_manifest.json").read_bytes()
    assert hashlib.sha256(manifest_bytes).hexdigest() == MANIFEST_SHA
    manifest = json.loads(manifest_bytes)
    compressed = (FIXTURES/"media_scan_0031_local_catalogue.json.gz").read_bytes()
    assert len(compressed) < 512*1024
    assert hashlib.sha256(compressed).hexdigest() == manifest["compressed_sha256"]
    with gzip.GzipFile(fileobj=BytesIO(compressed)) as stream:
        raw = stream.read(7*1024*1024+1)
    assert len(raw) == manifest["uncompressed_bytes"] < 7*1024*1024
    assert hashlib.sha256(raw).hexdigest() == manifest["uncompressed_sha256"]
    value = json.loads(raw)
    assert value["source_capture_sha256"] == manifest["source_capture_sha256"]
    assert set(value) == {"format_version", "source_capture_sha256", "local"}
    assert manifest["contains_shared_or_operational_data"] is False
    return value["local"]


@pytest.fixture
def local(captured_local):
    return deepcopy(captured_local)


@pytest.fixture
def shared():
    return json.loads((FIXTURES/"media_scan_0031_shared_catalogue.json").read_bytes())


def reject(local):
    with pytest.raises(policy.ScannerCatalogPolicyError) as raised:
        policy.validate_scanner_local_catalogue(local)
    assert str(raised.value) == "media_scan_installation_catalogue_invalid"


def test_actual_inert_local_capture_matches_without_mutation(local, captured_local):
    assert policy.validate_scanner_local_catalogue(local) is None
    assert local == captured_local


def test_restored_evidence_has_its_own_exact_constraint_pin(local, shared, supplement, monkeypatch):
    scope = {"database_name": "isolated_clone", "database_oid": 42}
    with pytest.raises(policy.ScannerCatalogPolicyError):
        policy.validate_scanner_restored_evidence(local, shared, supplement, **scope)

    constraint = next(row for row in local["constraints"] if row["kind"] == "c")
    constraint["definition"] += " "
    alternate = hashlib.sha256(policy._encoded(sorted(local["constraints"], key=policy._encoded))).hexdigest()
    monkeypatch.setattr(policy, "RESTORED_CONSTRAINTS_SHA256", alternate)
    before = deepcopy(local)
    assert policy.validate_scanner_restored_evidence(local, shared, supplement, **scope) is None
    assert local == before
    with pytest.raises(policy.ScannerCatalogPolicyError):
        policy.validate_scanner_installation_evidence(local, shared, supplement, **scope)

    local["functions"][0]["definition"] += " "
    with pytest.raises(policy.ScannerCatalogPolicyError):
        policy.validate_scanner_restored_evidence(local, shared, supplement, **scope)


def test_top_level_row_order_is_not_a_schema_change(local):
    for value in local.values():
        if type(value) is list:
            value.reverse()
    assert policy.validate_scanner_local_catalogue(local) is None


@pytest.mark.parametrize("group", [
    "column_acls", "column_privileges", "columns", "constraints", "default_acls", "function_acls",
    "function_privileges", "functions", "indexes", "nonpublic_owner_acls", "ownership_boundary", "parameter_acls",
    "policies", "principal_column_privileges", "principal_default_acls", "principal_extra_acls",
    "principal_function_privileges", "principal_object_acls", "principal_ownership", "principal_schema_privileges",
    "principal_sequence_privileges", "principal_table_privileges", "privileges", "revision_protections",
    "role_state", "schema_acls", "schema_head", "table_acls", "table_storage", "tables", "triggers",
])
def test_every_captured_family_is_checked(local, group):
    value = local[group]
    if type(value) is list:
        if value:
            value[0]["unexpected"] = True
        else:
            value.append({"unexpected": True})
    elif type(value) is dict:
        value["unexpected"] = True
    else:
        local[group] = "0030"
    reject(local)


def test_nested_argument_order_is_preserved(local):
    row = next(row for row in local["functions"] if row["proname"] == "media_scan_capture")
    before = list(row["argument_types"])
    row["argument_types"].reverse()
    assert row["argument_types"] != before
    reject(local)


@pytest.mark.parametrize("field", ["source", "definition"])
def test_function_text_is_not_whitespace_normalized(local, field):
    local["functions"][0][field] += "\n"
    reject(local)


def test_duplicate_object_cannot_replace_a_missing_object(local):
    local["tables"][1] = deepcopy(local["tables"][0])
    reject(local)


@pytest.mark.parametrize("change", ["bool_as_int", "float", "tuple", "subclass", "subclass_key", "deep", "large_string"])
def test_closed_primitive_types_and_resource_bounds(local, change):
    class Text(str):
        pass

    if change == "bool_as_int":
        local["tables"][0]["relrowsecurity"] = 1
    elif change == "float":
        local["columns"][0]["attnum"] = 1.0
    elif change == "tuple":
        local["functions"][0]["argument_types"] = tuple(local["functions"][0]["argument_types"])
    elif change == "subclass":
        local["schema_head"] = Text("0031")
    elif change == "subclass_key":
        row = local["tables"][0]
        row[Text("owner")] = row.pop("owner")
    elif change == "deep":
        value = None
        for _ in range(20):
            value = [value]
        local["functions"][0]["argument_modes"] = value
    else:
        local["functions"][0]["source"] = "x"*1048577
    reject(local)


def test_dictionary_key_bytes_share_the_content_budget():
    # Key material and values both consume the validation budget before encoding.
    with pytest.raises(policy.ScannerCatalogPolicyError):
        policy._tree({"first": "x", "second": "y"}, [100, 10])


def test_wrong_administrator_and_incomplete_families_fail_closed(local):
    with pytest.raises(policy.ScannerCatalogPolicyError):
        policy.validate_scanner_local_catalogue(local, administrator="another_admin")
    del local["principal_function_privileges"]
    reject(local)


def full(local, shared):
    return policy.validate_scanner_installation_catalogue(local, shared,
        database_name="isolated_clone", database_oid=42)


def test_complete_local_and_handwritten_shared_scope_compose(local, shared):
    before = deepcopy(shared)
    assert full(local, shared) is None
    assert shared == before


@pytest.mark.parametrize("change", ["function_count", "oid", "login", "missing_shared", "extra_shared", "system_grant"])
def test_full_policy_checks_shared_scope_and_crosslinks(local, shared, change):
    if change == "function_count":
        shared["global_ownership"][0]["owned_objects"] = 89
    elif change == "oid":
        shared["database_scope"]["database"]["database_oid"] = 43
    elif change == "login":
        next(row for row in shared["role_flags"] if row["rolname"] == "messenger_media_scanner")["rolcanlogin"] = True
    elif change == "missing_shared":
        del shared["membership_edges"]
    elif change == "extra_shared":
        shared["unexpected"] = []
    else:
        shared["system_functions"]["acls"].append({"unexpected": True})
    with pytest.raises(policy.ScannerCatalogPolicyError, match="^media_scan_installation_catalogue_invalid$"):
        full(local, shared)


@pytest.fixture
def supplement(local):
    # Composition fixture: structural metadata is actual, operational flags and
    # object OIDs below are synthetic. Flag semantics are independently covered
    # by the handwritten supplement-policy cases, not established by this helper.
    constraints = {(row["relname"], row["conname"]): row for row in local["constraints"] if row["kind"] in {"p", "u"}}
    indexes = []
    for row in local["indexes"]:
        constraint = constraints.get((row["tablename"], row["indexname"]))
        indexes.append({"table_name": row["tablename"], "index_name": row["indexname"],
            "indisvalid": True, "indisready": True, "indislive": True,
            "indisunique": row["indexdef"].startswith("CREATE UNIQUE INDEX "),
            "indimmediate": constraint is None or not constraint["condeferrable"],
            "indisprimary": constraint is not None and constraint["kind"] == "p",
            "indisexclusion": False, "indcheckxmin": False})
    rpcs = [row for row in local["function_acls"] if row["grantee"] == "messenger_media_scanner"]
    dependencies = [{"database_oid": 42, "class_identity": "pg_catalog.pg_proc", "objid": 200+index,
        "objsubid": 0, "deptype": "a", "role_oid": 300, "local_object_name": "public."+row["proname"],
        "local_identity_arguments": row["identity_arguments"], "local_owner": "messenger_media_storage_owner"}
        for index, row in enumerate(rpcs)]
    dependencies.append({"database_oid": 42, "class_identity": "pg_catalog.pg_namespace", "objid": 2200,
        "objsubid": 0, "deptype": "a", "role_oid": 300, "local_object_name": "public",
        "local_identity_arguments": None, "local_owner": "pg_database_owner"})
    return {"index_states": indexes, "scanner_dependencies": dependencies,
        "setting_safety": [{"database_oid": 42, "role_oid": 0, "entry_count": 2, "only_allowed": True}]}


def test_complete_evidence_composes_metadata_and_synthetic_operational_observation(local, shared, supplement):
    assert policy.validate_scanner_installation_evidence(local, shared, supplement,
        database_name="isolated_clone", database_oid=42) is None


@pytest.mark.parametrize("change", ["different_setting_count", "missing_settings", "foreign_dependency", "dead_index"])
def test_complete_evidence_rejects_inconsistent_or_unsafe_supplement(local, shared, supplement, change):
    if change == "different_setting_count":
        supplement["setting_safety"][0]["entry_count"] = 0
    elif change == "missing_settings":
        supplement["setting_safety"] = []
    elif change == "foreign_dependency":
        supplement["scanner_dependencies"][0]["database_oid"] = 43
    else:
        supplement["index_states"][0]["indislive"] = False
    with pytest.raises(policy.ScannerCatalogPolicyError, match="^media_scan_installation_catalogue_invalid$"):
        policy.validate_scanner_installation_evidence(local, shared, supplement,
            database_name="isolated_clone", database_oid=42)
