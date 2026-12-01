"""Bounded refresh compaction through a separate sealed SQL capability."""
import asyncio
from collections import OrderedDict
import time

from sqlalchemy import text

from messenger_platform_api.db import make_engine


class InboxRealtimeRetention:
    def __init__(self, database_url):
        self.engine = make_engine(database_url, pool_size=2, max_overflow=0)
        self._due = OrderedDict()

    async def initialize(self):
        async with self.engine.connect() as connection:
            safe = await connection.scalar(text("""SELECT current_user='messenger_inbox_realtime_maintenance'
                AND NOT (rolsuper OR rolcreatedb OR rolcreaterole OR rolinherit OR rolbypassrls)
                AND NOT EXISTS (SELECT 1 FROM pg_auth_members WHERE member=pg_roles.oid)
                AND NOT has_schema_privilege(current_user,'public','CREATE')
                AND NOT EXISTS (SELECT 1 FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace
                    WHERE n.nspname='public' AND c.relkind IN ('r','p','v','m') AND
                    (c.relowner=current_user::regrole OR has_table_privilege(current_user,c.oid,
                        'SELECT,INSERT,UPDATE,DELETE,TRUNCATE,REFERENCES,TRIGGER')))
                AND has_function_privilege(current_user,'public.inbox_realtime_compact(uuid,integer)','EXECUTE')
                AND NOT has_function_privilege(current_user,'public.inbox_purge_expired(uuid,integer)','EXECUTE')
                FROM pg_roles WHERE rolname=current_user"""))
            if safe is not True:
                raise RuntimeError("unsafe_inbox_realtime_retention_role")

    async def turn(self, tenant_id, *, force=False):
        tick = time.monotonic()
        if not force and self._due.get(tenant_id, 0) > tick:
            return False
        async with asyncio.timeout(2.5):
            async with self.engine.begin() as connection:
                await connection.execute(text("SET LOCAL statement_timeout = '2000ms'"))
                row = (await connection.execute(text("SELECT deleted_events,deleted_connections,deleted_presence,deleted_streams "
                    "FROM public.inbox_realtime_compact(:tenant,100)"), {"tenant": tenant_id})).one()
        self._due[tenant_id] = tick + 5
        self._due.move_to_end(tenant_id)
        if len(self._due) > 1000:
            self._due.popitem(last=False)
        return any(value > 0 for value in row)

    async def close(self):
        await self.engine.dispose()
