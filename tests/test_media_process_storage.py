"""Proposed actual0030 SQL gates on fresh owned quarantine clones; root runs them.

These synthetic tests have no physical receiver or OS-death observation. Admin
SET LOCAL ROLE proves a narrow NOLOGIN SQL capability only. Existing TEST URLs
are consumed solely by quarantine_scratch to create its marked disposable DB;
this module reads no environment, key files or unrelated database targets.
"""
from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import timedelta
import hashlib
from uuid import UUID, uuid4

from alembic import command
from alembic.config import Config
import pytest
import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncSession

from messenger_platform_api import identity_models as identity, media_storage_models as media
from messenger_platform_api.db import set_tenant
from messenger_platform_api.media_blob_crypto import EncryptedMediaBlob, MediaBlobBinding, MediaKeyRing, open_blob, seal_blob
from messenger_platform_api.media_process_owner import MediaProcessOwner, lock_media_process_owner, verify_media_process_owner
from test_media_storage_quarantine import (
    DATA, DIGEST, ROOT, _CALLS, _audit_math, _call, _canonical, _claim,
    _fingerprints, _intent, _primary, _release, _scope, _table_names, _us,
    quarantine_scratch as quarantine_scratch,
)


_SUPERVISOR = "messenger_media_supervisor"
_PROCESS_TABLES = ("media_process_domain", "media_process_owners", "media_receive_ownership")
_AUTH = (("domain", "uuid"), ("owner", "uuid"), ("secret", "text"))
_IDENTITY = (("domain", "uuid"), ("owner", "uuid"), ("supervisor", "uuid"),
    ("epoch", "bigint"), ("host", "uuid"), ("driver", "text"), ("pid", "bigint"), ("birth", "numeric"))
_PROCESS_CALLS = {
    "media_process_owner_verify": _AUTH,
    "media_process_owner_lock": _AUTH,
    "media_process_domain_activate": (("expected", "uuid"), ("new", "uuid")),
    "media_process_owner_register": (*_IDENTITY[:2], ("verifier", "bytea"), *_IDENTITY[2:]),
    "media_process_owner_mark_dead": (*_IDENTITY, ("exit_code", "bigint")),
    "media_process_owner_discover": (("domain", "uuid"), ("owner", "uuid"), ("after", "uuid"), ("maximum", "integer")),
    "media_process_owner_retire": (("domain", "uuid"), ("owner", "uuid")),
    "media_process_receive_reap": (("domain", "uuid"), ("owner", "uuid"),
        ("upload", "uuid"), ("lease", "uuid"), ("generation", "bigint")),
    **{"media_process_" + name.removeprefix("media_"): (*_AUTH, *_CALLS[name])
        for name in ("media_receive_claim", "media_receive_release", "media_bytes_commit")},
}


@dataclass(repr=False)
class RegisteredOwner:
    capability: MediaProcessOwner
    supervisor: UUID
    host: UUID
    pid: int
    birth: int

    def auth(self):
        values = self.capability._sql_parameters()
        return {"domain": values["domain_uuid"], "owner": values["owner_uuid"], "secret": values["owner_secret"]}

    def identity(self):
        return {"domain": self.capability.domain_id, "owner": self.capability.owner_id,
            "supervisor": self.supervisor, "epoch": 1, "host": self.host,
            "driver": "windows-retained-v1", "pid": self.pid, "birth": self.birth}


@asynccontextmanager
async def _tx(engine, *, tenant=None, supervisor=False, repeatable_read=False):
    async with AsyncSession(engine) as session, session.begin():
        if repeatable_read:
            await session.execute(sa.text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ"))
        await session.execute(sa.text("SET LOCAL statement_timeout='15s'"))
        await session.execute(sa.text("SET LOCAL lock_timeout='5s'"))
        if supervisor:
            await session.execute(sa.text('SET LOCAL ROLE "messenger_media_supervisor"'))
            assert await session.scalar(sa.text("SELECT current_user")) == _SUPERVISOR
        if tenant is not None:
            await set_tenant(session, tenant)
        yield session
        await session.execute(sa.text("SET CONSTRAINTS ALL IMMEDIATE"))


async def _rpc(session, name, **values):
    arguments = _PROCESS_CALLS[name]
    assert set(values) == {field for field, _ in arguments}
    parameters = dict(values)
    if "actor" in parameters:
        parameters["actor"] = _canonical(parameters["actor"]).decode()
    placeholders = ",".join(f"CAST(:{field} AS {kind})" for field, kind in arguments)
    statement = sa.text(f"SELECT public.{name}({placeholders}) AS result").columns(result=JSONB)
    result = await session.scalar(statement, parameters)
    assert result is None or type(result) is dict
    return result


async def _supervisor(fixture, name, **values):
    async with _tx(fixture.admin, supervisor=True) as session:
        return await _rpc(session, name, **values)


async def _runtime(fixture, owner, name, *, case=None, **values):
    async with _tx(fixture.runtime, tenant=case["tenant"] if case else None) as session:
        # Same transaction, before any account/IAM/usage lock in bound SQL.
        await _rpc(session, "media_process_owner_lock", **owner.auth())
        scope = _scope(case) if case else {}
        return await _rpc(session, name, **owner.auth(), **scope, **values)


async def _evidence(fixture):
    async with fixture.admin.connect() as connection:
        tables = await _fingerprints(connection)
        tables.update(await _fingerprints(connection, ["alembic_version"]))
        return tables


async def _function_bodies(connection):
    rows = (await connection.execute(sa.text("SELECT p.oid::regprocedure::text AS signature,p.prosrc "
        "FROM pg_proc p JOIN pg_roles r ON r.oid=p.proowner WHERE p.pronamespace='public'::regnamespace "
        "AND r.rolname='messenger_media_storage_owner' ORDER BY 1"))).mappings()
    return {row["signature"]: hashlib.sha256(row["prosrc"].encode()).hexdigest() for row in rows}


async def _upgrade(fixture):
    config = Config()
    config.set_main_option("script_location", str(ROOT / "apps/api/migrations"))
    config.set_main_option("sqlalchemy.url", fixture.admin.url.render_as_string(hide_password=False).replace("%", "%%"))
    config.set_main_option("runtime_role", fixture.runtime.url.username)
    # Both old pools must release their runtime/admin backends before cutover.
    await asyncio.gather(fixture.runtime.dispose(), fixture.admin.dispose())
    await asyncio.to_thread(command.upgrade, config, "0030")


async def _register(fixture):
    index = len(fixture.registered)
    owner = RegisteredOwner(MediaProcessOwner(fixture.domain, uuid4(), hashlib.sha256(uuid4().bytes).digest()),
        fixture.supervisor, fixture.host, 1000 + index, 10_000_000 + index)
    assert await _supervisor(fixture, "media_process_owner_register", **owner.identity(),
        verifier=hashlib.sha256(owner.capability._secret).digest()) == {"registered": True}
    fixture.registered.append(owner)
    return owner


@pytest.fixture
async def process_scratch(quarantine_scratch):
    fixture = quarantine_scratch
    async with fixture.admin.connect() as connection:
        old_tables = await _table_names(connection)
        rows, functions = await _fingerprints(connection, old_tables), await _function_bodies(connection)
        assert len(functions) == 43
    await _upgrade(fixture)
    async with fixture.admin.connect() as connection:
        assert await connection.scalar(sa.text("SELECT version_num FROM public.alembic_version")) == "0030"
        assert await _fingerprints(connection, old_tables) == rows
        after = await _function_bodies(connection)
        assert all(after.get(name) == digest for name, digest in functions.items())
    fixture.domain, fixture.supervisor, fixture.host, fixture.registered = uuid4(), uuid4(), uuid4(), []
    assert await _supervisor(fixture, "media_process_domain_activate", expected=None, new=fixture.domain) == {
        "activated": True, "domain_id": str(fixture.domain)}
    fixture.owners = [await _register(fixture), await _register(fixture)]
    yield fixture


async def _deny(fixture, operation, *, state, primary=None):
    before = await _evidence(fixture)
    with pytest.raises(DBAPIError) as error:
        await operation()
    assert error.value.orig.sqlstate == state
    if primary is not None:
        assert _primary(error.value) == primary
    assert await _evidence(fixture) == before


async def _claim_owned(fixture, owner, case, intent):
    lease = uuid4()
    result = await _runtime(fixture, owner, "media_process_receive_claim", case=case,
        upload=intent.upload, ticket=intent.ticket, lease=lease)
    assert result["lease_id"] == str(lease)
    return lease, result["lease_generation"], result


async def _release_owned(fixture, owner, case, intent, lease):
    # No physical receive exists in this SQL-only fixture.
    return await _runtime(fixture, owner, "media_process_receive_release", case=case,
        upload=intent.upload, lease=lease[0], generation=lease[1])


async def _mark_dead(fixture, owner):
    # This is only a synthetic SQL attestation; no OS death is claimed.
    return await _supervisor(fixture, "media_process_owner_mark_dead", **owner.identity(), exit_code=259)


async def _reap(fixture, owner, intent, lease):
    return await _supervisor(fixture, "media_process_receive_reap", domain=fixture.domain,
        owner=owner.capability.owner_id, upload=intent.upload, lease=lease[0], generation=lease[1])


async def _audit(fixture):
    totals = await _audit_math(fixture)
    async with fixture.admin.connect() as connection:
        assert not await connection.scalar(sa.text("SELECT EXISTS(SELECT 1 FROM public.media_receive_controls r "
            "FULL JOIN public.media_receive_ownership b USING(upload_id) LEFT JOIN public.media_process_owners o "
            "ON o.owner_id=b.owner_id AND o.domain_id=b.domain_id LEFT JOIN public.media_uploads u ON u.id=r.upload_id WHERE "
            "(r.state='held' AND (b.upload_id IS NULL OR o.owner_id IS NULL OR "
            "ROW(r.tenant_id,r.account_id,r.conversation_id,r.session_id,r.lease_id,r.generation,u.uploader_user_id,u.uploader_membership_id) IS DISTINCT FROM "
            "ROW(b.tenant_id,b.account_id,b.conversation_id,b.session_id,b.lease_id,b.generation,b.user_id,b.membership_id))) "
            "OR (r.state IS DISTINCT FROM 'held' AND b.upload_id IS NOT NULL))"))
        assert not await connection.scalar(sa.text("SELECT EXISTS(SELECT owner_id FROM public.media_receive_ownership "
            "GROUP BY owner_id HAVING count(*)>8)"))
    return totals


async def _reservation(fixture, intent):
    async with fixture.admin.connect() as connection:
        return (await connection.execute(sa.text("SELECT u.state,u.version,u.intent_expires_at,u.payload_expires_at,"
            "r.lease_id,r.generation,r.acquired_at,r.deadline,l.payload_reserved,l.payload_retained,"
            "l.metadata_reserved,l.metadata_retained,"
            "(SELECT count(*) FROM public.media_blobs WHERE upload_id=u.id) AS blobs,"
            "(SELECT count(*) FROM public.media_scan_jobs WHERE upload_id=u.id) AS jobs "
            "FROM public.media_uploads u JOIN public.media_receive_controls r ON r.upload_id=u.id "
            "JOIN public.media_storage_allocations l ON l.upload_id=u.id WHERE u.id=:upload"),
            {"upload": intent.upload})).one()


def _commit_values(case, intent, lease):
    ring = MediaKeyRing("synthetic_process", {"synthetic_process": b"P" * 32})
    bound = MediaBlobBinding(case["tenant"], case["account"], case["conversation"], intent.upload,
        intent.blob, DIGEST, len(DATA), "text/plain")
    encrypted = seal_blob(bound, DATA, ring)
    values = {"upload": intent.upload, "lease": lease[0], "generation": lease[1], "length": len(DATA), "sha": DIGEST,
        **{name: getattr(encrypted, name) for name in ("ciphertext", "payload_nonce", "wrapped_dek", "wrap_nonce",
            "key_id", "aad_version", "wrap_version")}}
    return values, bound, ring


async def test_migration_preserves_old_authority_and_runtime_cannot_bypass_process_capabilities(process_scratch):
    fixture, case, owner = process_scratch, process_scratch.cases[0], process_scratch.owners[0]
    intent = await _intent(fixture, case)
    lease = (uuid4(), 1, {})
    commit, _, _ = _commit_values(case, intent, lease)
    for name, values in (("media_receive_claim", {"upload": intent.upload, "ticket": intent.ticket, "lease": lease[0]}),
            ("media_receive_release", {"upload": intent.upload, "lease": lease[0], "generation": 1}),
            ("media_bytes_commit", commit)):
        signature = "public." + name + "(" + ",".join(kind for _, kind in _CALLS[name]) + ")"
        async with fixture.runtime.connect() as connection:
            assert not await connection.scalar(sa.text("SELECT has_function_privilege(current_user,:signature,'EXECUTE')"),
                {"signature": signature})
        async with _tx(fixture.admin, supervisor=True) as session:
            assert not await session.scalar(sa.text("SELECT has_function_privilege(current_user,:signature,'EXECUTE')"),
                {"signature": signature})
        await _deny(fixture, lambda name=name, values=values: _call(fixture, case, name, **values), state="42501")
    async with fixture.runtime.connect() as connection:
        assert not await connection.scalar(sa.text("SELECT pg_has_role(current_user,:role,'MEMBER')"), {"role": _SUPERVISOR})
    for table in _PROCESS_TABLES:
        async with fixture.runtime.connect() as connection:
            assert not await connection.scalar(sa.text("SELECT has_table_privilege(current_user,:table,'SELECT')"), {"table": "public." + table})
        async def read(table=table):
            async with _tx(fixture.runtime) as session:
                await session.execute(sa.text("SELECT * FROM public." + table + " LIMIT 1"))
        await _deny(fixture, read, state="42501")
    for name, values in (("media_process_domain_activate", {"expected": fixture.domain, "new": uuid4()}),
            ("media_process_owner_register", {**owner.identity(), "verifier": hashlib.sha256(b"synthetic").digest()}),
            ("media_process_owner_mark_dead", {**owner.identity(), "exit_code": 259}),
            ("media_process_owner_discover", {"domain": fixture.domain, "owner": owner.capability.owner_id, "after": None, "maximum": 1}),
            ("media_process_receive_reap", {"domain": fixture.domain, "owner": owner.capability.owner_id,
                "upload": intent.upload, "lease": lease[0], "generation": 1}),
            ("media_process_owner_retire", {"domain": fixture.domain, "owner": owner.capability.owner_id})):
        signature = "public." + name + "(" + ",".join(kind for _, kind in _PROCESS_CALLS[name]) + ")"
        async with fixture.runtime.connect() as connection:
            assert not await connection.scalar(sa.text("SELECT has_function_privilege(current_user,:signature,'EXECUTE')"),
                {"signature": signature})
        async def invoke(name=name, values=values):
            async with _tx(fixture.runtime) as session:
                return await _rpc(session, name, **values)
        await _deny(fixture, invoke, state="42501")


async def test_owner_verification_rejects_wrong_secret_foreign_identity_and_dead_incarnation(process_scratch):
    fixture, owner = process_scratch, process_scratch.owners[0]
    async with _tx(fixture.runtime) as session:
        assert await verify_media_process_owner(session, owner.capability) is None
        assert await lock_media_process_owner(session, owner.capability) is None
        assert await _rpc(session, "media_process_owner_verify", **owner.auth()) == {"verified": True}
    for change, state, code in (({"secret": "00" * 32}, "42501", "media_process_owner_invalid"),
            ({"owner": fixture.owners[1].capability.owner_id}, "42501", "media_process_owner_invalid"),
            ({"domain": uuid4()}, "23514", "media_process_domain_inactive")):
        async def verify(change=change):
            async with _tx(fixture.runtime) as session:
                return await _rpc(session, "media_process_owner_verify", **{**owner.auth(), **change})
        await _deny(fixture, verify, state=state, primary=code)
    await _deny(fixture, lambda: _supervisor(fixture, "media_process_owner_mark_dead",
        **{**owner.identity(), "birth": owner.birth + 1}, exit_code=259),
        state="42501", primary="media_process_death_scope")
    assert await _mark_dead(fixture, owner) == {"marked": True}
    async def dead_verify():
        async with _tx(fixture.runtime) as session:
            return await _rpc(session, "media_process_owner_verify", **owner.auth())
    await _deny(fixture, dead_verify, state="42501", primary="media_process_owner_invalid")


async def test_binding_release_retry_generation_and_stale_controller_are_exact(process_scratch):
    fixture, case = process_scratch, process_scratch.cases[0]
    owner, other = fixture.owners
    intent = await _intent(fixture, case)
    held = await _claim_owned(fixture, owner, case, intent)
    await _audit(fixture)
    before = await _evidence(fixture)
    assert await _release_owned(fixture, other, case, intent, held) == {"released": False}
    assert await _evidence(fixture) == before
    assert await _release_owned(fixture, owner, case, intent, held) == {"released": True}
    newer = await _claim_owned(fixture, other, case, intent)
    assert newer[1] == held[1] + 1 and newer[0] != held[0]
    before = await _evidence(fixture)
    assert await _release_owned(fixture, owner, case, intent, held) == {"released": False}
    assert await _evidence(fixture) == before
    assert await _release_owned(fixture, other, case, intent, newer) == {"released": True}
    assert all(value[7] == 0 for value in (await _audit(fixture)).values())


async def test_global_two_survives_new_owner_until_exact_dead_owner_reap(process_scratch):
    fixture = process_scratch
    first, second, third = fixture.cases
    one, two = fixture.owners
    replacement = await _register(fixture)
    intents = [await _intent(fixture, case) for case in (first, second, third)]
    held1 = await _claim_owned(fixture, one, first, intents[0])
    held2 = await _claim_owned(fixture, two, second, intents[1])
    await _deny(fixture, lambda: _claim_owned(fixture, replacement, third, intents[2]),
        state="23514", primary="media_receive_limit")
    await _deny(fixture, lambda: _reap(fixture, one, intents[0], held1),
        state="42501", primary="media_process_not_dead")
    original = await _reservation(fixture, intents[0])
    assert await _mark_dead(fixture, one) == {"marked": True}
    assert sum(value[7] for value in (await _audit(fixture)).values()) == 2
    await _deny(fixture, lambda: _claim_owned(fixture, replacement, third, intents[2]),
        state="23514", primary="media_receive_limit")
    discovery = await _supervisor(fixture, "media_process_owner_discover", domain=fixture.domain,
        owner=one.capability.owner_id, after=None, maximum=1)
    assert discovery == {"items": [{"upload_id": str(intents[0].upload), "lease_id": str(held1[0]), "generation": held1[1]}]}
    assert await _reap(fixture, one, intents[0], (uuid4(), held1[1], {})) == {"released": False}
    assert await _reap(fixture, one, intents[0], held1) == {"released": True}
    assert await _reservation(fixture, intents[0]) == original
    before = await _evidence(fixture)
    assert await _reap(fixture, one, intents[0], held1) == {"released": False}
    assert await _evidence(fixture) == before
    retry = await _claim_owned(fixture, replacement, first, intents[0])
    assert retry[1] == held1[1] + 1
    await _deny(fixture, lambda: _claim_owned(fixture, replacement, third, intents[2]),
        state="23514", primary="media_receive_limit")
    before = await _evidence(fixture)
    assert await _reap(fixture, one, intents[0], held1) == {"released": False}
    assert await _evidence(fixture) == before
    assert await _release_owned(fixture, replacement, first, intents[0], retry) == {"released": True}
    assert await _release_owned(fixture, two, second, intents[1], held2) == {"released": True}
    assert all(value[7] == 0 for value in (await _audit(fixture)).values())


async def test_committed_replay_does_not_recreate_ownership_or_replace_ciphertext(process_scratch):
    fixture, case = process_scratch, process_scratch.cases[0]
    owner = fixture.owners[0]
    intent = await _intent(fixture, case)
    held = await _claim_owned(fixture, owner, case, intent)
    values, binding, ring = _commit_values(case, intent, held)
    committed = await _runtime(fixture, owner, "media_process_bytes_commit", case=case, **values)
    assert committed["state"] == "quarantined"
    async with fixture.admin.connect() as connection:
        stored = (await connection.execute(sa.select(media.blobs).where(media.blobs.c.upload_id == intent.upload))).mappings().one()
        assert await connection.scalar(sa.text("SELECT count(*) FROM public.media_receive_ownership WHERE upload_id=:upload"),
            {"upload": intent.upload}) == 0
    encrypted = EncryptedMediaBlob(stored["key_id"], bytes(stored["payload_nonce"]), bytes(stored["ciphertext"]),
        bytes(stored["wrapped_dek"]), bytes(stored["wrap_nonce"]), stored["aad_version"], stored["wrap_version"])
    assert open_blob(binding, encrypted, ring) == DATA
    before = await _evidence(fixture)
    replacement, _, _ = _commit_values(case, intent, held)
    assert await _runtime(fixture, owner, "media_process_bytes_commit", case=case, **replacement) == committed
    assert await _call(fixture, case, "media_commit_replay", upload=intent.upload, length=len(DATA), sha=DIGEST) == committed
    assert await _evidence(fixture) == before
    assert all(value[7] == 0 for value in (await _audit(fixture)).values())


async def test_per_owner_eight_is_concurrent_and_release_restores_capacity(process_scratch):
    fixture, base, owner = process_scratch, process_scratch.cases[0], process_scratch.owners[0]
    cases = []
    async with AsyncSession(fixture.admin) as session, session.begin():
        now = await session.scalar(sa.select(sa.func.clock_timestamp()))
        for index in range(5):
            identifier = uuid4()
            await session.execute(identity.sessions.insert().values(id=identifier, user_id=fixture.user,
                verifier=hashlib.sha256(identifier.bytes).hexdigest(), csrf_verifier="e" * 64,
                created_at=now, last_seen_at=now, expires_at=now + timedelta(hours=1), mfa_verified=True))
            cases.append({**base, "actor": {**base["actor"], "session_id": str(identifier), "authenticated_at_us": _us(now)}})
    attempts = [cases[index // 2] for index in range(9)]
    intents = [await _intent(fixture, case) for case in attempts]
    held = [await _claim_owned(fixture, owner, attempts[index], intents[index]) for index in range(8)]
    await _audit(fixture)
    await _deny(fixture, lambda: _claim_owned(fixture, owner, attempts[8], intents[8]),
        state="23514", primary="media_process_receive_capacity")
    assert await _release_owned(fixture, owner, attempts[0], intents[0], held[0]) == {"released": True}
    ninth = await _claim_owned(fixture, owner, attempts[8], intents[8])
    for index in range(1, 8):
        assert await _release_owned(fixture, owner, attempts[index], intents[index], held[index]) == {"released": True}
    assert await _release_owned(fixture, owner, attempts[8], intents[8], ninth) == {"released": True}
    assert all(value[7] == 0 for value in (await _audit(fixture)).values())


async def test_forward_cutover_refuses_legacy_held_claim_without_inventing_an_owner(quarantine_scratch):
    fixture, case = quarantine_scratch, quarantine_scratch.cases[0]
    intent = await _intent(fixture, case)
    lease = await _claim(fixture, case, intent)
    before = await _evidence(fixture)
    with pytest.raises(RuntimeError, match="^media_process_legacy_held$"):
        await _upgrade(fixture)
    assert await _evidence(fixture) == before
    async with fixture.admin.connect() as connection:
        assert await connection.scalar(sa.text("SELECT version_num FROM public.alembic_version")) == "0029"
        assert await connection.scalar(sa.text("SELECT to_regclass('public.media_receive_ownership')")) is None
    assert await _release(fixture, case, intent, lease) == {"released": True}


async def test_forward_cutover_refuses_a_genuine_checked_out_runtime_backend(quarantine_scratch):
    fixture = quarantine_scratch
    connection = await fixture.runtime.connect()
    try:
        backend = await connection.scalar(sa.text("SELECT pg_backend_pid()"))
        assert type(backend) is int and backend > 0
        before = await _evidence(fixture)
        assert len(before) == 95 and "alembic_version" in before
        # dispose() closes idle pools, not this explicitly checked-out backend.
        with pytest.raises(RuntimeError, match="^media_process_runtime_sessions_active$"):
            await _upgrade(fixture)
        assert not connection.closed
        assert await connection.scalar(sa.text("SELECT pg_backend_pid()")) == backend
        assert await _evidence(fixture) == before
        async with fixture.admin.connect() as admin:
            assert await admin.scalar(sa.text("SELECT version_num FROM public.alembic_version")) == "0029"
            for table in _PROCESS_TABLES:
                assert await admin.scalar(sa.text("SELECT to_regclass(:table)"), {"table": "public." + table}) is None
            assert await admin.scalar(sa.text("SELECT count(*) FROM pg_proc WHERE pronamespace='public'::regnamespace "
                "AND proname LIKE 'media_process_%'")) == 0
    finally:
        # Terminate only this owned connection's physical driver connection;
        # it belongs to the old pool that _upgrade has already disposed.
        await connection.invalidate()
        await connection.close()


async def test_mutating_capabilities_require_actual_read_committed_without_state_changes(process_scratch):
    fixture = process_scratch
    alive, dead = fixture.owners
    first, second = fixture.cases[:2]
    intent1, intent2 = await _intent(fixture, first), await _intent(fixture, second)
    held1 = await _claim_owned(fixture, alive, first, intent1)
    held2 = await _claim_owned(fixture, dead, second, intent2)
    assert await _mark_dead(fixture, dead) == {"marked": True}
    new_intent = await _intent(fixture, first)
    commit, _, _ = _commit_values(first, intent1, held1)
    runtime_calls = (
        ("media_process_owner_lock", alive.auth()),
        ("media_process_receive_claim", {**alive.auth(), **_scope(first), "upload": new_intent.upload,
            "ticket": new_intent.ticket, "lease": uuid4()}),
        ("media_process_receive_release", {**alive.auth(), **_scope(first), "upload": intent1.upload,
            "lease": held1[0], "generation": held1[1]}),
        ("media_process_bytes_commit", {**alive.auth(), **_scope(first), **commit}),
    )
    for name, values in runtime_calls:
        async def invoke(name=name, values=values):
            async with _tx(fixture.runtime, tenant=first["tenant"], repeatable_read=True) as session:
                assert await session.scalar(sa.text("SHOW transaction_isolation")) == "repeatable read"
                return await _rpc(session, name, **values)
        await _deny(fixture, invoke, state="23514", primary="media_process_isolation")
    proposed = RegisteredOwner(MediaProcessOwner(fixture.domain, uuid4(), b"N" * 32),
        fixture.supervisor, fixture.host, 2000, 20_000_000)
    supervisor_calls = (
        ("media_process_domain_activate", {"expected": fixture.domain, "new": uuid4()}),
        ("media_process_owner_register", {**proposed.identity(), "verifier": hashlib.sha256(b"N" * 32).digest()}),
        ("media_process_owner_mark_dead", {**alive.identity(), "exit_code": 259}),
        ("media_process_owner_retire", {"domain": fixture.domain, "owner": dead.capability.owner_id}),
        ("media_process_receive_reap", {"domain": fixture.domain, "owner": dead.capability.owner_id,
            "upload": intent2.upload, "lease": held2[0], "generation": held2[1]}),
    )
    for name, values in supervisor_calls:
        async def invoke(name=name, values=values):
            async with _tx(fixture.admin, supervisor=True, repeatable_read=True) as session:
                assert await session.scalar(sa.text("SHOW transaction_isolation")) == "repeatable read"
                return await _rpc(session, name, **values)
        await _deny(fixture, invoke, state="23514", primary="media_process_isolation")
    async with _tx(fixture.runtime, repeatable_read=True) as session:
        assert await _rpc(session, "media_process_owner_verify", **alive.auth()) == {"verified": True}
    async with _tx(fixture.admin, supervisor=True, repeatable_read=True) as session:
        result = await _rpc(session, "media_process_owner_discover", domain=fixture.domain,
            owner=dead.capability.owner_id, after=None, maximum=1)
        assert result == {"items": [{"upload_id": str(intent2.upload), "lease_id": str(held2[0]), "generation": held2[1]}]}
    assert await _release_owned(fixture, alive, first, intent1, held1) == {"released": True}
    assert await _reap(fixture, dead, intent2, held2) == {"released": True}
    assert all(value[7] == 0 for value in (await _audit(fixture)).values())
