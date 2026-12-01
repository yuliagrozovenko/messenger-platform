"""Atomic invitation email intent remains behind the existing tenant RLS boundary."""
from alembic import op
import sqlalchemy as sa

revision = "0012"
down_revision = "0011"
branch_labels = None
depends_on = None


def upgrade():
    # Historical local deliveries cannot be reconstructed from token verifiers.
    # They remain explicit legacy rows and are never automatically resent.
    columns = [
        sa.Column("mail_state", sa.Text, nullable=False, server_default="legacy"),
        sa.Column("mail_ciphertext", sa.Text),
        sa.Column("mail_attempts", sa.Integer, nullable=False, server_default="0"),
        sa.Column("mail_next_attempt_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("mail_claim_id", sa.UUID),
        sa.Column("mail_claim_expires_at", sa.DateTime(timezone=True)),
        sa.Column("mail_last_error", sa.Text),
        sa.Column("mail_delivered_at", sa.DateTime(timezone=True)),
    ]
    for column in columns:
        op.add_column("workspace_invitations", column)
    op.create_check_constraint("ck_invitation_mail_state", "workspace_invitations",
        "mail_state IN ('legacy','pending','dispatching','delivered','dead_letter','canceled','expired')")
    op.create_check_constraint("ck_invitation_mail_attempts", "workspace_invitations", "mail_attempts >= 0 AND mail_attempts <= 12")
    op.create_index("ix_invitation_mail_ready", "workspace_invitations", ["tenant_id", "mail_state", "mail_next_attempt_at"])


def downgrade():
    raise RuntimeError("Destructive downgrade disabled")
