"""Public HTTPS endpoints require durable ownership verification before delivery."""
import ipaddress
import re
from urllib.parse import urlsplit

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import UUID
from alembic import context, op

revision = "0009"
down_revision = "0008"
branch_labels = None
depends_on = None


def upgrade():
    role = context.config.get_main_option("runtime_role", "messenger_runtime")
    if not re.fullmatch(r"[a-z_][a-z0-9_]*", role):
        raise ValueError("unsafe runtime role identifier")
    for column in (
        sa.Column("transport_mode", sa.Text, nullable=False, server_default="public_https"),
        sa.Column("verification_state", sa.Text, nullable=False, server_default="pending"),
        sa.Column("verification_generation", sa.Integer, nullable=False, server_default="1"),
        sa.Column("verified_at", sa.DateTime(timezone=True)),
        sa.Column("schema_version", sa.Text, nullable=False, server_default="v1"),
    ):
        op.add_column("webhook_endpoints", column)
    # Preserve only explicitly recognized legacy dev URLs. Nothing is silently
    # ownership-verified, and every actual attempt still checks deployment policy.
    connection = op.get_bind()
    for row in connection.execute(sa.text("SELECT id,url FROM webhook_endpoints")).mappings():
        try:
            parsed = urlsplit(row["url"])
            address = ipaddress.ip_address(parsed.hostname or "")
            local = (parsed.scheme == "http" and parsed.username is None and parsed.password is None
                and not parsed.fragment and address.is_loopback
                and not (address.version == 6 and address.ipv4_mapped is not None)
                and parsed.port is not None and 1024 <= parsed.port <= 65535)
        except ValueError:
            local = False
        if local:
            connection.execute(sa.text("UPDATE webhook_endpoints SET transport_mode='development_loopback', "
                "verification_state='development_exempt' WHERE id=:id"), {"id": row["id"]})
    op.create_check_constraint("ck_webhook_verification_mode", "webhook_endpoints",
        "(transport_mode='public_https' AND verification_state IN ('pending','verified')) OR "
        "(transport_mode='development_loopback' AND verification_state='development_exempt')")
    op.create_check_constraint("ck_webhook_endpoint_version", "webhook_endpoints",
        "verification_generation > 0 AND schema_version='v1'")
    op.create_table("webhook_verifications",
        sa.Column("id", UUID(as_uuid=True), primary_key=True),
        sa.Column("tenant_id", UUID(as_uuid=True), sa.ForeignKey("workspaces.id"), nullable=False),
        sa.Column("account_id", UUID(as_uuid=True), nullable=False),
        sa.Column("endpoint_id", UUID(as_uuid=True), nullable=False),
        sa.Column("idempotency_key", sa.String(128), nullable=False),
        sa.Column("generation", sa.Integer, nullable=False), sa.Column("secret_version", sa.Integer, nullable=False),
        sa.Column("challenge_ciphertext", sa.Text), sa.Column("state", sa.Text, nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("attempt_token", UUID(as_uuid=True)), sa.Column("claim_expires_at", sa.DateTime(timezone=True)),
        sa.Column("last_http_status", sa.Integer), sa.Column("last_error", sa.Text),
        sa.Column("finished_at", sa.DateTime(timezone=True)),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.CheckConstraint("state IN ('pending','verifying','succeeded','failed','expired','cancelled')", name="ck_webhook_verification_state"),
        sa.UniqueConstraint("tenant_id", "endpoint_id", "idempotency_key", name="uq_webhook_verification_request"),
        sa.ForeignKeyConstraint(["tenant_id", "account_id", "endpoint_id"],
            ["webhook_endpoints.tenant_id", "webhook_endpoints.account_id", "webhook_endpoints.id"]))
    op.create_index("uq_webhook_verification_active", "webhook_verifications", ["endpoint_id"], unique=True,
        postgresql_where=sa.text("state IN ('pending','verifying')"))
    op.create_index("ix_webhook_verification_due", "webhook_verifications", ["tenant_id", "state", "created_at"])
    op.execute("ALTER TABLE webhook_verifications ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE webhook_verifications FORCE ROW LEVEL SECURITY")
    predicate = "tenant_id = NULLIF(current_setting('app.tenant_id',true),'')::uuid"
    op.execute(f"CREATE POLICY tenant_boundary ON webhook_verifications USING ({predicate}) WITH CHECK ({predicate})")
    op.execute(f'GRANT SELECT,INSERT,UPDATE ON webhook_verifications TO "{role}"')


def downgrade():
    raise RuntimeError("Destructive downgrade disabled; use a separately verified backup")
