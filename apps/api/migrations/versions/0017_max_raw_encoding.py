"""Keep unsupported encoding quarantine separate from a later valid retry."""

import sqlalchemy as sa
from alembic import op

revision = "0017"
down_revision = "0016"
branch_labels = None
depends_on = None


def upgrade():
    # Existing v1 ciphertext omitted encoding. Preserve it as explicit legacy
    # rather than guessing whether its original header meant identity or gzip.
    op.add_column("max_raw_receipts", sa.Column("content_encoding", sa.Text,
        nullable=False, server_default="legacy"))
    op.create_check_constraint("ck_max_raw_encoding", "max_raw_receipts",
        "content_encoding IN ('identity','unsupported','legacy')")
    op.drop_constraint("uq_max_raw_delivery", "max_raw_receipts", type_="unique")
    op.create_unique_constraint("uq_max_raw_delivery", "max_raw_receipts",
        ["tenant_id", "route_id", "raw_sha256", "content_encoding"])


def downgrade():
    raise RuntimeError("Destructive downgrade disabled; use a separately verified backup")
