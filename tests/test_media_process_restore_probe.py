"""Root-run0030 paid purge rollback: control seams plus one live owned clone.

Scripted connections qualify timer/transaction/error control only. The actual
case uses genuine approved literals, paid retained Inbox note/receipt, real AEAD,
and the frozen dead/held/elapsed/revoked historical fixture. A separate synthetic
session supplies the new note actor; the original revoked session and
all three ownership sidecars remain unchanged. No owner is attested or reaped.

The live probe's two physical purge results and protected-state checkpoints are
observed without replacing its SQL, direct0030 checker or full Inbox callback.
The final rollback preserves every98table fingerprint and catalogue. This is
not an encrypted-artifact restore or an operational/readiness qualification.
"""
from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
from datetime import timedelta
import hashlib
import importlib.util
import json
from pathlib import Path
import re
import sys
from types import SimpleNamespace
from uuid import UUID, uuid4

import asyncpg
import pytest
import sqlalchemy as sa

from messenger_platform_api import (
    conversation_models as conversations, identity_models as identity, inbox_collaboration_models as inbox, models,
)
from test_billing_payment_migration import _scope
from test_inbox_storage_authority_guards import _insert_receipt, _pay_receipt
from test_media_process_metadata import _settle_check, _snapshot
from test_media_process_source import _positive_historical_source, backup
from test_media_process_storage import (
    process_scratch as process_scratch, quarantine_scratch as quarantine_scratch,
)


ROOT = Path(__file__).resolve().parents[1]
ROLES = ("messenger_runtime", "messenger_identity", "messenger_billing_fake", "messenger_billing_ingress")
PRIVATE = "synthetic_probe_private_detail_must_not_escape"
_ADMIN = "synthetic_probe_admin"
_FIELDS = ("tenant_id", "account_id", "conversation_id", "actor_user_id", "actor_membership_id", "actor_session_id")
_REVISION = {field: UUID(int=200 + index) for index, field in enumerate(_FIELDS)}
_BASELINE = ((2, "a" * 64, "19", "23", "29", "31"), (1, "b" * 64), (2, "c" * 64), (1, "d" * 64))
_MEDIA = ("media_payload_reserved_bytes", "media_payload_retained_bytes",
    "media_metadata_reserved_bytes", "media_metadata_retained_bytes")
_PROCESS = ("media_process_domain", "media_process_owners", "media_receive_ownership")


def _load(path, name):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


@pytest.fixture
def modules():
    suffix = uuid4().hex
    names = ("_media_process_probe_" + suffix, "_media_process_probe_catalogue_" + suffix)
    scripts = str(ROOT / "scripts")
    sys.path.insert(0, scripts)
    try:
        probe = _load(ROOT / "scripts/media_process_0030_restore_probe.py", names[0])
        catalogue = _load(ROOT / "scripts/media_process_0030_check.py", names[1])
        probe.catalogue = catalogue
        yield SimpleNamespace(probe=probe, catalogue=catalogue)
    finally:
        sys.path.remove(scripts)
        for name in names:
            sys.modules.pop(name, None)


@pytest.fixture
def approved_catalogue(modules):
    assert modules.catalogue.PINS_APPROVED is True, "Genuine root-approved0030 literals required"


class _Transaction:
    def __init__(self, connection, readonly, number):
        self.connection, self.readonly, self.number = connection, readonly, number

    async def start(self):
        connection = self.connection
        connection.events.append(("start", self.number, self.readonly))
        connection.active, connection.readonly = True, self.readonly
        if self.number == connection.start_failure:
            # BEGIN reached the server, while its ACK was lost/interrupted.
            raise connection.start_error

    async def rollback(self):
        connection = self.connection
        connection.events.append(("rollback", self.number))
        if self.number == connection.block_rollback:
            connection.rollback_entered.set()
            try:
                await connection.rollback_release.wait()
            except asyncio.CancelledError:
                connection.rollback_cancelled = True
                raise
        if self.number == connection.fail_rollback:
            raise RuntimeError(PRIVATE)
        connection.active = False
        connection.rollback_finished.append(self.number)


class _Connection:
    """Transaction protocol evidence only; it provides no SQL predicate proof."""

    def __init__(self):
        self.active, self.readonly, self.isolation = False, False, "repeatable read"
        self.events, self.transactions, self.rollback_finished = [], [], []
        self.start_failure, self.start_error = None, RuntimeError(PRIVATE)
        self.block_rollback = self.fail_rollback = None
        self.rollback_entered, self.rollback_release = asyncio.Event(), asyncio.Event()
        self.rollback_cancelled = False
        self.identity = [{"backend_pid": 201, "administrator": _ADMIN, "virtual_transaction": "12/200"}]

    def is_in_transaction(self):
        return self.active

    def transaction(self, *, isolation, readonly=False):
        assert isolation == "repeatable_read"
        transaction = _Transaction(self, readonly, len(self.transactions) + 1)
        self.transactions.append(transaction)
        return transaction

    async def execute(self, statement):
        self.events.append(("execute", statement))
        if statement == "ROLLBACK":
            self.active = False
            return "ROLLBACK"
        assert statement in {"SET LOCAL statement_timeout='5s'", "SET LOCAL lock_timeout='1s'",
            "SET LOCAL TIME ZONE 'UTC'"}, "unexpected_probe_control_sql"

    async def fetchval(self, statement):
        assert statement in {"SHOW transaction_isolation", "SHOW transaction_read_only"}
        return self.isolation if statement.endswith("isolation") else ("on" if self.readonly else "off")

    async def fetch(self, statement):
        assert "FROM pg_catalog.pg_locks" in statement
        return self.identity


@pytest.fixture
def pipeline(modules, approved_catalogue, monkeypatch):
    probe = modules.probe
    state = SimpleNamespace(events=[], snapshots=0, writes=0, private_reads=0,
        actions={}, failures={}, post_state=_BASELINE, timers=[], budgets=[])

    def timer(seconds):
        state.budgets.append(seconds)
        context = asyncio.timeout(seconds)
        state.timers.append(context)
        return context

    # This is local to the unique probe module, never a mutation of shared
    # asyncio.timeout. Real asyncio timers/shield/tasks still execute below.
    monkeypatch.setattr(probe, "asyncio", SimpleNamespace(timeout=timer, create_task=asyncio.create_task,
        shield=asyncio.shield, CancelledError=asyncio.CancelledError))

    async def enter(phase, connection):
        state.events.append(phase)
        if phase in state.actions:
            await state.actions[phase](connection)
        if phase in state.failures:
            raise state.failures[phase]

    async def reconstruct(connection):
        raise AssertionError("scripted_snapshot_must_not_run_live_inbox_sql")

    async def audit(connection, callback, **options):
        state.snapshots += 1
        assert connection.active is True and connection.readonly is True and callback is reconstruct
        assert options == {"manifest_revision": "0030", "administrator": _ADMIN, "restricted_roles": ROLES,
            "normalize_check": backup.canonical_check_definition, "maintenance_login": False,
            "require_nonempty": True, "require_ownership_nonempty": True}
        await enter("pre" if state.snapshots == 1 else "post", connection)

    async def private_state(connection):
        state.private_reads += 1
        return _BASELINE if state.private_reads == 1 else state.post_state

    async def write(connection, revision, callback, administrator, baseline):
        state.writes += 1
        assert connection.active is True and connection.readonly is False and revision == _REVISION
        assert callback is reconstruct and administrator == _ADMIN and baseline == _BASELINE
        await enter("write", connection)

    monkeypatch.setattr(probe, "verify_storage_snapshot_0030", audit)
    monkeypatch.setattr(probe, "_private_state", private_state)
    monkeypatch.setattr(probe, "_write_phase", write)
    state.reconstruct = reconstruct
    return state


async def _call(modules, pipeline, connection, **changes):
    options = dict(runtime_role=ROLES[0], revision=dict(_REVISION), reconstruct_source=pipeline.reconstruct,
        manifest_revision="0030", administrator=_ADMIN, restricted_roles=ROLES,
        normalize_check=backup.canonical_check_definition, timeout_seconds=1)
    options.update(changes)
    runtime, revision, reconstruct = (options.pop(field) for field in ("runtime_role", "revision", "reconstruct_source"))
    return await modules.probe.verify_storage_purge_rollback_probe_0030(connection, runtime, revision, reconstruct, **options)


async def _reject(modules, pipeline, connection, code, **changes):
    with pytest.raises(modules.probe.StorageRestoreProbe0030Error) as error:
        await _call(modules, pipeline, connection, **changes)
    assert type(error.value) is modules.probe.StorageRestoreProbe0030Error and error.value.args == (code,)
    assert PRIVATE not in str(error.value) and error.value.__cause__ is None
    return error.value


async def test_pure_original_budget_covers_exact_pre_write_post_and_three_settled_rollbacks(modules, pipeline):
    connection = _Connection()
    assert await _call(modules, pipeline, connection) is None
    assert pipeline.events == ["pre", "write", "post"]
    assert pipeline.budgets == [1, 5, 5, 5]  # One proof timer; three cleanup-only timers.
    assert [transaction.readonly for transaction in connection.transactions] == [True, False, True]
    assert connection.rollback_finished == [1, 2, 3] and connection.active is False
    assert not any(event == ("execute", "COMMIT") for event in connection.events)


@pytest.mark.parametrize("revision", [None, 30, True, "0029", "0031", "0030 "])
async def test_pure_explicit_exact_manifest_precedes_any_timer_or_transaction(modules, pipeline, revision):
    connection = _Connection()
    await _reject(modules, pipeline, connection, "media_process_probe_schema_revision", manifest_revision=revision)
    assert not connection.events and not pipeline.events and not pipeline.budgets


@pytest.mark.parametrize("budget", [0, -1, True, float("nan"), float("inf"), 61, "1"])
async def test_pure_single_budget_must_be_finite_positive_and_at_most_sixty(modules, pipeline, budget):
    connection = _Connection()
    await _reject(modules, pipeline, connection, "media_process_probe_budget_invalid", timeout_seconds=budget)
    assert not connection.events and not pipeline.budgets


@pytest.mark.parametrize("change", [{"maintenance_login": 1}, {"maintenance_login": None},
    {"normalize_check": None}, {"reconstruct_source": None}, {"restricted_roles": ROLES[:3]},
    {"restricted_roles": (*ROLES[:3], "unsafe role")}, {"administrator": ""}, {"administrator": "bad\0name"}])
async def test_pure_invalid_options_precede_sql_and_never_patch_approval_true(modules, pipeline, change):
    connection = _Connection()
    await _reject(modules, pipeline, connection, "media_process_probe_arguments_invalid", **change)
    assert not connection.events and not pipeline.budgets


@pytest.mark.parametrize("runtime", [None, "messenger_identity", "messenger_media_storage_owner"])
async def test_pure_runtime_role_is_exact_before_any_transaction(modules, pipeline, runtime):
    connection = _Connection()
    await _reject(modules, pipeline, connection, "media_process_probe_runtime_role", runtime_role=runtime)
    assert not connection.events


@pytest.mark.parametrize("field", _FIELDS)
async def test_pure_revision_scope_requires_every_uuid_without_source_body_access(modules, pipeline, field):
    revision = dict(_REVISION)
    del revision[field]
    connection = _Connection()
    await _reject(modules, pipeline, connection, "media_process_probe_revision_invalid", revision=revision)
    assert not connection.events


@pytest.mark.parametrize("value", [None, True, "not-a-uuid", UUID(int=0)])
async def test_pure_revision_uuid_values_cannot_be_coerced_or_nil(modules, pipeline, value):
    connection = _Connection()
    await _reject(modules, pipeline, connection, "media_process_probe_revision_invalid",
        revision={**_REVISION, "actor_session_id": value})
    assert not connection.events


@pytest.mark.parametrize("active", [True, 1])
async def test_pure_caller_must_be_exactly_idle_without_rolling_back_its_existing_transaction(modules, pipeline, active):
    connection = _Connection()
    connection.active = active
    await _reject(modules, pipeline, connection, "media_process_probe_requires_idle_connection")
    assert connection.active is active and not connection.events


async def test_pure_unapproved_literal_gate_runs_before_any_sql(modules, pipeline, monkeypatch):
    monkeypatch.setattr(modules.catalogue, "PINS_APPROVED", False)
    connection = _Connection()
    await _reject(modules, pipeline, connection, "media_process_catalog_pins_not_approved")
    assert not connection.events and not pipeline.budgets


@pytest.mark.parametrize("phase", ["pre", "write", "post"])
async def test_pure_private_phase_errors_roll_back_and_use_fixed_diagnostics(modules, pipeline, phase):
    pipeline.failures[phase] = RuntimeError(PRIVATE)
    connection = _Connection()
    error = await _reject(modules, pipeline, connection, "media_process_probe_unavailable")
    assert error.__suppress_context__ and connection.active is False
    assert pipeline.events[-1] == phase and pipeline.events.count(phase) == 1


@pytest.mark.parametrize("phase", ["pre", "write", "post"])
@pytest.mark.parametrize("kind", ["timeout", "cancel"])
async def test_pure_original_phase_timeout_and_cancellation_propagate_after_rollback(modules, pipeline, phase, kind):
    failure = TimeoutError(PRIVATE) if kind == "timeout" else asyncio.CancelledError(PRIVATE)
    pipeline.failures[phase] = failure
    connection = _Connection()
    with pytest.raises(type(failure)) as error:
        await _call(modules, pipeline, connection)
    assert error.value is failure and connection.active is False
    assert pipeline.events[-1] == phase and pipeline.events.count(phase) == 1


@pytest.mark.parametrize("number", [1, 2, 3], ids=["pre-begin", "write-begin", "post-begin"])
async def test_pure_interrupted_begin_ack_uses_only_its_own_raw_rollback(modules, pipeline, number):
    connection = _Connection()
    connection.start_failure = number
    await _reject(modules, pipeline, connection, "media_process_probe_unavailable")
    assert connection.active is False and ("execute", "ROLLBACK") in connection.events
    assert len(connection.transactions) == number
    assert number not in connection.rollback_finished


@pytest.mark.parametrize("number", [1, 2, 3])
async def test_pure_failed_cleanup_has_a_fixed_private_channel_and_no_post_retry(modules, pipeline, number):
    connection = _Connection()
    connection.fail_rollback = number
    error = await _reject(modules, pipeline, connection, "media_process_probe_rollback_failed")
    assert error.__suppress_context__ and len(connection.transactions) == number


async def test_pure_post_snapshot_protected_state_must_equal_original_before_success(modules, pipeline):
    pipeline.post_state = ((2, "e" * 64, "19", "23", "29", "31"), *_BASELINE[1:])
    connection = _Connection()
    await _reject(modules, pipeline, connection, "media_process_probe_protected_state_changed")
    assert pipeline.events == ["pre", "write", "post"] and connection.active is False


@pytest.mark.parametrize("phase", ["pre", "write", "post"])
async def test_pure_expiring_original_proof_timer_cannot_start_a_fresh_phase_budget(modules, pipeline, phase):
    entered = asyncio.Event()

    async def block(connection):
        entered.set()
        await asyncio.Event().wait()

    pipeline.actions[phase] = block
    connection = _Connection()
    task = asyncio.create_task(_call(modules, pipeline, connection))
    try:
        await asyncio.wait_for(entered.wait(), 1)
        pipeline.timers[0].reschedule(asyncio.get_running_loop().time())
        with pytest.raises(TimeoutError):
            await asyncio.wait_for(task, 1)
        assert pipeline.timers[0].expired() and connection.active is False
        assert pipeline.events[-1] == phase and pipeline.events.count(phase) == 1
        assert pipeline.budgets.count(1) == 1
    finally:
        if not task.done():
            task.cancel()
        await asyncio.gather(task, return_exceptions=True)


async def test_pure_deadline_during_rollback_settles_exact_cleanup_before_timeout(modules, pipeline):
    connection = _Connection()
    connection.block_rollback = 2
    task = asyncio.create_task(_call(modules, pipeline, connection))
    try:
        await asyncio.wait_for(connection.rollback_entered.wait(), 1)
        pipeline.timers[0].reschedule(asyncio.get_running_loop().time())
        await asyncio.sleep(0.01)
        assert pipeline.timers[0].expired() and not task.done() and not connection.rollback_cancelled
        connection.rollback_release.set()
        with pytest.raises(TimeoutError):
            await asyncio.wait_for(task, 1)
        assert connection.active is False and connection.rollback_finished == [1, 2]
        assert pipeline.events == ["pre", "write"]
    finally:
        connection.rollback_release.set()
        await asyncio.gather(task, return_exceptions=True)


async def test_pure_repeated_parent_cancellation_cannot_abandon_rollback_or_replace_first_cancel(modules, pipeline):
    connection = _Connection()
    connection.block_rollback = 2
    task = asyncio.create_task(_call(modules, pipeline, connection))
    try:
        await asyncio.wait_for(connection.rollback_entered.wait(), 1)
        task.cancel("first")
        await asyncio.sleep(0)
        task.cancel("second")
        await asyncio.sleep(0)
        assert not task.done() and not connection.rollback_cancelled
        connection.rollback_release.set()
        with pytest.raises(asyncio.CancelledError) as error:
            await task
        assert error.value.args == ("first",) and connection.active is False
        assert connection.rollback_finished == [1, 2] and pipeline.events == ["pre", "write"]
    finally:
        connection.rollback_release.set()
        await asyncio.gather(task, return_exceptions=True)


@pytest.mark.parametrize("change,code", [({"active": False}, "media_process_probe_write_transaction"),
    ({"readonly": True}, "media_process_probe_write_transaction"),
    ({"isolation": "read committed"}, "media_process_probe_write_transaction"),
    ({"identity": []}, "media_process_probe_write_identity"),
    ({"identity": [{"backend_pid": True, "administrator": _ADMIN, "virtual_transaction": "12/200"}]}, "media_process_probe_write_identity"),
    ({"identity": [{"backend_pid": 201, "administrator": PRIVATE, "virtual_transaction": "12/200"}]}, "media_process_probe_write_identity")])
async def test_pure_write_snapshot_and_identity_are_strict_before_meter_proof(modules, change, code):
    connection = _Connection()
    connection.active = True
    for field, value in change.items():
        setattr(connection, field, value)
    with pytest.raises(modules.probe.StorageRestoreProbe0030Error) as error:
        await modules.probe._write_identity(connection, _ADMIN)
    assert error.value.args == (code,) and PRIVATE not in str(error.value)


async def _owned(connection, fixture):
    url = fixture.admin.url
    if (url.drivername != "postgresql+asyncpg" or url.host != "127.0.0.1" or url.port != 55432 or url.query
            or url.database != fixture.database or re.fullmatch(r"mp_media_quarantine_[a-f0-9]{32}", fixture.database) is None):
        raise AssertionError("media_process_probe_owned_target_invalid")
    value = (await connection.execute(sa.text("SELECT current_database(),shobj_description(oid,'pg_database') "
        "FROM pg_database WHERE datname=current_database()"))).one()
    assert tuple(value) == (fixture.database, fixture.marker), "media_process_probe_owned_marker_invalid"


async def _seed_retained_paid_note(fixture):
    case, session_id = fixture.cases[0], uuid4()
    member = UUID(case["actor"]["membership_id"])
    # Preserve the original revoked session used by held media. This new local
    # synthetic actor is never authenticated through HTTP or given a real cookie.
    async with fixture.admin.begin() as connection:
        await connection.execute(sa.text("SET LOCAL statement_timeout='5s'"))
        await connection.execute(sa.text("SET LOCAL lock_timeout='1s'"))
        await _owned(connection, fixture)
        now = await connection.scalar(sa.select(sa.func.clock_timestamp()))
        await connection.execute(identity.sessions.insert().values(id=session_id, user_id=fixture.user,
            verifier=hashlib.sha256(uuid4().bytes).hexdigest(), csrf_verifier=hashlib.sha256(uuid4().bytes).hexdigest(),
            created_at=now, last_seen_at=now, expires_at=now + timedelta(hours=1), mfa_verified=True))
    payload, note_id, revision_id, receipt_id = "Synthetic retained paid probe note заметка", uuid4(), uuid4(), uuid4()
    content_bytes = len(payload.encode("utf-8"))
    content_hash = hashlib.sha256(payload.encode("utf-8")).hexdigest()
    actor = {"user_id": fixture.user, "id": member, "session": session_id}
    async with _scope(fixture.runtime, tenant=case["tenant"]) as session:
        await session.execute(sa.text("SET LOCAL statement_timeout='5s'"))
        await session.execute(sa.text("SET LOCAL lock_timeout='1s'"))
        account = (await session.execute(sa.select(models.accounts).where(models.accounts.c.id == case["account"])
            .with_for_update(key_share=True))).mappings().one()
        await session.execute(sa.select(conversations.conversations).where(conversations.conversations.c.id == case["conversation"])
            .with_for_update())
        membership = (await session.execute(sa.select(models.memberships).where(models.memberships.c.id == member)
            .with_for_update(read=True))).mappings().one()
        assert membership["revoked_at"] is None
        now = await session.scalar(sa.select(sa.func.clock_timestamp()))
        await session.execute(sa.text("SELECT * FROM public.inbox_storage_prepare(:tenant)"), {"tenant": case["tenant"]})
        await session.execute(sa.text("SELECT * FROM public.inbox_storage_charge(:tenant,:bytes,1,1)"),
            {"tenant": case["tenant"], "bytes": content_bytes})
        sequence = await session.scalar(conversations.conversations.update().where(conversations.conversations.c.id == case["conversation"])
            .values(next_note_sequence=conversations.conversations.c.next_note_sequence + 1).returning(conversations.conversations.c.next_note_sequence))
        await session.execute(inbox.notes.insert().values(id=note_id, tenant_id=case["tenant"], account_id=case["account"],
            conversation_id=case["conversation"], note_sequence=sequence, author_user_id=actor["user_id"],
            author_membership_id=member, author_membership_generation=membership["access_generation"], synthetic=True))
        await session.execute(inbox.note_revisions.insert().values(id=revision_id, tenant_id=case["tenant"],
            account_id=case["account"], conversation_id=case["conversation"], note_id=note_id, version=1, action="create",
            body=payload, actor_user_id=actor["user_id"], actor_membership_id=member, actor_session_id=session_id,
            original_content_bytes=content_bytes, content_hash=content_hash, occurred_at=now,
            body_expires_at=now + timedelta(days=30), synthetic=True))
        sequence = account["next_inbox_sequence"] + 1
        key = "synthetic-paid-probe-" + receipt_id.hex
        request_hash = hashlib.sha256(key.encode("ascii")).hexdigest()
        response = {"id": str(note_id), "version": 1}
        envelope = {"change_id": str(receipt_id), "tenant_id": str(case["tenant"]), "account_id": str(case["account"]),
            "sequence": sequence, "command_scope": "note", "idempotency_key": key, "request_hash": request_hash,
            "action": "note_create", "object_version": 1, "actor_user_id": str(actor["user_id"]),
            "actor_membership_id": str(member), "actor_session_id": str(session_id), "conversation_id": str(case["conversation"]),
            "note_id": str(note_id), "label_id": None, "saved_reply_id": None, "response_snapshot": response, "resource_metadata": {}}
        encoded = json.dumps(envelope, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        receipt = {"id": receipt_id, "tenant_id": case["tenant"], "account_id": case["account"], "sequence": sequence,
            "command_scope": "note", "idempotency_key": key, "request_hash": request_hash, "action": "note_create",
            "object_version": 1, "actor_user_id": actor["user_id"], "actor_membership_id": member,
            "actor_session_id": session_id, "conversation_id": case["conversation"], "note_id": note_id,
            "response_snapshot": response, "resource_metadata": {}, "retained_metadata_bytes": len(encoded),
            "occurred_at": now, "idempotency_expires_at": now + timedelta(days=7), "synthetic": True}
        await _insert_receipt(session, receipt)
        await _pay_receipt(session, receipt)
        await session.execute(sa.text("SET CONSTRAINTS ALL IMMEDIATE"))
    return {"tenant_id": case["tenant"], "account_id": case["account"], "conversation_id": case["conversation"],
        "actor_user_id": actor["user_id"], "actor_membership_id": member, "actor_session_id": session_id}, revision_id


async def _close_driver(driver):
    try:
        if driver.is_in_transaction():
            await driver.execute("ROLLBACK")
    finally:
        await driver.close(timeout=5)


@asynccontextmanager
async def _owned_driver(fixture):
    async with fixture.admin.connect() as connection:
        await _owned(connection, fixture)
    url = fixture.admin.url
    driver = await asyncpg.connect(host="127.0.0.1", port=55432, database=fixture.database,
        user=url.username, password=url.password, timeout=5, command_timeout=5, server_settings={
            "default_transaction_read_only": "off", "statement_timeout": "5000ms", "lock_timeout": "1000ms"})
    try:
        marker = await driver.fetchrow("SELECT current_database(),shobj_description(oid,'pg_database'),current_user "
            "FROM pg_database WHERE datname=current_database()")
        assert tuple(marker) == (fixture.database, fixture.marker, url.username)
        yield driver
    finally:
        await _settle_check(asyncio.create_task(_close_driver(driver), name="owned-media-process-probe-close"))


class _ObservedConnection:
    """Forward every real SQL operation, recording only counts/private digests."""

    def __init__(self, driver):
        self.driver, self.purges, self.runtime_purge_denials = driver, [], 0
        self.protected = {name: [] for name in ("media", *_PROCESS)}

    def __getattr__(self, name):
        return getattr(self.driver, name)

    async def execute(self, statement, *arguments):
        try:
            return await self.driver.execute(statement, *arguments)
        except asyncpg.InsufficientPrivilegeError:
            if statement == "SELECT * FROM public.inbox_purge_expired($1,100)":
                self.runtime_purge_denials += 1
            raise

    async def fetchrow(self, statement, *arguments):
        row = await self.driver.fetchrow(statement, *arguments)
        if statement == "SELECT * FROM public.inbox_purge_expired($1,100)":
            self.purges.append((row["purged_revisions"], row["released_bytes"]))
        elif "FROM public.media_resource_usage) item" in statement:
            self.protected["media"].append((row["rows"], row["digest"], *(row[column] for column in _MEDIA)))
        else:
            for table in _PROCESS:
                if "FROM public." + table + " item" in statement:
                    self.protected[table].append((row["rows"], row["digest"]))
        return row


async def _actual_probe(modules, fixture):
    await _positive_historical_source(fixture)
    original = await _snapshot(fixture)
    revision, note_revision = await _seed_retained_paid_note(fixture)
    before = await _snapshot(fixture)
    assert before["head"] == "0030" and len(before["rows"]) == 98
    assert {table: before["rows"][table] for table in _PROCESS} == {table: original["rows"][table] for table in _PROCESS}
    try:
        async with _owned_driver(fixture) as driver:
            assert driver.is_in_transaction() is False
            assert await driver.fetchval("SELECT EXISTS(SELECT 1 FROM public.inbox_note_revisions r "
                "JOIN public.inbox_storage_births b ON b.note_id=r.note_id "
                "JOIN public.inbox_storage_receipt_charges q ON q.tenant_id=b.tenant_id AND q.inserted_xid=b.born_xid "
                "JOIN public.inbox_changes c ON c.id=q.receipt_id AND c.note_id=r.note_id "
                "WHERE r.id=$1 AND r.body IS NOT NULL AND r.body_expires_at>clock_timestamp() AND q.charged "
                "AND c.action='note_create' AND c.retained_metadata_bytes=q.canonical_bytes)", note_revision) is True
            sums = await driver.fetchrow("SELECT " + ",".join("sum(" + column + ") AS " + column for column in _MEDIA)
                + " FROM public.media_resource_usage")
            assert all(sums[column] > 0 for column in _MEDIA)
            observed = _ObservedConnection(driver)
            await modules.probe.verify_storage_purge_rollback_probe_0030(observed, ROLES[0], revision,
                backup.verify_collaboration_resource_meter, manifest_revision="0030", administrator=fixture.admin.url.username,
                restricted_roles=ROLES, normalize_check=backup.canonical_check_definition, timeout_seconds=60)
            assert driver.is_in_transaction() is False and observed.runtime_purge_denials == 1
            assert len(observed.purges) == 2 and observed.purges[0][0] >= 1 and observed.purges[0][1] > 0
            assert observed.purges[1] == (0, 0)
            for states in observed.protected.values():
                assert len(states) >= 6 and all(value == states[0] for value in states)
            assert all(int(value) > 0 for value in observed.protected["media"][0][2:])
            assert await driver.fetchval("SELECT EXISTS(SELECT 1 FROM public.inbox_note_revisions WHERE id=$1 "
                "AND body IS NOT NULL AND body_purged_at IS NULL)", note_revision) is True
            assert await driver.fetchval("SELECT EXISTS(SELECT 1 FROM public.media_receive_ownership b "
                "JOIN public.media_process_owners o ON o.owner_id=b.owner_id "
                "JOIN public.media_receive_controls r ON r.upload_id=b.upload_id "
                "JOIN public.user_sessions s ON s.id=b.session_id JOIN public.memberships m ON m.id=b.membership_id "
                "WHERE o.state='dead' AND r.state='held' AND clock_timestamp()>r.deadline "
                "AND s.revoked_at IS NOT NULL AND m.revoked_at IS NOT NULL)") is True
    finally:
        assert await _snapshot(fixture) == before, "media_process_probe_all98_state_changed"


async def test_actual_paid_retained_note_and_physical_purge_rollback_preserve_all98_and_historical_owners(
        modules, process_scratch, approved_catalogue):
    try:
        await _actual_probe(modules, process_scratch)
    except asyncio.CancelledError:
        raise
    except Exception:
        raise AssertionError("media_process_restore_probe_actual_gate_failed") from None
