"""Run forward migrations with a separately supplied owner credential."""
import os
import argparse
import asyncio
from pathlib import Path
from alembic import command
from alembic.config import Config

from .inbox_views_schema import install as install_inbox_views
from .migration_check import check_schema


# Generic launchers stay on this checkpoint as gated revisions are developed.
DEFAULT_REVISION = "0030"


def _revision(value):
    if len(value) != 4 or not value.isascii() or not value.isdigit():
        raise argparse.ArgumentTypeError("Revision must contain exactly four ASCII digits")
    if not "0001" <= value <= DEFAULT_REVISION:
        raise argparse.ArgumentTypeError(f"Revision must be between 0001 and {DEFAULT_REVISION}")
    return value


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    operation = parser.add_mutually_exclusive_group()
    operation.add_argument('--check', action='store_true', help='Read-only check for model/schema drift')
    operation.add_argument('--inbox-views', action='store_true', help='Install saved Inbox views on an existing checkpoint')
    operation.add_argument('--revision', type=_revision,
                           help=f'Upgrade through this four-digit revision (default: {DEFAULT_REVISION})')
    args = parser.parse_args(argv)
    url = os.environ["DATABASE_ADMIN_URL"]
    if not url.startswith("postgresql+asyncpg://"):
        raise ValueError("PostgreSQL asyncpg admin URL required")
    runtime_role = os.getenv("DATABASE_RUNTIME_ROLE", "messenger_runtime")
    if args.inbox_views:
        asyncio.run(install_inbox_views(url, runtime_role))
        return
    if args.check:
        try:
            differences = asyncio.run(check_schema(url))
        except Exception:
            raise SystemExit("Schema comparison failed") from None
        if differences is None:
            raise SystemExit("Schema comparison requires a single revision 0030 or 0031")
        if differences:
            raise SystemExit(f"Schema drift detected (difference count = {differences})")
        print("No new upgrade operations detected")
        return
    config = Config()
    config.set_main_option("script_location", str(Path(__file__).resolve().parents[1] / "migrations"))
    config.set_main_option("sqlalchemy.url", url.replace("%", "%%"))
    config.set_main_option("runtime_role", runtime_role)
    command.upgrade(config, args.revision or DEFAULT_REVISION)
    if args.revision is None:
        asyncio.run(install_inbox_views(url, runtime_role))


if __name__ == "__main__":
    main()
