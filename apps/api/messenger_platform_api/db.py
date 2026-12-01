from contextlib import asynccontextmanager
import os
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine


def make_engine(url, *, pool_size=None, max_overflow=None):
    # Explicit kwargs override environment; existing deployments retain 10+10.
    # Bounded local load children can each reserve a known connection budget.
    pool_size = int(os.getenv("DATABASE_POOL_SIZE", "10")) if pool_size is None else pool_size
    max_overflow = int(os.getenv("DATABASE_MAX_OVERFLOW", "10")) if max_overflow is None else max_overflow
    if type(pool_size) is not int or not 1 <= pool_size <= 100:
        raise ValueError("database_pool_size_invalid")
    if type(max_overflow) is not int or not 0 <= max_overflow <= 100:
        raise ValueError("database_max_overflow_invalid")
    return create_async_engine(url, pool_pre_ping=True, pool_size=pool_size, max_overflow=max_overflow,
                               echo=False, hide_parameters=True)


async def set_tenant(session: AsyncSession, tenant_id: UUID):
    # true = transaction-local. A pooled connection never retains this context.
    await session.execute(text("SELECT set_config('app.tenant_id', :tenant, true)"),
                          {"tenant": str(tenant_id)})


@asynccontextmanager
async def tenant_session(engine, tenant_id: UUID):
    async with AsyncSession(engine) as session:
        async with session.begin():
            await set_tenant(session, tenant_id)
            yield session
