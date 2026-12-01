"""Validate supplemental installation observations, without providing admission.

The caller must first authenticate the complete local 0031 catalogue using its
independent profile, then supply both captures from one owned snapshot and keep
the required external quiescence. This check does not collect PostgreSQL data,
authenticate the named role OID independently, create roles or authorize DDL.
"""

from .acl_policy import _RPC
from .catalog_profile import LOCAL_FAMILY_PINS


_INDEX_FIELDS = frozenset(("table_name", "index_name", "indisvalid", "indisready", "indislive",
    "indisunique", "indimmediate", "indisprimary", "indisexclusion", "indcheckxmin"))
_DEPENDENCY_FIELDS = frozenset(("database_oid", "class_identity", "objid", "objsubid", "deptype", "role_oid",
    "local_object_name", "local_identity_arguments", "local_owner"))
_SETTING_FIELDS = frozenset(("database_oid", "role_oid", "entry_count", "only_allowed"))
_INDEX_ROW_FIELDS = frozenset(("tablename", "indexname", "indexdef"))
_CONSTRAINT_FIELDS = frozenset(("relname", "conname", "kind", "condeferrable", "condeferred", "convalidated",
    "definition", "referenced_schema", "referenced_table"))


class ScannerSupplementPolicyError(ValueError):
    """Fixed diagnostic that does not disclose database or catalogue values."""

    def __init__(self):
        super().__init__("media_scan_installation_supplement_invalid")


def _require(value):
    if value is not True:
        raise ScannerSupplementPolicyError() from None


def _name(value):
    return type(value) is str and 0 < len(value.encode("utf-8")) <= 63 and "\x00" not in value


def _oid(value, *, zero=False):
    return type(value) is int and (0 if zero else 1) <= value < 2**32


def _rows(value, fields):
    _require(type(value) is list)
    for row in value:
        _require(type(row) is dict and all(type(key) is str for key in row) and set(row) == fields)
    return value


def validate_scanner_installation_supplement(local, supplement, *, database_name, database_oid):
    """Check index state, scanner shared dependencies and setting safety.

    This is a partial policy: ``local`` must have already passed
    ``validate_scanner_local_catalogue`` in the same caller-owned observation.
    The settings input reports only safe booleans and counts, never values;
    absence or a current-database ALL ROLES empty/exact-two row is accepted.
    None indicates success for these fields only and is not migration approval.
    """
    try:
        _validate(local, supplement, database_name, database_oid)
    except ScannerSupplementPolicyError:
        raise
    except (KeyError, TypeError, ValueError, OverflowError, UnicodeError):
        raise ScannerSupplementPolicyError() from None


def _validate_post_ddl_pre_stamp_supplement(local, supplement, *, database_name, database_oid):
    """Check supplement rules before stamping, with an actual0030 local head."""
    return _validate(local, supplement, database_name, database_oid, pre_stamp=True)


def _validate(local, supplement, database_name, database_oid, *, pre_stamp=False):
    _require(type(pre_stamp) is bool)
    _require(_name(database_name) and _oid(database_oid))
    _require(type(local) is dict and all(type(key) is str for key in local)
        and set(local) == set(LOCAL_FAMILY_PINS) and type(local["schema_head"]) is str
        and local["schema_head"] == ("0030" if pre_stamp else "0031"))
    _require(type(supplement) is dict and all(type(key) is str for key in supplement)
        and set(supplement) == {"index_states", "scanner_dependencies", "setting_safety"})
    _indexes(local, supplement["index_states"])
    _dependencies(supplement["scanner_dependencies"], database_oid)
    _settings(supplement["setting_safety"], database_oid)


def _indexes(local, supplied):
    indexes = _rows(local["indexes"], _INDEX_ROW_FIELDS)
    _require(len(indexes) == 56)
    expected = {}
    for row in indexes:
        _require(_name(row["tablename"]) and _name(row["indexname"]) and type(row["indexdef"]) is str
            and (row["indexdef"].startswith("CREATE UNIQUE INDEX ") or row["indexdef"].startswith("CREATE INDEX ")))
        key = (row["tablename"], row["indexname"])
        _require(key not in expected)
        expected[key] = row["indexdef"].startswith("CREATE UNIQUE INDEX ")

    constraints = {}
    for row in _rows(local["constraints"], _CONSTRAINT_FIELDS):
        _require(_name(row["relname"]) and _name(row["conname"]) and type(row["kind"]) is str
            and type(row["condeferrable"]) is bool and type(row["condeferred"]) is bool
            and type(row["convalidated"]) is bool and type(row["definition"]) is str
            and (row["referenced_schema"] is None or _name(row["referenced_schema"]))
            and (row["referenced_table"] is None or _name(row["referenced_table"])))
        if row["kind"] in {"p", "u"}:
            key = (row["relname"], row["conname"])
            _require(key not in constraints and key in expected and expected[key] is True)
            constraints[key] = (row["kind"] == "p", not row["condeferrable"])
    _require(len(constraints) == 44)

    seen = set()
    rows = _rows(supplied, _INDEX_FIELDS)
    _require(len(rows) == 56)
    flag_fields = _INDEX_FIELDS - {"table_name", "index_name"}
    for row in rows:
        _require(_name(row["table_name"]) and _name(row["index_name"])
            and all(type(row[key]) is bool for key in flag_fields))
        key = (row["table_name"], row["index_name"])
        _require(key in expected and key not in seen
            and row["indisvalid"] is row["indisready"] is row["indislive"] is True
            and row["indisexclusion"] is row["indcheckxmin"] is False
            and row["indisunique"] is expected[key])
        primary, immediate = constraints.get(key, (False, True))
        _require(row["indisprimary"] is primary and row["indimmediate"] is immediate)
        seen.add(key)
    _require(seen == set(expected))


def _dependencies(supplied, database_oid):
    rows = _rows(supplied, _DEPENDENCY_FIELDS)
    _require(len(rows) == 8)
    seen, role_oids, function_names = set(), set(), set()
    schema_count = 0
    for row in rows:
        _require(_oid(row["database_oid"]) and row["database_oid"] == database_oid
            and _oid(row["role_oid"]) and _oid(row["objid"])
            and type(row["objsubid"]) is int and row["objsubid"] == 0
            and type(row["class_identity"]) is str and type(row["deptype"]) is str and row["deptype"] == "a")
        key = (row["class_identity"], row["objid"], row["objsubid"])
        _require(key not in seen)
        seen.add(key)
        role_oids.add(row["role_oid"])
        if row["class_identity"] == "pg_catalog.pg_proc":
            name = row["local_object_name"]
            _require(type(name) is str and name.startswith("public.") and name[7:] in _RPC
                and name[7:] not in function_names and type(row["local_identity_arguments"]) is str
                and row["local_identity_arguments"] == _RPC[name[7:]][0]
                and type(row["local_owner"]) is str and row["local_owner"] == "messenger_media_storage_owner")
            function_names.add(name[7:])
        elif row["class_identity"] == "pg_catalog.pg_namespace":
            _require(type(row["local_object_name"]) is str and row["local_object_name"] == "public"
                and row["local_identity_arguments"] is None and type(row["local_owner"]) is str
                and row["local_owner"] == "pg_database_owner")
            schema_count += 1
        else:
            raise ScannerSupplementPolicyError() from None
    _require(len(role_oids) == 1 and function_names == set(_RPC) and schema_count == 1)


def _settings(supplied, database_oid):
    rows = _rows(supplied, _SETTING_FIELDS)
    _require(len(rows) <= 1)
    for row in rows:
        _require(_oid(row["database_oid"]) and row["database_oid"] == database_oid
            and _oid(row["role_oid"], zero=True) and row["role_oid"] == 0
            and type(row["entry_count"]) is int and row["entry_count"] in (0, 2)
            and row["only_allowed"] is True)
