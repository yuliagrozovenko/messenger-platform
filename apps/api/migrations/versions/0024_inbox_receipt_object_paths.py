"""Apply recursive receipt payload restrictions only to JSON objects.

0022's keyvalue() method visited scalar receipt UUIDs and rejected normal
metadata. The forward correction preserves all frozen responses and still
rejects private payload keys at every nested object level.
"""
from alembic import op

revision = "0024"
down_revision = "0023"
branch_labels = None
depends_on = None

CONSTRAINT_SQL = (
    "jsonb_typeof(response_snapshot)='object' AND pg_column_size(response_snapshot)<=16384 "
    "AND NOT jsonb_path_exists(response_snapshot, '$.** ? (@.type() == \"object\").keyvalue() ? "
    "(@.key == \"body\" || @.key == \"text\" || @.key == \"title\" || "
    "@.key == \"name\" || @.key == \"snippet\" || @.key == \"preview\")')"
)


def upgrade():
    op.drop_constraint("ck_inbox_change_response", "inbox_changes", type_="check")
    op.create_check_constraint("ck_inbox_change_response", "inbox_changes", CONSTRAINT_SQL)


def downgrade():
    raise RuntimeError("Destructive downgrade disabled; use a separately verified backup")
