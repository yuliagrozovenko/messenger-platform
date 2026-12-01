"""Reject credentials that can bypass the installed storage capability boundary."""
from sqlalchemy import text


STORAGE_OWNER = "messenger_media_storage_owner"
PROTECTED_TABLES = ("media_resource_usage", "inbox_storage_births",
                    "storage_cleanup_transitions", "inbox_storage_receipt_charges")
RUNTIME_FUNCTIONS = ("public.inbox_storage_prepare(uuid)",
    "public.inbox_storage_charge(uuid,bigint,bigint,bigint,bigint,bigint,bigint,bigint,bigint,uuid)")


async def assert_inbox_storage_runtime_role(connection):
    present = [(await connection.scalar(text("SELECT to_regclass(:name)"), {"name": "public." + name}))
               is not None for name in PROTECTED_TABLES]
    if not any(present):
        raise RuntimeError("Inbox storage schema migration0028 is required before runtime startup")
    safe = all(present)
    row = (await connection.execute(text("""SELECT rolsuper,rolcreatedb,rolcreaterole,rolinherit,rolreplication,rolbypassrls,
        EXISTS (SELECT 1 FROM pg_auth_members WHERE member=pg_roles.oid) AS member_of_role,
        EXISTS (SELECT 1 FROM pg_class WHERE relnamespace='public'::regnamespace AND relowner=pg_roles.oid) AS owns_table,
        has_schema_privilege(current_user,'public','CREATE') AS schema_create,
        pg_has_role(current_user,:owner,'MEMBER') AS storage_owner_member
        FROM pg_roles WHERE rolname=current_user"""), {"owner": STORAGE_OWNER})).one()
    safe = safe and not any(row)
    owner = (await connection.execute(text("""SELECT rolcanlogin,rolsuper,rolcreatedb,rolcreaterole,rolinherit,rolreplication,rolbypassrls,
        EXISTS (SELECT 1 FROM pg_auth_members WHERE member=pg_roles.oid OR roleid=pg_roles.oid) AS membership,
        EXISTS (SELECT 1 FROM pg_class WHERE relowner=pg_roles.oid) AS owns_table,
        EXISTS (SELECT 1 FROM pg_namespace WHERE nspowner=pg_roles.oid) AS owns_namespace,
        EXISTS (SELECT 1 FROM pg_database WHERE datdba=pg_roles.oid) AS owns_database,
        EXISTS (SELECT 1 FROM pg_proc WHERE proowner=pg_roles.oid AND pronamespace<>'public'::regnamespace) AS owns_foreign_function,
        EXISTS (SELECT 1 FROM pg_default_acl WHERE defaclrole=pg_roles.oid) AS owns_default_acl,
        EXISTS (SELECT 1 FROM pg_default_acl d,LATERAL aclexplode(d.defaclacl) a WHERE a.grantee=pg_roles.oid) AS default_acl_grantee,
        has_schema_privilege(rolname,'public','CREATE') AS schema_create
        FROM pg_roles WHERE rolname=:owner"""), {"owner": STORAGE_OWNER})).first()
    safe = safe and owner is not None and not any(owner)
    if all(present):
        for table in PROTECTED_TABLES:
            safe = safe and not await connection.scalar(text("""SELECT
                has_table_privilege(current_user,:table,'SELECT,INSERT,UPDATE,DELETE,TRUNCATE,REFERENCES,TRIGGER')
                OR has_any_column_privilege(current_user,:table,'SELECT,INSERT,UPDATE,REFERENCES')"""),
                {"table": "public." + table})
        safe = safe and await connection.scalar(text("""SELECT
            has_table_privilege(current_user,'public.inbox_resource_usage','SELECT') AND NOT
            (has_table_privilege(current_user,'public.inbox_resource_usage','INSERT,UPDATE,DELETE,TRUNCATE,REFERENCES,TRIGGER')
             OR has_any_column_privilege(current_user,'public.inbox_resource_usage','INSERT,UPDATE,REFERENCES'))"""))
        for signature in RUNTIME_FUNCTIONS:
            function = (await connection.execute(text("""SELECT p.prosecdef,r.rolname AS owner,
                has_function_privilege(current_user,p.oid,'EXECUTE') AS runtime_execute,
                EXISTS (SELECT 1 FROM aclexplode(COALESCE(p.proacl,acldefault('f',p.proowner))) a
                    WHERE a.grantee=0 AND a.privilege_type='EXECUTE') AS public_execute
                FROM pg_proc p JOIN pg_roles r ON r.oid=p.proowner
                WHERE p.oid=to_regprocedure(:signature)"""), {"signature": signature})).first()
            safe = safe and function is not None and tuple(function) == (True, STORAGE_OWNER, True, False)
    if not safe:
        raise RuntimeError("Unsafe Inbox storage runtime capability or incomplete storage schema")
