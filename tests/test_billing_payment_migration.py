"""Actual0019→0020 payment rehearsal in a marked, exclusively owned local database."""
import asyncio
from contextlib import asynccontextmanager
from datetime import timedelta
import importlib.util
import os
from pathlib import Path
from uuid import UUID, uuid4

from alembic import command
from alembic.config import Config
import asyncpg
import pytest
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql
from sqlalchemy.engine import make_url
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.schema import CreateIndex, CreateTable

from messenger_platform_api import billing_models as bm, billing_payment_models as pm
from messenger_platform_api.bootstrap import create_demo
from messenger_platform_api.db import make_engine, set_tenant
from messenger_platform_api.schema import metadata
from test_postgres import purge_fixture_tenants

ROOT = Path(__file__).resolve().parents[1]
URL_NAMES = ("TEST_DATABASE_ADMIN_URL", "TEST_DATABASE_URL", "TEST_IDENTITY_DATABASE_URL",
             "TEST_BILLING_FAKE_DATABASE_URL", "TEST_BILLING_INGRESS_DATABASE_URL")


def _load(path, name):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_payment_schema_static_sql_and_scoped_deferred_intent_match_metadata():
    migration = _load(ROOT / "apps/api/migrations/versions/0020_billing_payments.py", "payment_migration_contract")
    dialect = postgresql.dialect()
    def normalize(statement):
        return " ".join(statement.split())
    statements = {normalize(statement) for statement in migration.SCHEMA_SQL}
    for table in (*pm.TENANT_TABLES, *pm.MERCHANT_TABLES):
        compiled = normalize(str(CreateTable(table).compile(dialect=dialect)))
        if table is pm.fake_events:
            #0020 captured the v1 protocol.0021 expands this CHECK without
            # rewriting the applied migration or existing event evidence.
            compiled = compiled.replace("'payment.succeeded','payment.failed','refund.succeeded','refund.failed',"
                "'dispute.opened','dispute.won','dispute.lost'", "'payment.succeeded','payment.failed'")
        assert compiled in statements
        for index in table.indexes:
            assert normalize(str(CreateIndex(index).compile(dialect=dialect))) in statements
        assert table.name in metadata.tables
        assert "synthetic" in table.c
    intent = next(fk for fk in bm.subscriptions.foreign_key_constraints
                  if fk.name == "fk_billing_subscription_current_intent")
    assert intent.column_keys == ["tenant_id", "id", "current_intent_id"]
    assert intent.use_alter and intent.deferrable and intent.initially == "DEFERRED"
    assert pm.payment_facts is pm.facts
    assert not any(fk.referred_table.name.startswith("identity_") for fk in pm.invoices.foreign_key_constraints)
    assert pm.raw_receipts.c.next_attempt_at.server_default is not None


def test_local_payment_credentials_only_reach_authorized_children():
    launcher = _load(ROOT / "scripts/local.py", "payment_local_launcher_contract")
    urls = {name: "synthetic-placeholder" for name in
            ("DATABASE_URL", "DATABASE_ADMIN_URL", "IDENTITY_DATABASE_URL",
             "BILLING_FAKE_DATABASE_URL", "BILLING_INGRESS_DATABASE_URL", *URL_NAMES)}
    env = {**urls, "APP_ENCRYPTION_KEY": "synthetic-placeholder", "BILLING_FAKE_ENABLED": "1",
           "BILLING_MERCHANT_ID": str(uuid4()), "PATH": "synthetic-path"}
    allowed = {"api": {"DATABASE_URL", "IDENTITY_DATABASE_URL", *launcher.BILLING_ROLE_URLS},
               "jobs": {"DATABASE_URL", *launcher.BILLING_ROLE_URLS}, "console": set(), "identitymail": {"IDENTITY_DATABASE_URL"},
               "invitationmail": {"DATABASE_URL"}}
    for role, expected in allowed.items():
        child = launcher.local_child_environment(env, role)
        assert set(child) & set(urls) == expected
        assert child["PATH"] == env["PATH"]
        if role == "console":
            assert "APP_ENCRYPTION_KEY" not in child


@asynccontextmanager
async def _scope(engine, *, tenant=None, merchant=None):
    async with AsyncSession(engine) as session, session.begin():
        if tenant is not None:
            await set_tenant(session, tenant)
        if merchant is not None:
            await session.execute(sa.text("SELECT set_config('app.billing_merchant_id', :id, true)"),
                                  {"id": str(merchant)})
        yield session


async def _reject(engine, statement, params=None, *, tenant=None, merchant=None, state):
    with pytest.raises(DBAPIError) as error:
        async with _scope(engine, tenant=tenant, merchant=merchant) as session:
            await session.execute(statement if not isinstance(statement, str) else sa.text(statement), params or {})
    assert error.value.orig.sqlstate == state


async def _snapshots(connection, tables):
    result = {}
    for table in tables:
        evidence = "to_jsonb(t)-'current_intent_id'" if table == "billing_subscriptions" else "to_jsonb(t)"
        result[table] = (await connection.execute(sa.text(f'SELECT {evidence} FROM "{table}" t ORDER BY 1'))).scalars().all()
    return result


async def _seed_pending_0018(connection, demo):
    """Raw legacy SQL deliberately excludes columns introduced after0018."""
    tenant, account, key = (UUID(demo[name]) for name in ("tenant_id", "account_id", "api_key_id"))
    now = await connection.scalar(sa.select(sa.func.clock_timestamp()))
    conversation = uuid4()
    await connection.execute(sa.text("""INSERT INTO conversations
        (id,tenant_id,account_id,destination_kind,destination_id,next_sequence,last_live_sequence,last_activity_at)
        VALUES (:id,:tenant,:account,'chat','payment-migration-fixture',2,2,:now)"""),
        {"id": conversation, "tenant": tenant, "account": account, "now": now})
    for sequence, status in ((1, "queued"), (2, "outcome_unknown")):
        message = uuid4()
        await connection.execute(sa.text("""INSERT INTO messages
            (id,tenant_id,account_id,api_key_id,conversation_id,conversation_sequence,operation_id,idempotency_key,
             request_hash,request_hash_version,idempotency_expires_at,destination_kind,destination_id,chat_id,
             text,status,not_before,expires_at,created_at,updated_at)
            VALUES (:id,:tenant,:account,:key,:conversation,:sequence,:operation,:idem,:hash,:version,
             :idem_expiry,'chat','payment-migration-fixture','payment-migration-fixture','Synthetic preserved payment',
             :status,:now,:expires,:now,:now)"""),
            {"id": message, "tenant": tenant, "account": account, "key": key, "conversation": conversation,
             "sequence": sequence, "operation": uuid4(), "idem": f"payment-legacy-{sequence}",
             "hash": str(sequence) * 64, "version": sequence, "idem_expiry": now + timedelta(days=7),
             "status": status, "now": now, "expires": now + timedelta(days=1)})
        await connection.execute(sa.text("""INSERT INTO outbox_jobs
            (id,tenant_id,account_id,message_id,state,dispatch_phase,dispatch_started_at)
            VALUES (:id,:tenant,:account,:message,:state,:phase,:started)"""),
            {"id": uuid4(), "tenant": tenant, "account": account, "message": message,
             "state": "pending" if sequence == 1 else "quarantined", "phase": None if sequence == 1 else "started",
             "started": None if sequence == 1 else now})
        await connection.execute(sa.text("""INSERT INTO usage_ledger
            (id,tenant_id,account_id,message_id,state) VALUES (:id,:tenant,:account,:message,'reserved')"""),
            {"id": uuid4(), "tenant": tenant, "account": account, "message": message})
    await connection.execute(sa.text("UPDATE workspace_quotas SET reserved=2 WHERE tenant_id=:tenant"), {"tenant": tenant})


async def _verify_roles(admin, sources):
    expected = {
        sources[1].username: {pm.invoices: {"SELECT", "INSERT"}, pm.attempts: {"SELECT", "INSERT", "UPDATE"},
                             pm.facts: {"SELECT", "INSERT"}, pm.object_mappings: {"SELECT", "INSERT"}},
        sources[2].username: {},
        pm.FAKE_ROLE: {pm.merchants: {"SELECT"}, pm.fake_objects: {"SELECT", "INSERT", "UPDATE"},
                       pm.fake_events: {"SELECT", "INSERT", "UPDATE"}},
        pm.INGRESS_ROLE: {pm.merchants: {"SELECT"}, pm.raw_receipts: {"SELECT", "INSERT", "UPDATE"},
                          pm.object_mappings: {"SELECT"}},
    }
    async with admin.connect() as connection:
        forced = await connection.scalar(sa.text("SELECT count(*) FROM pg_class WHERE relname=ANY(:names) "
            "AND relrowsecurity AND relforcerowsecurity"), {"names": [t.name for t in (*pm.TENANT_TABLES, *pm.MERCHANT_TABLES)]})
        assert forced == 8
        for role, grants in expected.items():
            for table in (*pm.TENANT_TABLES, *pm.MERCHANT_TABLES):
                for privilege in ("SELECT", "INSERT", "UPDATE", "DELETE", "TRUNCATE", "REFERENCES", "TRIGGER"):
                    allowed = await connection.scalar(sa.text("SELECT has_table_privilege(:role,:table,:privilege)"),
                        {"role": role, "table": table.name, "privilege": privilege})
                    assert allowed is (privilege in grants.get(table, set()))
        for role in (pm.FAKE_ROLE, pm.INGRESS_ROLE):
            attributes = (await connection.execute(sa.text("SELECT rolsuper,rolcreatedb,rolcreaterole,rolinherit,rolbypassrls "
                "FROM pg_roles WHERE rolname=:role"), {"role": role})).one()
            assert not any(attributes)
            assert not await connection.scalar(sa.text("SELECT count(*) FROM pg_auth_members JOIN pg_roles "
                "ON pg_roles.oid=member WHERE rolname=:role"), {"role": role})
            for table in (*bm.TENANT_TABLES, bm.plans, bm.prices):
                assert not await connection.scalar(sa.text("SELECT has_table_privilege(:role,:table,'SELECT')"),
                    {"role": role, "table": table.name})


async def _verify_evidence(admin, runtime, identity, fake, ingress, demos):
    tenant_a, tenant_b = [UUID(demo["tenant_id"]) for demo in demos]
    merchants = [uuid4(), uuid4()]
    async with admin.begin() as connection:
        now = await connection.scalar(sa.select(sa.func.clock_timestamp()))
        for merchant in merchants:
            await connection.execute(sa.insert(pm.merchants).values(id=merchant, code=f"fixture-{merchant}",
                key_version=1, secret_ciphertext="synthetic-encrypted-evidence"))
        subscriptions = (await connection.execute(sa.select(bm.subscriptions))).mappings().all()
        sub = {row["tenant_id"]: row for row in subscriptions}
        price = (await connection.execute(sa.select(bm.prices).where(bm.prices.c.plan_version_id == bm.BASIC_PLAN_ID,
            bm.prices.c.currency == "RUB"))).mappings().one()
    invoice_ids, attempt_ids, object_ids = [], [], []
    for tenant, merchant in zip((tenant_a, tenant_b), merchants, strict=True):
        invoice, attempt, obj = uuid4(), uuid4(), uuid4()
        invoice_ids.append(invoice)
        attempt_ids.append(attempt)
        object_ids.append(obj)
        async with _scope(runtime, tenant=tenant) as session:
            await session.execute(sa.insert(pm.invoices).values(id=invoice, tenant_id=tenant, subscription_id=sub[tenant]["id"],
                predecessor_period_id=sub[tenant]["current_period_id"], target_period_id=uuid4(), kind="purchase",
                plan_version_id=bm.BASIC_PLAN_ID, price_version_id=price["id"], currency="RUB", precision=2, amount_minor=10000,
                account_slot_limit=2, operator_seat_limit=3, send_limit=10000, storage_bytes_limit=10*1024*1024,
                price_snapshot={"synthetic": True, "base_amount_minor": 10000, "price_version_id": str(price["id"])},
                target_begins_at=now, target_ends_at=now + timedelta(days=30), expires_at=now + timedelta(minutes=15)))
            await session.execute(sa.insert(pm.attempts).values(id=attempt, tenant_id=tenant, subscription_id=sub[tenant]["id"],
                invoice_id=invoice, merchant_id=merchant, provider_key=f"fixture:{attempt}"))
            await session.execute(bm.subscriptions.update().where(bm.subscriptions.c.tenant_id == tenant).values(current_intent_id=attempt))
        async with _scope(fake, merchant=merchant) as session:
            await session.execute(sa.insert(pm.fake_objects).values(id=obj, merchant_id=merchant,
                provider_key=f"fixture:{attempt}", request_hash="1"*64, amount_minor=10000, currency="RUB"))
    for engine, table in ((runtime, pm.attempts), (fake, pm.fake_objects), (ingress, pm.raw_receipts)):
        async with _scope(engine) as session:
            assert await session.scalar(sa.select(sa.func.count()).select_from(table)) == 0
    for tenant, invoice in ((tenant_a, invoice_ids[0]), (tenant_b, invoice_ids[1]), (tenant_a, invoice_ids[0])):
        async with _scope(runtime, tenant=tenant) as session:
            assert (await session.execute(sa.select(pm.invoices.c.id))).scalars().all() == [invoice]
    for merchant, obj in ((merchants[0], object_ids[0]), (merchants[1], object_ids[1]), (merchants[0], object_ids[0])):
        async with _scope(fake, merchant=merchant) as session:
            assert (await session.execute(sa.select(pm.fake_objects.c.id))).scalars().all() == [obj]
    for engine, table in ((runtime, pm.fake_objects), (identity, pm.invoices), (fake, pm.invoices), (ingress, pm.attempts)):
        await _reject(engine, sa.select(table), state="42501")
    await _reject(runtime, bm.subscriptions.update().where(bm.subscriptions.c.tenant_id == tenant_a)
        .values(current_intent_id=attempt_ids[1]), tenant=tenant_a, state="23503")
    await _reject(runtime, sa.insert(pm.attempts).values(id=uuid4(), tenant_id=tenant_a,
        subscription_id=sub[tenant_a]["id"], invoice_id=invoice_ids[1], merchant_id=merchants[0], provider_key="cross-invoice"),
        tenant=tenant_a, state="23503")
    await _reject(fake, sa.insert(pm.fake_objects).values(id=uuid4(), merchant_id=merchants[1], provider_key="foreign",
        request_hash="2"*64, amount_minor=1, currency="RUB"), merchant=merchants[0], state="42501")
    attempt, obj, merchant = attempt_ids[0], object_ids[0], merchants[0]
    async with _scope(runtime, tenant=tenant_a) as session:
        await session.execute(pm.attempts.update().where(pm.attempts.c.id == attempt).values(provider_object_id=obj, state="pending"))
        await session.execute(sa.insert(pm.object_mappings).values(id=uuid4(), tenant_id=tenant_a,
            attempt_id=attempt, merchant_id=merchant, provider_object_id=obj))
        await session.execute(sa.insert(pm.facts).values(id=uuid4(), tenant_id=tenant_a, attempt_id=attempt,
            provider_event_id=uuid4(), provider_object_id=obj, amount_minor=10000, currency="RUB", paid_at=now))
    for values in ({"provider_key": "rewritten"}, {"provider_object_id": uuid4()}, {"provider_object_id": None},
                   {"invoice_id": invoice_ids[1]}, {"created_at": now - timedelta(days=1)}):
        await _reject(runtime, pm.attempts.update().where(pm.attempts.c.id == attempt).values(**values),
            tenant=tenant_a, state="23514")
    async with _scope(runtime, tenant=tenant_a) as session:
        await session.execute(pm.attempts.update().where(pm.attempts.c.id == attempt).values(state="unknown", error_code="synthetic-loss"))
    for table, values in ((pm.invoices, {"amount_minor": 1}), (pm.facts, {"currency": "USD"}),
                          (pm.object_mappings, {"provider_object_id": uuid4()})):
        await _reject(runtime, table.update().values(**values), tenant=tenant_a, state="42501")
        await _reject(admin, table.update().where(table.c.tenant_id == tenant_a).values(**values), state="23514")
        await _reject(admin, table.delete().where(table.c.tenant_id == tenant_a), state="23514")
    await _reject(admin, pm.attempts.delete().where(pm.attempts.c.id == attempt), state="23514")
    async with _scope(ingress, merchant=merchant) as session:
        assert (await session.execute(sa.select(pm.object_mappings.c.provider_object_id))).scalars().all() == [obj]
    async with _scope(ingress, merchant=merchants[1]) as session:
        assert not (await session.execute(sa.select(pm.object_mappings))).all()
    await _reject(ingress, sa.insert(pm.object_mappings).values(id=uuid4(), tenant_id=tenant_b,
        attempt_id=attempt_ids[1], merchant_id=merchants[1], provider_object_id=object_ids[1]), merchant=merchants[1], state="42501")
    event, receipt, unknown_object = uuid4(), uuid4(), uuid4()
    async with _scope(fake, merchant=merchant) as session:
        await session.execute(pm.fake_objects.update().where(pm.fake_objects.c.id == obj).values(state="succeeded", confirmed_at=now))
        await session.execute(sa.insert(pm.fake_events).values(id=event, merchant_id=merchant, object_id=obj,
            type="payment.succeeded", occurred_at=now, body={"synthetic": True, "object_id": str(obj)}))
        await session.execute(pm.fake_events.update().where(pm.fake_events.c.id == event).values(delivery_state="delivered", delivery_attempts=1))
    for values in ({"state": "failed"}, {"state": "pending", "confirmed_at": None}, {"amount_minor": 1}):
        await _reject(fake, pm.fake_objects.update().where(pm.fake_objects.c.id == obj).values(**values), merchant=merchant, state="23514")
    for values in ({"body": {}}, {"delivery_attempts": 0}, {"delivery_state": "pending"}):
        await _reject(fake, pm.fake_events.update().where(pm.fake_events.c.id == event).values(**values), merchant=merchant, state="23514")
    async with _scope(ingress, merchant=merchant) as session:
        await session.execute(sa.insert(pm.raw_receipts).values(id=receipt, merchant_id=merchant, key_version=1,
            provider_event_id=uuid4(), provider_object_id=unknown_object, raw_sha256="a"*64,
            raw_ciphertext="synthetic-encrypted-raw", raw_size=20))
        await session.execute(pm.raw_receipts.update().where(pm.raw_receipts.c.id == receipt).values(
            error_code="mapping_not_available", next_attempt_at=now + timedelta(seconds=1), processing_attempts=1))
    for values in ({"raw_ciphertext": "rewritten"}, {"raw_sha256": "b"*64}, {"provider_object_id": obj}, {"processing_attempts": 0}):
        await _reject(ingress, pm.raw_receipts.update().where(pm.raw_receipts.c.id == receipt).values(**values), merchant=merchant, state="23514")
    async with _scope(ingress, merchant=merchant) as session:
        await session.execute(pm.raw_receipts.update().where(pm.raw_receipts.c.id == receipt).values(
            state="quarantined", error_code="unknown_object", processed_at=now, processing_attempts=2))
    # Exact tenant teardown preserves other tenant evidence/global durable provider truth,
    # and restores every immutable guard before committing.
    async with admin.begin() as connection:
        await purge_fixture_tenants(connection, [tenant_a])
        assert await connection.scalar(sa.select(sa.func.count()).select_from(pm.attempts)) == 1
        assert await connection.scalar(sa.select(sa.func.count()).select_from(pm.fake_objects)) == 2
        assert await connection.scalar(sa.select(sa.func.count()).select_from(pm.raw_receipts)) == 1
        assert not await connection.scalar(sa.text("SELECT count(*) FROM pg_trigger WHERE tgname=ANY(:names) AND tgenabled<>'O'"),
            {"names": ["billing_change_immutable", *pm.IMMUTABLE_TENANT_TABLES.values()]})
    await _reject(admin, pm.invoices.delete().where(pm.invoices.c.tenant_id == tenant_b), state="23514")


async def test_actual_0020_preserves_0019_and_enforces_isolated_payment_evidence():
    values = [os.getenv(name) for name in URL_NAMES]
    if not all(values):
        pytest.skip("Five dedicated local PostgreSQL roles required for payment migration rehearsal")
    sources = [make_url(value) for value in values]
    for source in sources:
        if (source.drivername != "postgresql+asyncpg" or source.host != "127.0.0.1" or source.port != 55432
                or source.database != "messenger_platform_test"):
            pytest.fail("Payment migration refuses any other database or remote host")
    assert sources[3].username == pm.FAKE_ROLE and sources[4].username == pm.INGRESS_ROLE
    name, marker = "mp_payments_" + uuid4().hex, uuid4().hex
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
        engines.append(admin)
        demos = [await create_demo(admin, name=f"Synthetic payment migration {suffix}", send_limit=777)
                 for suffix in ("A", "B")]
        async with admin.begin() as connection:
            await _seed_pending_0018(connection, demos[0])
        await admin.dispose()
        await asyncio.to_thread(command.upgrade, config, "0019")
        async with admin.connect() as connection:
            tables = (await connection.execute(sa.text("SELECT relname FROM pg_class WHERE relnamespace='public'::regnamespace "
                "AND relkind='r' AND relname<>'alembic_version' ORDER BY relname"))).scalars().all()
            preserved = await _snapshots(connection, tables)
        await admin.dispose()
        await asyncio.to_thread(command.upgrade, config, "0020")
        async with admin.connect() as connection:
            assert await connection.scalar(sa.text("SELECT version_num FROM alembic_version")) == "0020"
            assert await _snapshots(connection, tables) == preserved
            for table in (*pm.TENANT_TABLES, *pm.MERCHANT_TABLES):
                assert await connection.scalar(sa.select(sa.func.count()).select_from(table)) == 0
            assert not await connection.scalar(sa.select(sa.func.count()).select_from(bm.subscriptions)
                .where(bm.subscriptions.c.current_intent_id.is_not(None)))
        role_engines = [make_engine(target, pool_size=2, max_overflow=0) for target in targets[1:]]
        engines.extend(role_engines)
        await _verify_roles(admin, sources)
        await _verify_evidence(admin, *role_engines, demos)
    finally:
        for engine in engines:
            await engine.dispose()
        if created:
            saved = await control.fetchval("SELECT shobj_description(oid,'pg_database') FROM pg_database WHERE datname=$1", name)
            if saved != marker:
                raise RuntimeError("Owned payment target marker changed; refusing cleanup")
            await control.execute("SELECT pg_terminate_backend(pid) FROM pg_stat_activity WHERE datname=$1 AND pid<>pg_backend_pid()", name)
            await control.execute(f'DROP DATABASE "{name}"')
        await control.close()
