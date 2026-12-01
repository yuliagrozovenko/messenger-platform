"""Pure shared-scope scanner policy tests; no database or ignored files."""

from copy import deepcopy

import pytest

from messenger_platform_api._media_scan_0031.shared_policy import ScannerSharedScopeError, validate_scanner_shared_scope


ROLES = ("messenger_runtime", "messenger_identity", "messenger_billing_fake", "messenger_billing_ingress",
    "messenger_inbox_maintenance", "messenger_inbox_realtime_maintenance", "messenger_media_maintenance",
    "messenger_media_scanner", "messenger_media_storage_owner", "messenger_media_supervisor")
LOGIN = frozenset(ROLES[:6])


@pytest.fixture
def evidence():
    role_flags = [{"rolname": role, "rolcanlogin": role in LOGIN, "rolsuper": False,
        "rolcreatedb": False, "rolcreaterole": False, "rolinherit": False, "rolreplication": False,
        "rolbypassrls": False, "rolconnlimit": -1, "has_valid_until": False} for role in ROLES]
    db_acls = [{"grantee": role, "grantor": "postgres", "privilege_type": privilege, "is_grantable": False}
        for role, privileges in (("postgres", ("CONNECT", "CREATE", "TEMPORARY")),
            ("PUBLIC", ("CONNECT", "TEMPORARY"))) for privilege in privileges]
    db_privileges = [{"role": role, "privilege": privilege, "allowed": privilege != "CREATE"}
        for role in ROLES for privilege in ("CONNECT", "CREATE", "TEMP")]
    schema_acls = [{"schema": schema, "owner": "postgres", "grantee": "postgres", "grantor": "postgres",
        "privilege_type": privilege, "is_grantable": False}
        for schema in ("pg_catalog", "information_schema", "pg_toast") for privilege in ("CREATE", "USAGE")]
    schema_acls += [{"schema": schema, "owner": "postgres", "grantee": "PUBLIC", "grantor": "postgres",
        "privilege_type": "USAGE", "is_grantable": False} for schema in ("pg_catalog", "information_schema")]
    schema_privileges = [{"role": role, "schema": schema, "can_create": False, "can_use": schema != "pg_toast"}
        for role in ROLES for schema in ("pg_catalog", "information_schema", "pg_toast")]
    return {"role_flags": role_flags, "membership_edges": [],
        "role_setting_counts": [{"role": None, "all_roles": True, "database_name": "isolated_clone",
            "all_databases": False, "setting_rows": 1, "setting_count": 2}],
        "database_scope": {"database": {"database_name": "isolated_clone", "database_oid": 42,
            "owner": "postgres", "datallowconn": True, "datconnlimit": -1},
            "acls": db_acls, "privileges": db_privileges},
        "global_ownership": [{"role": "messenger_media_storage_owner", "database_oid": 42,
            "database_name": "isolated_clone", "shared_object": False,
            "dependency_class": "pg_catalog.pg_proc", "owned_objects": 90}],
        "system_functions": {"acls": [], "definers": [], "schema_acls": schema_acls,
            "schema_privileges": schema_privileges}}


def check(evidence, **kwargs):
    return validate_scanner_shared_scope(evidence, database_name="isolated_clone", database_oid=42, **kwargs)


def invalid(evidence, **kwargs):
    with pytest.raises(ScannerSharedScopeError) as raised:
        check(evidence, **kwargs)
    assert str(raised.value) == "media_scan_scanner_shared_scope_invalid"


def test_portable_scope_accepts_count_only_all_roles_settings(evidence):
    assert check(evidence) is None
    evidence["role_setting_counts"].append({"role": None, "all_roles": True, "database_name": None,
        "all_databases": True, "setting_rows": 1, "setting_count": 9})
    assert check(evidence) is None  # The policy does not claim those values are safe.


@pytest.mark.parametrize("field,value", [("rolcanlogin", True), ("rolsuper", True),
    ("rolinherit", True), ("rolconnlimit", True), ("rolconnlimit", 0), ("has_valid_until", True)])
def test_scanner_cannot_login_or_gain_attributes(evidence, field, value):
    row = next(item for item in evidence["role_flags"] if item["rolname"] == "messenger_media_scanner")
    row[field] = value
    invalid(evidence)


def test_role_universe_and_membership_are_exact(evidence):
    for mutation in ("missing", "duplicate", "unknown", "edge"):
        trial = deepcopy(evidence)
        if mutation == "missing":
            trial["role_flags"].pop()
        elif mutation == "duplicate":
            trial["role_flags"].append(deepcopy(trial["role_flags"][0]))
        elif mutation == "unknown":
            trial["role_flags"][0]["extra"] = False
        else:
            trial["membership_edges"].append({"role": "messenger_media_scanner"})
        invalid(trial)


@pytest.mark.parametrize("field,value", [("role", "messenger_runtime"), ("all_roles", False),
    ("all_databases", True), ("database_name", "other_database"), ("setting_rows", True), ("setting_count", -1)])
def test_only_well_formed_all_roles_settings_are_accepted(evidence, field, value):
    evidence["role_setting_counts"][0][field] = value
    invalid(evidence)


def test_duplicate_all_roles_setting_is_rejected(evidence):
    evidence["role_setting_counts"].append(deepcopy(evidence["role_setting_counts"][0]))
    invalid(evidence)


def test_database_scope_requires_exact_identity_and_default_acls(evidence):
    for mutation in ("oid", "owner", "connlimit", "public_create", "missing_privilege", "duplicate_acl"):
        trial = deepcopy(evidence)
        db = trial["database_scope"]
        if mutation == "oid":
            db["database"]["database_oid"] = 43
        elif mutation == "owner":
            db["database"]["owner"] = "other"
        elif mutation == "connlimit":
            db["database"]["datconnlimit"] = True
        elif mutation == "public_create":
            db["acls"].append({"grantee": "PUBLIC", "grantor": "postgres", "privilege_type": "CREATE", "is_grantable": False})
        elif mutation == "missing_privilege":
            db["privileges"].pop()
        else:
            db["acls"].append(deepcopy(db["acls"][0]))
        invalid(trial)


def test_foreign_storage_owner_rows_are_portable_but_consistent(evidence):
    evidence["global_ownership"].extend([
        {"role": "messenger_media_storage_owner", "database_oid": 701, "database_name": "some_foreign_db",
         "shared_object": False, "dependency_class": "pg_catalog.pg_proc", "owned_objects": 12},
        {"role": "messenger_media_storage_owner", "database_oid": 702, "database_name": "another_db",
         "shared_object": False, "dependency_class": "pg_catalog.pg_proc", "owned_objects": 59},
    ])
    assert check(evidence) is None
    evidence["global_ownership"][2]["database_name"] = "some_foreign_db"
    invalid(evidence)


@pytest.mark.parametrize("field,value", [("role", "messenger_media_scanner"), ("shared_object", True),
    ("dependency_class", "pg_catalog.pg_class"), ("owned_objects", False), ("database_oid", 0)])
def test_unexpected_ownership_is_rejected(evidence, field, value):
    evidence["global_ownership"][0][field] = value
    invalid(evidence)


def test_current_database_ownership_identity_must_exist_and_match(evidence):
    evidence["global_ownership"][0]["database_oid"] = 99
    invalid(evidence)


def test_system_function_and_schema_boundaries_are_exact(evidence):
    for mutation in ("acl", "definer", "missing_schema_acl", "extra_schema_acl", "missing_matrix", "toast_usage"):
        trial = deepcopy(evidence)
        system = trial["system_functions"]
        if mutation == "acl":
            system["acls"].append({})
        elif mutation == "definer":
            system["definers"].append({})
        elif mutation == "missing_schema_acl":
            system["schema_acls"].pop()
        elif mutation == "extra_schema_acl":
            system["schema_acls"].append(deepcopy(system["schema_acls"][0]))
        elif mutation == "missing_matrix":
            system["schema_privileges"].pop()
        else:
            next(row for row in system["schema_privileges"] if row["schema"] == "pg_toast")["can_use"] = True
        invalid(trial)


def test_bad_scope_and_types_fail_with_fixed_error(evidence):
    for value in (None, [], {**evidence, "unexpected": []}):
        invalid(value)
    with pytest.raises(ScannerSharedScopeError, match="^media_scan_scanner_shared_scope_invalid$"):
        validate_scanner_shared_scope(evidence, database_name="isolated_clone", database_oid=True)
    with pytest.raises(ScannerSharedScopeError, match="^media_scan_scanner_shared_scope_invalid$"):
        validate_scanner_shared_scope(evidence, database_name="isolated_clone", database_oid=42,
                                      administrator="messenger_media_scanner")

def test_string_subclasses_do_not_pass_evidence_type_checks(evidence):
    class Text(str):
        pass

    for target, key in (("database", "database_name"), ("database", "owner"),
                        ("ownership", "role"), ("ownership", "dependency_class"),
                        ("database_privilege", "privilege"), ("schema_privilege", "schema"),
                        ("setting", "database_name")):
        trial = deepcopy(evidence)
        row = {"database": trial["database_scope"]["database"],
               "ownership": trial["global_ownership"][0],
               "database_privilege": trial["database_scope"]["privileges"][0],
               "schema_privilege": trial["system_functions"]["schema_privileges"][0],
               "setting": trial["role_setting_counts"][0]}[target]
        row[key] = Text(row[key])
        invalid(trial)

def test_string_subclass_dictionary_keys_are_rejected(evidence):
    class Text(str):
        pass

    trial = deepcopy(evidence)
    trial[Text("role_flags")] = trial.pop("role_flags")
    invalid(trial)