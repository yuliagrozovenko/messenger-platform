"""Owned nonempty0027→0028 rehearsal; execution belongs to the root controller."""
import asyncio
from datetime import timedelta
import hashlib
import json
import os
import re
from uuid import uuid4

from alembic import command
from alembic.config import Config
import asyncpg
import pytest
import sqlalchemy as sa
from sqlalchemy.engine import make_url
from sqlalchemy.exc import DBAPIError
from sqlalchemy.dialects import postgresql
from sqlalchemy.schema import CreateIndex

from messenger_platform_api import (
    billing_models as bm, conversation_models as cm, inbox_collaboration_models as ic,
    inbox_storage_models as storage, models as m,
)
from messenger_platform_api.bootstrap import create_demo
from messenger_platform_api.db import make_engine
from test_billing_payment_migration import ROOT, URL_NAMES, _load, _reject, _scope
from test_inbox_collaboration_migration import _seed_attention, _snapshot


def _canonical(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")


def test_0028_static_schema_and_rpc_boundary_match_scoped_models():
    migration = _load(ROOT / "apps/api/migrations/versions/0028_inbox_storage_authority.py", "storage_migration_contract")
    assert (migration.revision, migration.down_revision) == ("0028", "0027")
    assert migration.TENANT_TABLES == tuple(table.name for table in storage.TENANT_TABLES)
    for table in storage.TENANT_TABLES:
        statement, = [statement for statement in migration.SCHEMA_SQL
            if statement.startswith("CREATE TABLE public."+table.name+" ")]
        assert all(re.search(r"\b"+re.escape(column.name)+r"\b", statement) for column in table.c)
        assert all(constraint.name in statement for constraint in table.constraints if constraint.name)
    assert len(migration.FUNCTION_SIGNATURES) == 12
    indexes = [index for index in ic.changes.indexes if index.name in
        {"uq_inbox_storage_note_receipt", "uq_inbox_storage_label_receipt", "uq_inbox_storage_reply_receipt"}]
    assert len(indexes) == 3
    statements = {re.sub(r"\s+|public\.", "", statement) for statement in migration.SCHEMA_SQL}
    for index in indexes:
        assert re.sub(r"\s+", "", str(CreateIndex(index).compile(dialect=postgresql.dialect()))) in statements
    assert set(migration.RUNTIME_SIGNATURES) == {
        "public.inbox_storage_prepare(uuid)",
        "public.inbox_storage_charge(uuid,bigint,bigint,bigint,bigint,bigint,bigint,bigint,bigint,uuid)",
    }
    with pytest.raises(RuntimeError, match="Destructive downgrade disabled"):
        migration.downgrade()


async def _tables(connection):
    return list((await connection.execute(sa.text("SELECT relname FROM pg_class "
        "WHERE relnamespace='public'::regnamespace AND relkind='r' AND relname<>'alembic_version' ORDER BY relname"))).scalars())


async def _protections(connection, tables):
    """Definitions and ACLs, not merely counts, for every preexisting table."""
    queries = {
        "functions": """SELECT p.oid::regprocedure::text AS identity,pg_get_functiondef(p.oid) AS definition,
            p.prosecdef,p.proconfig,r.rolname AS owner,p.proacl::text AS acl FROM pg_proc p
            JOIN pg_roles r ON r.oid=p.proowner WHERE p.pronamespace='public'::regnamespace AND p.prokind='f'""",
        "triggers": """SELECT c.relname,t.tgname,t.tgenabled,t.tgdeferrable,t.tginitdeferred,
            pg_get_triggerdef(t.oid) AS definition FROM pg_trigger t JOIN pg_class c ON c.oid=t.tgrelid
            WHERE c.relnamespace='public'::regnamespace AND c.relname=ANY(:tables) AND NOT t.tgisinternal""",
        "constraints": """SELECT c.relname,k.conname,k.contype,k.condeferrable,k.condeferred,
            pg_get_constraintdef(k.oid) AS definition FROM pg_constraint k JOIN pg_class c ON c.oid=k.conrelid
            WHERE c.relnamespace='public'::regnamespace AND c.relname=ANY(:tables)""",
        "policies": "SELECT * FROM pg_policies WHERE schemaname='public' AND tablename=ANY(:tables)",
        "indexes": "SELECT * FROM pg_indexes WHERE schemaname='public' AND tablename=ANY(:tables)",
        "columns": """SELECT c.relname,a.attname,a.atttypid::regtype::text AS type,a.attnotnull,a.attgenerated,
            pg_get_expr(d.adbin,d.adrelid) AS default_expression FROM pg_attribute a JOIN pg_class c ON c.oid=a.attrelid
            LEFT JOIN pg_attrdef d ON d.adrelid=a.attrelid AND d.adnum=a.attnum
            WHERE c.relnamespace='public'::regnamespace AND c.relname=ANY(:tables) AND a.attnum>0 AND NOT a.attisdropped""",
        "table_flags": """SELECT c.relname,c.relrowsecurity,c.relforcerowsecurity,r.rolname AS owner
            FROM pg_class c JOIN pg_roles r ON r.oid=c.relowner
            WHERE c.relnamespace='public'::regnamespace AND c.relname=ANY(:tables)""",
        "table_grants": """SELECT grantor,grantee,table_name,privilege_type,is_grantable FROM information_schema.table_privileges
            WHERE table_schema='public' AND table_name=ANY(:tables)""",
        "column_grants": """SELECT grantor,grantee,table_name,column_name,privilege_type,is_grantable
            FROM information_schema.column_privileges WHERE table_schema='public' AND table_name=ANY(:tables)""",
    }
    result = {}
    for name, query in queries.items():
        rows = [dict(row) for row in (await connection.execute(sa.text(query), {"tables": tables})).mappings()]
        result[name] = sorted(rows, key=lambda row: json.dumps(row, sort_keys=True, default=str))
    return result


def _assert_preserved_protections(before, after, *, runtime_role=None):
    for name, rows in before.items():
        for row in rows:
            if (name in {"table_grants", "column_grants"} and runtime_role is not None
                    and row["table_name"] == ic.resource_usage.name and row["grantee"] == runtime_role
                    and row["privilege_type"] in {"INSERT", "UPDATE"}):
                assert row not in after[name]
            else:
                assert row in after[name], (name, row)


async def _legacy_seed(runtime, case):
    """0027 writer protocol spelled out; never call the current0028 writers."""
    async with _scope(runtime, tenant=case["tenant"]) as session:
        actor = dict((await session.execute(sa.select(m.memberships).where(
            m.memberships.c.tenant_id == case["tenant"]))).mappings().one())
        now = await session.scalar(sa.select(sa.func.clock_timestamp()))
        account_scope = {"tenant_id": case["tenant"], "account_id": case["account"], "synthetic": True}
        thread_scope = {**account_scope, "conversation_id": case["conversation"]}
        note_id, label_id, reply_id, mention_id, actor_session = (uuid4() for _ in range(5))
        note_body, title, reply_body = "Synthetic expired legacy 私用 🌟", "Legacy title", "Synthetic retained reply"
        expired_at, occurred = now-timedelta(days=1), now-timedelta(days=31)
        await session.execute(ic.notes.insert().values(id=note_id, **thread_scope, version=1, note_sequence=1,
            author_user_id=actor["user_id"], author_membership_id=actor["id"],
            author_membership_generation=actor["access_generation"], created_at=occurred, updated_at=occurred))
        await session.execute(ic.note_revisions.insert().values(id=uuid4(), **thread_scope, note_id=note_id,
            version=1, action="create", body=note_body, actor_user_id=actor["user_id"],
            actor_membership_id=actor["id"], actor_session_id=actor_session,
            original_content_bytes=len(note_body.encode("utf-8")), content_hash=hashlib.sha256(note_body.encode("utf-8")).hexdigest(),
            body_expires_at=expired_at, occurred_at=occurred, created_at=occurred))
        await session.execute(ic.note_mentions.insert().values(id=mention_id, **thread_scope, note_id=note_id,
            version=1, target_membership_id=actor["id"], target_user_id=actor["user_id"],
            target_membership_generation=actor["access_generation"]))
        await session.execute(ic.mention_receipts.insert().values(id=uuid4(), **account_scope, mention_id=mention_id,
            target_membership_id=actor["id"], target_user_id=actor["user_id"],
            target_membership_generation=actor["access_generation"], seen_at=now))
        label_name = 'Synthetic café 私用 🌟\nline\\"'
        await session.execute(ic.labels.insert().values(id=label_id, **account_scope, name=label_name,
            name_key=label_name.casefold(), color="blue", version=1,
            creator_user_id=actor["user_id"], creator_membership_id=actor["id"]))
        await session.execute(ic.conversation_labels.insert().values(id=uuid4(), **thread_scope, label_id=label_id,
            actor_user_id=actor["user_id"], actor_membership_id=actor["id"]))
        await session.execute(ic.saved_replies.insert().values(id=reply_id, **account_scope, version=1,
            creator_user_id=actor["user_id"], creator_membership_id=actor["id"]))
        reply_bytes = len(title.encode("utf-8"))+len(reply_body.encode("utf-8"))
        reply_hash = hashlib.sha256(json.dumps([title, reply_body], ensure_ascii=False, separators=(",", ":")).encode()).hexdigest()
        await session.execute(ic.saved_reply_revisions.insert().values(id=uuid4(), **account_scope,
            saved_reply_id=reply_id, version=1, action="create", title=title, body=reply_body,
            actor_user_id=actor["user_id"], actor_membership_id=actor["id"], actor_session_id=actor_session,
            original_content_bytes=reply_bytes, content_hash=reply_hash, occurred_at=now))
        await session.execute(ic.read_markers.insert().values(id=uuid4(), **thread_scope,
            membership_id=actor["id"], membership_generation=actor["access_generation"], user_id=actor["user_id"],
            seen_inbound_sequence=8))
        receipts, metadata_bytes = [], 0
        for sequence, action, scope in ((1, "note_create", "note"), (2, "label_create", "label"),
                (3, "saved_reply_create", "saved_reply"), (4, "labels_set", "conversation_labels")):
            snapshot = ({"id": str(note_id), "account_id": str(case["account"]), "conversation_id": str(case["conversation"]),
                "version": 1, "synthetic": True} if scope == "note" else
                {"label": {"id": str(label_id), "account_id": str(case["account"]), "version": 1}} if scope == "label" else
                {"saved_reply": {"id": str(reply_id), "account_id": str(case["account"]), "version": 1}} if scope == "saved_reply" else
                {"conversation_id": str(case["conversation"]), "labels_version": 2, "label_ids": [str(label_id)]})
            metadata = {"label_name": label_name, "color": "blue"} if scope == "label" else {}
            identifier, key = uuid4(), f"legacy-storage-{sequence}"
            digest = hashlib.sha256(_canonical({"synthetic_intent": key})).hexdigest()
            envelope = {"change_id": str(identifier), "tenant_id": str(case["tenant"]), "account_id": str(case["account"]),
                "sequence": sequence, "command_scope": scope, "idempotency_key": key, "request_hash": digest,
                "action": action, "object_version": 2 if scope == "conversation_labels" else 1, "actor_user_id": str(actor["user_id"]),
                "actor_membership_id": str(actor["id"]), "actor_session_id": str(actor_session),
                "conversation_id": str(case["conversation"]) if scope in {"note", "conversation_labels"} else None,
                "note_id": str(note_id) if scope == "note" else None,
                "label_id": str(label_id) if scope == "label" else None,
                "saved_reply_id": str(reply_id) if scope == "saved_reply" else None,
                "response_snapshot": snapshot, "resource_metadata": metadata}
            encoded = _canonical(envelope)
            await session.execute(ic.changes.insert().values(id=identifier, **account_scope, sequence=sequence,
                command_scope=scope, idempotency_key=key, request_hash=digest, action=action,
                object_version=2 if scope == "conversation_labels" else 1,
                actor_user_id=actor["user_id"], actor_membership_id=actor["id"], actor_session_id=actor_session,
                conversation_id=case["conversation"] if scope in {"note", "conversation_labels"} else None,
                note_id=note_id if scope == "note" else None, label_id=label_id if scope == "label" else None,
                saved_reply_id=reply_id if scope == "saved_reply" else None,
                response_snapshot=snapshot, resource_metadata=metadata, retained_metadata_bytes=len(encoded),
                occurred_at=occurred, idempotency_expires_at=occurred+timedelta(days=7), created_at=occurred))
            receipts.append((identifier, encoded))
            metadata_bytes += len(encoded)
        totals = {"retained_content_bytes": len(note_body.encode("utf-8"))+reply_bytes+metadata_bytes,
            "notes": 1, "revisions": 2, "mentions": 1, "markers": 2, "labels": 1, "saved_replies": 1, "changes": 4}
        await session.execute(ic.resource_usage.insert().values(tenant_id=case["tenant"], **totals))
        await session.execute(m.accounts.update().where(m.accounts.c.id == case["account"]).values(next_inbox_sequence=4))
        await session.execute(cm.conversations.update().where(cm.conversations.c.id == case["conversation"])
            .values(next_note_sequence=1, labels_version=2))
    return {"actor": actor, "note": note_id, "label": label_id, "receipts": receipts,
        "totals": totals, "purge_bytes": len(note_body.encode("utf-8"))}


async def _corrupt_legacy(admin, fixture, case, kind, *, restore):
    # Only our scratch rows; every temporarily disabled guard is restored in
    # the same transaction, including on an exception or failed assertion.
    if kind == "metadata":
        table, guard = ic.changes, "inbox_change_immutable"
        identifier, encoded = fixture["receipts"][0]
        predicate, values = table.c.id == identifier, {"retained_metadata_bytes": len(encoded)+(0 if restore else 1)}
    else:
        table, guard = ic.resource_usage, "inbox_resource_guard"
        predicate, values = table.c.tenant_id == case["tenant"], {"notes": fixture["totals"]["notes"]+(0 if restore else 1)}
    async with admin.begin() as connection:
        await connection.execute(sa.text(f'ALTER TABLE public."{table.name}" DISABLE TRIGGER "{guard}"'))
        await connection.execute(table.update().where(predicate).values(**values))
        await connection.execute(sa.text("SET CONSTRAINTS ALL IMMEDIATE"))
        await connection.execute(sa.text(f'ALTER TABLE public."{table.name}" ENABLE TRIGGER "{guard}"'))


async def _verify_sealed_role(admin, sources):
    runtime_role = sources[1].username
    roles = [source.username for source in sources[1:]] + [ic.MAINTENANCE_ROLE, "messenger_inbox_realtime_maintenance"]
    async with admin.connect() as connection:
        owner = (await connection.execute(sa.text("SELECT rolcanlogin,rolsuper,rolcreatedb,rolcreaterole,rolinherit,"
            "rolbypassrls,rolreplication FROM pg_roles WHERE rolname=:role"), {"role": storage.OWNER_ROLE})).one()
        assert not any(owner)
        assert not await connection.scalar(sa.text("SELECT count(*) FROM pg_auth_members WHERE roleid="
            "(SELECT oid FROM pg_roles WHERE rolname=:role) OR member=(SELECT oid FROM pg_roles WHERE rolname=:role)"),
            {"role": storage.OWNER_ROLE})
        assert not await connection.scalar(sa.text("SELECT has_schema_privilege(:role,'public','CREATE')"),
            {"role": storage.OWNER_ROLE})
        for table in storage.TENANT_TABLES:
            row = (await connection.execute(sa.text("SELECT c.relrowsecurity,c.relforcerowsecurity,r.rolname "
                "FROM pg_class c JOIN pg_roles r ON r.oid=c.relowner WHERE c.oid=to_regclass(:name)"),
                {"name": "public."+table.name})).one()
            assert row == (True, True, sources[0].username)
            for role in roles:
                for privilege in ("SELECT", "INSERT", "UPDATE", "DELETE", "TRUNCATE", "REFERENCES", "TRIGGER"):
                    assert not await connection.scalar(sa.text("SELECT has_table_privilege(:role,:table,:privilege)"),
                        {"role": role, "table": "public."+table.name, "privilege": privilege})
        assert await connection.scalar(sa.text("SELECT has_table_privilege(:role,'public.inbox_resource_usage','SELECT')"),
            {"role": runtime_role})
        for privilege in ("INSERT", "UPDATE", "DELETE"):
            assert not await connection.scalar(sa.text("SELECT has_table_privilege(:role,'public.inbox_resource_usage',:privilege)"),
                {"role": runtime_role, "privilege": privilege})
        for signature in ("public.inbox_storage_prepare(uuid)",
                "public.inbox_storage_charge(uuid,bigint,bigint,bigint,bigint,bigint,bigint,bigint,bigint,uuid)"):
            row = (await connection.execute(sa.text("SELECT p.prosecdef,p.proconfig,r.rolname FROM pg_proc p "
                "JOIN pg_roles r ON r.oid=p.proowner WHERE p.oid=to_regprocedure(:signature)"),
                {"signature": signature})).one()
            assert row == (True, ["search_path=pg_catalog"], storage.OWNER_ROLE)
            assert not await connection.scalar(sa.text("SELECT EXISTS(SELECT 1 FROM pg_proc p,"
                "LATERAL aclexplode(coalesce(p.proacl,acldefault('f',p.proowner))) a "
                "WHERE p.oid=to_regprocedure(:signature) AND a.grantee=0 AND a.privilege_type='EXECUTE')"),
                {"signature": signature})
            for role in roles:
                allowed = await connection.scalar(sa.text("SELECT has_function_privilege(:role,:signature,'EXECUTE')"),
                    {"role": role, "signature": signature})
                assert allowed is (role == runtime_role)


async def _verify_runtime_forgeries(admin, runtime, case, fixture, foreign):
    tenant = case["tenant"]
    await _reject(runtime, "SELECT * FROM public.inbox_storage_prepare(:foreign)", {"foreign": foreign["tenant"]},
        tenant=tenant, state="42501")
    await _reject(runtime, ic.resource_usage.update().where(ic.resource_usage.c.tenant_id == tenant)
        .values(retained_content_bytes=ic.resource_usage.c.retained_content_bytes+1), tenant=tenant, state="42501")
    for table in storage.TENANT_TABLES:
        await _reject(runtime, sa.select(table), tenant=tenant, state="42501")
    async with admin.connect() as connection:
        tables = await _tables(connection)
        before = await _snapshot(connection, tables)
    for operation in ("source_without_charge", "charge_without_source", "historical_receipt_rebind"):
        with pytest.raises(DBAPIError) as error:
            async with _scope(runtime, tenant=tenant) as session:
                await session.execute(sa.select(m.accounts).where(m.accounts.c.id == case["account"])
                    .with_for_update(key_share=True))
                await session.execute(sa.select(m.memberships).where(m.memberships.c.id == fixture["actor"]["id"])
                    .with_for_update(read=True))
                await session.execute(sa.text("SELECT * FROM public.inbox_storage_prepare(:tenant)"), {"tenant": tenant})
                if operation == "source_without_charge":
                    await session.execute(ic.labels.insert().values(id=uuid4(), tenant_id=tenant, account_id=case["account"],
                        name="Synthetic unpaired", name_key="synthetic unpaired", color="gray", version=1,
                        creator_user_id=fixture["actor"]["user_id"], creator_membership_id=fixture["actor"]["id"]))
                elif operation == "charge_without_source":
                    #0-byte counter growth reaches the deferred equality check even over cap.
                    await session.execute(sa.text("SELECT * FROM public.inbox_storage_charge(:tenant,0,0,0,0,0,1)"),
                        {"tenant": tenant})
                else:
                    receipt, encoded = fixture["receipts"][0]
                    await session.execute(sa.text("SELECT * FROM public.inbox_storage_charge(:tenant,:bytes,0,0,0,0,0,0,1,:receipt)"),
                        {"tenant": tenant, "bytes": len(encoded), "receipt": receipt})
                await session.execute(sa.text("SET CONSTRAINTS ALL IMMEDIATE"))
        assert error.value.orig.sqlstate == "23514"
        async with admin.connect() as connection:
            assert await _snapshot(connection, tables) == before


async def _verify_purge_without_billing_lock(admin, case, fixture):
    async with admin.connect() as connection:
        before = dict((await connection.execute(sa.select(storage.resource_usage).where(
            storage.resource_usage.c.tenant_id == case["tenant"]))).mappings().one())
    async with admin.begin() as blocker:
        await blocker.execute(sa.select(bm.subscriptions).where(bm.subscriptions.c.tenant_id == case["tenant"])
            .with_for_update())
        async with admin.begin() as connection:
            await connection.execute(sa.text("SET LOCAL statement_timeout='2000ms'"))
            await connection.execute(sa.text('SET LOCAL ROLE "messenger_inbox_maintenance"'))
            result = (await connection.execute(sa.text("SELECT * FROM public.inbox_purge_expired(:tenant,100)"),
                {"tenant": case["tenant"]})).one()
            assert result == (1, fixture["purge_bytes"])
    async with admin.begin() as connection:
        await connection.execute(sa.text('SET LOCAL ROLE "messenger_inbox_maintenance"'))
        assert (await connection.execute(sa.text("SELECT * FROM public.inbox_purge_expired(:tenant,100)"),
            {"tenant": case["tenant"]})).one() == (0, 0)
    async with admin.connect() as connection:
        after = (await connection.execute(sa.select(storage.resource_usage).where(
            storage.resource_usage.c.tenant_id == case["tenant"]))).mappings().one()
        old = (await connection.execute(sa.select(ic.resource_usage).where(
            ic.resource_usage.c.tenant_id == case["tenant"]))).mappings().one()
        assert after["inbox_measured_bytes"] == old["retained_content_bytes"] == before["inbox_measured_bytes"]-fixture["purge_bytes"]
        for name in storage.INBOX_DIMENSIONS[1:]:
            assert after["inbox_measured_"+name] == before["inbox_measured_"+name]


async def test_actual_0028_rejects_bad_legacy_then_preserves_nonempty_0027_and_seals_usage():
    values = [os.getenv(name) for name in URL_NAMES]
    if not all(values):
        pytest.skip("Dedicated local PostgreSQL roles required for storage migration rehearsal")
    sources = [make_url(value) for value in values]
    for source in sources:
        if (source.drivername != "postgresql+asyncpg" or source.host != "127.0.0.1" or source.port != 55432
                or source.database != "messenger_platform_test"):
            pytest.fail("Storage migration rehearsal refuses another database or remote host")
    name, marker = "mp_storage_"+uuid4().hex, uuid4().hex
    control = await asyncpg.connect(host=sources[0].host, port=sources[0].port, user=sources[0].username,
        password=sources[0].password, database="postgres", timeout=5, command_timeout=30)
    targets = [source.set(database=name).render_as_string(hide_password=False) for source in sources]
    config = Config()
    config.set_main_option("script_location", str(ROOT / "apps/api/migrations"))
    config.set_main_option("sqlalchemy.url", targets[0].replace("%", "%%"))
    created, engines = False, []
    try:
        await control.execute(f'CREATE DATABASE "{name}"')
        created = True
        await control.execute(f'COMMENT ON DATABASE "{name}" IS \'{marker}\'')
        await control.execute(f'ALTER DATABASE "{name}" SET statement_timeout=\'15000ms\'')
        await control.execute(f'ALTER DATABASE "{name}" SET lock_timeout=\'5000ms\'')
        await asyncio.to_thread(command.upgrade, config, "0018")
        admin = make_engine(targets[0], pool_size=2, max_overflow=0)
        runtime = make_engine(targets[1], pool_size=2, max_overflow=0)
        engines += [admin, runtime]
        demos = [await create_demo(admin, name="Synthetic storage preservation "+suffix) for suffix in ("A", "B")]
        async with admin.begin() as connection:
            cases = [await _seed_attention(connection, demo) for demo in demos]
        await admin.dispose()
        await asyncio.to_thread(command.upgrade, config, "0027")
        async with admin.begin() as connection:
            await connection.execute(m.memberships.update().where(m.memberships.c.tenant_id.in_(
                [case["tenant"] for case in cases])).values(all_accounts=True))
        fixtures = [await _legacy_seed(runtime, case) for case in cases]
        async with admin.begin() as connection:
            await connection.execute(bm.subscriptions.update().where(bm.subscriptions.c.tenant_id.in_(
                [case["tenant"] for case in cases])).values(storage_bytes_limit=0, state="suspended"))
        async with admin.connect() as connection:
            tables = await _tables(connection)
            baseline = await _snapshot(connection, tables)
            protections = await _protections(connection, tables)
            assert all(baseline[table.name] for table in ic.TENANT_TABLES)
        for kind in ("metadata", "counter"):
            await _corrupt_legacy(admin, fixtures[0], cases[0], kind, restore=False)
            async with admin.connect() as connection:
                corrupted = await _snapshot(connection, tables)
            await admin.dispose()
            await runtime.dispose()
            with pytest.raises(DBAPIError) as rejected:
                await asyncio.to_thread(command.upgrade, config, "0028")
            assert rejected.value.orig.sqlstate == "23514", getattr(rejected.value.orig.__cause__, "message", None)
            async with admin.connect() as connection:
                assert await connection.scalar(sa.text("SELECT version_num FROM alembic_version")) == "0027"
                assert await _tables(connection) == tables
                assert await _snapshot(connection, tables) == corrupted
                assert await _protections(connection, tables) == protections
            await _corrupt_legacy(admin, fixtures[0], cases[0], kind, restore=True)
            async with admin.connect() as connection:
                assert await _snapshot(connection, tables) == baseline
        await admin.dispose()
        await runtime.dispose()
        await asyncio.to_thread(command.upgrade, config, "0028")
        async with admin.connect() as connection:
            assert await connection.scalar(sa.text("SELECT version_num FROM alembic_version")) == "0028"
            assert set(await _tables(connection)) == set(tables) | {table.name for table in storage.TENANT_TABLES}
            assert await _snapshot(connection, tables) == baseline
            _assert_preserved_protections(protections, await _protections(connection, tables), runtime_role=sources[1].username)
            for case, fixture in zip(cases, fixtures, strict=True):
                shadow = (await connection.execute(sa.select(storage.resource_usage).where(
                    storage.resource_usage.c.tenant_id == case["tenant"]))).mappings().one()
                for dimension in storage.INBOX_DIMENSIONS:
                    legacy = "retained_content_bytes" if dimension == "bytes" else dimension
                    assert shadow["inbox_measured_"+dimension] == fixture["totals"][legacy]
                assert all(shadow[field] == 0 for field in storage.MEDIA_DIMENSIONS)
                for identifier, encoded in fixture["receipts"]:
                    actual = await connection.scalar(sa.text("SELECT public.inbox_change_metadata_v1(c) "
                        "FROM public.inbox_changes c WHERE c.id=:id AND c.tenant_id=:tenant"),
                        {"id": identifier, "tenant": case["tenant"]})
                    assert bytes(actual) == encoded
        await _verify_sealed_role(admin, sources)
        await _verify_runtime_forgeries(admin, runtime, cases[0], fixtures[0], cases[1])
        await _verify_purge_without_billing_lock(admin, cases[0], fixtures[0])
    finally:
        disposed = await asyncio.gather(*(engine.dispose() for engine in engines), return_exceptions=True)
        try:
            if created:
                saved = await control.fetchval("SELECT shobj_description(oid,'pg_database') FROM pg_database WHERE datname=$1", name)
                if saved != marker:
                    raise RuntimeError("Owned storage target marker changed; refusing cleanup")
                await control.execute("SELECT pg_terminate_backend(pid) FROM pg_stat_activity "
                    "WHERE datname=$1 AND pid<>pg_backend_pid()", name)
                await control.execute(f'DROP DATABASE "{name}"')
        finally:
            await control.close()
        if any(isinstance(result, BaseException) for result in disposed):
            raise RuntimeError("Owned storage engine cleanup failed") from None
