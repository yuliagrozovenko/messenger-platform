"""Expand user/chat addressing while preserving old request hash replays."""
from alembic import op
import sqlalchemy as sa

revision = "0013"
down_revision = "0012"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("messages", sa.Column("destination_kind", sa.Text, nullable=False, server_default="chat"))
    op.add_column("messages", sa.Column("destination_id", sa.Text))
    op.add_column("messages", sa.Column("observed_provider_chat_id", sa.Text))
    op.add_column("messages", sa.Column("synthetic", sa.Boolean, nullable=False, server_default=sa.true()))
    op.add_column("messages", sa.Column("request_hash_version", sa.Integer, nullable=False, server_default="1"))
    # Every old inbound/outbound destination was explicitly a chat. Do not
    # fabricate observed provider evidence or recompute historical hashes.
    op.execute(sa.text("UPDATE messages SET destination_id=chat_id"))
    op.alter_column("messages", "destination_id", nullable=False)
    op.alter_column("messages", "chat_id", nullable=True)
    op.create_check_constraint("ck_message_request_hash_version", "messages", "request_hash_version IN (1,2)")
    op.create_check_constraint("ck_message_destination", "messages",
        "destination_kind IN ('chat','user') AND length(destination_id) BETWEEN 1 AND 512 AND "
        "((destination_kind='chat' AND chat_id IS NOT NULL AND chat_id=destination_id) OR "
        "(destination_kind='user' AND chat_id IS NULL))")
    op.drop_index("uq_inbound_provider_message", table_name="messages")
    op.create_index("uq_inbound_provider_message", "messages",
        ["tenant_id", "account_id", "destination_kind", "destination_id", "provider_message_id"], unique=True,
        postgresql_where=sa.text("direction='inbound' AND provider_message_id IS NOT NULL"))


def downgrade():
    raise RuntimeError("Destructive downgrade disabled; use a separately verified backup")
