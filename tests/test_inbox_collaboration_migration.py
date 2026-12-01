"""Static0022 contract and actual nonempty0021 preservation in an owned database.

Only root executes PostgreSQL rehearsals. The isolated target is synthetic,
marked, and always removed without touching source development/test fixtures.
"""
import asyncio
from datetime import timedelta
import os
from uuid import UUID, uuid4

from alembic import command
from alembic.config import Config
import asyncpg
import pytest
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql
from sqlalchemy.engine import make_url
from sqlalchemy.schema import CreateIndex, CreateTable

from messenger_platform_api import conversation_models as cm, inbox_collaboration_models as ic, models as m
from messenger_platform_api.bootstrap import create_demo
from messenger_platform_api.db import make_engine
from messenger_platform_api.schema import metadata
from test_billing_payment_migration import ROOT, URL_NAMES, _load, _scope, _reject
from test_billing_refund_migration import _seed_paid_0020


def test_private_inbox_static_tables_and_sealed_retention_match_metadata():
    migration = _load(ROOT / "apps/api/migrations/versions/0022_inbox_collaboration.py", "inbox_collaboration_contract")
    def normalize(value):
        return " ".join(value.split())
    statements = {normalize(statement) for statement in migration.SCHEMA_SQL}
    dialect = postgresql.dialect()
    assert migration.revision == "0022" and migration.down_revision == "0021"
    assert len(ic.TENANT_TABLES) == 11
    assert tuple(table.name for table in ic.TENANT_TABLES) == migration.TENANT_TABLES
    for table in ic.TENANT_TABLES:
        compiled = str(CreateTable(table).compile(dialect=dialect))
        if table is ic.changes:
            #0022 retains the original captured CHECK;0024 corrects the JSON
            #object walk without rewriting applied history or frozen receipts.
            compiled = compiled.replace('$.** ? (@.type() == "object").keyvalue()', '$.**.keyvalue()')
        assert normalize(compiled) in statements
        assert table.name in metadata.tables
        for index in table.indexes:
            if index.name in {"uq_inbox_storage_note_receipt", "uq_inbox_storage_label_receipt", "uq_inbox_storage_reply_receipt"}:
                continue  # These three forward-only indexes belong to0028.
            assert normalize(str(CreateIndex(index).compile(dialect=dialect))) in statements
    for table in (ic.notes, ic.saved_replies):
        assert not any(fk.referred_table.name.endswith("revisions") for fk in table.foreign_key_constraints)
    assert "GENERATED ALWAYS AS" in str(CreateTable(ic.note_revisions).compile(dialect=dialect))
    assert m.messages.c.search_vector.computed.persisted
    assert ic.COLOR_ALLOWLIST == ("gray", "red", "orange", "yellow", "green", "blue", "purple")
    assert ic.RESOURCE_LIMITS == {"notes": 100000, "revisions": 500000, "mentions": 1000000,
        "markers": 200000, "changes": 1000000}
    for statement in migration.FUNCTION_SQL.values():
        assert "SET search_path = pg_catalog, public" in statement
        assert "SECURITY DEFINER" not in statement
        assert "USING ERRCODE='23514'" in statement
        assert "EXECUTE " not in statement
    assert "SECURITY DEFINER SET search_path = pg_catalog, public" in migration.PURGE_SQL
    assert "batch_limit>100" in migration.PURGE_SQL
    assert "SET CONSTRAINTS" not in migration.PURGE_SQL
    assert "body=NULL" in migration.PURGE_SQL and "retained_content_bytes-released" in migration.PURGE_SQL
    assert all("history_import" not in statement for statement in migration.BACKFILL_SQL)


def test_0023_uses_retained_immutable_confirmation_instead_of_mutable_current_status_alone():
    migration = _load(ROOT / "apps/api/migrations/versions/0023_inbox_attention_evidence.py", "inbox_attention_proof_contract")
    assert migration.revision == "0023" and migration.down_revision == "0022"
    proof = migration.FUNCTION_SQL["inbox_attention_guard"]
    assert "OLD.reply_confirmed_at IS NOT NULL" in proof
    assert "NEW.reply_confirmed_at IS DISTINCT FROM OLD.reply_confirmed_at" in proof
    evidence = migration.FUNCTION_SQL["inbox_attention_evidence_guard"]
    assert "reply_confirmed_at IS NOT NULL" in evidence and "event_log" not in evidence
    assert "public.event_log" in migration.PROOF_BACKFILL_SQL
    assert "reply_confirmed_at IS NOT NULL" in migration.BACKFILL_SQL
    assert m.messages.c.reply_confirmed_at.nullable


def test_0024_recursive_receipt_guard_filters_objects_before_keyvalue_method():
    migration = _load(ROOT / "apps/api/migrations/versions/0024_inbox_receipt_object_paths.py", "inbox_receipt_path_contract")
    assert migration.revision == "0024" and migration.down_revision == "0023"
    constraint = next(check for check in ic.changes.constraints if check.name == "ck_inbox_change_response")
    assert str(constraint.sqltext) == migration.CONSTRAINT_SQL
    assert '$.** ? (@.type() == "object").keyvalue()' in migration.CONSTRAINT_SQL


def test_0025_skips_only_unchanged_conversation_attention_and_retains_message_proof():
    migration = _load(ROOT / "apps/api/migrations/versions/0025_inbox_private_attention_guard.py", "inbox_private_attention_contract")
    assert migration.revision == "0025" and migration.down_revision == "0024"
    statement = migration.FUNCTION_SQL
    assert "IF TG_TABLE_NAME='conversations' AND TG_OP='UPDATE' THEN" in statement
    assert "OLD.last_inbound_live_sequence=NEW.last_inbound_live_sequence" in statement
    assert "OLD.last_answered_inbound_sequence=NEW.last_answered_inbound_sequence" in statement
    assert statement.index("RETURN NULL;") < statement.index("SELECT last_inbound_live_sequence")
    assert "reply_confirmed_at IS NOT NULL" in statement and "current_answered>answered" in statement
    assert "AND source='live'" in statement and "event_log" not in statement


ADDITIONS = {"messenger_accounts": ("next_inbox_sequence",), "memberships": ("access_generation",),
    "conversations": ("next_note_sequence", "labels_version", "last_inbound_live_sequence",
        "last_answered_inbound_sequence", "attention_version"),
    "messages": ("reply_covers_incoming_sequence", "reply_confirmed_at", "search_vector")}


async def _snapshot(connection, tables, *, after=False):
    result = {}
    for table in tables:
        expression = "to_jsonb(t)"
        if after:
            for column in ADDITIONS.get(table, ()):
                expression += "-'" + column + "'"
        result[table] = (await connection.execute(sa.text(
            f'SELECT {expression} FROM "{table}" t ORDER BY 1'))).scalars().all()
    return result


async def _seed_attention(connection, demo):
    tenant, account, key = (UUID(demo[name]) for name in ("tenant_id", "account_id", "api_key_id"))
    conversation, now = uuid4(), await connection.scalar(sa.select(sa.func.clock_timestamp()))
    await connection.execute(sa.text("""INSERT INTO conversations
        (id,tenant_id,account_id,destination_kind,destination_id,next_sequence,last_live_sequence,last_activity_at)
        VALUES (:id,:tenant,:account,'chat','synthetic-collaboration-preservation',10,9,:now)"""),
        {"id": conversation, "tenant": tenant, "account": account, "now": now})
    identifiers = {}
    rows = ((1, "inbound", "live", "received", "system"),
        (2, "outbound", "live", "provider_accepted", "integration"),
        (3, "inbound", "history_import", "received", "system"),
        (4, "outbound", "live", "outcome_unknown", "integration"),
        (5, "inbound", "live", "received", "system"),
        (6, "outbound", "live", "failed", "integration"),
        (7, "outbound", "live", "read", "integration"),
        (8, "inbound", "live", "received", "system"),
        (9, "outbound", "live", "provider_accepted", "external_device"),
        (10, "inbound", "history_import", "received", "system"))
    for sequence, direction, source, status, origin in rows:
        identifier = uuid4()
        identifiers[sequence] = identifier
        await connection.execute(sa.text("""INSERT INTO messages
            (id,tenant_id,account_id,api_key_id,conversation_id,conversation_sequence,operation_id,idempotency_key,
             request_hash,request_hash_version,idempotency_expires_at,destination_kind,destination_id,chat_id,
             text,status,direction,source,actor_origin,not_before,expires_at,created_at,updated_at,provider_message_id)
            VALUES (:id,:tenant,:account,:key,:conversation,:sequence,:operation,:idem,:hash,2,
             :idem_expiry,'chat','synthetic-collaboration-preservation','synthetic-collaboration-preservation',
             :body,:status,:direction,:source,:origin,:now,:expires,:now,:now,:provider)"""),
            {"id": identifier, "tenant": tenant, "account": account, "key": key, "conversation": conversation,
             "sequence": sequence, "operation": uuid4(), "idem": "collaboration-legacy-" + str(sequence),
             "hash": format(sequence, "064x"), "idem_expiry": now + timedelta(days=7),
             "body": "Synthetic migration Привет preserved " + str(sequence), "status": status,
             "direction": direction, "source": source, "origin": origin, "now": now,
             "expires": now + timedelta(days=1), "provider": "synthetic-old-provider-" + str(sequence)})
    return {"tenant": tenant, "account": account, "conversation": conversation, "messages": identifiers, "now": now}


async def _verify_role_contract(admin, sources, migration):
    immutable = {ic.note_revisions, ic.note_mentions, ic.saved_reply_revisions, ic.changes}
    async with admin.connect() as connection:
        names = [table.name for table in ic.TENANT_TABLES]
        assert await connection.scalar(sa.text("SELECT count(*) FROM pg_class WHERE relname=ANY(:names) "
            "AND relrowsecurity AND relforcerowsecurity"), {"names": names}) == 11
        roles = [source.username for source in sources[1:]] + [ic.MAINTENANCE_ROLE]
        for role in roles:
            assert not await connection.scalar(sa.text("SELECT has_schema_privilege(:role,'public','CREATE')"), {"role": role})
            for table in ic.TENANT_TABLES:
                grants = {"SELECT", "INSERT"} if table in immutable else {"SELECT", "INSERT", "UPDATE"}
                if table is ic.conversation_labels:
                    grants = {"SELECT", "INSERT", "DELETE"}
                if role != sources[1].username:
                    grants = set()
                for privilege in ("SELECT", "INSERT", "UPDATE", "DELETE", "TRUNCATE", "REFERENCES", "TRIGGER"):
                    assert await connection.scalar(sa.text("SELECT has_table_privilege(:role,:table,:privilege)"),
                        {"role": role, "table": table.name, "privilege": privilege}) is (privilege in grants)
            for name in migration.FUNCTION_SQL:
                assert not await connection.scalar(sa.text("SELECT has_function_privilege(:role,:function,'EXECUTE')"),
                    {"role": role, "function": "public." + name + "()"})
            assert await connection.scalar(sa.text("SELECT has_function_privilege(:role,"
                "'public.inbox_purge_expired(uuid,integer)','EXECUTE')"), {"role": role}) is (role == ic.MAINTENANCE_ROLE)
        row = (await connection.execute(sa.text("SELECT rolsuper,rolcreatedb,rolcreaterole,rolinherit,rolbypassrls "
            "FROM pg_roles WHERE rolname=:role"), {"role": ic.MAINTENANCE_ROLE})).one()
        assert not any(row)
        for name in (*migration.FUNCTION_SQL, "inbox_purge_expired"):
            signature = "(uuid,integer)" if name == "inbox_purge_expired" else "()"
            row = (await connection.execute(sa.text("SELECT p.prosecdef,p.proconfig,r.rolname,p.proacl "
                "FROM pg_proc p JOIN pg_roles r ON r.oid=p.proowner WHERE p.oid=to_regprocedure(:name)"),
                {"name": "public." + name + signature})).one()
            assert row[0] is (name == "inbox_purge_expired")
            assert row[1] == ["search_path=pg_catalog, public"]
            assert row[2] == sources[0].username
            assert not any(entry.startswith("=") for entry in row[3])


def _revision(case, note, actor, *, version=1, action="create", body="Synthetic private заметка", expires=None):
    content = body.encode("utf-8") if body is not None else b""
    import hashlib
    return {"id": uuid4(), "tenant_id": case["tenant"], "account_id": case["account"],
        "conversation_id": case["conversation"], "note_id": note, "version": version, "action": action,
        "body": body, "actor_user_id": actor["user_id"], "actor_membership_id": actor["id"],
        "actor_session_id": uuid4(), "original_content_bytes": len(content), "content_hash": hashlib.sha256(content).hexdigest(),
        "occurred_at": case["now"] - timedelta(days=31) if expires else case["now"],
        "body_expires_at": expires or case["now"] + timedelta(days=30)}


async def _verify_schema_guards(admin, runtime, cases):
    case = cases[0]
    async with admin.begin() as connection:
        actor = (await connection.execute(sa.select(m.memberships).where(
            m.memberships.c.tenant_id == case["tenant"]))).mappings().one()
        await connection.execute(m.memberships.update().where(m.memberships.c.id == actor["id"]).values(all_accounts=True))
        foreign = (await connection.execute(sa.select(m.memberships).where(
            m.memberships.c.tenant_id == cases[1]["tenant"]))).mappings().one()
    note, mention = uuid4(), uuid4()
    values = {"id": note, "tenant_id": case["tenant"], "account_id": case["account"],
        "conversation_id": case["conversation"], "note_sequence": 1,
        "author_user_id": actor["user_id"], "author_membership_id": actor["id"]}
    revision = _revision(case, note, actor)
    async with _scope(runtime, tenant=case["tenant"]) as session:
        await session.execute(ic.notes.insert().values(**values))
        await session.execute(ic.note_revisions.insert().values(**revision))
        await session.execute(ic.note_mentions.insert().values(id=mention, tenant_id=case["tenant"], account_id=case["account"],
            conversation_id=case["conversation"], note_id=note, version=1,
            target_membership_id=actor["id"], target_user_id=actor["user_id"]))
        await session.execute(ic.mention_receipts.insert().values(id=uuid4(), tenant_id=case["tenant"], account_id=case["account"],
            mention_id=mention, target_membership_id=actor["id"], target_user_id=actor["user_id"]))
        await session.execute(ic.resource_usage.insert().values(tenant_id=case["tenant"], notes=1, revisions=1, mentions=1,
            markers=1, retained_content_bytes=revision["original_content_bytes"]))
    await _reject(runtime, ic.notes.insert().values(**{**values, "id": uuid4(), "note_sequence": 2}),
        tenant=case["tenant"], state="23514")  # Commit requires a current revision.
    for statement in (ic.note_revisions.update().where(ic.note_revisions.c.id == revision["id"]).values(body="changed"),
                      ic.note_revisions.delete().where(ic.note_revisions.c.id == revision["id"]),
                      ic.note_mentions.delete().where(ic.note_mentions.c.id == mention)):
        await _reject(runtime, statement, tenant=case["tenant"], state="42501")
    await _reject(admin, ic.note_revisions.update().where(ic.note_revisions.c.id == revision["id"]).values(body="changed"),
        state="23514")
    await _reject(admin, ic.note_mentions.delete().where(ic.note_mentions.c.id == mention), state="23514")
    await _reject(runtime, ic.resource_usage.update().where(ic.resource_usage.c.tenant_id == case["tenant"])
        .values(retained_content_bytes=0), tenant=case["tenant"], state="23514")
    await _reject(runtime, ic.resource_usage.update().where(ic.resource_usage.c.tenant_id == case["tenant"])
        .values(notes=100001), tenant=case["tenant"], state="23514")
    await _reject(runtime, ic.note_mentions.insert().values(id=uuid4(), tenant_id=case["tenant"], account_id=case["account"],
        conversation_id=case["conversation"], note_id=note, version=1,
        target_membership_id=foreign["id"], target_user_id=foreign["user_id"]), tenant=case["tenant"], state="23514")
    await _reject(runtime, ic.note_mentions.insert().values(id=uuid4(), tenant_id=case["tenant"], account_id=case["account"],
        conversation_id=case["conversation"], note_id=note, version=99,
        target_membership_id=actor["id"], target_user_id=actor["user_id"]), tenant=case["tenant"], state="23514")
    await _reject(runtime, m.messages.update().where(m.messages.c.id == case["messages"][2])
        .values(reply_covers_incoming_sequence=0), tenant=case["tenant"], state="23514")
    await _reject(runtime, cm.conversations.update().where(cm.conversations.c.id == case["conversation"])
        .values(last_answered_inbound_sequence=0), tenant=case["tenant"], state="23514")
    # A larger number passes the monotonic/basic bounds and still fails the
    # deferred proof check: live incoming8 has no confirmed reply coverage.
    await _reject(runtime, cm.conversations.update().where(cm.conversations.c.id == case["conversation"])
        .values(last_answered_inbound_sequence=8), tenant=case["tenant"], state="23514")
    async with _scope(runtime, tenant=case["tenant"]) as session:
        await session.execute(cm.conversations.update().where(cm.conversations.c.id == case["conversation"])
            .values(next_note_sequence=cm.conversations.c.next_note_sequence+1,
                labels_version=cm.conversations.c.labels_version+1))
        unchanged = (await session.execute(sa.select(cm.conversations).where(
            cm.conversations.c.id == case["conversation"]))).mappings().one()
        assert unchanged["last_inbound_live_sequence"] == 8
        assert unchanged["last_answered_inbound_sequence"] == 5
    marker = uuid4()
    async with _scope(runtime, tenant=case["tenant"]) as session:
        await session.execute(ic.read_markers.insert().values(id=marker, tenant_id=case["tenant"], account_id=case["account"],
            conversation_id=case["conversation"], membership_id=actor["id"], user_id=actor["user_id"], seen_inbound_sequence=5))
        await session.execute(ic.resource_usage.update().where(ic.resource_usage.c.tenant_id == case["tenant"])
            .values(markers=2))
    await _reject(runtime, ic.read_markers.update().where(ic.read_markers.c.id == marker).values(seen_inbound_sequence=1),
        tenant=case["tenant"], state="23514")
    await _reject(runtime, ic.read_markers.update().where(ic.read_markers.c.id == marker).values(seen_inbound_sequence=10),
        tenant=case["tenant"], state="23514")
    await _reject(runtime, ic.read_markers.update().where(ic.read_markers.c.id == marker).values(seen_inbound_sequence=7),
        tenant=case["tenant"], state="23514")
    async with _scope(runtime, tenant=case["tenant"]) as session:
        await session.execute(ic.notes.update().where(ic.notes.c.id == note).values(version=2))
        await session.execute(ic.note_revisions.insert().values(**_revision(case, note, actor, version=2, action="edit")))
    await _reject(runtime, ic.notes.update().where(ic.notes.c.id == note).values(version=3), tenant=case["tenant"], state="23514")
    return actor


async def _verify_maintenance_retention(admin, runtime, case, actor):
    note = uuid4()
    revision = _revision(case, note, actor, expires=case["now"] - timedelta(days=1))
    async with _scope(runtime, tenant=case["tenant"]) as session:
        await session.execute(ic.notes.insert().values(id=note, tenant_id=case["tenant"], account_id=case["account"],
            conversation_id=case["conversation"], note_sequence=3,
            author_user_id=actor["user_id"], author_membership_id=actor["id"]))
        await session.execute(ic.note_revisions.insert().values(**revision))
        await session.execute(ic.resource_usage.update().where(ic.resource_usage.c.tenant_id == case["tenant"])
            .values(notes=ic.resource_usage.c.notes+1, revisions=ic.resource_usage.c.revisions+1,
                retained_content_bytes=ic.resource_usage.c.retained_content_bytes+revision["original_content_bytes"]))
    await _reject(runtime, "SELECT * FROM public.inbox_purge_expired(:tenant,100)", {"tenant": case["tenant"]},
        tenant=case["tenant"], state="42501")
    async with admin.begin() as connection:
        before = (await connection.execute(sa.select(ic.resource_usage).where(
            ic.resource_usage.c.tenant_id == case["tenant"]))).mappings().one()
        await connection.execute(sa.text('SET LOCAL ROLE "messenger_inbox_maintenance"'))
        result = (await connection.execute(sa.text("SELECT * FROM public.inbox_purge_expired(:tenant,1)"),
            {"tenant": case["tenant"]})).one()
        assert result == (1, revision["original_content_bytes"])
        await connection.execute(sa.text("RESET ROLE"))
        after = (await connection.execute(sa.select(ic.resource_usage).where(
            ic.resource_usage.c.tenant_id == case["tenant"]))).mappings().one()
        assert after["retained_content_bytes"] == before["retained_content_bytes"] - revision["original_content_bytes"]
        assert {key: after[key] for key in before if key not in {"retained_content_bytes", "updated_at"}} == {
            key: before[key] for key in before if key not in {"retained_content_bytes", "updated_at"}}
        retained = (await connection.execute(sa.select(ic.note_revisions).where(
            ic.note_revisions.c.id == revision["id"]))).mappings().one()
        assert retained["body"] is None and retained["body_purged_at"] is not None
        assert retained["content_hash"] == revision["content_hash"]
        assert retained["original_content_bytes"] == revision["original_content_bytes"]
        assert retained["search_vector"] == ""
    await _reject(admin, "SELECT * FROM public.inbox_purge_expired(:tenant,101)", {"tenant": case["tenant"]}, state="23514")
    await _reject(admin, "SELECT * FROM public.inbox_purge_expired(:tenant,0)", {"tenant": case["tenant"]}, state="23514")
    async with admin.begin() as connection:
        assert (await connection.execute(sa.text("SELECT * FROM public.inbox_purge_expired(:tenant,100)"),
            {"tenant": case["tenant"]})).one() == (0, 0)


async def test_actual_0022_preserves_0021_financial_evidence_and_private_guards():
    values = [os.getenv(name) for name in URL_NAMES]
    if not all(values):
        pytest.skip("Five dedicated local PostgreSQL roles required for Inbox migration rehearsal")
    sources = [make_url(value) for value in values]
    for source in sources:
        if source.drivername != "postgresql+asyncpg" or source.host != "127.0.0.1" or source.port != 55432 or source.database != "messenger_platform_test":
            pytest.fail("Inbox migration refuses another database or remote host")
    name, marker = "mp_collaboration_" + uuid4().hex, uuid4().hex
    control = await asyncpg.connect(host=sources[0].host, port=sources[0].port, user=sources[0].username,
        password=sources[0].password, database="postgres")
    targets = [source.set(database=name).render_as_string(hide_password=False) for source in sources]
    config = Config()
    config.set_main_option("script_location", str(ROOT / "apps/api/migrations"))
    config.set_main_option("sqlalchemy.url", targets[0].replace("%", "%%"))
    migration = _load(ROOT / "apps/api/migrations/versions/0022_inbox_collaboration.py", "inbox_actual_migration")
    created, engines = False, []
    try:
        await control.execute(f'CREATE DATABASE "{name}"')
        created = True
        await control.execute(f'COMMENT ON DATABASE "{name}" IS \'{marker}\'')
        await asyncio.to_thread(command.upgrade, config, "0018")
        admin = make_engine(targets[0], pool_size=2, max_overflow=0)
        engines.append(admin)
        demos = [await create_demo(admin, name="Synthetic Inbox migration " + suffix, send_limit=777) for suffix in ("A", "B")]
        async with admin.begin() as connection:
            cases = [await _seed_attention(connection, demo) for demo in demos]
        await admin.dispose()
        await asyncio.to_thread(command.upgrade, config, "0020")
        role_engines = [make_engine(target, pool_size=2, max_overflow=0) for target in targets[1:]]
        engines.extend(role_engines)
        runtime, identity, fake, ingress = role_engines
        await _seed_paid_0020(admin, runtime, fake, ingress, demos)
        await asyncio.to_thread(command.upgrade, config, "0021")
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
        await asyncio.to_thread(command.upgrade, config, "0025")
        async with admin.connect() as connection:
            assert await connection.scalar(sa.text("SELECT version_num FROM alembic_version")) == "0025"
            assert await _snapshot(connection, tables, after=True) == preserved
            current_functions = dict((await connection.execute(sa.text("SELECT proname,pg_get_functiondef(oid) FROM pg_proc "
                "WHERE pronamespace='public'::regnamespace ORDER BY proname"))).all())
            current_triggers = dict((await connection.execute(sa.text("SELECT tgrelid::regclass::text||':'||tgname,"
                "pg_get_triggerdef(oid) FROM pg_trigger WHERE NOT tgisinternal ORDER BY tgrelid,tgname"))).all())
            assert {name: current_functions[name] for name in functions} == functions
            assert {name: current_triggers[name] for name in triggers} == triggers
            for case in cases:
                conversation = (await connection.execute(sa.select(cm.conversations).where(
                    cm.conversations.c.id == case["conversation"]))).mappings().one()
                assert conversation["last_inbound_live_sequence"] == 8
                assert conversation["last_answered_inbound_sequence"] == 5
                assert conversation["next_note_sequence"] == 0 and conversation["attention_version"] == 1
                coverage = dict((await connection.execute(sa.select(m.messages.c.conversation_sequence,
                    m.messages.c.reply_covers_incoming_sequence).where(m.messages.c.conversation_id == case["conversation"]))).all())
                assert coverage == {1: None, 2: 1, 3: None, 4: 1, 5: None, 6: 5, 7: 5, 8: None, 9: None, 10: None}
            for table in ic.TENANT_TABLES:
                assert not await connection.scalar(sa.select(sa.func.count()).select_from(table))
        await _verify_role_contract(admin, sources, migration)
        async with admin.connect() as connection:
            guard = await connection.scalar(sa.text("SELECT pg_get_functiondef("
                "'public.inbox_attention_evidence_guard()'::regprocedure)"))
            assert "IF TG_TABLE_NAME='conversations' AND TG_OP='UPDATE' THEN" in guard
            assert "OLD.last_inbound_live_sequence=NEW.last_inbound_live_sequence" in guard
            assert "OLD.last_answered_inbound_sequence=NEW.last_answered_inbound_sequence" in guard
            assert "reply_confirmed_at IS NOT NULL" in guard
        actor = await _verify_schema_guards(admin, runtime, cases)
        await _verify_maintenance_retention(admin, runtime, cases[0], actor)
        async with _scope(runtime) as session:
            for table in ic.TENANT_TABLES:
                assert not await session.scalar(sa.select(sa.func.count()).select_from(table))
        for case in (*cases, cases[0]):
            async with _scope(runtime, tenant=case["tenant"]) as session:
                for table in ic.TENANT_TABLES:
                    tenants = (await session.execute(sa.select(table.c.tenant_id).distinct())).scalars().all()
                    assert not tenants or tenants == [case["tenant"]]
        for engine in (identity, fake, ingress):
            for table in ic.TENANT_TABLES:
                await _reject(engine, sa.select(table), state="42501")
    finally:
        for engine in engines:
            await engine.dispose()
        if created:
            saved = await control.fetchval("SELECT shobj_description(oid,'pg_database') FROM pg_database WHERE datname=$1", name)
            if saved != marker:
                raise RuntimeError("Owned Inbox target marker changed; refusing cleanup")
            await control.execute("SELECT pg_terminate_backend(pid) FROM pg_stat_activity WHERE datname=$1 AND pid<>pg_backend_pid()", name)
            await control.execute(f'DROP DATABASE "{name}"')
        await control.close()
