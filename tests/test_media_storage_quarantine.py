"""Owned0028→0029 scratch regressions; source preparation is not executed evidence.

All fixtures are synthetic. SQL actor/session FKs do not prove HTTP cookie/MFA
authentication. No DEV/TEST database is mutated: validated TEST URLs supply only
local role credentials for a new UUID-named, comment-marked disposable database.
Only the root controller executes these tests and owns database/process activity.
"""
from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
import hashlib
import json
import os
import re
from types import SimpleNamespace
from uuid import UUID, uuid4

from alembic import command
from alembic.config import Config
import asyncpg
import pytest
import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.engine import make_url
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncSession

from messenger_platform_api import (
    billing_models as bm, conversation_models as cm, identity_models as identity,
    inbox_collaboration_models as ic, inbox_storage_models as old,
    media_storage_models as media, models as m,
)
from messenger_platform_api.billing_entitlements import activate_account_slot
from messenger_platform_api.bootstrap import create_demo
from messenger_platform_api.db import make_engine, set_tenant
from messenger_platform_api.media_blob_crypto import (
    EncryptedMediaBlob, MediaBlobBinding, MediaKeyRing, open_blob, seal_blob,
)
from test_billing_payment_migration import ROOT, URL_NAMES
from test_inbox_storage_authority_guards import _insert_receipt, _label_receipt, _pay_receipt


DATA = "Synthetic quarantine isolation fixture 私用\n".encode()
DIGEST = hashlib.sha256(DATA).hexdigest()
DIMENSIONS = ("payload_reserved", "payload_retained", "metadata_reserved", "metadata_retained",
    "objects", "pending", "jobs", "receives")
MEDIA_COLUMNS = ("media_payload_reserved_bytes", "media_payload_retained_bytes",
    "media_metadata_reserved_bytes", "media_metadata_retained_bytes")
_EPOCH = datetime(1970, 1, 1, tzinfo=timezone.utc)
_COMMON = (("tenant", "uuid"), ("account", "uuid"), ("conversation", "uuid"), ("actor", "jsonb"))
_CALLS = {
    "media_intent_create": (*_COMMON, ("upload", "uuid"), ("blob", "uuid"), ("ticket", "uuid"),
        ("key", "text"), ("request_hash", "text"), ("length", "bigint"), ("sha", "text"),
        ("mime", "text"), ("filename", "text")),
    "media_intent_replay": (*_COMMON, ("key", "text"), ("request_hash", "text")),
    "media_receive_claim": (*_COMMON, ("upload", "uuid"), ("ticket", "uuid"), ("lease", "uuid")),
    "media_receive_release": (*_COMMON, ("upload", "uuid"), ("lease", "uuid"), ("generation", "bigint")),
    "media_commit_replay": (*_COMMON, ("upload", "uuid"), ("length", "bigint"), ("sha", "text")),
    "media_bytes_commit": (*_COMMON, ("upload", "uuid"), ("lease", "uuid"), ("generation", "bigint"),
        ("length", "bigint"), ("sha", "text"), ("ciphertext", "bytea"), ("payload_nonce", "bytea"),
        ("wrapped_dek", "bytea"), ("wrap_nonce", "bytea"), ("key_id", "text"),
        ("aad_version", "integer"), ("wrap_version", "bigint")),
    "media_metadata_get": (*_COMMON, ("upload", "uuid")),
    "media_delete": (*_COMMON, ("upload", "uuid"), ("version", "bigint"), ("key", "text"), ("request_hash", "text")),
    "media_delete_replay": (*_COMMON, ("upload", "uuid"), ("version", "bigint"), ("key", "text"), ("request_hash", "text")),
    "media_purge_account": (("tenant", "uuid"), ("account", "uuid"), ("maximum", "integer")),
}


def _canonical(value):
    return json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode()


def _us(value):
    delta = value.astimezone(timezone.utc)-_EPOCH
    return (delta.days*86400+delta.seconds)*1_000_000+delta.microseconds


def _primary(error):
    return getattr(getattr(error.orig, "__cause__", None), "message", None)


def _scope(case):
    return {name: case[name] for name in ("tenant", "account", "conversation", "actor")}


async def _rpc(session, name, **values):
    arguments = _CALLS[name]
    assert set(values) == {field for field, _ in arguments}
    parameters = dict(values)
    if "actor" in parameters:
        parameters["actor"] = _canonical(parameters["actor"]).decode()
    placeholders = ",".join(f"CAST(:{field} AS {kind})" for field, kind in arguments)
    result = await session.scalar(sa.text(f"SELECT public.{name}({placeholders}) AS result").columns(result=JSONB), parameters)
    assert result is None or type(result) is dict
    return result


@asynccontextmanager
async def _transaction(engine, tenant, *, role=None):
    async with AsyncSession(engine) as session, session.begin():
        await set_tenant(session, tenant)
        await session.execute(sa.text("SET LOCAL statement_timeout='15s'"))
        await session.execute(sa.text("SET LOCAL lock_timeout='5s'"))
        if role is not None:
            assert role in {media.OWNER_ROLE, media.MAINTENANCE_ROLE}
            await session.execute(sa.text('SET LOCAL ROLE "'+role+'"'))
        yield session
        await session.execute(sa.text("SET CONSTRAINTS ALL IMMEDIATE"))


async def _call(fixture, case, name, **values):
    async with _transaction(fixture.runtime, case["tenant"]) as session:
        return await _rpc(session, name, **_scope(case), **values)


async def _table_names(connection):
    return list((await connection.execute(sa.text("SELECT relname FROM pg_class WHERE relnamespace='public'::regnamespace "
        "AND relkind='r' AND relname<>'alembic_version' ORDER BY relname"))).scalars())


async def _fingerprints(connection, tables=None):
    """Only count/hash evidence can reach a failing assertion, never row secrets."""
    result = {}
    for table in tables or await _table_names(connection):
        assert re.fullmatch(r"[a-z_][a-z0-9_]*", table)
        rows = list((await connection.execute(sa.text(f'SELECT to_jsonb(t)::text FROM public."{table}" t ORDER BY 1'))).scalars())
        digest = hashlib.sha256()
        for row in rows:
            encoded = row.encode()
            digest.update(len(encoded).to_bytes(8, "big"))
            digest.update(encoded)
        result[table] = (len(rows), digest.hexdigest())
    return result


async def _old_functions(connection):
    return list((await connection.execute(sa.text("SELECT p.oid::regprocedure::text,pg_get_functiondef(p.oid),"
        "p.proacl::text,r.rolname FROM pg_proc p JOIN pg_roles r ON r.oid=p.proowner "
        "WHERE p.pronamespace='public'::regnamespace AND r.rolname=:owner ORDER BY p.proname"),
        {"owner": media.OWNER_ROLE})).all())


@dataclass
class Intent:
    upload: UUID
    blob: UUID
    ticket: UUID
    key: str
    request_hash: str
    response: dict


async def _intent(fixture, case, *, session=None):
    upload, blob, ticket = uuid4(), uuid4(), uuid4()
    key = "synthetic-intent-"+uuid4().hex
    digest = hashlib.sha256(_canonical({"key": key, "sha": DIGEST, "length": len(DATA)})).hexdigest()
    values = {**_scope(case), "upload": upload, "blob": blob, "ticket": ticket, "key": key,
        "request_hash": digest, "length": len(DATA), "sha": DIGEST, "mime": "text/plain",
        "filename": 'Synthetic 私用 "quote" team.txt'}
    if session is None:
        async with _transaction(fixture.runtime, case["tenant"]) as current:
            result = await _rpc(current, "media_intent_create", **values)
    else:
        result = await _rpc(session, "media_intent_create", **values)
    assert result["upload_id"] == str(upload) and result["state"] == "reserved" and result["synthetic"] is True
    return Intent(upload, blob, ticket, key, digest, result)


async def _claim(fixture, case, intent, lease=None):
    lease = lease or uuid4()
    result = await _call(fixture, case, "media_receive_claim", upload=intent.upload, ticket=intent.ticket, lease=lease)
    assert result["lease_id"] == str(lease)
    return lease, result["lease_generation"], result


async def _release(fixture, case, intent, lease):
    # This SQL-only fixture never starts a physical receiver; completion is known.
    return await _call(fixture, case, "media_receive_release", upload=intent.upload, lease=lease[0], generation=lease[1])


async def _maintenance(fixture, case):
    async with _transaction(fixture.admin, case["tenant"], role=media.MAINTENANCE_ROLE) as session:
        return await _rpc(session, "media_purge_account", tenant=case["tenant"], account=case["account"], maximum=100)


async def _reject_call(fixture, case, name, *, state, primary, **values):
    async with fixture.admin.connect() as connection:
        before = await _fingerprints(connection)
    with pytest.raises(DBAPIError) as error:
        await _call(fixture, case, name, **values)
    assert error.value.orig.sqlstate == state and _primary(error.value) == primary
    async with fixture.admin.connect() as connection:
        assert await _fingerprints(connection) == before


@pytest.fixture
async def quarantine_scratch():
    values = [os.getenv(name) for name in URL_NAMES]
    if not all(values):
        pytest.skip("Dedicated local PostgreSQL test roles required for isolated quarantine rehearsal")
    sources = [make_url(value) for value in values]
    for source in sources:
        if (source.drivername != "postgresql+asyncpg" or source.host != "127.0.0.1" or source.port != 55432
                or source.database != "messenger_platform_test" or source.query
                or not source.username or not re.fullmatch(r"[a-z_][a-z0-9_]*", source.username)):
            pytest.fail("Quarantine scratch refuses another database, remote host, URL override or unsafe role")
    name, marker = "mp_media_quarantine_"+uuid4().hex, "synthetic-media-"+uuid4().hex
    assert re.fullmatch(r"mp_media_quarantine_[a-f0-9]{32}", name)
    control = await asyncpg.connect(host="127.0.0.1", port=55432, database="postgres",
        user=sources[0].username, password=sources[0].password, timeout=5, command_timeout=30)
    targets = [source.set(database=name).render_as_string(hide_password=False) for source in sources]
    config = Config()
    config.set_main_option("script_location", str(ROOT / "apps/api/migrations"))
    config.set_main_option("sqlalchemy.url", targets[0].replace("%", "%%"))
    config.set_main_option("runtime_role", sources[1].username)
    created, engines = False, []
    try:
        await control.execute(f'CREATE DATABASE "{name}"')
        created = True
        await control.execute(f'COMMENT ON DATABASE "{name}" IS \'{marker}\'')
        await control.execute(f'ALTER DATABASE "{name}" SET statement_timeout=\'15000ms\'')
        await control.execute(f'ALTER DATABASE "{name}" SET lock_timeout=\'5000ms\'')
        await asyncio.to_thread(command.upgrade, config, "0028")
        admin = make_engine(targets[0], pool_size=4, max_overflow=0)
        runtime = make_engine(targets[1], pool_size=3, max_overflow=0)
        engines += [admin, runtime]
        email = marker+"@example.invalid"
        demos = [await create_demo(admin, name="Synthetic quarantine "+suffix, email=email) for suffix in ("A", "B")]
        for demo in demos:
            demo.pop("api_key", None)  # Newly generated synthetic bootstrap secret is never retained/logged.
        user_id, session_id = UUID(demos[0]["user_id"]), uuid4()
        assert UUID(demos[1]["user_id"]) == user_id
        cases = []
        async with AsyncSession(admin) as session, session.begin():
            now = await session.scalar(sa.select(sa.func.clock_timestamp()))
            await session.execute(identity.sessions.insert().values(id=session_id, user_id=user_id,
                verifier="d"*64, csrf_verifier="e"*64, created_at=now, last_seen_at=now,
                expires_at=now+timedelta(hours=1), mfa_verified=True))
            for demo in demos:
                tenant, account = UUID(demo["tenant_id"]), UUID(demo["account_id"])
                member = (await session.execute(sa.select(m.memberships).where(m.memberships.c.tenant_id == tenant,
                    m.memberships.c.user_id == user_id))).mappings().one()
                await session.execute(m.memberships.update().where(m.memberships.c.id == member["id"]).values(all_accounts=True))
                await session.execute(bm.subscriptions.update().where(bm.subscriptions.c.tenant_id == tenant)
                    .values(storage_bytes_limit=16*1024*1024))
                conversation = uuid4()
                await session.execute(cm.conversations.insert().values(id=conversation, tenant_id=tenant, account_id=account,
                    destination_kind="chat", destination_id="synthetic-media-"+uuid4().hex, synthetic=True))
                actor = {"user_id": str(user_id), "session_id": str(session_id), "membership_id": str(member["id"]),
                    "membership_generation": member["access_generation"], "mfa_generation": 0, "recovery_generation": 0,
                    "authenticated_at_us": _us(now), "cookie_hash": "a"*64}
                cases.append({"tenant": tenant, "account": account, "conversation": conversation, "actor": actor})
            second_account, second_conversation = uuid4(), uuid4()
            await session.execute(m.accounts.insert().values(id=second_account, tenant_id=cases[0]["tenant"],
                name="Synthetic second quarantine account", connector_type="simulator", status="connected"))
            subscription = (await session.execute(sa.select(bm.subscriptions).where(
                bm.subscriptions.c.tenant_id == cases[0]["tenant"]).with_for_update())).mappings().one()
            await activate_account_slot(session, subscription, second_account, now)
            await session.execute(cm.conversations.insert().values(id=second_conversation, tenant_id=cases[0]["tenant"],
                account_id=second_account, destination_kind="chat", destination_id="synthetic-media-"+uuid4().hex, synthetic=True))
            cases.append({**cases[0], "account": second_account, "conversation": second_conversation})
            await session.execute(sa.text("SET CONSTRAINTS ALL IMMEDIATE"))
        async with admin.connect() as connection:
            assert await connection.scalar(sa.text("SELECT current_database()")) == name
            old_tables = await _table_names(connection)
            baseline, functions = await _fingerprints(connection, old_tables), await _old_functions(connection)
            assert len(functions) == 12
        await admin.dispose()
        await runtime.dispose()
        await asyncio.to_thread(command.upgrade, config, "0029")
        async with admin.connect() as connection:
            assert await connection.scalar(sa.text("SELECT version_num FROM alembic_version")) == "0029"
            assert await _fingerprints(connection, old_tables) == baseline
            after_functions = await _old_functions(connection)
            assert all(row in after_functions for row in functions)
            for table in media.ALL_TABLES:
                assert await connection.scalar(sa.select(sa.func.count()).select_from(table)) == 0
        yield SimpleNamespace(admin=admin, runtime=runtime, cases=cases, session=session_id,
            user=user_id, database=name, marker=marker)
    finally:
        disposed = await asyncio.gather(*(engine.dispose() for engine in engines), return_exceptions=True)
        try:
            if created:
                saved = await control.fetchval("SELECT shobj_description(oid,'pg_database') FROM pg_database WHERE datname=$1", name)
                if saved != marker:
                    raise RuntimeError("Owned quarantine scratch marker changed; refusing cleanup")
                await control.execute("SELECT pg_terminate_backend(pid) FROM pg_stat_activity WHERE datname=$1 AND pid<>pg_backend_pid()", name)
                await control.execute(f'DROP DATABASE "{name}"')
        finally:
            await control.close()
        if any(isinstance(result, BaseException) for result in disposed):
            raise RuntimeError("Owned quarantine engine cleanup failed") from None


def _slot_envelope(upload, blob, job, control, slot):
    def clean_actor(value):
        return {key: item for key, item in value.items() if key != "cookie_hash"}
    if slot == 1:
        kind, happened = "upload_descriptor", upload["created_at"]
        data = {"actor": clean_actor(upload["actor"]), "blob_id": str(upload["blob_id"]),
            "declared_bytes": upload["declared_bytes"], "sha256": upload["plaintext_sha256"],
            "mime": upload["declared_mime"], "filename": upload["display_filename"],
            "intent_expires_us": _us(upload["intent_expires_at"]), "payload_expires_us": _us(upload["payload_expires_at"]),
            "idempotency_key": upload["idempotency_key"], "request_hash": upload["request_hash"]}
    elif slot == 4:
        kind, happened = "intent_receipt", upload["created_at"]
        data = {"action": "intent", "request_hash": upload["request_hash"], "version": 1, "state": "reserved"}
    elif slot == 2:
        kind, happened = "blob_descriptor", upload["committed_at"]
        data = {"blob_id": str(blob["blob_id"]), "declared_bytes": blob["plaintext_bytes"],
            "sha256": blob["plaintext_sha256"], "mime": blob["declared_mime"], "aad_version": blob["aad_version"],
            "cipher": "aes256_gcm_dek_v1"}
    elif slot == 3:
        kind, happened = "scan_job_descriptor", upload["committed_at"]
        data = {"job_id": str(job["id"]), "required_profile": job["required_profile"],
            "scan_expires_us": _us(job["scan_expires_at"]), "maximum_claims": 3}
    elif slot == 5:
        kind, happened = "byte_commit_receipt", upload["committed_at"]
        data = {"action": "bytes_commit", "lease_id": str(control["lease_id"]), "lease_generation": control["generation"],
            "declared_bytes": upload["declared_bytes"], "sha256": upload["plaintext_sha256"], "version": 2}
    elif slot == 21:
        kind, happened = "terminal_fact", upload["terminal_at"]
        data = {"reason": upload["terminal_reason"], "version": upload["terminal_version"]}
    elif slot == 22:
        kind, happened = "delete_receipt", upload["deleted_at"]
        data = {"actor": clean_actor(upload["delete_actor"]), "idempotency_key": upload["delete_key"],
            "request_hash": upload["delete_hash"], "version": upload["delete_version"]}
    elif slot == 23:
        kind, happened = "physical_purge", blob["purged_at"]
        data = {"blob_id": str(blob["blob_id"]), "removed_bytes": blob["plaintext_bytes"], "sha256": blob["plaintext_sha256"]}
    else:
        raise AssertionError("unexpected_metadata_slot")
    return {"account_id": str(upload["account_id"]), "at_us": _us(happened),
        "conversation_id": str(upload["conversation_id"]), "data": data, "kind": kind, "policy": 1,
        "slot": slot, "tenant_id": str(upload["tenant_id"]), "upload_id": str(upload["id"])}


async def _audit_math(fixture):
    """Independent source/slot arithmetic, never the production dimensions RPC."""
    async with fixture.admin.connect() as connection:
        rows = {table.name: [dict(row) for row in (await connection.execute(sa.select(table))).mappings()]
            for table in media.ALL_TABLES}
        blobs = {row["upload_id"]: row for row in rows[media.blobs.name]}
        jobs = {row["upload_id"]: row for row in rows[media.scan_jobs.name]}
        controls = {row["upload_id"]: row for row in rows[media.receive_controls.name]}
        allocations = {row["upload_id"]: row for row in rows[media.allocations.name]}
        measurements = {row["upload_id"]: row for row in rows[media.measurements.name]}
        totals, account_pending, session_held = {}, {}, {}
        for upload in rows[media.uploads.name]:
            identifier = upload["id"]
            blob, job, control = blobs.get(identifier), jobs.get(identifier), controls[identifier]
            retained = 0
            slots = [row for row in rows[media.metadata_slots.name] if row["upload_id"] == identifier]
            required = {1, 4} | ({2, 3, 5} if upload["committed_at"] is not None else set())
            required |= {21} if upload["terminal_at"] is not None else set()
            required |= {22} if upload["deleted_at"] is not None else set()
            required |= {23} if blob is not None and blob["purged_at"] is not None else set()
            assert {row["slot"] for row in slots} == required
            for slot in slots:
                expected = _slot_envelope(upload, blob, job, control, slot["slot"])
                assert slot["envelope"] == expected
                canonical = _canonical(expected)
                assert len(canonical) == slot["canonical_bytes"] <= 2048
                sql = await connection.scalar(sa.text("SELECT public.storage_canonical_json_v1(CAST(:value AS jsonb))"),
                    {"value": canonical.decode()})
                assert sql.encode() == canonical
                retained += len(canonical)
            d = upload["declared_bytes"]
            pending = upload["committed_at"] is None and upload["terminal_at"] is None
            expected = (d if pending else 0, d if blob is not None and blob["ciphertext"] is not None else 0,
                65536-retained, retained, 1, int(pending), int(job is not None), int(control["state"] == "held"))
            assert tuple(allocations[identifier][field] for field in DIMENSIONS) == expected
            assert tuple(measurements[identifier][field] for field in DIMENSIONS) == expected
            tenant = upload["tenant_id"]
            totals[tenant] = tuple(a+b for a, b in zip(totals.get(tenant, (0,)*8), expected, strict=True))
            pair = (tenant, upload["account_id"])
            account_pending[pair] = account_pending.get(pair, 0)+int(pending)
            session_held[control["session_id"]] = session_held.get(control["session_id"], 0)+expected[7]
        for table_name in (media.source_usage.name, media.tenant_usage.name):
            assert {row["tenant_id"] for row in rows[table_name]} == set(totals)
        source = {row["tenant_id"]: row for row in rows[media.source_usage.name]}
        tenant_rows = {row["tenant_id"]: row for row in rows[media.tenant_usage.name]}
        for tenant, total in totals.items():
            assert tuple(source[tenant][field] for field in DIMENSIONS) == total
            assert tuple(tenant_rows[tenant][field] for field in DIMENSIONS[4:]) == total[4:]
            shadow = (await connection.execute(sa.select(old.resource_usage).where(old.resource_usage.c.tenant_id == tenant))).mappings().one()
            assert tuple(shadow[field] for field in MEDIA_COLUMNS) == total[:4]
        for row in rows[media.account_usage.name]:
            assert row["pending"] == row["measured_pending"] == account_pending.get((row["tenant_id"], row["account_id"]), 0)
        assert {(row["tenant_id"], row["account_id"]) for row in rows[media.account_usage.name]} == set(account_pending)
        assert {row["session_id"] for row in rows[media.receive_sessions.name]} == set(session_held)
        for row in rows[media.receive_sessions.name]:
            assert row["held"] == row["measured_held"] == session_held.get(row["session_id"], 0)
            assert 0 <= row["held"] <= 2
        for case in {case["tenant"]: case for case in fixture.cases}.values():
            usage = (await connection.execute(sa.select(ic.resource_usage).where(ic.resource_usage.c.tenant_id == case["tenant"]))).mappings().first()
            shadow = (await connection.execute(sa.select(old.resource_usage).where(old.resource_usage.c.tenant_id == case["tenant"]))).mappings().first()
            if usage is not None:
                assert shadow is not None
                for dimension in old.INBOX_DIMENSIONS:
                    assert shadow["inbox_measured_"+dimension] == usage["retained_content_bytes" if dimension == "bytes" else dimension]
                sources = {table.name: [dict(row) for row in (await connection.execute(sa.select(table).where(
                    table.c.tenant_id == case["tenant"]))).mappings()] for table in (
                    ic.notes, ic.note_revisions, ic.note_mentions, ic.read_markers, ic.mention_receipts,
                    ic.labels, ic.saved_replies, ic.saved_reply_revisions, ic.changes)}
                payload = sum(len(row["body"].encode()) for row in sources[ic.note_revisions.name] if row["body"] is not None)
                payload += sum(len((row["title"] or "").encode())+len((row["body"] or "").encode())
                    for row in sources[ic.saved_reply_revisions.name])
                metadata_bytes = 0
                names = ("tenant_id", "account_id", "sequence", "command_scope", "idempotency_key", "request_hash",
                    "action", "object_version", "actor_user_id", "actor_membership_id", "actor_session_id",
                    "conversation_id", "note_id", "label_id", "saved_reply_id", "response_snapshot", "resource_metadata")
                for row in sources[ic.changes.name]:
                    envelope = {"change_id": str(row["id"]), **{name: str(row[name]) if isinstance(row[name], UUID)
                        else row[name] for name in names}}
                    amount = len(_canonical(envelope))
                    assert row["retained_metadata_bytes"] == amount
                    metadata_bytes += amount
                expected = {"retained_content_bytes": payload+metadata_bytes,
                    "notes": len(sources[ic.notes.name]),
                    "revisions": len(sources[ic.note_revisions.name])+len(sources[ic.saved_reply_revisions.name]),
                    "mentions": len(sources[ic.note_mentions.name]),
                    "markers": len(sources[ic.read_markers.name])+len(sources[ic.mention_receipts.name]),
                    "labels": len(sources[ic.labels.name]), "saved_replies": len(sources[ic.saved_replies.name]),
                    "changes": len(sources[ic.changes.name])}
                assert all(usage[name] == amount for name, amount in expected.items())
        return totals


async def test_actual_global_two_held_cross_tenant_stale_release_and_clock_do_not_reclaim(quarantine_scratch):
    fixture = quarantine_scratch
    first, second, third = fixture.cases
    intents = [await _intent(fixture, case) for case in (first, second, third)]
    one = await _claim(fixture, first, intents[0])
    two = await _claim(fixture, second, intents[1])
    await _audit_math(fixture)
    await _reject_call(fixture, third, "media_receive_claim", upload=intents[2].upload, ticket=intents[2].ticket,
        lease=uuid4(), state="23514", primary="media_receive_limit")
    assert await _release(fixture, first, intents[0], one) == {"released": True}
    newer = await _claim(fixture, first, intents[0])
    assert newer[1] == one[1]+1
    async with fixture.admin.connect() as connection:
        before = await _fingerprints(connection)
    assert await _release(fixture, first, intents[0], one) == {"released": False}
    async with fixture.admin.connect() as connection:
        assert await _fingerprints(connection) == before
        now = await connection.scalar(sa.select(sa.func.clock_timestamp()))
    deadline = max(datetime.fromisoformat(item[2]["lease_deadline"]) for item in (two, newer))
    # Actual finite elapsed time; no trigger disable, forged DB clock or blind wait barrier.
    await asyncio.sleep(max(0, (deadline-now).total_seconds())+0.03)
    await _reject_call(fixture, first, "media_receive_claim", upload=intents[0].upload, ticket=intents[0].ticket,
        lease=newer[0], state="23514", primary="media_receive_conflict")
    await _reject_call(fixture, third, "media_receive_claim", upload=intents[2].upload, ticket=intents[2].ticket,
        lease=uuid4(), state="23514", primary="media_receive_limit")
    deleted = await _call(fixture, first, "media_delete", upload=intents[0].upload, version=1,
        key="synthetic-held-delete", request_hash=hashlib.sha256(b"synthetic-held-delete").hexdigest())
    assert deleted["state"] == "deleted"
    assert await _maintenance(fixture, first) == {"items": []}
    total = await _audit_math(fixture)
    assert sum(value[7] for value in total.values()) == 2
    assert await _release(fixture, first, intents[0], newer) == {"released": True}
    third_lease = await _claim(fixture, third, intents[2])
    assert await _release(fixture, second, intents[1], two) == {"released": True}
    assert await _release(fixture, third, intents[2], third_lease) == {"released": True}
    assert all(value[7] == 0 for value in (await _audit_math(fixture)).values())


async def test_historical_release_after_revoke_is_narrow_and_fresh_actions_are_denied(quarantine_scratch):
    fixture, case = quarantine_scratch, quarantine_scratch.cases[0]
    intent = await _intent(fixture, case)
    held = await _claim(fixture, case, intent)
    async with fixture.admin.begin() as connection:
        await connection.execute(m.memberships.update().where(m.memberships.c.id == UUID(case["actor"]["membership_id"]))
            .values(revoked_at=sa.func.clock_timestamp()))
        await connection.execute(identity.sessions.update().where(identity.sessions.c.id == fixture.session)
            .values(revoked_at=sa.func.clock_timestamp()))
    await _reject_call(fixture, case, "media_metadata_get", upload=intent.upload,
        state="P0002", primary="media_not_found")
    await _reject_call(fixture, case, "media_receive_claim", upload=intent.upload, ticket=intent.ticket,
        lease=uuid4(), state="P0002", primary="media_not_found")
    before = await _audit_math(fixture)
    assert await _release(fixture, case, intent, held) == {"released": True}
    after = await _audit_math(fixture)
    assert after[case["tenant"]][:7] == before[case["tenant"]][:7]
    assert after[case["tenant"]][7] == 0
    async with fixture.admin.connect() as connection:
        fingerprint = await _fingerprints(connection)
    assert await _release(fixture, case, intent, held) == {"released": False}
    async with fixture.admin.connect() as connection:
        assert await _fingerprints(connection) == fingerprint


@pytest.mark.parametrize("forgery", ["allocation", "measurement", "aggregate", "unpaired-job"])
async def test_privileged_only_deferred_forgery_rolls_back_without_runtime_owner_capability(quarantine_scratch, forgery):
    fixture, case = quarantine_scratch, quarantine_scratch.cases[0]
    intent = await _intent(fixture, case)
    async with fixture.admin.connect() as connection:
        before = await _fingerprints(connection)
    for statement in (sa.select(media.uploads), media.allocations.update().where(
            media.allocations.c.upload_id == intent.upload).values(payload_reserved=999)):
        with pytest.raises(DBAPIError) as error:
            async with _transaction(fixture.runtime, case["tenant"]) as session:
                await session.execute(statement)
        assert error.value.orig.sqlstate == "42501"
    reached_deferred = False
    # Root's admin SET LOCAL ROLE is a rollback-only integrity adversary, never
    # evidence that the restricted runtime can assume the NOLOGIN owner.
    with pytest.raises(DBAPIError) as error:
        async with _transaction(fixture.admin, case["tenant"], role=media.OWNER_ROLE) as session:
            await session.execute(sa.text("SELECT public.media_scope_lock(:tenant,:account,:conversation,CAST(:actor AS jsonb))"),
                {**_scope(case), "actor": _canonical(case["actor"]).decode()})
            await session.execute(sa.text("SELECT public.media_prepare_usage(:tenant,:account,false)"),
                {"tenant": case["tenant"], "account": case["account"]})
            await session.execute(sa.text("SELECT public.media_mark_operation(:upload)"), {"upload": intent.upload})
            if forgery in {"allocation", "measurement"}:
                table = media.allocations if forgery == "allocation" else media.measurements
                await session.execute(table.update().where(table.c.upload_id == intent.upload)
                    .values(payload_reserved=table.c.payload_reserved+1))
            elif forgery == "aggregate":
                await session.execute(media.source_usage.update().where(media.source_usage.c.tenant_id == case["tenant"])
                    .values(payload_reserved=media.source_usage.c.payload_reserved+1))
            else:
                now = await session.scalar(sa.select(sa.func.clock_timestamp()))
                await session.execute(media.scan_jobs.insert().values(tenant_id=case["tenant"], account_id=case["account"],
                    conversation_id=case["conversation"], upload_id=intent.upload, id=uuid4(), required_profile=1,
                    created_at=now, scan_expires_at=now+timedelta(hours=1)))
            reached_deferred = True
            await session.execute(sa.text("SET CONSTRAINTS ALL IMMEDIATE"))
    assert reached_deferred, "probe must actually reach the deferred boundary"
    assert error.value.orig.sqlstate == "23514" and _primary(error.value) == "media_integrity"
    async with fixture.admin.connect() as connection:
        assert await _fingerprints(connection) == before
    await _audit_math(fixture)


async def _wait_owned_blocking_graph(admin, worker_pids, blocker_pid):
    observed, deadline = set(), asyncio.get_running_loop().time()+3
    owned = {*worker_pids, blocker_pid}
    while asyncio.get_running_loop().time() < deadline:
        async with admin.connect() as connection:
            rows = (await connection.execute(sa.text("SELECT pid,pg_blocking_pids(pid) AS blockers FROM pg_stat_activity "
                "WHERE datname=current_database() AND pid=ANY(:owned)"), {"owned": list(owned)})).mappings().all()
        graph = {row["pid"]: set(row["blockers"]) & owned for row in rows}
        for pid in worker_pids:
            seen, pending = set(), [pid]
            while pending:
                current = pending.pop()
                if current == blocker_pid:
                    observed.add(pid)
                    break
                if current not in seen:
                    seen.add(current)
                    pending.extend(graph.get(current, ()))
        if observed == set(worker_pids):
            return observed
        await asyncio.sleep(0.02)
    pytest.fail("Both owned writers were not observed waiting on the owned subscription blocking graph")


async def test_concurrent_inbox_growth_and_upload_use_one_locked_combined_cap(quarantine_scratch):
    fixture = quarantine_scratch
    upload_case, _, label_case = fixture.cases
    label_id = uuid4()
    async with fixture.admin.connect() as connection:
        now = await connection.scalar(sa.select(sa.func.clock_timestamp()))
    label_actor = {"user_id": fixture.user, "id": UUID(label_case["actor"]["membership_id"]), "session": fixture.session}
    receipt = _label_receipt(label_case, label_actor, label_id, sequence=1, now=now, action="label_create", version=1,
        resource_metadata={"label_name": "Synthetic shared cap", "color": "blue"})
    growth = receipt["retained_metadata_bytes"]
    cap = len(DATA)+65536
    assert 0 < growth < cap and growth+cap > cap
    async with _transaction(fixture.runtime, upload_case["tenant"]) as session:
        await session.execute(sa.text("SELECT * FROM public.inbox_storage_prepare(:tenant)"), {"tenant": upload_case["tenant"]})
    async with fixture.admin.begin() as connection:
        await connection.execute(bm.subscriptions.update().where(bm.subscriptions.c.tenant_id == upload_case["tenant"])
            .values(storage_bytes_limit=cap))
    pids, started = {}, {name: asyncio.Event() for name in ("upload", "label")}

    async def writer(kind):
        case = upload_case if kind == "upload" else label_case
        try:
            async with _transaction(fixture.runtime, case["tenant"]) as session:
                pids[kind] = await session.scalar(sa.text("SELECT pg_backend_pid()"))
                await session.execute(sa.select(m.accounts.c.id).where(m.accounts.c.id == case["account"])
                    .with_for_update(key_share=True))
                if kind == "upload":
                    await session.execute(sa.select(cm.conversations.c.id).where(cm.conversations.c.id == case["conversation"])
                        .with_for_update(key_share=True))
                await session.execute(sa.select(m.memberships.c.id).where(m.memberships.c.id == label_actor["id"])
                    .with_for_update(read=True))
                started[kind].set()
                if kind == "upload":
                    await _intent(fixture, case, session=session)
                else:
                    await session.execute(sa.text("SELECT * FROM public.inbox_storage_prepare(:tenant)"), {"tenant": case["tenant"]})
                    await session.execute(sa.text("SELECT * FROM public.inbox_storage_charge(:tenant,0,0,0,0,0,1)"), {"tenant": case["tenant"]})
                    await session.execute(ic.labels.insert().values(id=label_id, tenant_id=case["tenant"], account_id=case["account"],
                        name="Synthetic shared cap", name_key="synthetic shared cap", color="blue",
                        creator_user_id=fixture.user, creator_membership_id=label_actor["id"], synthetic=True))
                    await _insert_receipt(session, receipt)
                    await _pay_receipt(session, receipt)
            return kind, "committed", None
        except DBAPIError as error:
            return kind, error.orig.sqlstate, _primary(error)

    tasks = []
    try:
        async with fixture.admin.begin() as blocker:
            blocker_pid = await blocker.scalar(sa.text("SELECT pg_backend_pid()"))
            await blocker.execute(sa.select(bm.subscriptions.c.id).where(bm.subscriptions.c.tenant_id == upload_case["tenant"])
                .with_for_update())
            tasks = [asyncio.create_task(writer(kind)) for kind in ("upload", "label")]
            await asyncio.wait_for(asyncio.gather(*(event.wait() for event in started.values())), 2)
            assert await _wait_owned_blocking_graph(fixture.admin, pids.values(), blocker_pid) == set(pids.values())
        results = await asyncio.wait_for(asyncio.gather(*tasks), 8)
    finally:
        for task in tasks:
            if not task.done():
                task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
    assert sum(state == "committed" for _, state, _ in results) == 1
    rejected = [(state, primary) for _, state, primary in results if state != "committed"]
    assert len(rejected) == 1 and rejected[0][0] == "23514"
    assert rejected[0][1] in {"inbox_storage_limit", "media_storage_limit"}
    await _audit_math(fixture)
    async with fixture.admin.connect() as connection:
        inbox = await connection.scalar(sa.select(ic.resource_usage.c.retained_content_bytes).where(
            ic.resource_usage.c.tenant_id == upload_case["tenant"]))
        shadow = (await connection.execute(sa.select(old.resource_usage).where(
            old.resource_usage.c.tenant_id == upload_case["tenant"]))).mappings().one()
        occupied = inbox+sum(shadow[name] for name in MEDIA_COLUMNS)
        assert occupied <= cap
        assert occupied == (growth if next(kind for kind, state, _ in results if state == "committed") == "label" else cap)


async def test_real_encrypted_commit_replay_delete_and_physical_purge_release_payload_once(quarantine_scratch):
    fixture, case = quarantine_scratch, quarantine_scratch.cases[0]
    intent = await _intent(fixture, case)
    held = await _claim(fixture, case, intent)
    await _audit_math(fixture)
    # All SQL scopes are closed here. Key and bytes are NEW synthetic in-memory fixtures.
    ring = MediaKeyRing("synthetic_quarantine", {"synthetic_quarantine": b"Q"*32})
    bound = MediaBlobBinding(case["tenant"], case["account"], case["conversation"], intent.upload,
        intent.blob, DIGEST, len(DATA), "text/plain")
    encrypted = seal_blob(bound, DATA, ring)
    values = {"upload": intent.upload, "lease": held[0], "generation": held[1], "length": len(DATA), "sha": DIGEST,
        "ciphertext": encrypted.ciphertext, "payload_nonce": encrypted.payload_nonce,
        "wrapped_dek": encrypted.wrapped_dek, "wrap_nonce": encrypted.wrap_nonce, "key_id": encrypted.key_id,
        "aad_version": encrypted.aad_version, "wrap_version": encrypted.wrap_version}
    async with fixture.admin.begin() as connection:
        await connection.execute(bm.subscriptions.update().where(bm.subscriptions.c.tenant_id == case["tenant"])
            .values(storage_bytes_limit=0, state="suspended"))
    committed = await _call(fixture, case, "media_bytes_commit", **values)
    assert committed["state"] == "quarantined" and committed["version"] == 2
    await _audit_math(fixture)
    async with fixture.admin.connect() as connection:
        stored = (await connection.execute(sa.select(media.blobs).where(media.blobs.c.upload_id == intent.upload))).mappings().one()
        before = await _fingerprints(connection)
    restored = EncryptedMediaBlob(stored["key_id"], bytes(stored["payload_nonce"]), bytes(stored["ciphertext"]),
        bytes(stored["wrapped_dek"]), bytes(stored["wrap_nonce"]), stored["aad_version"], stored["wrap_version"])
    assert open_blob(bound, restored, ring) == DATA
    assert await _call(fixture, case, "media_commit_replay", upload=intent.upload, length=len(DATA), sha=DIGEST) == committed
    different = seal_blob(bound, DATA, ring)
    replayed = await _call(fixture, case, "media_bytes_commit", **{**values, "ciphertext": different.ciphertext,
        "payload_nonce": different.payload_nonce, "wrapped_dek": different.wrapped_dek, "wrap_nonce": different.wrap_nonce})
    assert replayed == committed
    async with fixture.admin.connect() as connection:
        assert await _fingerprints(connection) == before
    deleted = await _call(fixture, case, "media_delete", upload=intent.upload, version=2,
        key="synthetic-delete-committed", request_hash=hashlib.sha256(b"synthetic-delete-committed").hexdigest())
    assert deleted["state"] == "deleted" and deleted["version"] == 3
    before_purge = await _audit_math(fixture)
    assert before_purge[case["tenant"]][1] == len(DATA)
    purged = await _maintenance(fixture, case)
    assert purged == {"items": [{"upload_id": str(intent.upload), "conversation_id": str(case["conversation"]), "removed_bytes": len(DATA)}]}
    after_purge = await _audit_math(fixture)
    assert after_purge[case["tenant"]][1] == 0
    async with fixture.admin.connect() as connection:
        stored = (await connection.execute(sa.select(media.blobs).where(media.blobs.c.upload_id == intent.upload))).mappings().one()
        assert stored["ciphertext"] is None and stored["wrapped_dek"] is None and stored["purged_at"] is not None
        fingerprint = await _fingerprints(connection)
    assert await _maintenance(fixture, case) == {"items": []}
    async with fixture.admin.connect() as connection:
        assert await _fingerprints(connection) == fingerprint
    assert await _call(fixture, case, "media_commit_replay", upload=intent.upload, length=len(DATA), sha=DIGEST) == committed
