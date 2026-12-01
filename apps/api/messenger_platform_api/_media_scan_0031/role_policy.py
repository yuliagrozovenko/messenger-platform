"""Pure installation-phase scanner role policy; no catalogue or startup admission.

Inputs are the local ``role_state`` and four independently collected shared
families from a single caller-owned observation. The caller must establish
completeness, common snapshot and external quiescence. This function does not
verify ACLs, role dependencies other than ownership, ALL ROLES setting contents,
the rest of the 0031 catalogue, or the safety of a later LOGIN transition.
"""

_SCANNER = "messenger_media_scanner"
_FLAGS = frozenset(("rolcanlogin", "rolsuper", "rolcreatedb", "rolcreaterole", "rolinherit",
    "rolreplication", "rolbypassrls"))
_LOCAL_EXTRA = frozenset(("member_of_role", "has_members", "owns_table", "owns_namespace",
    "owns_database", "owns_foreign_function", "owns_default_acl", "schema_create"))
_LOCAL_FIELDS = _FLAGS | _LOCAL_EXTRA | {"rolname", "role_setting_rows"}
_SHARED_FIELDS = _FLAGS | {"rolname", "rolconnlimit", "has_valid_until"}
_EDGE_FIELDS = frozenset(("role", "member", "grantor", "admin_option", "inherit_option", "set_option"))
_SETTING_FIELDS = frozenset(("role", "all_roles", "database_name", "all_databases", "setting_rows", "setting_count"))
_OWNERSHIP_FIELDS = frozenset(("role", "database_oid", "database_name", "shared_object", "dependency_class", "owned_objects"))


class ScannerIdentityPolicyError(ValueError):
    """Fixed diagnostic that does not include role, catalogue or settings data."""

    def __init__(self):
        super().__init__("media_scan_scanner_installation_identity_invalid")


def _require(condition):
    if condition is not True:
        raise ScannerIdentityPolicyError() from None


def _name(value):
    return type(value) is str and 0 < len(value.encode("utf-8")) <= 63 and "\x00" not in value


def _rows(value, fields):
    _require(type(value) is list)
    for row in value:
        _require(type(row) is dict and set(row) == fields)
    return value


def _one(rows, key):
    seen = set()
    for row in rows:
        name = row[key]
        _require(_name(name) and name not in seen)
        seen.add(name)
    _require(_SCANNER in seen)
    return next(row for row in rows if row[key] == _SCANNER)


def validate_scanner_installation_identity(*, local_role_state, shared_role_flags, membership_edges,
        role_setting_counts, global_ownership):
    """Reject unsafe scanner role metadata observed during installation.

    Returns None on this partial policy's success. Lists must be the complete
    collector outputs for their families, not filtered evidence. A caller must
    independently validate their provenance, database identity and ACL scope.
    No result asserts that a database or a cluster is ready to migrate or run.
    """
    try:
        _validate(local_role_state, shared_role_flags, membership_edges, role_setting_counts, global_ownership)
    except ScannerIdentityPolicyError:
        raise
    except (KeyError, TypeError, ValueError, OverflowError, UnicodeError):
        raise ScannerIdentityPolicyError() from None


def _validate(local_role_state, shared_role_flags, membership_edges, role_setting_counts, global_ownership):
    local_rows = _rows(local_role_state, _LOCAL_FIELDS)
    shared_rows = _rows(shared_role_flags, _SHARED_FIELDS)
    local = _one(local_rows, "rolname")
    shared = _one(shared_rows, "rolname")
    scoped_roles = {row["rolname"] for row in local_rows}
    _require(scoped_roles == {row["rolname"] for row in shared_rows})
    for row in local_rows:
        _require(all(type(row[key]) is bool for key in _FLAGS | _LOCAL_EXTRA)
            and type(row["role_setting_rows"]) is int and row["role_setting_rows"] >= 0)
    for row in shared_rows:
        _require(all(type(row[key]) is bool for key in _FLAGS | {"has_valid_until"})
            and type(row["rolconnlimit"]) is int and row["rolconnlimit"] >= -1)
    _require(all(local[key] is False for key in _FLAGS | _LOCAL_EXTRA)
        and local["role_setting_rows"] == 0
        and all(shared[key] is False for key in _FLAGS | {"has_valid_until"})
        and shared["rolconnlimit"] == -1)
    for row in local_rows:
        other = next(item for item in shared_rows if item["rolname"] == row["rolname"])
        _require(all(row[key] is other[key] for key in _FLAGS))

    edge_keys = set()
    for row in _rows(membership_edges, _EDGE_FIELDS):
        _require(all(_name(row[key]) for key in ("role", "member", "grantor"))
            and all(type(row[key]) is bool for key in ("admin_option", "inherit_option", "set_option")))
        key = (row["role"], row["member"], row["grantor"])
        _require(key not in edge_keys and _SCANNER not in key
            and (row["role"] in scoped_roles or row["member"] in scoped_roles))
        edge_keys.add(key)
    for row in local_rows:
        _require(row["member_of_role"] is any(edge[1] == row["rolname"] for edge in edge_keys)
            and row["has_members"] is any(edge[0] == row["rolname"] for edge in edge_keys))

    setting_keys = set()
    for row in _rows(role_setting_counts, _SETTING_FIELDS):
        _require(type(row["all_roles"]) is bool and type(row["all_databases"]) is bool
            and ((row["role"] is None) if row["all_roles"] else _name(row["role"]))
            and ((row["database_name"] is None) if row["all_databases"] else _name(row["database_name"]))
            and type(row["setting_rows"]) is int and row["setting_rows"] > 0
            and type(row["setting_count"]) is int and row["setting_count"] >= 0
            and (row["all_roles"] or row["role"] in scoped_roles)
            and row["role"] != _SCANNER)
        key = (row["role"], row["database_name"])
        _require(key not in setting_keys)
        setting_keys.add(key)
    for row in local_rows:
        _require(row["role_setting_rows"] == sum(setting["setting_rows"] for setting in role_setting_counts
            if setting["role"] == row["rolname"]))

    ownership_keys = set()
    for row in _rows(global_ownership, _OWNERSHIP_FIELDS):
        _require(_name(row["role"]) and type(row["database_oid"]) is int
            and 0 <= row["database_oid"] <= 4294967295 and type(row["shared_object"]) is bool
            and ((row["database_oid"] == 0 and row["database_name"] is None) if row["shared_object"]
                 else (row["database_oid"] > 0 and _name(row["database_name"])))
            and _name(row["dependency_class"]) and type(row["owned_objects"]) is int
            and row["owned_objects"] > 0 and row["role"] in scoped_roles and row["role"] != _SCANNER)
        key = (row["role"], row["database_oid"], row["dependency_class"])
        _require(key not in ownership_keys)
        ownership_keys.add(key)
