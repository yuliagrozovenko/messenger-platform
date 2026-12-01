"""Static0026 contract and owned nonempty0025→0026 PostgreSQL rehearsal."""
import asyncio
from datetime import timedelta
import os
from uuid import uuid4

from alembic import command
from alembic.config import Config
import asyncpg
import pytest
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql
from sqlalchemy.engine import make_url
from sqlalchemy.schema import CreateIndex, CreateTable

from messenger_platform_api import inbox_realtime_models as rt, models as m
from messenger_platform_api.bootstrap import create_demo
from messenger_platform_api.db import make_engine
from messenger_platform_api.schema import metadata
from test_billing_payment_migration import ROOT, URL_NAMES, _load, _scope, _reject
from test_inbox_collaboration_migration import _seed_attention, _snapshot, _verify_schema_guards

migration = _load(ROOT / "apps/api/migrations/versions/0026_inbox_realtime.py", "realtime_static_migration")


def test_realtime_static_metadata_scopes_and_finite_capacity_match():
    def normalize(value):
        return " ".join(value.split())
    statements = {normalize(statement) for statement in migration.SCHEMA_SQL}
    dialect = postgresql.dialect()
    assert migration.revision == "0026" and migration.down_revision == "0025"
    assert len(rt.TENANT_TABLES) == 5
    assert tuple(table.name for table in rt.TENANT_TABLES) == migration.TENANT_TABLES
    for table in rt.TENANT_TABLES:
        assert table.name in metadata.tables
        assert normalize(str(CreateTable(table).compile(dialect=dialect))) in statements
        for index in table.indexes:
            assert normalize(str(CreateIndex(index).compile(dialect=dialect))) in statements
        assert not {"body", "text", "title", "name", "preview", "payload", "resource_id"} & set(table.c.keys())
    assert rt.EVENT_BYTES == 128 and rt.POLICY_VERSION == 1
    assert rt.ACCOUNT_EVENT_LIMIT == 100000 and rt.TENANT_EVENT_LIMIT == 1000000
    assert (rt.ACTIVE_SESSION_LIMIT, rt.ACTIVE_MEMBER_LIMIT, rt.ACTIVE_TENANT_LIMIT) == (2, 6, 200)
    assert (rt.STREAM_LIMIT, rt.CONNECTION_LIMIT, rt.PRESENCE_LIMIT) == (10000, 1000, 1000)
    assert set(rt.RELOAD_BITS.values()) == {1, 2, 4, 8, 16, 32, 64}
    assert "policy_sequence" in rt.budgets.c
    assert not any(fk.referred_table.name.startswith("identity_")
        for table in rt.TENANT_TABLES for fk in table.foreign_key_constraints)
    personal = next(fk for fk in rt.connections.foreign_key_constraints if fk.name == "fk_inbox_stream_connection_personal")
    assert personal.column_keys == ["tenant_id", "account_id", "personal_stream_id", "membership_id", "user_id", "membership_generation"]
    assert {"mfa_generation", "recovery_generation"} <= set(rt.connections.c.keys())


def test_realtime_guards_seal_metadata_append_and_bounded_pressure_cleanup():
    for statement in migration.FUNCTION_SQL.values():
        assert "SET search_path = pg_catalog, public" in statement and "SECURITY DEFINER" not in statement
        assert "USING ERRCODE='23514'" in statement and "EXECUTE " not in statement
    compact = migration.COMPACTION_SQL
    assert "SECURITY DEFINER SET search_path = pg_catalog, public" in compact
    assert "batch_limit>100" in compact and "LIMIT batch_limit" in compact and "SKIP LOCKED" in compact
    assert "workspace_pressure" in compact and "HAVING sum(event_rows)>=100000" in compact
    assert "next_sequence=" not in compact and "retained_floor=prefix_floor" in compact
    assert "GET DIAGNOSTICS actual_removed=ROW_COUNT" in compact
    assert "policy_sequence=" not in compact
    assert "NEW.policy_sequence<OLD.policy_sequence" in migration.FUNCTION_SQL["inbox_realtime_budget_guard"]
    assert "OLD.closed_at IS NOT NULL" in migration.FUNCTION_SQL["inbox_stream_connection_guard"]
    assert "NEW.heartbeat_sequence<=OLD.heartbeat_sequence" in migration.FUNCTION_SQL["inbox_presence_guard"]
    counted = migration.FUNCTION_SQL["inbox_refresh_stream_counted_guard"]
    assert "sequence=NEW.next_sequence" in counted and "exact reserved stream capacity" in counted
    assert "DEFERRABLE INITIALLY DEFERRED" in migration.TRIGGER_SQL[1]


async def _seed_rt(runtime, case, actor):
    shared, personal, connection, presence = (uuid4() for _ in range(4))
    async with _scope(runtime, tenant=case["tenant"]) as session:
        now = await session.scalar(sa.select(sa.func.clock_timestamp()))
        await session.execute(rt.budgets.insert().values(tenant_id=case["tenant"]))
        common = {"tenant_id": case["tenant"], "account_id": case["account"], "synthetic": True}
        await session.execute(rt.streams.insert().values(id=shared, kind="shared", **common))
        await session.execute(rt.streams.insert().values(id=personal, kind="personal", membership_id=actor["id"],
            user_id=actor["user_id"], membership_generation=actor["access_generation"], **common))
        await session.execute(rt.streams.update().where(rt.streams.c.tenant_id == case["tenant"]).values(is_counted=True))
        await session.execute(rt.budgets.update().where(rt.budgets.c.tenant_id == case["tenant"]).values(stream_rows=2))
        event_ids = []
        for sequence in (1, 2, 3):
            identifier = uuid4()
            event_ids.append(identifier)
            await session.execute(rt.streams.update().where(rt.streams.c.id == shared).values(next_sequence=sequence,
                event_rows=sequence, retained_bytes=sequence*128))
            await session.execute(rt.events.insert().values(id=identifier, stream_id=shared, sequence=sequence, reload_mask=1,
                occurred_at=now-timedelta(days=2) if sequence<3 else now, **common))
            await session.execute(rt.budgets.update().where(rt.budgets.c.tenant_id == case["tenant"])
                .values(event_rows=sequence, retained_bytes=sequence*128))
        lease = {"id": connection, "membership_id": actor["id"], "user_id": actor["user_id"],
            "membership_generation": actor["access_generation"], "session_id": uuid4(), "mfa_generation": 0,
            "recovery_generation": 0, "shared_stream_id": shared, "personal_stream_id": personal,
            "process_key": "synthetic-migration", "expires_at": now+timedelta(seconds=25),
            "hard_expires_at": now+timedelta(minutes=5), "created_at": now, "updated_at": now, **common}
        await session.execute(rt.connections.insert().values(**lease))
        await session.execute(rt.presence.insert().values(id=presence, connection_id=connection,
            conversation_id=case["conversation"], membership_id=actor["id"], user_id=actor["user_id"],
            membership_generation=actor["access_generation"], session_id=lease["session_id"], viewing=True, typing="none",
            heartbeat_sequence=1, view_expires_at=now+timedelta(seconds=20), created_at=now, updated_at=now, **common))
        await session.execute(rt.budgets.update().where(rt.budgets.c.tenant_id == case["tenant"])
            .values(connection_rows=1, presence_rows=1))
    return {"shared": shared, "personal": personal, "lease": lease, "presence": presence, "events": event_ids}


async def _verify_rt_guards(admin, runtime, case, foreign, fixture):
    tenant = case["tenant"]
    for table in rt.TENANT_TABLES:
        await _reject(runtime, table.delete(), tenant=tenant, state="42501")
    await _reject(runtime, rt.events.update().where(rt.events.c.id == fixture["events"][0]).values(reload_mask=2),
        tenant=tenant, state="42501")
    await _reject(admin, rt.events.update().where(rt.events.c.id == fixture["events"][0]).values(reload_mask=2), state="23514")
    await _reject(runtime, rt.streams.update().where(rt.streams.c.id == fixture["shared"]).values(retained_floor=1,
        event_rows=2, retained_bytes=256), tenant=tenant, state="23514")
    await _reject(runtime, rt.streams.update().where(rt.streams.c.id == fixture["shared"]).values(next_sequence=4,
        event_rows=4, retained_bytes=512), tenant=tenant, state="23514")
    await _reject(runtime, rt.streams.insert().values(id=uuid4(), tenant_id=tenant, account_id=case["account"],
        kind="personal", membership_id=foreign["id"], user_id=foreign["user_id"], membership_generation=1),
        tenant=tenant, state="23514")
    await _reject(runtime, rt.budgets.update().where(rt.budgets.c.tenant_id == tenant).values(policy_sequence=-1),
        tenant=tenant, state="23514")
    await _reject(runtime, rt.budgets.update().where(rt.budgets.c.tenant_id == tenant).values(event_rows=2, retained_bytes=256),
        tenant=tenant, state="23514")
    await _reject(runtime, rt.presence.update().where(rt.presence.c.id == fixture["presence"]).values(heartbeat_sequence=1),
        tenant=tenant, state="23514")
    await _reject(runtime, rt.presence.update().where(rt.presence.c.id == fixture["presence"])
        .values(heartbeat_sequence=2, conversation_id=uuid4()), tenant=tenant, state="23503")
    await _reject(runtime, rt.connections.update().where(rt.connections.c.id == fixture["lease"]["id"])
        .values(version=2, mfa_generation=1), tenant=tenant, state="23514")
    await _reject(runtime, "SELECT * FROM public.inbox_realtime_compact(:tenant,100)", {"tenant": tenant},
        tenant=tenant, state="42501")
    async with _scope(runtime, tenant=tenant) as session:
        now = await session.scalar(sa.select(sa.func.clock_timestamp()))
        await session.execute(rt.presence.update().where(rt.presence.c.id == fixture["presence"])
            .values(heartbeat_sequence=2, viewing=False, view_expires_at=now, updated_at=now))
    async with admin.begin() as connection:
        await connection.execute(sa.text('SET LOCAL ROLE "messenger_inbox_realtime_maintenance"'))
        assert (await connection.execute(sa.text("SELECT * FROM public.inbox_realtime_compact(:tenant,1)"),
            {"tenant": tenant})).one() == (1, 0, 0, 0, 128)
        await connection.execute(sa.text("RESET ROLE"))
        assert await connection.scalar(sa.select(rt.presence.c.heartbeat_sequence)
            .where(rt.presence.c.id == fixture["presence"])) == 2
    await _reject(runtime, rt.presence.update().where(rt.presence.c.id == fixture["presence"])
        .values(heartbeat_sequence=1, viewing=True), tenant=tenant, state="23514")
    async with _scope(runtime, tenant=tenant) as session:
        await session.execute(rt.budgets.update().where(rt.budgets.c.tenant_id == tenant).values(policy_sequence=1))
        await session.execute(rt.connections.update().where(rt.connections.c.id == fixture["lease"]["id"])
            .values(version=2, closed_at=sa.func.clock_timestamp(), updated_at=sa.func.clock_timestamp()))
    await _reject(runtime, rt.budgets.update().where(rt.budgets.c.tenant_id == tenant).values(policy_sequence=0),
        tenant=tenant, state="23514")
    await _reject(runtime, rt.connections.update().where(rt.connections.c.id == fixture["lease"]["id"])
        .values(version=3, closed_at=None), tenant=tenant, state="23514")
    async with admin.begin() as connection:
        await connection.execute(sa.text('SET LOCAL ROLE "messenger_inbox_realtime_maintenance"'))
        result = (await connection.execute(sa.text("SELECT * FROM public.inbox_realtime_compact(:tenant,100)"),
            {"tenant": tenant})).one()
        assert result == (1, 1, 1, 0, 128)
        assert (await connection.execute(sa.text("SELECT * FROM public.inbox_realtime_compact(:tenant,100)"),
            {"tenant": tenant})).one() == (0, 0, 0, 0, 0)
        await connection.execute(sa.text("RESET ROLE"))
        row = (await connection.execute(sa.select(rt.streams).where(rt.streams.c.id == fixture["shared"]))).mappings().one()
        assert (row["next_sequence"], row["retained_floor"], row["event_rows"], row["retained_bytes"]) == (3, 2, 1, 128)
        budget = (await connection.execute(sa.select(rt.budgets).where(rt.budgets.c.tenant_id == tenant))).mappings().one()
        assert (budget["event_rows"], budget["retained_bytes"], budget["connection_rows"], budget["presence_rows"],
            budget["stream_rows"], budget["policy_sequence"]) == (1, 128, 0, 0, 2, 1)
    for bound in (0, 101):
        await _reject(admin, "SELECT * FROM public.inbox_realtime_compact(:tenant,:bound)",
            {"tenant": tenant, "bound": bound}, state="23514")
    # Seed an internally consistent full account in this exclusively owned
    # rehearsal database. All events are young: pressure must still free room.
    async with admin.begin() as connection:
        await connection.execute(sa.text("ALTER TABLE public.inbox_refresh_events DISABLE TRIGGER inbox_refresh_event_guard"))
        await connection.execute(sa.text("""INSERT INTO public.inbox_refresh_events
            (id,tenant_id,account_id,stream_id,sequence,reload_mask)
            SELECT gen_random_uuid(),:tenant,:account,:stream,sequence,1 FROM generate_series(4,100002) sequence"""),
            {"tenant": tenant, "account": case["account"], "stream": fixture["shared"]})
        await connection.execute(rt.streams.update().where(rt.streams.c.id == fixture["shared"])
            .values(next_sequence=100002, event_rows=100000, retained_bytes=12800000))
        await connection.execute(rt.budgets.update().where(rt.budgets.c.tenant_id == tenant)
            .values(event_rows=100000, retained_bytes=12800000))
        await connection.execute(sa.text("SET CONSTRAINTS ALL IMMEDIATE"))
        await connection.execute(sa.text("ALTER TABLE public.inbox_refresh_events ENABLE TRIGGER inbox_refresh_event_guard"))
    async with admin.begin() as connection:
        await connection.execute(sa.text('SET LOCAL ROLE "messenger_inbox_realtime_maintenance"'))
        assert (await connection.execute(sa.text("SELECT * FROM public.inbox_realtime_compact(:tenant,7)"),
            {"tenant": tenant})).one() == (7, 0, 0, 0, 896)
        await connection.execute(sa.text("RESET ROLE"))
        row = (await connection.execute(sa.select(rt.streams).where(rt.streams.c.id == fixture["shared"]))).mappings().one()
        assert (row["next_sequence"], row["retained_floor"], row["event_rows"], row["retained_bytes"]) == (100002, 9, 99993, 12799104)


async def test_actual_0026_preserves_nonempty_0025_and_enforces_realtime_scope_retention():
    values = [os.getenv(name) for name in URL_NAMES]
    if not all(values):
        pytest.skip("Dedicated local PostgreSQL roles required for realtime migration rehearsal")
    sources = [make_url(value) for value in values]
    for source in sources:
        if source.drivername != "postgresql+asyncpg" or source.host != "127.0.0.1" or source.port != 55432 or source.database != "messenger_platform_test":
            pytest.fail("Realtime migration refuses another database or remote host")
    name, marker = "mp_realtime_"+uuid4().hex, uuid4().hex
    control = await asyncpg.connect(host=sources[0].host, port=sources[0].port, user=sources[0].username,
        password=sources[0].password, database="postgres")
    targets = [source.set(database=name).render_as_string(hide_password=False) for source in sources]
    config = Config()
    config.set_main_option("script_location", str(ROOT / "apps/api/migrations"))
    config.set_main_option("sqlalchemy.url", targets[0].replace("%", "%%"))
    created, engines = False, []
    try:
        await control.execute(f'CREATE DATABASE "{name}"')
        created = True
        await control.execute(f'COMMENT ON DATABASE "{name}" IS \'{marker}\'')
        await asyncio.to_thread(command.upgrade, config, "0018")
        admin = make_engine(targets[0], pool_size=2, max_overflow=0)
        runtime = make_engine(targets[1], pool_size=2, max_overflow=0)
        engines += [admin, runtime]
        demos = [await create_demo(admin, name="Synthetic realtime preservation "+suffix) for suffix in ("A", "B")]
        async with admin.begin() as connection:
            cases = [await _seed_attention(connection, demo) for demo in demos]
        await admin.dispose()
        await asyncio.to_thread(command.upgrade, config, "0025")
        actor = await _verify_schema_guards(admin, runtime, cases)
        async with admin.connect() as connection:
            tables = (await connection.execute(sa.text("SELECT relname FROM pg_class WHERE relnamespace='public'::regnamespace "
                "AND relkind='r' AND relname<>'alembic_version' ORDER BY relname"))).scalars().all()
            before = await _snapshot(connection, tables)
            functions = dict((await connection.execute(sa.text("SELECT proname,pg_get_functiondef(oid) FROM pg_proc "
                "WHERE pronamespace='public'::regnamespace ORDER BY proname"))).all())
        await admin.dispose()
        await runtime.dispose()
        await asyncio.to_thread(command.upgrade, config, "0026")
        async with admin.connect() as connection:
            assert await _snapshot(connection, tables) == before
            current_functions = dict((await connection.execute(sa.text("SELECT proname,pg_get_functiondef(oid) FROM pg_proc "
                "WHERE pronamespace='public'::regnamespace ORDER BY proname"))).all())
            assert {name: current_functions[name] for name in functions} == functions
            assert await connection.scalar(sa.text("SELECT version_num FROM alembic_version")) == "0026"
            foreign = (await connection.execute(sa.select(m.memberships).where(m.memberships.c.tenant_id == cases[1]["tenant"]))).mappings().one()
            for table in rt.TENANT_TABLES:
                forced = (await connection.execute(sa.text("SELECT relrowsecurity,relforcerowsecurity FROM pg_class WHERE relname=:name"),
                    {"name": table.name})).one()
                assert forced == (True, True)
                for role in (sources[2].username, sources[3].username, sources[4].username, "messenger_inbox_maintenance", rt.MAINTENANCE_ROLE):
                    assert not await connection.scalar(sa.text("SELECT has_table_privilege(:role,:table,'SELECT')"),
                        {"role": role, "table": table.name})
            assert not await connection.scalar(sa.text("SELECT has_function_privilege('messenger_inbox_maintenance',"
                "'public.inbox_realtime_compact(uuid,integer)','EXECUTE')"))
            assert not await connection.scalar(sa.text("SELECT has_function_privilege(:role,'public.inbox_purge_expired(uuid,integer)','EXECUTE')"),
                {"role": rt.MAINTENANCE_ROLE})
        fixture = await _seed_rt(runtime, cases[0], actor)
        async with _scope(runtime) as session:
            for table in rt.TENANT_TABLES:
                assert not await session.scalar(sa.select(sa.func.count()).select_from(table))
        async with _scope(runtime, tenant=cases[1]["tenant"]) as session:
            for table in rt.TENANT_TABLES:
                assert not await session.scalar(sa.select(sa.func.count()).select_from(table))
        await _verify_rt_guards(admin, runtime, cases[0], foreign, fixture)
    finally:
        for engine in engines:
            await engine.dispose()
        if created:
            saved = await control.fetchval("SELECT shobj_description(oid,'pg_database') FROM pg_database WHERE datname=$1", name)
            if saved != marker:
                raise RuntimeError("Owned realtime target marker changed; refusing cleanup")
            await control.execute("SELECT pg_terminate_backend(pid) FROM pg_stat_activity WHERE datname=$1 AND pid<>pg_backend_pid()", name)
            await control.execute(f'DROP DATABASE "{name}"')
        await control.close()
