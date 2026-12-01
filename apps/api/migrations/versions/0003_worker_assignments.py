"""Durable controller assignment, read by explicitly named worker groups."""
import re
from alembic import op, context
import sqlalchemy as sa

revision="0003"
down_revision="0002"
branch_labels=None
depends_on=None


def upgrade():
    role=context.config.get_main_option("runtime_role","messenger_runtime")
    if not re.fullmatch(r"[a-z_][a-z0-9_]*",role):
        raise ValueError("unsafe role")
    op.create_table("worker_assignments",
        sa.Column("tenant_id",sa.UUID,sa.ForeignKey("workspaces.id"),primary_key=True),
        sa.Column("worker_group",sa.Text,nullable=False),
        sa.Column("enabled",sa.Boolean,nullable=False,server_default=sa.true()))
    op.execute("ALTER TABLE worker_assignments ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE worker_assignments FORCE ROW LEVEL SECURITY")
    tenant="tenant_id=NULLIF(current_setting('app.tenant_id',true),'')::uuid"
    op.execute(f"CREATE POLICY assigned_tenant ON worker_assignments USING ({tenant}) WITH CHECK ({tenant})")
    op.execute("CREATE POLICY worker_group_read ON worker_assignments FOR SELECT USING (worker_group=NULLIF(current_setting('app.worker_group',true),'') AND enabled)")
    op.execute(f'GRANT SELECT,INSERT,UPDATE ON worker_assignments TO "{role}"')


def downgrade():
    raise RuntimeError("Destructive downgrade disabled")
