"""Bound recovery scans to observed MAX results still awaiting projection.

The partial index changes no rows, functions, RLS policies or role capabilities.
"""
from alembic import op
import sqlalchemy as sa

revision = "0027"
down_revision = "0026"
branch_labels = None
depends_on = None

INDEX_SQL = (
    "CREATE INDEX ix_max_result_projection_pending ON message_attempts "
    "(tenant_id, account_id, created_at, id) WHERE result_evidence @> "
    "'{\"proof_version\": 1,\"projection_pending\": true}'::jsonb"
)


def upgrade():
    op.execute(sa.text(INDEX_SQL))


def downgrade():
    raise RuntimeError("Destructive downgrade disabled; use a separately verified backup")
