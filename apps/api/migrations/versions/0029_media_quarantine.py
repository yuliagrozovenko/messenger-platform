"""Bounded sealed encrypted-BYTEA quarantine, without scanner or download.

The old0028 owner already owns twelve capabilities. Validate its frozen
boundary before extending it; never bootstrap it as an unused role again.
"""
import hashlib
import json
import re

from alembic import context, op
import sqlalchemy as sa

from messenger_platform_api import media_storage_0029_sql as authority

revision = "0029"
down_revision = "0028"
branch_labels = None
depends_on = None

OLD_TABLES = ("media_resource_usage", "inbox_storage_births", "inbox_storage_receipt_charges", "storage_cleanup_transitions")
OLD_SOURCES = ("inbox_notes", "inbox_note_revisions", "inbox_note_mentions", "inbox_read_markers",
    "inbox_mention_receipts", "inbox_labels", "inbox_saved_replies", "inbox_saved_reply_revisions", "inbox_changes")
OLD_READ = (*OLD_SOURCES, "inbox_resource_usage", "billing_subscriptions", "billing_periods")
OLD_RPC = ("inbox_storage_prepare", "inbox_storage_charge")
OLD_COUNTERS = ("notes", "revisions", "mentions", "markers", "labels", "saved_replies", "changes")
OLD_CODECS = ("storage_json_quote_v1", "storage_json_walk_v1", "storage_canonical_json_v1", "inbox_change_metadata_v1")


def _rows(connection, statement, **parameters):
    return [dict(row) for row in connection.execute(sa.text(statement), parameters).mappings()]


def _require(condition, code="Unsafe0028 storage boundary"):
    if not condition:
        raise RuntimeError(code)


def _hash(value):
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def _validate_previous(connection, runtime):
    """Literal migration-local0028 catalogue, never the mutable live checker."""
    owner = authority.OWNER_ROLE
    administrator = connection.scalar(sa.text("SELECT current_user"))
    tables = _rows(connection, """SELECT c.relname,r.rolname AS owner,c.relrowsecurity,c.relforcerowsecurity
        FROM pg_class c JOIN pg_roles r ON r.oid=c.relowner WHERE c.relnamespace='public'::regnamespace
        AND c.relname=ANY(:tables) ORDER BY c.relname""", tables=list(OLD_TABLES))
    _require(len(tables) == 4 and all(row["owner"] == administrator and row["relrowsecurity"] and row["relforcerowsecurity"] for row in tables))
    roles = _rows(connection, """SELECT rolname,rolcanlogin,rolsuper,rolcreatedb,rolcreaterole,rolinherit,rolreplication,rolbypassrls,
        EXISTS(SELECT 1 FROM pg_auth_members WHERE member=r.oid OR roleid=r.oid) AS membership,
        EXISTS(SELECT 1 FROM pg_class WHERE relowner=r.oid) AS owns_relation,
        EXISTS(SELECT 1 FROM pg_namespace WHERE nspowner=r.oid) AS owns_schema,
        EXISTS(SELECT 1 FROM pg_database WHERE datdba=r.oid) AS owns_database,
        EXISTS(SELECT 1 FROM pg_default_acl WHERE defaclrole=r.oid) AS owns_defaults,
        EXISTS(SELECT 1 FROM pg_default_acl d,LATERAL aclexplode(d.defaclacl) a WHERE a.grantee=r.oid) AS receives_defaults,
        has_schema_privilege(r.oid,'public','CREATE') AS schema_create FROM pg_roles r WHERE rolname=:owner""", owner=owner)
    _require(len(roles) == 1 and not any(value for key, value in roles[0].items() if key != "rolname"))
    functions = _rows(connection, """SELECT p.proname,p.prosrc,p.prosecdef,p.provolatile::text AS volatility,
        p.proparallel::text AS parallel,p.proconfig,pg_get_functiondef(p.oid) AS definition,
        pg_get_function_identity_arguments(p.oid) AS identity_arguments,pg_get_function_result(p.oid) AS result_definition,
        n.nspname,l.lanname,rn.nspname||'.'||rt.typname AS return_type_identity,
        ARRAY(SELECT tn.nspname||'.'||t.typname FROM unnest(p.proargtypes::oid[]) WITH ORDINALITY argument(type_id,position)
            JOIN pg_type t ON t.oid=argument.type_id JOIN pg_namespace tn ON tn.oid=t.typnamespace ORDER BY argument.position) AS argument_types,
        ARRAY(SELECT tn.nspname||'.'||t.typname FROM unnest(coalesce(p.proallargtypes,p.proargtypes::oid[])) WITH ORDINALITY argument(type_id,position)
            JOIN pg_type t ON t.oid=argument.type_id JOIN pg_namespace tn ON tn.oid=t.typnamespace ORDER BY argument.position) AS all_argument_types
        FROM pg_proc p JOIN pg_roles r ON r.oid=p.proowner JOIN pg_type rt ON rt.oid=p.prorettype JOIN pg_namespace rn ON rn.oid=rt.typnamespace
        JOIN pg_namespace n ON n.oid=p.pronamespace JOIN pg_language l ON l.oid=p.prolang WHERE r.rolname=:owner ORDER BY p.proname""", owner=owner)
    _require(len(functions) == 12 and {row["proname"] for row in functions} == set(FUNCTION_BODY_HASHES))
    for row in functions:
        name = row["proname"]
        _require(row["nspname"] == "public" and row["lanname"] == "plpgsql" and row["proconfig"] == ["search_path=pg_catalog"])
        _require(_hash(row["prosrc"]) == FUNCTION_BODY_HASHES[name] and _hash(row["definition"]) == FUNCTION_DEFINITIONS[name])
        _require((row["identity_arguments"], row["result_definition"]) == FUNCTION_INTERFACES[name])
        _require(row["prosecdef"] is (name not in (*OLD_CODECS, "inbox_storage_protected_guard")))
        _require(row["volatility"] == ("i" if name in OLD_CODECS else "v") and row["parallel"] == ("s" if name in OLD_CODECS else "u"))
        arguments = {"storage_json_quote_v1": ["pg_catalog.text", "pg_catalog.int4"],
            "storage_json_walk_v1": ["pg_catalog.jsonb", "pg_catalog.int4", "pg_catalog.int4", "pg_catalog.int4"],
            "storage_canonical_json_v1": ["pg_catalog.jsonb"], "inbox_change_metadata_v1": ["public.inbox_changes"],
            "inbox_storage_prepare": ["pg_catalog.uuid"],
            "inbox_storage_charge": ["pg_catalog.uuid"] + ["pg_catalog.int8"] * 8 + ["pg_catalog.uuid"]}.get(name, [])
        expected_return = ("public.inbox_resource_usage" if name in OLD_RPC else "pg_catalog.trigger" if name not in OLD_CODECS
            else "pg_catalog.record" if name == "storage_json_walk_v1" else "pg_catalog.bytea" if name == "inbox_change_metadata_v1" else "pg_catalog.text")
        _require(row["argument_types"] == arguments and row["return_type_identity"] == expected_return
            and row["all_argument_types"] == arguments + (["pg_catalog.text", "pg_catalog.int4", "pg_catalog.int4"] if name == "storage_json_walk_v1" else []))
    acls = _rows(connection, """SELECT p.proname,CASE WHEN a.grantee=0 THEN 'PUBLIC' ELSE grantee.rolname END AS grantee,
        grantor.rolname AS grantor,a.privilege_type,a.is_grantable FROM pg_proc p JOIN pg_roles r ON r.oid=p.proowner
        CROSS JOIN LATERAL aclexplode(coalesce(p.proacl,acldefault('f',p.proowner))) a
        LEFT JOIN pg_roles grantee ON grantee.oid=a.grantee JOIN pg_roles grantor ON grantor.oid=a.grantor WHERE r.rolname=:owner""", owner=owner)
    _require(len(acls) == 14 and {(row["proname"], row["grantee"]) for row in acls}
        == {(name, owner) for name in FUNCTION_BODY_HASHES} | {(name, runtime) for name in OLD_RPC})
    _require(all(row["grantor"] == owner and row["privilege_type"] == "EXECUTE" and not row["is_grantable"] for row in acls))
    policies = _rows(connection, """SELECT schemaname,tablename,policyname,permissive,roles,cmd,qual,with_check
        FROM pg_policies WHERE :owner=ANY(roles::text[]) OR (schemaname='public' AND tablename=ANY(:tables))
        ORDER BY schemaname,tablename,policyname""", owner=owner, tables=list(OLD_TABLES))
    _require(len(policies) == 16 and {row["tablename"] for row in policies} == {*OLD_TABLES, *OLD_READ})
    _require(all(row["schemaname"] == "public" and row["policyname"] == "inbox_storage_owner" and row["roles"] == [owner]
        and row["permissive"] == "PERMISSIVE" and row["cmd"] == "ALL" and row["qual"] == row["with_check"] == "true" for row in policies))
    triggers = _rows(connection, """SELECT c.relname,t.tgname,t.tgenabled::text AS enabled,t.tgdeferrable,t.tginitdeferred,
        pg_get_triggerdef(t.oid) AS definition,n.nspname,p.proname FROM pg_trigger t JOIN pg_class c ON c.oid=t.tgrelid
        JOIN pg_proc p ON p.oid=t.tgfoid JOIN pg_namespace n ON n.oid=p.pronamespace WHERE NOT t.tgisinternal
        AND c.relnamespace='public'::regnamespace AND (t.tgname LIKE 'inbox_storage_%' OR c.relname=ANY(:tables))""", tables=list(OLD_TABLES))
    _require(len(triggers) == 29 and {row["relname"] + ":" + row["tgname"] for row in triggers} == set(TRIGGERS))
    for row in triggers:
        deferred = row["tgname"] not in {"inbox_storage_protected_guard", "inbox_storage_source_delta"}
        _require(row["enabled"] == "O" and row["nspname"] == "public" and row["proname"] == row["tgname"]
            and row["tgdeferrable"] is deferred and row["tginitdeferred"] is deferred
            and _hash(row["definition"]) == TRIGGERS[row["relname"] + ":" + row["tgname"]])
    constraints = _rows(connection, """SELECT c.relname,k.conname,k.contype::text AS kind,k.condeferrable,k.condeferred,k.convalidated,
        pg_get_constraintdef(k.oid) AS definition,rn.nspname AS referenced_schema FROM pg_constraint k JOIN pg_class c ON c.oid=k.conrelid
        LEFT JOIN pg_class ref ON ref.oid=k.confrelid LEFT JOIN pg_namespace rn ON rn.oid=ref.relnamespace
        WHERE c.relnamespace='public'::regnamespace AND c.relname=ANY(:tables) AND k.contype<>'t'""", tables=list(OLD_TABLES))
    _require(len(constraints) == len(CONSTRAINTS) and {row["relname"] + ":" + row["conname"] for row in constraints} == set(CONSTRAINTS))
    for row in constraints:
        definition = canonical_check_definition(row["definition"]) if row["kind"] == "c" else row["definition"]
        payload = [row["kind"], row["condeferrable"], row["condeferred"], row["convalidated"], definition]
        _require(_hash(json.dumps(payload, ensure_ascii=False, separators=(",", ":"))) == CONSTRAINTS[row["relname"] + ":" + row["conname"]])
        _require(row["kind"] != "f" or row["referenced_schema"] == "public")
    indexes = _rows(connection, """SELECT tablename,indexname,indexdef FROM pg_indexes WHERE schemaname='public'
        AND (tablename=ANY(:tables) OR indexname LIKE 'uq_inbox_storage_%')""", tables=list(OLD_TABLES))
    _require(len(indexes) == 8 and {row["tablename"] + ":" + row["indexname"] for row in indexes} == set(INDEXES))
    _require(all(_hash(row["indexdef"]) == INDEXES[row["tablename"] + ":" + row["indexname"]] for row in indexes))
    columns = _rows(connection, """SELECT c.relname,a.attname,a.attnum,a.attnotnull,format_type(a.atttypid,a.atttypmod) AS datatype,
        a.attgenerated::text AS generated,pg_get_expr(d.adbin,d.adrelid) AS default_expression FROM pg_class c JOIN pg_attribute a ON a.attrelid=c.oid
        LEFT JOIN pg_attrdef d ON d.adrelid=c.oid AND d.adnum=a.attnum WHERE c.relnamespace='public'::regnamespace
        AND c.relname=ANY(:tables) AND a.attnum>0 AND NOT a.attisdropped ORDER BY c.relname,a.attnum""", tables=list(OLD_TABLES))
    _require(len(columns) == 49)
    for table, pin in COLUMNS.items():
        _require(_hash(json.dumps([row for row in columns if row["relname"] == table], sort_keys=True, ensure_ascii=False, separators=(",", ":"))) == pin)
    permissions = _rows(connection, """SELECT c.relname,p.privilege,has_table_privilege(:owner,c.oid,p.privilege) AS allowed
        FROM pg_class c CROSS JOIN unnest(ARRAY['SELECT','INSERT','UPDATE','DELETE','TRUNCATE','REFERENCES','TRIGGER']) p(privilege)
        WHERE c.relnamespace='public'::regnamespace AND c.relkind IN('r','p')""", owner=owner)
    for row in permissions:
        allowed = (row["privilege"] == "SELECT" and row["relname"] in (*OLD_TABLES, *OLD_READ)
            or row["privilege"] == "INSERT" and row["relname"] in (*OLD_TABLES, "inbox_resource_usage")
            or row["privilege"] == "UPDATE" and row["relname"] in OLD_TABLES)
        _require(row["allowed"] is allowed)
    columns_acl = _rows(connection, """SELECT c.relname,a.attname,p.privilege,has_column_privilege(:owner,c.oid,a.attnum,p.privilege) AS allowed
        FROM pg_class c JOIN pg_attribute a ON a.attrelid=c.oid CROSS JOIN unnest(ARRAY['SELECT','INSERT','UPDATE','REFERENCES']) p(privilege)
        WHERE c.relnamespace='public'::regnamespace AND c.relkind IN('r','p') AND a.attnum>0 AND NOT a.attisdropped""", owner=owner)
    for row in columns_acl:
        allowed = (row["privilege"] == "SELECT" and row["relname"] in (*OLD_TABLES, *OLD_READ)
            or row["privilege"] == "INSERT" and row["relname"] in (*OLD_TABLES, "inbox_resource_usage")
            or row["privilege"] == "UPDATE" and (row["relname"] in OLD_TABLES
                or row["relname"] == "inbox_resource_usage" and row["attname"] in (*OLD_COUNTERS, "retained_content_bytes", "updated_at")
                or row["relname"] in ("billing_subscriptions", "billing_periods") and row["attname"] == "id"))
        _require(row["allowed"] is allowed)
    _require(not connection.scalar(sa.text("""SELECT EXISTS(SELECT 1 FROM pg_auth_members WHERE member=CAST(:runtime AS regrole)::oid)
        OR has_table_privilege(:runtime,'public.inbox_resource_usage','INSERT,UPDATE,DELETE,TRUNCATE,REFERENCES,TRIGGER')
        OR has_any_column_privilege(:runtime,'public.inbox_resource_usage','INSERT,UPDATE,REFERENCES')"""), {"runtime": runtime}))
    for table in OLD_TABLES:
        _require(not connection.scalar(sa.text("SELECT has_table_privilege(:runtime,:table,'SELECT,INSERT,UPDATE,DELETE,TRUNCATE,REFERENCES,TRIGGER') OR has_any_column_privilege(:runtime,:table,'SELECT,INSERT,UPDATE,REFERENCES')"), {"runtime": runtime, "table": "public." + table}))
    foreign_grants = connection.scalar(sa.text("""SELECT EXISTS(SELECT 1 FROM pg_class c,LATERAL aclexplode(c.relacl) a
        WHERE c.relnamespace<>'public'::regnamespace AND a.grantee=CAST(:owner AS regrole)::oid)
        OR EXISTS(SELECT 1 FROM pg_attribute c JOIN pg_class r ON r.oid=c.attrelid,LATERAL aclexplode(c.attacl) a
            WHERE r.relnamespace<>'public'::regnamespace AND a.grantee=CAST(:owner AS regrole)::oid)
        OR EXISTS(SELECT 1 FROM pg_proc c,LATERAL aclexplode(c.proacl) a
            WHERE c.pronamespace<>'public'::regnamespace AND a.grantee=CAST(:owner AS regrole)::oid)
        OR EXISTS(SELECT 1 FROM pg_namespace n,LATERAL aclexplode(n.nspacl) a WHERE a.grantee=CAST(:owner AS regrole)::oid
            AND (n.nspname<>'public' OR a.privilege_type<>'USAGE' OR a.is_grantable))"""), {"owner": owner})
    _require(not foreign_grants)
    table_acls = _rows(connection, """SELECT c.relname,a.privilege_type,a.is_grantable,
        grantee.rolname AS grantee,grantor.rolname AS grantor FROM pg_class c
        CROSS JOIN LATERAL aclexplode(coalesce(c.relacl,acldefault('r',c.relowner))) a
        LEFT JOIN pg_roles grantee ON grantee.oid=a.grantee JOIN pg_roles grantor ON grantor.oid=a.grantor
        WHERE c.relnamespace='public'::regnamespace AND c.relkind IN('r','p')
        AND (c.relname=ANY(:tables) OR a.grantee=CAST(:owner AS regrole)::oid)""", tables=list(OLD_TABLES), owner=owner)
    for row in table_acls:
        if row["relname"] in OLD_TABLES and row["grantee"] == administrator:
            continue
        _require(row["grantee"] == owner and row["grantor"] == administrator and not row["is_grantable"])
        _require(row["privilege_type"] == "SELECT" and row["relname"] in (*OLD_TABLES, *OLD_READ)
            or row["privilege_type"] == "INSERT" and row["relname"] in (*OLD_TABLES, "inbox_resource_usage")
            or row["privilege_type"] == "UPDATE" and row["relname"] in OLD_TABLES)
    raw_columns = _rows(connection, """SELECT c.relname,p.attname,a.privilege_type,a.is_grantable,
        grantee.rolname AS grantee,grantor.rolname AS grantor FROM pg_attribute p JOIN pg_class c ON c.oid=p.attrelid
        CROSS JOIN LATERAL aclexplode(p.attacl) a LEFT JOIN pg_roles grantee ON grantee.oid=a.grantee JOIN pg_roles grantor ON grantor.oid=a.grantor
        WHERE c.relnamespace='public'::regnamespace AND (c.relname=ANY(:tables) OR a.grantee=CAST(:owner AS regrole)::oid)""", tables=list(OLD_TABLES), owner=owner)
    for row in raw_columns:
        if row["relname"] in OLD_TABLES and row["grantee"] == administrator:
            continue
        _require(row["grantee"] == owner and row["grantor"] == administrator and not row["is_grantable"] and row["privilege_type"] == "UPDATE")
        _require(row["relname"] == "inbox_resource_usage" and row["attname"] in (*OLD_COUNTERS, "retained_content_bytes", "updated_at")
            or row["relname"] in ("billing_subscriptions", "billing_periods") and row["attname"] == "id")


def _maintenance_pristine(connection):
    op.execute(sa.text("""DO $$ BEGIN IF NOT EXISTS(SELECT 1 FROM pg_roles WHERE rolname='messenger_media_maintenance') THEN
        CREATE ROLE messenger_media_maintenance NOLOGIN NOINHERIT NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS;
        END IF; END $$"""))
    unsafe = connection.scalar(sa.text("""SELECT r.rolcanlogin OR r.rolsuper OR r.rolcreatedb OR r.rolcreaterole OR r.rolinherit OR r.rolreplication OR r.rolbypassrls
        OR EXISTS(SELECT 1 FROM pg_auth_members WHERE member=r.oid OR roleid=r.oid)
        OR EXISTS(SELECT 1 FROM pg_class WHERE relowner=r.oid) OR EXISTS(SELECT 1 FROM pg_namespace WHERE nspowner=r.oid)
        OR EXISTS(SELECT 1 FROM pg_database WHERE datdba=r.oid) OR EXISTS(SELECT 1 FROM pg_proc WHERE proowner=r.oid)
        OR EXISTS(SELECT 1 FROM pg_class c,LATERAL aclexplode(c.relacl) a WHERE a.grantee=r.oid)
        OR EXISTS(SELECT 1 FROM pg_attribute c,LATERAL aclexplode(c.attacl) a WHERE a.grantee=r.oid)
        OR EXISTS(SELECT 1 FROM pg_proc c,LATERAL aclexplode(c.proacl) a WHERE a.grantee=r.oid)
        OR EXISTS(SELECT 1 FROM pg_namespace c,LATERAL aclexplode(c.nspacl) a WHERE a.grantee=r.oid)
        OR EXISTS(SELECT 1 FROM pg_default_acl WHERE defaclrole=r.oid)
        OR EXISTS(SELECT 1 FROM pg_default_acl d,LATERAL aclexplode(d.defaclacl) a WHERE a.grantee=r.oid)
        OR has_schema_privilege(r.oid,'public','CREATE') FROM pg_roles r WHERE rolname='messenger_media_maintenance'"""))
    _require(unsafe is False, "Unsafe media maintenance principal")


def upgrade():
    runtime = context.config.get_main_option("runtime_role", "messenger_runtime")
    _require(bool(re.fullmatch(r"[a-z_][a-z0-9_]*", runtime)) and runtime not in {authority.OWNER_ROLE, authority.MAINTENANCE_ROLE}, "Unsafe runtime role")
    connection = op.get_bind()
    op.execute(sa.text("SET LOCAL search_path=public,pg_catalog"))
    op.execute(sa.text("LOCK TABLE public.messenger_accounts IN ACCESS EXCLUSIVE MODE"))
    locked = (*OLD_SOURCES, *OLD_TABLES, "inbox_resource_usage", "billing_subscriptions", "billing_periods", "conversations", "memberships")
    op.execute(sa.text("LOCK TABLE " + ",".join("public." + table for table in locked) + " IN ACCESS EXCLUSIVE MODE"))
    _validate_previous(connection, runtime)
    _validate_parameter_privileges(connection, runtime)
    _validate_permanent_tables(connection, OLD_TABLES)
    _maintenance_pristine(connection)
    _validate_old_data(connection)
    _validate_revision_privileges(connection, runtime, granted=False)
    # Runtime checks the exact head without table SELECT or revision mutation.
    op.execute(sa.text(f'GRANT SELECT(version_num) ON public.alembic_version TO "{runtime}"'))
    _validate_revision_privileges(connection, runtime, granted=True)
    for statement in authority.SCHEMA_SQL:
        op.execute(sa.text(statement))
    op.execute(sa.text("ALTER TABLE public.media_resource_usage DROP CONSTRAINT ck_media_resource_bounds"))
    op.execute(sa.text("ALTER TABLE public.media_resource_usage ADD CONSTRAINT ck_media_resource_bounds CHECK(" + authority.MEDIA_USAGE_CHECK + ")"))
    for statement in authority.FUNCTION_SQL:
        op.execute(sa.text(statement))
    for signature in authority.FUNCTION_SIGNATURES:
        op.execute(sa.text(f'REVOKE ALL ON FUNCTION {signature} FROM PUBLIC,"{runtime}","{authority.MAINTENANCE_ROLE}"'))
        op.execute(sa.text(f'ALTER FUNCTION {signature} OWNER TO "{authority.OWNER_ROLE}"'))
        _require(not connection.scalar(sa.text("""SELECT EXISTS(SELECT 1 FROM pg_proc p,
            LATERAL aclexplode(coalesce(p.proacl,acldefault('f',p.proowner))) a
            WHERE p.oid=to_regprocedure(:signature) AND (a.grantee<>p.proowner OR a.is_grantable))"""), {"signature": signature}), "Unsafe new media function defaults")
    for table in authority.TABLES:
        op.execute(sa.text(f'ALTER TABLE public.{table} ENABLE ROW LEVEL SECURITY'))
        op.execute(sa.text(f'ALTER TABLE public.{table} FORCE ROW LEVEL SECURITY'))
        op.execute(sa.text(f'REVOKE ALL ON public.{table} FROM PUBLIC,"{runtime}","{authority.MAINTENANCE_ROLE}","{authority.OWNER_ROLE}"'))
        op.execute(sa.text(f'GRANT SELECT,INSERT,UPDATE ON public.{table} TO "{authority.OWNER_ROLE}"'))
        op.execute(sa.text(f'CREATE POLICY media_storage_owner ON public.{table} TO "{authority.OWNER_ROLE}" USING(true) WITH CHECK(true)'))
        _require(not connection.scalar(sa.text("""SELECT EXISTS(SELECT 1 FROM pg_class p,
            LATERAL aclexplode(coalesce(p.relacl,acldefault('r',p.relowner))) a WHERE p.oid=to_regclass(:table)
            AND a.grantee<>p.relowner AND (a.grantee<>CAST(:owner AS regrole)::oid OR a.privilege_type NOT IN('SELECT','INSERT','UPDATE') OR a.is_grantable))
            OR EXISTS(SELECT 1 FROM pg_attribute p,LATERAL aclexplode(p.attacl) a WHERE p.attrelid=to_regclass(:table))"""),
            {"table": "public." + table, "owner": authority.OWNER_ROLE}), "Unsafe new media table defaults")
    for table in authority.PUBLIC_LOCK_TABLES:
        op.execute(sa.text(f'GRANT SELECT,UPDATE(id) ON public.{table} TO "{authority.OWNER_ROLE}"'))
        op.execute(sa.text(f'CREATE POLICY media_storage_owner ON public.{table} TO "{authority.OWNER_ROLE}" USING(true) WITH CHECK(true)'))
    for signature in authority.RUNTIME_SIGNATURES:
        op.execute(sa.text(f'GRANT EXECUTE ON FUNCTION {signature} TO "{runtime}"'))
    for signature in authority.MAINTENANCE_SIGNATURES:
        op.execute(sa.text(f'GRANT EXECUTE ON FUNCTION {signature} TO "{authority.MAINTENANCE_ROLE}"'))
    op.execute(sa.text(f'GRANT USAGE ON SCHEMA public TO "{authority.MAINTENANCE_ROLE}"'))
    for statement in authority.TRIGGER_SQL:
        op.execute(sa.text(statement))
    _postcondition(connection, runtime)


def downgrade():
    raise RuntimeError("Destructive downgrade disabled; restore a separately verified encrypted backup")


def _validate_revision_privileges(connection, runtime, *, granted):
    """Explicit revision-column delta, independent of the frozen0028 preflight."""
    administrator = connection.scalar(sa.text("SELECT current_user"))
    table = _rows(connection, """SELECT pg_get_userbyid(c.relowner) AS owner,c.relkind::text AS kind,
        c.relpersistence::text AS persistence,c.relrowsecurity,c.relforcerowsecurity
        FROM pg_class c WHERE c.oid='public.alembic_version'::regclass""")
    _require(table == [{"owner": administrator, "kind": "r", "persistence": "p",
        "relrowsecurity": False, "relforcerowsecurity": False}], "Unsafe revision table")
    columns = _rows(connection, """SELECT attname FROM pg_attribute WHERE attrelid='public.alembic_version'::regclass
        AND attnum>0 AND NOT attisdropped ORDER BY attnum""")
    _require(columns == [{"attname": "version_num"}], "Unsafe revision columns")
    table_acls = _rows(connection, """SELECT CASE WHEN a.grantee=0 THEN 'PUBLIC' ELSE pg_get_userbyid(a.grantee) END AS grantee,
        pg_get_userbyid(a.grantor) AS grantor,a.privilege_type,a.is_grantable FROM pg_class c,
        LATERAL aclexplode(coalesce(c.relacl,acldefault('r',c.relowner))) a WHERE c.oid='public.alembic_version'::regclass""")
    privileges = {"SELECT", "INSERT", "UPDATE", "DELETE", "TRUNCATE", "REFERENCES", "TRIGGER", "MAINTAIN"}
    _require(len(table_acls) == len(privileges) and {row["privilege_type"] for row in table_acls} == privileges
        and all(row["grantee"] == row["grantor"] == administrator and row["is_grantable"] is False for row in table_acls), "Unsafe revision table ACL")
    column_acls = _rows(connection, """SELECT c.attname,CASE WHEN a.grantee=0 THEN 'PUBLIC' ELSE pg_get_userbyid(a.grantee) END AS grantee,
        pg_get_userbyid(a.grantor) AS grantor,a.privilege_type,a.is_grantable FROM pg_attribute c,
        LATERAL aclexplode(c.attacl) a WHERE c.attrelid='public.alembic_version'::regclass ORDER BY c.attnum,grantee,a.privilege_type""")
    expected = [{"attname": "version_num", "grantee": runtime, "grantor": administrator,
        "privilege_type": "SELECT", "is_grantable": False}] if granted else []
    _require(column_acls == expected, "Unsafe revision column ACL")
    effective_table = _rows(connection, """SELECT p.privilege,has_table_privilege(:runtime,'public.alembic_version',p.privilege) AS allowed
        FROM unnest(ARRAY['SELECT','INSERT','UPDATE','DELETE','TRUNCATE','REFERENCES','TRIGGER','MAINTAIN']) p(privilege)""", runtime=runtime)
    _require(len(effective_table) == 8 and all(row["allowed"] is False for row in effective_table), "Unsafe runtime revision table capability")
    effective_column = _rows(connection, """SELECT p.privilege,has_column_privilege(:runtime,'public.alembic_version','version_num',p.privilege) AS allowed
        FROM unnest(ARRAY['SELECT','INSERT','UPDATE','REFERENCES']) p(privilege)""", runtime=runtime)
    _require(len(effective_column) == 4 and all(row["allowed"] is (granted and row["privilege"] == "SELECT")
        for row in effective_column), "Unsafe runtime revision column capability")


def _validate_parameter_privileges(connection, runtime):
    """Additive0029 boundary: no SET/ALTER SYSTEM capability, including PUBLIC."""
    _require(connection.scalar(sa.text("""SELECT EXISTS(SELECT 1 FROM pg_parameter_acl p,
        LATERAL aclexplode(p.paracl) a WHERE a.grantee=0 OR a.grantee=ANY(ARRAY(
            SELECT oid FROM pg_roles WHERE rolname IN(:owner,:maintenance,:runtime))))"""),
        {"owner": authority.OWNER_ROLE, "maintenance": authority.MAINTENANCE_ROLE, "runtime": runtime}) is False,
        "Unsafe media parameter capability")


def _validate_permanent_tables(connection, tables):
    """Additive crash-durability guard; frozen0028 literal pins stay unchanged."""
    rows = _rows(connection, """SELECT relname,relkind::text AS kind,relpersistence::text AS persistence
        FROM pg_class WHERE relnamespace='public'::regnamespace AND relname=ANY(:tables)""", tables=list(tables))
    _require(len(rows) == len(tables) and {row["relname"] for row in rows} == set(tables)
        and all(row["kind"] == "r" and row["persistence"] == "p" for row in rows), "Unsafe media relation durability")


def _validate_old_data(connection):
    fragments = (
        "SELECT tenant_id,0::numeric AS bytes,count(*)::numeric AS notes,0::numeric AS revisions,0::numeric AS mentions,0::numeric AS markers,0::numeric AS labels,0::numeric AS saved_replies,0::numeric AS changes FROM public.inbox_notes GROUP BY tenant_id",
        "SELECT tenant_id,sum(CASE WHEN body IS NOT NULL THEN original_content_bytes ELSE 0 END)::numeric,0,count(*)::numeric,0,0,0,0,0 FROM public.inbox_note_revisions GROUP BY tenant_id",
        "SELECT tenant_id,sum(CASE WHEN body IS NOT NULL THEN original_content_bytes ELSE 0 END)::numeric,0,count(*)::numeric,0,0,0,0,0 FROM public.inbox_saved_reply_revisions GROUP BY tenant_id",
        "SELECT tenant_id,0,0,0,count(*)::numeric,0,0,0,0 FROM public.inbox_note_mentions GROUP BY tenant_id",
        "SELECT tenant_id,0,0,0,0,count(*)::numeric,0,0,0 FROM public.inbox_read_markers GROUP BY tenant_id",
        "SELECT tenant_id,0,0,0,0,count(*)::numeric,0,0,0 FROM public.inbox_mention_receipts GROUP BY tenant_id",
        "SELECT tenant_id,0,0,0,0,0,count(*)::numeric,0,0 FROM public.inbox_labels GROUP BY tenant_id",
        "SELECT tenant_id,0,0,0,0,0,0,count(*)::numeric,0 FROM public.inbox_saved_replies GROUP BY tenant_id",
        "SELECT tenant_id,sum(retained_metadata_bytes)::numeric,0,0,0,0,0,0,count(*)::numeric FROM public.inbox_changes GROUP BY tenant_id",
    )
    names = ("bytes", *OLD_COUNTERS)
    sums = ",".join(f"coalesce(sum({name}),0) AS {name}" for name in names)
    source_values = ",".join(f"coalesce(s.{name},0)" for name in names)
    cache_values = ",".join("i." + ("retained_content_bytes" if name == "bytes" else name) for name in names)
    measured_values = ",".join("m.inbox_measured_" + name for name in names)
    query = ("WITH s AS(SELECT tenant_id," + sums + " FROM(" + " UNION ALL ".join(fragments) + ") facts GROUP BY tenant_id) "
        "SELECT EXISTS(SELECT 1 FROM s FULL JOIN public.inbox_resource_usage i USING(tenant_id) "
        "FULL JOIN public.media_resource_usage m USING(tenant_id) WHERE i.tenant_id IS NULL OR m.tenant_id IS NULL "
        "OR ROW(" + source_values + ") IS DISTINCT FROM ROW(" + cache_values + ") OR ROW(" + cache_values + ") IS DISTINCT FROM ROW(" + measured_values + ") "
        "OR m.media_payload_reserved_bytes<>0 OR m.media_payload_retained_bytes<>0 OR m.media_metadata_reserved_bytes<>0 OR m.media_metadata_retained_bytes<>0)")
    _require(not connection.scalar(sa.text(query)), "0028 retained source/meter mismatch")
    _require(not connection.scalar(sa.text("""SELECT EXISTS(SELECT 1 FROM public.inbox_changes receipt
        WHERE receipt.retained_metadata_bytes<>octet_length(public.inbox_change_metadata_v1(receipt)))
        OR EXISTS(SELECT 1 FROM public.inbox_note_revisions WHERE body IS NOT NULL AND original_content_bytes<>octet_length(body))
        OR EXISTS(SELECT 1 FROM public.inbox_saved_reply_revisions WHERE body IS NOT NULL AND original_content_bytes<>octet_length(title)+octet_length(body))""")), "0028 canonical source mismatch")


def _postcondition(connection, runtime):
    owner, maintenance = authority.OWNER_ROLE, authority.MAINTENANCE_ROLE
    _validate_revision_privileges(connection, runtime, granted=True)
    _validate_parameter_privileges(connection, runtime)
    _validate_permanent_tables(connection, (*OLD_TABLES, *authority.TABLES))
    functions = _rows(connection, """SELECT p.proname,p.proconfig,p.prosecdef,r.rolname AS owner,
        n.nspname FROM pg_proc p JOIN pg_roles r ON r.oid=p.proowner JOIN pg_namespace n ON n.oid=p.pronamespace
        WHERE p.oid=ANY(ARRAY(SELECT to_regprocedure(signature) FROM unnest(CAST(:signatures AS text[])) signature))""", signatures=list(authority.FUNCTION_SIGNATURES))
    _require(len(functions) == len(authority.FUNCTION_SIGNATURES))
    _require(all(row["owner"] == owner and row["nspname"] == "public" and row["proconfig"] == ["search_path=pg_catalog"]
        and row["prosecdef"] is (row["proname"] != "media_protected_guard") for row in functions))
    acls = _rows(connection, """SELECT p.proname,CASE WHEN a.grantee=0 THEN 'PUBLIC' ELSE grantee.rolname END AS grantee,
        grantor.rolname AS grantor,a.privilege_type,a.is_grantable FROM pg_proc p
        CROSS JOIN LATERAL aclexplode(coalesce(p.proacl,acldefault('f',p.proowner))) a
        LEFT JOIN pg_roles grantee ON grantee.oid=a.grantee JOIN pg_roles grantor ON grantor.oid=a.grantor
        WHERE p.oid=ANY(ARRAY(SELECT to_regprocedure(signature) FROM unnest(CAST(:signatures AS text[])) signature))""", signatures=list(authority.FUNCTION_SIGNATURES))
    names = {row["proname"] for row in functions}
    expected = {(name, owner) for name in names} | {(name, runtime) for name in authority.RUNTIME_NAMES} | {(name, maintenance) for name in authority.MAINTENANCE_NAMES}
    _require(len(acls) == len(expected) and {(row["proname"], row["grantee"]) for row in acls} == expected)
    _require(all(row["grantor"] == owner and row["privilege_type"] == "EXECUTE" and not row["is_grantable"] for row in acls))
    for role in (runtime, maintenance):
        for table in authority.TABLES:
            _require(not connection.scalar(sa.text("SELECT has_table_privilege(:role,:table,'SELECT,INSERT,UPDATE,DELETE,TRUNCATE,REFERENCES,TRIGGER') OR has_any_column_privilege(:role,:table,'SELECT,INSERT,UPDATE,REFERENCES')"),
                {"role": role, "table": "public." + table}), "Unsafe media caller table capability")
    _require(connection.scalar(sa.text("SELECT count(*) FROM pg_proc WHERE proowner=CAST(:owner AS regrole)::oid"), {"owner": owner}) == 12 + len(authority.FUNCTION_SIGNATURES))
    for name, pin in FUNCTION_BODY_HASHES.items():
        _require(connection.scalar(sa.text("SELECT encode(sha256(convert_to(prosrc,'UTF8')),'hex') FROM pg_proc WHERE pronamespace='public'::regnamespace AND proname=:name"), {"name": name}) == pin)
    for table in authority.TABLES:
        _require(connection.scalar(sa.text("SELECT relrowsecurity AND relforcerowsecurity FROM pg_class WHERE oid=to_regclass(:table)"), {"table": "public." + table}) is True)
    _require(not connection.scalar(sa.text("""SELECT EXISTS(SELECT 1 FROM pg_roles r WHERE r.rolname IN(:owner,:maintenance) AND
        (r.rolcanlogin OR r.rolsuper OR r.rolcreatedb OR r.rolcreaterole OR r.rolinherit OR r.rolreplication OR r.rolbypassrls))
        OR EXISTS(SELECT 1 FROM pg_auth_members WHERE member IN(CAST(:owner AS regrole)::oid,CAST(:maintenance AS regrole)::oid,CAST(:runtime AS regrole)::oid)
            OR roleid IN(CAST(:owner AS regrole)::oid,CAST(:maintenance AS regrole)::oid))"""), {"owner": owner, "maintenance": maintenance, "runtime": runtime}))
    _require(not connection.scalar(sa.text("SELECT EXISTS(SELECT 1 FROM public.media_uploads) OR EXISTS(SELECT 1 FROM public.media_storage_allocations) OR EXISTS(SELECT 1 FROM public.media_source_usage)")), "Unexpected migration source backfill")


# Literal, independently qualified0028 catalogue snapshot; no live checker imports.
FUNCTION_BODY_HASHES = {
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

FUNCTION_DEFINITIONS = {'inbox_change_metadata_v1': '2c66dfeb8942f4c1c9c7145558be63f2c14411177598d5a60f90894cf65d84ba',
 'inbox_storage_charge': '2b1301caf42f3887758559b91df92e4565cdafd982da44015fb5271612b33a9a',
 'inbox_storage_cleanup_guard': '69250d2278e6c842c6a6795be15454c81b214fd18c6ba604e55cc67708d7b6c5',
 'inbox_storage_equal_guard': '1d703beb2eb15e772a103bcdcc386b063704b275502ee34dcdb82738c77182b5',
 'inbox_storage_parent_receipt_guard': '0d58661ae837d0ad5f3e23f372427ba9fbabe69b375547e5cde6d8520a9b79c4',
 'inbox_storage_prepare': '193aa5ac56c0b9365b8e22be1800e0ad54e448f9b071d95e3317fdaf0b46fca0',
 'inbox_storage_protected_guard': 'bc509cf3fcb53b07e04ba03e3bbd79a81518ef3a8b0a916cb8c773da0b7e2d3b',
 'inbox_storage_receipt_guard': '693ac3f8cc849ad1ef2b72738906083e4354263a447dccc895558f857d9e1ba3',
 'inbox_storage_source_delta': '67dae915a6bf6800e06e9253d36f485e18a51400bacb8146836fcb61c2cfde98',
 'storage_canonical_json_v1': '3c7ac72d13c45e876113e7bb41cf354a303395eb235e27282d7546b298b90f42',
 'storage_json_quote_v1': '3f07b656b71b8e21cd1950e85744d3562f28247fd3c53ea54ff021457b74b0a8',
 'storage_json_walk_v1': '3c70453e9c107c680d08c46a505a879653802c83d758156e609118992d57c909'}

FUNCTION_INTERFACES = {'inbox_change_metadata_v1': ('receipt inbox_changes', 'bytea'),
 'inbox_storage_charge': ('tenant_uuid uuid, bytes_delta bigint, notes_delta bigint, revisions_delta bigint, '
                          'mentions_delta bigint, markers_delta bigint, labels_delta bigint, '
                          'saved_replies_delta bigint, changes_delta bigint, receipt_uuid uuid',
                          'inbox_resource_usage'),
 'inbox_storage_cleanup_guard': ('', 'trigger'),
 'inbox_storage_equal_guard': ('', 'trigger'),
 'inbox_storage_parent_receipt_guard': ('', 'trigger'),
 'inbox_storage_prepare': ('tenant_uuid uuid', 'inbox_resource_usage'),
 'inbox_storage_protected_guard': ('', 'trigger'),
 'inbox_storage_receipt_guard': ('', 'trigger'),
 'inbox_storage_source_delta': ('', 'trigger'),
 'storage_canonical_json_v1': ('payload jsonb', 'text'),
 'storage_json_quote_v1': ('source_text text, remaining_bytes integer', 'text'),
 'storage_json_walk_v1': ('payload jsonb, depth integer, remaining_nodes integer, remaining_bytes integer',
                          'TABLE(encoded text, node_count integer, encoded_bytes integer)')}

CONSTRAINTS = {'inbox_storage_births:ck_inbox_storage_birth_scope': '936406cae849e25a53977263c9948ae8966cd340140c12509352b70ec675a887',
 'inbox_storage_births:ck_inbox_storage_birth_xid': 'ba7206e551b4a6d6ab338524776cde65608d24cce564ba81a4c3c7e27d016fa8',
 'inbox_storage_births:fk_inbox_storage_birth_label': '31cbcc15361361be96d5a0d37602c93f4fede145c2eb00ed9017764627983cf4',
 'inbox_storage_births:fk_inbox_storage_birth_note': 'd12f8656112ccca3b089b5da4e56915717306d656b93e5e53fb58a831e5fb62d',
 'inbox_storage_births:fk_inbox_storage_birth_reply': '3dbe10682ad76563a4f8325611daa17af4bb2c79a9bedd6b74fa3900d3118376',
 'inbox_storage_births:inbox_storage_births_account_id_not_null': '9f3ba9749c365cd88549e2794222cda85287a49da665cdf6dca6b4c9cde122e9',
 'inbox_storage_births:inbox_storage_births_born_at_not_null': '99538a2be0d7e69b4027322ac483e250486020b9a3e0ff221eb9c74932a4aa0f',
 'inbox_storage_births:inbox_storage_births_born_xid_not_null': 'af7bdca22662a7e01e6ad726c2e08985bff16ffc45ff11e60c911ca5f347c0a3',
 'inbox_storage_births:inbox_storage_births_family_not_null': '55b54bc98919394bd1a70c50f7d1d3f60953ecfd3fbb624a0d99f0d9d860858c',
 'inbox_storage_births:inbox_storage_births_object_id_not_null': 'a052c13cba806e91d2b226703ed10faf0a963584e534972c0b9f450cc573b1bd',
 'inbox_storage_births:inbox_storage_births_pkey': 'e2a5a9328099a508812c687f62424afd2069745dc53d74a3c1f3a51ceaf4eb8e',
 'inbox_storage_births:inbox_storage_births_tenant_id_fkey': 'fe6e713e0dedadacb65dffa5f5f4076eba5d0e69a80cd87bbca1ed1c17ddddc6',
 'inbox_storage_births:inbox_storage_births_tenant_id_not_null': '149a42792e73b02192e4d2db9905b8b0939f93c08295b123a104e4a7578110f2',
 'inbox_storage_receipt_charges:ck_inbox_storage_receipt_bounds': '14661737b97fd8985116c26323bd44660281442cc62abc2ca1405dac4069f91a',
 'inbox_storage_receipt_charges:fk_inbox_storage_receipt_scope': 'e1415fdcb473ba9757e68cba9c47fcc0eb1061374bed3d8f1db9c87f70ef71a1',
 'inbox_storage_receipt_charges:inbox_storage_receipt_charges_account_id_not_null': '9f3ba9749c365cd88549e2794222cda85287a49da665cdf6dca6b4c9cde122e9',
 'inbox_storage_receipt_charges:inbox_storage_receipt_charges_canonical_bytes_not_null': '258c2f4aabe95aa34c933bcec0611b32c64b1e036448fdc9398867877a4d700a',
 'inbox_storage_receipt_charges:inbox_storage_receipt_charges_charged_not_null': '6d0013785a1806e0acd2df4e30978668e64afc3d5703ea605bbae065e73240bb',
 'inbox_storage_receipt_charges:inbox_storage_receipt_charges_inserted_xid_not_null': '63a4bbe4b0127b251de3fe58019d3a3d1d9064f34c6a2b1680ab04e62b6ba381',
 'inbox_storage_receipt_charges:inbox_storage_receipt_charges_pkey': '9b7c0ad0a81dc298ed15b8e31f6d67399f37c17f981e6c57d4928bb51a5d71ea',
 'inbox_storage_receipt_charges:inbox_storage_receipt_charges_receipt_id_fkey': '2fd64d3094cbaeb26c62f0c558b367653eafa2590e76ce4c6b3931f14f3a85a0',
 'inbox_storage_receipt_charges:inbox_storage_receipt_charges_receipt_id_not_null': '0a8ad40b6d86ced3c5d491b835d9ab58803017a3aa4b8589bfdb88c2a9d3a5ca',
 'inbox_storage_receipt_charges:inbox_storage_receipt_charges_receipt_sequence_not_null': 'd893af2850679d8aed26d8cadf922b2e9d7f8f2badbae72cd4d5f98a00eb26aa',
 'inbox_storage_receipt_charges:inbox_storage_receipt_charges_tenant_id_fkey': 'fe6e713e0dedadacb65dffa5f5f4076eba5d0e69a80cd87bbca1ed1c17ddddc6',
 'inbox_storage_receipt_charges:inbox_storage_receipt_charges_tenant_id_not_null': '149a42792e73b02192e4d2db9905b8b0939f93c08295b123a104e4a7578110f2',
 'media_resource_usage:ck_media_resource_bounds': '91a4cfa8fd36006cbcbd908099fe20a1925f7b67d540fa0c303d7e639640aa4b',
 'media_resource_usage:media_resource_usage_inbox_measured_bytes_not_null': 'e11906fb7a4934b13a11e5911e96b768abbfd7361a0f5dc11a4e7f167b54b462',
 'media_resource_usage:media_resource_usage_inbox_measured_changes_not_null': 'bbe2ea161ce65210a3eff7c435fa11e3c77dfa74abbb587d6841b6dd70fd2474',
 'media_resource_usage:media_resource_usage_inbox_measured_labels_not_null': '98044ecd98dd7495eda7614152730a3653f333660c284f3042cb28f825bd6384',
 'media_resource_usage:media_resource_usage_inbox_measured_markers_not_null': '30470cb9d9979ea1a9d69229835b17b68423d5540d5aee63392f2735883024c4',
 'media_resource_usage:media_resource_usage_inbox_measured_mentions_not_null': '2933156f6d52922a79107f31dc4ac5da6180c38a06baa31e0d98cde72e038882',
 'media_resource_usage:media_resource_usage_inbox_measured_notes_not_null': 'db234089c8bc1e449929b43c8b493a0e5d5037b247b6962315a001298ded58dd',
 'media_resource_usage:media_resource_usage_inbox_measured_revisions_not_null': '2b684b53e936a80e04393cfdff6d8b5c72d7154d7cb7d883e99e48ae588c36e5',
 'media_resource_usage:media_resource_usage_inbox_measured_saved_replies_not_null': 'e6899372be582220cdd5415c4d9caf2a86cf0b0c70fc972e98af1919a7bc84b9',
 'media_resource_usage:media_resource_usage_media_metadata_reserved_bytes_not_null': 'b4d534d8b801fc92d4802fe29525c4538bee23ce27dc6d9061a14dc1fdf64861',
 'media_resource_usage:media_resource_usage_media_metadata_retained_bytes_not_null': 'f3f826692883ad81a34b55e8450e722c45261ec60c7c0b70a3554fd86467fc24',
 'media_resource_usage:media_resource_usage_media_payload_reserved_bytes_not_null': 'fae06c7c65dcb0911f6324446817b1c1c48825c9f1aa50e9c9d3ac6b45ba1082',
 'media_resource_usage:media_resource_usage_media_payload_retained_bytes_not_null': '3d07384d2abf2021f4385a66566700840ab9ed54c55209eb6c84467545933dee',
 'media_resource_usage:media_resource_usage_pkey': 'a5b6465cea1efe32b1eee9848f58df9a4d9739aa92f3273b04447076ccee5d50',
 'media_resource_usage:media_resource_usage_policy_version_not_null': 'b76dd0b1d0147d9762723e3f6b390a1b3ede1824469ccb14a550f7b38b09ed4c',
 'media_resource_usage:media_resource_usage_prepared_xid_not_null': '371ee55c90319c741a831cff17ce677c5fc515acd96b1d1f8091adee6d1826c1',
 'media_resource_usage:media_resource_usage_tenant_id_fkey': 'fe6e713e0dedadacb65dffa5f5f4076eba5d0e69a80cd87bbca1ed1c17ddddc6',
 'media_resource_usage:media_resource_usage_tenant_id_not_null': '149a42792e73b02192e4d2db9905b8b0939f93c08295b123a104e4a7578110f2',
 'media_resource_usage:media_resource_usage_updated_at_not_null': 'b38857fa960e82affaee7b4b9b4d7380702aac69ebff14b19f2ab3364a7b9ee6',
 'storage_cleanup_transitions:ck_storage_cleanup_binding': '15f878caf64d7c08d9bd38fd0907a2a7128e17cbddf92e32682b883c90b4ad2e',
 'storage_cleanup_transitions:ck_storage_cleanup_scope': '936406cae849e25a53977263c9948ae8966cd340140c12509352b70ec675a887',
 'storage_cleanup_transitions:fk_storage_cleanup_label': '31cbcc15361361be96d5a0d37602c93f4fede145c2eb00ed9017764627983cf4',
 'storage_cleanup_transitions:fk_storage_cleanup_note': 'd12f8656112ccca3b089b5da4e56915717306d656b93e5e53fb58a831e5fb62d',
 'storage_cleanup_transitions:fk_storage_cleanup_receipt_scope': 'e1415fdcb473ba9757e68cba9c47fcc0eb1061374bed3d8f1db9c87f70ef71a1',
 'storage_cleanup_transitions:fk_storage_cleanup_reply': '3dbe10682ad76563a4f8325611daa17af4bb2c79a9bedd6b74fa3900d3118376',
 'storage_cleanup_transitions:storage_cleanup_transitions_account_id_not_null': '9f3ba9749c365cd88549e2794222cda85287a49da665cdf6dca6b4c9cde122e9',
 'storage_cleanup_transitions:storage_cleanup_transitions_canonical_bytes_not_null': '258c2f4aabe95aa34c933bcec0611b32c64b1e036448fdc9398867877a4d700a',
 'storage_cleanup_transitions:storage_cleanup_transitions_cleanup_exempt_not_null': '5386fcf4e0df82359dea41ae4bb1b1045252f38f9b6118c0adabdf321b0307f5',
 'storage_cleanup_transitions:storage_cleanup_transitions_family_not_null': '55b54bc98919394bd1a70c50f7d1d3f60953ecfd3fbb624a0d99f0d9d860858c',
 'storage_cleanup_transitions:storage_cleanup_transitions_object_id_not_null': 'a052c13cba806e91d2b226703ed10faf0a963584e534972c0b9f450cc573b1bd',
 'storage_cleanup_transitions:storage_cleanup_transitions_pkey': 'e2a5a9328099a508812c687f62424afd2069745dc53d74a3c1f3a51ceaf4eb8e',
 'storage_cleanup_transitions:storage_cleanup_transitions_receipt_id_fkey': '2fd64d3094cbaeb26c62f0c558b367653eafa2590e76ce4c6b3931f14f3a85a0',
 'storage_cleanup_transitions:storage_cleanup_transitions_tenant_id_fkey': 'fe6e713e0dedadacb65dffa5f5f4076eba5d0e69a80cd87bbca1ed1c17ddddc6',
 'storage_cleanup_transitions:storage_cleanup_transitions_tenant_id_not_null': '149a42792e73b02192e4d2db9905b8b0939f93c08295b123a104e4a7578110f2',
 'storage_cleanup_transitions:storage_cleanup_transitions_terminal_version_not_null': '1abf1655cea1a8383fab164cd9c076f8939815077394337b08e4c5687b8dc2ea',
 'storage_cleanup_transitions:storage_cleanup_transitions_transition_xid_not_null': 'bf7bf7b1e3bf3a04c65046ed1b3b56393f34816383aa9d486567e0de7f864ad0',
 'storage_cleanup_transitions:storage_cleanup_transitions_transitioned_at_not_null': 'ae8a9a6a869a4d5c94095903285188474e3ff1c859605f0085d0a923c1fbd89e',
 'storage_cleanup_transitions:uq_storage_cleanup_receipt': '8603dcc460661074796ffe39ad9755060ec6dc7d0fc89517739358c102670cb0'}

TRIGGERS = {'inbox_changes:inbox_storage_equal_guard': '8e06101d34038377c2be9b84db7f7ad399d60565bda574384198e5f9eccfe6f8',
 'inbox_changes:inbox_storage_source_delta': '22de49b8be9b28521d7d671b965946bf0b9c13a7921b77d934c1bf932a567d15',
 'inbox_labels:inbox_storage_equal_guard': 'e39f15a7f11c376ca6c4971d7c51b6ff74b1c0ead25f026facae341e559d7cc4',
 'inbox_labels:inbox_storage_parent_receipt_guard': '54d6a2407203e4d55b3ca23d28d48e9ef2fc536334cd048eac36f37afb5dd89e',
 'inbox_labels:inbox_storage_source_delta': '2c57d21358daada5d3d81de091972b08bd3b1f68361696f2af51158d273d5e78',
 'inbox_mention_receipts:inbox_storage_equal_guard': '1a08e2bfb4a806df05dfc4a5a669635242d40baa571d092b9e7221db3caee83e',
 'inbox_mention_receipts:inbox_storage_source_delta': '0881cf7a08df3e11a6414150a299f51908568abf1543ff87098b7ef8ade0840f',
 'inbox_note_mentions:inbox_storage_equal_guard': '13295a31bf3e952cb68f8244c2d39a7b991303d769cf0555edf0eb4d0d852271',
 'inbox_note_mentions:inbox_storage_source_delta': 'e23b923e58682b7bc3da408bcde74f8cf81c20d93f3c07f3900f7b2ca9202177',
 'inbox_note_revisions:inbox_storage_equal_guard': '267f6ed1f4e5ed2889711ad39b5fecc8a66b3ab7e66a75860ee1e1eee88ea5f8',
 'inbox_note_revisions:inbox_storage_source_delta': '1e1f2ff41c904b4c6f390031fac9365077728be799539beb0a023ccf2b5b896d',
 'inbox_notes:inbox_storage_equal_guard': '9cd0db90420f28717d9ed4077c4769f68b4e92b9895cdc0fb97a6802b27983e8',
 'inbox_notes:inbox_storage_parent_receipt_guard': 'e9a704dcd7d2483a09398ceddcb1cdf6eb7a16c11c7af33d8c15a28e67d04a90',
 'inbox_notes:inbox_storage_source_delta': '7fe588c9fc59c51ce2d94227e76b3a6cc2a6650986f59ae93d5d2504433fed01',
 'inbox_read_markers:inbox_storage_equal_guard': '21dee59df9b02a78fd24260d9a216e1f5c8678b32f7171bb8206409cb128ccff',
 'inbox_read_markers:inbox_storage_source_delta': 'a27c3c9d26fc1859071a4704bb37d033a9c7e202737460a92a4cac06a77be60d',
 'inbox_resource_usage:inbox_storage_equal_guard': '27d828f228e91915814adb21df79f3150460156387f37ca04ae09679aef5e863',
 'inbox_saved_replies:inbox_storage_equal_guard': '519cde242d7c7ceb067fa88b7ecc6501e2871e9f142fffe45cd26fb195fc4b9e',
 'inbox_saved_replies:inbox_storage_parent_receipt_guard': '37ef3eedc377df05c012f00711e0f7cb555e0dadbb301d4064a94cfd752343bd',
 'inbox_saved_replies:inbox_storage_source_delta': 'd8bc1cb8d23d08606e5cef3f98a667aa325fff844a4b0f0e62c415722eb6f1ec',
 'inbox_saved_reply_revisions:inbox_storage_equal_guard': '76b91e8034a29f4a7a8321080139d6ccd6d354b74d02ac2b788b4c11ac86d5f8',
 'inbox_saved_reply_revisions:inbox_storage_source_delta': '7ba8044a4952a066461e272860805207f20a549b7f1a7c08bbb4d560462e9432',
 'inbox_storage_births:inbox_storage_protected_guard': '39373509002fbfb25ac1a49a19670c155cb420d32d66d2201f060f4351234313',
 'inbox_storage_receipt_charges:inbox_storage_protected_guard': 'ae62dccea581fc61571255ef45c1b3471d2085bb6646167f54fc832dd019f8bc',
 'inbox_storage_receipt_charges:inbox_storage_receipt_guard': 'af8023c3aa500e4f1450358d2f3a6af3db1275fd20a0e6dc1984e4e59177b567',
 'media_resource_usage:inbox_storage_equal_guard': 'fe8a7d8ebf3170a1dd2b18a40b21910a4b6afa57b0f8bb4377049f685f682a4c',
 'media_resource_usage:inbox_storage_protected_guard': 'caf226f6aeb1d4a77b7407f4a2cbca1febf1b414abfdbd86e1475da978a2d5e7',
 'storage_cleanup_transitions:inbox_storage_cleanup_guard': 'e5582a608200e6669b5696131761e56ebca9e765108989a7df3ecce08b32c443',
 'storage_cleanup_transitions:inbox_storage_protected_guard': 'a817a58d624e1c84fed193cda4aa0f7a57f8e995c622281a61bd958833ffd8e1'}

INDEXES = {'inbox_changes:uq_inbox_storage_label_receipt': '252ebcca99b2d58137b580400950c0beecea4cc86cee6c6bd4956800292aafb6',
 'inbox_changes:uq_inbox_storage_note_receipt': 'b76545b04555255443bad55265689dc4caa58d653b99bff0f0095d9978b69305',
 'inbox_changes:uq_inbox_storage_reply_receipt': '433b5464e52912465438347a93a826a9e15ebf513093eff4dcbbfd019496559c',
 'inbox_storage_births:inbox_storage_births_pkey': '8d5f971df7b761ec6a7d8fc0cdfee162c2d0c2f08cce58ccbacf617ae90f2380',
 'inbox_storage_receipt_charges:inbox_storage_receipt_charges_pkey': '1a639457514c33a11326b46120c2f4fdee698c7d583fd565c30dc995c76fdb28',
 'media_resource_usage:media_resource_usage_pkey': '1f97601eb20d7647f743b155bc1f2749eb928468da3cd945389f61e9b8f3f6f4',
 'storage_cleanup_transitions:storage_cleanup_transitions_pkey': 'db19ce6041472b4d17727c441457e1e8be2822f0733d818e6ec4354f27f2b2a2',
 'storage_cleanup_transitions:uq_storage_cleanup_receipt': 'c48ba281665a41cf1ee3b6b063a9769a2a0d4d9fbcd17a2a7f5e335b3f4d6670'}

COLUMNS = {'inbox_storage_births': '0f907ccf846f769f68a4fd0e06fc7c322d873022bf99fc0e380bbcfd0a34449f',
 'inbox_storage_receipt_charges': '75f3cb293870bc1e9e57c66c9143e47aebd5f80694d0b80ef3b4eb79da885f82',
 'media_resource_usage': 'ca5bbcd09f3b506096aca0c1665cfd86c101626a589b9fb3d1081df02a41d3b0',
 'storage_cleanup_transitions': 'e07fb3785eef4e2ff90a6177abf3516cd53f7820b55bb1bd37c2449eb277192f'}


def _boolean_parts(expression, operator):
    """Split only unquoted SQL Boolean operators outside every parenthesis."""
    parts, start, depth, quote, position = [], 0, 0, None, 0
    while position < len(expression):
        char = expression[position]
        if quote:
            if char == quote:
                if position + 1 < len(expression) and expression[position + 1] == quote:
                    position += 2
                    continue
                quote = None
        elif char in "'\"":
            quote = char
        elif char == '(':
            depth += 1
        elif char == ')':
            depth -= 1
            if depth < 0:
                raise ValueError('invalid_catalog_check_expression')
        elif depth == 0 and expression[position:position+len(operator)] == operator:
            before = expression[position-1] if position else ''
            after = expression[position+len(operator):position+len(operator)+1]
            if not (before.isalnum() or before in '_$') and not (after.isalnum() or after in '_$'):
                parts.append(expression[start:position].strip())
                position += len(operator)
                start = position
                continue
        position += 1
    if quote or depth != 0:
        raise ValueError('invalid_catalog_check_expression')
    return [*parts, expression[start:].strip()] if parts else [expression]


def canonical_check_definition(definition):
    """Flatten associative AND/OR only; leaves and mixed grouping remain exact.

pg_dump reparses BETWEEN-expanded nested AND nodes into one AND node. Removing
all parentheses would also erase security-relevant mixed AND/OR precedence.
This bounded catalog parser keeps SQL literals/casts/functions opaque and uses
an explicit Boolean tree. Unsupported CASE/escaped-string syntax fails closed
to exact original-text comparison rather than guessing semantic equivalence.
"""
    if (not definition.startswith('CHECK ') or 'CASE ' in definition or "E'" in definition
            or '$$' in definition or len(definition) > 65536):
        return definition

    def tree(expression):
        expression = expression.strip()
        while expression.startswith('(') and expression.endswith(')'):
            candidate = expression[1:-1]
            try:
                _boolean_parts(candidate, 'OR')
            except ValueError:
                break  # The first/last parentheses do not enclose the whole expression.
            expression = candidate.strip()
        for operator in ('OR', 'AND'):
            parts = _boolean_parts(expression, operator)
            if len(parts) > 1:
                children = []
                for part in parts:
                    child = tree(part)
                    children.extend(child[1:]) if child[0] == operator else children.append(child)
                return [operator, *children]
        return ['leaf', expression]

    try:
        return json.dumps(tree(definition[6:]), separators=(',', ':'))
    except (ValueError, RecursionError):
        return definition


