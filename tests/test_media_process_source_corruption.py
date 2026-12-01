"""Root-run committed0030 ownership corruption on fresh marked clones only.

Every case first runs the frozen paid-Inbox/AEAD/historical-source positive
gate. A privileged transaction then weakens only the necessary own-database
CHECK/PK/column shape and temporarily disables named process guards, commits
one bounded sidecar mutation, and restores those guard enable states before
commit. No global role/parameter capability or old source is changed. These
deliberately damaged schemas are never claimed to pass the catalogue validator.

The public source auditor must reject the committed rows in a new READ ONLY RR
snapshot without repairing them. All98 fingerprints stay exact except the one
explicitly corrupted sidecar. Only fixed stage/type diagnostics can escape.
SQL-only fixture attestations are synthetic, not native death, release,
readiness, encrypted restore or operational recovery evidence.
"""
from __future__ import annotations

import asyncio
import re

import pytest
import sqlalchemy as sa

from test_media_process_metadata import _snapshot
from test_media_process_source import (
    _positive_historical_source, approved_catalogue as approved_catalogue, auditor,
    process_scratch as process_scratch, quarantine_scratch as quarantine_scratch,
)


_DOMAIN = "media_process_domain"
_OWNERS = "media_process_owners"
_BINDINGS = "media_receive_ownership"
_CASES = (
    ("domain-shape", _DOMAIN, "media_process_source_domain"),
    ("owner-verifier-length", _OWNERS, "media_process_source_owner"),
    ("owner-driver", _OWNERS, "media_process_source_owner"),
    ("owner-native-fractional", _OWNERS, "media_process_source_owner"),
    ("binding-lease", _BINDINGS, "media_process_source_binding"),
    ("held-binding-missing", _BINDINGS, "media_process_source_binding"),
    ("binding-duplicate", _BINDINGS, "media_process_source_duplicate"),
    ("host-257-owners", _OWNERS, "media_process_source_capacity"),
)


async def _limits(connection):
    await connection.execute(sa.text("SET LOCAL statement_timeout='5s'"))
    await connection.execute(sa.text("SET LOCAL lock_timeout='1s'"))


async def _owned(connection, fixture):
    url = fixture.admin.url
    if (url.drivername != "postgresql+asyncpg" or url.host != "127.0.0.1" or url.port != 55432
            or url.query or url.database != fixture.database
            or re.fullmatch(r"mp_media_quarantine_[a-f0-9]{32}", fixture.database) is None):
        raise AssertionError("media_process_source_corruption_target_invalid")
    marker = (await connection.execute(sa.text("SELECT current_database(),shobj_description(oid,'pg_database') "
        "FROM pg_database WHERE datname=current_database()"))).one()
    if tuple(marker) != (fixture.database, fixture.marker):
        raise AssertionError("media_process_source_corruption_marker_changed")


async def _commit_corruption(fixture, defect, table):
    # Table/DDL identifiers come exclusively from this literal case set. The
    # marker is rechecked inside the exact transaction that commits the defect.
    assert (defect, table) in {(name, target) for name, target, _ in _CASES}
    owner = fixture.owners[1].capability.owner_id
    async with fixture.admin.begin() as connection:
        await _limits(connection)
        await _owned(connection, fixture)
        await connection.execute(sa.text("ALTER TABLE public." + table + " DISABLE TRIGGER media_process_protected_guard"))
        if table == _BINDINGS:
            await connection.execute(sa.text("ALTER TABLE public.media_receive_ownership DISABLE TRIGGER media_process_equal_guard"))
        if defect == "domain-shape":
            await connection.execute(sa.text("ALTER TABLE public.media_process_domain DROP CONSTRAINT ck_media_process_domain"))
            changed = await connection.execute(sa.text("UPDATE public.media_process_domain SET active=false WHERE singleton"))
        elif defect in {"owner-verifier-length", "owner-driver"}:
            await connection.execute(sa.text("ALTER TABLE public.media_process_owners DROP CONSTRAINT ck_media_process_owner"))
            assignment = "secret_verifier=decode('ab','hex')" if defect == "owner-verifier-length" else "driver='synthetic-invalid-driver'"
            changed = await connection.execute(sa.text("UPDATE public.media_process_owners SET " + assignment + " WHERE owner_id=:owner"),
                {"owner": owner})
        elif defect == "owner-native-fractional":
            # numeric(20,0) would round a fractional test value. Remove only its
            # typmod on this clone, then prove the stored fraction independently.
            await connection.execute(sa.text("ALTER TABLE public.media_process_owners ALTER COLUMN native_birth TYPE numeric"))
            changed = await connection.execute(sa.text("UPDATE public.media_process_owners SET native_birth=native_birth+0.5 "
                "WHERE owner_id=:owner"), {"owner": owner})
        elif defect == "binding-lease":
            changed = await connection.execute(sa.text("UPDATE public.media_receive_ownership "
                "SET lease_id='00000000-0000-4000-8000-000000000099'::uuid WHERE owner_id=:owner"), {"owner": owner})
        elif defect == "held-binding-missing":
            changed = await connection.execute(sa.text("DELETE FROM public.media_receive_ownership WHERE owner_id=:owner"),
                {"owner": owner})
        elif defect == "binding-duplicate":
            await connection.execute(sa.text("ALTER TABLE public.media_receive_ownership DROP CONSTRAINT media_receive_ownership_pkey"))
            changed = await connection.execute(sa.text("INSERT INTO public.media_receive_ownership "
                "SELECT * FROM public.media_receive_ownership WHERE owner_id=:owner"), {"owner": owner})
        else:
            assert defect == "host-257-owners"
            # The positive fixture has exactly2 owners on this host. All255
            # added rows satisfy the retained owner CHECK/FKs; only capacity is
            # invalid. These are synthetic rows, never native registrations.
            changed = await connection.execute(sa.text("""INSERT INTO public.media_process_owners
                (owner_id,domain_id,supervisor_id,supervisor_epoch,host_id,driver,native_pid,native_birth,
                 secret_verifier,registered_at,state,dead_at,exit_code)
                SELECT md5(CAST(:scope AS text)||'-source-host-'||batch.item::text)::uuid,
                    original.domain_id,original.supervisor_id,original.supervisor_epoch,original.host_id,
                    'windows-retained-v1',100000+batch.item,20000000+batch.item,
                    decode(repeat('ab',32),'hex'),clock_timestamp(),'alive',NULL,NULL
                FROM public.media_process_owners original CROSS JOIN generate_series(1,255) AS batch(item)
                WHERE original.owner_id=:owner"""), {"owner": owner, "scope": str(fixture.domain)})
        assert changed.rowcount == (255 if defect == "host-257-owners" else 1)
        # The binding FK is deferred. Drain its valid queued checks before
        # ALTER TABLE restores trigger states; the disabled equality guard did
        # not enqueue an integrity check for the deliberately damaged tuple.
        await connection.execute(sa.text("SET CONSTRAINTS ALL IMMEDIATE"))
        if table == _BINDINGS:
            await connection.execute(sa.text("ALTER TABLE public.media_receive_ownership ENABLE TRIGGER media_process_equal_guard"))
        await connection.execute(sa.text("ALTER TABLE public." + table + " ENABLE TRIGGER media_process_protected_guard"))
        # Exit acknowledges COMMIT before any damaged-state read/audit begins.


async def _witness(connection, fixture, defect):
    owner = fixture.owners[1].capability.owner_id
    parameters = {"owner": owner, "host": fixture.host}
    statements = {
        "domain-shape": "SELECT count(*)=1 AND bool_and(active IS FALSE AND domain_id IS NOT NULL AND activation_epoch>0) "
            "FROM public.media_process_domain",
        "owner-verifier-length": "SELECT count(*)=1 AND bool_and(octet_length(secret_verifier)=1) "
            "FROM public.media_process_owners WHERE owner_id=:owner",
        "owner-driver": "SELECT count(*)=1 AND bool_and(driver='synthetic-invalid-driver') "
            "FROM public.media_process_owners WHERE owner_id=:owner",
        "owner-native-fractional": "SELECT count(*)=1 AND bool_and(native_birth<>trunc(native_birth)) "
            "FROM public.media_process_owners WHERE owner_id=:owner",
        "binding-lease": "SELECT count(*)=1 AND bool_and(b.lease_id IS DISTINCT FROM r.lease_id AND r.state='held') "
            "FROM public.media_receive_ownership b JOIN public.media_receive_controls r ON r.upload_id=b.upload_id "
            "WHERE b.owner_id=:owner",
        "held-binding-missing": "SELECT (SELECT count(*) FROM public.media_receive_ownership)=0 "
            "AND (SELECT count(*) FROM public.media_receive_controls WHERE state='held')=1",
        "binding-duplicate": "SELECT count(*)=2 AND count(DISTINCT upload_id)=1 FROM public.media_receive_ownership",
        "host-257-owners": "SELECT count(*)=257 AND count(*) FILTER(WHERE host_id=:host)=257 "
            "FROM public.media_process_owners",
    }
    assert await connection.scalar(sa.text(statements[defect]), parameters) is True
    if defect == "owner-native-fractional":
        assert await connection.scalar(sa.text("SELECT format_type(a.atttypid,a.atttypmod)='numeric' "
            "FROM pg_attribute a WHERE a.attrelid='public.media_process_owners'::regclass "
            "AND a.attname='native_birth' AND NOT a.attisdropped")) is True
    # Only the named non-internal guards were disabled, and all are enabled
    # again before COMMIT. No global session_replication_role bypass is used.
    assert await connection.scalar(sa.text("SELECT count(*)=5 AND bool_and(t.tgenabled='O') FROM pg_trigger t "
        "JOIN pg_class c ON c.oid=t.tgrelid WHERE c.relnamespace='public'::regnamespace "
        "AND t.tgname IN('media_process_protected_guard','media_process_equal_guard') AND NOT t.tgisinternal")) is True


def _expected_delta(defect):
    return {"held-binding-missing": -1, "binding-duplicate": 1, "host-257-owners": 255}.get(defect, 0)


@pytest.mark.parametrize("defect,table,expected_code", _CASES, ids=[case[0] for case in _CASES])
async def test_actual_committed_owned_sidecar_corruption_is_rejected_without_source_repair(
        process_scratch, approved_catalogue, defect, table, expected_code):
    fixture, stage = process_scratch, "owned-target"
    try:
        async with asyncio.timeout(70):
            async with fixture.admin.connect() as connection:
                await _owned(connection, fixture)
            stage = "positive-historical-source"
            await _positive_historical_source(fixture)
            before = await _snapshot(fixture)
            assert before["head"] == "0030" and len(before["rows"]) == 98
            stage = "committed-sidecar-corruption"
            await _commit_corruption(fixture, defect, table)
            damaged = await _snapshot(fixture)
            assert damaged["head"] == before["head"] and set(damaged["rows"]) == set(before["rows"])
            assert {name for name in before["rows"] if before["rows"][name] != damaged["rows"][name]} == {table}
            assert damaged["rows"][table][0] == before["rows"][table][0] + _expected_delta(defect)
            stage = "independent-readonly-source-rejection"
            async with fixture.admin.connect() as connection, connection.begin():
                await connection.execute(sa.text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY"))
                await _limits(connection)
                await _owned(connection, fixture)
                await _witness(connection, fixture, defect)
                raw = await connection.get_raw_connection()
                driver = raw.driver_connection
                with pytest.raises(auditor.SourceValidationError) as error:
                    await auditor.verify_media_process_storage_resource_meter(driver, require_nonempty=True)
                assert type(error.value) is auditor.SourceValidationError and error.value.args == (expected_code,)
                assert error.value.__cause__ is None
                assert await driver.fetchval("SHOW transaction_read_only") == "on"
                assert await driver.fetchval("SHOW transaction_isolation") == "repeatable read"
                await _witness(connection, fixture, defect)
            stage = "damaged-state-preserved"
            assert await _snapshot(fixture) == damaged
    except asyncio.CancelledError:
        raise
    except Exception as error:
        # No SQL, identity, cookie, ciphertext, verifier or private source value
        # is interpolated. The fixture's finally drops only its marked clone.
        raise AssertionError("media_process_source_corruption_gate_failed:" + stage + ":" + type(error).__name__) from None
