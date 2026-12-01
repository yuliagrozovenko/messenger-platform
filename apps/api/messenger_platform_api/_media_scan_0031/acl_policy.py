"""Partial local scanner ACL policy for an independently captured 0031 catalogue.

Inputs must be complete, authentic collector output from one caller-owned
snapshot. This pure check neither collects evidence nor proves its provenance,
the completeness of objects omitted for every principal, the shared cluster,
the structural catalogue, startup, migration, or permission to provision LOGIN.
The literal identities below come from the independent 0031 capture and its
schema-origin review, not from the SQL authority being checked.
"""

import re


_SCANNER = "messenger_media_scanner"
_OWNER = "messenger_media_storage_owner"
_PRINCIPALS = frozenset((_SCANNER, _OWNER, "messenger_media_maintenance", "messenger_media_supervisor"))
_GROUPS = frozenset("""schema_head tables functions triggers policies constraints indexes columns privileges
column_privileges function_privileges role_state function_acls table_acls column_acls default_acls schema_acls
nonpublic_owner_acls principal_table_privileges principal_column_privileges principal_function_privileges
principal_schema_privileges principal_default_acls principal_object_acls principal_ownership revision_protections
table_storage parameter_acls ownership_boundary principal_sequence_privileges principal_extra_acls""".split())
_TABLE_PRIVILEGES = frozenset("SELECT INSERT UPDATE DELETE TRUNCATE REFERENCES TRIGGER MAINTAIN".split())
_COLUMN_PRIVILEGES = frozenset("SELECT INSERT UPDATE REFERENCES".split())
_SEQUENCE_PRIVILEGES = frozenset("SELECT UPDATE USAGE".split())
_HASH = re.compile(r"[a-f0-9]{64}\Z", re.ASCII)

# Each entry: full PostgreSQL identity arguments, return type and SHA256 of
# prosrc. Provenance: independent capture 329da06a... and origin review 579117e6...
# Both are local prototype evidence, not an approval of the full 0031 catalogue.
_RPC = {
    "media_scan_capture": ("tenant_uuid uuid, account_uuid uuid, job_uuid uuid, worker_uuid uuid, lease_uuid uuid, lease_secret bytea, lease_generation bigint, observation_uuid uuid, request_sha256 text, structural_result jsonb, antivirus_result jsonb", "pg_catalog.jsonb", "2c2e9cb9e12d7bca70f8a247d9abb099faef1b03039ffea37313dbf76d174e6b"),
    "media_scan_claim": ("tenant_uuid uuid, account_uuid uuid, job_uuid uuid, worker_uuid uuid, request_uuid uuid, lease_uuid uuid, lease_secret bytea, lookup_only boolean", "pg_catalog.jsonb", "1738c1aa4c94f0dc52eb4594f604e66d271520bd6db9207a30f0225aa5f9a73c"),
    "media_scan_discover": ("tenant_uuid uuid, account_uuid uuid, purpose text, after_created_at timestamp with time zone, after_job_uuid uuid, maximum integer", "pg_catalog.jsonb", "35598ffa5faf61f49988d843e3df6cffb2f9869b452d0ca0e266a0a21065fe3c"),
    "media_scan_find_observation": ("tenant_uuid uuid, account_uuid uuid, job_uuid uuid, lease_generation bigint, observation_uuid uuid, request_sha256 text", "pg_catalog.jsonb", "ccd68d421da17db24e3444b20b01ddd878d177b7e582bbf16f556b26ae4deaa3"),
    "media_scan_finish": ("tenant_uuid uuid, account_uuid uuid, job_uuid uuid, worker_uuid uuid, lease_uuid uuid, lease_secret bytea, lease_generation bigint, finish_uuid uuid, completion_code text", "pg_catalog.jsonb", "b1f56152fb3bf1dffa88692b8e2ecc3aa984ee54ba5258d963785da171f038d2"),
    "media_scan_project": ("tenant_uuid uuid, account_uuid uuid, job_uuid uuid, lease_generation bigint, observation_uuid uuid, request_sha256 text", "pg_catalog.jsonb", "270789dd5612ec4e36f6ee2cc2d287caeca68bd8440da8b8b05a3e96651a8714"),
    "media_scan_read_envelope": ("tenant_uuid uuid, account_uuid uuid, job_uuid uuid, worker_uuid uuid, lease_uuid uuid, lease_secret bytea, lease_generation bigint", "pg_catalog.record", "a426952030057461684854c8fdbcf59df71c4be58af4d4d4d5d43da5909da788"),
}
_PUBLIC_TRIGGERS = {
    "billing_catalog_immutable": "2870f963c52d2bc0f051debb6a61914b7e07fb3d0bdb3b24342ade9a8241047b",
    "billing_change_immutable": "59177afbdb004988dd42d625298f24f588db8b20cc6c2e3b42dd6002e499e78e",
    "billing_fake_event_guard": "d2be4a83216b14b01efb65d14924b708457cfc5f6296fdd39dfec60b01ff6c10",
    "billing_fake_object_guard": "4b7e6a80df14072581286696347921ee8ef0993cf8eedf18825b0b0aa2f5f110",
    "billing_payment_attempt_guard": "fba61fd8e842af015d9f004e5de68ed1814488b2880b3af393a0cf9a48290d4d",
    "billing_payment_evidence_immutable": "e79299c26b885259e28d1ade1af4fa1d9b37c5e2633479f2b9ae587c6c02a4e9",
    "billing_payment_raw_guard": "1af26b427fea27b01c3489d707bd4bd2741ff05af9d4d1910a7da5926a657040",
    "usage_billing_period_immutable": "0f979f0c0002bc908daf6075d29e6190cd5c2f905c8c6674bced76ce8ffd165f",
}


class ScannerAclPolicyError(ValueError):
    """Fixed error, with no SQL, role values, catalogue rows or credentials."""

    def __init__(self):
        super().__init__("media_scan_scanner_local_acl_invalid")


def _require(value):
    if value is not True:
        raise ScannerAclPolicyError() from None


def _text(value, *, empty=False):
    return type(value) is str and (empty or bool(value)) and "\x00" not in value


def _rows(actual, name, fields):
    rows = actual[name]
    _require(type(rows) is list)
    for row in rows:
        _require(type(row) is dict and all(type(key) is str for key in row) and set(row) == set(fields.split()))
    return rows


def _unique(rows, fields):
    keys = set()
    for row in rows:
        key = tuple(row[field] for field in fields)
        _require(key not in keys)
        keys.add(key)
    return keys


def _matrix(rows, fields, privileges):
    """Check complete role/privilege cross product for observed object keys."""
    keys = _unique(rows, ("role", *fields, "privilege"))
    objects = {tuple(row[field] for field in fields) for row in rows}
    _require(all(_text(row["role"]) and row["role"] in _PRINCIPALS
        and all(_text(row[field]) for field in fields) and type(row["privilege"]) is str and row["privilege"] in privileges
        and type(row["allowed"]) is bool for row in rows))
    _require(keys == {(role, *obj, privilege) for role in _PRINCIPALS for obj in objects for privilege in privileges})
    _require(all(row["allowed"] is False for row in rows if row["role"] == _SCANNER))
    return objects


def validate_scanner_local_acl(local):
    """Validate scanner access within the captured local user-schema scope.

    Success returns None, not an installation/bootstrap authorization. Other
    role permissions are not rejected merely for being present. PUBLIC language
    defaults and eight pre-existing PUBLIC trigger functions are explicit.
    """
    try:
        _validate(local)
    except ScannerAclPolicyError:
        raise
    except (KeyError, TypeError, ValueError, OverflowError, UnicodeError):
        raise ScannerAclPolicyError() from None


def _validate_post_ddl_pre_stamp_acl(local):
    """Apply the same ACL rules to the genuine0030 pre-stamp phase only."""
    return _validate(local, pre_stamp=True)


def _validate(local, *, pre_stamp=False):
    _require(type(pre_stamp) is bool)
    _require(type(local) is dict and all(type(key) is str for key in local) and set(local) == _GROUPS
        and type(local["schema_head"]) is str and local["schema_head"] == ("0030" if pre_stamp else "0031"))
    table_rows = _rows(local, "principal_table_privileges", "role schema object privilege allowed")
    column_rows = _rows(local, "principal_column_privileges", "role schema object column privilege allowed")
    sequence_rows = _rows(local, "principal_sequence_privileges", "role schema object privilege allowed")
    tables = _matrix(table_rows, ("schema", "object"), _TABLE_PRIVILEGES)
    columns = _matrix(column_rows, ("schema", "object", "column"), _COLUMN_PRIVILEGES)
    _require(bool(tables) and {(schema, table) for schema, table, _ in columns} == tables)
    _matrix(sequence_rows, ("schema", "object"), _SEQUENCE_PRIVILEGES)

    schemas = _rows(local, "principal_schema_privileges", "role schema can_create can_use")
    schema_keys = _unique(schemas, ("role", "schema"))
    _require(all(_text(row["role"]) and row["role"] in _PRINCIPALS and _text(row["schema"])
        and type(row["can_create"]) is type(row["can_use"]) is bool for row in schemas))
    schema_names = {row["schema"] for row in schemas}
    _require("public" in schema_names and schema_keys == {(role, name) for role in _PRINCIPALS for name in schema_names}
        and all(row["can_create"] is False and row["can_use"] is (row["schema"] == "public")
            for row in schemas if row["role"] == _SCANNER)
        and all(obj[0] in schema_names for obj in tables))

    functions = _rows(local, "principal_function_privileges", "role schema proname identity_arguments prosecdef return_type_identity owner source_sha256 language kind allowed")
    function_keys = _unique(functions, ("role", "schema", "proname", "identity_arguments"))
    _require(all(_text(row["role"]) and row["role"] in _PRINCIPALS and _text(row["schema"]) and row["schema"] in schema_names
        and _text(row["proname"]) and _text(row["identity_arguments"], empty=True)
        and type(row["prosecdef"]) is bool and type(row["allowed"]) is bool
        and all(_text(row[key]) for key in ("return_type_identity", "owner", "language", "kind"))
        and type(row["source_sha256"]) is str and _HASH.fullmatch(row["source_sha256"]) is not None
        for row in functions))
    universe = {(row["schema"], row["proname"], row["identity_arguments"]) for row in functions}
    _require(function_keys == {(role, *key) for role in _PRINCIPALS for key in universe})
    by_object = {}
    for row in functions:
        key = (row["schema"], row["proname"], row["identity_arguments"])
        signature = tuple(row[field] for field in ("prosecdef", "return_type_identity", "owner", "source_sha256", "language", "kind"))
        if key in by_object:
            _require(by_object[key] == signature)
        by_object[key] = signature
    allowed = {row["proname"]: row for row in functions if row["role"] == _SCANNER and row["allowed"] is True}
    _require(len(allowed) == 15 and set(allowed) == set(_RPC) | set(_PUBLIC_TRIGGERS)
        and sum(row["role"] == _SCANNER and row["allowed"] is True for row in functions) == 15)
    for name, (arguments, result, digest) in _RPC.items():
        row = allowed[name]
        _require((row["schema"], row["identity_arguments"], row["return_type_identity"], row["owner"],
            row["source_sha256"], row["language"], row["kind"]) == ("public", arguments, result, _OWNER, digest, "plpgsql", "f")
            and row["prosecdef"] is True)
    for name, digest in _PUBLIC_TRIGGERS.items():
        row = allowed[name]
        _require((row["schema"], row["identity_arguments"], row["return_type_identity"], row["owner"],
            row["source_sha256"], row["language"], row["kind"]) == ("public", "", "pg_catalog.trigger", "postgres", digest, "plpgsql", "f")
            and row["prosecdef"] is False)

    raw_functions = _rows(local, "function_acls", "proname identity_arguments grantee grantor privilege_type is_grantable")
    _unique(raw_functions, ("proname", "identity_arguments", "grantee", "grantor", "privilege_type"))
    _require(all(all(_text(row[key], empty=key == "identity_arguments") for key in
        ("proname", "identity_arguments", "grantee", "grantor", "privilege_type"))
        and type(row["is_grantable"]) is bool and row["grantor"] != _SCANNER
        and row["grantee"] != "PUBLIC" for row in raw_functions))
    scanner_raw = [row for row in raw_functions if row["grantee"] == _SCANNER]
    _require(len(scanner_raw) == 7 and {(row["proname"], row["identity_arguments"]) for row in scanner_raw}
        == {(name, value[0]) for name, value in _RPC.items()}
        and all(row["grantor"] == _OWNER and row["privilege_type"] == "EXECUTE"
            and row["is_grantable"] is False for row in scanner_raw))

    objects = _rows(local, "principal_object_acls", "kind schema object column_name object_owner grantee grantor privilege_type is_grantable")
    _unique(objects, ("kind", "schema", "object", "column_name", "grantee", "grantor", "privilege_type"))
    _require(all(all(_text(row[key], empty=key in {"schema", "column_name"}) for key in
        ("kind", "schema", "object", "column_name", "object_owner", "grantee", "grantor", "privilege_type"))
        and type(row["is_grantable"]) is bool and row["grantor"] != _SCANNER
        and row["grantee"] in _PRINCIPALS and row["kind"] in {"table", "column", "function", "schema", "type", "database"}
        and row["object_owner"] != _SCANNER for row in objects))
    scanner_objects = [row for row in objects if row["grantee"] == _SCANNER]
    expected_objects = {("function", "public", name, arguments, _OWNER, _OWNER, "EXECUTE", False)
        for name, (arguments, _, _) in _RPC.items()}
    expected_objects.add(("schema", "public", "public", "", "pg_database_owner", "pg_database_owner", "USAGE", False))
    _require(len(scanner_objects) == 8 and {tuple(row[key] for key in
        ("kind", "schema", "object", "column_name", "object_owner", "grantor", "privilege_type", "is_grantable"))
        for row in scanner_objects} == expected_objects)

    owned = _rows(local, "principal_ownership", "rolname owns_relation owns_schema owns_database function_count")
    owned_keys = _unique(owned, ("rolname",))
    _require(owned_keys == {(role,) for role in _PRINCIPALS}
        and all(_text(row["rolname"]) and all(type(row[key]) is bool for key in ("owns_relation", "owns_schema", "owns_database"))
            and type(row["function_count"]) is int and row["function_count"] >= 0 for row in owned))
    scanner_owned = next(row for row in owned if row["rolname"] == _SCANNER)
    _require(all(scanner_owned[key] is False for key in ("owns_relation", "owns_schema", "owns_database"))
        and scanner_owned["function_count"] == 0)
    _protected_scope(local, table_rows, column_rows, functions)
    _other_acls(local)


def _protected_scope(local, table_rows, column_rows, broad_functions):
    tables = _rows(local, "tables", "relname owner relrowsecurity relforcerowsecurity")
    _unique(tables, ("relname",))
    _require(all(_text(row["relname"]) and _text(row["owner"])
        and type(row["relrowsecurity"]) is type(row["relforcerowsecurity"]) is bool for row in tables))
    table_names = {row["relname"] for row in tables}
    _require(bool(table_names))
    columns = _rows(local, "columns", "relname attname attnum attnotnull datatype type_identity generated default_expression")
    _unique(columns, ("relname", "attname"))
    _require(all(_text(row["relname"]) and _text(row["attname"]) and type(row["attnum"]) is int
        and row["attnum"] > 0 and type(row["attnotnull"]) is bool and _text(row["datatype"]) and _text(row["type_identity"])
        and _text(row["generated"], empty=True) and (row["default_expression"] is None
            or _text(row["default_expression"], empty=True)) for row in columns))
    column_keys = {(row["relname"], row["attname"]) for row in columns}
    _require({table for table, _ in column_keys} == table_names)
    table_acl = _rows(local, "privileges", "role table privilege allowed")
    column_acl = _rows(local, "column_privileges", "role table column privilege allowed")
    _unique(table_acl, ("role", "table", "privilege"))
    _unique(column_acl, ("role", "table", "column", "privilege"))
    _require(all(_text(row["role"]) and _text(row["table"]) and type(row["privilege"]) is str and row["privilege"] in _TABLE_PRIVILEGES
        and type(row["allowed"]) is bool for row in table_acl)
        and all(_text(row["role"]) and _text(row["table"]) and _text(row["column"])
            and type(row["privilege"]) is str and row["privilege"] in _COLUMN_PRIVILEGES and type(row["allowed"]) is bool for row in column_acl))
    scanner_table = {(row["table"], row["privilege"], row["allowed"]) for row in table_acl if row["role"] == _SCANNER}
    scanner_column = {(row["table"], row["column"], row["privilege"], row["allowed"]) for row in column_acl if row["role"] == _SCANNER}
    _require(scanner_table == {(table, privilege, False) for table in table_names for privilege in _TABLE_PRIVILEGES}
        and scanner_column == {(table, column, privilege, False) for table, column in column_keys for privilege in _COLUMN_PRIVILEGES})
    broad_table = {(row["object"], row["privilege"], row["allowed"]) for row in table_rows
        if row["role"] == _SCANNER and row["schema"] == "public"}
    broad_column = {(row["object"], row["column"], row["privilege"], row["allowed"]) for row in column_rows
        if row["role"] == _SCANNER and row["schema"] == "public"}
    _require(scanner_table <= broad_table and scanner_column <= broad_column)

    function_rows = _rows(local, "functions", "proname identity_arguments argument_types all_argument_types argument_modes return_type_identity result_definition language owner prosecdef volatility parallel proconfig public_execute kind argument_defaults source definition function_schema")
    _unique(function_rows, ("function_schema", "proname", "identity_arguments"))
    _require(all(row["function_schema"] == "public" and _text(row["proname"])
        and _text(row["identity_arguments"], empty=True) for row in function_rows))
    protected_functions = {(row["proname"], row["identity_arguments"]) for row in function_rows}
    _require(bool(protected_functions))
    core_functions = _rows(local, "function_privileges", "role proname identity_arguments allowed")
    _unique(core_functions, ("role", "proname", "identity_arguments"))
    _require(all(_text(row["role"]) and _text(row["proname"])
        and _text(row["identity_arguments"], empty=True) and type(row["allowed"]) is bool for row in core_functions))
    scanner_core = {(row["proname"], row["identity_arguments"], row["allowed"]) for row in core_functions if row["role"] == _SCANNER}
    _require(scanner_core == {(name, arguments, name in _RPC and _RPC[name][0] == arguments)
        for name, arguments in protected_functions})
    scanner_broad = {(row["proname"], row["identity_arguments"], row["allowed"]) for row in broad_functions
        if row["role"] == _SCANNER and row["schema"] == "public"}
    _require(scanner_core <= scanner_broad)
    boundary = _rows(local, "ownership_boundary", "role unexpected_owned_objects")
    _unique(boundary, ("role",))
    _require(all(_text(row["role"]) and type(row["unexpected_owned_objects"]) is int
        and row["unexpected_owned_objects"] >= 0 for row in boundary))
    scanner_boundary = [row for row in boundary if row["role"] == _SCANNER]
    _require(len(scanner_boundary) == 1 and scanner_boundary[0]["unexpected_owned_objects"] == 0)


def _other_acls(local):
    table_acls = _rows(local, "table_acls", "relname grantee grantor privilege_type is_grantable")
    _unique(table_acls, ("relname", "grantee", "grantor", "privilege_type"))
    _require(all(all(_text(row[key]) for key in ("relname", "grantee", "grantor", "privilege_type"))
        and type(row["is_grantable"]) is bool and row["grantee"] not in {_SCANNER, "PUBLIC"}
        and row["grantor"] != _SCANNER for row in table_acls))
    column_acls = _rows(local, "column_acls", "relname attname grantee grantor privilege_type is_grantable")
    _unique(column_acls, ("relname", "attname", "grantee", "grantor", "privilege_type"))
    _require(all(all(_text(row[key]) for key in ("relname", "attname", "grantee", "grantor", "privilege_type"))
        and type(row["is_grantable"]) is bool and row["grantee"] not in {_SCANNER, "PUBLIC"}
        and row["grantor"] != _SCANNER for row in column_acls))
    protected_defaults = _rows(local, "default_acls", "owner schema object_type grantee privilege_type is_grantable")
    _unique(protected_defaults, ("owner", "schema", "object_type", "grantee", "privilege_type"))
    _require(all(_text(row["owner"]) and (row["schema"] is None or _text(row["schema"]))
        and all(_text(row[key]) for key in ("object_type", "grantee", "privilege_type"))
        and type(row["is_grantable"]) is bool and row["owner"] != _SCANNER
        and row["grantee"] not in {_SCANNER, "PUBLIC"} for row in protected_defaults))
    defaults = _rows(local, "principal_default_acls", "owner schema object_type grantee grantor privilege_type is_grantable")
    _unique(defaults, ("owner", "schema", "object_type", "grantee", "grantor", "privilege_type"))
    _require(all(_text(row["owner"]) and (row["schema"] is None or _text(row["schema"]))
        and all(_text(row[key]) for key in ("object_type", "grantee", "grantor", "privilege_type"))
        and type(row["is_grantable"]) is bool and row["owner"] != _SCANNER
        and row["grantor"] != _SCANNER and row["grantee"] not in {_SCANNER, "PUBLIC"} for row in defaults))
    parameters = _rows(local, "parameter_acls", "parameter_name grantee grantor privilege_type is_grantable")
    _unique(parameters, ("parameter_name", "grantee", "grantor", "privilege_type"))
    _require(all(all(_text(row[key]) for key in ("parameter_name", "grantee", "grantor", "privilege_type"))
        and type(row["is_grantable"]) is bool and row["grantor"] != _SCANNER
        and row["grantee"] not in {_SCANNER, "PUBLIC"} for row in parameters))
    extra = _rows(local, "principal_extra_acls", "kind object grantee grantor privilege_type is_grantable")
    _unique(extra, ("kind", "object", "grantee", "grantor", "privilege_type"))
    _require(all(all(_text(row[key]) for key in ("kind", "object", "grantee", "grantor", "privilege_type"))
        and type(row["is_grantable"]) is bool and row["grantee"] != _SCANNER
        and row["grantor"] != _SCANNER for row in extra))
    public = [row for row in extra if row["grantee"] == "PUBLIC"]
    _require(len(public) == 4 and {(row["kind"], row["object"], row["grantor"], row["privilege_type"], row["is_grantable"])
        for row in public} == {("language", name, "postgres", "USAGE", False) for name in ("c", "internal", "plpgsql", "sql")})
