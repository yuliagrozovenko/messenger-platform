"""A bounded, separate-role capability; no direct read or mutation of notes."""
import time

from sqlalchemy import text

from messenger_platform_api.db import make_engine


class InboxRetention:
    def __init__(self, database_url):
        self.engine = make_engine(database_url, pool_size=2, max_overflow=0)
        self._due = {}

    async def initialize(self):
        async with self.engine.connect() as connection:
            safe = await connection.scalar(text("""SELECT current_user='messenger_inbox_maintenance'
                AND NOT (rolsuper OR rolcreatedb OR rolcreaterole OR rolinherit OR rolbypassrls)
                AND NOT EXISTS (SELECT 1 FROM pg_auth_members WHERE member=pg_roles.oid)
                AND NOT EXISTS (SELECT 1 FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace
                    WHERE n.nspname='public' AND c.relkind IN ('r','p','v','m') AND
                    (c.relowner=current_user::regrole OR has_table_privilege(current_user,c.oid,
                        'SELECT,INSERT,UPDATE,DELETE,TRUNCATE,REFERENCES,TRIGGER')))
                AND has_function_privilege(current_user,'public.inbox_purge_expired(uuid,integer)','EXECUTE')
                FROM pg_roles WHERE rolname=current_user"""))
            if safe is not True:
                raise RuntimeError("unsafe_inbox_retention_role")

    async def turn(self, tenant_id, *, force=False):
        tick = time.monotonic()
        if not force and self._due.get(tenant_id, 0) > tick:
            return False
        async with self.engine.begin() as connection:
            await connection.execute(text("SET LOCAL statement_timeout = '2000ms'"))
            row = (await connection.execute(text("SELECT purged_revisions,released_bytes "
                "FROM public.inbox_purge_expired(:tenant,100)"), {"tenant": tenant_id})).one()
        # At most one hundred revisions per scheduled turn; no in-memory loop
        # grows with the retained corpus. The next turn continues durable work.
        self._due[tenant_id] = tick + 5
        return row.purged_revisions > 0

    async def close(self):
        await self.engine.dispose()
