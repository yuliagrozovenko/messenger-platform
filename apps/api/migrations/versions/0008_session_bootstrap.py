"""Recover the same per-session CSRF token without rotating another tab's token."""
import sqlalchemy as sa
from alembic import op

revision = "0008"
down_revision = "0007"
branch_labels = None
depends_on = None


def upgrade():
    # Existing random tokens cannot be recovered from their verifier. Their
    # sessions still work in open tabs, but bootstrap requires a new login.
    op.add_column("user_sessions", sa.Column("csrf_ciphertext", sa.Text))


def downgrade():
    raise RuntimeError("Destructive downgrade disabled; use a separately verified backup")
