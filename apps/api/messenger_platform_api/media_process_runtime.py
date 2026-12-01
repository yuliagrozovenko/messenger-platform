"""Read-only strict0030 runtime capability observation.

Call on the actual runtime connection, with current_user=session_user. This
extends the unchanged0028/0029 private boundary with three process sidecars and
six isolated supervisor capabilities. No DDL, scripts, migrations, checkers,
connection construction or environment access occurs. Catalogue observation is
not a complete DDL/source audit, readiness check, restore fence or OS-death proof.
The caller owns its transaction and original startup timeout; no29 fallback.
"""

import hashlib
import re

from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError

from . import media_storage_0029_sql as snapshot
from . import media_process_0030_sql as process_snapshot


__all__ = ["assert_media_process_runtime_role"]

_ERROR = "media_process_runtime_unsafe"
_OLD_PROTECTED = ("media_resource_usage", "inbox_storage_births",
    "inbox_storage_receipt_charges", "storage_cleanup_transitions")
_OLD_SOURCES = ("inbox_notes", "inbox_note_revisions", "inbox_note_mentions", "inbox_read_markers",
    "inbox_mention_receipts", "inbox_labels", "inbox_saved_replies", "inbox_saved_reply_revisions", "inbox_changes")
_OLD_READ = (*_OLD_SOURCES, "inbox_resource_usage", "billing_subscriptions", "billing_periods")
_OLD_RUNTIME = ("public.inbox_storage_prepare(uuid)",
    "public.inbox_storage_charge(uuid,bigint,bigint,bigint,bigint,bigint,bigint,bigint,bigint,uuid)")
_OLD_SIGNATURES = (*_OLD_RUNTIME, *("public."+name+"()" for name in (
    "inbox_storage_protected_guard", "inbox_storage_source_delta", "inbox_storage_equal_guard",
    "inbox_storage_parent_receipt_guard", "inbox_storage_receipt_guard", "inbox_storage_cleanup_guard")),
    "public.storage_json_quote_v1(text,integer)",
    "public.storage_json_walk_v1(jsonb,integer,integer,integer)",
    "public.storage_canonical_json_v1(jsonb)", "public.inbox_change_metadata_v1(public.inbox_changes)")
# Literal qualified0028 pins, copied from the migration-local snapshot. Runtime
# never imports a migration/checker or derives old authority from a live catalogue.
_OLD_BODY_HASHES = {
    "storage_json_quote_v1": "0494d132302d8acf1704d19eb190a645701a0536af0459f406e948267d6c1275",
    "storage_json_walk_v1": "ae4c583d0ae62cd0bd4b6c65f1bb24528824611945b08245b9566e083ae96dab",
    "storage_canonical_json_v1": "40a5bbd9869ff5d795745fe1f141950eb3162ec9ac6a3e77cf1754cc0cf4a007",
    "inbox_change_metadata_v1": "c0cb3f5e10c8702c074982282e0b09f73217384deda67badd984eaa47d6f6167",
    "inbox_storage_prepare": "3ced4d4d9055df2b9a1f83f59ba1cd691f9b820657fab5dea21c39ef7869cbfc",
    "inbox_storage_charge": "c73910bc45d4f10811aea9fc6b32e52ea08f34be87aec6be5316b4b95da1e8ce",
    "inbox_storage_protected_guard": "1aa3bf76391203d35a78a3a89883fa0de4966db45bdd9132f8803aa9c989a6cf",
    "inbox_storage_source_delta": "dcb600170fe88a04e678e0b53bd4f81f80aea8191ab52e771f632780af3f6e76",
    "inbox_storage_equal_guard": "e51e9ee23c303103e3a251780d41fa8cb4a291a78a425ab735c845adf66c8a03",
    "inbox_storage_parent_receipt_guard": "4503da9ccffb8b111ce7fc7dc6216f94338a8df360d15cf8a9b311a0386c9cdc",
    "inbox_storage_receipt_guard": "ed261a793b48665eb504a18b86e2758a77a3e8f569b23e692c2b11cc22b1ba85",
    "inbox_storage_cleanup_guard": "cc1e98f52166cf8568a5c8db9a3de8e008b0b06abd604860fa55f9b1c7dce19e",
}
_OLD_CODECS = frozenset(("storage_json_quote_v1", "storage_json_walk_v1",
    "storage_canonical_json_v1", "inbox_change_metadata_v1"))
_OLD_ARGUMENT_NAMES = {
    "storage_json_quote_v1": ["source_text", "remaining_bytes"],
    "storage_json_walk_v1": ["payload", "depth", "remaining_nodes", "remaining_bytes",
        "encoded", "node_count", "encoded_bytes"],
    "storage_canonical_json_v1": ["payload"],
    "inbox_change_metadata_v1": ["receipt"],
    "inbox_storage_prepare": ["tenant_uuid"],
    "inbox_storage_charge": ["tenant_uuid", "bytes_delta", "notes_delta", "revisions_delta", "mentions_delta",
        "markers_delta", "labels_delta", "saved_replies_delta", "changes_delta", "receipt_uuid"],
}
_OLD_CODEC_RESULTS = {"storage_json_quote_v1": "pg_catalog.text", "storage_json_walk_v1": "pg_catalog.record",
    "storage_canonical_json_v1": "pg_catalog.text", "inbox_change_metadata_v1": "pg_catalog.bytea"}
_TYPES = {name: "pg_catalog."+actual for name, actual in {
    "uuid": "uuid", "uuid[]": "_uuid", "text": "text", "jsonb": "jsonb", "boolean": "bool",
    "integer": "int4", "bigint": "int8", "bytea": "bytea", "timestamptz": "timestamptz", "numeric": "numeric"}.items()}
_HEADER = re.compile(r"CREATE FUNCTION public\.([a-z_]+)\(([^()]*)\) RETURNS ([a-z]+) "
    r"LANGUAGE plpgsql SECURITY (DEFINER|INVOKER) SET search_path=pg_catalog\s*")


def _require(value):
    if not value:
        raise RuntimeError(_ERROR)


def _identity(signature):
    name, _, arguments = signature.removesuffix(")").partition("(")
    types = tuple(_TYPES.get(item, item) for item in arguments.split(",") if item)
    return "public", name.removeprefix("public."), types


def _new_function_pins():
    pins = {}
    for signature, statement in (*snapshot.FUNCTIONS, *process_snapshot.FUNCTIONS):
        header, separator, body = statement.partition(" AS $$")
        match = _HEADER.fullmatch(header)
        _require(separator and body.endswith("$$") and match is not None)
        names = [item.strip().split(" ", 1)[0] for item in match[2].split(",") if item.strip()]
        identity = _identity(signature)
        _require(identity[1] == match[1] and identity not in pins)
        pins[identity] = (body[:-2], names or None, "pg_catalog."+match[3], match[4] == "DEFINER")
    _require(len(pins) == 47)
    return pins


async def _rows(connection, statement, **parameters):
    return (await connection.execute(text(statement), parameters)).mappings().all()


def _check_old_function(row):
    name = row["proname"]
    codec = name in _OLD_CODECS
    walker = name == "storage_json_walk_v1"
    charge = name == "inbox_storage_charge"
    result = (_OLD_CODEC_RESULTS[name] if codec else
        "public.inbox_resource_usage" if name in {"inbox_storage_prepare", "inbox_storage_charge"} else "pg_catalog.trigger")
    _require(hashlib.sha256(row["prosrc"].encode("utf-8")).hexdigest() == _OLD_BODY_HASHES[name]
        and row["proargnames"] == _OLD_ARGUMENT_NAMES.get(name) and row["result_type"] == result
        and row["prosecdef"] is (not codec and name != "inbox_storage_protected_guard")
        and row["provolatile"] == ("i" if codec else "v") and row["proparallel"] == ("s" if codec else "u")
        and row["proretset"] is walker and row["pronargdefaults"] == (8 if charge else 0)
        and row["no_defaults"] is (not charge))
    if walker:
        _require(row["all_arguments"] == [*row["arguments"], "pg_catalog.text", "pg_catalog.int4", "pg_catalog.int4"]
            and row["proargmodes"] == ["i", "i", "i", "i", "t", "t", "t"])
    else:
        _require(row["proallargtypes"] is None and row["proargmodes"] is None)
    if charge:
        # Deparser spelling may expose the already-typed bigint constant. Accept
        # only literal zero constants and the final typed UUID NULL, never SQL
        # calls/operators/casts to a foreign type as a default expression.
        _require(type(row["default_expressions"]) is str)
        defaults = row["default_expressions"].split(", ")
        zeros = {"0", "0::bigint", "'0'::bigint", "0::pg_catalog.int8", "'0'::pg_catalog.int8"}
        _require(len(defaults) == 8 and all(item in zeros for item in defaults[:-1])
            and defaults[-1] in {"NULL::uuid", "NULL::pg_catalog.uuid"})
    else:
        _require(row["default_expressions"] is None)


async def _check_roles(connection):
    context = (await _rows(connection, """SELECT current_user AS runtime, session_user AS login,
        r.rolname AS administrator FROM pg_catalog.pg_class c
        JOIN pg_catalog.pg_roles r ON r.oid=c.relowner
        JOIN pg_catalog.pg_database d ON d.datname=pg_catalog.current_database() AND d.datdba=r.oid
        WHERE c.oid=pg_catalog.to_regclass('public.media_resource_usage') AND c.relkind='r'
        AND c.relrowsecurity AND c.relforcerowsecurity"""))
    _require(len(context) == 1)
    runtime, login, administrator = (context[0][key] for key in ("runtime", "login", "administrator"))
    _require(runtime == login and len({runtime, administrator, snapshot.OWNER_ROLE,
        snapshot.MAINTENANCE_ROLE, process_snapshot.SUPERVISOR_ROLE}) == 5)
    roles = await _rows(connection, """SELECT r.rolname,
        (r.rolsuper OR r.rolcreatedb OR r.rolcreaterole OR r.rolinherit OR r.rolreplication OR r.rolbypassrls
        OR (r.rolname<>current_user AND r.rolcanlogin)
        OR EXISTS(SELECT 1 FROM pg_catalog.pg_auth_members WHERE member=r.oid OR roleid=r.oid)
        OR EXISTS(SELECT 1 FROM pg_catalog.pg_class WHERE relowner=r.oid)
        OR EXISTS(SELECT 1 FROM pg_catalog.pg_namespace WHERE nspowner=r.oid)
        OR EXISTS(SELECT 1 FROM pg_catalog.pg_database WHERE datdba=r.oid)
        OR EXISTS(SELECT 1 FROM pg_catalog.pg_type WHERE typowner=r.oid)
        OR EXISTS(SELECT 1 FROM pg_catalog.pg_extension WHERE extowner=r.oid)
        OR EXISTS(SELECT 1 FROM pg_catalog.pg_language WHERE lanowner=r.oid)
        OR EXISTS(SELECT 1 FROM pg_catalog.pg_tablespace WHERE spcowner=r.oid)
        OR EXISTS(SELECT 1 FROM pg_catalog.pg_foreign_server WHERE srvowner=r.oid)
        OR EXISTS(SELECT 1 FROM pg_catalog.pg_foreign_data_wrapper WHERE fdwowner=r.oid)
        OR EXISTS(SELECT 1 FROM pg_catalog.pg_largeobject_metadata WHERE lomowner=r.oid)
        OR EXISTS(SELECT 1 FROM pg_catalog.pg_proc WHERE proowner=r.oid AND r.rolname<>:owner)
        OR EXISTS(SELECT 1 FROM pg_catalog.pg_shdepend d
            WHERE d.refclassid='pg_catalog.pg_authid'::pg_catalog.regclass AND d.refobjid=r.oid AND d.deptype='o'
            AND NOT (d.classid='pg_catalog.pg_proc'::pg_catalog.regclass AND r.rolname=:owner))
        OR EXISTS(SELECT 1 FROM pg_catalog.pg_namespace n WHERE pg_catalog.has_schema_privilege(r.oid,n.oid,'CREATE'))
        OR EXISTS(SELECT 1 FROM pg_catalog.pg_default_acl WHERE defaclrole=r.oid)
        OR EXISTS(SELECT 1 FROM pg_catalog.pg_default_acl d,
            LATERAL pg_catalog.aclexplode(d.defaclacl) a WHERE a.grantee=r.oid)
        OR EXISTS(SELECT 1 FROM pg_catalog.pg_parameter_acl p,
            LATERAL pg_catalog.aclexplode(p.paracl) a WHERE a.grantee IN(0,r.oid))) AS unsafe
        FROM pg_catalog.pg_roles r WHERE r.rolname IN(current_user,:owner,:maintenance,:supervisor)""",
        owner=snapshot.OWNER_ROLE, maintenance=snapshot.MAINTENANCE_ROLE, supervisor=process_snapshot.SUPERVISOR_ROLE)
    _require(len(roles) == 4 and all(row["unsafe"] is False for row in roles))
    return runtime, administrator


async def _check_revision(connection, runtime, administrator):
    rows = await _rows(connection, """SELECT r.rolname AS owner,c.relkind::pg_catalog.text AS relkind,
        c.relpersistence::pg_catalog.text AS relpersistence,c.relrowsecurity,c.relforcerowsecurity,
        coalesce(c.relacl,pg_catalog.acldefault('r',c.relowner))=pg_catalog.acldefault('r',c.relowner) AS baseline_acl
        FROM pg_catalog.pg_class c JOIN pg_catalog.pg_roles r ON r.oid=c.relowner
        WHERE c.oid=pg_catalog.to_regclass('public.alembic_version')""")
    _require(len(rows) == 1 and rows[0]["owner"] == administrator and rows[0]["relkind"] == "r"
        and rows[0]["relpersistence"] == "p" and rows[0]["baseline_acl"] is True
        and rows[0]["relrowsecurity"] is False and rows[0]["relforcerowsecurity"] is False)
    revision_columns = await _rows(connection, """SELECT attname FROM pg_catalog.pg_attribute
        WHERE attrelid=pg_catalog.to_regclass('public.alembic_version')
        AND attnum>0 AND NOT attisdropped ORDER BY attnum""")
    _require(len(revision_columns) == 1 and dict(revision_columns[0]) == {"attname": "version_num"})
    columns = await _rows(connection, """SELECT p.attname,grantee.rolname AS grantee,grantor.rolname AS grantor,
        a.privilege_type,a.is_grantable FROM pg_catalog.pg_attribute p
        CROSS JOIN LATERAL pg_catalog.aclexplode(p.attacl) a
        LEFT JOIN pg_catalog.pg_roles grantee ON grantee.oid=a.grantee
        JOIN pg_catalog.pg_roles grantor ON grantor.oid=a.grantor
        WHERE p.attrelid=pg_catalog.to_regclass('public.alembic_version')""")
    _require(len(columns) == 1 and dict(columns[0]) == {"attname": "version_num", "grantee": runtime,
        "grantor": administrator, "privilege_type": "SELECT", "is_grantable": False})
    _require(await connection.scalar(text("""SELECT
        pg_catalog.has_column_privilege(current_user,'public.alembic_version','version_num','SELECT')
        AND NOT pg_catalog.has_table_privilege(current_user,'public.alembic_version',
            'SELECT,INSERT,UPDATE,DELETE,TRUNCATE,REFERENCES,TRIGGER,MAINTAIN')
        AND NOT pg_catalog.has_any_column_privilege(current_user,'public.alembic_version','INSERT,UPDATE,REFERENCES')
        AND NOT pg_catalog.has_table_privilege(:maintenance,'public.alembic_version',
            'SELECT,INSERT,UPDATE,DELETE,TRUNCATE,REFERENCES,TRIGGER,MAINTAIN')
        AND NOT pg_catalog.has_any_column_privilege(:maintenance,'public.alembic_version','SELECT,INSERT,UPDATE,REFERENCES')
        AND NOT EXISTS(SELECT 1 FROM pg_catalog.pg_attribute p
            WHERE p.attrelid=pg_catalog.to_regclass('public.alembic_version') AND p.attnum>0 AND NOT p.attisdropped
            AND p.attname<>'version_num'
            AND pg_catalog.has_column_privilege(current_user,p.attrelid,p.attnum,'SELECT'))"""),
        {"maintenance": snapshot.MAINTENANCE_ROLE}) is True)


async def _check_tables(connection, administrator):
    protected = (*_OLD_PROTECTED, *snapshot.TABLES, *process_snapshot.TABLES)
    tables = await _rows(connection, """SELECT c.relname,r.rolname AS owner,c.relkind::pg_catalog.text AS relkind,
        c.relpersistence::pg_catalog.text AS relpersistence,
        c.relrowsecurity,c.relforcerowsecurity FROM pg_catalog.pg_class c
        JOIN pg_catalog.pg_roles r ON r.oid=c.relowner JOIN pg_catalog.pg_namespace n ON n.oid=c.relnamespace
        WHERE n.nspname='public' AND c.relname=ANY(CAST(:tables AS pg_catalog.text[]))""", tables=list(protected))
    _require(len(tables) == 19 and {row["relname"] for row in tables} == set(protected)
        and all(row["owner"] == administrator and row["relkind"] == "r"
        and row["relpersistence"] == "p" and row["relrowsecurity"] and row["relforcerowsecurity"] for row in tables))
    policies = await _rows(connection, """SELECT tablename,policyname,permissive,roles,cmd,qual,with_check
        FROM pg_catalog.pg_policies WHERE schemaname='public'
        AND tablename=ANY(CAST(:tables AS pg_catalog.text[]))""", tables=list(protected))
    _require(len(policies) == 19 and {row["tablename"] for row in policies} == set(protected)
        and all(row["policyname"] == ("media_process_owner" if row["tablename"] in process_snapshot.TABLES else
            "media_storage_owner" if row["tablename"] in snapshot.TABLES else "inbox_storage_owner")
            and row["permissive"] == "PERMISSIVE"
            and row["roles"] == [snapshot.OWNER_ROLE] and row["cmd"] == "ALL"
            and row["qual"] == row["with_check"] == "true" for row in policies))
    unsafe = await connection.scalar(text("""SELECT EXISTS(SELECT 1 FROM pg_catalog.pg_class c
        CROSS JOIN LATERAL pg_catalog.aclexplode(coalesce(c.relacl,pg_catalog.acldefault('r',c.relowner))) a
        WHERE c.relnamespace='public'::pg_catalog.regnamespace
        AND c.relname=ANY(CAST(:tables AS pg_catalog.text[])) AND a.grantee<>c.relowner
        AND (a.grantee<>pg_catalog.to_regrole(:owner) OR a.grantor<>c.relowner
            OR NOT(a.privilege_type IN('SELECT','INSERT','UPDATE') OR
                (c.relname=ANY(CAST(:sidecars AS pg_catalog.text[])) AND a.privilege_type='DELETE')) OR a.is_grantable))
        OR EXISTS(SELECT 1 FROM pg_catalog.pg_attribute a JOIN pg_catalog.pg_class c ON c.oid=a.attrelid,
            LATERAL pg_catalog.aclexplode(a.attacl) grant_entry
            WHERE c.relnamespace='public'::pg_catalog.regnamespace
            AND c.relname=ANY(CAST(:tables AS pg_catalog.text[])))"""),
        {"tables": list(protected), "sidecars": list(process_snapshot.TABLES), "owner": snapshot.OWNER_ROLE})
    _require(unsafe is False)
    for table in protected:
        _require(await connection.scalar(text("""SELECT NOT (
            pg_catalog.has_table_privilege(current_user,:table,'SELECT,INSERT,UPDATE,DELETE,TRUNCATE,REFERENCES,TRIGGER,MAINTAIN')
            OR pg_catalog.has_any_column_privilege(current_user,:table,'SELECT,INSERT,UPDATE,REFERENCES')
            OR pg_catalog.has_table_privilege(:maintenance,:table,'SELECT,INSERT,UPDATE,DELETE,TRUNCATE,REFERENCES,TRIGGER,MAINTAIN')
            OR pg_catalog.has_any_column_privilege(:maintenance,:table,'SELECT,INSERT,UPDATE,REFERENCES')
            OR pg_catalog.has_table_privilege(:supervisor,:table,'SELECT,INSERT,UPDATE,DELETE,TRUNCATE,REFERENCES,TRIGGER,MAINTAIN')
            OR pg_catalog.has_any_column_privilege(:supervisor,:table,'SELECT,INSERT,UPDATE,REFERENCES'))"""),
            {"table": "public."+table, "maintenance": snapshot.MAINTENANCE_ROLE,
             "supervisor": process_snapshot.SUPERVISOR_ROLE}) is True)


async def _check_owner_grants(connection, administrator):
    read_tables = {*_OLD_PROTECTED, *_OLD_READ, *snapshot.TABLES, *snapshot.PUBLIC_LOCK_TABLES, *process_snapshot.TABLES}
    expected = {(table, "SELECT") for table in read_tables}
    expected |= {(table, "INSERT") for table in (*_OLD_PROTECTED, "inbox_resource_usage", *snapshot.TABLES)}
    expected |= {(table, "UPDATE") for table in (*_OLD_PROTECTED, *snapshot.TABLES)}
    expected |= {(table, privilege) for table in process_snapshot.TABLES for privilege in ("INSERT", "UPDATE", "DELETE")}
    grants = await _rows(connection, """SELECT n.nspname,c.relname,a.privilege_type,a.is_grantable,
        grantor.rolname AS grantor FROM pg_catalog.pg_class c JOIN pg_catalog.pg_namespace n ON n.oid=c.relnamespace,
        LATERAL pg_catalog.aclexplode(c.relacl) a JOIN pg_catalog.pg_roles grantor ON grantor.oid=a.grantor
        WHERE a.grantee=pg_catalog.to_regrole(:owner)""", owner=snapshot.OWNER_ROLE)
    _require(len(grants) == len(expected) and {(row["relname"], row["privilege_type"]) for row in grants} == expected
        and all(row["nspname"] == "public" and row["grantor"] == administrator and not row["is_grantable"] for row in grants))
    columns = await _rows(connection, """SELECT n.nspname,c.relname,p.attname,a.privilege_type,a.is_grantable,
        grantor.rolname AS grantor FROM pg_catalog.pg_attribute p JOIN pg_catalog.pg_class c ON c.oid=p.attrelid
        JOIN pg_catalog.pg_namespace n ON n.oid=c.relnamespace,
        LATERAL pg_catalog.aclexplode(p.attacl) a JOIN pg_catalog.pg_roles grantor ON grantor.oid=a.grantor
        WHERE a.grantee=pg_catalog.to_regrole(:owner)""", owner=snapshot.OWNER_ROLE)
    expected_columns = {("inbox_resource_usage", name) for name in (
        "notes", "revisions", "mentions", "markers", "labels", "saved_replies", "changes", "retained_content_bytes", "updated_at")}
    expected_columns |= {(table, "id") for table in ("billing_subscriptions", "billing_periods", *snapshot.PUBLIC_LOCK_TABLES)}
    _require(len(columns) == len(expected_columns) and {(row["relname"], row["attname"]) for row in columns} == expected_columns
        and all(row["nspname"] == "public" and row["privilege_type"] == "UPDATE"
            and row["grantor"] == administrator and not row["is_grantable"] for row in columns))


async def _check_functions(connection, runtime):
    pins = _new_function_pins()
    old = {_identity(signature) for signature in _OLD_SIGNATURES}
    _require({identity[1] for identity in old} == set(_OLD_BODY_HASHES))
    identities = old | set(pins)
    functions = await _rows(connection, """SELECT p.oid,p.proname,n.nspname,r.rolname AS owner,
        p.prosrc,p.proconfig,p.prosecdef,l.lanname,p.prokind::pg_catalog.text AS prokind,
        p.provolatile::pg_catalog.text AS provolatile,p.proparallel::pg_catalog.text AS proparallel,p.proleakproof,
        p.proisstrict,p.proretset,p.provariadic,p.pronargdefaults,p.proargdefaults IS NULL AS no_defaults,
        pg_catalog.pg_get_expr(p.proargdefaults,0) AS default_expressions,
        p.prosupport::pg_catalog.oid AS prosupport,p.proallargtypes,
        p.proargmodes::pg_catalog.text[] AS proargmodes,p.proargnames,
        rn.nspname||'.'||rt.typname AS result_type,
        CASE WHEN p.proallargtypes IS NULL THEN NULL ELSE ARRAY(
            SELECT tn.nspname||'.'||t.typname FROM pg_catalog.unnest(p.proallargtypes)
                WITH ORDINALITY argument(type_id,position) JOIN pg_catalog.pg_type t ON t.oid=argument.type_id
                JOIN pg_catalog.pg_namespace tn ON tn.oid=t.typnamespace ORDER BY argument.position) END AS all_arguments,
        ARRAY(SELECT tn.nspname||'.'||t.typname FROM pg_catalog.unnest(p.proargtypes::pg_catalog.oid[])
            WITH ORDINALITY argument(type_id,position) JOIN pg_catalog.pg_type t ON t.oid=argument.type_id
            JOIN pg_catalog.pg_namespace tn ON tn.oid=t.typnamespace ORDER BY argument.position) AS arguments
        FROM pg_catalog.pg_proc p JOIN pg_catalog.pg_namespace n ON n.oid=p.pronamespace
        JOIN pg_catalog.pg_roles r ON r.oid=p.proowner JOIN pg_catalog.pg_language l ON l.oid=p.prolang
        JOIN pg_catalog.pg_type rt ON rt.oid=p.prorettype JOIN pg_catalog.pg_namespace rn ON rn.oid=rt.typnamespace
        WHERE p.proowner=pg_catalog.to_regrole(:owner) OR p.proname=ANY(CAST(:names AS pg_catalog.text[]))""",
        owner=snapshot.OWNER_ROLE, names=sorted(identity[1] for identity in identities))
    actual = {(row["nspname"], row["proname"], tuple(row["arguments"])): row for row in functions}
    _require(len(functions) == len(actual) == 59 and set(actual) == identities)
    for identity, row in actual.items():
        _require(row["owner"] == snapshot.OWNER_ROLE and row["lanname"] == "plpgsql"
            and row["prokind"] == "f" and row["proconfig"] == ["search_path=pg_catalog"]
            and not any(row[key] for key in ("proleakproof", "proisstrict", "provariadic", "prosupport")))
        if identity in pins:
            body, names, result, definer = pins[identity]
            _require(row["prosrc"] == body and row["proargnames"] == names and row["result_type"] == result
                and row["prosecdef"] is definer and row["provolatile"] == "v" and row["proparallel"] == "u"
                and not any(row[key] for key in ("proleakproof", "proisstrict", "proretset", "provariadic",
                    "pronargdefaults", "prosupport")) and row["no_defaults"]
                and row["proallargtypes"] is None and row["proargmodes"] is None)
        else:
            _check_old_function(row)
    by_oid = {row["oid"]: identity for identity, row in actual.items()}
    unbound = {_identity(signature) for signature in snapshot.RUNTIME_SIGNATURES
        if signature.split("(", 1)[0].split(".")[-1] in process_snapshot.UNBOUND_NAMES}
    runtime_ids = ({_identity(signature) for signature in (*_OLD_RUNTIME, *snapshot.RUNTIME_SIGNATURES)} - unbound
        | {_identity(signature) for signature in process_snapshot.RUNTIME_SIGNATURES})
    maintenance_ids = {_identity(signature) for signature in snapshot.MAINTENANCE_SIGNATURES}
    supervisor_ids = {_identity(signature) for signature in process_snapshot.SUPERVISOR_SIGNATURES}
    expected = {(identity, snapshot.OWNER_ROLE) for identity in identities}
    expected |= {(identity, runtime) for identity in runtime_ids}
    expected |= {(identity, snapshot.MAINTENANCE_ROLE) for identity in maintenance_ids}
    expected |= {(identity, process_snapshot.SUPERVISOR_ROLE) for identity in supervisor_ids}
    grants = await _rows(connection, """SELECT p.oid,grantee.rolname AS grantee,grantor.rolname AS grantor,
        a.privilege_type,a.is_grantable FROM pg_catalog.pg_proc p
        CROSS JOIN LATERAL pg_catalog.aclexplode(coalesce(p.proacl,pg_catalog.acldefault('f',p.proowner))) a
        LEFT JOIN pg_catalog.pg_roles grantee ON grantee.oid=a.grantee
        JOIN pg_catalog.pg_roles grantor ON grantor.oid=a.grantor
        WHERE p.proowner=pg_catalog.to_regrole(:owner)
            OR a.grantee IN(pg_catalog.to_regrole(:owner),pg_catalog.to_regrole(:maintenance),pg_catalog.to_regrole(:supervisor))""",
        owner=snapshot.OWNER_ROLE, maintenance=snapshot.MAINTENANCE_ROLE, supervisor=process_snapshot.SUPERVISOR_ROLE)
    _require(len(grants) == len(expected)
        and {(by_oid.get(row["oid"]), row["grantee"]) for row in grants} == expected
        and all(row["grantor"] == snapshot.OWNER_ROLE and row["privilege_type"] == "EXECUTE"
            and not row["is_grantable"] for row in grants))
    for row in functions:
        identity = by_oid[row["oid"]]
        privileges = (await connection.execute(text("""SELECT
            pg_catalog.has_function_privilege(current_user,CAST(:oid AS pg_catalog.oid),'EXECUTE'),
            pg_catalog.has_function_privilege(:maintenance,CAST(:oid AS pg_catalog.oid),'EXECUTE'),
            pg_catalog.has_function_privilege(:supervisor,CAST(:oid AS pg_catalog.oid),'EXECUTE')"""),
            {"oid": row["oid"], "maintenance": snapshot.MAINTENANCE_ROLE,
             "supervisor": process_snapshot.SUPERVISOR_ROLE})).one()
        _require(tuple(privileges) == (identity in runtime_ids, identity in maintenance_ids, identity in supervisor_ids))
    return {snapshot.MAINTENANCE_ROLE: [actual[identity]["oid"] for identity in maintenance_ids],
        process_snapshot.SUPERVISOR_ROLE: [actual[identity]["oid"] for identity in supervisor_ids]}


async def _check_isolated_role(connection, administrator, role, allowed_oids):
    schemas = await _rows(connection, """SELECT r.rolname,n.nspname,a.privilege_type,a.is_grantable,
        grantor.rolname AS grantor,schema_owner.rolname AS schema_owner,database_owner.rolname AS database_owner
        FROM pg_catalog.pg_namespace n
        JOIN pg_catalog.pg_roles schema_owner ON schema_owner.oid=n.nspowner
        JOIN pg_catalog.pg_database d ON d.datname=pg_catalog.current_database()
        JOIN pg_catalog.pg_roles database_owner ON database_owner.oid=d.datdba,
        LATERAL pg_catalog.aclexplode(n.nspacl) a JOIN pg_catalog.pg_roles r ON r.oid=a.grantee
        JOIN pg_catalog.pg_roles grantor ON grantor.oid=a.grantor
        WHERE r.rolname IN(:owner,:maintenance)""", owner=snapshot.OWNER_ROLE, maintenance=role)
    _require(len(schemas) == 2 and {row["rolname"] for row in schemas} == {snapshot.OWNER_ROLE, role}
        and all(row["nspname"] == "public" and row["privilege_type"] == "USAGE"
            and row["database_owner"] == administrator and row["schema_owner"] in {administrator, "pg_database_owner"}
            and row["grantor"] == row["schema_owner"] and not row["is_grantable"] for row in schemas))
    unsafe = await connection.scalar(text("""SELECT
        EXISTS(SELECT 1 FROM pg_catalog.pg_class c,LATERAL pg_catalog.aclexplode(c.relacl) a
            WHERE a.grantee=pg_catalog.to_regrole(:maintenance))
        OR EXISTS(SELECT 1 FROM pg_catalog.pg_attribute c,LATERAL pg_catalog.aclexplode(c.attacl) a
            WHERE a.grantee=pg_catalog.to_regrole(:maintenance))
        OR EXISTS(SELECT 1 FROM pg_catalog.pg_class c JOIN pg_catalog.pg_namespace n ON n.oid=c.relnamespace
            WHERE CASE WHEN n.nspname NOT IN('pg_catalog','information_schema') AND n.nspname NOT LIKE 'pg_toast%'
            AND c.relkind IN('r','p','v','m','f') THEN (
                pg_catalog.has_table_privilege(:maintenance,c.oid,'SELECT,INSERT,UPDATE,DELETE,TRUNCATE,REFERENCES,TRIGGER,MAINTAIN')
                OR pg_catalog.has_any_column_privilege(:maintenance,c.oid,'SELECT,INSERT,UPDATE,REFERENCES'))
            ELSE false END)
        OR EXISTS(SELECT 1 FROM pg_catalog.pg_class c JOIN pg_catalog.pg_namespace n ON n.oid=c.relnamespace
            WHERE CASE WHEN c.relkind='S' AND n.nspname NOT IN('pg_catalog','information_schema')
                AND n.nspname NOT LIKE 'pg_toast%' THEN
                pg_catalog.has_sequence_privilege(:maintenance,c.oid,'SELECT,UPDATE,USAGE') ELSE false END)
        OR EXISTS(SELECT 1 FROM pg_catalog.pg_proc p JOIN pg_catalog.pg_namespace n ON n.oid=p.pronamespace
            WHERE CASE WHEN n.nspname NOT IN('pg_catalog','information_schema')
            AND n.nspname NOT LIKE 'pg_toast%' AND p.prokind IN('f','p','a','w')
            AND NOT p.oid=ANY(CAST(:allowed AS pg_catalog.oid[]))
            AND (n.nspname<>'public' OR p.prorettype<>'pg_catalog.trigger'::pg_catalog.regtype OR p.prosecdef)
            THEN pg_catalog.has_function_privilege(:maintenance,p.oid,'EXECUTE') ELSE false END)
        OR EXISTS(SELECT 1 FROM pg_catalog.pg_database c,LATERAL pg_catalog.aclexplode(c.datacl) a
            WHERE a.grantee IN(pg_catalog.to_regrole(:owner),pg_catalog.to_regrole(:maintenance)))
        OR EXISTS(SELECT 1 FROM pg_catalog.pg_type c,LATERAL pg_catalog.aclexplode(c.typacl) a
            WHERE a.grantee IN(pg_catalog.to_regrole(:owner),pg_catalog.to_regrole(:maintenance)))
        OR EXISTS(SELECT 1 FROM pg_catalog.pg_language c,LATERAL pg_catalog.aclexplode(c.lanacl) a
            WHERE a.grantee IN(pg_catalog.to_regrole(:owner),pg_catalog.to_regrole(:maintenance)))
        OR EXISTS(SELECT 1 FROM pg_catalog.pg_tablespace c,LATERAL pg_catalog.aclexplode(c.spcacl) a
            WHERE a.grantee IN(pg_catalog.to_regrole(:owner),pg_catalog.to_regrole(:maintenance)))
        OR EXISTS(SELECT 1 FROM pg_catalog.pg_foreign_server c,LATERAL pg_catalog.aclexplode(c.srvacl) a
            WHERE a.grantee IN(pg_catalog.to_regrole(:owner),pg_catalog.to_regrole(:maintenance)))
        OR EXISTS(SELECT 1 FROM pg_catalog.pg_foreign_data_wrapper c,LATERAL pg_catalog.aclexplode(c.fdwacl) a
            WHERE a.grantee IN(pg_catalog.to_regrole(:owner),pg_catalog.to_regrole(:maintenance)))
        OR EXISTS(SELECT 1 FROM pg_catalog.pg_largeobject_metadata c,LATERAL pg_catalog.aclexplode(c.lomacl) a
            WHERE a.grantee IN(pg_catalog.to_regrole(:owner),pg_catalog.to_regrole(:maintenance)))"""),
        {"owner": snapshot.OWNER_ROLE, "maintenance": role, "allowed": allowed_oids})
    _require(unsafe is False)


async def assert_media_process_runtime_role(connection):
    """Reject an incomplete0030 catalogue or private-role capability drift.

    Only SELECTs run on the caller's connection. No transaction is committed,
    rolled back or reconfigured; the caller owns its lifetime and startup budget.
    All failures use a fixed private error; external cancellation propagates.
    """
    try:
        runtime, administrator = await _check_roles(connection)
        await _check_revision(connection, runtime, administrator)
        revisions = (await connection.execute(text("SELECT version_num FROM public.alembic_version"))).scalars().all()
        _require(revisions == ["0030"])
        await _check_tables(connection, administrator)
        await _check_owner_grants(connection, administrator)
        isolated_oids = await _check_functions(connection, runtime)
        for role, allowed_oids in isolated_oids.items():
            await _check_isolated_role(connection, administrator, role, allowed_oids)
    except SQLAlchemyError:
        raise RuntimeError(_ERROR) from None
