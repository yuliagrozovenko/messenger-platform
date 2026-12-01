"""Independent0028 catalog and retained-occupancy checks for owned restore targets.

Only schema metadata and aggregate counts leave these checks. Private source rows
are compared inside PostgreSQL, and every mutation probe is rolled back.
"""
from datetime import datetime, timedelta, timezone
import hashlib
import json
import re
from uuid import uuid4

import asyncpg
from inbox_storage_0028_catalog import (FUNCTION_DEFINITIONS, FUNCTION_INTERFACES,
    CONSTRAINTS as CONSTRAINT_PINS, TRIGGERS as TRIGGER_PINS, INDEXES as INDEX_PINS, COLUMNS as COLUMN_PINS)


OWNER = "messenger_media_storage_owner"
TABLES = ("media_resource_usage", "inbox_storage_births", "inbox_storage_receipt_charges", "storage_cleanup_transitions")
COUNTERS = ("notes", "revisions", "mentions", "markers", "labels", "saved_replies", "changes")
CODECS = ("storage_json_quote_v1", "storage_json_walk_v1", "storage_canonical_json_v1", "inbox_change_metadata_v1")
SOURCE_TABLES = ("inbox_notes", "inbox_note_revisions", "inbox_note_mentions", "inbox_read_markers",
    "inbox_mention_receipts", "inbox_labels", "inbox_saved_replies", "inbox_saved_reply_revisions", "inbox_changes")
SOURCE_READ_TABLES = (*SOURCE_TABLES, "inbox_resource_usage", "billing_subscriptions", "billing_periods")
AUTHORITY_FUNCTIONS = ("inbox_storage_prepare", "inbox_storage_charge", "inbox_storage_protected_guard",
    "inbox_storage_source_delta", "inbox_storage_equal_guard", "inbox_storage_parent_receipt_guard",
    "inbox_storage_receipt_guard", "inbox_storage_cleanup_guard")
RPC_SIGNATURES = ("public.inbox_storage_prepare(uuid)",
    "public.inbox_storage_charge(uuid,bigint,bigint,bigint,bigint,bigint,bigint,bigint,bigint,uuid)")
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


async def storage_protections(connection, restricted_roles):
    present = await connection.fetchval("""SELECT count(*) FROM pg_class WHERE relnamespace='public'::regnamespace
        AND relname=ANY($1::text[]) AND relkind='r'""", TABLES)
    if not present:
        return None
    assert present == len(TABLES), "Incomplete storage authority schema"
    roles = [*restricted_roles, "messenger_inbox_maintenance", "messenger_inbox_realtime_maintenance", OWNER]
    tables = await connection.fetch("""SELECT c.relname,r.rolname AS owner,c.relrowsecurity,c.relforcerowsecurity
        FROM pg_class c JOIN pg_roles r ON r.oid=c.relowner WHERE c.relnamespace='public'::regnamespace
        AND c.relname=ANY($1::text[]) ORDER BY c.relname""", TABLES)
    functions = await connection.fetch("""SELECT p.proname,p.prosecdef,p.provolatile::text AS volatility,
        p.proparallel::text AS parallel,p.proconfig,r.rolname AS owner,
        pg_get_function_identity_arguments(p.oid) AS identity_arguments,
        pg_get_function_result(p.oid) AS result_definition,l.lanname AS language,
        rn.nspname||'.'||rt.typname AS return_type_identity,
        ARRAY(SELECT tn.nspname||'.'||t.typname FROM unnest(p.proargtypes::oid[]) WITH ORDINALITY argument(type_id,position)
            JOIN pg_type t ON t.oid=argument.type_id JOIN pg_namespace tn ON tn.oid=t.typnamespace ORDER BY argument.position) AS argument_types,
        ARRAY(SELECT tn.nspname||'.'||t.typname FROM unnest(COALESCE(p.proallargtypes,p.proargtypes::oid[]))
            WITH ORDINALITY argument(type_id,position) JOIN pg_type t ON t.oid=argument.type_id
            JOIN pg_namespace tn ON tn.oid=t.typnamespace ORDER BY argument.position) AS all_argument_types,
        pg_get_functiondef(p.oid) AS definition,p.prosrc AS source,
        EXISTS (SELECT 1 FROM aclexplode(COALESCE(p.proacl,acldefault('f',p.proowner))) a
            WHERE a.grantee=0 AND a.privilege_type='EXECUTE') AS public_execute
        FROM pg_proc p JOIN pg_roles r ON r.oid=p.proowner JOIN pg_language l ON l.oid=p.prolang
        JOIN pg_type rt ON rt.oid=p.prorettype JOIN pg_namespace rn ON rn.oid=rt.typnamespace
        WHERE p.pronamespace='public'::regnamespace AND
        (p.proname LIKE 'inbox_storage_%' OR p.proname=ANY($1::text[]) OR r.rolname=$2)
        ORDER BY p.proname,identity_arguments""", CODECS, OWNER)
    triggers = await connection.fetch("""SELECT c.relname,t.tgname,t.tgenabled::text AS enabled,
        t.tgdeferrable,t.tginitdeferred,pg_get_triggerdef(t.oid) AS definition,
        p.proname AS function_name,n.nspname AS function_schema FROM pg_trigger t JOIN pg_class c ON c.oid=t.tgrelid
        JOIN pg_proc p ON p.oid=t.tgfoid JOIN pg_namespace n ON n.oid=p.pronamespace
        WHERE c.relnamespace='public'::regnamespace AND NOT t.tgisinternal
        AND (t.tgname LIKE 'inbox_storage_%' OR c.relname=ANY($1::text[])) ORDER BY c.relname,t.tgname""", TABLES)
    policies = await connection.fetch("""SELECT tablename,policyname,permissive,roles,cmd,qual,with_check
        FROM pg_policies WHERE schemaname='public' AND ($1=ANY(roles::text[]) OR tablename=ANY($2::text[]))
        ORDER BY tablename,policyname""", OWNER, TABLES)
    constraints = await connection.fetch("""SELECT c.relname,k.conname,k.contype::text AS kind,
        k.condeferrable,k.condeferred,k.convalidated,pg_get_constraintdef(k.oid) AS definition,
        rn.nspname AS referenced_schema,reference.relname AS referenced_table
        FROM pg_constraint k JOIN pg_class c ON c.oid=k.conrelid LEFT JOIN pg_class reference ON reference.oid=k.confrelid
        LEFT JOIN pg_namespace rn ON rn.oid=reference.relnamespace WHERE c.relnamespace='public'::regnamespace
        AND c.relname=ANY($1::text[]) AND k.contype<>'t' ORDER BY c.relname,k.conname""", TABLES)
    indexes = await connection.fetch("""SELECT tablename,indexname,indexdef FROM pg_indexes
        WHERE schemaname='public' AND (tablename=ANY($1::text[]) OR indexname LIKE 'uq_inbox_storage_%')
        ORDER BY tablename,indexname""", TABLES)
    columns = await connection.fetch("""SELECT c.relname,a.attname,a.attnum,a.attnotnull,
        format_type(a.atttypid,a.atttypmod) AS datatype,a.attgenerated::text AS generated,
        pg_get_expr(d.adbin,d.adrelid) AS default_expression FROM pg_class c JOIN pg_attribute a ON a.attrelid=c.oid
        LEFT JOIN pg_attrdef d ON d.adrelid=c.oid AND d.adnum=a.attnum
        WHERE c.relnamespace='public'::regnamespace AND c.relname=ANY($1::text[])
        AND a.attnum>0 AND NOT a.attisdropped ORDER BY c.relname,a.attnum""", TABLES)
    privileges = await connection.fetch("""SELECT r.rolname AS role,c.relname AS table,p.privilege,
        has_table_privilege(r.oid,c.oid,p.privilege) AS allowed FROM pg_roles r CROSS JOIN pg_class c
        CROSS JOIN unnest(ARRAY['SELECT','INSERT','UPDATE','DELETE','TRUNCATE','REFERENCES','TRIGGER']) p(privilege)
        WHERE r.rolname=ANY($1::text[]) AND c.relnamespace='public'::regnamespace AND c.relkind IN ('r','p')
        AND (r.rolname=$2 OR c.relname=ANY($3::text[])) ORDER BY r.rolname,c.relname,p.privilege""", roles, OWNER, TABLES)
    column_privileges = await connection.fetch("""SELECT r.rolname AS role,c.relname AS table,a.attname AS column,
        p.privilege,has_column_privilege(r.oid,c.oid,a.attnum,p.privilege) AS allowed
        FROM pg_roles r CROSS JOIN pg_class c JOIN pg_attribute a ON a.attrelid=c.oid
        CROSS JOIN unnest(ARRAY['SELECT','INSERT','UPDATE','REFERENCES']) p(privilege)
        WHERE r.rolname=ANY($1::text[]) AND c.relnamespace='public'::regnamespace AND c.relkind IN ('r','p')
        AND a.attnum>0 AND NOT a.attisdropped AND (r.rolname=$2 OR c.relname=ANY($3::text[]))
        ORDER BY r.rolname,c.relname,a.attnum,p.privilege""", roles, OWNER, TABLES)
    function_privileges = await connection.fetch("""SELECT r.rolname AS role,p.proname,
        pg_get_function_identity_arguments(p.oid) AS identity_arguments,
        has_function_privilege(r.oid,p.oid,'EXECUTE') AS allowed FROM pg_roles r CROSS JOIN pg_proc p
        JOIN pg_roles o ON o.oid=p.proowner WHERE r.rolname=ANY($1::text[]) AND p.pronamespace='public'::regnamespace
        AND (p.proname LIKE 'inbox_storage_%' OR p.proname=ANY($2::text[]) OR o.rolname=$3)
        ORDER BY r.rolname,p.proname,identity_arguments""", roles, CODECS, OWNER)
    role_state = await connection.fetch("""SELECT rolname,rolcanlogin,rolsuper,rolcreatedb,rolcreaterole,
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
    function_acls = await connection.fetch("""SELECT p.proname,pg_get_function_identity_arguments(p.oid) AS identity_arguments,
        CASE WHEN a.grantee=0 THEN 'PUBLIC' ELSE pg_get_userbyid(a.grantee) END AS grantee,
        pg_get_userbyid(a.grantor) AS grantor,a.privilege_type,a.is_grantable FROM pg_proc p
        JOIN pg_roles o ON o.oid=p.proowner,
        LATERAL aclexplode(COALESCE(p.proacl,acldefault('f',p.proowner))) a
        WHERE p.pronamespace='public'::regnamespace AND (p.proname LIKE 'inbox_storage_%'
            OR p.proname=ANY($1::text[]) OR o.rolname=$2)
        ORDER BY p.proname,identity_arguments,grantee,a.privilege_type""", CODECS, OWNER)
    table_acls = await connection.fetch("""SELECT c.relname,
        CASE WHEN a.grantee=0 THEN 'PUBLIC' ELSE pg_get_userbyid(a.grantee) END AS grantee,
        pg_get_userbyid(a.grantor) AS grantor,a.privilege_type,a.is_grantable FROM pg_class c,
        LATERAL aclexplode(COALESCE(c.relacl,acldefault('r',c.relowner))) a
        WHERE c.relnamespace='public'::regnamespace AND c.relkind IN ('r','p')
        AND (c.relname=ANY($1::text[]) OR a.grantee=$2::regrole::oid)
        ORDER BY c.relname,grantee,a.privilege_type""", TABLES, OWNER)
    column_acls = await connection.fetch("""SELECT c.relname,b.attname,
        CASE WHEN a.grantee=0 THEN 'PUBLIC' ELSE pg_get_userbyid(a.grantee) END AS grantee,
        pg_get_userbyid(a.grantor) AS grantor,a.privilege_type,a.is_grantable FROM pg_class c
        JOIN pg_attribute b ON b.attrelid=c.oid,LATERAL aclexplode(b.attacl) a
        WHERE c.relnamespace='public'::regnamespace AND c.relkind IN ('r','p')
        AND (c.relname=ANY($1::text[]) OR a.grantee=$2::regrole::oid)
        ORDER BY c.relname,b.attnum,grantee,a.privilege_type""", TABLES, OWNER)
    default_acls = await connection.fetch("""SELECT pg_get_userbyid(d.defaclrole) AS owner,
        n.nspname AS schema,d.defaclobjtype::text AS object_type,
        CASE WHEN a.grantee=0 THEN 'PUBLIC' ELSE pg_get_userbyid(a.grantee) END AS grantee,
        a.privilege_type,a.is_grantable FROM pg_default_acl d LEFT JOIN pg_namespace n ON n.oid=d.defaclnamespace,
        LATERAL aclexplode(d.defaclacl) a WHERE d.defaclrole=$1::regrole::oid OR a.grantee=$1::regrole::oid
        ORDER BY owner,schema,object_type,grantee,a.privilege_type""", OWNER)
    schema_acls = await connection.fetch("""SELECT n.nspname,pg_get_userbyid(a.grantor) AS grantor,
        a.privilege_type,a.is_grantable FROM pg_namespace n,LATERAL aclexplode(n.nspacl) a
        WHERE a.grantee=$1::regrole::oid ORDER BY n.nspname,a.privilege_type""", OWNER)
    nonpublic_owner_acls = await connection.fetch("""SELECT 'table'::text AS kind,n.nspname,c.relname AS object,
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


def validate_storage_protections(actual, administrator, restricted_roles, *, normalize_check):
    assert actual is not None
    roles = [*restricted_roles, "messenger_inbox_maintenance", "messenger_inbox_realtime_maintenance", OWNER]
    assert len(roles) == len(set(roles)) and administrator not in roles
    assert len(actual["tables"]) == 4 and {row["relname"] for row in actual["tables"]} == set(TABLES)
    assert all(row["owner"] == administrator and row["relrowsecurity"] and row["relforcerowsecurity"] for row in actual["tables"])
    expected_functions = {*CODECS, *AUTHORITY_FUNCTIONS}
    assert len(actual["functions"]) == 12 and {row["proname"] for row in actual["functions"]} == expected_functions
    for row in actual["functions"]:
        invoker = row["proname"] in {*CODECS, "inbox_storage_protected_guard"}
        assert row["prosecdef"] is not invoker and row["owner"] == OWNER and not row["public_execute"]
        assert row["proconfig"] == ["search_path=pg_catalog"] and row["language"] == "plpgsql"
        assert row["volatility"] == ("i" if row["proname"] in CODECS else "v")
        assert row["parallel"] == ("s" if row["proname"] in CODECS else "u")
        assert not re.search(r"\bEXECUTE\b|\bpg_temp\b", row["definition"], re.IGNORECASE)
        body = re.search(r"\bAS\s+(\$[A-Za-z0-9_]*\$)(.*?)\1", row["definition"], re.IGNORECASE | re.DOTALL)
        assert body and body.group(2) == row["source"]
        assert hashlib.sha256(row["source"].encode("utf-8")).hexdigest() == FUNCTION_BODY_HASHES[row["proname"]]
        assert hashlib.sha256(row["definition"].encode("utf-8")).hexdigest() == FUNCTION_DEFINITIONS[row["proname"]]
        assert (row["identity_arguments"], row["result_definition"]) == FUNCTION_INTERFACES[row["proname"]]
        arguments = {"storage_json_quote_v1": ["pg_catalog.text", "pg_catalog.int4"],
            "storage_json_walk_v1": ["pg_catalog.jsonb", "pg_catalog.int4", "pg_catalog.int4", "pg_catalog.int4"],
            "storage_canonical_json_v1": ["pg_catalog.jsonb"], "inbox_change_metadata_v1": ["public.inbox_changes"],
            "inbox_storage_prepare": ["pg_catalog.uuid"],
            "inbox_storage_charge": ["pg_catalog.uuid"] + ["pg_catalog.int8"] * 8 + ["pg_catalog.uuid"]}.get(row["proname"], [])
        assert row["argument_types"] == arguments
        assert row["all_argument_types"] == arguments + (["pg_catalog.text", "pg_catalog.int4", "pg_catalog.int4"]
            if row["proname"] == "storage_json_walk_v1" else [])
        expected_return = ("public.inbox_resource_usage" if row["proname"] in AUTHORITY_FUNCTIONS[:2]
            else "pg_catalog.trigger" if row["proname"] in AUTHORITY_FUNCTIONS
            else "pg_catalog.record" if row["proname"] == "storage_json_walk_v1"
            else "pg_catalog.bytea" if row["proname"] == "inbox_change_metadata_v1" else "pg_catalog.text")
        assert row["return_type_identity"] == expected_return
    expected_triggers = {
        *((table, "inbox_storage_protected_guard") for table in TABLES),
        *((table, "inbox_storage_source_delta") for table in SOURCE_TABLES),
        *((table, "inbox_storage_equal_guard") for table in (*SOURCE_TABLES, "inbox_resource_usage", "media_resource_usage")),
        *((table, "inbox_storage_parent_receipt_guard") for table in ("inbox_notes", "inbox_labels", "inbox_saved_replies")),
        ("inbox_storage_receipt_charges", "inbox_storage_receipt_guard"),
        ("storage_cleanup_transitions", "inbox_storage_cleanup_guard"),
    }
    assert len(actual["triggers"]) == len(expected_triggers)
    assert {(row["relname"], row["tgname"]) for row in actual["triggers"]} == expected_triggers
    for row in actual["triggers"]:
        deferred = row["tgname"] not in {"inbox_storage_protected_guard", "inbox_storage_source_delta"}
        assert row["enabled"] == "O" and row["tgdeferrable"] is deferred and row["tginitdeferred"] is deferred
        assert row["function_name"] == row["tgname"]
        assert row["function_schema"] == "public"
        key = row["relname"] + ":" + row["tgname"]
        assert hashlib.sha256(row["definition"].encode("utf-8")).hexdigest() == TRIGGER_PINS[key]
    expected_policy_tables = {*TABLES, *SOURCE_READ_TABLES}
    assert len(actual["policies"]) == len(expected_policy_tables)
    assert {row["tablename"] for row in actual["policies"]} == expected_policy_tables
    for row in actual["policies"]:
        assert row["policyname"] == "inbox_storage_owner" and row["roles"] == [OWNER]
        assert row["cmd"] == "ALL" and row["permissive"] == "PERMISSIVE"
        assert row["qual"] == row["with_check"] == "true"
    assert len(actual["role_state"]) == len(roles) and {row["rolname"] for row in actual["role_state"]} == set(roles)
    for row in actual["role_state"]:
        assert not any(row[key] for key in ("rolsuper", "rolcreatedb", "rolcreaterole", "rolinherit", "rolreplication",
            "rolbypassrls", "member_of_role", "has_members", "owns_table", "owns_namespace", "owns_database",
            "owns_foreign_function", "owns_default_acl", "schema_create"))
        if row["rolname"] == OWNER:
            assert not row["rolcanlogin"]
    nonowner_rows = [row for row in actual["privileges"] if row["role"] != OWNER]
    expected_nonowner = {(role, table, privilege) for role in roles if role != OWNER for table in TABLES
        for privilege in ("SELECT", "INSERT", "UPDATE", "DELETE", "TRUNCATE", "REFERENCES", "TRIGGER")}
    assert len(nonowner_rows) == len(expected_nonowner)
    assert {(row["role"], row["table"], row["privilege"]) for row in nonowner_rows} == expected_nonowner
    owner_rows = [row for row in actual["privileges"] if row["role"] == OWNER]
    owner_tables = {row["table"] for row in owner_rows}
    assert expected_policy_tables <= owner_tables and len(owner_rows) == len(owner_tables) * 7
    assert len({(row["table"], row["privilege"]) for row in owner_rows}) == len(owner_rows)
    for row in actual["privileges"]:
        allowed = row["role"] == OWNER and (
            row["privilege"] == "SELECT" and row["table"] in expected_policy_tables
            or row["privilege"] == "INSERT" and row["table"] in {*TABLES, "inbox_resource_usage"}
            or row["privilege"] == "UPDATE" and row["table"] in TABLES)
        assert row["allowed"] is allowed
    for row in actual["column_privileges"]:
        allowed = row["role"] == OWNER and (
            row["privilege"] == "SELECT" and row["table"] in expected_policy_tables
            or row["privilege"] == "INSERT" and row["table"] in {*TABLES, "inbox_resource_usage"}
            or row["privilege"] == "UPDATE" and (row["table"] in TABLES
                or row["table"] == "inbox_resource_usage" and row["column"] in {"retained_content_bytes", *COUNTERS, "updated_at"}
                or row["table"] in {"billing_subscriptions", "billing_periods"} and row["column"] == "id"))
        assert row["allowed"] is allowed
    assert actual["column_privileges"] and {row["role"] for row in actual["column_privileges"]} == set(roles)
    assert all(any(row["role"] == role and row["table"] == table for row in actual["column_privileges"])
        for role in roles for table in TABLES)
    assert len(actual["function_privileges"]) == len(roles) * 12
    for row in actual["function_privileges"]:
        allowed = row["role"] == OWNER or row["role"] == restricted_roles[0] and row["proname"] in AUTHORITY_FUNCTIONS[:2]
        assert row["allowed"] is allowed
    expected_function_acls = {(name, OWNER) for name in expected_functions}
    expected_function_acls |= {(name, restricted_roles[0]) for name in AUTHORITY_FUNCTIONS[:2]}
    assert len(actual["function_acls"]) == len(expected_function_acls)
    assert {(row["proname"], row["grantee"]) for row in actual["function_acls"]} == expected_function_acls
    assert all(row["grantor"] == OWNER and row["privilege_type"] == "EXECUTE" and not row["is_grantable"]
        for row in actual["function_acls"])
    for row in actual["table_acls"]:
        if row["relname"] in TABLES and row["grantee"] == administrator:
            continue  # The migration owner retains its table-owner privileges.
        assert row["grantee"] == OWNER and row["grantor"] == administrator and not row["is_grantable"]
        assert (row["privilege_type"] == "SELECT" and row["relname"] in expected_policy_tables
            or row["privilege_type"] == "INSERT" and row["relname"] in {*TABLES, "inbox_resource_usage"}
            or row["privilege_type"] == "UPDATE" and row["relname"] in TABLES)
    for row in actual["column_acls"]:
        if row["relname"] in TABLES and row["grantee"] == administrator:
            continue
        assert row["grantee"] == OWNER and row["grantor"] == administrator and not row["is_grantable"]
        assert row["privilege_type"] == "UPDATE" and (
            row["relname"] == "inbox_resource_usage" and row["attname"] in {"retained_content_bytes", *COUNTERS, "updated_at"}
            or row["relname"] in {"billing_subscriptions", "billing_periods"} and row["attname"] == "id")
    assert actual["default_acls"] == []
    assert actual["nonpublic_owner_acls"] == []
    assert len(actual["schema_acls"]) == 1 and actual["schema_acls"][0]["nspname"] == "public"
    assert actual["schema_acls"][0]["privilege_type"] == "USAGE" and not actual["schema_acls"][0]["is_grantable"]
    assert len(actual["constraints"]) == len(CONSTRAINT_PINS) and all(row["convalidated"] for row in actual["constraints"])
    assert {row["relname"] + ":" + row["conname"] for row in actual["constraints"]} == set(CONSTRAINT_PINS)
    for row in actual["constraints"]:
        definition = normalize_check(row["definition"]) if row["kind"] == "c" else row["definition"]
        value = [row["kind"], row["condeferrable"], row["condeferred"], row["convalidated"], definition]
        encoded = json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        assert hashlib.sha256(encoded).hexdigest() == CONSTRAINT_PINS[row["relname"] + ":" + row["conname"]]
        if row["kind"] == "f":
            assert row["referenced_schema"] == "public"
    scoped = {f"fk_{prefix}_{family}" for prefix in ("inbox_storage_birth", "storage_cleanup") for family in ("note", "label", "reply")}
    scoped |= {"fk_inbox_storage_receipt_scope", "fk_storage_cleanup_receipt_scope"}
    for name in scoped:
        row, = [item for item in actual["constraints"] if item["conname"] == name]
        assert row["kind"] == "f" and row["definition"].startswith("FOREIGN KEY (tenant_id, account_id,")
    assert len(actual["indexes"]) == 8
    assert {row["tablename"] + ":" + row["indexname"] for row in actual["indexes"]} == set(INDEX_PINS)
    for row in actual["indexes"]:
        assert hashlib.sha256(row["indexdef"].encode("utf-8")).hexdigest() == INDEX_PINS[row["tablename"] + ":" + row["indexname"]]
    assert len(actual["columns"]) == 49 and {row["relname"] for row in actual["columns"]} == set(COLUMN_PINS)
    for table in COLUMN_PINS:
        encoded = json.dumps([row for row in actual["columns"] if row["relname"] == table],
            sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        assert hashlib.sha256(encoded).hexdigest() == COLUMN_PINS[table]
    for family, column in (("note", "note_id"), ("label", "label_id"), ("reply", "saved_reply_id")):
        row, = [item for item in actual["indexes"] if item["indexname"] == f"uq_inbox_storage_{family}_receipt"]
        assert row["tablename"] == "inbox_changes" and "CREATE UNIQUE INDEX" in row["indexdef"]
        assert f"(tenant_id, account_id, {column}, object_version)" in row["indexdef"]
        assert f"WHERE ({column} IS NOT NULL)" in row["indexdef"]


async def verify_storage_resource_meter(connection):
    # The original full source reconstruction runs separately. This independent
    # join then proves there is exactly one matching protected shadow per cache.
    source_tenants = " UNION ".join("SELECT tenant_id FROM public." + table for table in SOURCE_TABLES)
    assert not await connection.fetchval("SELECT EXISTS (SELECT 1 FROM (" + source_tenants + ") source "
        "LEFT JOIN public.inbox_resource_usage i USING(tenant_id) LEFT JOIN public.media_resource_usage s USING(tenant_id) "
        "WHERE i.tenant_id IS NULL OR s.tenant_id IS NULL)")
    assert not await connection.fetchval("""SELECT EXISTS (SELECT 1 FROM inbox_resource_usage i
        FULL JOIN media_resource_usage s USING (tenant_id) WHERE i.tenant_id IS NULL OR s.tenant_id IS NULL
        OR i.retained_content_bytes<>s.inbox_measured_bytes OR i.notes<>s.inbox_measured_notes
        OR i.revisions<>s.inbox_measured_revisions OR i.mentions<>s.inbox_measured_mentions
        OR i.markers<>s.inbox_measured_markers OR i.labels<>s.inbox_measured_labels
        OR i.saved_replies<>s.inbox_measured_saved_replies OR i.changes<>s.inbox_measured_changes
        OR s.media_payload_reserved_bytes<>0 OR s.media_payload_retained_bytes<>0
        OR s.media_metadata_reserved_bytes<>0 OR s.media_metadata_retained_bytes<>0 OR s.policy_version<>1)""")
    assert not await connection.fetchval("""SELECT EXISTS (SELECT 1 FROM inbox_changes c
        WHERE octet_length(public.inbox_change_metadata_v1(c))<>c.retained_metadata_bytes)""")
    assert not await connection.fetchval("""SELECT EXISTS (SELECT 1 FROM inbox_storage_receipt_charges q
        JOIN inbox_changes c ON c.id=q.receipt_id WHERE NOT q.charged OR c.tenant_id<>q.tenant_id
        OR c.account_id<>q.account_id OR c.sequence<>q.receipt_sequence
        OR c.retained_metadata_bytes<>q.canonical_bytes
        OR octet_length(public.inbox_change_metadata_v1(c))<>q.canonical_bytes)""")
    assert not await connection.fetchval("""SELECT EXISTS (SELECT 1 FROM storage_cleanup_transitions t
        LEFT JOIN inbox_changes c ON c.id=t.receipt_id LEFT JOIN inbox_storage_receipt_charges q ON q.receipt_id=t.receipt_id
        WHERE t.receipt_id IS NULL OR q.receipt_id IS NULL OR NOT q.charged
        OR t.transition_xid<>q.inserted_xid OR c.tenant_id<>t.tenant_id OR c.account_id<>t.account_id
        OR c.sequence<>t.receipt_sequence OR c.object_version<>t.terminal_version
        OR c.retained_metadata_bytes<>t.canonical_bytes OR t.canonical_bytes<>q.canonical_bytes
        OR c.resource_metadata<>'{}'::jsonb OR c.conversation_id IS DISTINCT FROM t.conversation_id
        OR c.note_id IS DISTINCT FROM t.note_id OR c.label_id IS DISTINCT FROM t.label_id
        OR c.saved_reply_id IS DISTINCT FROM t.saved_reply_id
        OR (t.family='note' AND (c.action<>'note_redact' OR c.note_id IS DISTINCT FROM t.note_id
            OR c.conversation_id IS DISTINCT FROM t.conversation_id))
        OR (t.family='label' AND (c.action<>'label_archive' OR c.label_id IS DISTINCT FROM t.label_id))
        OR (t.family='saved_reply' AND (c.action<>'saved_reply_archive' OR c.saved_reply_id IS DISTINCT FROM t.saved_reply_id))
        OR t.cleanup_exempt IS DISTINCT FROM (NOT EXISTS (SELECT 1 FROM inbox_storage_births b WHERE b.tenant_id=t.tenant_id
            AND b.family=t.family AND b.object_id=t.object_id AND b.born_xid=t.transition_xid))
        OR (t.family='note' AND (NOT EXISTS (SELECT 1 FROM inbox_notes n WHERE n.tenant_id=t.tenant_id
            AND n.account_id=t.account_id AND n.conversation_id=t.conversation_id AND n.id=t.note_id
            AND n.version=t.terminal_version AND n.redacted_at IS NOT NULL)
            OR NOT EXISTS (SELECT 1 FROM inbox_note_revisions r WHERE r.tenant_id=t.tenant_id AND r.account_id=t.account_id
                AND r.conversation_id=t.conversation_id AND r.note_id=t.note_id AND r.version=t.terminal_version
                AND r.action='redact' AND r.body IS NULL AND r.original_content_bytes=0)))
        OR (t.family='label' AND NOT EXISTS (SELECT 1 FROM inbox_labels l WHERE l.tenant_id=t.tenant_id
            AND l.account_id=t.account_id AND l.id=t.label_id AND l.version=t.terminal_version AND l.archived_at IS NOT NULL))
        OR (t.family='saved_reply' AND (NOT EXISTS (SELECT 1 FROM inbox_saved_replies s WHERE s.tenant_id=t.tenant_id
            AND s.account_id=t.account_id AND s.id=t.saved_reply_id AND s.version=t.terminal_version AND s.archived_at IS NOT NULL)
            OR NOT EXISTS (SELECT 1 FROM inbox_saved_reply_revisions r WHERE r.tenant_id=t.tenant_id AND r.account_id=t.account_id
                AND r.saved_reply_id=t.saved_reply_id AND r.version=t.terminal_version AND r.action='archive'
                AND r.title IS NULL AND r.body IS NULL AND r.original_content_bytes=0))))""")


async def reject_storage_probe(connection, statement, *values, state="23514"):
    try:
        async with connection.transaction():
            await connection.execute(statement, *values)
            await connection.execute("SET CONSTRAINTS ALL IMMEDIATE")
            raise AssertionError("Restored storage capability accepted invalid evidence")
    except asyncpg.PostgresError as error:
        assert error.sqlstate == state


async def verify_storage_purge_rollback_probe(admin, runtime_role, revision, reconstruct_source):
    """Exercise new admission and the unchanged physical purge, then erase the probe."""
    transaction = admin.transaction()
    await transaction.start()
    try:
        tenant = revision["tenant_id"]
        # This exclusively owned restore target has no application writers. The
        # probe cap increase is administrator-only and rolls back with all rows.
        await admin.execute("UPDATE billing_subscriptions SET storage_bytes_limit=9223372036854775807 WHERE tenant_id=$1", tenant)
        await admin.execute('SET LOCAL ROLE "' + runtime_role.replace('"', '""') + '"')
        await admin.execute("SELECT set_config('app.tenant_id',$1,true)", str(tenant))
        await admin.execute("SELECT id FROM messenger_accounts WHERE tenant_id=$1 AND id=$2 FOR NO KEY UPDATE",
            tenant, revision["account_id"])
        await admin.execute("SELECT id FROM conversations WHERE tenant_id=$1 AND id=$2 FOR UPDATE", tenant, revision["conversation_id"])
        actor_generation = await admin.fetchval("SELECT access_generation FROM memberships WHERE tenant_id=$1 AND id=$2 FOR SHARE",
            tenant, revision["actor_membership_id"])
        await admin.fetchrow("SELECT * FROM public.inbox_storage_prepare($1)", tenant)
        await reject_storage_probe(admin, "UPDATE inbox_resource_usage SET notes=notes+1 WHERE tenant_id=$1", tenant, state="42501")
        await reject_storage_probe(admin, "SELECT * FROM public.inbox_storage_prepare($1)", uuid4(), state="42501")
        await reject_storage_probe(admin, "SELECT * FROM public.inbox_storage_charge($1,0,0,0,0,0,1)", tenant)
        for table in TABLES:
            await reject_storage_probe(admin, 'SELECT count(*) FROM "' + table + '"', state="42501")
        note_id, revision_id, receipt_id = uuid4(), uuid4(), uuid4()
        payload = "Synthetic retained storage restore probe заметка"
        content_bytes = len(payload.encode("utf-8"))
        await admin.fetchrow("SELECT * FROM public.inbox_storage_charge($1,$2,1,1)", tenant, content_bytes)
        note_sequence = await admin.fetchval("""UPDATE conversations SET next_note_sequence=next_note_sequence+1
            WHERE tenant_id=$1 AND account_id=$2 AND id=$3 RETURNING next_note_sequence""", tenant,
            revision["account_id"], revision["conversation_id"])
        await admin.execute("""INSERT INTO inbox_notes(id,tenant_id,account_id,conversation_id,note_sequence,
            author_user_id,author_membership_id,author_membership_generation,synthetic)
            VALUES($1,$2,$3,$4,$5,$6,$7,$8,true)""", note_id, tenant, revision["account_id"], revision["conversation_id"],
            note_sequence, revision["actor_user_id"], revision["actor_membership_id"], actor_generation)
        await admin.execute("""INSERT INTO inbox_note_revisions(id,tenant_id,account_id,conversation_id,note_id,version,
            action,body,actor_user_id,actor_membership_id,actor_session_id,original_content_bytes,content_hash,
            occurred_at,body_expires_at,synthetic) VALUES($1,$2,$3,$4,$5,1,'create',$6,$7,$8,$9,$10,$11,$12,$13,true)""",
            revision_id, tenant, revision["account_id"], revision["conversation_id"], note_id, payload,
            revision["actor_user_id"], revision["actor_membership_id"], revision["actor_session_id"], content_bytes,
            hashlib.sha256(payload.encode("utf-8")).hexdigest(), datetime(1970, 1, 1, tzinfo=timezone.utc),
            datetime(1970, 2, 1, tzinfo=timezone.utc))
        sequence = await admin.fetchval("""UPDATE messenger_accounts SET next_inbox_sequence=next_inbox_sequence+1
            WHERE tenant_id=$1 AND id=$2 RETURNING next_inbox_sequence""", tenant, revision["account_id"])
        now = await admin.fetchval("SELECT clock_timestamp()")
        metadata = {"change_id": str(receipt_id), "tenant_id": str(tenant), "account_id": str(revision["account_id"]),
            "sequence": sequence, "command_scope": "storage.restore.note", "idempotency_key": receipt_id.hex,
            "request_hash": "0" * 64, "action": "note_create", "object_version": 1,
            **{name: str(revision[name]) for name in ("actor_user_id", "actor_membership_id", "actor_session_id")},
            "conversation_id": str(revision["conversation_id"]), "note_id": str(note_id), "label_id": None,
            "saved_reply_id": None, "response_snapshot": {"id": str(note_id), "version": 1}, "resource_metadata": {}}
        metadata_bytes = len(json.dumps(metadata, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode("utf-8"))
        await admin.execute("""INSERT INTO inbox_changes(id,tenant_id,account_id,sequence,command_scope,idempotency_key,
            request_hash,action,object_version,actor_user_id,actor_membership_id,actor_session_id,conversation_id,note_id,
            response_snapshot,resource_metadata,retained_metadata_bytes,occurred_at,idempotency_expires_at,synthetic)
            VALUES($1,$2,$3,$4,$5,$6,$7,$8,1,$9,$10,$11,$12,$13,$14::jsonb,'{}'::jsonb,$15,$16,$17,true)""",
            receipt_id, tenant, revision["account_id"], sequence, metadata["command_scope"], metadata["idempotency_key"],
            metadata["request_hash"], metadata["action"], revision["actor_user_id"], revision["actor_membership_id"],
            revision["actor_session_id"], revision["conversation_id"], note_id, json.dumps(metadata["response_snapshot"]),
            metadata_bytes, now, now + timedelta(days=7))
        await admin.fetchrow("SELECT * FROM public.inbox_storage_charge($1,$2,0,0,0,0,0,0,1,$3)", tenant, metadata_bytes, receipt_id)
        await admin.execute("SET CONSTRAINTS ALL IMMEDIATE")
        before = await admin.fetchval("SELECT retained_content_bytes FROM inbox_resource_usage WHERE tenant_id=$1", tenant)
        await admin.execute("RESET ROLE")
        await verify_storage_resource_meter(admin)
        await reconstruct_source(admin)
        await admin.execute("SET CONSTRAINTS ALL DEFERRED")
        await admin.execute('SET LOCAL ROLE "messenger_inbox_maintenance"')
        result = await admin.fetchrow("SELECT * FROM public.inbox_purge_expired($1,100)", tenant)
        await admin.execute("RESET ROLE")
        await admin.execute("SET CONSTRAINTS ALL IMMEDIATE")
        assert result["purged_revisions"] >= 1 and result["released_bytes"] >= content_bytes
        assert await admin.fetchval("SELECT body FROM inbox_note_revisions WHERE id=$1", revision_id) is None
        assert await admin.fetchval("SELECT original_content_bytes FROM inbox_note_revisions WHERE id=$1", revision_id) == content_bytes
        after = await admin.fetchval("SELECT retained_content_bytes FROM inbox_resource_usage WHERE tenant_id=$1", tenant)
        assert before - after == result["released_bytes"]
        await verify_storage_resource_meter(admin)
        await reconstruct_source(admin)
        retained = await admin.fetchrow("SELECT body,body_purged_at,original_content_bytes,content_hash FROM inbox_note_revisions WHERE id=$1", revision_id)
        await admin.execute("SET CONSTRAINTS ALL DEFERRED")
        await admin.execute('SET LOCAL ROLE "messenger_inbox_maintenance"')
        second = await admin.fetchrow("SELECT * FROM public.inbox_purge_expired($1,100)", tenant)
        await admin.execute("RESET ROLE")
        await admin.execute("SET CONSTRAINTS ALL IMMEDIATE")
        assert await admin.fetchrow("SELECT body,body_purged_at,original_content_bytes,content_hash FROM inbox_note_revisions WHERE id=$1", revision_id) == retained
        final = await admin.fetchval("SELECT retained_content_bytes FROM inbox_resource_usage WHERE tenant_id=$1", tenant)
        assert after - final == second["released_bytes"]
        await verify_storage_resource_meter(admin)
        await reconstruct_source(admin)
    finally:
        await transaction.rollback()
