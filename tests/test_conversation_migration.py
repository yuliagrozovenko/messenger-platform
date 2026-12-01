"""Actual 0017 → 0018 rehearsal in an owned, marked local scratch database."""
import asyncio
from datetime import datetime, timedelta, timezone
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

from messenger_platform_api import conversation_models as cm, models as m
from messenger_platform_api.bootstrap import create_demo
from messenger_platform_api.db import make_engine, tenant_session
from messenger_platform_api.schema import metadata


def test_conversation_metadata_resolves_scoped_links_without_cycles():
    """Compile all foreign keys against the complete schema before any DB use."""
    order = {table.name: position for position, table in enumerate(metadata.sorted_tables)}
    for name in ("contacts", "conversations", "conversation_changes", "messages"):
        table = metadata.tables[name]
        assert str(CreateTable(table).compile(dialect=postgresql.dialect()))
        for constraint in table.foreign_key_constraints:
            assert order[constraint.referred_table.name] < order[name]
    identity = next(fk for fk in m.messages.foreign_key_constraints
        if fk.name == "fk_message_conversation_identity")
    assert list(identity.column_keys) == ["tenant_id", "account_id", "conversation_id", "destination_kind", "destination_id"]
    actor = next(fk for fk in cm.changes.foreign_key_constraints if fk.name == "fk_conversation_change_actor")
    assert list(actor.column_keys) == ["tenant_id", "actor_membership_id", "actor_user_id"]


async def _snapshot(connection, table):
    return [dict(row) for row in (await connection.execute(sa.text(f'SELECT * FROM "{table}" ORDER BY id'))).mappings()]


async def _reject(engine, tenant, sql, parameters, state):
    with pytest.raises(DBAPIError) as error:
        async with tenant_session(engine, tenant) as session:
            await session.execute(sa.text(sql), parameters)
    assert error.value.orig.sqlstate == state


async def test_actual_0018_backfill_preserves_evidence_and_enforces_scopes():
    urls = [os.getenv(name) for name in ("TEST_DATABASE_ADMIN_URL", "TEST_DATABASE_URL", "TEST_IDENTITY_DATABASE_URL")]
    if not all(urls):
        pytest.skip("Dedicated local PostgreSQL roles required for migration rehearsal")
    sources = [make_url(value) for value in urls]
    for url in sources:
        if url.drivername != "postgresql+asyncpg" or url.host != "127.0.0.1" or url.port != 55432 or url.database != "messenger_platform_test":
            pytest.fail("Conversation migration refuses any other database or remote host")
    name, marker = "mp_conversation_" + uuid4().hex, uuid4().hex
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
        await asyncio.to_thread(command.upgrade, config, "0017")
        admin = make_engine(targets[0], pool_size=2, max_overflow=0)
        a = await create_demo(admin, name="Synthetic inbox migration A")
        b = await create_demo(admin, name="Synthetic inbox migration B")
        tenant_a, tenant_b = UUID(a["tenant_id"]), UUID(b["tenant_id"])
        account_a, account_b, account_a2 = UUID(a["account_id"]), UUID(b["account_id"]), uuid4()
        user_a, user_b = UUID(a["user_id"]), UUID(b["user_id"])
        key_a = UUID(a["api_key_id"])
        base = datetime(2025, 1, 1, tzinfo=timezone.utc)
        large_id = "900719925474099312345"
        messages = [
            # Reversed insertion order makes the equal-timestamp tie meaningful.
            (UUID(int=102), tenant_a, account_a, "user", large_id, "live", base, None),
            (UUID(int=101), tenant_a, account_a, "user", large_id, "live", base, None),
            (UUID(int=103), tenant_a, account_a, "user", large_id, "history_import", base+timedelta(days=1), None),
            (UUID(int=104), tenant_a, account_a, "chat", large_id, "live", base+timedelta(hours=2), None),
            (UUID(int=105), tenant_a, account_a2, "user", large_id, "live", base+timedelta(hours=3), None),
            (UUID(int=106), tenant_b, account_b, "user", large_id, "live", base+timedelta(hours=4), None),
            (UUID(int=107), tenant_a, account_a, "user", "history-only", "history_import", base+timedelta(days=2), None),
            (UUID(int=108), tenant_a, account_a, "user", large_id, "live", base+timedelta(hours=1), user_a),
        ]
        legacy_id = UUID(int=109)
        operation, outbox_id, usage_id, attempt_id, event_id, audit_id = (uuid4() for _ in range(6))
        async with admin.begin() as connection:
            await connection.execute(sa.text("""INSERT INTO messenger_accounts
                (id,tenant_id,name,connector_type,status) VALUES (:id,:tenant,'Synthetic second account','simulator','connected')"""),
                {"id": account_a2, "tenant": tenant_a})
            # A distinct local membership enables same-tenant/wrong-user FK tests.
            member_other = uuid4()
            await connection.execute(sa.text("INSERT INTO memberships (id,tenant_id,user_id,role) VALUES (:id,:tenant,:user,'operator')"),
                {"id": member_other, "tenant": tenant_a, "user": user_b})
            member_a = await connection.scalar(sa.text("SELECT id FROM memberships WHERE tenant_id=:tenant AND user_id=:user"),
                {"tenant": tenant_a, "user": user_a})
            member_b = await connection.scalar(sa.text("SELECT id FROM memberships WHERE tenant_id=:tenant AND user_id=:user"),
                {"tenant": tenant_b, "user": user_b})
            for mid, tenant, account, kind, destination, source, timestamp, actor in messages:
                command_fields = {} if actor is None else {"operation": uuid4(), "idem": "old-operator",
                    "hash": "2"*64, "idem_expiry": base+timedelta(days=7), "not_before": base, "expires": base+timedelta(days=1)}
                await connection.execute(sa.text("""INSERT INTO messages
                    (id,tenant_id,account_id,actor_user_id,actor_origin,direction,source,destination_kind,
                     destination_id,chat_id,text,status,provider_message_id,created_at,updated_at,operation_id,
                     idempotency_key,request_hash,request_hash_version,idempotency_expires_at,not_before,expires_at)
                    VALUES (:id,:tenant,:account,:actor,:origin,:direction,:source,:kind,:destination,:chat,
                     'Synthetic legacy history',:status,:provider,:timestamp,:timestamp,:operation,:idem,:hash,
                     :hash_version,:idem_expiry,:not_before,:expires)"""),
                    {"id": mid, "tenant": tenant, "account": account, "actor": actor,
                     "origin": "operator" if actor else "integration", "direction": "outbound" if actor else "inbound",
                     "source": source, "kind": kind, "destination": destination, "chat": destination if kind == "chat" else None,
                     "status": "queued" if actor else "received", "provider": None if actor else "legacy-"+str(mid),
                     "timestamp": timestamp, "hash_version": 2 if actor else 1,
                     **{field: command_fields.get(field) for field in ("operation", "idem", "hash", "idem_expiry", "not_before", "expires")}})
            await connection.execute(sa.text("""INSERT INTO messages
                (id,tenant_id,account_id,api_key_id,operation_id,idempotency_key,request_hash,request_hash_version,
                 idempotency_expires_at,destination_kind,destination_id,chat_id,text,status,not_before,expires_at,
                 created_at,updated_at) VALUES (:id,:tenant,:account,:key,:operation,'legacy-hash-v1',:hash,1,
                 :idem_expiry,'chat','0001:business:no-phone','0001:business:no-phone','Synthetic preserved command',
                 'queued',:timestamp,:expires,:timestamp,:timestamp)"""),
                {"id": legacy_id, "tenant": tenant_a, "account": account_a, "key": key_a, "operation": operation,
                 "hash": "1"*64, "idem_expiry": base+timedelta(days=7), "timestamp": base,
                 "expires": base+timedelta(days=1)})
            for table, item_id in (("outbox_jobs", outbox_id), ("usage_ledger", usage_id)):
                await connection.execute(sa.text(f"INSERT INTO {table} (id,tenant_id,account_id,message_id,state) VALUES (:id,:tenant,:account,:message,:state)"),
                    {"id": item_id, "tenant": tenant_a, "account": account_a, "message": legacy_id,
                     "state": "pending" if table == "outbox_jobs" else "reserved"})
            await connection.execute(sa.text("UPDATE workspace_quotas SET reserved=1 WHERE tenant_id=:tenant"), {"tenant": tenant_a})
            await connection.execute(sa.text("""INSERT INTO message_attempts
                (id,tenant_id,account_id,message_id,generation,status,result_evidence)
                VALUES (:id,:tenant,:account,:message,1,'synthetic_pending',CAST(:evidence AS jsonb))"""),
                {"id": attempt_id, "tenant": tenant_a, "account": account_a, "message": legacy_id,
                 "evidence": '{"synthetic":true,"uncertain":true}'})
            await connection.execute(sa.text("""INSERT INTO event_log
                (id,tenant_id,account_id,message_id,sequence,event_type,body)
                VALUES (:id,:tenant,:account,:message,1,'message.queued',CAST(:body AS jsonb))"""),
                {"id": event_id, "tenant": tenant_a, "account": account_a, "message": legacy_id,
                 "body": '{"synthetic":true,"status":"queued"}'})
            await connection.execute(sa.text("INSERT INTO audit_log (id,tenant_id,actor_key_id,action,object_id) VALUES (:id,:tenant,:key,'message.accepted',:message)"),
                {"id": audit_id, "tenant": tenant_a, "key": key_a, "message": legacy_id})
            await connection.execute(sa.text("UPDATE messenger_accounts SET next_sequence=1 WHERE id=:account"), {"account": account_a})
            preserved = {table: await _snapshot(connection, table) for table in
                ("messages", "outbox_jobs", "usage_ledger", "message_attempts", "event_log", "audit_log", "messenger_accounts")}
            quota_before = [dict(row) for row in (await connection.execute(sa.text("SELECT * FROM workspace_quotas ORDER BY tenant_id"))).mappings()]
        # Match the stopped-writer migration contract: old prepared statements
        # and their cached result shape must not survive an external ALTER.
        await admin.dispose()
        await asyncio.to_thread(command.upgrade, config, "0018")
        async with admin.connect() as connection:
            assert await connection.scalar(sa.text("SELECT version_num FROM alembic_version")) == "0018"
            after = await _snapshot(connection, "messages")
            assert [{column: row[column] for column in preserved["messages"][0]} for row in after] == preserved["messages"]
            for table, before in preserved.items():
                if table != "messages":
                    assert await _snapshot(connection, table) == before
            assert [dict(row) for row in (await connection.execute(sa.text("SELECT * FROM workspace_quotas ORDER BY tenant_id"))).mappings()] == quota_before
            convs = await _snapshot(connection, "conversations")
            contacts = await _snapshot(connection, "contacts")
            assert len(convs) == 6 and len(contacts) == 4
            lookup = {(row["tenant_id"], row["account_id"], row["destination_kind"], row["destination_id"]): row for row in convs}
            user_conv = lookup[(tenant_a, account_a, "user", large_id)]
            chat_conv = lookup[(tenant_a, account_a, "chat", large_id)]
            history_conv = lookup[(tenant_a, account_a, "user", "history-only")]
            assert len({lookup[(tenant, account, kind, large_id)]["id"] for tenant, account, kind in
                ((tenant_a, account_a, "user"), (tenant_a, account_a, "chat"), (tenant_a, account_a2, "user"),
                 (tenant_b, account_b, "user"))}) == 4
            assert user_conv["next_sequence"] == 4 and user_conv["last_live_sequence"] == 3
            assert user_conv["last_activity_at"] == base+timedelta(hours=1)
            assert history_conv["next_sequence"] == 1 and history_conv["last_live_sequence"] == 0
            assert history_conv["last_activity_at"] is None and chat_conv["primary_contact_id"] is None
            assert all(row["control_version"] == 1 and row["control_mode"] == "shared" and row["status"] == "open"
                and row["assignee_membership_id"] is None and row["synthetic"] for row in convs)
            assert all(row["identity_evidence"] == "requested_destination" for row in contacts)
            assert next(row for row in contacts if row["id"] == user_conv["primary_contact_id"])["provider_user_id"] == large_id
            ordered = sorted((row for row in after if row["conversation_id"] == user_conv["id"]),
                key=lambda row: row["conversation_sequence"])
            assert [row["id"].int for row in ordered] == [101, 102, 108, 103]
            assert all(row["conversation_control_version"] is None and row["provider_timestamp"] is None for row in after)
            assert next(row for row in after if row["id"].int == 108)["actor_membership_id"] == member_a
            assert all(row["actor_membership_id"] is None for row in after if row["actor_origin"] != "operator")
            assert await connection.scalar(sa.text("SELECT count(*) FROM conversation_changes")) == 0
            assert await connection.scalar(sa.text("""SELECT count(*) FROM pg_class
                WHERE relname IN ('contacts','conversations','conversation_changes') AND relrowsecurity AND relforcerowsecurity""")) == 3
            for table in ("contacts", "conversations", "conversation_changes"):
                for privilege in ("SELECT", "INSERT", "UPDATE", "DELETE"):
                    allowed = await connection.scalar(sa.text("SELECT has_table_privilege(:role,:table,:privilege)"),
                        {"role": sources[1].username, "table": table, "privilege": privilege})
                    assert allowed is (table != "conversation_changes" or privilege in ("SELECT", "INSERT"))
                    assert not await connection.scalar(sa.text("SELECT has_table_privilege(:role,:table,:privilege)"),
                        {"role": sources[2].username, "table": table, "privilege": privilege})
        runtime = make_engine(targets[1], pool_size=2, max_overflow=0)
        identity = make_engine(targets[2], pool_size=1, max_overflow=0)
        async with runtime.connect() as connection:
            assert await connection.scalar(sa.text("SELECT count(*) FROM conversations")) == 0
        # Freeze the projection to the 0018 columns used for scope evidence.
        # Selecting the current Table would expand later private attention
        # columns against this deliberately historical rehearsal database.
        scope_0018 = sa.select(cm.conversations.c.id, cm.conversations.c.tenant_id, cm.conversations.c.account_id)
        for tenant, expected in ((tenant_a, 5), (tenant_b, 1), (tenant_a, 5)):
            async with tenant_session(runtime, tenant) as session:
                assert await session.scalar(sa.select(sa.func.count()).select_from(cm.conversations)) == expected
                scoped = (await session.execute(scope_0018)).mappings().all()
                expected_rows = [row for row in convs if row["tenant_id"] == tenant]
                assert len(scoped) == expected
                assert {row["id"] for row in scoped} == {row["id"] for row in expected_rows}
                assert {row["tenant_id"] for row in scoped} == {tenant}
                assert {row["account_id"] for row in scoped} == {row["account_id"] for row in expected_rows}
                assert not (await session.execute(scope_0018.where(cm.conversations.c.tenant_id != tenant))).all()
        async with runtime.connect() as connection:
            assert await connection.scalar(sa.text("SELECT count(*) FROM conversations")) == 0
        with pytest.raises(DBAPIError) as error:
            async with identity.connect() as connection:
                await connection.execute(sa.text("SELECT * FROM conversations"))
        assert error.value.orig.sqlstate == "42501"
        params = {"id": user_conv["id"], "member": member_b}
        await _reject(runtime, tenant_a, "UPDATE conversations SET assignee_membership_id=:member WHERE id=:id", params, "23503")
        wrong_contact = lookup[(tenant_a, account_a, "user", "history-only")]["primary_contact_id"]
        await _reject(runtime, tenant_a, "UPDATE conversations SET primary_contact_id=:contact WHERE id=:id",
            {"id": user_conv["id"], "contact": wrong_contact}, "23503")
        await _reject(runtime, tenant_a, "UPDATE messages SET conversation_id=:conversation,conversation_sequence=100 WHERE id=:id",
            {"id": UUID(int=101), "conversation": chat_conv["id"]}, "23503")
        await _reject(runtime, tenant_a, "UPDATE messages SET actor_membership_id=:member WHERE id=:id",
            {"id": UUID(int=108), "member": member_other}, "23503")
        await _reject(runtime, tenant_a, "UPDATE messages SET actor_membership_id=:member,actor_user_id=:user WHERE id=:id",
            {"id": legacy_id, "member": member_a, "user": user_a}, "23514")
        await _reject(runtime, tenant_a, "UPDATE messages SET conversation_sequence=1 WHERE id=:id", {"id": UUID(int=103)}, "23505")
        await _reject(runtime, tenant_a, "INSERT INTO conversations (id,tenant_id,account_id,destination_kind,destination_id) VALUES (:id,:tenant,:account,'chat','foreign-account')",
            {"id": uuid4(), "tenant": tenant_a, "account": account_b}, "23503")
        await _reject(runtime, tenant_a, "INSERT INTO conversations (id,tenant_id,account_id,destination_kind,destination_id) VALUES (:id,:tenant,:account,'chat','foreign-tenant')",
            {"id": uuid4(), "tenant": tenant_b, "account": account_b}, "42501")
        await _reject(runtime, tenant_a, "INSERT INTO conversations (id,tenant_id,account_id,destination_kind,destination_id) VALUES (:id,:tenant,:account,'user',:destination)",
            {"id": uuid4(), "tenant": tenant_a, "account": account_a, "destination": large_id}, "23505")
        change = {"id": uuid4(), "tenant_id": tenant_a, "account_id": account_a, "conversation_id": user_conv["id"],
            "control_version": 2, "actor_user_id": user_a, "actor_membership_id": member_a,
            "actor_session_id": uuid4(), "action": "takeover", "idempotency_key": "control-once", "request_hash": "3"*64,
            "response_snapshot": {"id": str(user_conv["id"]), "control_version": 2}, "old_control_mode": "shared",
            "new_control_mode": "manual", "old_status": "open", "new_status": "open"}
        with pytest.raises(DBAPIError) as error:
            async with tenant_session(runtime, tenant_a) as session:
                await session.execute(sa.insert(cm.changes).values(**{**change, "actor_membership_id": member_other}))
        assert error.value.orig.sqlstate == "23503"
        with pytest.raises(DBAPIError) as error:
            async with tenant_session(runtime, tenant_a) as session:
                await session.execute(sa.insert(cm.changes).values(**{**change, "new_assignee_membership_id": member_b}))
        assert error.value.orig.sqlstate == "23503"
        async with tenant_session(runtime, tenant_a) as session:
            await session.execute(sa.insert(cm.changes).values(**change))
        for sql in ("UPDATE conversation_changes SET new_status='resolved' WHERE id=:id", "DELETE FROM conversation_changes WHERE id=:id"):
            await _reject(runtime, tenant_a, sql, {"id": change["id"]}, "42501")
        async with tenant_session(runtime, tenant_b) as session:
            assert await session.scalar(sa.select(sa.func.count()).select_from(cm.changes)) == 0
        async with tenant_session(runtime, tenant_a) as session:
            assert await session.scalar(sa.select(cm.changes.c.response_snapshot)) == change["response_snapshot"]
    finally:
        for engine in (identity, runtime, admin):
            if engine is not None:
                await engine.dispose()
        if created:
            saved = await control.fetchval("SELECT shobj_description(oid,'pg_database') FROM pg_database WHERE datname=$1", name)
            if saved != marker:
                raise RuntimeError("Owned conversation target marker changed; refusing cleanup")
            # Only this UUID-named, marker-verified database can be terminated.
            # This also cleans up an uncertain migration connection after failure.
            await control.execute("SELECT pg_terminate_backend(pid) FROM pg_stat_activity WHERE datname=$1 AND pid<>pg_backend_pid()", name)
            await control.execute(f'DROP DATABASE "{name}"')
        await control.close()
