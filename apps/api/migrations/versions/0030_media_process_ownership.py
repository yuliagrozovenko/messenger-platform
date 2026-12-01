"""Candidate process-bound receive capabilities; quiescent0029 cutover only.

Stop/reap old writers and prevent reconnect before migration. Catalogue session
checks cannot establish that external deployment fence. No LOGIN role is enabled.
"""
import hashlib
import json
import re

from alembic import context, op
import sqlalchemy as sa

from messenger_platform_api import inbox_storage_0028_sql as inbox
from messenger_platform_api import media_process_0030_sql as process
from messenger_platform_api import media_storage_0029_sql as media
from messenger_platform_api import storage_canonical_0028_sql as canonical

revision = "0030"
down_revision = "0029"
branch_labels = None
depends_on = None

# Compact literal projection of the approved0029 catalogue in
# scripts/media_storage_0029_catalog.py (origin b720ea63...); no checker imports.
# Each digest covers sorted compact JSON arrays in the field order below.
_CATALOG_PINS = {
    "constraints": (240, "79310628da81775349beda53700caa0319bc9554f6eb990c65522467103932bf",
        ("relname", "conname", "kind", "condeferrable", "condeferred", "convalidated", "definition", "referenced_schema", "referenced_table")),
    "columns": (184, "8bf3277aaaceca6b131f322bd2a464d53a05b5d99c1a3ff597a81475b5273b6b",
        ("relname", "attname", "attnum", "attnotnull", "datatype", "generated", "default_expression")),
    "indexes": (33, "939beb70ef0ddad2f5dbae235bc4c482efa5371992e2e7486e433e4c0175bf3e", ("tablename", "indexname", "indexdef")),
    "triggers": (60, "30fcd28f5cb74ae295c5c4ea8a728c1cb4b21b426bd4568642608602d9259fdb",
        ("relname", "tgname", "enabled", "tgdeferrable", "tginitdeferred", "definition", "function_name", "function_schema")),
    "policies": (31, "8f7bd7a6670f38b24fd078ee95b97ab436395eeaa2b3d3f3012acc3463f124d2",
        ("tablename", "policyname", "permissive", "roles", "cmd", "qual", "with_check")),
}

# Root's owned fresh0028->0029 catalogue comparison approved the second full
# 240-row digest: the two Inbox xid CHECK definitions differ only in grouping.
# A third full240 digest is approved from the owned restored0029 schema-only
# capture: seven media CHECK definitions flatten AND-group parentheses only.
# All240 keys/non-definition fields and the four other groups remain exact.
# Independent approval: work/media-process-restored-check-pin-approval-first.json
# SHA256 2cdc95a9426ee2d1140e8992a75ff714941765167f759320f5c5dc48437882e3.
# Accept only these three complete catalogues, without a parser or per-row
# alternative combinations. Runtime function/interface/ACL pins stay unchanged.
_CONSTRAINT_DIGESTS = frozenset({
    "79310628da81775349beda53700caa0319bc9554f6eb990c65522467103932bf",
    "4abba27614f108bbbf201428201cdd434a5c8c6eb0d9604b9b73b9438af77c2e",
    "69cbb89c13413b938f332d44fba24c8ac3fe19424e6623f992c4be886b7df3b6",
})


def _require(value, code="media_process_previous_catalog_unsafe"):
    if not value:
        raise RuntimeError(code)


def _rows(connection, statement, **parameters):
    return [dict(row) for row in connection.execute(sa.text(statement), parameters).mappings()]


def _hash(value):
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def _validate_literal_catalog(connection):
    tables = list((*inbox.PROTECTED_TABLES, *media.TABLES))
    queries = {
        "constraints": """SELECT c.relname,k.conname,k.contype::text AS kind,k.condeferrable,k.condeferred,k.convalidated,
            pg_get_constraintdef(k.oid) AS definition,rn.nspname AS referenced_schema,reference.relname AS referenced_table
            FROM pg_constraint k JOIN pg_class c ON c.oid=k.conrelid LEFT JOIN pg_class reference ON reference.oid=k.confrelid
            LEFT JOIN pg_namespace rn ON rn.oid=reference.relnamespace WHERE c.relnamespace='public'::regnamespace
            AND c.relname=ANY(:tables) AND k.contype<>'t'""",
        "columns": """SELECT c.relname,a.attname,a.attnum,a.attnotnull,format_type(a.atttypid,a.atttypmod) AS datatype,
            a.attgenerated::text AS generated,pg_get_expr(d.adbin,d.adrelid) AS default_expression
            FROM pg_class c JOIN pg_attribute a ON a.attrelid=c.oid LEFT JOIN pg_attrdef d ON d.adrelid=c.oid AND d.adnum=a.attnum
            WHERE c.relnamespace='public'::regnamespace AND c.relname=ANY(:tables) AND a.attnum>0 AND NOT a.attisdropped""",
        "indexes": """SELECT tablename,indexname,indexdef FROM pg_indexes WHERE schemaname='public'
            AND (tablename=ANY(:tables) OR indexname LIKE 'uq_inbox_storage_%')""",
        "triggers": """SELECT c.relname,t.tgname,t.tgenabled::text AS enabled,t.tgdeferrable,t.tginitdeferred,
            pg_get_triggerdef(t.oid) AS definition,p.proname AS function_name,n.nspname AS function_schema
            FROM pg_trigger t JOIN pg_class c ON c.oid=t.tgrelid JOIN pg_proc p ON p.oid=t.tgfoid
            JOIN pg_namespace n ON n.oid=p.pronamespace WHERE c.relnamespace='public'::regnamespace AND NOT t.tgisinternal
            AND (t.tgname LIKE 'inbox_storage_%' OR t.tgname LIKE 'media_%' OR c.relname=ANY(:tables))""",
        "policies": """SELECT tablename,policyname,permissive,roles,cmd,qual,with_check FROM pg_policies
            WHERE schemaname='public' AND (:owner=ANY(roles::text[]) OR tablename=ANY(:tables))""",
    }
    for group, statement in queries.items():
        rows = _rows(connection, statement, tables=tables, owner=process.OWNER_ROLE)
        count, digest, fields = _CATALOG_PINS[group]
        encoded = sorted(json.dumps([row[field] for field in fields], ensure_ascii=False, separators=(",", ":")) for row in rows)
        allowed = _CONSTRAINT_DIGESTS if group == "constraints" else {digest}
        _require(len(rows) == count and _hash("\n".join(encoded)) in allowed)


def _old_sources():
    statements = (*inbox.FUNCTION_SQL, *(value for value in canonical.STORAGE_CANONICAL_DDL
        if value.startswith("CREATE FUNCTION")), *media.FUNCTION_SQL)
    pins = {}
    for statement in statements:
        header, separator, body = statement.partition("AS $$")
        match = re.match(r"CREATE FUNCTION public\.([a-z0-9_]+)\((.*?)\)\s*RETURNS\s", header, re.S)
        _require(match is not None and separator and body.endswith("$$"))
        name = match[1]
        _require(name not in pins)
        names = [argument.strip().split()[0] for argument in match[2].split(",") if argument.strip()]
        if name == "storage_json_walk_v1":
            names += ["encoded", "node_count", "encoded_bytes"]
        pins[name] = {"source": _hash(body[:-2]), "definer": "SECURITY DEFINER" in header,
            "names": names or None, "immutable": "IMMUTABLE" in header,
            "parallel_safe": "PARALLEL SAFE" in header}
    _require(len(pins) == 43)
    return pins


def _validate_functions(connection, runtime, *, cutover):
    """Exact43 frozen bodies/interfaces, explicit three-ACL cutover delta only."""
    pins = _old_sources()
    signatures = (*inbox.FUNCTION_SIGNATURES, *canonical.STORAGE_CANONICAL_SIGNATURES, *media.FUNCTION_SIGNATURES)
    types = {name: "pg_catalog."+actual for name, actual in {
        "uuid": "uuid", "uuid[]": "_uuid", "text": "text", "jsonb": "jsonb", "boolean": "bool",
        "integer": "int4", "bigint": "int8", "bytea": "bytea", "timestamptz": "timestamptz"}.items()}
    argument_pins = {}
    for signature in signatures:
        name, _, arguments = signature.removesuffix(")").partition("(")
        argument_pins[name.removeprefix("public.")] = [types.get(value, value) for value in arguments.split(",") if value]
    functions = _rows(connection, """SELECT p.proname,p.prosrc,p.prosecdef,p.proargnames,p.proconfig,
        p.provolatile::text AS volatility,p.proparallel::text AS parallel,l.lanname,
        p.proretset,p.pronargdefaults,p.proargmodes::text[] AS proargmodes,p.proisstrict,p.proleakproof,p.prokind::text AS kind,
        pg_get_expr(p.proargdefaults,0) AS default_expressions,pg_get_userbyid(p.proowner) AS owner,
        ARRAY(SELECT tn.nspname||'.'||t.typname FROM unnest(p.proargtypes::oid[]) WITH ORDINALITY argument(type_id,position)
            JOIN pg_type t ON t.oid=argument.type_id JOIN pg_namespace tn ON tn.oid=t.typnamespace ORDER BY argument.position) AS arguments,
        ARRAY(SELECT tn.nspname||'.'||t.typname FROM unnest(coalesce(p.proallargtypes,p.proargtypes::oid[])) WITH ORDINALITY argument(type_id,position)
            JOIN pg_type t ON t.oid=argument.type_id JOIN pg_namespace tn ON tn.oid=t.typnamespace ORDER BY argument.position) AS all_arguments,
        rn.nspname||'.'||rt.typname AS result_type
        FROM pg_proc p JOIN pg_namespace n ON n.oid=p.pronamespace JOIN pg_language l ON l.oid=p.prolang
        JOIN pg_type rt ON rt.oid=p.prorettype JOIN pg_namespace rn ON rn.oid=rt.typnamespace
        WHERE p.oid=ANY(ARRAY(SELECT to_regprocedure(signature) FROM unnest(CAST(:signatures AS text[])) signature))""",
        signatures=list(signatures))
    _require(len(functions) == 43 and {row["proname"] for row in functions} == set(pins))
    for row in functions:
        pin = pins[row["proname"]]
        result = ("pg_catalog.text" if row["proname"] in {"storage_json_quote_v1", "storage_canonical_json_v1"}
            else "pg_catalog.record" if row["proname"] == "storage_json_walk_v1"
            else "pg_catalog.bytea" if row["proname"] == "inbox_change_metadata_v1"
            else "public.inbox_resource_usage" if row["proname"] in {"inbox_storage_prepare", "inbox_storage_charge"}
            else "pg_catalog.trigger" if "RETURNS trigger" in next(value for value in
                (*inbox.FUNCTION_SQL, *media.FUNCTION_SQL) if value.startswith("CREATE FUNCTION public."+row["proname"]+"("))
            else "pg_catalog.jsonb")
        _require(_hash(row["prosrc"]) == pin["source"] and row["prosecdef"] is pin["definer"]
            and row["proargnames"] == pin["names"] and row["owner"] == process.OWNER_ROLE
            and row["lanname"] == "plpgsql" and row["proconfig"] == ["search_path=pg_catalog"]
            and row["volatility"] == ("i" if pin["immutable"] else "v")
            and row["parallel"] == ("s" if pin["parallel_safe"] else "u")
            and row["result_type"] == result and row["proretset"] is (row["proname"] == "storage_json_walk_v1")
            and row["kind"] == "f" and row["proisstrict"] is False and row["proleakproof"] is False
            and row["arguments"] == argument_pins[row["proname"]]
            and row["all_arguments"] == argument_pins[row["proname"]] +
                (["pg_catalog.text", "pg_catalog.int4", "pg_catalog.int4"] if row["proname"] == "storage_json_walk_v1" else [])
            and row["proargmodes"] == (["i", "i", "i", "i", "t", "t", "t"] if row["proname"] == "storage_json_walk_v1" else None)
            and row["pronargdefaults"] == (8 if row["proname"] == "inbox_storage_charge" else 0))
        if row["proname"] == "inbox_storage_charge":
            _require(isinstance(row["default_expressions"], str))
            defaults = row["default_expressions"].split(", ")
            zeros = {"0", "0::bigint", "'0'::bigint", "0::pg_catalog.int8", "'0'::pg_catalog.int8"}
            _require(len(defaults) == 8 and all(value in zeros for value in defaults[:-1])
                and defaults[-1] in {"NULL::uuid", "NULL::pg_catalog.uuid"})
        else:
            _require(row["default_expressions"] is None)
    acls = _rows(connection, """SELECT p.proname,CASE WHEN a.grantee=0 THEN 'PUBLIC' ELSE pg_get_userbyid(a.grantee) END AS grantee,
        pg_get_userbyid(a.grantor) AS grantor,a.privilege_type,a.is_grantable FROM pg_proc p,
        LATERAL aclexplode(coalesce(p.proacl,acldefault('f',p.proowner))) a
        WHERE p.oid=ANY(ARRAY(SELECT to_regprocedure(signature) FROM unnest(CAST(:signatures AS text[])) signature))""",
        signatures=list(signatures))
    runtime_names = {"inbox_storage_prepare", "inbox_storage_charge", *media.RUNTIME_NAMES}
    if cutover:
        runtime_names -= set(process.UNBOUND_NAMES)
    expected = {(name, process.OWNER_ROLE) for name in pins} | {(name, runtime) for name in runtime_names}
    expected |= {(name, media.MAINTENANCE_ROLE) for name in media.MAINTENANCE_NAMES}
    _require(len(acls) == len(expected) and {(row["proname"], row["grantee"]) for row in acls} == expected
        and all(row["grantor"] == process.OWNER_ROLE and row["privilege_type"] == "EXECUTE"
            and row["is_grantable"] is False for row in acls))


def _validate_roles(connection, runtime):
    roles = _rows(connection, """SELECT rolname,rolcanlogin,rolsuper,rolcreatedb,rolcreaterole,rolinherit,rolreplication,rolbypassrls,
        EXISTS(SELECT 1 FROM pg_auth_members WHERE member=r.oid OR roleid=r.oid) AS membership,
        EXISTS(SELECT 1 FROM pg_class WHERE relowner=r.oid) AS owns_relation,
        EXISTS(SELECT 1 FROM pg_namespace WHERE nspowner=r.oid) AS owns_schema,
        EXISTS(SELECT 1 FROM pg_database WHERE datdba=r.oid) AS owns_database,
        EXISTS(SELECT 1 FROM pg_type WHERE typowner=r.oid) AS owns_type,
        EXISTS(SELECT 1 FROM pg_extension WHERE extowner=r.oid) AS owns_extension,
        EXISTS(SELECT 1 FROM pg_language WHERE lanowner=r.oid) AS owns_language,
        EXISTS(SELECT 1 FROM pg_tablespace WHERE spcowner=r.oid) AS owns_tablespace,
        EXISTS(SELECT 1 FROM pg_foreign_server WHERE srvowner=r.oid) AS owns_server,
        EXISTS(SELECT 1 FROM pg_foreign_data_wrapper WHERE fdwowner=r.oid) AS owns_wrapper,
        EXISTS(SELECT 1 FROM pg_largeobject_metadata WHERE lomowner=r.oid) AS owns_largeobject,
        has_schema_privilege(r.oid,'public','CREATE') AS schema_create
        FROM pg_roles r WHERE rolname=ANY(:roles)""", roles=[runtime, process.OWNER_ROLE, media.MAINTENANCE_ROLE])
    _require(len(roles) == 3)
    for row in roles:
        _require(not any(value for key, value in row.items() if key not in {"rolname", "rolcanlogin"})
            and (row["rolname"] == runtime or row["rolcanlogin"] is False))
    _require(connection.scalar(sa.text("SELECT count(*) FROM pg_proc WHERE proowner=CAST(:owner AS regrole)::oid"),
        {"owner": process.OWNER_ROLE}) == 43)


def _writer_sessions_absent(connection, runtime):
    _require(connection.scalar(sa.text("""SELECT EXISTS(SELECT 1 FROM pg_stat_activity a
        WHERE a.datid=(SELECT oid FROM pg_database WHERE datname=current_database()) AND a.pid<>pg_backend_pid()
        AND (a.usename=ANY(:roles) OR EXISTS(SELECT 1 FROM pg_roles r WHERE r.rolname=a.usename
            AND pg_has_role(r.oid,CAST(:runtime AS regrole)::oid,'MEMBER'))))"""),
        {"roles": [runtime, process.OWNER_ROLE, media.MAINTENANCE_ROLE, process.SUPERVISOR_ROLE], "runtime": runtime}) is False,
        "media_process_runtime_sessions_active")


def _validate_old_privileges(connection, runtime, administrator):
    protected = {*inbox.PROTECTED_TABLES, *media.TABLES}
    readable = protected | {*inbox.SOURCE_READ_TABLES, *media.PUBLIC_LOCK_TABLES}
    insertable = protected | {"inbox_resource_usage"}
    counters = {"notes", "revisions", "mentions", "markers", "labels", "saved_replies", "changes",
        "retained_content_bytes", "updated_at"}

    def table_allowed(table, privilege):
        return (privilege == "SELECT" and table in readable or privilege == "INSERT" and table in insertable
            or privilege == "UPDATE" and table in protected)

    def column_allowed(table, column, privilege):
        return table_allowed(table, privilege) or privilege == "UPDATE" and (
            table == "inbox_resource_usage" and column in counters
            or table in {*media.PUBLIC_LOCK_TABLES, "billing_subscriptions", "billing_periods"} and column == "id")

    tables = _rows(connection, """SELECT r.rolname,c.relname,p.privilege,
        has_table_privilege(r.oid,c.oid,p.privilege) AS allowed FROM pg_roles r CROSS JOIN pg_class c
        CROSS JOIN unnest(ARRAY['SELECT','INSERT','UPDATE','DELETE','TRUNCATE','REFERENCES','TRIGGER','MAINTAIN']) p(privilege)
        WHERE r.rolname=ANY(:roles) AND c.relnamespace='public'::regnamespace AND c.relkind IN('r','p')
        AND (r.rolname=:owner OR c.relname=ANY(:tables))""", roles=[process.OWNER_ROLE, runtime, media.MAINTENANCE_ROLE],
        owner=process.OWNER_ROLE, tables=list(protected))
    _require(all(row["allowed"] is (row["rolname"] == process.OWNER_ROLE and table_allowed(row["relname"], row["privilege"])) for row in tables))
    columns = _rows(connection, """SELECT r.rolname,c.relname,a.attname,p.privilege,
        has_column_privilege(r.oid,c.oid,a.attnum,p.privilege) AS allowed FROM pg_roles r CROSS JOIN pg_class c
        JOIN pg_attribute a ON a.attrelid=c.oid CROSS JOIN unnest(ARRAY['SELECT','INSERT','UPDATE','REFERENCES']) p(privilege)
        WHERE r.rolname=ANY(:roles) AND c.relnamespace='public'::regnamespace AND c.relkind IN('r','p')
        AND a.attnum>0 AND NOT a.attisdropped AND (r.rolname=:owner OR c.relname=ANY(:tables))""",
        roles=[process.OWNER_ROLE, runtime, media.MAINTENANCE_ROLE], owner=process.OWNER_ROLE, tables=list(protected))
    _require(all(row["allowed"] is (row["rolname"] == process.OWNER_ROLE and column_allowed(row["relname"], row["attname"], row["privilege"])) for row in columns))
    acls = _rows(connection, """SELECT c.relname,n.nspname,pg_get_userbyid(a.grantee) AS grantee,
        pg_get_userbyid(a.grantor) AS grantor,a.privilege_type,a.is_grantable FROM pg_class c
        JOIN pg_namespace n ON n.oid=c.relnamespace,
        LATERAL aclexplode(coalesce(c.relacl,acldefault('r',c.relowner))) a
        WHERE c.relkind IN('r','p') AND ((n.nspname='public' AND c.relname=ANY(:tables)) OR a.grantee=CAST(:owner AS regrole)::oid)""",
        tables=list(protected), owner=process.OWNER_ROLE)
    for row in acls:
        if row["nspname"] == "public" and row["relname"] in protected and row["grantee"] == row["grantor"] == administrator:
            continue
        _require(row["nspname"] == "public" and row["grantee"] == process.OWNER_ROLE and row["grantor"] == administrator
            and row["is_grantable"] is False and table_allowed(row["relname"], row["privilege_type"]))
    acls = _rows(connection, """SELECT c.relname,n.nspname,p.attname,pg_get_userbyid(a.grantee) AS grantee,
        pg_get_userbyid(a.grantor) AS grantor,a.privilege_type,a.is_grantable FROM pg_attribute p
        JOIN pg_class c ON c.oid=p.attrelid JOIN pg_namespace n ON n.oid=c.relnamespace,
        LATERAL aclexplode(p.attacl) a
        WHERE (n.nspname='public' AND c.relname=ANY(:tables)) OR a.grantee=CAST(:owner AS regrole)::oid""",
        tables=list(protected), owner=process.OWNER_ROLE)
    _require(all(row["nspname"] == "public" and row["grantee"] == process.OWNER_ROLE and row["grantor"] == administrator
        and row["is_grantable"] is False and column_allowed(row["relname"], row["attname"], row["privilege_type"]) for row in acls))
    _require(connection.scalar(sa.text("""SELECT EXISTS(SELECT 1 FROM pg_parameter_acl p,LATERAL aclexplode(p.paracl) a
        WHERE a.grantee=0 OR a.grantee=ANY(ARRAY(SELECT oid FROM pg_roles WHERE rolname=ANY(:roles))))
        OR EXISTS(SELECT 1 FROM pg_default_acl d WHERE d.defaclrole=ANY(ARRAY(SELECT oid FROM pg_roles WHERE rolname=ANY(:roles))))
        OR EXISTS(SELECT 1 FROM pg_default_acl d,LATERAL aclexplode(d.defaclacl) a
            WHERE a.grantee=ANY(ARRAY(SELECT oid FROM pg_roles WHERE rolname=ANY(:roles))))
        OR EXISTS(SELECT 1 FROM pg_namespace n,LATERAL aclexplode(n.nspacl) a WHERE a.grantee=CAST(:owner AS regrole)::oid
            AND (n.nspname<>'public' OR a.privilege_type<>'USAGE' OR a.is_grantable))
        OR EXISTS(SELECT 1 FROM pg_proc p,LATERAL aclexplode(p.proacl) a WHERE a.grantee=CAST(:owner AS regrole)::oid
            AND p.proowner<>CAST(:owner AS regrole)::oid)"""),
        {"roles": [runtime, process.OWNER_ROLE, media.MAINTENANCE_ROLE], "owner": process.OWNER_ROLE}) is False)
    _require(connection.scalar(sa.text("""SELECT
        EXISTS(SELECT 1 FROM pg_class c,LATERAL aclexplode(c.relacl) a WHERE a.grantee=CAST(:maintenance AS regrole)::oid)
        OR EXISTS(SELECT 1 FROM pg_attribute c,LATERAL aclexplode(c.attacl) a WHERE a.grantee=CAST(:maintenance AS regrole)::oid)
        OR EXISTS(SELECT 1 FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace
            WHERE CASE WHEN n.nspname NOT IN('pg_catalog','information_schema') AND n.nspname NOT LIKE 'pg_toast%'
                AND c.relkind IN('r','p','v','m','f') THEN
                has_table_privilege(:maintenance,c.oid,'SELECT,INSERT,UPDATE,DELETE,TRUNCATE,REFERENCES,TRIGGER,MAINTAIN')
                OR has_any_column_privilege(:maintenance,c.oid,'SELECT,INSERT,UPDATE,REFERENCES') ELSE false END)
        OR EXISTS(SELECT 1 FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace
            WHERE CASE WHEN n.nspname NOT IN('pg_catalog','information_schema') AND n.nspname NOT LIKE 'pg_toast%'
                AND c.relkind='S' THEN has_sequence_privilege(:maintenance,c.oid,'SELECT,UPDATE,USAGE') ELSE false END)
        OR EXISTS(SELECT 1 FROM pg_proc p JOIN pg_namespace n ON n.oid=p.pronamespace
            WHERE CASE WHEN n.nspname NOT IN('pg_catalog','information_schema') AND n.nspname NOT LIKE 'pg_toast%'
                AND p.prokind IN('f','p','a','w') AND NOT p.oid=ANY(ARRAY(
                    SELECT to_regprocedure(value) FROM unnest(CAST(:allowed AS text[])) value))
                AND (n.nspname<>'public' OR p.prorettype<>'pg_catalog.trigger'::regtype OR p.prosecdef)
                THEN has_function_privilege(:maintenance,p.oid,'EXECUTE') ELSE false END)
        OR EXISTS(SELECT 1 FROM pg_namespace n,LATERAL aclexplode(n.nspacl) a WHERE a.grantee=CAST(:maintenance AS regrole)::oid
            AND (n.nspname<>'public' OR a.privilege_type<>'USAGE' OR a.is_grantable))
        OR EXISTS(SELECT 1 FROM pg_database c,LATERAL aclexplode(c.datacl) a WHERE a.grantee=ANY(CAST(:roles AS regrole[])::oid[]))
        OR EXISTS(SELECT 1 FROM pg_type c,LATERAL aclexplode(c.typacl) a WHERE a.grantee=ANY(CAST(:roles AS regrole[])::oid[]))
        OR EXISTS(SELECT 1 FROM pg_language c,LATERAL aclexplode(c.lanacl) a WHERE a.grantee=ANY(CAST(:roles AS regrole[])::oid[]))
        OR EXISTS(SELECT 1 FROM pg_tablespace c,LATERAL aclexplode(c.spcacl) a WHERE a.grantee=ANY(CAST(:roles AS regrole[])::oid[]))
        OR EXISTS(SELECT 1 FROM pg_foreign_server c,LATERAL aclexplode(c.srvacl) a WHERE a.grantee=ANY(CAST(:roles AS regrole[])::oid[]))
        OR EXISTS(SELECT 1 FROM pg_foreign_data_wrapper c,LATERAL aclexplode(c.fdwacl) a WHERE a.grantee=ANY(CAST(:roles AS regrole[])::oid[]))
        OR EXISTS(SELECT 1 FROM pg_largeobject_metadata c,LATERAL aclexplode(c.lomacl) a WHERE a.grantee=ANY(CAST(:roles AS regrole[])::oid[]))"""),
        {"maintenance": media.MAINTENANCE_ROLE, "owner": process.OWNER_ROLE,
         "roles": [process.OWNER_ROLE, media.MAINTENANCE_ROLE], "allowed": list(media.MAINTENANCE_SIGNATURES)}) is False)


def _validate_tables_and_triggers(connection, administrator):
    tables = (*inbox.PROTECTED_TABLES, *media.TABLES)
    rows = _rows(connection, """SELECT relname,relkind::text AS kind,relpersistence::text AS persistence,
        pg_get_userbyid(relowner) AS owner,relrowsecurity,relforcerowsecurity FROM pg_class
        WHERE relnamespace='public'::regnamespace AND relname=ANY(:tables)""", tables=list(tables))
    _require(len(rows) == 16 and all(row["kind"] == "r" and row["persistence"] == "p"
        and row["owner"] == administrator and row["relrowsecurity"] and row["relforcerowsecurity"] for row in rows))
    _require(connection.scalar(sa.text("""SELECT EXISTS(SELECT 1 FROM pg_constraint WHERE conrelid=ANY(
        ARRAY(SELECT to_regclass('public.'||value) FROM unnest(CAST(:tables AS text[])) value)) AND NOT convalidated)"""),
        {"tables": list(tables)}) is False)
    expected = set()
    for statement in (*inbox.TRIGGER_SQL, *media.TRIGGER_SQL):
        match = re.match(r"CREATE (?:CONSTRAINT )?TRIGGER ([a-z0-9_]+).*? ON public\.([a-z0-9_]+) ", statement)
        _require(match is not None)
        expected.add((match[2], match[1], "DEFERRABLE INITIALLY DEFERRED" in statement))
    rows = _rows(connection, """SELECT c.relname,t.tgname,t.tgenabled::text AS enabled,t.tgdeferrable,t.tginitdeferred,
        p.proname,n.nspname FROM pg_trigger t JOIN pg_class c ON c.oid=t.tgrelid JOIN pg_proc p ON p.oid=t.tgfoid
        JOIN pg_namespace n ON n.oid=p.pronamespace WHERE NOT t.tgisinternal
        AND (t.tgname LIKE 'media_%' OR t.tgname LIKE 'inbox_storage_%') AND c.relnamespace='public'::regnamespace""")
    _require(len(rows) == len(expected) and {(row["relname"], row["tgname"], row["tgdeferrable"]) for row in rows} == expected
        and all(row["enabled"] == "O" and row["proname"] == row["tgname"] and row["nspname"] == "public"
            and row["tginitdeferred"] is row["tgdeferrable"] for row in rows))
    _require(connection.scalar(sa.text("""SELECT EXISTS(SELECT 1 FROM pg_class c
        WHERE c.relnamespace='public'::regnamespace AND c.relname=ANY(:tables)
        AND (has_table_privilege(:runtime,c.oid,'SELECT,INSERT,UPDATE,DELETE,TRUNCATE,REFERENCES,TRIGGER')
            OR has_any_column_privilege(:runtime,c.oid,'SELECT,INSERT,UPDATE,REFERENCES')))"""),
        {"tables": list(media.TABLES), "runtime": context.config.get_main_option("runtime_role", "messenger_runtime")}) is False)


def _supervisor_pristine(connection):
    op.execute(sa.text("""DO $$ BEGIN IF NOT EXISTS(SELECT 1 FROM pg_roles WHERE rolname='messenger_media_supervisor') THEN
        CREATE ROLE messenger_media_supervisor NOLOGIN NOINHERIT NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS;
        END IF; END $$"""))
    unsafe = connection.scalar(sa.text("""SELECT r.rolcanlogin OR r.rolsuper OR r.rolcreatedb OR r.rolcreaterole OR r.rolinherit
        OR r.rolreplication OR r.rolbypassrls OR EXISTS(SELECT 1 FROM pg_auth_members WHERE member=r.oid OR roleid=r.oid)
        OR EXISTS(SELECT 1 FROM pg_class WHERE relowner=r.oid) OR EXISTS(SELECT 1 FROM pg_namespace WHERE nspowner=r.oid)
        OR EXISTS(SELECT 1 FROM pg_proc WHERE proowner=r.oid) OR EXISTS(SELECT 1 FROM pg_database WHERE datdba=r.oid)
        OR EXISTS(SELECT 1 FROM pg_type WHERE typowner=r.oid) OR EXISTS(SELECT 1 FROM pg_extension WHERE extowner=r.oid)
        OR EXISTS(SELECT 1 FROM pg_language WHERE lanowner=r.oid) OR EXISTS(SELECT 1 FROM pg_tablespace WHERE spcowner=r.oid)
        OR EXISTS(SELECT 1 FROM pg_foreign_server WHERE srvowner=r.oid) OR EXISTS(SELECT 1 FROM pg_foreign_data_wrapper WHERE fdwowner=r.oid)
        OR EXISTS(SELECT 1 FROM pg_largeobject_metadata WHERE lomowner=r.oid)
        OR EXISTS(SELECT 1 FROM pg_class c,LATERAL aclexplode(c.relacl) a WHERE a.grantee=r.oid)
        OR EXISTS(SELECT 1 FROM pg_attribute c,LATERAL aclexplode(c.attacl) a WHERE a.grantee=r.oid)
        OR EXISTS(SELECT 1 FROM pg_proc c,LATERAL aclexplode(c.proacl) a WHERE a.grantee=r.oid)
        OR EXISTS(SELECT 1 FROM pg_namespace c,LATERAL aclexplode(c.nspacl) a WHERE a.grantee=r.oid)
        OR EXISTS(SELECT 1 FROM pg_default_acl WHERE defaclrole=r.oid)
        OR EXISTS(SELECT 1 FROM pg_default_acl d,LATERAL aclexplode(d.defaclacl) a WHERE a.grantee=r.oid)
        OR has_schema_privilege(r.oid,'public','CREATE') FROM pg_roles r WHERE rolname='messenger_media_supervisor'"""))
    _require(unsafe is False, "media_process_supervisor_unsafe")
    _require(connection.scalar(sa.text("""SELECT EXISTS(SELECT 1 FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace
        WHERE c.relkind IN('r','p','v','m','f') AND n.nspname !~ '^pg_' AND n.nspname<>'information_schema'
        AND (has_table_privilege(:role,c.oid,'SELECT,INSERT,UPDATE,DELETE,TRUNCATE,REFERENCES,TRIGGER,MAINTAIN')
            OR has_any_column_privilege(:role,c.oid,'SELECT,INSERT,UPDATE,REFERENCES')))
        OR EXISTS(SELECT 1 FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace
            WHERE CASE WHEN c.relkind='S' AND n.nspname !~ '^pg_' AND n.nspname<>'information_schema'
                THEN has_sequence_privilege(:role,c.oid,'SELECT,UPDATE,USAGE') ELSE false END)
        OR EXISTS(SELECT 1 FROM pg_proc p JOIN pg_namespace n ON n.oid=p.pronamespace WHERE n.nspname !~ '^pg_'
            AND n.nspname<>'information_schema' AND (n.nspname<>'public' OR p.prorettype<>'pg_catalog.trigger'::regtype OR p.prosecdef)
            AND has_function_privilege(:role,p.oid,'EXECUTE'))
        OR EXISTS(SELECT 1 FROM pg_parameter_acl p,LATERAL aclexplode(p.paracl) a WHERE a.grantee=0 OR a.grantee=CAST(:role AS regrole)::oid)"""),
        {"role": process.SUPERVISOR_ROLE}) is False, "media_process_supervisor_unsafe")


def _new_postcondition(connection, runtime, administrator):
    for table in process.TABLES:
        _require(connection.scalar(sa.text("""SELECT relkind='r' AND relpersistence='p' AND relrowsecurity AND relforcerowsecurity
            AND pg_get_userbyid(relowner)=:administrator FROM pg_class WHERE oid=to_regclass(:table)"""),
            {"table": "public."+table, "administrator": administrator}) is True)
        _require(connection.scalar(sa.text("""SELECT EXISTS(SELECT 1 FROM pg_class c,
            LATERAL aclexplode(coalesce(c.relacl,acldefault('r',c.relowner))) a WHERE c.oid=to_regclass(:table)
            AND a.grantee<>c.relowner AND (a.grantee<>CAST(:owner AS regrole)::oid
                OR a.privilege_type NOT IN('SELECT','INSERT','UPDATE','DELETE') OR a.is_grantable))
            OR EXISTS(SELECT 1 FROM pg_attribute c,LATERAL aclexplode(c.attacl) a WHERE c.attrelid=to_regclass(:table))"""),
            {"table": "public."+table, "owner": process.OWNER_ROLE}) is False, "media_process_table_acl_unsafe")
    for signature in process.FUNCTION_SIGNATURES:
        role = runtime if signature in process.RUNTIME_SIGNATURES else (
            process.SUPERVISOR_ROLE if signature in process.SUPERVISOR_SIGNATURES else None)
        rows = _rows(connection, """SELECT CASE WHEN a.grantee=0 THEN 'PUBLIC' ELSE pg_get_userbyid(a.grantee) END AS grantee,
            pg_get_userbyid(a.grantor) AS grantor,a.privilege_type,a.is_grantable FROM pg_proc p,
            LATERAL aclexplode(coalesce(p.proacl,acldefault('f',p.proowner))) a WHERE p.oid=to_regprocedure(:signature)""",
            signature=signature)
        _require(len(rows) == (2 if role else 1) and {row["grantee"] for row in rows} == {process.OWNER_ROLE, *([role] if role else [])}
            and all(row["grantor"] == process.OWNER_ROLE and row["privilege_type"] == "EXECUTE"
                and row["is_grantable"] is False for row in rows), "media_process_function_acl_unsafe")
    for role in (runtime, process.SUPERVISOR_ROLE, media.MAINTENANCE_ROLE):
        for table in process.TABLES:
            _require(connection.scalar(sa.text("""SELECT has_table_privilege(:role,:table,'SELECT,INSERT,UPDATE,DELETE,TRUNCATE,REFERENCES,TRIGGER')
                OR has_any_column_privilege(:role,:table,'SELECT,INSERT,UPDATE,REFERENCES')"""),
                {"role": role, "table": "public."+table}) is False, "media_process_caller_table_unsafe")


def upgrade():
    runtime = context.config.get_main_option("runtime_role", "messenger_runtime")
    _require(bool(re.fullmatch(r"[a-z_][a-z0-9_]*", runtime))
        and runtime not in {process.OWNER_ROLE, process.SUPERVISOR_ROLE, media.MAINTENANCE_ROLE}, "media_process_runtime_role_unsafe")
    connection = op.get_bind()
    op.execute(sa.text("SET LOCAL statement_timeout='15s'"))
    op.execute(sa.text("SET LOCAL lock_timeout='5s'"))
    op.execute(sa.text("SET LOCAL search_path=pg_catalog,public"))
    _require(connection.scalar(sa.text("SELECT current_setting('transaction_isolation')")) == "read committed", "media_process_isolation")
    _require(connection.execute(sa.text("SELECT version_num FROM public.alembic_version")).scalars().all() == ["0029"],
        "media_process_previous_revision_unsafe")
    administrator = connection.scalar(sa.text("SELECT current_user"))
    _validate_roles(connection, runtime)
    _writer_sessions_absent(connection, runtime)
    op.execute(sa.text("LOCK TABLE public.messenger_accounts IN ACCESS EXCLUSIVE MODE"))
    locked = (*media.TABLES, *inbox.PROTECTED_TABLES, "conversations", "memberships", "user_sessions")
    op.execute(sa.text("LOCK TABLE " + ",".join("public."+table for table in locked) + " IN ACCESS EXCLUSIVE MODE"))
    _writer_sessions_absent(connection, runtime)
    _validate_functions(connection, runtime, cutover=False)
    _validate_literal_catalog(connection)
    _validate_old_privileges(connection, runtime, administrator)
    _validate_tables_and_triggers(connection, administrator)
    _require(connection.scalar(sa.text("SELECT EXISTS(SELECT 1 FROM public.media_receive_controls WHERE state='held')")) is False,
        "media_process_legacy_held")
    _require(connection.scalar(sa.text("SELECT EXISTS(SELECT 1 FROM pg_class WHERE relnamespace='public'::regnamespace AND relname=ANY(:tables))"),
        {"tables": list(process.TABLES)}) is False, "media_process_sidecar_exists")
    _supervisor_pristine(connection)
    for statement in process.SCHEMA_SQL:
        op.execute(sa.text(statement))
    for table in process.TABLES:
        op.execute(sa.text(f'ALTER TABLE public.{table} ENABLE ROW LEVEL SECURITY'))
        op.execute(sa.text(f'ALTER TABLE public.{table} FORCE ROW LEVEL SECURITY'))
        op.execute(sa.text(f'REVOKE ALL ON public.{table} FROM PUBLIC,"{runtime}","{process.SUPERVISOR_ROLE}","{media.MAINTENANCE_ROLE}","{process.OWNER_ROLE}"'))
        op.execute(sa.text(f'GRANT SELECT,INSERT,UPDATE,DELETE ON public.{table} TO "{process.OWNER_ROLE}"'))
        op.execute(sa.text(f'CREATE POLICY media_process_owner ON public.{table} TO "{process.OWNER_ROLE}" USING(true) WITH CHECK(true)'))
    for statement in process.FUNCTION_SQL:
        op.execute(sa.text(statement))
    for signature in process.FUNCTION_SIGNATURES:
        op.execute(sa.text(f'REVOKE ALL ON FUNCTION {signature} FROM PUBLIC,"{runtime}","{process.SUPERVISOR_ROLE}","{media.MAINTENANCE_ROLE}"'))
        op.execute(sa.text(f'ALTER FUNCTION {signature} OWNER TO "{process.OWNER_ROLE}"'))
    for signature in process.RUNTIME_SIGNATURES:
        op.execute(sa.text(f'GRANT EXECUTE ON FUNCTION {signature} TO "{runtime}"'))
    for signature in process.SUPERVISOR_SIGNATURES:
        op.execute(sa.text(f'GRANT EXECUTE ON FUNCTION {signature} TO "{process.SUPERVISOR_ROLE}"'))
    op.execute(sa.text(f'GRANT USAGE ON SCHEMA public TO "{process.SUPERVISOR_ROLE}"'))
    for signature in media.RUNTIME_SIGNATURES:
        if signature.split("(", 1)[0].split(".")[-1] in process.UNBOUND_NAMES:
            op.execute(sa.text(f'REVOKE EXECUTE ON FUNCTION {signature} FROM "{runtime}"'))
    for statement in process.TRIGGER_SQL:
        op.execute(sa.text(statement))
    op.execute(sa.text("SET CONSTRAINTS ALL IMMEDIATE"))
    _validate_functions(connection, runtime, cutover=True)
    _new_postcondition(connection, runtime, administrator)
    _require(connection.scalar(sa.text("""SELECT NOT active AND domain_id IS NULL FROM public.media_process_domain WHERE singleton""")) is True)
    _require(connection.scalar(sa.text("SELECT EXISTS(SELECT 1 FROM public.media_process_owners) OR EXISTS(SELECT 1 FROM public.media_receive_ownership)")) is False)
    _writer_sessions_absent(connection, runtime)


def downgrade():
    raise RuntimeError("Destructive downgrade disabled; restore a separately verified encrypted backup")
