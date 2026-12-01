"""Actual0020→0021 preservation and financial guards in a marked local database.

Only root runs PostgreSQL rehearsals. Every fixture is synthetic, the database
name/marker are owned here, and existing development/test tables are untouched.
"""
import asyncio
import os
from datetime import timedelta
from uuid import UUID, uuid4

from alembic import command
from alembic.config import Config
import asyncpg
import pytest
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql
from sqlalchemy.engine import make_url
from sqlalchemy.exc import DBAPIError
from sqlalchemy.schema import CreateIndex, CreateTable

from messenger_platform_api import billing_models as bm, billing_payment_models as pm, billing_refund_models as rm
from messenger_platform_api.bootstrap import create_demo
from messenger_platform_api.db import make_engine
from messenger_platform_api.schema import metadata
from test_billing_payment_migration import ROOT, URL_NAMES, _load, _reject, _scope, _seed_pending_0018


def test_refund_static_schema_and_sealed_function_contract():
    migration = _load(ROOT / "apps/api/migrations/versions/0021_billing_refunds.py", "refund_migration_contract")
    def normalize(statement):
        return " ".join(statement.split())
    statements = {normalize(statement) for statement in migration.SCHEMA_SQL}
    dialect = postgresql.dialect()
    assert migration.revision == "0021" and migration.down_revision == "0020"
    for table in (*rm.TENANT_TABLES, *rm.MERCHANT_TABLES):
        assert normalize(str(CreateTable(table).compile(dialect=dialect))) in statements
        for index in table.indexes:
            assert normalize(str(CreateIndex(index).compile(dialect=dialect))) in statements
        assert table.name in metadata.tables and "synthetic" in table.c
    assert len(rm.TENANT_TABLES) == 4 and len(rm.MERCHANT_TABLES) == 2
    assert not any(fk.referred_table.name == "billing_periods" for fk in rm.financial_blocks.foreign_key_constraints)
    for name, statement in migration.FUNCTION_SQL.items():
        assert "SET search_path = pg_catalog, public" in statement
        assert ("SECURITY DEFINER" in statement) is (name in migration.SEALED_FUNCTIONS)
        assert "EXECUTE " not in statement and "RAISE EXCEPTION '%" not in statement
        assert "USING ERRCODE='23514'" in statement
    assert set(pm.FINANCIAL_EVENT_TYPES) == {
        "payment.succeeded", "payment.failed", "refund.succeeded", "refund.failed",
        "dispute.opened", "dispute.won", "dispute.lost",
    }


async def _snapshot(connection, tables):
    return {table: (await connection.execute(sa.text(f'SELECT to_jsonb(t) FROM "{table}" t ORDER BY 1')))
            .scalars().all() for table in tables}


async def _seed_paid_0020(admin, runtime, fake, ingress, demos):
    result = []
    async with admin.begin() as connection:
        now = await connection.scalar(sa.select(sa.func.clock_timestamp()))
        price = (await connection.execute(sa.select(bm.prices).where(
            bm.prices.c.plan_version_id == bm.BASIC_PLAN_ID, bm.prices.c.currency == "RUB"))).mappings().one()
        for demo in demos:
            tenant, merchant = UUID(demo["tenant_id"]), uuid4()
            await connection.execute(pm.merchants.insert().values(id=merchant, code="refund-rehearsal-" + merchant.hex,
                key_version=1, secret_ciphertext="synthetic-encrypted-refund-evidence"))
            sub = (await connection.execute(sa.select(bm.subscriptions).where(
                bm.subscriptions.c.tenant_id == tenant))).mappings().one()
            result.append({"tenant": tenant, "merchant": merchant, "subscription": sub["id"],
                "invoice": uuid4(), "attempt": uuid4(), "object": uuid4(), "event": uuid4(),
                "period": sub["current_period_id"], "now": now, "price": price["id"]})
    for case in result:
        async with _scope(runtime, tenant=case["tenant"]) as session:
            await session.execute(pm.invoices.insert().values(id=case["invoice"], tenant_id=case["tenant"],
                subscription_id=case["subscription"], predecessor_period_id=case["period"], target_period_id=uuid4(),
                kind="purchase", plan_version_id=bm.BASIC_PLAN_ID, price_version_id=case["price"], currency="RUB",
                precision=2, amount_minor=10000, account_slot_limit=2, operator_seat_limit=3, send_limit=777,
                storage_bytes_limit=10000, price_snapshot={"synthetic": True, "amount_minor": 10000},
                target_begins_at=case["now"], target_ends_at=case["now"] + timedelta(days=30),
                expires_at=case["now"] + timedelta(minutes=15)))
            await session.execute(pm.attempts.insert().values(id=case["attempt"], tenant_id=case["tenant"],
                subscription_id=case["subscription"], invoice_id=case["invoice"], merchant_id=case["merchant"],
                provider_key="paid:" + case["attempt"].hex, provider_object_id=case["object"], state="paid_unapplied"))
            await session.execute(pm.object_mappings.insert().values(id=uuid4(), tenant_id=case["tenant"],
                attempt_id=case["attempt"], merchant_id=case["merchant"], provider_object_id=case["object"]))
            await session.execute(pm.facts.insert().values(id=uuid4(), tenant_id=case["tenant"],
                attempt_id=case["attempt"], provider_event_id=case["event"], provider_object_id=case["object"],
                amount_minor=10000, currency="RUB", paid_at=case["now"]))
            await session.execute(bm.subscriptions.update().where(bm.subscriptions.c.id == case["subscription"])
                .values(current_intent_id=case["attempt"]))
        async with _scope(fake, merchant=case["merchant"]) as session:
            await session.execute(pm.fake_objects.insert().values(id=case["object"], merchant_id=case["merchant"],
                provider_key="paid:" + case["attempt"].hex, request_hash="1" * 64, amount_minor=10000, currency="RUB"))
            await session.execute(pm.fake_objects.update().where(pm.fake_objects.c.id == case["object"])
                .values(state="succeeded", confirmed_at=case["now"]))
            await session.execute(pm.fake_events.insert().values(id=case["event"], merchant_id=case["merchant"],
                object_id=case["object"], type="payment.succeeded", occurred_at=case["now"],
                body={"schema_version": "fake-payment-v1", "provider": "fake", "synthetic": True,
                    "event_id": str(case["event"]), "object_id": str(case["object"]),
                    "merchant_id": str(case["merchant"]), "currency": "RUB", "amount_minor": 10000,
                    "status": "succeeded", "occurred_at": case["now"].isoformat().replace("+00:00", "Z")}))
        async with _scope(ingress, merchant=case["merchant"]) as session:
            await session.execute(pm.raw_receipts.insert().values(id=uuid4(), merchant_id=case["merchant"],
                key_version=1, provider_event_id=case["event"], provider_object_id=case["object"], raw_sha256="2" * 64,
                raw_ciphertext="synthetic-encrypted-payment-before-0021", raw_size=100))
    return result


async def _verify_roles_and_functions(admin, sources, migration):
    expected = {
        sources[1].username: {rm.refund_attempts: {"SELECT", "INSERT", "UPDATE"},
            rm.refund_facts: {"SELECT", "INSERT"}, rm.dispute_facts: {"SELECT", "INSERT"},
            rm.financial_blocks: {"SELECT", "INSERT"}},
        sources[2].username: {},
        pm.FAKE_ROLE: {rm.fake_refunds: {"SELECT", "INSERT", "UPDATE"},
            rm.fake_disputes: {"SELECT", "INSERT", "UPDATE"}},
        pm.INGRESS_ROLE: {},
    }
    async with admin.connect() as connection:
        assert await connection.scalar(sa.text("SELECT count(*) FROM pg_class WHERE relname=ANY(:names) "
            "AND relrowsecurity AND relforcerowsecurity"),
            {"names": [table.name for table in (*rm.TENANT_TABLES, *rm.MERCHANT_TABLES)]}) == 6
        for role, grants in expected.items():
            assert not await connection.scalar(sa.text("SELECT has_schema_privilege(:role,'public','CREATE')"), {"role": role})
            for table in (*rm.TENANT_TABLES, *rm.MERCHANT_TABLES):
                for privilege in ("SELECT", "INSERT", "UPDATE", "DELETE", "TRUNCATE", "REFERENCES", "TRIGGER"):
                    assert await connection.scalar(sa.text("SELECT has_table_privilege(:role,:table,:privilege)"),
                        {"role": role, "table": table.name, "privilege": privilege}) is (privilege in grants.get(table, set()))
            for name in migration.FUNCTION_SQL:
                assert not await connection.scalar(sa.text("SELECT has_function_privilege(:role,:name,'EXECUTE')"),
                    {"role": role, "name": "public." + name + "()"})
        for name in migration.FUNCTION_SQL:
            row = (await connection.execute(sa.text("SELECT p.prosecdef,p.proconfig,r.rolname AS owner,"
                "pg_get_functiondef(p.oid) AS definition,p.proacl FROM pg_proc p JOIN pg_roles r ON r.oid=p.proowner "
                "WHERE p.oid=to_regprocedure(:name)"), {"name": "public." + name + "()"})).mappings().one()
            assert row["prosecdef"] is (name in migration.SEALED_FUNCTIONS)
            assert row["proconfig"] == ["search_path=pg_catalog, public"]
            assert row["owner"] == sources[0].username and row["owner"] not in expected
            assert not any(entry.startswith("=") for entry in row["proacl"])
        assert not await connection.scalar(sa.text("SELECT count(*) FROM pg_class JOIN pg_roles ON pg_roles.oid=relowner "
            "WHERE relname=ANY(:names) AND rolname=ANY(:roles)"),
            {"names": [table.name for table in (*rm.TENANT_TABLES, *rm.MERCHANT_TABLES)], "roles": list(expected)})


def _attempt(case, amount, *, identifier=None, key=None, **extra):
    identifier = identifier or uuid4()
    return {"id": identifier, "tenant_id": case["tenant"], "subscription_id": case["subscription"],
        "payment_attempt_id": case["attempt"], "invoice_id": case["invoice"], "merchant_id": case["merchant"],
        "provider_key": key or "refund:" + identifier.hex, "amount_minor": amount, "currency": "RUB", **extra}


async def _refund_event(fake, case, attempt, *, amount=None, outcome="succeeded"):
    refund, event = uuid4(), uuid4()
    amount = amount or attempt["amount_minor"]
    async with _scope(fake, merchant=case["merchant"]) as session:
        now = await session.scalar(sa.select(sa.func.clock_timestamp()))
        await session.execute(rm.fake_refunds.insert().values(id=refund, merchant_id=case["merchant"],
            payment_object_id=case["object"], provider_key=attempt["provider_key"], request_hash="3" * 64,
            amount_minor=amount, currency="RUB"))
        await session.execute(rm.fake_refunds.update().where(rm.fake_refunds.c.id == refund)
            .values(state=outcome, confirmed_at=now))
        await session.execute(pm.fake_events.insert().values(id=event, merchant_id=case["merchant"],
            object_id=case["object"], type="refund." + outcome, occurred_at=now,
            body={"schema_version": "fake-financial-v2", "provider": "fake", "synthetic": True,
                "event_id": str(event), "object_id": str(case["object"]), "merchant_id": str(case["merchant"]),
                "kind": "refund", "financial_object_id": str(refund), "provider_key": attempt["provider_key"],
                "currency": "RUB", "amount_minor": amount, "status": outcome,
                "occurred_at": now.isoformat().replace("+00:00", "Z")}))
    return {"refund": refund, "event": event, "now": now}


def _fact(case, attempt, evidence, **extra):
    return {"id": uuid4(), "tenant_id": case["tenant"], "subscription_id": case["subscription"],
        "payment_attempt_id": case["attempt"], "invoice_id": case["invoice"], "merchant_id": case["merchant"],
        "refund_attempt_id": attempt["id"], "provider_event_id": evidence["event"],
        "provider_refund_id": evidence["refund"], "amount_minor": attempt["amount_minor"], "currency": "RUB",
        "refunded_at": evidence["now"], **extra}


async def _confirm_fact(runtime, case, attempt, evidence):
    values = _fact(case, attempt, evidence)
    async with _scope(runtime, tenant=case["tenant"]) as session:
        await session.execute(rm.refund_facts.insert().values(**values))
        await session.execute(rm.refund_attempts.update().where(rm.refund_attempts.c.id == attempt["id"])
            .values(state="confirmed", provider_refund_id=evidence["refund"]))
    return values


async def _verify_refund_bounds(admin, runtime, fake, case):
    initial = _attempt(case, 6000)
    async with _scope(runtime, tenant=case["tenant"]) as session:
        await session.execute(rm.refund_attempts.insert().values(**initial))
        await session.execute(rm.refund_attempts.update().where(rm.refund_attempts.c.id == initial["id"])
            .values(state="unknown", error_code="synthetic_lost_response"))
    # Timers, direct failure claims and client supplied IDs cannot release unknown.
    for values in ({"state": "failed"}, {"state": "failed", "provider_refund_id": uuid4()},
                   {"amount_minor": 1}, {"provider_key": "rewritten"}, {"state": "confirmed"}):
        await _reject(runtime, rm.refund_attempts.update().where(rm.refund_attempts.c.id == initial["id"])
            .values(**values), tenant=case["tenant"], state="23514")
    await _reject(runtime, rm.refund_attempts.insert().values(**_attempt(case, 5000)), tenant=case["tenant"], state="23514")
    failed = await _refund_event(fake, case, initial, outcome="failed")
    async with _scope(runtime, tenant=case["tenant"]) as session:
        await session.execute(rm.refund_attempts.update().where(rm.refund_attempts.c.id == initial["id"])
            .values(state="failed", provider_refund_id=failed["refund"]))
    await _reject(runtime, rm.refund_attempts.update().where(rm.refund_attempts.c.id == initial["id"])
        .values(state="unknown"), tenant=case["tenant"], state="23514")

    async def reserve(values):
        try:
            async with _scope(runtime, tenant=case["tenant"]) as session:
                await session.execute(rm.refund_attempts.insert().values(**values))
            return values, None
        except DBAPIError as error:
            return values, error.orig.sqlstate
    candidates = [_attempt(case, 6000), _attempt(case, 6000)]
    outcomes = await asyncio.gather(*(reserve(values) for values in candidates))
    assert sorted("accepted" if state is None else state for _, state in outcomes) == ["23514", "accepted"]
    winner = next(values for values, state in outcomes if state is None)
    async with _scope(runtime, tenant=case["tenant"]) as session:
        await session.execute(rm.refund_attempts.update().where(rm.refund_attempts.c.id == winner["id"])
            .values(state="unknown", error_code="synthetic_receipt_before_binding"))
    paid = await _refund_event(fake, case, winner)
    # Provider independently reserves/succeeds once and rejects the same excess.
    await _reject(fake, rm.fake_refunds.insert().values(id=uuid4(), merchant_id=case["merchant"],
        payment_object_id=case["object"], provider_key="provider-excess", request_hash="4" * 64,
        amount_minor=6000, currency="RUB"), merchant=case["merchant"], state="23514")
    await _reject(runtime, rm.refund_facts.insert().values(**_fact(case, winner, paid)),
        tenant=case["tenant"], state="23514")  # deferred pair must fail at commit
    for extra in ({"amount_minor": 5999}, {"provider_event_id": uuid4()}, {"provider_refund_id": uuid4()},
                  {"currency": "USD"}, {"refunded_at": paid["now"] + timedelta(seconds=1)}):
        await _reject(runtime, rm.refund_facts.insert().values(**_fact(case, winner, paid, **extra)),
            tenant=case["tenant"], state="23514")
    first_fact = await _confirm_fact(runtime, case, winner, paid)
    partial_block = {"id": uuid4(), "tenant_id": case["tenant"], "subscription_id": case["subscription"],
        "invoice_id": case["invoice"], "kind": "full_refund", "refund_fact_id": first_fact["id"],
        "occurred_at": paid["now"]}
    await _reject(runtime, rm.financial_blocks.insert().values(**partial_block), tenant=case["tenant"], state="23514")
    remainder = _attempt(case, 4000)
    async with _scope(runtime, tenant=case["tenant"]) as session:
        await session.execute(rm.refund_attempts.insert().values(**remainder))
    last = await _refund_event(fake, case, remainder)
    last_fact = await _confirm_fact(runtime, case, remainder, last)
    block = {**partial_block, "refund_fact_id": last_fact["id"], "occurred_at": last["now"]}
    async with _scope(runtime, tenant=case["tenant"]) as session:
        await session.execute(rm.financial_blocks.insert().values(**block))
        assert await session.scalar(sa.select(sa.func.sum(rm.refund_facts.c.amount_minor))) == 10000
    await _reject(runtime, rm.financial_blocks.insert().values(**{**block, "id": uuid4()}),
        tenant=case["tenant"], state="23505")
    await _reject(runtime, rm.refund_attempts.insert().values(**_attempt(case, 1)), tenant=case["tenant"], state="23514")
    for table, values in ((rm.refund_facts, {"amount_minor": 1}), (rm.financial_blocks, {"occurred_at": case["now"]})):
        await _reject(runtime, table.update().values(**values), tenant=case["tenant"], state="42501")
        await _reject(admin, table.update().where(table.c.tenant_id == case["tenant"]).values(**values), state="23514")
        await _reject(admin, table.delete().where(table.c.tenant_id == case["tenant"]), state="23514")
    for values in ({"state": "pending", "confirmed_at": None}, {"state": "failed"}, {"amount_minor": 1}):
        await _reject(fake, rm.fake_refunds.update().where(rm.fake_refunds.c.id == paid["refund"]).values(**values),
            merchant=case["merchant"], state="23514")


async def _dispute_event(fake, case, *, identifier=None, status="opened", revision=1):
    dispute, event = identifier or uuid4(), uuid4()
    async with _scope(fake, merchant=case["merchant"]) as session:
        now = await session.scalar(sa.select(sa.func.clock_timestamp()))
        if status == "opened":
            await session.execute(rm.fake_disputes.insert().values(id=dispute, merchant_id=case["merchant"],
                payment_object_id=case["object"], amount_minor=10000, currency="RUB", status=status,
                revision=revision, occurred_at=now))
        else:
            await session.execute(rm.fake_disputes.update().where(rm.fake_disputes.c.id == dispute)
                .values(status=status, revision=revision, occurred_at=now))
        await session.execute(pm.fake_events.insert().values(id=event, merchant_id=case["merchant"],
            object_id=case["object"], type="dispute." + status, occurred_at=now,
            body={"schema_version": "fake-financial-v2", "provider": "fake", "synthetic": True,
                "event_id": str(event), "object_id": str(case["object"]), "merchant_id": str(case["merchant"]),
                "kind": "dispute", "financial_object_id": str(dispute), "revision": revision, "currency": "RUB",
                "amount_minor": 10000, "status": status, "occurred_at": now.isoformat().replace("+00:00", "Z")}))
    return {"dispute": dispute, "event": event, "now": now, "status": status, "revision": revision}


def _dispute_fact(case, evidence, **extra):
    return {"id": uuid4(), "tenant_id": case["tenant"], "subscription_id": case["subscription"],
        "payment_attempt_id": case["attempt"], "invoice_id": case["invoice"], "merchant_id": case["merchant"],
        "provider_dispute_id": evidence["dispute"], "provider_event_id": evidence["event"],
        "revision": evidence["revision"], "status": evidence["status"], "amount_minor": 10000, "currency": "RUB",
        "occurred_at": evidence["now"], **extra}


async def _verify_disputes(admin, runtime, fake, cases):
    for index, case in enumerate(cases):
        opened = await _dispute_event(fake, case)
        original = _dispute_fact(case, opened)
        if index == 0:
            async with _scope(runtime, tenant=case["tenant"]) as session:
                await session.execute(rm.dispute_facts.insert().values(**original))
            await _reject(runtime, rm.refund_attempts.insert().values(**_attempt(case, 1)),
                tenant=case["tenant"], state="23514")
        await _reject(fake, rm.fake_refunds.insert().values(id=uuid4(), merchant_id=case["merchant"],
            payment_object_id=case["object"], provider_key="held-refund", request_hash="5" * 64,
            amount_minor=1, currency="RUB"), merchant=case["merchant"], state="23514")
        terminal_status = "won" if index == 0 else "lost"
        terminal = await _dispute_event(fake, case, identifier=opened["dispute"], status=terminal_status, revision=2)
        final = _dispute_fact(case, terminal)
        for extra in ({"amount_minor": 1}, {"provider_event_id": uuid4()}, {"provider_dispute_id": uuid4()},
                      {"status": "lost" if terminal_status == "won" else "won"}):
            await _reject(runtime, rm.dispute_facts.insert().values(**_dispute_fact(case, terminal, **extra)),
                tenant=case["tenant"], state="23514")
        async with _scope(runtime, tenant=case["tenant"]) as session:
            await session.execute(rm.dispute_facts.insert().values(**final))
            if index == 1:
                await session.execute(rm.dispute_facts.insert().values(**original))  # old revision arrives after terminal
            await session.execute(rm.financial_blocks.insert().values(id=uuid4(), tenant_id=case["tenant"],
                subscription_id=case["subscription"], invoice_id=case["invoice"], kind="dispute",
                dispute_fact_id=final["id"], occurred_at=terminal["now"]))
        if index == 0:
            async with _scope(runtime, tenant=case["tenant"]) as session:
                await session.execute(rm.refund_attempts.insert().values(**_attempt(case, 1)))
                assert await session.scalar(sa.select(sa.func.count()).select_from(rm.financial_blocks)) == 1
        else:
            await _reject(runtime, rm.refund_attempts.insert().values(**_attempt(case, 1)),
                tenant=case["tenant"], state="23514")
        for values in ({"status": "opened", "revision": 1}, {"amount_minor": 1},
                       {"status": "lost" if terminal_status == "won" else "won"}):
            await _reject(fake, rm.fake_disputes.update().where(rm.fake_disputes.c.id == opened["dispute"])
                .values(**values), merchant=case["merchant"], state="23514")
        await _reject(admin, rm.dispute_facts.delete().where(rm.dispute_facts.c.tenant_id == case["tenant"]), state="23514")


async def _verify_rls(admin, runtime, identity, fake, ingress, cases):
    for engine, tables in ((runtime, rm.TENANT_TABLES), (fake, rm.MERCHANT_TABLES)):
        async with _scope(engine) as session:
            for table in tables:
                assert not await session.scalar(sa.select(sa.func.count()).select_from(table))
    for case in (*cases, cases[0]):
        async with _scope(runtime, tenant=case["tenant"]) as session:
            for table in rm.TENANT_TABLES:
                tenants = (await session.execute(sa.select(table.c.tenant_id).distinct())).scalars().all()
                assert not tenants or tenants == [case["tenant"]]
        async with _scope(fake, merchant=case["merchant"]) as session:
            for table in rm.MERCHANT_TABLES:
                merchants = (await session.execute(sa.select(table.c.merchant_id).distinct())).scalars().all()
                assert not merchants or merchants == [case["merchant"]]
    for engine, tables in ((runtime, rm.MERCHANT_TABLES), (fake, rm.TENANT_TABLES),
                           (ingress, (*rm.TENANT_TABLES, *rm.MERCHANT_TABLES)),
                           (identity, (*rm.TENANT_TABLES, *rm.MERCHANT_TABLES))):
        for table in tables:
            await _reject(engine, sa.select(table), state="42501")
    # Composite guards reject borrowed original payment/invoice before a foreign lock.
    await _reject(runtime, rm.refund_attempts.insert().values(**_attempt(cases[0], 1,
        payment_attempt_id=cases[1]["attempt"], invoice_id=cases[1]["invoice"])),
        tenant=cases[0]["tenant"], state="23514")
    async with admin.connect() as connection:
        assert not await connection.scalar(sa.text("SELECT count(*) FROM pg_trigger WHERE tgname=ANY(:names) AND tgenabled<>'O'"),
            {"names": [*rm.IMMUTABLE_TENANT_TABLES.values(), *rm.IMMUTABLE_MERCHANT_TABLES.values()]})


async def test_actual_0021_preserves_nonempty_0020_and_guards_independent_refunds_disputes():
    values = [os.getenv(name) for name in URL_NAMES]
    if not all(values):
        pytest.skip("Five dedicated local PostgreSQL roles required for refund migration rehearsal")
    sources = [make_url(value) for value in values]
    for source in sources:
        if (source.drivername != "postgresql+asyncpg" or source.host != "127.0.0.1" or source.port != 55432
                or source.database != "messenger_platform_test"):
            pytest.fail("Refund migration refuses any other database or remote host")
    assert sources[3].username == pm.FAKE_ROLE and sources[4].username == pm.INGRESS_ROLE
    name, marker = "mp_refunds_" + uuid4().hex, uuid4().hex
    control = await asyncpg.connect(host=sources[0].host, port=sources[0].port, user=sources[0].username,
        password=sources[0].password, database="postgres")
    targets = [source.set(database=name).render_as_string(hide_password=False) for source in sources]
    config = Config()
    config.set_main_option("script_location", str(ROOT / "apps/api/migrations"))
    config.set_main_option("sqlalchemy.url", targets[0].replace("%", "%%"))
    migration = _load(ROOT / "apps/api/migrations/versions/0021_billing_refunds.py", "refund_actual_migration")
    created, engines = False, []
    try:
        await control.execute(f'CREATE DATABASE "{name}"')
        created = True
        await control.execute(f'COMMENT ON DATABASE "{name}" IS \'{marker}\'')
        await asyncio.to_thread(command.upgrade, config, "0018")
        admin = make_engine(targets[0], pool_size=2, max_overflow=0)
        engines.append(admin)
        demos = [await create_demo(admin, name=f"Synthetic refund migration {suffix}", send_limit=777)
                 for suffix in ("A", "B", "C")]
        async with admin.begin() as connection:
            await _seed_pending_0018(connection, demos[0])
        await admin.dispose()
        await asyncio.to_thread(command.upgrade, config, "0020")
        role_engines = [make_engine(target, pool_size=3, max_overflow=0) for target in targets[1:]]
        engines.extend(role_engines)
        runtime, identity, fake, ingress = role_engines
        cases = await _seed_paid_0020(admin, runtime, fake, ingress, demos)
        async with admin.connect() as connection:
            tables = (await connection.execute(sa.text("SELECT relname FROM pg_class WHERE relnamespace='public'::regnamespace "
                "AND relkind='r' AND relname<>'alembic_version' ORDER BY relname"))).scalars().all()
            preserved = await _snapshot(connection, tables)
            functions = dict((await connection.execute(sa.text("SELECT proname,pg_get_functiondef(oid) FROM pg_proc "
                "WHERE pronamespace='public'::regnamespace ORDER BY proname"))).all())
            triggers = dict((await connection.execute(sa.text("SELECT tgrelid::regclass::text||':'||tgname,"
                "pg_get_triggerdef(oid) FROM pg_trigger WHERE NOT tgisinternal ORDER BY tgrelid,tgname"))).all())
        for engine in engines:
            await engine.dispose()
        await asyncio.to_thread(command.upgrade, config, "0021")
        async with admin.connect() as connection:
            assert await connection.scalar(sa.text("SELECT version_num FROM alembic_version")) == "0021"
            assert await _snapshot(connection, tables) == preserved
            for table in (*rm.TENANT_TABLES, *rm.MERCHANT_TABLES):
                assert not await connection.scalar(sa.select(sa.func.count()).select_from(table))
            current_functions = dict((await connection.execute(sa.text("SELECT proname,pg_get_functiondef(oid) FROM pg_proc "
                "WHERE pronamespace='public'::regnamespace ORDER BY proname"))).all())
            current_triggers = dict((await connection.execute(sa.text("SELECT tgrelid::regclass::text||':'||tgname,"
                "pg_get_triggerdef(oid) FROM pg_trigger WHERE NOT tgisinternal ORDER BY tgrelid,tgname"))).all())
            assert {name: current_functions[name] for name in functions} == functions
            assert {name: current_triggers[name] for name in triggers} == triggers
        await _verify_roles_and_functions(admin, sources, migration)
        await _verify_refund_bounds(admin, runtime, fake, cases[0])
        await _verify_disputes(admin, runtime, fake, cases[1:])
        await _verify_rls(admin, runtime, identity, fake, ingress, cases)
    finally:
        for engine in engines:
            await engine.dispose()
        if created:
            saved = await control.fetchval("SELECT shobj_description(oid,'pg_database') FROM pg_database WHERE datname=$1", name)
            if saved != marker:
                raise RuntimeError("Owned refund target marker changed; refusing cleanup")
            await control.execute("SELECT pg_terminate_backend(pid) FROM pg_stat_activity WHERE datname=$1 AND pid<>pg_backend_pid()", name)
            await control.execute(f'DROP DATABASE "{name}"')
        await control.close()
