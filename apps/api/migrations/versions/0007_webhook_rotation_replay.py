"""Bounded secret rotation and idempotent webhook delivery replay cycles."""
import re
import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import UUID
from alembic import context, op

revision = "0007"
down_revision = "0006"
branch_labels = None
depends_on = None


def upgrade():
    role = context.config.get_main_option("runtime_role", "messenger_runtime")
    if not re.fullmatch(r"[a-z_][a-z0-9_]*", role):
        raise ValueError("unsafe runtime role identifier")
    for column in (
        sa.Column("secret_version", sa.Integer, nullable=False, server_default="1"),
        sa.Column("previous_secret_ciphertext", sa.Text), sa.Column("previous_secret_version", sa.Integer),
        sa.Column("previous_secret_expires_at", sa.DateTime(timezone=True)), sa.Column("rotated_at", sa.DateTime(timezone=True)),
    ):
        op.add_column("webhook_endpoints", column)
    op.add_column("webhook_deliveries", sa.Column("attempt_token", UUID(as_uuid=True)))
    op.add_column("webhook_deliveries", sa.Column("cycle_started_at", sa.DateTime(timezone=True)))
    op.execute(sa.text("UPDATE webhook_deliveries SET cycle_started_at=created_at"))
    op.alter_column("webhook_deliveries", "cycle_started_at", nullable=False, server_default=sa.func.now())
    op.add_column("webhook_deliveries", sa.Column("replay_count", sa.Integer, nullable=False, server_default="0"))
    op.create_unique_constraint("uq_webhook_delivery_scope", "webhook_deliveries", ["tenant_id", "account_id", "id"])
    op.create_check_constraint("ck_webhook_replay_count", "webhook_deliveries", "replay_count BETWEEN 0 AND 10")
    op.create_table("webhook_replay_requests",
        sa.Column("id", UUID(as_uuid=True), primary_key=True),
        sa.Column("tenant_id", UUID(as_uuid=True), sa.ForeignKey("workspaces.id"), nullable=False),
        sa.Column("account_id", UUID(as_uuid=True), nullable=False), sa.Column("delivery_id", UUID(as_uuid=True), nullable=False),
        sa.Column("idempotency_key", sa.String(128), nullable=False), sa.Column("replay_number", sa.Integer, nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.UniqueConstraint("tenant_id", "delivery_id", "idempotency_key", name="uq_webhook_replay_request"),
        sa.ForeignKeyConstraint(["tenant_id", "account_id", "delivery_id"], ["webhook_deliveries.tenant_id", "webhook_deliveries.account_id", "webhook_deliveries.id"]))
    op.execute(sa.text("ALTER TABLE webhook_replay_requests ENABLE ROW LEVEL SECURITY"))
    op.execute(sa.text("ALTER TABLE webhook_replay_requests FORCE ROW LEVEL SECURITY"))
    predicate = "tenant_id = NULLIF(current_setting('app.tenant_id', true), '')::uuid"
    op.execute(sa.text(f"CREATE POLICY tenant_boundary ON webhook_replay_requests USING ({predicate}) WITH CHECK ({predicate})"))
    op.execute(sa.text(f'GRANT SELECT, INSERT ON webhook_replay_requests TO "{role}"'))


def downgrade():
    raise RuntimeError("Destructive downgrade disabled; use a separately verified backup")
