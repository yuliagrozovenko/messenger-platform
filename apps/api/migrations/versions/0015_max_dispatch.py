"""Fenced MAX dispatch phases, synthetic ownership and destination pacing."""
import re

import sqlalchemy as sa
from alembic import context, op
from sqlalchemy.dialects.postgresql import JSONB

revision = "0015"
down_revision = "0014"
branch_labels = None
depends_on = None


def upgrade():
    role = context.config.get_main_option("runtime_role", "messenger_runtime")
    if not re.fullmatch(r"[a-z_][a-z0-9_]*", role):
        raise ValueError("unsafe runtime role identifier")
    for table in ("outbox_jobs", "message_attempts"):
        for column in (
            sa.Column("claim_id", sa.UUID), sa.Column("connection_id", sa.UUID),
            sa.Column("owner_lease_token", sa.UUID), sa.Column("dispatch_phase", sa.Text),
            sa.Column("dispatch_started_at", sa.DateTime(timezone=True)),
        ):
            op.add_column(table, column)
    op.add_column("message_attempts", sa.Column("result_evidence", JSONB))
    op.drop_constraint("message_attempts_tenant_id_message_id_key", "message_attempts", type_="unique")
    op.create_unique_constraint("uq_message_attempt_claim", "message_attempts", ["tenant_id", "claim_id"])
    for table in ("outbox_jobs", "message_attempts"):
        op.create_check_constraint(f"ck_{table}_dispatch_phase", table,
            "dispatch_phase IS NULL OR dispatch_phase IN ('prepared','started')")
        op.create_foreign_key(f"fk_{table}_max_connection", table, "max_bot_connections",
            ["tenant_id", "account_id", "connection_id"], ["tenant_id", "account_id", "id"])
    op.create_table("max_dispatch_owners",
        sa.Column("id", sa.UUID, primary_key=True),
        sa.Column("tenant_id", sa.UUID, sa.ForeignKey("workspaces.id"), nullable=False),
        sa.Column("account_id", sa.UUID, nullable=False), sa.Column("connection_id", sa.UUID, nullable=False),
        sa.Column("generation", sa.Integer, nullable=False), sa.Column("owner_id", sa.UUID, nullable=False),
        sa.Column("lease_token", sa.UUID, nullable=False), sa.Column("state", sa.Text, nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("synthetic", sa.Boolean, nullable=False, server_default=sa.true()),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.UniqueConstraint("tenant_id", "account_id", name="uq_max_dispatch_owner_account"),
        sa.CheckConstraint("generation > 0 AND synthetic AND state IN ('active','uncertain')", name="ck_max_dispatch_owner"),
        sa.ForeignKeyConstraint(["tenant_id", "account_id", "connection_id"],
            ["max_bot_connections.tenant_id", "max_bot_connections.account_id", "max_bot_connections.id"]))
    op.create_table("max_destination_rates",
        sa.Column("tenant_id", sa.UUID, sa.ForeignKey("workspaces.id"), primary_key=True),
        sa.Column("account_id", sa.UUID, primary_key=True),
        sa.Column("destination_kind", sa.Text, primary_key=True),
        sa.Column("destination_id", sa.Text, primary_key=True),
        sa.Column("last_started_at", sa.DateTime(timezone=True)),
        sa.Column("synthetic", sa.Boolean, nullable=False, server_default=sa.true()),
        sa.UniqueConstraint("tenant_id", "account_id", "destination_kind", "destination_id", name="uq_max_destination_rate_scope"),
        sa.CheckConstraint("synthetic AND destination_kind IN ('chat','user')", name="ck_max_destination_rate"),
        sa.ForeignKeyConstraint(["tenant_id", "account_id"], ["messenger_accounts.tenant_id", "messenger_accounts.id"]))
    predicate = "tenant_id = NULLIF(current_setting('app.tenant_id', true), '')::uuid"
    for table in ("max_dispatch_owners", "max_destination_rates"):
        op.execute(sa.text(f'ALTER TABLE "{table}" ENABLE ROW LEVEL SECURITY'))
        op.execute(sa.text(f'ALTER TABLE "{table}" FORCE ROW LEVEL SECURITY'))
        op.execute(sa.text(f'CREATE POLICY tenant_boundary ON "{table}" USING ({predicate}) WITH CHECK ({predicate})'))
        op.execute(sa.text(f'GRANT SELECT, INSERT, UPDATE ON "{table}" TO "{role}"'))


def downgrade():
    raise RuntimeError("Destructive downgrade disabled")
