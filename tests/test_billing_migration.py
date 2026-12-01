"""Actual0018→0019 rehearsal in a UUID-named, marker-verified local database."""
import asyncio
from datetime import timedelta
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
from sqlalchemy.schema import CreateTable

from messenger_platform_api import billing_models as bm, models as m
from messenger_platform_api.bootstrap import create_demo
from messenger_platform_api.db import make_engine, tenant_session
from messenger_platform_api.schema import metadata


def test_billing_metadata_has_scoped_period_links_and_bounded_synthetic_catalog():
    for table in (*bm.TENANT_TABLES, bm.plans, bm.prices, m.quotas, m.usage):
        assert str(CreateTable(metadata.tables[table.name]).compile(dialect=postgresql.dialect()))
    current = next(fk for fk in bm.subscriptions.foreign_key_constraints
        if fk.name == "fk_billing_subscription_current_period")
    assert current.column_keys == ["tenant_id", "id", "current_period_id"]
    assert current.use_alter and current.deferrable and current.initially == "DEFERRED"
    assert not m.usage.c.billing_period_id.nullable and not m.quotas.c.current_billing_period_id.nullable
    assert bm.COUNTED_SEAT_ROLES == {"owner", "admin", "supervisor", "operator"}
    assert len({bm.BASIC_PLAN_ID, bm.TEAM_PLAN_ID, bm.LEGACY_PLAN_ID}) == 3
    journal_key = next(constraint for constraint in bm.changes.constraints
        if constraint.name == "uq_billing_change_idempotency")
    assert tuple(column.name for column in journal_key.columns) == ("tenant_id", "action", "idempotency_key")
    assert not any(fk.referred_table.name.startswith("identity_") for fk in bm.changes.foreign_key_constraints)


async def _snapshot(connection, table):
    order = "tenant_id" if table == "workspace_quotas" else "id"
    return [dict(row) for row in (await connection.execute(sa.text(f'SELECT * FROM "{table}" ORDER BY {order}'))).mappings()]


async def _reject(engine, tenant, sql, params, state):
    with pytest.raises(DBAPIError) as error:
        async with tenant_session(engine, tenant) as session:
            await session.execute(sa.text(sql), params)
    assert error.value.orig.sqlstate == state


async def test_actual_0019_preserves_legacy_pending_unknown_and_resource_evidence():
    values = [os.getenv(name) for name in ("TEST_DATABASE_ADMIN_URL", "TEST_DATABASE_URL", "TEST_IDENTITY_DATABASE_URL")]
    if not all(values):
        pytest.skip("Dedicated local PostgreSQL roles required for billing migration rehearsal")
    sources = [make_url(value) for value in values]
    for source in sources:
        if source.drivername != "postgresql+asyncpg" or source.host != "127.0.0.1" or source.port != 55432 or source.database != "messenger_platform_test":
            pytest.fail("Billing migration refuses any other database or remote host")
    name, marker = "mp_billing_" + uuid4().hex, uuid4().hex
    control = await asyncpg.connect(host=sources[0].host, port=sources[0].port,
        user=sources[0].username, password=sources[0].password, database="postgres")
    targets = [source.set(database=name).render_as_string(hide_password=False) for source in sources]
    config = Config()
    config.set_main_option("script_location", str(Path(__file__).resolve().parents[1] / "apps/api/migrations"))
    config.set_main_option("sqlalchemy.url", targets[0].replace("%", "%%"))
    created, admin, runtime, identity = False, None, None, None
    try:
        await control.execute(f'CREATE DATABASE "{name}"')
        created = True
        await control.execute(f'COMMENT ON DATABASE "{name}" IS \'{marker}\'')
        await asyncio.to_thread(command.upgrade, config, "0018")
        admin = make_engine(targets[0], pool_size=2, max_overflow=0)
        a = await create_demo(admin, name="Synthetic billing migration A", send_limit=777)
        b = await create_demo(admin, name="Synthetic billing migration B", send_limit=123)
        tenant_a, tenant_b = UUID(a["tenant_id"]), UUID(b["tenant_id"])
        account_a, account_b = UUID(a["account_id"]), UUID(b["account_id"])
        key_a, key_b = UUID(a["api_key_id"]), UUID(b["api_key_id"])
        extra_accounts = [uuid4(), uuid4()]
        members, invitations, message_ids = {}, {}, []
        async with admin.begin() as connection:
            now = await connection.scalar(sa.select(sa.func.clock_timestamp()))
            owner_a = await connection.scalar(sa.text("SELECT id FROM memberships WHERE tenant_id=:tenant AND role='owner'"), {"tenant": tenant_a})
            owner_b = await connection.scalar(sa.text("SELECT id FROM memberships WHERE tenant_id=:tenant AND role='owner'"), {"tenant": tenant_b})
            for account in extra_accounts:
                await connection.execute(sa.text("""INSERT INTO messenger_accounts
                    (id,tenant_id,name,connector_type,status) VALUES (:id,:tenant,'Synthetic legacy stopped slot','simulator','disconnected')"""),
                    {"id": account, "tenant": tenant_a})
            for role, revoked in (("admin", False), ("supervisor", False), ("operator", False), ("developer", False), ("billing_viewer", False), ("operator", True)):
                user_id, membership_id = uuid4(), uuid4()
                await connection.execute(sa.text("INSERT INTO users (id,email) VALUES (:id,:email)"),
                    {"id": user_id, "email": f"billing-fixture-{user_id}@example.invalid"})
                await connection.execute(sa.text("""INSERT INTO memberships
                    (id,tenant_id,user_id,role,revoked_at) VALUES (:id,:tenant,:user,:role,:revoked)"""),
                    {"id": membership_id, "tenant": tenant_a, "user": user_id, "role": role, "revoked": now if revoked else None})
                members[(role, revoked)] = membership_id
            for label, role, expires, used, revoked in (
                ("pending_operator", "operator", now + timedelta(days=1), None, None),
                ("pending_developer", "developer", now + timedelta(days=1), None, None),
                ("expired", "operator", now - timedelta(seconds=1), None, None),
                ("revoked", "operator", now + timedelta(days=1), None, now),
                ("used", "operator", now + timedelta(days=1), now, None),
            ):
                invitation_id = uuid4()
                await connection.execute(sa.text("""INSERT INTO workspace_invitations
                    (id,tenant_id,email,verifier,role,all_accounts,account_ids,invited_by_user_id,expires_at,used_at,revoked_at)
                    VALUES (:id,:tenant,:email,:verifier,:role,true,'{}',:user,:expires,:used,:revoked)"""),
                    {"id": invitation_id, "tenant": tenant_a, "email": f"billing-fixture-{invitation_id}@example.invalid",
                     "verifier": "1" * 64, "role": role, "user": UUID(a["user_id"]), "expires": expires,
                     "used": used, "revoked": revoked})
                invitations[label] = invitation_id
            for tenant, account, key, states in ((tenant_a, account_a, key_a,
                (("queued", "reserved"), ("outcome_unknown", "reserved"), ("provider_accepted", "committed"), ("failed", "released"))),
                (tenant_b, account_b, key_b, (("queued", None),))):
                conversation_id = uuid4()
                await connection.execute(sa.text("""INSERT INTO conversations
                    (id,tenant_id,account_id,destination_kind,destination_id,next_sequence,last_live_sequence,last_activity_at)
                    VALUES (:id,:tenant,:account,'chat','synthetic-preservation',:sequence,:sequence,:now)"""),
                    {"id": conversation_id, "tenant": tenant, "account": account, "sequence": len(states), "now": now})
                for sequence, (status, ledger_state) in enumerate(states, 1):
                    message_id = uuid4()
                    message_ids.append(message_id)
                    await connection.execute(sa.text("""INSERT INTO messages
                        (id,tenant_id,account_id,api_key_id,conversation_id,conversation_sequence,operation_id,idempotency_key,
                         request_hash,request_hash_version,idempotency_expires_at,destination_kind,destination_id,chat_id,
                         text,status,not_before,expires_at,created_at,updated_at)
                        VALUES (:id,:tenant,:account,:key,:conversation,:sequence,:operation,:idem,:hash,:hash_version,
                         :idem_expiry,'chat','synthetic-preservation','synthetic-preservation','Synthetic preserved billing',
                         :status,:now,:expires,:now,:now)"""),
                        {"id": message_id, "tenant": tenant, "account": account, "key": key, "conversation": conversation_id,
                         "sequence": sequence, "operation": uuid4(), "idem": f"legacy-{sequence}", "hash": str(sequence) * 64,
                         "hash_version": 1 if sequence % 2 else 2, "idem_expiry": now + timedelta(days=7), "status": status,
                         "now": now, "expires": now + timedelta(days=1)})
                    await connection.execute(sa.text("""INSERT INTO outbox_jobs
                        (id,tenant_id,account_id,message_id,state,dispatch_phase,dispatch_started_at)
                        VALUES (:id,:tenant,:account,:message,:state,:phase,:started)"""),
                        {"id": uuid4(), "tenant": tenant, "account": account, "message": message_id,
                         "state": "quarantined" if status == "outcome_unknown" else "pending" if status == "queued" else "done",
                         "phase": "started" if status == "outcome_unknown" else None,
                         "started": now if status == "outcome_unknown" else None})
                    if ledger_state:
                        await connection.execute(sa.text("""INSERT INTO usage_ledger
                            (id,tenant_id,account_id,message_id,state) VALUES (:id,:tenant,:account,:message,:state)"""),
                            {"id": uuid4(), "tenant": tenant, "account": account, "message": message_id, "state": ledger_state})
                    await connection.execute(sa.text("""INSERT INTO message_attempts
                        (id,tenant_id,account_id,message_id,generation,status,result_evidence)
                        VALUES (:id,:tenant,:account,:message,1,:status,CAST(:evidence AS jsonb))"""),
                        {"id": uuid4(), "tenant": tenant, "account": account, "message": message_id, "status": status,
                         "evidence": '{"synthetic":true,"preserved":true}'})
            await connection.execute(sa.text("UPDATE workspace_quotas SET reserved=2,committed=1 WHERE tenant_id=:tenant"), {"tenant": tenant_a})
            preserved = {table: await _snapshot(connection, table) for table in
                ("messages", "outbox_jobs", "usage_ledger", "message_attempts", "event_log", "audit_log",
                 "messenger_accounts", "memberships", "workspace_invitations", "workspace_quotas", "conversations")}
        await admin.dispose()  # Old cached SELECT* shapes must not survive ALTER.
        await asyncio.to_thread(command.upgrade, config, "0019")
        async with admin.connect() as connection:
            assert await connection.scalar(sa.text("SELECT version_num FROM alembic_version")) == "0019"
            for table, before in preserved.items():
                after = await _snapshot(connection, table)
                assert [{column: row[column] for column in before[0]} for row in after] == before if before else after == []
            subscriptions = await _snapshot(connection, "billing_subscriptions")
            periods = await _snapshot(connection, "billing_periods")
            by_tenant = {row["tenant_id"]: row for row in subscriptions}
            sub_a, sub_b = by_tenant[tenant_a], by_tenant[tenant_b]
            period_a = next(row for row in periods if row["id"] == sub_a["current_period_id"])
            period_b = next(row for row in periods if row["id"] == sub_b["current_period_id"])
            assert sub_a["account_slot_limit"] == 3 and sub_a["operator_seat_limit"] == 5
            assert sub_b["account_slot_limit"] == 2 and sub_b["operator_seat_limit"] == 3
            assert all(row["billing_mode"] == "legacy_synthetic" and row["state"] == "active"
                and row["plan_version_id"] == bm.LEGACY_PLAN_ID and row["currency"] is None
                and row["control_version"] == 1 and row["synthetic"] for row in subscriptions)
            assert (period_a["send_limit"], period_a["reserved"], period_a["committed"]) == (777, 2, 1)
            assert (period_b["send_limit"], period_b["reserved"], period_b["committed"]) == (123, 0, 0)
            assert all(row["kind"] == "legacy_synthetic" and row["ends_at"] - row["begins_at"] == timedelta(days=30)
                and row["synthetic"] for row in periods)
            for row in await _snapshot(connection, "usage_ledger"):
                assert row["billing_period_id"] == by_tenant[row["tenant_id"]]["current_period_id"]
            for row in await _snapshot(connection, "workspace_quotas"):
                assert row["current_billing_period_id"] == by_tenant[row["tenant_id"]]["current_period_id"]
            slots = await _snapshot(connection, "billing_account_allocations")
            assert len(slots) == 4 and {row["account_id"] for row in slots} == {account_a, account_b, *extra_accounts}
            assert all(row["state"] == "allocated" and row["allocated_at"] is not None and row["synthetic"] for row in slots)
            seats = await _snapshot(connection, "billing_seat_allocations")
            assert len(seats) == 6
            assert {row["membership_id"] for row in seats if row["state"] == "allocated"} == {
                owner_a, owner_b, members[("admin", False)], members[("supervisor", False)], members[("operator", False)]}
            reserved_seat = next(row for row in seats if row["state"] == "reserved")
            assert reserved_seat["invitation_id"] == invitations["pending_operator"]
            assert reserved_seat["reservation_expires_at"] - reserved_seat["reserved_at"] <= timedelta(days=30)
            catalog = {row["id"]: row for row in await _snapshot(connection, "billing_plan_versions")}
            assert (catalog[bm.BASIC_PLAN_ID]["included_account_slots"], catalog[bm.BASIC_PLAN_ID]["included_operator_seats"],
                catalog[bm.BASIC_PLAN_ID]["send_limit"], catalog[bm.BASIC_PLAN_ID]["storage_bytes_limit"]) == (2, 3, 10000, 10*1024*1024)
            assert (catalog[bm.TEAM_PLAN_ID]["included_account_slots"], catalog[bm.TEAM_PLAN_ID]["included_operator_seats"],
                catalog[bm.TEAM_PLAN_ID]["send_limit"], catalog[bm.TEAM_PLAN_ID]["storage_bytes_limit"]) == (10, 10, 100000, 100*1024*1024)
            price_rows = await _snapshot(connection, "billing_prices")
            assert len(price_rows) == 4 and {row["currency"] for row in price_rows} == {"RUB", "USD"}
            assert all(row["precision"] == 2 and row["synthetic"] and isinstance(row["base_amount_minor"], int) for row in price_rows)
            assert await connection.scalar(sa.text("""SELECT count(*) FROM pg_class WHERE
                relname IN ('billing_subscriptions','billing_periods','billing_account_allocations','billing_seat_allocations','billing_changes')
                AND relrowsecurity AND relforcerowsecurity""")) == 5
            for table in (*bm.TENANT_TABLES, bm.plans, bm.prices):
                for privilege in ("SELECT", "INSERT", "UPDATE", "DELETE"):
                    allowed = await connection.scalar(sa.text("SELECT has_table_privilege(:role,:table,:privilege)"),
                        {"role": sources[1].username, "table": table.name, "privilege": privilege})
                    assert allowed is (privilege == "SELECT" if table in (bm.plans, bm.prices) else
                        privilege in ("SELECT", "INSERT") if table is bm.changes else True)
                    assert not await connection.scalar(sa.text("SELECT has_table_privilege(:role,:table,:privilege)"),
                        {"role": sources[2].username, "table": table.name, "privilege": privilege})
        runtime = make_engine(targets[1], pool_size=2, max_overflow=0)
        identity = make_engine(targets[2], pool_size=1, max_overflow=0)
        async with runtime.connect() as connection:
            assert await connection.scalar(sa.text("SELECT count(*) FROM billing_subscriptions")) == 0
            assert await connection.scalar(sa.text("SELECT count(*) FROM billing_plan_versions")) == 3
        for tenant, expected_slots in ((tenant_a, 3), (tenant_b, 1), (tenant_a, 3)):
            async with tenant_session(runtime, tenant) as session:
                assert await session.scalar(sa.select(sa.func.count()).select_from(bm.subscriptions)) == 1
                assert await session.scalar(sa.select(sa.func.count()).select_from(bm.account_allocations)) == expected_slots
                assert not (await session.execute(sa.select(bm.periods).where(bm.periods.c.tenant_id != tenant))).all()
        with pytest.raises(DBAPIError) as error:
            async with identity.connect() as connection:
                await connection.execute(sa.text("SELECT * FROM billing_subscriptions"))
        assert error.value.orig.sqlstate == "42501"
        await _reject(runtime, tenant_a, "UPDATE workspace_quotas SET current_billing_period_id=:period WHERE tenant_id=:tenant",
            {"period": period_b["id"], "tenant": tenant_a}, "23503")
        await _reject(runtime, tenant_a, "UPDATE billing_subscriptions SET current_period_id=:period WHERE tenant_id=:tenant",
            {"period": period_b["id"], "tenant": tenant_a}, "23503")
        await _reject(runtime, tenant_a, """INSERT INTO billing_account_allocations
            (id,tenant_id,account_id,state,allocated_at) VALUES (:id,:tenant,:account,'allocated',now())""",
            {"id": uuid4(), "tenant": tenant_a, "account": account_b}, "23503")
        await _reject(runtime, tenant_a, """INSERT INTO billing_seat_allocations
            (id,tenant_id,membership_id,state,allocated_at) VALUES (:id,:tenant,:member,'allocated',now())""",
            {"id": uuid4(), "tenant": tenant_a, "member": owner_b}, "23503")
        await _reject(runtime, tenant_a, """INSERT INTO billing_seat_allocations
            (id,tenant_id,membership_id,state,allocated_at) VALUES (:id,:tenant,:member,'allocated',now())""",
            {"id": uuid4(), "tenant": tenant_a, "member": owner_a}, "23505")
        await _reject(runtime, tenant_a, """INSERT INTO billing_seat_allocations
            (id,tenant_id,invitation_id,state,reserved_at,reservation_expires_at)
            VALUES (:id,:tenant,:invitation,'reserved',now(),now()+interval '31 days')""",
            {"id": uuid4(), "tenant": tenant_a, "invitation": invitations["pending_developer"]}, "23514")
        await _reject(runtime, tenant_a, "UPDATE usage_ledger SET billing_period_id=:period WHERE message_id=:message",
            {"period": period_b["id"], "message": message_ids[0]}, "23514")
        await _reject(runtime, tenant_b, """INSERT INTO usage_ledger
            (id,tenant_id,account_id,message_id,billing_period_id,state)
            VALUES (:id,:tenant,:account,:message,:period,'reserved')""",
            {"id": uuid4(), "tenant": tenant_b, "account": account_b, "message": message_ids[-1], "period": period_a["id"]}, "23503")
        # Outcome mutations remain possible; the immutable period is the fence.
        async with tenant_session(runtime, tenant_a) as session:
            await session.execute(sa.text("UPDATE usage_ledger SET state='released',billing_period_id=:period WHERE message_id=:message"),
                {"period": period_a["id"], "message": message_ids[0]})
        await _reject(runtime, tenant_a, "UPDATE billing_plan_versions SET name='rewritten' WHERE id=:id", {"id": bm.BASIC_PLAN_ID}, "42501")
        await _reject(admin, tenant_a, "UPDATE billing_plan_versions SET name='rewritten' WHERE id=:id", {"id": bm.BASIC_PLAN_ID}, "23514")
        await _reject(admin, tenant_a, "DELETE FROM billing_prices WHERE id=:id", {"id": price_rows[0]["id"]}, "23514")
        change = {"id": uuid4(), "tenant_id": tenant_a, "subscription_id": sub_a["id"], "control_version": 1,
            "actor_key_id": key_a, "action": "account.created", "idempotency_key": "fixture-once", "request_hash": "3" * 64,
            "response_snapshot": {"synthetic": True, "account_id": str(account_a)}}
        async with tenant_session(runtime, tenant_a) as session:
            await session.execute(sa.insert(bm.changes).values(**change))
        for sql in ("UPDATE billing_changes SET response_snapshot='{}'::jsonb WHERE id=:id", "DELETE FROM billing_changes WHERE id=:id"):
            await _reject(runtime, tenant_a, sql, {"id": change["id"]}, "42501")
            await _reject(admin, tenant_a, sql, {"id": change["id"]}, "23514")
        async with tenant_session(runtime, tenant_b) as session:
            assert await session.scalar(sa.select(sa.func.count()).select_from(bm.changes)) == 0
        async with tenant_session(runtime, tenant_a) as session:
            assert await session.scalar(sa.select(bm.changes.c.response_snapshot)) == change["response_snapshot"]
    finally:
        for engine in (identity, runtime, admin):
            if engine is not None:
                await engine.dispose()
        if created:
            saved = await control.fetchval("SELECT shobj_description(oid,'pg_database') FROM pg_database WHERE datname=$1", name)
            if saved != marker:
                raise RuntimeError("Owned billing target marker changed; refusing cleanup")
            await control.execute("SELECT pg_terminate_backend(pid) FROM pg_stat_activity WHERE datname=$1 AND pid<>pg_backend_pid()", name)
            await control.execute(f'DROP DATABASE "{name}"')
        await control.close()
