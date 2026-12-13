"""Dispatch online upgrades and the separate supplied-connection scanner installation."""

import asyncio

from alembic import context
from alembic.util import CommandError
from sqlalchemy.ext.asyncio import create_async_engine

from messenger_platform_api._media_scan_0031.migration import INSTALLATION_ATTRIBUTE, run_scanner_environment
from messenger_platform_api.schema import metadata


_LEGACY_TARGETS = frozenset(f"{revision:04d}" for revision in range(1, 31))


def apply(connection):
    context.configure(connection=connection, target_metadata=metadata)
    with context.begin_transaction():
        context.run_migrations()


async def online():
    engine = create_async_engine(context.config.get_main_option("sqlalchemy.url"), hide_parameters=True)
    try:
        async with engine.connect() as connection:
            await connection.run_sync(apply)
    finally:
        # A refused cutover must not leave an idle backend on the closing event loop.
        await engine.dispose()


def dispatch():
    attributes = context.config.attributes
    if "connection" in attributes or INSTALLATION_ATTRIBUTE in attributes:
        run_scanner_environment()
        return

    # Read the raw destination from the installed EnvironmentContext proxy.
    # get_revision_argument() normalizes aliases and can hide later tuple targets.
    options = getattr(getattr(context, "_proxy", None), "context_opts", None)
    target = options.get("destination_rev") if type(options) is dict else None
    if (context.is_offline_mode() is not False or type(target) is not str or target not in _LEGACY_TARGETS
            or options.get("starting_rev") is not None):
        raise CommandError("Use an explicit online revision from 0001 to 0030")
    asyncio.run(online())


dispatch()
