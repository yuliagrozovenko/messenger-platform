"""Actual rollback-only SQL corruption, not trigger/FK or Python-copy evidence.

Two exclusively owned quarantine_scratch clones suffice for sixteen subcases.
Each valid-CHECK-shaped forgery uses the fixture administrator's LOCAL replica
mode only for its exact DML. Origin mode is restored before changing the SAME RR
transaction to READ ONLY and calling the unchanged public source checker.
No mutation is committed, no oracle is patched and no qualified source is edited.
Root qualified the RW-to-RO transition separately and alone executes this file.
The three-held case is SQL source/cache consistency, never physical receiver proof.
"""
from __future__ import annotations

import asyncio
import hashlib
import importlib.util
import json
import sys
from types import SimpleNamespace
from uuid import UUID, uuid4

import pytest
import sqlalchemy as sa

from messenger_platform_api import inbox_collaboration_models as ic, models as m
from test_billing_payment_migration import ROOT
from test_inbox_storage_authority_guards import (
    _archive_source, _insert_receipt, _label_receipt, _pay_receipt, _prepared_label,
)
from test_media_storage_checker import _seed_encrypted_commit, _seed_paid_inbox_label
from test_media_storage_quarantine import _claim, _intent, quarantine_scratch as _quarantine_fixture


def _load(path, name):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


scripts_path = str(ROOT/"scripts")
sys.path.insert(0, scripts_path)
try:
    checker = _load(ROOT/"scripts/media_storage_0029_check.py", "media_storage_sql_adversary_checker")
    backup = _load(ROOT/"scripts/backup_restore_check.py", "media_storage_sql_adversary_backup")
finally:
    sys.path.remove(scripts_path)

quarantine_scratch = _quarantine_fixture
ROLES = ("messenger_runtime", "messenger_identity", "messenger_billing_fake", "messenger_billing_ingress")


def _checks_enabled():
    if not __debug__:
        raise RuntimeError("media_sql_adversary_checks_disabled")


# Refuse optimized mode during collection, before pytest can construct the
# SQL-owning scratch fixture. Imports above perform no database operations.
_checks_enabled()


def _catalog_hash(value):
    # Catalogue definitions contain no row payload/cookie/key material. Only
    # digests may enter a failing preservation assertion.
    encoded = json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":"), default=str).encode()
    return hashlib.sha256(encoded).hexdigest()


async def _clean_evidence(fixture, *, require_nonempty):
    async with fixture.admin.connect() as connection, connection.begin():
        await connection.execute(sa.text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY"))
        raw = await connection.get_raw_connection()
        driver = raw.driver_connection
        assert driver.is_in_transaction(), "media_sql_adversary_clean_snapshot_missing"
        assert await driver.fetchval("SHOW transaction_isolation") == "repeatable read"
        assert await driver.fetchval("SHOW transaction_read_only") == "on"
        assert await driver.fetchval("SHOW session_replication_role") == "origin"
        assert await driver.fetchval("SELECT current_database()") == fixture.database
        assert await driver.fetchval("SELECT shobj_description(oid,'pg_database') FROM pg_database "
            "WHERE datname=current_database()") == fixture.marker
        counts = await backup.counts(driver)
        assert len(counts) == 95 and counts["alembic_version"] == 1, "media_sql_adversary_table_inventory"
        hashes = await backup.fingerprints(driver, counts)
        catalogues = {
            "storage": await checker.storage_protections(driver, ROLES),
            "payment": await backup.payment_protections(driver),
            "financial": await backup.financial_protections(driver),
            "collaboration": await backup.collaboration_protections(driver, ROLES),
            "realtime": await backup.realtime_protections(driver, ROLES),
        }
        assert all(value is not None for value in catalogues.values()), "media_sql_adversary_catalogue_missing"
        await backup.verify_collaboration_resource_meter(driver)
        audited = await checker.verify_media_storage_resource_meter(driver, require_nonempty=require_nonempty)
        assert audited["schema_head"] == "0029"
        return {"counts": counts, "hashes": hashes,
            "catalogues": {name: _catalog_hash(value) for name, value in catalogues.items()}}


def _subcase(name, code, *statements, witness=None):
    return SimpleNamespace(name=name, code=code, statements=statements, witness=witness)


async def _run_subcase(fixture, subcase, parameters, baseline, *, require_nonempty):
    _checks_enabled()
    connection = await fixture.admin.connect()
    transaction = await connection.begin()
    try:
        await connection.execute(sa.text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ"))
        await connection.execute(sa.text("SET LOCAL statement_timeout='5s'"))
        await connection.execute(sa.text("SET LOCAL lock_timeout='1s'"))
        await connection.execute(sa.text("SET LOCAL session_replication_role='replica'"))
        # No schema/role/ACL change: each statement is a fixed-source UPDATE or
        # DELETE, and every expected affected row must actually exist.
        for statement in subcase.statements:
            assert statement.startswith(("UPDATE public.", "DELETE FROM public.")), "media_sql_adversary_dml_kind"
            result = await connection.execute(sa.text(statement), parameters)
            assert result.rowcount == 1, "media_sql_adversary_dml_rowcount"
        await connection.execute(sa.text("SET LOCAL session_replication_role='origin'"))
        raw = await connection.get_raw_connection()
        driver = raw.driver_connection
        assert await driver.fetchval("SHOW session_replication_role") == "origin"
        await connection.execute(sa.text("SET TRANSACTION READ ONLY"))
        assert driver.is_in_transaction()
        assert await driver.fetchval("SHOW transaction_isolation") == "repeatable read"
        assert await driver.fetchval("SHOW transaction_read_only") == "on"
        if subcase.witness is not None:
            assert await connection.scalar(sa.text(subcase.witness), parameters) is True, "media_sql_adversary_witness"
        # DML/constraint/FK/GUC failures above are test failures, not successful
        # checker rejections. Only this exact public checker exception qualifies.
        with pytest.raises(checker.StorageValidationError) as error:
            await checker.verify_media_storage_resource_meter(driver, require_nonempty=require_nonempty)
        assert error.value.args == (subcase.code,), "media_sql_adversary_wrong_checker_code"
    finally:
        try:
            await transaction.rollback()
        finally:
            await connection.close()
        # This also runs on a failed subcase. All95 tables, revision row and all
        # five full catalogue captures must be exact after rollback, then both
        # independent public source audits must accept the restored baseline.
        assert await _clean_evidence(fixture, require_nonempty=require_nonempty) == baseline, subcase.name


def _media_subcases():
    return (
        _subcase("source-descriptor", "media_source_slot_canonical",
            "UPDATE public.media_uploads SET display_filename=display_filename||' changed' WHERE id=:committed"),
        _subcase("allocation-only", "media_source_allocation",
            "UPDATE public.media_storage_allocations SET payload_reserved=payload_reserved+1 WHERE upload_id=:pending"),
        _subcase("measurement-only", "media_source_allocation",
            "UPDATE public.media_storage_measurements SET payload_reserved=payload_reserved+1 WHERE upload_id=:pending"),
        _subcase("matching-allocation-measurement", "media_source_allocation",
            "UPDATE public.media_storage_allocations SET payload_reserved=payload_reserved+1 WHERE upload_id=:pending",
            "UPDATE public.media_storage_measurements SET payload_reserved=payload_reserved+1 WHERE upload_id=:pending"),
        _subcase("tenant-source-only", "media_tenant_source_totals",
            "UPDATE public.media_source_usage SET payload_reserved=payload_reserved+1 WHERE tenant_id=:tenant"),
        _subcase("tenant-charge-only", "media_tenant_source_totals",
            "UPDATE public.media_tenant_usage SET pending=pending+1 WHERE tenant_id=:tenant"),
        _subcase("matching-tenant-source-charge", "media_tenant_source_totals",
            "UPDATE public.media_source_usage SET pending=pending+1 WHERE tenant_id=:tenant",
            "UPDATE public.media_tenant_usage SET pending=pending+1 WHERE tenant_id=:tenant"),
        _subcase("matching-account-charge-measurement", "media_account_source_totals",
            "UPDATE public.media_account_usage SET pending=pending+1,measured_pending=measured_pending+1 "
            "WHERE tenant_id=:tenant AND account_id=:account"),
        _subcase("missing-both-media-tenant-meters", "media_tenant_source_totals",
            "DELETE FROM public.media_source_usage WHERE tenant_id=:tenant",
            "DELETE FROM public.media_tenant_usage WHERE tenant_id=:tenant",
            witness="SELECT EXISTS(SELECT 1 FROM public.media_uploads WHERE tenant_id=:tenant) "
                "AND NOT EXISTS(SELECT 1 FROM public.media_source_usage WHERE tenant_id=:tenant) "
                "AND NOT EXISTS(SELECT 1 FROM public.media_tenant_usage WHERE tenant_id=:tenant)"),
        _subcase("matching-global-session-counters", "media_session_source_totals",
            "UPDATE public.media_receive_sessions SET held=held-1,measured_held=measured_held-1 WHERE session_id=:session"),
        _subcase("three-held-across-tenants-vs-global-two", "media_session_source_totals",
            "UPDATE public.media_receive_controls r SET state='held',generation=1,lease_id=:lease,"
            "acquired_at=u.created_at+interval '1 second',deadline=u.created_at+interval '11 seconds' "
            "FROM public.media_uploads u WHERE r.upload_id=u.id AND r.upload_id=:third AND r.state='idle'",
            "UPDATE public.media_storage_allocations SET receives=receives+1 WHERE upload_id=:third",
            "UPDATE public.media_storage_measurements SET receives=receives+1 WHERE upload_id=:third",
            "UPDATE public.media_source_usage SET receives=receives+1 WHERE tenant_id=:tenant",
            "UPDATE public.media_tenant_usage SET receives=receives+1 WHERE tenant_id=:tenant",
            witness="SELECT (SELECT count(*) FROM public.media_receive_controls WHERE session_id=:session AND state='held')=3 "
                "AND (SELECT count(DISTINCT tenant_id) FROM public.media_receive_controls WHERE session_id=:session AND state='held')=2 "
                "AND EXISTS(SELECT 1 FROM public.media_receive_sessions WHERE session_id=:session AND held=2 AND measured_held=2)"),
    )


async def test_actual_media_sql_source_charge_and_global_held_corruption(quarantine_scratch):
    _checks_enabled()
    fixture = quarantine_scratch
    async with asyncio.timeout(90):
        committed = await _seed_encrypted_commit(fixture, fixture.cases[0])
        pending = await _intent(fixture, fixture.cases[0])
        other_tenant = await _intent(fixture, fixture.cases[1])
        third = await _intent(fixture, fixture.cases[2])
        await _claim(fixture, fixture.cases[0], pending)
        await _claim(fixture, fixture.cases[1], other_tenant)
        # Genuine claim limit is two globally. Only the corruption subcase mints
        # a third SQL-held control; no physical receive is ever started here.
        assert fixture.cases[0]["tenant"] != fixture.cases[1]["tenant"]
        assert fixture.cases[2]["tenant"] == fixture.cases[0]["tenant"]
        assert fixture.cases[2]["account"] != fixture.cases[0]["account"]
        parameters = {"committed": committed.upload, "pending": pending.upload, "third": third.upload,
            "tenant": fixture.cases[0]["tenant"], "account": fixture.cases[0]["account"],
            "session": fixture.session, "lease": uuid4()}
        baseline = await _clean_evidence(fixture, require_nonempty=True)
        assert baseline["counts"]["media_uploads"] == 4
        subcases = _media_subcases()
        assert len(subcases) == 11
        for subcase in subcases:
            await _run_subcase(fixture, subcase, parameters, baseline, require_nonempty=True)


async def _seed_terminal_label(fixture, case):
    # The create and first archive are different genuine top-level runtime
    # transactions with normal triggers, paid receipts and deferred checks.
    await _seed_paid_inbox_label(fixture, case)
    async with fixture.admin.connect() as connection:
        label = (await connection.execute(sa.select(ic.labels.c.id).where(
            ic.labels.c.tenant_id == case["tenant"], ic.labels.c.account_id == case["account"]))).scalar_one()
    actor = {"user_id": fixture.user, "id": UUID(case["actor"]["membership_id"]), "session": fixture.session}
    async with _prepared_label(fixture.runtime, case, actor, label) as session:
        now = await session.scalar(sa.select(sa.func.clock_timestamp()))
        await _archive_source(session, label, now)
        sequence = await session.scalar(sa.select(m.accounts.c.next_inbox_sequence).where(m.accounts.c.id == case["account"]))
        receipt = _label_receipt(case, actor, label, sequence=sequence+1, now=now)
        await _insert_receipt(session, receipt)
        await _pay_receipt(session, receipt)
        await session.execute(sa.text("SET CONSTRAINTS ALL IMMEDIATE"))
    return label, receipt["id"]


def _inbox_subcases():
    return (
        _subcase("inbox-canonical-byte-evidence", "media_inbox_canonical_bytes",
            "UPDATE public.inbox_changes SET retained_metadata_bytes=retained_metadata_bytes+1 WHERE id=:receipt"),
        _subcase("protected-charge-canonical-bytes", "media_inbox_receipt_binding",
            "UPDATE public.inbox_storage_receipt_charges SET canonical_bytes=canonical_bytes+1 WHERE receipt_id=:receipt"),
        _subcase("first-terminal-top-level-xid", "media_inbox_cleanup_binding",
            "UPDATE public.storage_cleanup_transitions SET transition_xid=transition_xid+1 "
            "WHERE tenant_id=:tenant AND family='label' AND object_id=:label"),
        _subcase("missing-protected-terminal-charge", "media_inbox_cleanup_binding",
            "DELETE FROM public.inbox_storage_receipt_charges WHERE receipt_id=:receipt"),
        _subcase("missing-both-inbox-cache-shadow", "media_inbox_missing_meter",
            "DELETE FROM public.inbox_resource_usage WHERE tenant_id=:tenant",
            "DELETE FROM public.media_resource_usage WHERE tenant_id=:tenant",
            witness="SELECT EXISTS(SELECT 1 FROM public.inbox_labels WHERE tenant_id=:tenant) "
                "AND NOT EXISTS(SELECT 1 FROM public.inbox_resource_usage WHERE tenant_id=:tenant) "
                "AND NOT EXISTS(SELECT 1 FROM public.media_resource_usage WHERE tenant_id=:tenant)"),
    )


async def test_actual_old_receipt_cleanup_and_missing_both_sql_corruption(quarantine_scratch):
    _checks_enabled()
    fixture, case = quarantine_scratch, quarantine_scratch.cases[0]
    async with asyncio.timeout(90):
        label, receipt = await _seed_terminal_label(fixture, case)
        baseline = await _clean_evidence(fixture, require_nonempty=False)
        assert baseline["counts"]["media_uploads"] == 0
        assert baseline["counts"]["storage_cleanup_transitions"] == 1
        parameters = {"tenant": case["tenant"], "label": label, "receipt": receipt}
        subcases = _inbox_subcases()
        assert len(subcases) == 5
        for subcase in subcases:
            await _run_subcase(fixture, subcase, parameters, baseline, require_nonempty=False)
