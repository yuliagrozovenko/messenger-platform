"""Run a schema comparison on a dedicated read-only administrator connection."""
import asyncio
import time

from sqlalchemy.ext import asyncio as sa_asyncio
from sqlalchemy.pool import NullPool

from ._media_scan_0031.schema_comparison import ReadOnlySchemaComparison


def _compare(connection, url, deadline):
    with connection.exec_driver_sql("""SELECT current_database(), current_user::text, session_user::text,
        oid::bigint, to_regclass('public.alembic_version') IS NOT NULL
        FROM pg_catalog.pg_database WHERE datname = current_database()""") as result:
        database, administrator, login, oid, has_version = result.one()
    if (url.database is not None and database != url.database) or (url.username is not None and login != url.username):
        raise RuntimeError("schema_check_connection_identity_mismatch")
    if not has_version:
        return None
    with connection.exec_driver_sql(
        "SELECT version_num FROM public.alembic_version LIMIT 2"
    ) as result:
        heads = result.scalars().all()
    if heads not in (["0030"], ["0031"]):
        return None
    checker = ReadOnlySchemaComparison(connection, expected_database=database, expected_database_oid=oid,
        expected_roles=(administrator, login), deadline=deadline)
    summary = checker.check_previous() if heads == ["0030"] else checker.check_scanner()
    return summary["difference_count"]


async def _run_check(url):
    deadline = time.monotonic() + 120
    engine = sa_asyncio.create_async_engine(url, hide_parameters=True, poolclass=NullPool, connect_args={
        "timeout": 5, "command_timeout": 3, "server_settings": {
            "default_transaction_read_only": "on", "search_path": "public",
            "statement_timeout": "2000ms", "lock_timeout": "1000ms",
        },
    })
    try:
        connection = await engine.connect()
        try:
            await connection.begin()
            for statement in (
                "SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY",
                "SET LOCAL search_path = pg_catalog, public",
                "SET LOCAL statement_timeout = '2000ms'",
                "SET LOCAL lock_timeout = '1000ms'",
            ):
                (await connection.exec_driver_sql(statement)).close()
            differences = await connection.run_sync(_compare, engine.url, deadline)
            await connection.rollback()
        except BaseException:
            # The owned operation has returned. Discard its read-only transport
            # before closing the wrapper so it cannot send a rollback on failure.
            await connection.invalidate()
            await connection.close()
            raise
        await connection.close()
        return differences
    finally:
        await engine.dispose()


async def check_schema(url):
    """Return the difference count, or None if the physical head is unsupported."""
    worker = asyncio.create_task(_run_check(url))
    try:
        return await asyncio.shield(worker)
    except asyncio.CancelledError:
        # Drain the original bounded operation even if the caller cancels twice.
        while not worker.done():
            try:
                await asyncio.shield(worker)
            except asyncio.CancelledError:
                continue
            except Exception:
                break
        if not worker.cancelled():
            worker.exception()
        raise
