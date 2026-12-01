"""Durable simulator vertical with forced tenant RLS and composite references."""
import re
from alembic import op, context
import sqlalchemy as sa
from messenger_platform_api._schema_0001 import metadata, TENANT_TABLES

revision = "0001"
down_revision = None
branch_labels = None
depends_on = None


def upgrade():
    role = context.config.get_main_option("runtime_role", "messenger_runtime")
    if not re.fullmatch(r"[a-z_][a-z0-9_]*", role):
        raise ValueError("unsafe runtime role identifier")
    metadata.create_all(op.get_bind())
    op.execute(sa.text(f'GRANT USAGE ON SCHEMA public TO "{role}"'))
    for table in TENANT_TABLES:
        field = "id" if table.name == "workspaces" else "tenant_id"
        op.execute(sa.text(f'ALTER TABLE "{table.name}" ENABLE ROW LEVEL SECURITY'))
        op.execute(sa.text(f'ALTER TABLE "{table.name}" FORCE ROW LEVEL SECURITY'))
        predicate = f"{field} = NULLIF(current_setting('app.tenant_id', true), '')::uuid"
        op.execute(sa.text(f'CREATE POLICY tenant_boundary ON "{table.name}" USING ({predicate}) WITH CHECK ({predicate})'))
        grants = "SELECT" if table.name in ("workspaces", "memberships") else "SELECT, INSERT, UPDATE"
        if table.name == "audit_log":
            grants = "SELECT, INSERT"
        op.execute(sa.text(f'GRANT {grants} ON "{table.name}" TO "{role}"'))


def downgrade():
    raise RuntimeError("Destructive downgrade disabled. Restore a separately verified backup instead.")
