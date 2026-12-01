"""Seal policy1 Inbox occupancy and first-terminal metadata capabilities.

Historical migrations remain untouched. Runtime callers must cut over to the
two capabilities with this revision; no upload or scanner authority is added.
"""
import re

from alembic import context, op
import sqlalchemy as sa

from messenger_platform_api import inbox_storage_0028_sql as authority
from messenger_platform_api import storage_canonical_0028_sql as codec

revision = "0028"
down_revision = "0027"
branch_labels = None
depends_on = None

OWNER_ROLE = authority.OWNER_ROLE
TENANT_TABLES = authority.PROTECTED_TABLES
FUNCTION_SIGNATURES = (*codec.STORAGE_CANONICAL_SIGNATURES, *authority.FUNCTION_SIGNATURES)
TRIGGER_SQL = authority.TRIGGER_SQL
SCHEMA_SQL = authority.SCHEMA_SQL
PREFLIGHT_SQL = authority.PREFLIGHT_SQL
BACKFILL_SQL = authority.BACKFILL_SQL
OWNER_POLICY_TABLES = authority.OWNER_POLICY_TABLES
OWNER_POLICY_NAME = "inbox_storage_owner"
RUNTIME_SIGNATURES = authority.RUNTIME_SIGNATURES
# Row-lock privileges do not expose any caller-controlled owner SQL.
ROW_LOCK_GRANTS = ("GRANT UPDATE(id) ON public.billing_subscriptions TO messenger_media_storage_owner",
    "GRANT UPDATE(id) ON public.billing_periods TO messenger_media_storage_owner")

ROLE_SQL = """DO $$
DECLARE owner_oid oid;
BEGIN
    IF NOT EXISTS(SELECT 1 FROM pg_catalog.pg_roles WHERE rolname='messenger_media_storage_owner') THEN
        CREATE ROLE messenger_media_storage_owner NOLOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE
            NOINHERIT NOREPLICATION NOBYPASSRLS;
    END IF;
    SELECT oid INTO STRICT owner_oid FROM pg_catalog.pg_roles WHERE rolname='messenger_media_storage_owner';
    IF EXISTS(SELECT 1 FROM pg_catalog.pg_roles WHERE oid=owner_oid AND
            (rolcanlogin OR rolsuper OR rolcreatedb OR rolcreaterole OR rolinherit OR rolreplication OR rolbypassrls))
        OR EXISTS(SELECT 1 FROM pg_catalog.pg_auth_members WHERE member=owner_oid OR roleid=owner_oid)
        OR EXISTS(SELECT 1 FROM pg_catalog.pg_class WHERE relowner=owner_oid)
        OR EXISTS(SELECT 1 FROM pg_catalog.pg_namespace WHERE nspowner=owner_oid)
        OR EXISTS(SELECT 1 FROM pg_catalog.pg_database WHERE datdba=owner_oid)
        OR EXISTS(SELECT 1 FROM pg_catalog.pg_proc WHERE proowner=owner_oid)
        OR has_schema_privilege(owner_oid,'public','CREATE')
        OR EXISTS(SELECT 1 FROM pg_catalog.pg_class relation,
            LATERAL pg_catalog.aclexplode(relation.relacl) grant_row WHERE grant_row.grantee=owner_oid)
        OR EXISTS(SELECT 1 FROM pg_catalog.pg_attribute attribute_row,
            LATERAL pg_catalog.aclexplode(attribute_row.attacl) grant_row WHERE grant_row.grantee=owner_oid)
        OR EXISTS(SELECT 1 FROM pg_catalog.pg_proc routine,
            LATERAL pg_catalog.aclexplode(routine.proacl) grant_row WHERE grant_row.grantee=owner_oid)
        OR EXISTS(SELECT 1 FROM pg_catalog.pg_namespace schema_row,
            LATERAL pg_catalog.aclexplode(schema_row.nspacl) grant_row WHERE grant_row.grantee=owner_oid)
        OR EXISTS(SELECT 1 FROM pg_catalog.pg_default_acl default_row WHERE default_row.defaclrole=owner_oid)
        OR EXISTS(SELECT 1 FROM pg_catalog.pg_default_acl default_row,
            LATERAL pg_catalog.aclexplode(default_row.defaclacl) grant_row WHERE grant_row.grantee=owner_oid) THEN
        RAISE EXCEPTION 'Unsafe isolated storage owner role' USING ERRCODE='42501';
    END IF;
END $$"""


def upgrade():
    runtime = context.config.get_main_option("runtime_role", "messenger_runtime")
    if not re.fullmatch(r"[a-z_][a-z0-9_]*", runtime) or runtime == OWNER_ROLE:
        raise ValueError("unsafe runtime role identifier")
    # No old writer may race preflight/backfill or retain direct meter grants.
    op.execute(sa.text("LOCK TABLE public.messenger_accounts IN ACCESS EXCLUSIVE MODE"))
    lock_tables = (*authority.SOURCE_TABLES, "inbox_resource_usage", "billing_subscriptions", "billing_periods")
    op.execute(sa.text("LOCK TABLE " + ",".join(f"public.{name}" for name in lock_tables) + " IN ACCESS EXCLUSIVE MODE"))
    op.execute(sa.text(f"""DO $$ BEGIN
        IF EXISTS(SELECT 1 FROM pg_catalog.pg_auth_members membership
            JOIN pg_catalog.pg_roles role_row ON role_row.oid=membership.member WHERE role_row.rolname='{runtime}') THEN
            RAISE EXCEPTION 'Unsafe Inbox storage runtime membership' USING ERRCODE='42501';
        END IF;
    END $$"""))
    op.execute(sa.text(ROLE_SQL))
    for statement in codec.STORAGE_CANONICAL_DDL:
        op.execute(sa.text(statement))
    op.execute(sa.text(PREFLIGHT_SQL))
    for statement in SCHEMA_SQL:
        op.execute(sa.text(statement))
    op.execute(sa.text(BACKFILL_SQL))
    for statement in authority.FUNCTION_SQL:
        op.execute(sa.text(statement))
    for signature in FUNCTION_SIGNATURES:
        op.execute(sa.text(f'REVOKE ALL ON FUNCTION {signature} FROM PUBLIC,"{runtime}"'))
        op.execute(sa.text(f'ALTER FUNCTION {signature} OWNER TO "{OWNER_ROLE}"'))
        # Creator default ACLs may grant arbitrary principals. Reject any such
        # remaining grant transactionally; never expose a trigger helper.
        op.execute(sa.text(f"""DO $$ BEGIN
            IF EXISTS(SELECT 1 FROM pg_catalog.pg_proc routine,
                LATERAL pg_catalog.aclexplode(coalesce(routine.proacl,pg_catalog.acldefault('f',routine.proowner))) grant_row
                WHERE routine.oid='{signature}'::regprocedure AND grant_row.grantee<>routine.proowner) THEN
                RAISE EXCEPTION 'Unsafe storage function ACL' USING ERRCODE='42501';
            END IF;
        END $$"""))
    for table in TENANT_TABLES:
        op.execute(sa.text(f'ALTER TABLE public."{table}" ENABLE ROW LEVEL SECURITY'))
        op.execute(sa.text(f'ALTER TABLE public."{table}" FORCE ROW LEVEL SECURITY'))
        op.execute(sa.text(f'REVOKE ALL ON public."{table}" FROM PUBLIC,"{runtime}"'))
        op.execute(sa.text(f'REVOKE ALL ON public."{table}" FROM "{OWNER_ROLE}"'))
        op.execute(sa.text(f'GRANT SELECT,INSERT,UPDATE ON public."{table}" TO "{OWNER_ROLE}"'))
        op.execute(sa.text(f"""DO $$ BEGIN
            IF EXISTS(SELECT 1 FROM pg_catalog.pg_class relation,
                LATERAL pg_catalog.aclexplode(coalesce(relation.relacl,pg_catalog.acldefault('r',relation.relowner))) grant_row
                WHERE relation.oid='public.{table}'::regclass AND
                    (grant_row.grantee NOT IN (relation.relowner,'{OWNER_ROLE}'::regrole::oid)
                    OR (grant_row.grantee='{OWNER_ROLE}'::regrole::oid
                        AND (grant_row.privilege_type NOT IN ('SELECT','INSERT','UPDATE') OR grant_row.is_grantable))))
                OR EXISTS(SELECT 1 FROM pg_catalog.pg_attribute attribute_row JOIN pg_catalog.pg_class relation
                    ON relation.oid=attribute_row.attrelid,
                    LATERAL pg_catalog.aclexplode(attribute_row.attacl) grant_row
                    WHERE relation.oid='public.{table}'::regclass AND grant_row.grantee<>relation.relowner) THEN
                RAISE EXCEPTION 'Unsafe storage protected table ACL' USING ERRCODE='42501';
            END IF;
        END $$"""))
    op.execute(sa.text(f'GRANT USAGE ON SCHEMA public TO "{OWNER_ROLE}"'))
    for table in authority.SOURCE_READ_TABLES:
        op.execute(sa.text(f'GRANT SELECT ON public."{table}" TO "{OWNER_ROLE}"'))
    for statement in ROW_LOCK_GRANTS:
        op.execute(sa.text(statement))
    op.execute(sa.text('GRANT INSERT ON public.inbox_resource_usage TO "messenger_media_storage_owner"'))
    op.execute(sa.text('GRANT UPDATE(retained_content_bytes,notes,revisions,mentions,markers,labels,saved_replies,changes,updated_at) '
        'ON public.inbox_resource_usage TO "messenger_media_storage_owner"'))
    for table in OWNER_POLICY_TABLES:
        op.execute(sa.text(f'CREATE POLICY {OWNER_POLICY_NAME} ON public."{table}" TO "{OWNER_ROLE}" '
            'USING (true) WITH CHECK (true)'))
    # Revoke both table-level and any historical column-level meter mutations.
    op.execute(sa.text(f'REVOKE INSERT,UPDATE,DELETE,TRUNCATE,REFERENCES,TRIGGER ON public.inbox_resource_usage FROM PUBLIC,"{runtime}"'))
    columns = "tenant_id,retained_content_bytes,notes,revisions,mentions,markers,labels,saved_replies,changes,policy_version,updated_at"
    op.execute(sa.text(f'REVOKE INSERT({columns}),UPDATE({columns}),REFERENCES({columns}) ON public.inbox_resource_usage FROM PUBLIC,"{runtime}"'))
    op.execute(sa.text(f"""DO $$ BEGIN
        IF has_table_privilege('{runtime}','public.inbox_resource_usage','INSERT,UPDATE,DELETE,TRUNCATE,REFERENCES,TRIGGER')
            OR has_any_column_privilege('{runtime}','public.inbox_resource_usage','INSERT,UPDATE,REFERENCES')
            OR EXISTS(SELECT 1 FROM pg_catalog.pg_auth_members membership
                JOIN pg_catalog.pg_roles role_row ON role_row.oid=membership.member WHERE role_row.rolname='{runtime}') THEN
            RAISE EXCEPTION 'Unsafe Inbox storage runtime meter privileges' USING ERRCODE='42501';
        END IF;
    END $$"""))
    for signature in RUNTIME_SIGNATURES:
        op.execute(sa.text(f'GRANT EXECUTE ON FUNCTION {signature} TO "{runtime}"'))
    for statement in TRIGGER_SQL:
        op.execute(sa.text(statement))


def downgrade():
    raise RuntimeError("Destructive downgrade disabled; use a separately verified backup")
