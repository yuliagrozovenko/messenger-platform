"""Synchronous literal schema queries for the future0031 installation guard.

Query origin: scripts/media_scan_0031_capture.py, source SHA256
b8b0ad767e7366e8bc1424f960030f71620e8e699c4bb28e295b49f29e5bdf3e.
Four data-query functions and their object/role constants are copied literally,
with async/await removed. The four executable opening statements of
_capture_catalogue are omitted: transaction-state check, RO/RR SHOW check,
preliminary ordered revision read and committed0031 head check. The later real
schema_head SELECT is retained unchanged; no supplied metadata is rewritten.

The caller supplies a synchronous fetch/fetchval reader and owns the real
RW/RC phase, original transaction witness, locks, deadline and global quiescence.
The reader must enforce that original deadline at every driver dispatch/return.
This module opens/closes nothing and performs no transaction, setting, lock,
DDL, policy validation, startup admission or connection/role provisioning.
Returned raw31/6 groups do not establish correctness or their snapshot provenance.
There are no runtime imports from scripts, application DDL, models or fixtures.
"""

import re


__all__ = ["CatalogQueryError", "collect_local", "collect_shared"]
LITERAL_ORIGIN_SHA256 = "b8b0ad767e7366e8bc1424f960030f71620e8e699c4bb28e295b49f29e5bdf3e"
INTEGRATION_APPROVED = False
OWNER = "messenger_media_storage_owner"
MAINTENANCE = "messenger_media_maintenance"
SUPERVISOR = "messenger_media_supervisor"
SCANNER = "messenger_media_scanner"
PRINCIPALS = (OWNER, MAINTENANCE, SUPERVISOR, SCANNER)
OLD_TABLES = ("media_resource_usage", "inbox_storage_births", "inbox_storage_receipt_charges", "storage_cleanup_transitions")
MEDIA_TABLES = ("media_uploads", "media_blobs", "media_scan_jobs", "media_metadata_slots",
    "media_storage_admissions", "media_storage_allocations", "media_storage_measurements", "media_source_usage",
    "media_tenant_usage", "media_account_usage", "media_receive_controls", "media_receive_sessions")
PROCESS_TABLES = ("media_process_domain", "media_process_owners", "media_receive_ownership")
SCANNER_TABLES = ("media_scan_controls", "media_scan_claims", "media_scan_structural_results",
    "media_scan_antivirus_results", "media_scan_projections")
TABLES = (*OLD_TABLES, *MEDIA_TABLES, *PROCESS_TABLES, *SCANNER_TABLES)
CODECS = ("storage_json_quote_v1", "storage_json_walk_v1", "storage_canonical_json_v1", "inbox_change_metadata_v1")
CATALOGUE_GROUPS = frozenset("""schema_head tables functions triggers policies constraints indexes columns
privileges column_privileges function_privileges role_state function_acls table_acls column_acls
default_acls schema_acls nonpublic_owner_acls principal_table_privileges principal_column_privileges
principal_function_privileges principal_schema_privileges principal_default_acls principal_object_acls
principal_ownership revision_protections table_storage parameter_acls ownership_boundary
principal_sequence_privileges principal_extra_acls""".split())
SHARED_GROUPS = frozenset(("role_flags", "membership_edges", "role_setting_counts", "database_scope",
    "global_ownership", "system_functions"))
_NAME = re.compile(r"[a-z_][a-z0-9_]{0,62}\Z", re.ASCII)


class CatalogQueryError(ValueError):
    """Fixed diagnostic with no SQL, driver text or supplied values."""

    def __init__(self):
        super().__init__("media_scan_installation_queries_invalid")


def _require(condition, _code):
    if condition is not True:
        raise CatalogQueryError() from None


def _roles(restricted_roles):
    _require(type(restricted_roles) in (list, tuple), "media_scan_catalog_roles_invalid")
    roles = [*restricted_roles, "messenger_inbox_maintenance", "messenger_inbox_realtime_maintenance", *PRINCIPALS]
    _require(len(restricted_roles) == 4 and restricted_roles[0] == "messenger_runtime"
        and all(type(role) is str and _NAME.fullmatch(role) is not None for role in roles)
        and len(roles) == len(set(roles)), "media_scan_catalog_roles_invalid")
    return roles


def _capture_catalogue(connection, restricted_roles):
    """Copied independent queries, with declared0031 capture-only extensions.

    The supplied four roles are runtime/identity/fake/ingress. This collector
    adds the isolated maintenance, owner, supervisor and scanner itself.
    It never creates a snapshot, performs DDL or reads operational source rows.
    """
    core = _collect_core(connection, restricted_roles)
    core["schema_head"] = connection.fetchval("SELECT version_num FROM public.alembic_version")
    core["revision_protections"] = _revision_protections(connection, _roles(restricted_roles))
    core["table_storage"] = [dict(row) for row in connection.fetch("""SELECT relname,relkind::text AS kind,
        relpersistence::text AS persistence FROM pg_class WHERE relnamespace='public'::regnamespace
        AND relname=ANY($1::text[]) ORDER BY relname""", TABLES)]
    roles = _roles(restricted_roles)
    core["parameter_acls"] = [dict(row) for row in connection.fetch("""SELECT p.parname AS parameter_name,
        CASE WHEN a.grantee=0 THEN 'PUBLIC' ELSE pg_get_userbyid(a.grantee) END AS grantee,
        pg_get_userbyid(a.grantor) AS grantor,a.privilege_type,a.is_grantable FROM pg_parameter_acl p,
        LATERAL aclexplode(p.paracl) a WHERE a.grantee=0 OR a.grantee=ANY(ARRAY(SELECT oid FROM pg_roles WHERE rolname=ANY($1::text[])))
        ORDER BY p.parname,grantee,a.privilege_type""", roles)]
    core["ownership_boundary"] = [dict(row) for row in connection.fetch("""SELECT r.rolname AS role,
        (SELECT count(*) FROM pg_shdepend d WHERE d.refclassid='pg_authid'::regclass AND d.refobjid=r.oid AND d.deptype='o'
            AND NOT (d.classid='pg_proc'::regclass AND r.rolname=$2)) AS unexpected_owned_objects
        FROM pg_roles r WHERE r.rolname=ANY($1::text[]) ORDER BY r.rolname""", roles, OWNER)]
    for row in core["functions"]:
        # _collect_core's query explicitly selects public namespace only.
        row["function_schema"] = "public"
    principals = list(PRINCIPALS)
    core["principal_table_privileges"] = [dict(row) for row in connection.fetch("""SELECT r.rolname AS role,
        n.nspname AS schema,c.relname AS object,p.privilege,
        CASE WHEN c.relkind IN('r','p','v','m','f') THEN has_table_privilege(r.oid,c.oid,p.privilege) ELSE false END AS allowed
        FROM pg_roles r CROSS JOIN pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace
        CROSS JOIN unnest(ARRAY['SELECT','INSERT','UPDATE','DELETE','TRUNCATE','REFERENCES','TRIGGER','MAINTAIN']) p(privilege)
        WHERE r.rolname=ANY($1::text[]) AND c.relkind IN('r','p','v','m','f') AND n.nspname NOT IN('pg_catalog','information_schema')
        AND n.nspname NOT LIKE 'pg_toast%' ORDER BY r.rolname,n.nspname,c.relname,p.privilege""", principals)]
    core["principal_column_privileges"] = [dict(row) for row in connection.fetch("""SELECT r.rolname AS role,
        n.nspname AS schema,c.relname AS object,a.attname AS column,p.privilege,
        CASE WHEN c.relkind IN('r','p','v','m','f') AND a.attnum>0 AND NOT a.attisdropped
            THEN has_column_privilege(r.oid,c.oid,a.attnum,p.privilege) ELSE false END AS allowed
        FROM pg_roles r CROSS JOIN pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace JOIN pg_attribute a ON a.attrelid=c.oid
        CROSS JOIN unnest(ARRAY['SELECT','INSERT','UPDATE','REFERENCES']) p(privilege)
        WHERE r.rolname=ANY($1::text[]) AND c.relkind IN('r','p','v','m','f') AND n.nspname NOT IN('pg_catalog','information_schema')
        AND n.nspname NOT LIKE 'pg_toast%' AND a.attnum>0 AND NOT a.attisdropped
        ORDER BY r.rolname,n.nspname,c.relname,a.attnum,p.privilege""", principals)]
    core["principal_function_privileges"] = [dict(row) for row in connection.fetch("""SELECT r.rolname AS role,
        n.nspname AS schema,p.proname,pg_get_function_identity_arguments(p.oid) AS identity_arguments,p.prosecdef,
        rn.nspname||'.'||rt.typname AS return_type_identity,pg_get_userbyid(p.proowner) AS owner,
        encode(sha256(convert_to(p.prosrc,'UTF8')),'hex') AS source_sha256,l.lanname AS language,p.prokind::text AS kind,
        CASE WHEN p.prokind IN('f','p','a','w') THEN has_function_privilege(r.oid,p.oid,'EXECUTE') ELSE false END AS allowed
        FROM pg_roles r CROSS JOIN pg_proc p
        JOIN pg_namespace n ON n.oid=p.pronamespace JOIN pg_type rt ON rt.oid=p.prorettype JOIN pg_namespace rn ON rn.oid=rt.typnamespace
        JOIN pg_language l ON l.oid=p.prolang
        WHERE r.rolname=ANY($1::text[])
        AND n.nspname NOT IN('pg_catalog','information_schema') AND n.nspname NOT LIKE 'pg_toast%'
        ORDER BY r.rolname,n.nspname,p.proname,identity_arguments""", principals)]
    core["principal_schema_privileges"] = [dict(row) for row in connection.fetch("""SELECT r.rolname AS role,
        n.nspname AS schema,has_schema_privilege(r.oid,n.oid,'CREATE') AS can_create,
        has_schema_privilege(r.oid,n.oid,'USAGE') AS can_use FROM pg_roles r CROSS JOIN pg_namespace n
        WHERE r.rolname=ANY($1::text[]) AND n.nspname NOT IN('pg_catalog','information_schema')
        AND n.nspname NOT LIKE 'pg_toast%' ORDER BY r.rolname,n.nspname""", principals)]
    # CHANGED predicate: include administrator/other-owner PUBLIC defaults too;
    # these can grant future capabilities without naming a principal directly.
    core["principal_default_acls"] = [dict(row) for row in connection.fetch("""SELECT pg_get_userbyid(d.defaclrole) AS owner,
        n.nspname AS schema,d.defaclobjtype::text AS object_type,CASE WHEN a.grantee=0 THEN 'PUBLIC' ELSE pg_get_userbyid(a.grantee) END AS grantee,
        pg_get_userbyid(a.grantor) AS grantor,a.privilege_type,a.is_grantable FROM pg_default_acl d
        LEFT JOIN pg_namespace n ON n.oid=d.defaclnamespace CROSS JOIN LATERAL aclexplode(d.defaclacl) a
        WHERE d.defaclrole=ANY(ARRAY(SELECT oid FROM pg_roles WHERE rolname=ANY($1::text[])))
        OR a.grantee=0 OR a.grantee=ANY(ARRAY(SELECT oid FROM pg_roles WHERE rolname=ANY($1::text[])))
        ORDER BY owner,schema,object_type,grantee,privilege_type""", principals)]
    core["principal_object_acls"] = [dict(row) for row in connection.fetch("""WITH grants AS(
        SELECT 'table'::text AS kind,n.nspname AS schema,c.relname AS object,''::text AS column_name,
            pg_get_userbyid(c.relowner) AS object_owner,a.* FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace,
            LATERAL aclexplode(c.relacl) a
        UNION ALL SELECT 'column',n.nspname,c.relname,b.attname,pg_get_userbyid(c.relowner),a.*
            FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace JOIN pg_attribute b ON b.attrelid=c.oid,LATERAL aclexplode(b.attacl) a
        UNION ALL SELECT 'function',n.nspname,p.proname,pg_get_function_identity_arguments(p.oid),pg_get_userbyid(p.proowner),a.*
            FROM pg_proc p JOIN pg_namespace n ON n.oid=p.pronamespace,LATERAL aclexplode(p.proacl) a
        UNION ALL SELECT 'schema',n.nspname,n.nspname,'',pg_get_userbyid(n.nspowner),a.*
            FROM pg_namespace n,LATERAL aclexplode(n.nspacl) a
        UNION ALL SELECT 'type',n.nspname,t.typname,'',pg_get_userbyid(t.typowner),a.*
            FROM pg_type t JOIN pg_namespace n ON n.oid=t.typnamespace,LATERAL aclexplode(t.typacl) a
        UNION ALL SELECT 'database','', 'current_database','',pg_get_userbyid(d.datdba),a.*
            FROM pg_database d,LATERAL aclexplode(d.datacl) a WHERE d.datname=current_database())
        SELECT kind,schema,object,column_name,object_owner,pg_get_userbyid(grantee) AS grantee,
            pg_get_userbyid(grantor) AS grantor,privilege_type,is_grantable FROM grants
        WHERE grantee=ANY(ARRAY(SELECT oid FROM pg_roles WHERE rolname=ANY($1::text[])))
        ORDER BY kind,schema,object,column_name,grantee,privilege_type""", principals)]
    core["principal_ownership"] = [dict(row) for row in connection.fetch("""SELECT rolname,
        EXISTS(SELECT 1 FROM pg_class WHERE relowner=r.oid) AS owns_relation,
        EXISTS(SELECT 1 FROM pg_namespace WHERE nspowner=r.oid) AS owns_schema,
        EXISTS(SELECT 1 FROM pg_database WHERE datdba=r.oid) AS owns_database,
        (SELECT count(*) FROM pg_proc WHERE proowner=r.oid) AS function_count
        FROM pg_roles r WHERE rolname=ANY($1::text[]) ORDER BY rolname""", principals)]
    core["principal_sequence_privileges"] = [dict(row) for row in connection.fetch("""SELECT r.rolname AS role,
        n.nspname AS schema,c.relname AS object,p.privilege,
        CASE WHEN c.relkind='S' THEN has_sequence_privilege(r.oid,c.oid,p.privilege) ELSE false END AS allowed
        FROM pg_roles r CROSS JOIN pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace
        CROSS JOIN unnest(ARRAY['SELECT','UPDATE','USAGE']) p(privilege)
        WHERE r.rolname=ANY($1::text[]) AND c.relkind='S' AND n.nspname NOT IN('pg_catalog','information_schema')
        AND n.nspname NOT LIKE 'pg_toast%' ORDER BY r.rolname,n.nspname,c.relname,p.privilege""", principals)]
    # CHANGED: PUBLIC is captured, not declared harmless. Language NULL ACLs
    # include their real default PUBLIC USAGE baseline; other raw ACLs retain
    # their original projection. All capability policy remains future validation.
    core["principal_extra_acls"] = [dict(row) for row in connection.fetch("""WITH grants AS(
        SELECT 'language'::text AS kind,c.lanname::text AS object,a.* FROM pg_language c,
            LATERAL aclexplode(COALESCE(c.lanacl,acldefault('l',c.lanowner))) a
        UNION ALL SELECT 'tablespace',c.spcname::text,a.* FROM pg_tablespace c,LATERAL aclexplode(c.spcacl) a
        UNION ALL SELECT 'foreign_server',c.srvname::text,a.* FROM pg_foreign_server c,LATERAL aclexplode(c.srvacl) a
        UNION ALL SELECT 'foreign_data_wrapper',c.fdwname::text,a.* FROM pg_foreign_data_wrapper c,LATERAL aclexplode(c.fdwacl) a
        UNION ALL SELECT 'large_object',c.oid::text,a.* FROM pg_largeobject_metadata c,LATERAL aclexplode(c.lomacl) a)
        SELECT kind,object,CASE WHEN grantee=0 THEN 'PUBLIC' ELSE pg_get_userbyid(grantee) END AS grantee,pg_get_userbyid(grantor) AS grantor,
            privilege_type,is_grantable FROM grants
        WHERE grantee=0 OR grantee=ANY(ARRAY(SELECT oid FROM pg_roles WHERE rolname=ANY($1::text[])))
        ORDER BY kind,object,grantee,privilege_type""", principals)]
    return core


def _revision_protections(connection, roles):
    """Full raw all-grantee ACL and effective role matrix for revision column."""
    table = connection.fetch("""SELECT pg_get_userbyid(c.relowner) AS owner,c.relkind::text AS kind,
        c.relpersistence::text AS persistence,c.relrowsecurity,c.relforcerowsecurity
        FROM pg_class c WHERE c.oid='public.alembic_version'::regclass""")
    columns = connection.fetch("""SELECT attname FROM pg_attribute WHERE attrelid='public.alembic_version'::regclass
        AND attnum>0 AND NOT attisdropped ORDER BY attnum""")
    table_acls = connection.fetch("""SELECT CASE WHEN a.grantee=0 THEN 'PUBLIC' ELSE pg_get_userbyid(a.grantee) END AS grantee,
        pg_get_userbyid(a.grantor) AS grantor,a.privilege_type,a.is_grantable FROM pg_class c,
        LATERAL aclexplode(coalesce(c.relacl,acldefault('r',c.relowner))) a WHERE c.oid='public.alembic_version'::regclass
        ORDER BY grantee,a.privilege_type""")
    column_acls = connection.fetch("""SELECT c.attname,CASE WHEN a.grantee=0 THEN 'PUBLIC' ELSE pg_get_userbyid(a.grantee) END AS grantee,
        pg_get_userbyid(a.grantor) AS grantor,a.privilege_type,a.is_grantable FROM pg_attribute c,
        LATERAL aclexplode(c.attacl) a WHERE c.attrelid='public.alembic_version'::regclass ORDER BY c.attnum,grantee,a.privilege_type""")
    table_privileges = connection.fetch("""SELECT r.rolname AS role,p.privilege,
        CASE WHEN c.relkind='r' THEN has_table_privilege(r.oid,c.oid,p.privilege) ELSE false END AS allowed
        FROM pg_roles r CROSS JOIN pg_class c
        CROSS JOIN unnest(ARRAY['SELECT','INSERT','UPDATE','DELETE','TRUNCATE','REFERENCES','TRIGGER','MAINTAIN']) p(privilege)
        WHERE r.rolname=ANY($1::text[]) AND c.oid='public.alembic_version'::regclass ORDER BY r.rolname,p.privilege""", roles)
    column_privileges = connection.fetch("""SELECT r.rolname AS role,c.attname,p.privilege,
        CASE WHEN relation.relkind='r' AND c.attnum>0 AND NOT c.attisdropped
            THEN has_column_privilege(r.oid,c.attrelid,c.attnum,p.privilege) ELSE false END AS allowed FROM pg_roles r
        CROSS JOIN pg_attribute c JOIN pg_class relation ON relation.oid=c.attrelid
        CROSS JOIN unnest(ARRAY['SELECT','INSERT','UPDATE','REFERENCES']) p(privilege)
        WHERE r.rolname=ANY($1::text[]) AND c.attrelid='public.alembic_version'::regclass
        AND c.attnum>0 AND NOT c.attisdropped ORDER BY r.rolname,c.attnum,p.privilege""", roles)
    return {"table": [dict(row) for row in table], "columns": [dict(row) for row in columns],
        "table_acls": [dict(row) for row in table_acls], "column_acls": [dict(row) for row in column_acls],
        "table_privileges": [dict(row) for row in table_privileges], "column_privileges": [dict(row) for row in column_privileges]}


def _collect_core(connection, restricted_roles):
    present = connection.fetchval("""SELECT count(*) FROM pg_class WHERE relnamespace='public'::regnamespace
        AND relname=ANY($1::text[]) AND relkind='r'""", TABLES)
    _require(present == len(TABLES), "media_scan_catalog_schema_incomplete")
    roles = _roles(restricted_roles)
    tables = connection.fetch("""SELECT c.relname,r.rolname AS owner,c.relrowsecurity,c.relforcerowsecurity
        FROM pg_class c JOIN pg_roles r ON r.oid=c.relowner WHERE c.relnamespace='public'::regnamespace
        AND c.relname=ANY($1::text[]) ORDER BY c.relname""", TABLES)
    functions = connection.fetch("""SELECT p.proname,p.prosecdef,p.provolatile::text AS volatility,
        p.proparallel::text AS parallel,p.proconfig,r.rolname AS owner,
        p.prokind::text AS kind,p.proargmodes::text[] AS argument_modes,p.pronargdefaults AS argument_defaults,
        pg_get_function_identity_arguments(p.oid) AS identity_arguments,
        pg_get_function_result(p.oid) AS result_definition,l.lanname AS language,
        rn.nspname||'.'||rt.typname AS return_type_identity,
        ARRAY(SELECT tn.nspname||'.'||t.typname FROM unnest(p.proargtypes::oid[]) WITH ORDINALITY argument(type_id,position)
            JOIN pg_type t ON t.oid=argument.type_id JOIN pg_namespace tn ON tn.oid=t.typnamespace ORDER BY argument.position) AS argument_types,
        ARRAY(SELECT tn.nspname||'.'||t.typname FROM unnest(COALESCE(p.proallargtypes,p.proargtypes::oid[]))
            WITH ORDINALITY argument(type_id,position) JOIN pg_type t ON t.oid=argument.type_id
            JOIN pg_namespace tn ON tn.oid=t.typnamespace ORDER BY argument.position) AS all_argument_types,
        CASE WHEN p.prokind='f' THEN pg_get_functiondef(p.oid) ELSE NULL END AS definition,p.prosrc AS source,
        EXISTS (SELECT 1 FROM aclexplode(COALESCE(p.proacl,acldefault('f',p.proowner))) a
            WHERE a.grantee=0 AND a.privilege_type='EXECUTE') AS public_execute
        FROM pg_proc p JOIN pg_roles r ON r.oid=p.proowner JOIN pg_language l ON l.oid=p.prolang
        JOIN pg_type rt ON rt.oid=p.prorettype JOIN pg_namespace rn ON rn.oid=rt.typnamespace
        WHERE p.pronamespace='public'::regnamespace AND
        ((p.proname LIKE 'inbox_storage_%' OR p.proname LIKE 'media_%') OR p.proname=ANY($1::text[]) OR r.rolname=$2)
        ORDER BY p.proname,identity_arguments""", CODECS, OWNER)
    triggers = connection.fetch("""SELECT c.relname,t.tgname,t.tgenabled::text AS enabled,
        t.tgdeferrable,t.tginitdeferred,pg_get_triggerdef(t.oid) AS definition,
        p.proname AS function_name,n.nspname AS function_schema FROM pg_trigger t JOIN pg_class c ON c.oid=t.tgrelid
        JOIN pg_proc p ON p.oid=t.tgfoid JOIN pg_namespace n ON n.oid=p.pronamespace
        WHERE c.relnamespace='public'::regnamespace AND NOT t.tgisinternal
        AND ((t.tgname LIKE 'inbox_storage_%' OR t.tgname LIKE 'media_%') OR c.relname=ANY($1::text[])) ORDER BY c.relname,t.tgname""", TABLES)
    # CHANGED predicate: all four principal-directed policies outside protected
    # tables are visible, in addition to every policy on the24 protected tables.
    policies = connection.fetch("""SELECT tablename,policyname,permissive,roles,cmd,qual,with_check
        FROM pg_policies WHERE schemaname='public' AND (roles::text[] && $1::text[] OR tablename=ANY($2::text[]))
        ORDER BY tablename,policyname""", list(PRINCIPALS), TABLES)
    constraints = connection.fetch("""SELECT c.relname,k.conname,k.contype::text AS kind,
        k.condeferrable,k.condeferred,k.convalidated,pg_get_constraintdef(k.oid) AS definition,
        rn.nspname AS referenced_schema,reference.relname AS referenced_table
        FROM pg_constraint k JOIN pg_class c ON c.oid=k.conrelid LEFT JOIN pg_class reference ON reference.oid=k.confrelid
        LEFT JOIN pg_namespace rn ON rn.oid=reference.relnamespace WHERE c.relnamespace='public'::regnamespace
        AND c.relname=ANY($1::text[]) AND k.contype<>'t' ORDER BY c.relname,k.conname""", TABLES)
    indexes = connection.fetch("""SELECT tablename,indexname,indexdef FROM pg_indexes
        WHERE schemaname='public' AND (tablename=ANY($1::text[]) OR indexname LIKE 'uq_inbox_storage_%')
        ORDER BY tablename,indexname""", TABLES)
    # CHANGED fields: preserve format_type/typmod display, add qualified type
    # identity so an identically named type in a different namespace is visible.
    columns = connection.fetch("""SELECT c.relname,a.attname,a.attnum,a.attnotnull,
        format_type(a.atttypid,a.atttypmod) AS datatype,tn.nspname||'.'||typ.typname AS type_identity,a.attgenerated::text AS generated,
        pg_get_expr(d.adbin,d.adrelid) AS default_expression FROM pg_class c JOIN pg_attribute a ON a.attrelid=c.oid
        JOIN pg_type typ ON typ.oid=a.atttypid JOIN pg_namespace tn ON tn.oid=typ.typnamespace
        LEFT JOIN pg_attrdef d ON d.adrelid=c.oid AND d.adnum=a.attnum
        WHERE c.relnamespace='public'::regnamespace AND c.relname=ANY($1::text[])
        AND a.attnum>0 AND NOT a.attisdropped ORDER BY c.relname,a.attnum""", TABLES)
    # CHANGED vocabulary: retain the original core matrix and add MAINTAIN,
    # already present in the frozen broad/revision table matrices.
    privileges = connection.fetch("""SELECT r.rolname AS role,c.relname AS table,p.privilege,
        CASE WHEN c.relkind IN('r','p') THEN has_table_privilege(r.oid,c.oid,p.privilege) ELSE false END AS allowed
        FROM pg_roles r CROSS JOIN pg_class c
        CROSS JOIN unnest(ARRAY['SELECT','INSERT','UPDATE','DELETE','TRUNCATE','REFERENCES','TRIGGER','MAINTAIN']) p(privilege)
        WHERE r.rolname=ANY($1::text[]) AND c.relnamespace='public'::regnamespace AND c.relkind IN ('r','p')
        AND (r.rolname=$2 OR c.relname=ANY($3::text[])) ORDER BY r.rolname,c.relname,p.privilege""", roles, OWNER, TABLES)
    column_privileges = connection.fetch("""SELECT r.rolname AS role,c.relname AS table,a.attname AS column,
        p.privilege,CASE WHEN c.relkind IN('r','p') AND a.attnum>0 AND NOT a.attisdropped
            THEN has_column_privilege(r.oid,c.oid,a.attnum,p.privilege) ELSE false END AS allowed
        FROM pg_roles r CROSS JOIN pg_class c JOIN pg_attribute a ON a.attrelid=c.oid
        CROSS JOIN unnest(ARRAY['SELECT','INSERT','UPDATE','REFERENCES']) p(privilege)
        WHERE r.rolname=ANY($1::text[]) AND c.relnamespace='public'::regnamespace AND c.relkind IN ('r','p')
        AND a.attnum>0 AND NOT a.attisdropped AND (r.rolname=$2 OR c.relname=ANY($3::text[]))
        ORDER BY r.rolname,c.relname,a.attnum,p.privilege""", roles, OWNER, TABLES)
    function_privileges = connection.fetch("""SELECT r.rolname AS role,p.proname,
        pg_get_function_identity_arguments(p.oid) AS identity_arguments,
        CASE WHEN p.prokind IN('f','p','a','w') THEN has_function_privilege(r.oid,p.oid,'EXECUTE') ELSE false END AS allowed
        FROM pg_roles r CROSS JOIN pg_proc p
        JOIN pg_roles o ON o.oid=p.proowner WHERE r.rolname=ANY($1::text[]) AND p.pronamespace='public'::regnamespace
        AND ((p.proname LIKE 'inbox_storage_%' OR p.proname LIKE 'media_%') OR p.proname=ANY($2::text[]) OR o.rolname=$3)
        ORDER BY r.rolname,p.proname,identity_arguments""", roles, CODECS, OWNER)
    # CHANGED field: count role-setting rows without returning any setting text.
    role_state = connection.fetch("""SELECT rolname,rolcanlogin,rolsuper,rolcreatedb,rolcreaterole,
        rolinherit,rolreplication,rolbypassrls,
        EXISTS (SELECT 1 FROM pg_auth_members WHERE member=pg_roles.oid) AS member_of_role,
        EXISTS (SELECT 1 FROM pg_auth_members WHERE roleid=pg_roles.oid) AS has_members,
        EXISTS (SELECT 1 FROM pg_class WHERE relowner=pg_roles.oid
            AND (rolname=$2 OR relnamespace='public'::regnamespace)) AS owns_table,
        EXISTS (SELECT 1 FROM pg_namespace WHERE nspowner=pg_roles.oid) AS owns_namespace,
        EXISTS (SELECT 1 FROM pg_database WHERE datdba=pg_roles.oid) AS owns_database,
        EXISTS (SELECT 1 FROM pg_proc WHERE proowner=pg_roles.oid AND pronamespace<>'public'::regnamespace) AS owns_foreign_function,
        EXISTS (SELECT 1 FROM pg_default_acl WHERE defaclrole=pg_roles.oid) AS owns_default_acl,
        (SELECT count(*) FROM pg_db_role_setting WHERE setrole=pg_roles.oid) AS role_setting_rows,
        has_schema_privilege(rolname,'public','CREATE') AS schema_create FROM pg_roles
        WHERE rolname=ANY($1::text[]) ORDER BY rolname""", roles, OWNER)
    function_acls = connection.fetch("""SELECT p.proname,pg_get_function_identity_arguments(p.oid) AS identity_arguments,
        CASE WHEN a.grantee=0 THEN 'PUBLIC' ELSE pg_get_userbyid(a.grantee) END AS grantee,
        pg_get_userbyid(a.grantor) AS grantor,a.privilege_type,a.is_grantable FROM pg_proc p
        JOIN pg_roles o ON o.oid=p.proowner,
        LATERAL aclexplode(COALESCE(p.proacl,acldefault('f',p.proowner))) a
        WHERE p.pronamespace='public'::regnamespace AND ((p.proname LIKE 'inbox_storage_%' OR p.proname LIKE 'media_%')
            OR p.proname=ANY($1::text[]) OR o.rolname=$2)
        ORDER BY p.proname,identity_arguments,grantee,a.privilege_type""", CODECS, OWNER)
    # CHANGED predicate/parameter: preserve all-grantee protected ACLs and also
    # expose unexpected direct grants to any principal on other public objects.
    table_acls = connection.fetch("""SELECT c.relname,
        CASE WHEN a.grantee=0 THEN 'PUBLIC' ELSE pg_get_userbyid(a.grantee) END AS grantee,
        pg_get_userbyid(a.grantor) AS grantor,a.privilege_type,a.is_grantable FROM pg_class c,
        LATERAL aclexplode(COALESCE(c.relacl,acldefault('r',c.relowner))) a
        WHERE c.relnamespace='public'::regnamespace AND c.relkind IN ('r','p')
        AND (c.relname=ANY($1::text[]) OR a.grantee=ANY(ARRAY(SELECT oid FROM pg_roles WHERE rolname=ANY($2::text[]))))
        ORDER BY c.relname,grantee,a.privilege_type""", TABLES, list(PRINCIPALS))
    # CHANGED same predicate: includes owner's revision-column SELECT as an
    # actual raw row, not an invented exception only in revision_protections.
    column_acls = connection.fetch("""SELECT c.relname,b.attname,
        CASE WHEN a.grantee=0 THEN 'PUBLIC' ELSE pg_get_userbyid(a.grantee) END AS grantee,
        pg_get_userbyid(a.grantor) AS grantor,a.privilege_type,a.is_grantable FROM pg_class c
        JOIN pg_attribute b ON b.attrelid=c.oid,LATERAL aclexplode(b.attacl) a
        WHERE c.relnamespace='public'::regnamespace AND c.relkind IN ('r','p')
        AND (c.relname=ANY($1::text[]) OR a.grantee=ANY(ARRAY(SELECT oid FROM pg_roles WHERE rolname=ANY($2::text[]))))
        ORDER BY c.relname,b.attnum,grantee,a.privilege_type""", TABLES, list(PRINCIPALS))
    default_acls = connection.fetch("""SELECT pg_get_userbyid(d.defaclrole) AS owner,
        n.nspname AS schema,d.defaclobjtype::text AS object_type,
        CASE WHEN a.grantee=0 THEN 'PUBLIC' ELSE pg_get_userbyid(a.grantee) END AS grantee,
        a.privilege_type,a.is_grantable FROM pg_default_acl d LEFT JOIN pg_namespace n ON n.oid=d.defaclnamespace,
        LATERAL aclexplode(d.defaclacl) a WHERE d.defaclrole=$1::regrole::oid OR a.grantee=$1::regrole::oid
        ORDER BY owner,schema,object_type,grantee,a.privilege_type""", OWNER)
    schema_acls = connection.fetch("""SELECT n.nspname,pg_get_userbyid(a.grantor) AS grantor,
        a.privilege_type,a.is_grantable FROM pg_namespace n,LATERAL aclexplode(n.nspacl) a
        WHERE a.grantee=$1::regrole::oid ORDER BY n.nspname,a.privilege_type""", OWNER)
    nonpublic_owner_acls = connection.fetch("""SELECT 'table'::text AS kind,n.nspname,c.relname AS object,
        ''::text AS column_name,a.privilege_type,a.is_grantable FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace,
        LATERAL aclexplode(c.relacl) a WHERE n.nspname<>'public' AND a.grantee=$1::regrole::oid
        UNION ALL SELECT 'column',n.nspname,c.relname,b.attname,a.privilege_type,a.is_grantable
        FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace JOIN pg_attribute b ON b.attrelid=c.oid,
        LATERAL aclexplode(b.attacl) a WHERE n.nspname<>'public' AND a.grantee=$1::regrole::oid
        UNION ALL SELECT 'function',n.nspname,p.proname,pg_get_function_identity_arguments(p.oid),a.privilege_type,a.is_grantable
        FROM pg_proc p JOIN pg_namespace n ON n.oid=p.pronamespace,LATERAL aclexplode(p.proacl) a
        WHERE n.nspname<>'public' AND a.grantee=$1::regrole::oid ORDER BY kind,nspname,object,column_name,privilege_type""", OWNER)
    return {"tables": [dict(row) for row in tables], "functions": [dict(row) for row in functions],
        "triggers": [dict(row) for row in triggers], "policies": [dict(row) for row in policies],
        "constraints": [dict(row) for row in constraints], "indexes": [dict(row) for row in indexes],
        "columns": [dict(row) for row in columns],
        "privileges": [dict(row) for row in privileges], "column_privileges": [dict(row) for row in column_privileges],
        "function_privileges": [dict(row) for row in function_privileges], "role_state": [dict(row) for row in role_state],
        "function_acls": [dict(row) for row in function_acls], "table_acls": [dict(row) for row in table_acls],
        "column_acls": [dict(row) for row in column_acls], "default_acls": [dict(row) for row in default_acls],
        "schema_acls": [dict(row) for row in schema_acls], "nonpublic_owner_acls": [dict(row) for row in nonpublic_owner_acls]}


def _capture_shared(connection, restricted_roles):
    """NEW safe metadata appendix; no passwords, configs, options or data rows.

    Shared catalogs are not a global DDL lock and a database pg_dump does not
    reproduce their state. Caller must retain one transaction across both public
    reads and enforce global quiescence/shared pre-post evidence. No expected
    contents/counts, whitelist approval or cross-database connection occurs here.
    """
    roles = _roles(restricted_roles)
    role_flags = connection.fetch("""SELECT r.rolname,r.rolcanlogin,r.rolsuper,r.rolcreatedb,
        r.rolcreaterole,r.rolinherit,r.rolreplication,r.rolbypassrls,r.rolconnlimit,
        r.rolvaliduntil IS NOT NULL AS has_valid_until
        FROM pg_catalog.pg_roles r WHERE r.rolname=ANY($1::text[]) ORDER BY r.rolname""", roles)
    membership_edges = connection.fetch("""SELECT parent.rolname AS role,member.rolname AS member,
        pg_catalog.pg_get_userbyid(m.grantor) AS grantor,m.admin_option,m.inherit_option,m.set_option
        FROM pg_catalog.pg_auth_members m JOIN pg_catalog.pg_roles parent ON parent.oid=m.roleid
        JOIN pg_catalog.pg_roles member ON member.oid=m.member
        WHERE parent.rolname=ANY($1::text[]) OR member.rolname=ANY($1::text[])
        ORDER BY parent.rolname,member.rolname,grantor""", roles)
    # Count only: setconfig strings can contain secrets. Include current-db or
    # cluster-wide ALL-ROLES entries, which named-role-only filtering would miss.
    role_setting_counts = connection.fetch("""SELECT r.rolname AS role,s.setrole=0 AS all_roles,
        db.datname AS database_name,s.setdatabase=0 AS all_databases,count(*) AS setting_rows,
        sum(coalesce(cardinality(s.setconfig),0))::bigint AS setting_count
        FROM pg_catalog.pg_db_role_setting s LEFT JOIN pg_catalog.pg_roles r ON r.oid=s.setrole
        LEFT JOIN pg_catalog.pg_database db ON db.oid=s.setdatabase
        WHERE r.rolname=ANY($1::text[]) OR (s.setrole=0 AND (s.setdatabase=0 OR s.setdatabase=
            (SELECT oid FROM pg_catalog.pg_database WHERE datname=current_database())))
        GROUP BY r.rolname,s.setrole,db.datname,s.setdatabase
        ORDER BY all_roles,role,all_databases,database_name""", roles)
    database = connection.fetch("""SELECT d.datname AS database_name,d.oid::bigint AS database_oid,
        pg_catalog.pg_get_userbyid(d.datdba) AS owner,d.datallowconn,d.datconnlimit
        FROM pg_catalog.pg_database d WHERE d.datname=current_database()""")
    _require(len(database) == 1, "media_scan_catalog_shared_shape")
    database_acls = connection.fetch("""SELECT CASE WHEN a.grantee=0 THEN 'PUBLIC'
        ELSE pg_catalog.pg_get_userbyid(a.grantee) END AS grantee,
        pg_catalog.pg_get_userbyid(a.grantor) AS grantor,a.privilege_type,a.is_grantable
        FROM pg_catalog.pg_database d,
        LATERAL pg_catalog.aclexplode(coalesce(d.datacl,pg_catalog.acldefault('d',d.datdba))) a
        WHERE d.datname=current_database() ORDER BY grantee,a.privilege_type,grantor""")
    database_privileges = connection.fetch("""SELECT r.rolname AS role,p.privilege,
        pg_catalog.has_database_privilege(r.oid,d.oid,p.privilege) AS allowed
        FROM pg_catalog.pg_roles r CROSS JOIN pg_catalog.pg_database d
        CROSS JOIN unnest(ARRAY['CONNECT','CREATE','TEMP']) p(privilege)
        WHERE r.rolname=ANY($1::text[]) AND d.datname=current_database()
        ORDER BY r.rolname,p.privilege""", roles)
    # Shared dependency counts identify foreign-db ownership without describing
    # or connecting to any foreign object/database. No object payload is read.
    global_ownership = connection.fetch("""SELECT r.rolname AS role,d.dbid::bigint AS database_oid,
        db.datname AS database_name,d.dbid=0 AS shared_object,
        n.nspname||'.'||c.relname AS dependency_class,count(*) AS owned_objects
        FROM pg_catalog.pg_shdepend d JOIN pg_catalog.pg_roles r ON r.oid=d.refobjid
        LEFT JOIN pg_catalog.pg_database db ON db.oid=d.dbid
        JOIN pg_catalog.pg_class c ON c.oid=d.classid JOIN pg_catalog.pg_namespace n ON n.oid=c.relnamespace
        WHERE d.refclassid='pg_catalog.pg_authid'::regclass AND d.deptype='o' AND r.rolname=ANY($1::text[])
        GROUP BY r.rolname,d.dbid,db.datname,n.nspname,c.relname
        ORDER BY r.rolname,d.dbid,n.nspname,c.relname""", roles)
    # Explicit system-function ACLs include PUBLIC. NULL default builtin ACLs
    # are not all materialized here: user-schema effective matrices plus this
    # actual explicit/system-definer evidence have distinct documented scope.
    # No system function is invoked; only its safe header/source hashes are read.
    system_acls = connection.fetch("""SELECT n.nspname AS schema,p.proname,
        pg_catalog.pg_get_function_identity_arguments(p.oid) AS identity_arguments,
        pg_catalog.pg_get_userbyid(p.proowner) AS owner,
        CASE WHEN a.grantee=0 THEN 'PUBLIC' ELSE pg_catalog.pg_get_userbyid(a.grantee) END AS grantee,
        pg_catalog.pg_get_userbyid(a.grantor) AS grantor,a.privilege_type,a.is_grantable
        FROM pg_catalog.pg_proc p JOIN pg_catalog.pg_namespace n ON n.oid=p.pronamespace,
        LATERAL pg_catalog.aclexplode(p.proacl) a
        WHERE (n.nspname IN('pg_catalog','information_schema') OR n.nspname LIKE 'pg_toast%')
            AND (a.grantee=0 OR a.grantee=
            ANY(ARRAY(SELECT oid FROM pg_catalog.pg_roles WHERE rolname=ANY($1::text[]))))
        ORDER BY n.nspname,p.proname,identity_arguments,grantee,a.privilege_type,grantor""", roles)
    # Function settings are represented by count/hash too: do not expose an
    # arbitrary system function's GUC strings as a supposedly safe appendix.
    system_definers = connection.fetch("""SELECT n.nspname AS schema,p.proname,
        pg_catalog.pg_get_function_identity_arguments(p.oid) AS identity_arguments,p.prosecdef,
        p.prokind::text AS kind,p.proconfig IS NOT NULL AS has_settings,
        coalesce(cardinality(p.proconfig),0) AS config_entries,
        pg_catalog.encode(pg_catalog.sha256(pg_catalog.convert_to(
            coalesce(to_jsonb(p.proconfig),'null'::jsonb)::text,'UTF8')),'hex') AS config_sha256,
        pg_catalog.pg_get_userbyid(p.proowner) AS owner,
        l.lanname AS language,rn.nspname||'.'||rt.typname AS return_type_identity,
        pg_catalog.encode(pg_catalog.sha256(pg_catalog.convert_to(p.prosrc,'UTF8')),'hex') AS source_sha256
        FROM pg_catalog.pg_proc p JOIN pg_catalog.pg_namespace n ON n.oid=p.pronamespace
        JOIN pg_catalog.pg_language l ON l.oid=p.prolang JOIN pg_catalog.pg_type rt ON rt.oid=p.prorettype
        JOIN pg_catalog.pg_namespace rn ON rn.oid=rt.typnamespace
        WHERE (n.nspname IN('pg_catalog','information_schema') OR n.nspname LIKE 'pg_toast%') AND p.prosecdef
        ORDER BY n.nspname,p.proname,identity_arguments""")
    # NEW second-draft closure: user-schema matrices exclude precisely these
    # namespaces. Include default/PUBLIC raw grants and effective rights across
    # all fixed roles, rather than assuming every system schema is safe.
    system_schema_acls = connection.fetch("""SELECT n.nspname AS schema,
        pg_catalog.pg_get_userbyid(n.nspowner) AS owner,
        CASE WHEN a.grantee=0 THEN 'PUBLIC' ELSE pg_catalog.pg_get_userbyid(a.grantee) END AS grantee,
        pg_catalog.pg_get_userbyid(a.grantor) AS grantor,a.privilege_type,a.is_grantable
        FROM pg_catalog.pg_namespace n,
        LATERAL pg_catalog.aclexplode(coalesce(n.nspacl,pg_catalog.acldefault('n',n.nspowner))) a
        WHERE n.nspname IN('pg_catalog','information_schema') OR n.nspname LIKE 'pg_toast%'
        ORDER BY n.nspname,grantee,a.privilege_type,grantor""")
    system_schema_privileges = connection.fetch("""SELECT r.rolname AS role,n.nspname AS schema,
        pg_catalog.has_schema_privilege(r.oid,n.oid,'CREATE') AS can_create,
        pg_catalog.has_schema_privilege(r.oid,n.oid,'USAGE') AS can_use
        FROM pg_catalog.pg_roles r CROSS JOIN pg_catalog.pg_namespace n
        WHERE r.rolname=ANY($1::text[]) AND
            (n.nspname IN('pg_catalog','information_schema') OR n.nspname LIKE 'pg_toast%')
        ORDER BY r.rolname,n.nspname""", roles)
    return {"role_flags": [dict(row) for row in role_flags],
        "membership_edges": [dict(row) for row in membership_edges],
        "role_setting_counts": [dict(row) for row in role_setting_counts],
        "database_scope": {"database": dict(database[0]), "acls": [dict(row) for row in database_acls],
            "privileges": [dict(row) for row in database_privileges]},
        "global_ownership": [dict(row) for row in global_ownership],
        "system_functions": {"acls": [dict(row) for row in system_acls],
            "definers": [dict(row) for row in system_definers],
            "schema_acls": [dict(row) for row in system_schema_acls],
            "schema_privileges": [dict(row) for row in system_schema_privileges]}}


def _collect(reader, restricted_roles, capture, groups):
    try:
        _roles(restricted_roles)  # Refuse invalid role input before any query.
        actual = capture(reader, restricted_roles)
        _require(type(actual) is dict and set(actual) == groups, "media_scan_catalog_group_shape")
        return actual
    except CatalogQueryError:
        raise
    except Exception:
        # Caller cancellation (BaseException) remains owned by the caller.
        raise CatalogQueryError() from None


def collect_local(reader, restricted_roles):
    """Read31 raw local families, preserving the actual observed schema head."""
    return _collect(reader, restricted_roles, _capture_catalogue, CATALOGUE_GROUPS)


def collect_shared(reader, restricted_roles):
    """Read six raw shared metadata families without connecting elsewhere."""
    return _collect(reader, restricted_roles, _capture_shared, SHARED_GROUPS)
