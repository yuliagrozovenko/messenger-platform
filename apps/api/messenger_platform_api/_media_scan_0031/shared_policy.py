"""Partial installation policy for the collector's six shared-scope families.

This accepts NOLOGIN scanner metadata only. It does not prove the contents of
ALL ROLES settings, capture completeness, quiescence, unrelated dependencies,
the local 0031 catalogue, migration readiness or later LOGIN authorization.
The caller must establish provenance and a single suitable database snapshot.
"""

_ROLES = frozenset(("messenger_runtime", "messenger_identity", "messenger_billing_fake",
    "messenger_billing_ingress", "messenger_inbox_maintenance", "messenger_inbox_realtime_maintenance",
    "messenger_media_maintenance", "messenger_media_scanner", "messenger_media_storage_owner",
    "messenger_media_supervisor"))
_LOGIN = frozenset(("messenger_runtime", "messenger_identity", "messenger_billing_fake",
    "messenger_billing_ingress", "messenger_inbox_maintenance", "messenger_inbox_realtime_maintenance"))
_OWNER = "messenger_media_storage_owner"
_FLAGS = frozenset(("rolsuper", "rolcreatedb", "rolcreaterole", "rolinherit", "rolreplication", "rolbypassrls"))
_GROUPS = frozenset(("role_flags", "membership_edges", "role_setting_counts", "database_scope",
    "global_ownership", "system_functions"))
_ROLE_FIELDS = _FLAGS | {"rolname", "rolcanlogin", "rolconnlimit", "has_valid_until"}
_SETTING_FIELDS = frozenset(("role", "all_roles", "database_name", "all_databases", "setting_rows", "setting_count"))
_OWNERSHIP_FIELDS = frozenset(("role", "database_oid", "database_name", "shared_object", "dependency_class", "owned_objects"))
_DB_FIELDS = frozenset(("database_name", "database_oid", "owner", "datallowconn", "datconnlimit"))
_DB_ACL_FIELDS = frozenset(("grantee", "grantor", "privilege_type", "is_grantable"))
_DB_PRIV_FIELDS = frozenset(("role", "privilege", "allowed"))
_SCHEMA_ACL_FIELDS = _DB_ACL_FIELDS | {"schema", "owner"}
_SCHEMA_PRIV_FIELDS = frozenset(("role", "schema", "can_create", "can_use"))


class ScannerSharedScopeError(ValueError):
    """Fixed diagnostic without role names, configuration or catalogue data."""

    def __init__(self):
        super().__init__("media_scan_scanner_shared_scope_invalid")


def _require(condition):
    if condition is not True:
        raise ScannerSharedScopeError() from None


def _name(value):
    return type(value) is str and 0 < len(value.encode("utf-8")) <= 63 and "\x00" not in value


def _object(value, keys):
    _require(type(value) is dict and set(value) == keys and all(type(key) is str for key in value))
    return value


def _rows(value, fields):
    _require(type(value) is list)
    for row in value:
        _object(row, fields)
    return value


def validate_scanner_shared_scope(shared, *, database_name, database_oid, administrator="postgres"):
    """Return None only when observed shared families match this partial policy.

    ALL ROLES settings are structurally checked as counts only; the caller must
    independently establish that their values are trusted. Object ownership here
    means only collector-visible pg_shdepend ``deptype='o'``; this is not a
    claim that all shared dependencies or ACLs are absent.
    """
    try:
        _validate(shared, database_name, database_oid, administrator)
    except ScannerSharedScopeError:
        raise
    except (KeyError, TypeError, ValueError, OverflowError, UnicodeError):
        raise ScannerSharedScopeError() from None


def _validate(shared, database_name, database_oid, administrator):
    _require(_name(database_name) and type(database_oid) is int and 0 < database_oid < 2**32
        and _name(administrator) and administrator not in _ROLES and administrator != "PUBLIC")
    _object(shared, _GROUPS)
    seen = set()
    for row in _rows(shared["role_flags"], _ROLE_FIELDS):
        name = row["rolname"]
        _require(_name(name) and name in _ROLES and name not in seen
            and type(row["rolcanlogin"]) is bool and row["rolcanlogin"] is (name in _LOGIN)
            and all(row[key] is False for key in _FLAGS | {"has_valid_until"})
            and type(row["rolconnlimit"]) is int and row["rolconnlimit"] == -1)
        seen.add(name)
    _require(seen == _ROLES and type(shared["membership_edges"]) is list and shared["membership_edges"] == [])

    setting_keys = set()
    for row in _rows(shared["role_setting_counts"], _SETTING_FIELDS):
        _require(row["role"] is None and row["all_roles"] is True
            and type(row["all_databases"]) is bool
            and ((row["database_name"] is None) if row["all_databases"] else (_name(row["database_name"]) and row["database_name"] == database_name))
            and type(row["setting_rows"]) is int and row["setting_rows"] == 1
            and type(row["setting_count"]) is int and row["setting_count"] >= 0)
        key = row["database_name"]
        _require(key not in setting_keys)
        setting_keys.add(key)

    db_scope = _object(shared["database_scope"], {"database", "acls", "privileges"})
    database = _object(db_scope["database"], _DB_FIELDS)
    _require(_name(database["database_name"]) and database["database_name"] == database_name
        and _name(database["owner"]) and type(database["database_oid"]) is int
        and database["database_oid"] == database_oid and database["owner"] == administrator
        and database["datallowconn"] is True and type(database["datconnlimit"]) is int and database["datconnlimit"] == -1)
    expected_acl = {(administrator, administrator, privilege, False) for privilege in ("CONNECT", "CREATE", "TEMPORARY")}
    expected_acl |= {("PUBLIC", administrator, privilege, False) for privilege in ("CONNECT", "TEMPORARY")}
    acls = set()
    for row in _rows(db_scope["acls"], _DB_ACL_FIELDS):
        _require(_name(row["grantee"]) and _name(row["grantor"]) and type(row["privilege_type"]) is str
            and type(row["is_grantable"]) is bool)
        value = (row["grantee"], row["grantor"], row["privilege_type"], row["is_grantable"])
        _require(value not in acls)
        acls.add(value)
    _require(acls == expected_acl)
    privileges = set()
    for row in _rows(db_scope["privileges"], _DB_PRIV_FIELDS):
        _require(_name(row["role"]) and row["role"] in _ROLES and type(row["privilege"]) is str
            and row["privilege"] in {"CONNECT", "CREATE", "TEMP"}
            and type(row["allowed"]) is bool and row["allowed"] is (row["privilege"] != "CREATE"))
        key = (row["role"], row["privilege"])
        _require(key not in privileges)
        privileges.add(key)
    _require(privileges == {(role, privilege) for role in _ROLES for privilege in ("CONNECT", "CREATE", "TEMP")})

    ids, names, ownership = {}, {}, set()
    for row in _rows(shared["global_ownership"], _OWNERSHIP_FIELDS):
        oid, name = row["database_oid"], row["database_name"]
        _require(_name(row["role"]) and row["role"] == _OWNER and row["shared_object"] is False
            and _name(row["dependency_class"]) and row["dependency_class"] == "pg_catalog.pg_proc"
            and type(oid) is int and 0 < oid < 2**32 and _name(name)
            and type(row["owned_objects"]) is int and row["owned_objects"] > 0
            and (oid not in ids or ids[oid] == name) and (name not in names or names[name] == oid))
        key = (row["role"], oid, row["dependency_class"])
        _require(key not in ownership)
        ownership.add(key)
        ids[oid], names[name] = name, oid
    _require(ids.get(database_oid) == database_name and names.get(database_name) == database_oid)

    systems = _object(shared["system_functions"], {"acls", "definers", "schema_acls", "schema_privileges"})
    _require(type(systems["acls"]) is list and systems["acls"] == []
        and type(systems["definers"]) is list and systems["definers"] == [])
    expected_schema = {(schema, administrator, administrator, administrator, privilege, False)
        for schema in ("pg_catalog", "information_schema", "pg_toast") for privilege in ("CREATE", "USAGE")}
    expected_schema |= {(schema, administrator, "PUBLIC", administrator, "USAGE", False)
        for schema in ("pg_catalog", "information_schema")}
    found_schema = set()
    for row in _rows(systems["schema_acls"], _SCHEMA_ACL_FIELDS):
        _require(all(_name(row[key]) for key in ("schema", "owner", "grantee", "grantor"))
            and type(row["privilege_type"]) is str and type(row["is_grantable"]) is bool)
        key = (row["schema"], row["owner"], row["grantee"], row["grantor"], row["privilege_type"], row["is_grantable"])
        _require(key not in found_schema)
        found_schema.add(key)
    _require(found_schema == expected_schema)
    schema_privileges = set()
    for row in _rows(systems["schema_privileges"], _SCHEMA_PRIV_FIELDS):
        _require(_name(row["role"]) and row["role"] in _ROLES
            and _name(row["schema"]) and row["schema"] in {"pg_catalog", "information_schema", "pg_toast"}
            and row["can_create"] is False and type(row["can_use"]) is bool
            and row["can_use"] is (row["schema"] != "pg_toast"))
        key = (row["role"], row["schema"])
        _require(key not in schema_privileges)
        schema_privileges.add(key)
    _require(schema_privileges == {(role, schema) for role in _ROLES
        for schema in ("pg_catalog", "information_schema", "pg_toast")})