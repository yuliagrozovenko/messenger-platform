"""Generation-bound MAX routes and encrypted receipt-before-ACK persistence."""

import re

import sqlalchemy as sa
from alembic import context, op

revision = "0016"
down_revision = "0015"
branch_labels = None
depends_on = None


def upgrade():
    role = context.config.get_main_option("runtime_role", "messenger_runtime")
    if not re.fullmatch(r"[a-z_][a-z0-9_]*", role):
        raise ValueError("unsafe runtime role identifier")
    op.create_table("max_webhook_routes",
        sa.Column("id", sa.UUID, primary_key=True),
        sa.Column("tenant_id", sa.UUID, sa.ForeignKey("workspaces.id"), nullable=False),
        sa.Column("account_id", sa.UUID, nullable=False), sa.Column("connection_id", sa.UUID, nullable=False),
        sa.Column("generation", sa.Integer, nullable=False), sa.Column("provider_bot_id", sa.Text, nullable=False),
        sa.Column("secret_verifier", sa.String(64), nullable=False),
        sa.Column("secret_version", sa.Integer, nullable=False, server_default="1"),
        sa.Column("synthetic", sa.Boolean, nullable=False, server_default=sa.true()),
        sa.Column("revoked_at", sa.DateTime(timezone=True)),
        sa.Column("admission_minute", sa.BigInteger, nullable=False, server_default="0"),
        sa.Column("admission_count", sa.Integer, nullable=False, server_default="0"),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.UniqueConstraint("tenant_id", "account_id", "connection_id", "id", name="uq_max_route_connection_scope"),
        sa.ForeignKeyConstraint(["tenant_id", "account_id", "connection_id"],
            ["max_bot_connections.tenant_id", "max_bot_connections.account_id", "max_bot_connections.id"]),
        sa.CheckConstraint("generation > 0 AND secret_version > 0 AND synthetic", name="ck_max_route_provenance"),
        sa.CheckConstraint("admission_minute >= 0 AND admission_count >= 0", name="ck_max_route_admission"))
    op.create_index("ix_max_route_connection", "max_webhook_routes", ["tenant_id", "account_id", "connection_id"])
    op.create_table("max_raw_receipts",
        sa.Column("id", sa.UUID, primary_key=True),
        sa.Column("tenant_id", sa.UUID, sa.ForeignKey("workspaces.id"), nullable=False),
        sa.Column("account_id", sa.UUID, nullable=False), sa.Column("connection_id", sa.UUID, nullable=False),
        sa.Column("route_id", sa.UUID, nullable=False), sa.Column("generation", sa.Integer, nullable=False),
        sa.Column("auth_secret_version", sa.Integer, nullable=False),
        sa.Column("raw_sha256", sa.String(64), nullable=False), sa.Column("raw_ciphertext", sa.Text, nullable=False),
        sa.Column("raw_size", sa.Integer, nullable=False), sa.Column("provider_event_id", sa.Text),
        sa.Column("semantic_hash", sa.String(64)), sa.Column("state", sa.Text, nullable=False),
        sa.Column("error_code", sa.Text), sa.Column("message_id", sa.UUID),
        sa.Column("synthetic", sa.Boolean, nullable=False, server_default=sa.true()),
        sa.Column("processed_at", sa.DateTime(timezone=True)),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.UniqueConstraint("tenant_id", "account_id", "id", name="uq_max_raw_receipt_scope"),
        sa.UniqueConstraint("tenant_id", "route_id", "raw_sha256", name="uq_max_raw_delivery"),
        sa.ForeignKeyConstraint(["tenant_id", "account_id", "connection_id", "route_id"],
            ["max_webhook_routes.tenant_id", "max_webhook_routes.account_id",
             "max_webhook_routes.connection_id", "max_webhook_routes.id"]),
        sa.ForeignKeyConstraint(["tenant_id", "account_id", "message_id"],
            ["messages.tenant_id", "messages.account_id", "messages.id"]),
        sa.CheckConstraint("generation > 0 AND auth_secret_version > 0 AND synthetic", name="ck_max_raw_provenance"),
        sa.CheckConstraint("raw_size BETWEEN 0 AND 65536 AND length(raw_ciphertext) <= 131072", name="ck_max_raw_size"),
        sa.CheckConstraint("state IN ('received','processed','duplicate','quarantined')", name="ck_max_raw_state"))
    op.create_index("ix_max_raw_state", "max_raw_receipts", ["tenant_id", "state", "created_at"])
    op.create_table("max_incoming_events",
        sa.Column("id", sa.UUID, primary_key=True),
        sa.Column("tenant_id", sa.UUID, sa.ForeignKey("workspaces.id"), nullable=False),
        sa.Column("account_id", sa.UUID, nullable=False), sa.Column("provider_bot_id", sa.Text, nullable=False),
        sa.Column("provider_event_id", sa.Text, nullable=False), sa.Column("semantic_hash", sa.String(64), nullable=False),
        sa.Column("first_receipt_id", sa.UUID, nullable=False), sa.Column("message_id", sa.UUID),
        sa.Column("event_id", sa.UUID), sa.Column("state", sa.Text, nullable=False),
        sa.Column("synthetic", sa.Boolean, nullable=False, server_default=sa.true()),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.UniqueConstraint("tenant_id", "account_id", "provider_bot_id", "provider_event_id",
            name="uq_max_incoming_identity"),
        sa.ForeignKeyConstraint(["tenant_id", "account_id", "first_receipt_id"],
            ["max_raw_receipts.tenant_id", "max_raw_receipts.account_id", "max_raw_receipts.id"]),
        sa.ForeignKeyConstraint(["tenant_id", "account_id", "message_id"],
            ["messages.tenant_id", "messages.account_id", "messages.id"]),
        sa.ForeignKeyConstraint(["tenant_id", "account_id", "event_id"],
            ["event_log.tenant_id", "event_log.account_id", "event_log.id"]),
        sa.CheckConstraint("synthetic AND state IN ('processed','duplicate','quarantined')", name="ck_max_incoming_state"))
    predicate = "tenant_id = NULLIF(current_setting('app.tenant_id', true), '')::uuid"
    for table in ("max_webhook_routes", "max_raw_receipts", "max_incoming_events"):
        op.execute(sa.text(f'ALTER TABLE "{table}" ENABLE ROW LEVEL SECURITY'))
        op.execute(sa.text(f'ALTER TABLE "{table}" FORCE ROW LEVEL SECURITY'))
        op.execute(sa.text(f'CREATE POLICY tenant_boundary ON "{table}" USING ({predicate}) WITH CHECK ({predicate})'))
        op.execute(sa.text(f'GRANT SELECT, INSERT, UPDATE ON "{table}" TO "{role}"'))


def downgrade():
    raise RuntimeError("Destructive downgrade disabled; use a separately verified backup")
