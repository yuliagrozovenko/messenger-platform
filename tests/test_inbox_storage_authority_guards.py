"""Adversarial0028 receipt/ACL regressions; all execution is root-owned."""
import asyncio
from contextlib import asynccontextmanager
from datetime import timedelta
import hashlib
import json
import os
import re
from uuid import UUID, uuid4

from alembic import command
from alembic.config import Config
import asyncpg
import pytest
import sqlalchemy as sa
from sqlalchemy.engine import make_url
from sqlalchemy.exc import DBAPIError

from messenger_platform_api import inbox_collaboration_models as ic, inbox_storage_models as storage, models as m
from messenger_platform_api.bootstrap import create_demo
from messenger_platform_api.db import make_engine, tenant_session
from messenger_platform_api.inbox_storage_runtime import assert_inbox_storage_runtime_role
from test_billing_payment_migration import ROOT, URL_NAMES, _load, _reject, _scope
from test_identity import identity_case as _identity_fixture
from test_inbox_catalog import label_create
from test_inbox_control import control_case as _control_fixture
from test_inbox_storage_authority_api import assert_exact_shadow, lower_cap, storage_snapshot
from test_inbox_storage_authority_migration import (
    _canonical, _legacy_seed, _protections, _seed_attention, _snapshot, _tables,
)
from test_postgres import db_case as _database_fixture

db_case = _database_fixture
identity_case = _identity_fixture
control_case = _control_fixture


def _migration():
    return _load(ROOT / "apps/api/migrations/versions/0028_inbox_storage_authority.py", "storage_adversarial_contract")


def _primary(error):
    return getattr(getattr(error.orig, "__cause__", None), "message", None)


def _quoted_role(role):
    if not re.fullmatch(r"[a-z_][a-z0-9_]*", role):
        pytest.fail("Storage guard refuses an unsafe role identifier")
    return '"'+role+'"'


def _label_receipt(case, actor, label_id, *, sequence, now, action="label_archive", version=2,
        response=None, resource_metadata=None, identifier=None, key=None):
    identifier, key = identifier or uuid4(), key or "synthetic-guard-"+uuid4().hex
    response = response if response is not None else {
        "label": {"id": str(label_id), "account_id": str(case["account"]), "version": version}}
    metadata = resource_metadata or {}
    digest = hashlib.sha256(key.encode("ascii")).hexdigest()
    envelope = {"change_id": str(identifier), "tenant_id": str(case["tenant"]), "account_id": str(case["account"]),
        "sequence": sequence, "command_scope": "label", "idempotency_key": key, "request_hash": digest,
        "action": action, "object_version": version, "actor_user_id": str(actor["user_id"]),
        "actor_membership_id": str(actor["id"]), "actor_session_id": str(actor["session"]),
        "conversation_id": None, "note_id": None, "label_id": str(label_id), "saved_reply_id": None,
        "response_snapshot": response, "resource_metadata": metadata}
    encoded = _canonical(envelope)
    values = {"id": identifier, "tenant_id": case["tenant"], "account_id": case["account"], "sequence": sequence,
        "command_scope": "label", "idempotency_key": key, "request_hash": digest, "action": action,
        "object_version": version, "actor_user_id": actor["user_id"], "actor_membership_id": actor["id"],
        "actor_session_id": actor["session"], "label_id": label_id, "response_snapshot": response,
        "resource_metadata": metadata, "retained_metadata_bytes": len(encoded), "occurred_at": now,
        "idempotency_expires_at": now+timedelta(days=7), "synthetic": True}
    return values


async def _insert_receipt(session, values, *, stored_response=None):
    sequence = (await session.execute(m.accounts.update().where(m.accounts.c.tenant_id == values["tenant_id"],
        m.accounts.c.id == values["account_id"], m.accounts.c.next_inbox_sequence == values["sequence"]-1)
        .values(next_inbox_sequence=values["sequence"]).returning(m.accounts.c.next_inbox_sequence))).scalar_one()
    assert sequence == values["sequence"]
    await session.execute(ic.changes.insert().values(**{**values,
        **({"response_snapshot": stored_response} if stored_response is not None else {})}))


async def _pay_receipt(session, values):
    return (await session.execute(sa.text("SELECT * FROM public.inbox_storage_charge("
        ":tenant,:bytes,0,0,0,0,0,0,1,:receipt)"), {"tenant": values["tenant_id"],
        "bytes": values["retained_metadata_bytes"], "receipt": values["id"]})).mappings().one()


async def _control_actor(case):
    session_id = UUID((await case.owner.get("/v1/auth/me")).json()["session_id"])
    async with tenant_session(case.base.engine, case.tenant) as session:
        actor = dict((await session.execute(sa.select(m.memberships).where(
            m.memberships.c.id == case.owner_membership))).mappings().one())
    actor["session"] = session_id
    return actor


async def test_under_cap_terminal_source_still_requires_its_exact_paid_receipt(control_case):
    case = control_case
    created = await label_create(case, key="mandatory-terminal-receipt")
    assert created.status_code == 201
    label_id = UUID(created.json()["label"]["id"])
    before = await storage_snapshot(case)
    with pytest.raises(DBAPIError) as error:
        async with tenant_session(case.base.engine, case.tenant) as session:
            await session.execute(sa.select(m.accounts.c.id).where(m.accounts.c.id == case.account_id).with_for_update())
            await session.execute(sa.select(ic.labels.c.id).where(ic.labels.c.id == label_id).with_for_update())
            await session.execute(sa.text("SELECT * FROM public.inbox_storage_prepare(:tenant)"), {"tenant": case.tenant})
            await session.execute(ic.labels.update().where(ic.labels.c.id == label_id).values(version=2,
                archived_at=sa.func.clock_timestamp(), updated_at=sa.func.clock_timestamp()))
            await session.execute(sa.text("SET CONSTRAINTS ALL IMMEDIATE"))
    assert error.value.orig.sqlstate == "23514"
    assert await storage_snapshot(case) == before


@asynccontextmanager
async def _prepared_label(engine, case, actor, label_id=None):
    async with _scope(engine, tenant=case["tenant"]) as session:
        await session.execute(sa.select(m.accounts).where(m.accounts.c.id == case["account"])
            .with_for_update(key_share=True))
        if label_id is not None:
            await session.execute(sa.select(ic.labels).where(ic.labels.c.id == label_id)
                .with_for_update(key_share=True))
        await session.execute(sa.select(m.memberships).where(m.memberships.c.id == actor["id"])
            .with_for_update(read=True))
        await session.execute(sa.text("SELECT * FROM public.inbox_storage_prepare(:tenant)"), {"tenant": case["tenant"]})
        yield session


async def _archive_source(session, label_id, now, **changes):
    await session.execute(ic.labels.update().where(ic.labels.c.id == label_id)
        .values(version=2, archived_at=now, updated_at=now, **changes))


@pytest.mark.parametrize("field", ["name", "name_key", "color"])
async def test_first_archive_cannot_smuggle_catalog_edit(control_case, field):
    case = control_case
    created = await label_create(case, key="archive-edit-seed")
    assert created.status_code == 201
    label_id, actor = UUID(created.json()["label"]["id"]), await _control_actor(case)
    await lower_cap(case, 0)
    before = await storage_snapshot(case)
    scope = {"tenant": case.tenant, "account": case.account_id}
    with pytest.raises(DBAPIError) as error:
        async with _prepared_label(case.base.engine, scope, actor, label_id) as session:
            now = await session.scalar(sa.select(sa.func.clock_timestamp()))
            await _archive_source(session, label_id, now, **{field: "purple" if field == "color" else "Synthetic rename"})
    assert error.value.orig.sqlstate == "23514" and _primary(error.value) == "inbox_storage_cleanup_invalid"
    assert await storage_snapshot(case) == before


async def test_compressed_response_cannot_exceed_canonical_cleanup_budget(control_case):
    case = control_case
    created = await label_create(case, key="compressed-cleanup-seed")
    assert created.status_code == 201
    label_id, actor = UUID(created.json()["label"]["id"]), await _control_actor(case)
    await lower_cap(case, 0)
    before = await storage_snapshot(case)
    scope = {"tenant": case.tenant, "account": case.account_id}
    with pytest.raises(DBAPIError) as error:
        async with _prepared_label(case.base.engine, scope, actor, label_id) as session:
            now = await session.scalar(sa.select(sa.func.clock_timestamp()))
            await _archive_source(session, label_id, now)
            sequence = await session.scalar(sa.select(m.accounts.c.next_inbox_sequence).where(m.accounts.c.id == case.account_id))
            response = {"label": {"id": str(label_id), "account_id": str(case.account_id), "version": 2},
                "padding": "x"*18000}
            values = _label_receipt(scope, actor, label_id, sequence=sequence+1, now=now, response=response)
            assert 16384 < values["retained_metadata_bytes"] < 32768
            table_name = "storage_compressed_"+uuid4().hex
            await session.execute(sa.text(f'CREATE TEMP TABLE "{table_name}"(payload jsonb) ON COMMIT DROP'))
            await session.execute(sa.text(f'INSERT INTO pg_temp."{table_name}" VALUES(CAST(:payload AS jsonb))'),
                {"payload": json.dumps(response)})
            physical, logical = (await session.execute(sa.text(f'SELECT pg_column_size(payload),octet_length(payload::text) '
                f'FROM pg_temp."{table_name}"'))).one()
            assert physical < 16384 < logical
            stored = sa.literal_column(f'(SELECT payload FROM pg_temp."{table_name}")')
            await _insert_receipt(session, values, stored_response=stored)
            await _pay_receipt(session, values)
    assert error.value.orig.sqlstate == "23514" and _primary(error.value) == "inbox_storage_cleanup_invalid"
    assert await storage_snapshot(case) == before


async def test_same_top_level_birth_and_paid_create_cannot_exempt_archive_growth(control_case):
    case, label_id = control_case, uuid4()
    actor, scope = await _control_actor(case), {"tenant": case.tenant, "account": case.account_id}
    async with tenant_session(case.base.engine, case.tenant) as session:
        now = await session.scalar(sa.select(sa.func.clock_timestamp()))
        sequence = await session.scalar(sa.select(m.accounts.c.next_inbox_sequence).where(m.accounts.c.id == case.account_id))
        retained = await session.scalar(sa.select(ic.resource_usage.c.retained_content_bytes)) or 0
    created = _label_receipt(scope, actor, label_id, sequence=sequence+1, now=now, action="label_create", version=1,
        resource_metadata={"label_name": "Synthetic same transaction", "color": "blue"})
    await lower_cap(case, retained+created["retained_metadata_bytes"])
    before = await storage_snapshot(case)
    with pytest.raises(DBAPIError) as error:
        async with _prepared_label(case.base.engine, scope, actor) as session:
            await session.execute(sa.text("SELECT * FROM public.inbox_storage_charge(:tenant,0,0,0,0,0,1)"), {"tenant": case.tenant})
            await session.execute(ic.labels.insert().values(id=label_id, tenant_id=case.tenant, account_id=case.account_id,
                name="Synthetic same transaction", name_key="synthetic same transaction", color="blue",
                creator_user_id=actor["user_id"], creator_membership_id=actor["id"], synthetic=True))
            await _insert_receipt(session, created)
            paid = await _pay_receipt(session, created)
            assert paid["retained_content_bytes"] == retained+created["retained_metadata_bytes"]
            await _archive_source(session, label_id, await session.scalar(sa.select(sa.func.clock_timestamp())))
            archived = _label_receipt(scope, actor, label_id, sequence=sequence+2, now=now)
            await _insert_receipt(session, archived)
            await _pay_receipt(session, archived)
    assert error.value.orig.sqlstate == "23514" and _primary(error.value) == "inbox_storage_limit"
    assert await storage_snapshot(case) == before


async def test_savepoint_keeps_legitimate_source_and_receipt_on_server_top_level_xid(control_case):
    case, label_id = control_case, uuid4()
    actor, scope = await _control_actor(case), {"tenant": case.tenant, "account": case.account_id}
    async with _prepared_label(case.base.engine, scope, actor) as session:
        top_xid = await session.scalar(sa.text("SELECT pg_current_xact_id()::text"))
        async with session.begin_nested():
            assert await session.scalar(sa.text("SELECT pg_current_xact_id()::text")) == top_xid
            await session.execute(sa.text("SELECT * FROM public.inbox_storage_charge(:tenant,0,0,0,0,0,1)"), {"tenant": case.tenant})
            await session.execute(ic.labels.insert().values(id=label_id, tenant_id=case.tenant, account_id=case.account_id,
                name="Synthetic savepoint", name_key="synthetic savepoint", color="blue",
                creator_user_id=actor["user_id"], creator_membership_id=actor["id"], synthetic=True))
            now = await session.scalar(sa.select(sa.func.clock_timestamp()))
            sequence = await session.scalar(sa.select(m.accounts.c.next_inbox_sequence).where(m.accounts.c.id == case.account_id))
            values = _label_receipt(scope, actor, label_id, sequence=sequence+1, now=now, action="label_create", version=1,
                resource_metadata={"label_name": "Synthetic savepoint", "color": "blue"})
            await _insert_receipt(session, values)
            await _pay_receipt(session, values)
        await session.execute(sa.text("SET CONSTRAINTS ALL IMMEDIATE"))
    after = await storage_snapshot(case)
    assert_exact_shadow(after)
    proof, = [row for row in after[storage.receipt_charges.name] if row["receipt_id"] == values["id"]]
    birth, = [row for row in after[storage.births.name] if row["object_id"] == label_id]
    assert str(proof["inserted_xid"]) == str(birth["born_xid"]) == top_xid
    assert proof["charged"] and proof["canonical_bytes"] == values["retained_metadata_bytes"]


@pytest.fixture
async def storage_legacy_scratch():
    async with legacy_storage_database() as scratch:
        yield scratch


@asynccontextmanager
async def legacy_storage_database():
    """Reuse the preservation seeds, in a separately marked0027 database."""
    values = [os.getenv(name) for name in URL_NAMES]
    if not all(values):
        pytest.skip("Dedicated local PostgreSQL roles required for storage ACL rehearsal")
    sources = [make_url(value) for value in values]
    for source in sources:
        if (source.drivername != "postgresql+asyncpg" or source.host != "127.0.0.1" or source.port != 55432
                or source.database != "messenger_platform_test" or source.query
                or not source.username or not re.fullmatch(r"[a-z_][a-z0-9_]*", source.username)):
            pytest.fail("Storage ACL rehearsal refuses another database or remote host")
    name, marker = "mp_storage_guard_"+uuid4().hex, uuid4().hex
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
        admin, runtime = (make_engine(url, pool_size=2, max_overflow=0) for url in targets[:2])
        engines += [admin, runtime]
        demos = [await create_demo(admin, name="Synthetic storage guard "+suffix) for suffix in ("A", "B")]
        async with admin.begin() as connection:
            cases = [await _seed_attention(connection, demo) for demo in demos]
        await admin.dispose()
        await asyncio.to_thread(command.upgrade, config, "0027")
        async with admin.begin() as connection:
            await connection.execute(m.memberships.update().where(m.memberships.c.tenant_id.in_(
                [case["tenant"] for case in cases])).values(all_accounts=True))
        fixtures = [await _legacy_seed(runtime, case) for case in cases]
        yield {"admin": admin, "runtime": runtime, "cases": cases, "fixtures": fixtures,
            "config": config, "sources": sources}
    finally:
        disposed = await asyncio.gather(*(engine.dispose() for engine in engines), return_exceptions=True)
        try:
            if created:
                saved = await control.fetchval("SELECT shobj_description(oid,'pg_database') FROM pg_database WHERE datname=$1", name)
                if saved != marker:
                    raise RuntimeError("Owned storage guard marker changed; refusing cleanup")
                await control.execute("SELECT pg_terminate_backend(pid) FROM pg_stat_activity "
                    "WHERE datname=$1 AND pid<>pg_backend_pid()", name)
                await control.execute(f'DROP DATABASE "{name}"')
        finally:
            await control.close()
        if any(isinstance(result, BaseException) for result in disposed):
            raise RuntimeError("Owned storage guard engine cleanup failed") from None


async def test_role_preflight_rejects_rogue_column_and_default_acls_in_rollback_only_scratch(storage_legacy_scratch):
    scratch, migration = storage_legacy_scratch, _migration()
    async with scratch["runtime"].connect() as connection:
        with pytest.raises(RuntimeError, match="migration0028 is required"):
            await assert_inbox_storage_runtime_role(connection)
    statements = (
        'GRANT SELECT(id) ON public.messenger_accounts TO "messenger_media_storage_owner"',
        'ALTER DEFAULT PRIVILEGES IN SCHEMA public GRANT SELECT ON TABLES TO "messenger_media_storage_owner"',
        'ALTER DEFAULT PRIVILEGES FOR ROLE "messenger_media_storage_owner" IN SCHEMA public '
            'GRANT SELECT ON TABLES TO '+_quoted_role(scratch["sources"][1].username),
    )
    async with scratch["admin"].connect() as connection:
        transaction = await connection.begin()
        try:
            tables = await _tables(connection)
            before, protections = await _snapshot(connection, tables), await _protections(connection, tables)
            acl_before = list((await connection.execute(sa.text("SELECT defaclrole,defaclnamespace,defaclobjtype,"
                "defaclacl::text FROM pg_default_acl ORDER BY defaclrole,defaclnamespace,defaclobjtype"))).all())
            await connection.execute(sa.text(migration.ROLE_SQL))  # Establish a clean-role positive control first.
            for statement in statements:
                savepoint = await connection.begin_nested()
                try:
                    await connection.execute(sa.text(statement))
                    with pytest.raises(DBAPIError) as error:
                        await connection.execute(sa.text(migration.ROLE_SQL))
                    assert error.value.orig.sqlstate == "42501"
                    assert _primary(error.value) == "Unsafe isolated storage owner role"
                finally:
                    await savepoint.rollback()
                await connection.execute(sa.text(migration.ROLE_SQL))
        finally:
            await transaction.rollback()
        assert await _snapshot(connection, tables) == before
        assert await _protections(connection, tables) == protections
        assert list((await connection.execute(sa.text("SELECT defaclrole,defaclnamespace,defaclobjtype,"
            "defaclacl::text FROM pg_default_acl ORDER BY defaclrole,defaclnamespace,defaclobjtype"))).all()) == acl_before


async def test_creator_default_function_execute_is_sealed_to_exact_two_runtime_rpcs(storage_legacy_scratch):
    scratch, migration = storage_legacy_scratch, _migration()
    admin, runtime, runtime_role = scratch["admin"], scratch["runtime"], scratch["sources"][1].username
    async with admin.begin() as connection:
        await connection.execute(sa.text("ALTER DEFAULT PRIVILEGES IN SCHEMA public GRANT EXECUTE ON FUNCTIONS TO "
            +_quoted_role(runtime_role)))
        tables = await _tables(connection)
        before = await _snapshot(connection, tables)
    await admin.dispose()
    await runtime.dispose()
    await asyncio.to_thread(command.upgrade, scratch["config"], "0028")
    async with admin.connect() as connection:
        assert await _snapshot(connection, tables) == before
        for signature in migration.FUNCTION_SIGNATURES:
            allowed = await connection.scalar(sa.text("SELECT has_function_privilege(:role,:signature,'EXECUTE')"),
                {"role": runtime_role, "signature": signature})
            assert allowed is (signature in migration.RUNTIME_SIGNATURES)
            assert not await connection.scalar(sa.text("SELECT EXISTS(SELECT 1 FROM pg_proc p,"
                "LATERAL aclexplode(coalesce(p.proacl,acldefault('f',p.proowner))) a "
                "WHERE p.oid=to_regprocedure(:signature) AND a.grantee=0 AND a.privilege_type='EXECUTE')"),
                {"signature": signature})


@pytest.mark.parametrize("kind", ["FUNCTIONS", "TABLES"], ids=["function-default", "table-default"])
async def test_unexpected_creator_default_grantee_fails_migration_atomically(storage_legacy_scratch, kind):
    scratch = storage_legacy_scratch
    admin, runtime, unrelated_role = scratch["admin"], scratch["runtime"], scratch["sources"][2].username
    async with admin.begin() as connection:
        privilege = "EXECUTE" if kind == "FUNCTIONS" else "SELECT"
        await connection.execute(sa.text(f"ALTER DEFAULT PRIVILEGES IN SCHEMA public GRANT {privilege} ON {kind} TO "
            +_quoted_role(unrelated_role)))
        tables = await _tables(connection)
        before = await _snapshot(connection, tables)
        protections = await _protections(connection, tables)
    await admin.dispose()
    await runtime.dispose()
    with pytest.raises(DBAPIError) as error:
        await asyncio.to_thread(command.upgrade, scratch["config"], "0028")
    assert error.value.orig.sqlstate == "42501"
    async with admin.connect() as connection:
        assert await connection.scalar(sa.text("SELECT version_num FROM alembic_version")) == "0027"
        assert await _tables(connection) == tables
        assert await _snapshot(connection, tables) == before
        assert await _protections(connection, tables) == protections


@pytest.mark.parametrize("temporary_grant", [False, True], ids=["execute-sealed", "exact-public-relid"])
async def test_runtime_temp_basename_cannot_masquerade_as_authenticated_physical_purge(control_case, temporary_grant):
    case = control_case
    assert (await label_create(case, key="temp-trigger-seed")).status_code == 201
    before = await storage_snapshot(case)
    async with case.base.admin.connect() as connection:
        transaction = await connection.begin()
        try:
            # The actual runtime login comes from its own engine, never from a
            # guessed role name or a caller-controlled scope marker.
            async with case.base.engine.connect() as runtime_connection:
                runtime_role = await runtime_connection.scalar(sa.text("SELECT current_user"))
            if temporary_grant:
                await connection.execute(sa.text("GRANT EXECUTE ON FUNCTION public.inbox_storage_source_delta() TO "
                    +_quoted_role(runtime_role)))
            else:
                assert not await connection.scalar(sa.text("SELECT has_function_privilege(:role,"
                    "'public.inbox_storage_source_delta()','EXECUTE')"), {"role": runtime_role})
            await connection.execute(sa.text("SET LOCAL ROLE "+_quoted_role(runtime_role)))
            await connection.execute(sa.text("CREATE TEMP TABLE inbox_note_revisions "
                "(id uuid,tenant_id uuid,account_id uuid,body text,original_content_bytes bigint) ON COMMIT DROP"))
            await connection.execute(sa.text("INSERT INTO pg_temp.inbox_note_revisions VALUES(:id,:tenant,:account,'synthetic',1)"),
                {"id": uuid4(), "tenant": case.tenant, "account": case.account_id})
            trigger = sa.text("CREATE TRIGGER storage_spoof AFTER UPDATE ON pg_temp.inbox_note_revisions "
                "FOR EACH ROW EXECUTE FUNCTION public.inbox_storage_source_delta()")
            if temporary_grant:
                await connection.execute(trigger)
                with pytest.raises(DBAPIError) as error:
                    await connection.execute(sa.text("UPDATE pg_temp.inbox_note_revisions SET body=NULL"))
                assert error.value.orig.sqlstate == "42501" and _primary(error.value) == "inbox_storage_trigger_scope"
            else:
                with pytest.raises(DBAPIError) as error:
                    await connection.execute(trigger)
                assert error.value.orig.sqlstate == "42501"
        finally:
            await transaction.rollback()
    assert await storage_snapshot(case) == before


@pytest.mark.parametrize("grant", ["UPDATE", "UPDATE(retained_content_bytes)"], ids=["table", "column"])
async def test_public_oldmeter_grant_cannot_survive_effective_runtime_cutover(storage_legacy_scratch, grant):
    scratch = storage_legacy_scratch
    admin, runtime, runtime_role = scratch["admin"], scratch["runtime"], scratch["sources"][1].username
    async with admin.begin() as connection:
        await connection.execute(sa.text(f"GRANT {grant} ON public.inbox_resource_usage TO PUBLIC"))
        assert await connection.scalar(sa.text("SELECT has_any_column_privilege(:role,'public.inbox_resource_usage','UPDATE')"),
            {"role": runtime_role})
        old_tables = await _tables(connection)
        before = await _snapshot(connection, old_tables)
    await admin.dispose()
    await runtime.dispose()
    await asyncio.to_thread(command.upgrade, scratch["config"], "0028")
    async with admin.connect() as connection:
        assert await _snapshot(connection, old_tables) == before
        for privilege in ("INSERT", "UPDATE", "REFERENCES"):
            assert not await connection.scalar(sa.text("SELECT has_any_column_privilege(:role,'public.inbox_resource_usage',:privilege)"),
                {"role": runtime_role, "privilege": privilege})
        tables = await _tables(connection)
        after = await _snapshot(connection, tables)
    case = scratch["cases"][0]
    await _reject(runtime, ic.resource_usage.update().where(ic.resource_usage.c.tenant_id == case["tenant"])
        .values(retained_content_bytes=ic.resource_usage.c.retained_content_bytes+1), tenant=case["tenant"], state="42501")
    async with admin.connect() as connection:
        assert await _snapshot(connection, tables) == after


async def test_prior_transaction_future_version_cleanup_receipt_cannot_be_rebound(storage_legacy_scratch):
    scratch = storage_legacy_scratch
    case, fixture = scratch["cases"][0], scratch["fixtures"][0]
    actor = {**fixture["actor"], "session": uuid4()}
    admin, runtime = scratch["admin"], scratch["runtime"]
    async with _scope(runtime, tenant=case["tenant"]) as session:
        now = await session.scalar(sa.select(sa.func.clock_timestamp()))
        sequence = await session.scalar(sa.select(m.accounts.c.next_inbox_sequence).where(m.accounts.c.id == case["account"]))
        forged = _label_receipt(case, actor, fixture["label"], sequence=sequence+1, now=now)
        await _insert_receipt(session, forged)
        await session.execute(ic.resource_usage.update().where(ic.resource_usage.c.tenant_id == case["tenant"])
            .values(retained_content_bytes=ic.resource_usage.c.retained_content_bytes+forged["retained_metadata_bytes"],
                changes=ic.resource_usage.c.changes+1))
    await admin.dispose()
    await runtime.dispose()
    await asyncio.to_thread(command.upgrade, scratch["config"], "0028")
    async with admin.connect() as connection:
        tables = await _tables(connection)
        before = await _snapshot(connection, tables)
    with pytest.raises(DBAPIError) as error:
        async with _prepared_label(runtime, case, actor, fixture["label"]) as session:
            await _archive_source(session, fixture["label"], await session.scalar(sa.select(sa.func.clock_timestamp())))
            await _pay_receipt(session, forged)
    assert error.value.orig.sqlstate == "23514" and _primary(error.value) == "inbox_storage_charge_invalid"
    async with admin.connect() as connection:
        assert await _snapshot(connection, tables) == before
