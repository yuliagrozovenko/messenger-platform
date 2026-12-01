"""Attribute user-session and integration mutations without storing credentials."""
from alembic import op
import sqlalchemy as sa

revision = "0004"
down_revision = "0003"
branch_labels = None
depends_on = None


def upgrade():
    # Audit identities are intentionally retained after an identity is deleted.
    op.add_column("audit_log", sa.Column("actor_user_id", sa.UUID, nullable=True))


def downgrade():
    raise RuntimeError("Destructive downgrade disabled")
