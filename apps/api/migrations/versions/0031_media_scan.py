"""Install the scanner schema through the supplied 0031 operation."""

from messenger_platform_api._media_scan_0031.migration import upgrade_scanner_revision


revision = "0031"
down_revision = "0030"
branch_labels = None
depends_on = None


def upgrade():
    upgrade_scanner_revision()


def downgrade():
    raise RuntimeError("media_scan_migration_0031_downgrade_refused") from None
