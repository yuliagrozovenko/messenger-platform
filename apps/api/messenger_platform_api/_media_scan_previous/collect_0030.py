"""Locked RW/RC0030 catalogue preflight for a future additive0031 cutover.

The schema-only queries preserve the reviewed0030 collector semantics. The
caller owns the active transaction, exact database, writer/DDL quiescence,
original command budget and all twenty cutover locks. No transaction control,
settings, locks, source-row writes or connection creation occurs here.

assert_previous_catalog uses the packaged frozen0030 pure validator, approved
independent0028/0029/0030 catalogues and bounded Boolean parser. Runtime imports
need no scripts directory, mutable application SQL, model or generated pin.
The lower-level callback API exists for explicit trusted qualification only.

INTEGRATION_APPROVED remains false for the prospective0031 migration. Importing
this module does not install/activate schema31 or admit any scanner worker.
"""

import re

from sqlalchemy.exc import SQLAlchemyError


__all__ = ["PreviousCatalogError", "assert_previous_catalog", "collect_previous_catalog", "verify_previous_catalog"]
INTEGRATION_APPROVED = False
COLLECTOR_SOURCE_SHA256 = "cf17662b1284f80d067650e3cd6a6da446db3f6bbef6a286ccc8d519ba7c2ee0"
OWNER = "messenger_media_storage_owner"
MAINTENANCE = "messenger_media_maintenance"
SUPERVISOR = "messenger_media_supervisor"
PRINCIPALS = (OWNER, MAINTENANCE, SUPERVISOR)
OLD_TABLES = ("media_resource_usage", "inbox_storage_births", "inbox_storage_receipt_charges", "storage_cleanup_transitions")
MEDIA_TABLES = ("media_uploads", "media_blobs", "media_scan_jobs", "media_metadata_slots",
    "media_storage_admissions", "media_storage_allocations", "media_storage_measurements", "media_source_usage",
    "media_tenant_usage", "media_account_usage", "media_receive_controls", "media_receive_sessions")
PROCESS_TABLES = ("media_process_domain", "media_process_owners", "media_receive_ownership")
TABLES = (*OLD_TABLES, *MEDIA_TABLES, *PROCESS_TABLES)
CODECS = ("storage_json_quote_v1", "storage_json_walk_v1", "storage_canonical_json_v1", "inbox_change_metadata_v1")
_CUTOVER_LOCKS = ("messenger_accounts", *TABLES)
_GROUPS = frozenset("""schema_head tables functions triggers policies constraints indexes columns
privileges column_privileges function_privileges role_state function_acls table_acls column_acls
default_acls schema_acls nonpublic_owner_acls principal_table_privileges principal_column_privileges
principal_function_privileges principal_schema_privileges principal_default_acls principal_object_acls
principal_ownership revision_protections table_storage parameter_acls ownership_boundary
principal_sequence_privileges principal_extra_acls""".split())
_COUNTS = ("tables", "functions", "triggers", "policies", "constraints", "indexes", "columns")
_NAME = re.compile(r"[a-z_][a-z0-9_]{0,62}\Z", re.ASCII)


class PreviousCatalogError(ValueError):
    """Fixed code only; never interpolate SQL, database/role names or row values."""


def _require(condition, code):
    if condition is not True:
        raise PreviousCatalogError(code)


def _roles(restricted_roles):
    # Frozen collector's literal role expansion; scanner is intentionally absent
    # from a genuine PRE-DDL0030 catalogue.
    _require(type(restricted_roles) in (list, tuple), "media_checker_roles_invalid")
    roles = [*restricted_roles, "messenger_inbox_maintenance", "messenger_inbox_realtime_maintenance", *PRINCIPALS]
    _require(len(restricted_roles) == 4 and restricted_roles[0] == "messenger_runtime"
        and all(type(role) is str and re.fullmatch(r"[a-z_][a-z0-9_]{0,62}", role) for role in roles)
        and len(roles) == len(set(roles)), "media_checker_roles_invalid")
    return roles


class _DriverReader:
    """Sync SQLAlchemy+asyncpg reader, not an asyncpg transaction-state proxy.

    exec_driver_sql deliberately retains numeric-dollar binds and their exact
    repeated positions/type casts. SQL text never interpolates caller values.
    This adapter is limited to the actual Alembic postgresql+asyncpg dialect;
    other dialects fail before any catalogue query. No placeholder rewriting.
    """

    __slots__ = ("connection",)

    def __init__(self, connection):
        self.connection = connection

    def fetch(self, statement, *parameters):
        result = self.connection.exec_driver_sql(statement, tuple(parameters))
        try:
            return [dict(row) for row in result.mappings().all()]
        finally:
            result.close()

    def fetchval(self, statement, *parameters):
        result = self.connection.exec_driver_sql(statement, tuple(parameters))
        try:
            row = result.first()
            return None if row is None else row[0]
        finally:
            result.close()


def _scope(connection, reader, administrator, expected_database, transaction):
    _require(connection.in_transaction() is True and connection.get_transaction() is transaction
        and transaction.is_active is True, "media_scan_previous_transaction_required")
    rows = reader.fetch("""SELECT current_database() AS database_name,current_user::text AS administrator,
        pg_backend_pid() AS backend_pid,current_setting('transaction_isolation') AS isolation,
        current_setting('transaction_read_only') AS read_only,current_schemas(true) AS schemas,
        pg_current_xact_id()::text AS transaction_id,
        (SELECT oid::bigint FROM pg_catalog.pg_database WHERE datname=current_database()) AS database_oid,
        (SELECT setting::bigint FROM pg_catalog.pg_settings WHERE name='statement_timeout') AS statement_ms,
        (SELECT setting::bigint FROM pg_catalog.pg_settings WHERE name='lock_timeout') AS lock_ms""")
    _require(len(rows) == 1, "media_scan_previous_scope")
    scope = rows[0]
    _require(scope["administrator"] == administrator and scope["database_name"] == expected_database
        and scope["isolation"] == "read committed" and scope["read_only"] == "off"
        and scope["schemas"] == ["pg_catalog", "public"]
        and type(scope["transaction_id"]) is str and re.fullmatch(r"[1-9][0-9]{0,19}", scope["transaction_id"]) is not None
        and 1 <= int(scope["transaction_id"]) <= 18446744073709551615
        and type(scope["backend_pid"]) is int and scope["backend_pid"] > 0
        and type(scope["database_oid"]) is int and 1 <= scope["database_oid"] <= 4294967295
        and type(scope["statement_ms"]) is int and 1 <= scope["statement_ms"] <= 15000
        and type(scope["lock_ms"]) is int and 1 <= scope["lock_ms"] <= min(5000, scope["statement_ms"]),
        "media_scan_previous_scope")
    locks = reader.fetch("""SELECT DISTINCT c.relname FROM pg_catalog.pg_locks l
        JOIN pg_catalog.pg_class c ON c.oid=l.relation
        JOIN pg_catalog.pg_namespace n ON n.oid=c.relnamespace
        WHERE l.pid=pg_backend_pid() AND l.locktype='relation' AND l.granted
        AND l.mode='AccessExclusiveLock' AND n.nspname='public' AND c.relname=ANY($1::text[])
        ORDER BY c.relname""", _CUTOVER_LOCKS)
    _require({row["relname"] for row in locks} == set(_CUTOVER_LOCKS), "media_scan_previous_cutover_locks_required")
    return scope


def _collect_previous_catalog(connection, restricted_roles, *, administrator, expected_database):
    """Read actual31-group0030 catalogue in the caller's locked RW/RC transaction.

    This performs collection only, not pin validation or source arithmetic. No
    source rows, process verifiers, native identities or payloads leave SQL.
    """
    try:
        roles = _roles(restricted_roles)
        _require(type(administrator) is str and _NAME.fullmatch(administrator) is not None
            and administrator not in roles and type(expected_database) is str
            and _NAME.fullmatch(expected_database) is not None, "media_scan_previous_arguments")
        _require(connection.dialect.name == "postgresql" and connection.dialect.driver == "asyncpg"
            and connection.dialect.paramstyle == "numeric_dollar", "media_scan_previous_dialect")
        _require(connection.in_transaction() is True, "media_scan_previous_transaction_required")
        transaction = connection.get_transaction()
        reader = _DriverReader(connection)
        before = _scope(connection, reader, administrator, expected_database, transaction)
        actual = _capture_groups(reader, restricted_roles)
        _require(type(actual) is dict and set(actual) == _GROUPS and actual["schema_head"] == "0030",
            "media_scan_previous_catalog_shape")
        after = _scope(connection, reader, administrator, expected_database, transaction)
        _require(before == after, "media_scan_previous_scope_changed")
        heads = reader.fetch("SELECT version_num FROM public.alembic_version ORDER BY version_num")
        _require(heads == [{"version_num": "0030"}], "media_process_catalog_schema_head")
        return actual, before, transaction
    except PreviousCatalogError:
        raise
    except SQLAlchemyError:
        raise PreviousCatalogError("media_scan_previous_catalog_sql") from None
    except (AttributeError, KeyError, TypeError, ValueError, OverflowError, RecursionError):
        raise PreviousCatalogError("media_scan_previous_catalog_shape") from None


def collect_previous_catalog(connection, restricted_roles, *, administrator, expected_database):
    """Collect the real31 groups; retain no private transaction metadata in output."""
    actual, _, _ = _collect_previous_catalog(connection, restricted_roles,
        administrator=administrator, expected_database=expected_database)
    return actual


def verify_previous_catalog(connection, restricted_roles, *, administrator, expected_database,
                            validate_catalog, normalize_check, maintenance_login=False):
    """Invoke the caller's trusted frozen pure0030 validator on all actual groups.

    validate_catalog must be the reviewed public validate_storage_protections
    callback, packaged with its genuine independent approved literal catalogues.
    There is no permissive default/import fallback or generated expected pin.
    Its fixed validation errors propagate unchanged; SQL failures stay sanitized.
    """
    _require(callable(validate_catalog) and callable(normalize_check) and type(maintenance_login) is bool,
        "media_scan_previous_validator_required")
    actual, before, transaction = _collect_previous_catalog(connection, restricted_roles, administrator=administrator,
        expected_database=expected_database)
    try:
        summary = validate_catalog(actual, administrator, restricted_roles,
            normalize_check=normalize_check, maintenance_login=maintenance_login)
    finally:
        # PostgreSQL top-level xid8 remains stable across legitimate savepoints.
        # A raw COMMIT/BEGIN can retain the SQLAlchemy RootTransaction object;
        # the server XID catches that, even if the callback reacquires all locks.
        try:
            after = _scope(connection, _DriverReader(connection), administrator, expected_database, transaction)
            _require(before == after, "media_scan_previous_scope_changed")
        except PreviousCatalogError:
            raise
        except SQLAlchemyError:
            raise PreviousCatalogError("media_scan_previous_catalog_sql") from None
        except (AttributeError, KeyError, TypeError, ValueError, OverflowError, RecursionError):
            raise PreviousCatalogError("media_scan_previous_catalog_shape") from None
    _require(type(summary) is dict and set(summary) == {"schema_head", *_COUNTS, "maintenance_login", "supervisor_login"}
        and summary["schema_head"] == "0030" and summary["tables"] == 19 and summary["functions"] == 59
        and all(type(summary[name]) is int and summary[name] > 0 for name in _COUNTS)
        and summary["maintenance_login"] is maintenance_login and summary["supervisor_login"] is False,
        "media_scan_previous_validator_result")
    return summary


def _capture_groups(connection, restricted_roles):
    """Copied literal collector body; RW/RC/cutover scope is checked by caller.

    Unlike the frozen RO public wrapper, this NEW migration-local function makes
    no stable-RO-snapshot assertion. All reads remain on the same locked caller
    transaction and return the real previous head, never a synthetic one.
    """
    revisions = connection.fetch("SELECT version_num FROM public.alembic_version ORDER BY version_num")
    _require(len(revisions) == 1 and revisions[0]["version_num"] == "0030", "media_process_catalog_schema_head")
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
    core["principal_default_acls"] = [dict(row) for row in connection.fetch("""SELECT pg_get_userbyid(d.defaclrole) AS owner,
        n.nspname AS schema,d.defaclobjtype::text AS object_type,CASE WHEN a.grantee=0 THEN 'PUBLIC' ELSE pg_get_userbyid(a.grantee) END AS grantee,
        pg_get_userbyid(a.grantor) AS grantor,a.privilege_type,a.is_grantable FROM pg_default_acl d
        LEFT JOIN pg_namespace n ON n.oid=d.defaclnamespace CROSS JOIN LATERAL aclexplode(d.defaclacl) a
        WHERE d.defaclrole=ANY(ARRAY(SELECT oid FROM pg_roles WHERE rolname=ANY($1::text[])))
        OR a.grantee=ANY(ARRAY(SELECT oid FROM pg_roles WHERE rolname=ANY($1::text[])))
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
    core["principal_extra_acls"] = [dict(row) for row in connection.fetch("""WITH grants AS(
        SELECT 'language'::text AS kind,c.lanname::text AS object,a.* FROM pg_language c,LATERAL aclexplode(c.lanacl) a
        UNION ALL SELECT 'tablespace',c.spcname::text,a.* FROM pg_tablespace c,LATERAL aclexplode(c.spcacl) a
        UNION ALL SELECT 'foreign_server',c.srvname::text,a.* FROM pg_foreign_server c,LATERAL aclexplode(c.srvacl) a
        UNION ALL SELECT 'foreign_data_wrapper',c.fdwname::text,a.* FROM pg_foreign_data_wrapper c,LATERAL aclexplode(c.fdwacl) a
        UNION ALL SELECT 'large_object',c.oid::text,a.* FROM pg_largeobject_metadata c,LATERAL aclexplode(c.lomacl) a)
        SELECT kind,object,pg_get_userbyid(grantee) AS grantee,pg_get_userbyid(grantor) AS grantor,
            privilege_type,is_grantable FROM grants
        WHERE grantee=ANY(ARRAY(SELECT oid FROM pg_roles WHERE rolname=ANY($1::text[])))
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
    _require(present == len(TABLES), "media_schema_incomplete")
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
    policies = connection.fetch("""SELECT tablename,policyname,permissive,roles,cmd,qual,with_check
        FROM pg_policies WHERE schemaname='public' AND ($1=ANY(roles::text[]) OR tablename=ANY($2::text[]))
        ORDER BY tablename,policyname""", OWNER, TABLES)
    constraints = connection.fetch("""SELECT c.relname,k.conname,k.contype::text AS kind,
        k.condeferrable,k.condeferred,k.convalidated,pg_get_constraintdef(k.oid) AS definition,
        rn.nspname AS referenced_schema,reference.relname AS referenced_table
        FROM pg_constraint k JOIN pg_class c ON c.oid=k.conrelid LEFT JOIN pg_class reference ON reference.oid=k.confrelid
        LEFT JOIN pg_namespace rn ON rn.oid=reference.relnamespace WHERE c.relnamespace='public'::regnamespace
        AND c.relname=ANY($1::text[]) AND k.contype<>'t' ORDER BY c.relname,k.conname""", TABLES)
    indexes = connection.fetch("""SELECT tablename,indexname,indexdef FROM pg_indexes
        WHERE schemaname='public' AND (tablename=ANY($1::text[]) OR indexname LIKE 'uq_inbox_storage_%')
        ORDER BY tablename,indexname""", TABLES)
    columns = connection.fetch("""SELECT c.relname,a.attname,a.attnum,a.attnotnull,
        format_type(a.atttypid,a.atttypmod) AS datatype,a.attgenerated::text AS generated,
        pg_get_expr(d.adbin,d.adrelid) AS default_expression FROM pg_class c JOIN pg_attribute a ON a.attrelid=c.oid
        LEFT JOIN pg_attrdef d ON d.adrelid=c.oid AND d.adnum=a.attnum
        WHERE c.relnamespace='public'::regnamespace AND c.relname=ANY($1::text[])
        AND a.attnum>0 AND NOT a.attisdropped ORDER BY c.relname,a.attnum""", TABLES)
    privileges = connection.fetch("""SELECT r.rolname AS role,c.relname AS table,p.privilege,
        CASE WHEN c.relkind IN('r','p') THEN has_table_privilege(r.oid,c.oid,p.privilege) ELSE false END AS allowed
        FROM pg_roles r CROSS JOIN pg_class c
        CROSS JOIN unnest(ARRAY['SELECT','INSERT','UPDATE','DELETE','TRUNCATE','REFERENCES','TRIGGER']) p(privilege)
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
    table_acls = connection.fetch("""SELECT c.relname,
        CASE WHEN a.grantee=0 THEN 'PUBLIC' ELSE pg_get_userbyid(a.grantee) END AS grantee,
        pg_get_userbyid(a.grantor) AS grantor,a.privilege_type,a.is_grantable FROM pg_class c,
        LATERAL aclexplode(COALESCE(c.relacl,acldefault('r',c.relowner))) a
        WHERE c.relnamespace='public'::regnamespace AND c.relkind IN ('r','p')
        AND (c.relname=ANY($1::text[]) OR a.grantee=$2::regrole::oid)
        ORDER BY c.relname,grantee,a.privilege_type""", TABLES, OWNER)
    column_acls = connection.fetch("""SELECT c.relname,b.attname,
        CASE WHEN a.grantee=0 THEN 'PUBLIC' ELSE pg_get_userbyid(a.grantee) END AS grantee,
        pg_get_userbyid(a.grantor) AS grantor,a.privilege_type,a.is_grantable FROM pg_class c
        JOIN pg_attribute b ON b.attrelid=c.oid,LATERAL aclexplode(b.attacl) a
        WHERE c.relnamespace='public'::regnamespace AND c.relkind IN ('r','p')
        AND (c.relname=ANY($1::text[]) OR a.grantee=$2::regrole::oid)
        ORDER BY c.relname,b.attnum,grantee,a.privilege_type""", TABLES, OWNER)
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


def assert_previous_catalog(connection, restricted_roles, *, administrator, expected_database,
                            maintenance_login=False):
    """Validate the real locked previous catalogue with the frozen local policy."""
    from .checks import canonical_check_definition
    from .validate_0030 import validate_storage_protections

    return verify_previous_catalog(connection, restricted_roles, administrator=administrator,
        expected_database=expected_database, validate_catalog=validate_storage_protections,
        normalize_check=canonical_check_definition, maintenance_login=maintenance_login)
