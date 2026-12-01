"""Root-run0030 source audit seams and one real historical-source snapshot.

The real gate requires genuinely approved independent catalogue literals. This
module never sets approval True, rewrites a timestamp, disables a trigger or
forges live ownership rows. SQL-only dead attestations below are synthetic;
there is no physical receiver, native death proof or restore/readiness claim.
Scripted ownership answers and copied media projections are explicitly weaker
than actual committed-corruption/DDL adversaries, which remain a separate gate.
"""
from __future__ import annotations

import asyncio
from copy import deepcopy
import hashlib
import importlib.util
import sys
from uuid import UUID

import pytest
import sqlalchemy as sa

from messenger_platform_api import identity_models as identity, inbox_collaboration_models as inbox, models
from messenger_platform_api.media_blob_crypto import EncryptedMediaBlob, open_blob
from test_billing_payment_migration import ROOT
from test_inbox_storage_authority_guards import (
    _archive_source, _insert_receipt, _label_receipt, _pay_receipt, _prepared_label,
)
from test_media_process_metadata import _snapshot
from test_media_process_storage import (
    _claim_owned, _commit_values, _mark_dead, _runtime,
    process_scratch as process_scratch, quarantine_scratch as quarantine_scratch,
)
from test_media_storage_checker import (
    _SOURCE_CASES, _decoded, _digest, _mutate_source, _no_private_fields, _seed_paid_inbox_label,
    backup,
)
from test_media_storage_quarantine import DATA, DIGEST, _intent


_scripts = str(ROOT / "scripts")
sys.path.insert(0, _scripts)
try:
    _spec = importlib.util.spec_from_file_location("_media_process_source_tests", ROOT / "scripts/media_process_0030_source.py")
    auditor = importlib.util.module_from_spec(_spec)
    _spec.loader.exec_module(auditor)
finally:
    sys.path.remove(_scripts)

PRIVATE = "synthetic_source_private_error_must_not_escape"
_TENANT = UUID("0c92e7f4-f57e-431e-91a2-ae44efece090")
_UPLOADS = (UUID(int=101), UUID(int=102), UUID(int=103))


@pytest.fixture
def approved_catalogue():
    # This assertion intentionally fails until root approves the actual captured
    # literal catalogue. Approval is never mocked True to make a test pass.
    assert auditor.catalog.PINS_APPROVED is True, "Independent root-approved0030 catalogue is required"


class _ScriptedConnection:
    """Protocol/error-channel evidence only, never a PostgreSQL predicate oracle."""

    def __init__(self, *, active=True, isolation="repeatable read", readonly="on", heads=None):
        self.active, self.isolation, self.readonly = active, isolation, readonly
        self.heads = [{"version_num": "0030"}] if heads is None else heads
        self.calls, self.answers, self.pages = [], {}, []
        self.counts = {"owners": 0, "bindings": 0}

    def is_in_transaction(self):
        return self.active

    def _answer(self, statement, default):
        value = self.answers.get(statement, default)
        if isinstance(value, BaseException):
            raise value
        return value

    async def fetchval(self, statement):
        self.calls.append(("fetchval", statement))
        if statement == "SHOW transaction_isolation":
            return self._answer(statement, self.isolation)
        if statement == "SHOW transaction_read_only":
            return self._answer(statement, self.readonly)
        if statement == auditor._DOMAIN_VALID:
            return self._answer(statement, True)
        assert statement in {query for query, _ in auditor._OWNERSHIP_CHECKS} | {
            query for query, _ in auditor._INBOX_BINDINGS}, "unexpected_source_query"
        return self._answer(statement, False)

    async def fetch(self, statement, *parameters):
        self.calls.append(("fetch", statement, parameters))
        if statement == "SELECT version_num FROM public.alembic_version":
            return self._answer(statement, self.heads)
        if statement == auditor.legacy._SOURCE_PAGE:
            return self.pages.pop(0) if self.pages else []
        assert "FROM public.media_metadata_slots" in statement
        assert len(parameters) == 1 and type(parameters[0]) is UUID
        return []

    async def fetchrow(self, statement):
        self.calls.append(("fetchrow", statement))
        assert "AS owners" in statement and "AS bindings" in statement
        return self.counts


@pytest.fixture
def pipeline(monkeypatch, approved_catalogue):
    events = []

    def object_check(row, slots):
        events.append(("object", _decoded(row["upload"])["id"], slots))

    async def aggregate_check(connection):
        events.append(("aggregates",))

    def forbidden(*args, **kwargs):
        raise AssertionError("old_head29_wrapper_was_called")

    monkeypatch.setattr(auditor.legacy, "_verify_object", object_check)
    monkeypatch.setattr(auditor.legacy, "_verify_aggregates", aggregate_check)
    for name in ("_require_source_snapshot", "verify_media_storage_resource_meter", "verify_inbox_storage_bindings_0029"):
        monkeypatch.setattr(auditor.legacy, name, forbidden)
    return events


def _row(upload):
    return {"upload": {"tenant_id": str(_TENANT), "id": str(upload)}}


async def _reject(connection, code, *, callback=None, **options):
    callback = callback or auditor.verify_media_process_storage_resource_meter
    with pytest.raises(auditor.SourceValidationError) as error:
        await callback(connection, **options)
    assert error.value.args == (code,)
    assert PRIVATE not in str(error.value)
    return error.value


@pytest.mark.parametrize("callback", [auditor.verify_media_process_storage_resource_meter,
    auditor.verify_inbox_storage_bindings_0030], ids=["media", "inbox"])
async def test_pure_unapproved_catalogue_is_rejected_before_any_sql(monkeypatch, callback):
    monkeypatch.setattr(auditor.catalog, "PINS_APPROVED", False)
    connection = _ScriptedConnection()
    await _reject(connection, "media_process_catalog_pins_not_approved", callback=callback)
    assert not connection.calls


@pytest.mark.parametrize("invalid", [None, 1, "true"])
async def test_pure_invalid_nonempty_argument_has_no_sql_or_approval_bypass(invalid):
    connection = _ScriptedConnection()
    await _reject(connection, "media_process_audit_arguments_invalid", require_nonempty=invalid)
    assert not connection.calls


@pytest.mark.parametrize("settings,code", [
    ({"active": False}, "media_process_audit_snapshot_required"),
    ({"isolation": "read committed"}, "media_process_audit_snapshot_required"),
    ({"readonly": "off"}, "media_process_audit_snapshot_required"),
    ({"heads": []}, "media_process_audit_schema_head"),
    ({"heads": [{"version_num": "0029"}]}, "media_process_audit_schema_head"),
    ({"heads": [{"version_num": "0031"}]}, "media_process_audit_schema_head"),
    ({"heads": [{"version_num": "0030"}, {"version_num": "0030"}]}, "media_process_audit_schema_head"),
])
async def test_pure_snapshot_and_single_exact_head_are_required_before_source_reads(approved_catalogue, settings, code):
    connection = _ScriptedConnection(**settings)
    await _reject(connection, code)
    assert not any(call[1] == auditor._DOMAIN_VALID for call in connection.calls)


@pytest.mark.parametrize("isolation", ["repeatable read", "serializable"])
async def test_pure_snapshot_pipeline_pages_monotonically_and_never_calls_old_head_wrappers(pipeline, isolation):
    connection = _ScriptedConnection(isolation=isolation)
    connection.counts = {"owners": 2, "bindings": 1}
    connection.pages = [[_row(_UPLOADS[0]), _row(_UPLOADS[1])], [_row(_UPLOADS[2])], []]
    result = await auditor.verify_media_process_storage_resource_meter(connection, require_nonempty=True)
    assert result == {"schema_head": "0030", "objects_checked": 3, "canonical_policy": 1,
        "process_owners_checked": 2, "receive_bindings_checked": 1, "recovery_domains_checked": 1}
    assert pipeline == [("object", str(upload), []) for upload in _UPLOADS] + [("aggregates",)]
    pages = [call[2] for call in connection.calls if call[1] == auditor.legacy._SOURCE_PAGE]
    assert pages == [(None, None), (_TENANT, _UPLOADS[1]), (_TENANT, _UPLOADS[2])]
    assert all(type(value) in {int, str} for value in result.values())


@pytest.mark.parametrize("invalid", [False, None, 1], ids=["false", "null", "integer"])
async def test_pure_domain_result_requires_literal_true_before_other_sources(approved_catalogue, invalid):
    connection = _ScriptedConnection()
    connection.answers[auditor._DOMAIN_VALID] = invalid
    await _reject(connection, "media_process_source_domain")
    assert connection.calls[-1] == ("fetchval", auditor._DOMAIN_VALID)


@pytest.mark.parametrize("query,code", auditor._OWNERSHIP_CHECKS,
    ids=["duplicate", "owner", "capacity", "binding"])
@pytest.mark.parametrize("invalid", [True, None, 0], ids=["defect", "null", "integer"])
async def test_pure_ownership_result_channels_fail_closed_without_claiming_sql_predicate_coverage(
        approved_catalogue, query, code, invalid):
    connection = _ScriptedConnection()
    connection.answers[query] = invalid
    await _reject(connection, code)
    assert connection.calls[-1] == ("fetchval", query)
    assert not any(call[0] == "fetchrow" for call in connection.calls)


@pytest.mark.parametrize("counts", [None, {"owners": -1, "bindings": 0}, {"owners": True, "bindings": 0},
    {"owners": 4097, "bindings": 0}, {"owners": 1, "bindings": 32769}])
async def test_pure_counts_return_only_bounded_exact_integers(approved_catalogue, counts):
    connection = _ScriptedConnection()
    connection.counts = counts
    await _reject(connection, "media_process_source_counts")


@pytest.mark.parametrize("query,code", auditor._INBOX_BINDINGS, ids=["canonical", "receipt", "first-cleanup"])
async def test_pure_inbox_query_error_channels_use_new_head_and_fixed_codes(approved_catalogue, query, code):
    connection = _ScriptedConnection()
    connection.answers[query] = True
    await _reject(connection, code, callback=auditor.verify_inbox_storage_bindings_0030)
    assert connection.calls[-1] == ("fetchval", query)


@pytest.mark.parametrize("kind", ["duplicate", "repeated-page", "oversized-page"])
async def test_pure_source_page_bounds_and_progress_prevent_repeated_or_unbounded_walks(pipeline, kind):
    connection = _ScriptedConnection()
    if kind == "oversized-page":
        connection.pages = [[_row(UUID(int=index + 1)) for index in range(101)]]
    elif kind == "duplicate":
        connection.pages = [[_row(_UPLOADS[0]), _row(_UPLOADS[0])]]
    else:
        connection.pages = [[_row(_UPLOADS[0])], [_row(_UPLOADS[0])]]
    await _reject(connection, "media_process_media_source_page")
    assert ("aggregates",) not in pipeline


async def test_pure_nonempty_is_a_media_object_gate_and_does_not_repair_empty_sources(pipeline):
    connection = _ScriptedConnection()
    await _reject(connection, "media_process_audit_nonempty_required", require_nonempty=True)
    assert pipeline == [("aggregates",)]


@pytest.mark.parametrize("kind", ["timeout", "cancellation"])
async def test_pure_original_timeout_and_cancellation_are_not_translated_or_restarted(approved_catalogue, kind):
    connection = _ScriptedConnection()
    failure = TimeoutError(PRIVATE) if kind == "timeout" else asyncio.CancelledError(PRIVATE)
    connection.answers[auditor._DOMAIN_VALID] = failure
    with pytest.raises(type(failure)) as error:
        await auditor.verify_media_process_storage_resource_meter(connection)
    assert error.value is failure


@pytest.mark.parametrize("kind", ["database", "json", "old-source"])
async def test_pure_private_database_conversion_and_legacy_errors_have_fixed_public_channels(pipeline, monkeypatch, kind):
    connection = _ScriptedConnection()
    code = "media_process_source_unavailable"
    if kind == "database":
        connection.answers[auditor._DOMAIN_VALID] = RuntimeError(PRIVATE)
    elif kind == "json":
        connection.pages = [[{"upload": PRIVATE}]]
        code = "media_process_media_source_shape"
    else:
        def failure(row, slots):
            raise auditor.legacy.StorageValidationError(PRIVATE)

        monkeypatch.setattr(auditor.legacy, "_verify_object", failure)
        connection.pages = [[_row(_UPLOADS[0])]]
        code = "media_process_legacy_source_invalid"
    error = await _reject(connection, code)
    assert error.__cause__ is None and error.__suppress_context__


class _SafeProjectionCopy:
    """Change only copied sanitized media evidence; ownership predicates stay live."""

    def __init__(self, driver, upload, row, slots):
        self.driver, self.upload, self.row, self.slots = driver, upload, row, slots

    def is_in_transaction(self):
        return self.driver.is_in_transaction()

    async def fetchval(self, statement):
        return await self.driver.fetchval(statement)

    async def fetchrow(self, statement):
        return await self.driver.fetchrow(statement)

    async def fetch(self, statement, *parameters):
        if "FROM public.media_metadata_slots" in statement and parameters == (self.upload,):
            return deepcopy(self.slots)
        rows = await self.driver.fetch(statement, *parameters)
        if statement == auditor.legacy._SOURCE_PAGE:
            return [deepcopy(self.row) if _decoded(row["upload"])["id"] == str(self.upload) else row for row in rows]
        return rows


async def _seed_paid_archive(fixture, case):
    await _seed_paid_inbox_label(fixture, case)
    actor = {"user_id": fixture.user, "id": UUID(case["actor"]["membership_id"]), "session": fixture.session}
    async with fixture.admin.connect() as connection:
        label = await connection.scalar(sa.select(inbox.labels.c.id).where(inbox.labels.c.tenant_id == case["tenant"]))
    assert label is not None
    async with _prepared_label(fixture.runtime, case, actor, label) as session:
        now = await session.scalar(sa.select(sa.func.clock_timestamp()))
        await _archive_source(session, label, now)
        sequence = await session.scalar(sa.select(models.accounts.c.next_inbox_sequence).where(
            models.accounts.c.tenant_id == case["tenant"], models.accounts.c.id == case["account"]))
        receipt = _label_receipt(case, actor, label, sequence=sequence + 1, now=now)
        await _insert_receipt(session, receipt)
        await _pay_receipt(session, receipt)


async def _positive_historical_source(fixture):
    committed_case, held_case, _ = fixture.cases
    committed_owner, dead_owner = fixture.owners
    await _seed_paid_archive(fixture, committed_case)
    committed = await _intent(fixture, committed_case)
    lease = await _claim_owned(fixture, committed_owner, committed_case, committed)
    values, binding, ring = _commit_values(committed_case, committed, lease)
    result = await _runtime(fixture, committed_owner, "media_process_bytes_commit", case=committed_case, **values)
    assert result["state"] == "quarantined"
    async with fixture.admin.connect() as connection:
        stored = (await connection.execute(sa.text("SELECT key_id,payload_nonce,ciphertext,wrapped_dek,wrap_nonce,"
            "aad_version,wrap_version FROM public.media_blobs WHERE upload_id=:upload"),
            {"upload": committed.upload})).one()
    envelope = EncryptedMediaBlob(stored.key_id, bytes(stored.payload_nonce), bytes(stored.ciphertext),
        bytes(stored.wrapped_dek), bytes(stored.wrap_nonce), stored.aad_version, stored.wrap_version)
    assert hashlib.sha256(open_blob(binding, envelope, ring)).hexdigest() == DIGEST
    assert len(DATA) > 0
    pending = await _intent(fixture, held_case)
    held = await _claim_owned(fixture, dead_owner, held_case, pending)
    assert await _mark_dead(fixture, dead_owner) == {"marked": True}  # Synthetic SQL, never native evidence.
    async with fixture.admin.begin() as connection:
        await connection.execute(models.memberships.update().where(
            models.memberships.c.id == UUID(held_case["actor"]["membership_id"]))
            .values(revoked_at=sa.func.clock_timestamp()))
        await connection.execute(identity.sessions.update().where(identity.sessions.c.id == fixture.session)
            .values(revoked_at=sa.func.clock_timestamp()))

    # Elapse the actual stored lease without modifying timestamps, clocks,
    # triggers, counters or the binding. No physical receiver exists here.
    async with asyncio.timeout(20), fixture.admin.connect() as connection, connection.begin():
        await connection.execute(sa.text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY"))
        await connection.execute(sa.text("SET LOCAL statement_timeout='5000ms'"))
        await connection.execute(sa.text("SET LOCAL lock_timeout='1000ms'"))
        remaining = await connection.scalar(sa.text("SELECT greatest(0,extract(epoch FROM(deadline-clock_timestamp()))) "
            "FROM public.media_receive_controls WHERE upload_id=:upload"), {"upload": pending.upload})
        assert remaining is not None and 0 <= remaining <= 15
        await asyncio.sleep(float(remaining) + 0.04)
        assert await connection.scalar(sa.text("SELECT clock_timestamp()>deadline FROM public.media_receive_controls "
            "WHERE upload_id=:upload"), {"upload": pending.upload}) is True

    before = await _snapshot(fixture)
    assert before["head"] == "0030" and len(before["rows"]) == 98
    async with fixture.admin.connect() as connection, connection.begin():
        await connection.execute(sa.text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY"))
        await connection.execute(sa.text("SET LOCAL statement_timeout='5000ms'"))
        await connection.execute(sa.text("SET LOCAL lock_timeout='1000ms'"))
        raw = await connection.get_raw_connection()
        driver = raw.driver_connection
        historical = await driver.fetchrow("""SELECT o.state AS owner_state,r.state AS receive_state,r.lease_id,r.generation,
            clock_timestamp()>r.deadline AS elapsed,m.revoked_at IS NOT NULL AS member_revoked,
            s.revoked_at IS NOT NULL AS session_revoked
            FROM public.media_receive_ownership b JOIN public.media_process_owners o ON o.owner_id=b.owner_id
            JOIN public.media_receive_controls r ON r.upload_id=b.upload_id
            JOIN public.memberships m ON m.id=b.membership_id AND m.tenant_id=b.tenant_id
            JOIN public.user_sessions s ON s.id=b.session_id AND s.user_id=b.user_id WHERE b.upload_id=$1""", pending.upload)
        assert tuple(historical) == ("dead", "held", held[0], held[1], True, True, True)
        for table in ("media_process_domain", "media_process_owners", "media_receive_ownership",
                "inbox_storage_births", "inbox_storage_receipt_charges", "storage_cleanup_transitions"):
            assert await driver.fetchval("SELECT count(*) FROM public." + table) > 0
        await backup.verify_collaboration_resource_meter(driver)
        expected = {"schema_head": "0030", "objects_checked": 2, "canonical_policy": 1,
            "process_owners_checked": 2, "receive_bindings_checked": 1, "recovery_domains_checked": 1}
        assert await auditor.verify_media_process_storage_resource_meter(driver, require_nonempty=True) == expected
        assert await auditor.verify_inbox_storage_bindings_0030(driver) is None
        captured = await driver.fetch(auditor.legacy._SOURCE_PAGE, None, None)
        selected = next(row for row in captured if _decoded(row["upload"])["id"] == str(committed.upload))
        json_fields = {"upload", "canonical_actor", "canonical_delete_actor", "admission", "allocation", "measurement",
            "receive", "blob", "job"}
        row = {name: _decoded(value) if name in json_fields else value for name, value in selected.items()}
        slots = [dict(value) for value in await driver.fetch("SELECT tenant_id::text,account_id::text,conversation_id::text,"
            "upload_id::text,slot,envelope,canonical_bytes FROM public.media_metadata_slots WHERE upload_id=$1 ORDER BY slot",
            committed.upload)]
        for slot in slots:
            slot["envelope"] = _decoded(slot["envelope"])
        _no_private_fields((row, slots))
        original = _digest((row, slots))
        for defect, _ in _SOURCE_CASES:
            changed_row, changed_slots = deepcopy((row, slots))
            _mutate_source(changed_row, changed_slots, defect)
            assert _digest((changed_row, changed_slots)) != original
            await _reject(_SafeProjectionCopy(driver, committed.upload, changed_row, changed_slots),
                "media_process_legacy_source_invalid", require_nonempty=True)
            assert _digest((row, slots)) == original
        assert await auditor.verify_media_process_storage_resource_meter(driver, require_nonempty=True) == expected
        assert await driver.fetchval("SHOW transaction_read_only") == "on"
        assert await driver.fetchval("SHOW transaction_isolation") == "repeatable read"
    assert await _snapshot(fixture) == before


async def test_actual_paid_inbox_encrypted_media_and_dead_elapsed_revoked_held_sources_remain_valid_without_recovery(
        process_scratch, approved_catalogue):
    try:
        await _positive_historical_source(process_scratch)
    except asyncio.CancelledError:
        raise
    except Exception:
        # Driver/projection/AEAD errors must not print a cookie, actor, body,
        # ciphertext, verifier or other private fixture data in pytest output.
        raise AssertionError("media_process_historical_source_gate_failed") from None
