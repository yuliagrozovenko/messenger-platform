"""Independent scripted transport cases, not PostgreSQL qualification.

Root alone imports/collects/runs this source. Handcrafted rows model public
receipts; no SQL builder, saved data artifact, environment or database is read.
The gates observe publication, ownership and ordering rather than mirroring
private store branches. Synthetic envelope bytes establish shape only, not AEAD.
"""
from __future__ import annotations

import asyncio
import copy
import gc
import hashlib
import importlib
import importlib.util
import inspect
import json
from pathlib import Path
import pickle
import sys
from types import SimpleNamespace
from uuid import UUID, uuid4
import weakref

import asyncpg
import pytest


ROOT = Path(__file__).resolve().parents[1]
STORE_SHA = "e3d3e848f099769df524c86026b18d43ebfab959661f5fde528d00035855f991"
TYPES_SHA = "826f554b096c69224d33e5039f55beefb6a8ec49ee8620600457659b57b8cb49"
RECEIPTS_SHA = "b5b4e2271b45b72a6dade3deee52f12c2b77f48cf9c04cced1e9dd5bb26a3ad3"
NOW = 1_800_000_000_000_000
DIGEST = hashlib.sha256(b"hello").hexdigest()
DATABASE = "synthetic_scanner_store"

# Independent transport contract literals, not extracted from the tested module.
RPC = {
    "discover": "SELECT public.media_scan_discover($1::uuid,$2::uuid,$3::text,$4::timestamptz,$5::uuid,$6::integer)::text",
    "claim": "SELECT public.media_scan_claim($1::uuid,$2::uuid,$3::uuid,$4::uuid,$5::uuid,$6::uuid,$7::bytea,$8::boolean)::text",
    "read": "SELECT * FROM public.media_scan_read_envelope($1::uuid,$2::uuid,$3::uuid,$4::uuid,$5::uuid,$6::bytea,$7::bigint) LIMIT 2",
    "find": "SELECT public.media_scan_find_observation($1::uuid,$2::uuid,$3::uuid,$4::bigint,$5::uuid,$6::text)::text",
    "capture": "SELECT public.media_scan_capture($1::uuid,$2::uuid,$3::uuid,$4::uuid,$5::uuid,$6::bytea,$7::bigint,$8::uuid,$9::text,$10::jsonb,$11::jsonb)::text",
    "project": "SELECT public.media_scan_project($1::uuid,$2::uuid,$3::uuid,$4::bigint,$5::uuid,$6::text)::text",
    "finish": "SELECT public.media_scan_finish($1::uuid,$2::uuid,$3::uuid,$4::uuid,$5::uuid,$6::bytea,$7::bigint,$8::uuid,$9::text)::text",
}


def uid(value):
    return UUID("aaaaaaaa-aaaa-4aaa-8aaa-" + format(value, "012x"))


def encoded(value):
    return json.dumps(value, separators=(",", ":"), allow_nan=False)


@pytest.fixture(scope="module")
def modules():
    directory = ROOT / "apps/jobs/messenger_platform_jobs"
    path = directory / "media_scan_store.py"
    for name, expected in (("media_scan_store.py", STORE_SHA), ("media_scan_types.py", TYPES_SHA),
                           ("media_scan_receipts.py", RECEIPTS_SHA)):
        content = (directory / name).read_bytes()
        if name == "media_scan_types.py":
            content = content.replace(b"\r\n", b"\n")
        assert hashlib.sha256(content).hexdigest() == expected
    shapes = importlib.import_module("messenger_platform_jobs.media_scan_types")
    worker = importlib.import_module("messenger_platform_jobs.media_scan_worker")
    name = "messenger_platform_jobs._independent_store_transport_" + uuid4().hex
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    try:
        spec.loader.exec_module(module)
        assert module.ScanStoreUnsettled is worker.ScanStoreUnsettled
        yield module, shapes
    finally:
        sys.modules.pop(name, None)


@pytest.fixture
def context(modules):
    module, shapes = modules
    request = shapes.ScanClaimRequest(uid(1), uid(2), uid(3), uid(4), uid(5), uid(6))
    descriptor = shapes.ScanDescriptor(uid(7), uid(8), uid(9), 2, 1, 5, DIGEST, "text/plain")
    claim = shapes.ScanClaim(request, descriptor, 1, NOW, NOW + 45_000_000,
                             NOW + 1, NOW + 3_600_000_000)
    observation = shapes.ScanObservation(claim, uid(10), "structural_ok", "structural_ok")
    return SimpleNamespace(module=module, shapes=shapes, request=request, claim=claim,
                           observation=observation, reference=observation.reference())


def reference_body(reference):
    return {"tenant_id": str(reference.tenant_id), "account_id": str(reference.account_id),
            "job_id": str(reference.job_id), "generation": reference.generation,
            "observation_id": str(reference.observation_id), "request_digest": reference.request_digest}


def projection_body(reference):
    # Cold projection can occur after its immutable received+30s retry anchor.
    return {"reference": reference_body(reference), "projection_id": str(uid(12)),
            "disposition": "retry_wait", "projected_at_us": NOW + 90_000_000,
            "retry_not_before_us": NOW + 32_000_000, "replay": True}


def receipt(context, kind):
    if kind == "discover":
        return encoded({"job_id": str(uid(3)), "created_at": "2026-10-24T12:00:00+07:00"})
    if kind == "claim":
        return encoded({"tenant_id": str(uid(1)), "account_id": str(uid(2)),
            "conversation_id": str(uid(7)), "upload_id": str(uid(8)), "job_id": str(uid(3)),
            "blob_id": str(uid(9)), "generation": 1, "worker_id": str(uid(4)),
            "request_id": str(uid(5)), "lease_id": str(uid(6)), "upload_version": 2,
            "required_profile": 1, "byte_length": 5, "sha256": DIGEST, "media_type": "text/plain",
            "claimed_at_us": NOW, "deadline_us": NOW + 45_000_000,
            "quarantine_expires_us": NOW + 3_600_000_000, "server_now_us": NOW + 1,
            "admissible": True})
    if kind == "read":
        return [{"tenant_id": uid(1), "account_id": uid(2), "conversation_id": uid(7),
            "upload_id": uid(8), "job_id": uid(3), "blob_id": uid(9), "upload_version": 2,
            "required_profile": 1, "byte_length": 5, "sha256": DIGEST, "media_type": "text/plain",
            "ciphertext": b"c" * 21, "payload_nonce": b"n" * 12, "wrapped_dek": b"d" * 48,
            "wrap_nonce": b"w" * 12, "key_id": "unit_key-1", "aad_version": 1,
            "wrap_version": 1, "deadline_us": NOW + 45_000_000, "server_now_us": NOW + 2}]
    if kind in {"find", "capture"}:
        body = {"reference": reference_body(context.reference), "received_at_us": NOW + 2_000_000,
                "replay": False}
        if kind == "find":
            body["projection"] = projection_body(context.reference)
        return encoded(body)
    if kind == "project":
        return encoded(projection_body(context.reference))
    assert kind == "finish"
    return encoded({"finished": True, "finish_id": str(uid(11)), "received_at_us": NOW + 2,
                    "replay": False})


class Gate:
    def __init__(self):
        self.entered = asyncio.Event()
        self.release = asyncio.Event()


class Scenario:
    """No implicit retries, driver timeout or background callback in this fake."""

    def __init__(self, context, kind="discover"):
        self.context, self.kind = context, kind
        self.raw = receipt(context, kind)
        self.calls, self.connections, self.gates, self.failures = [], [], {}, {}
        self.context_changes = {}
        self.fresh_changes = {}
        self.tags = {"begin": "BEGIN", "commit": "COMMIT", "rollback": "ROLLBACK"}
        self.driver_cancellations = []
        self.prepared_refs, self.prepared_finalized = [], []
        self.settings, self.business_parameters = [], []
        self.deadline = None
        self.durable_commits = 0
        self.commit_applied_before_error = False
        self.close_marks_closed_before_error = False

    def __repr__(self):
        return "<ScriptedScannerTransport private>"

    def gate(self, stage):
        gate = Gate()
        self.gates[stage] = gate
        return gate

    async def checkpoint(self, stage):
        self.calls.append(stage)
        gate = self.gates.get(stage)
        if gate is not None:
            gate.entered.set()
            try:
                await gate.release.wait()
            except asyncio.CancelledError:
                self.driver_cancellations.append(stage)
                raise
        if stage in self.failures:
            raise self.failures[stage]

    async def connect(self, *, timeout):
        assert type(timeout) in (int, float) and 0 < timeout <= 30
        connection = Connection(self)
        self.connections.append(connection)
        for name, value in self.fresh_changes.items():
            setattr(connection, name, value)
        await self.checkpoint("connect")
        return connection

    def unblock(self):
        for gate in self.gates.values():
            gate.release.set()


class Connection:
    def __init__(self, scenario):
        self.scenario = scenario
        self._proxy = self._top_xact = None
        self._config = SimpleNamespace(command_timeout=None, statement_cache_size=0)
        self._stmt_cache_enabled = False
        self._stmts_to_close, self._cancellations = set(), set()
        self._listeners = {}
        self._log_listeners, self._termination_listeners, self._query_loggers = set(), set(), set()
        self.closed, self.transaction = False, False
        self.counts = {}
        self.statement_ms, self.lock_ms = 2000, 1000

    def __repr__(self):
        return "<ScriptedScannerConnection private>"

    def stage(self, name):
        self.counts[name] = self.counts.get(name, 0) + 1
        return name + str(self.counts[name])

    def is_closed(self):
        return self.closed

    def is_in_transaction(self):
        return self.transaction

    async def execute(self, statement, *parameters):
        assert not parameters
        names = {"BEGIN ISOLATION LEVEL READ COMMITTED READ WRITE": "begin",
                 "COMMIT": "commit", "ROLLBACK": "rollback"}
        assert statement in names  # In particular, no SET ROLE or hidden retry.
        name = names[statement]
        if name == "commit" and self.scenario.commit_applied_before_error:
            self.transaction = False
            self.scenario.durable_commits += 1
        await self.scenario.checkpoint(name)
        self.transaction = name == "begin"
        if name == "commit" and not self.scenario.commit_applied_before_error:
            self.scenario.durable_commits += 1
        return self.scenario.tags[name]

    async def fetchrow(self, statement, *parameters):
        if statement.startswith("SELECT pg_catalog.set_config("):
            assert len(parameters) == 2 and all(type(value) is str for value in parameters)
            milliseconds, lock_ms = map(int, parameters)
            assert 1 <= lock_ms <= min(1000, milliseconds) and milliseconds <= 2000
            self.scenario.settings.append((milliseconds, lock_ms, asyncio.get_running_loop().time()))
            self.statement_ms, self.lock_ms = milliseconds, lock_ms
            await self.scenario.checkpoint(self.stage("settings"))
            return {"synthetic_settings": True}
        assert statement.startswith("SELECT pg_catalog.current_database()") and not parameters
        stage = self.stage("context")
        await self.scenario.checkpoint(stage)
        result = {"database_name": DATABASE, "current_role": "messenger_media_scanner",
            "session_role": "messenger_media_scanner", "backend_pid": 1234, "database_oid": 5678,
            "isolation": "read committed", "read_only": "off", "schemas": ["pg_catalog"],
            "encoding": "UTF8", "row_security": "on", "statement_ms": self.statement_ms,
            "lock_ms": self.lock_ms, "rolcanlogin": True, "rolinherit": False, "rolsuper": False,
            "rolcreatedb": False, "rolcreaterole": False, "rolreplication": False,
            "rolbypassrls": False, "memberships": False}
        result.update(self.scenario.context_changes.get(stage, {}))
        return result

    async def prepare(self, statement, *, name):
        assert statement == RPC[self.scenario.kind] and name == "media_scan_rpc"
        await self.scenario.checkpoint("prepare")
        prepared = Prepared(self)
        self.scenario.prepared_refs.append(weakref.ref(prepared))
        return prepared

    async def close(self):
        stage = self.stage("close")
        if self.scenario.close_marks_closed_before_error:
            self.closed = True
        await self.scenario.checkpoint(stage)
        self.closed = True


class Prepared:
    def __init__(self, connection):
        self.connection = connection

    def __repr__(self):
        return "<ScriptedNamedStatement private>"

    def __del__(self):
        self.connection.scenario.prepared_finalized.append(self.connection.closed)

    async def fetch(self, *parameters):
        assert self.connection.scenario.kind == "read"
        return await self._result(parameters)

    async def fetchval(self, *parameters):
        assert self.connection.scenario.kind != "read"
        return await self._result(parameters)

    async def _result(self, parameters):
        scenario = self.connection.scenario
        scenario.business_parameters.append(parameters)
        await scenario.checkpoint("business")
        return scenario.raw


def store_for(context, scenario):
    return context.module.ScannerSqlStore(scenario.connect, tenant_id=uid(1), account_id=uid(2),
                                         worker_id=uid(4), expected_database=DATABASE)


async def invoke(store, context, kind="discover", *, deadline=None, lookup_only=False):
    if deadline is None:
        deadline = asyncio.get_running_loop().time() + 10
    if kind == "discover":
        return await store.discover(uid(1), uid(2), purpose="claim", after_created_at=None,
                                    after_job_uuid=None, maximum=1, deadline=deadline)
    if kind == "claim":
        return await store.claim(context.request, lookup_only=lookup_only, deadline=deadline)
    if kind == "read":
        return await store.read_envelope(context.claim, deadline=deadline)
    if kind == "find":
        return await store.find_observation(context.reference, deadline=deadline)
    if kind == "capture":
        return await store.capture(context.claim, context.observation, deadline=deadline)
    if kind == "project":
        return await store.project(context.reference, deadline=deadline)
    assert kind == "finish"
    return await store.finish_cleanup(context.claim, uid(11), "attempt_cancelled", deadline=deadline)


async def entered(gate):
    # Only a test Event waiter is canceled on failure, never a driver coroutine.
    await asyncio.wait_for(gate.entered.wait(), 2)


async def consume(task):
    try:
        return await asyncio.shield(task)
    except BaseException:
        return None


def fixed(error, code):
    assert error.args == (code,) and str(error) == code
    if hasattr(error, "code"):
        assert error.code == code
    assert error.__suppress_context__ is True


def assert_parameters(context, scenario, kind):
    assert len(scenario.business_parameters) == 1
    parameters = scenario.business_parameters[0]
    auth = (uid(1), uid(2), uid(3), uid(4), uid(6), context.request.lease_secret, 1)
    reference = (uid(1), uid(2), uid(3), 1, uid(10), context.observation.request_digest)
    if kind == "discover":
        assert parameters == (uid(1), uid(2), "claim", None, None, 1)
    elif kind == "claim":
        assert parameters == (uid(1), uid(2), uid(3), uid(4), uid(5), uid(6),
                              context.request.lease_secret, False)
    elif kind in {"find", "project"}:
        assert parameters == reference
    elif kind == "finish":
        assert parameters == (*auth, uid(11), "attempt_cancelled")
    elif kind == "read":
        assert parameters == auth
    else:
        assert kind == "capture"
        assert parameters[:9] == (*auth, uid(10), context.observation.request_digest)
        assert json.loads(parameters[9]) == {"policy": "m1-structural-v1",
            "outcome": "structural_ok", "code": "structural_ok", "media_type": "text/plain",
            "byte_length": 5, "sha256": DIGEST}
        assert json.loads(parameters[10]) == {"outcome": "not_run", "code": "av_gate_closed",
                                             "byte_length": 5, "sha256": DIGEST}


def assert_result(context, kind, value):
    if kind == "discover":
        assert type(value) is UUID and value == uid(3)
    elif kind == "claim":
        assert type(value) is context.shapes.ScanClaim and value.request is context.request
    elif kind == "read":
        assert type(value) is context.shapes.ScanEnvelope
        assert value.claim.request is context.request and value.claim.descriptor is context.claim.descriptor
        assert value.ciphertext == b"c" * 21
    elif kind in {"capture", "find"}:
        assert type(value) is context.shapes.CaptureReceipt and value.reference == context.reference
    elif kind == "project":
        assert type(value) is context.shapes.ProjectionReceipt and value.reference is context.reference
        assert value.retry_not_before_us < value.projected_at_us
    else:
        assert kind == "finish" and value == "settled"


@pytest.mark.parametrize("kind", tuple(RPC))
async def test_seven_owned_calls_publish_only_after_commit_ack_and_closed_session(context, kind):
    scenario = Scenario(context, kind)
    commit, close = scenario.gate("commit"), scenario.gate("close1")
    store = store_for(context, scenario)
    deadline = asyncio.get_running_loop().time() + 10
    task = asyncio.create_task(invoke(store, context, kind, deadline=deadline))
    try:
        await entered(commit)
        assert not task.done() and scenario.durable_commits == 0
        assert scenario.prepared_refs[0]() is not None
        commit.release.set()
        await entered(close)
        assert scenario.durable_commits == 1 and not task.done()
        gc.collect()
        assert scenario.prepared_refs[0]() is not None and not scenario.prepared_finalized
        close.release.set()
        result = await task
        assert_result(context, kind, result)
        assert_parameters(context, scenario, kind)
        assert scenario.calls.count("business") == scenario.calls.count("commit") == 1
        assert "rollback" not in scenario.calls and not scenario.driver_cancellations
        assert scenario.connections[0].closed and store._owned is None and not store.poisoned
        assert len(scenario.settings) == 4
        for milliseconds, lock_ms, at_time in scenario.settings:
            assert 1 <= lock_ms <= min(milliseconds, 1000) and milliseconds <= 2000
            assert milliseconds <= (deadline - at_time) * 1000 + 2
        await store.close()
        with pytest.raises(context.module.ScanStoreError) as caught:
            await invoke(store, context)
        fixed(caught.value, "media_scan_store_closed")
        assert len(scenario.connections) == 1
    finally:
        scenario.unblock()
        await consume(task)


async def test_cold_projection_discovery_and_lookup_only_use_metadata_without_secret(context):
    scenario = Scenario(context)
    scenario.raw = encoded({"reference": reference_body(context.reference),
                            "created_at": "2026-10-24T12:00:00Z"})
    store = store_for(context, scenario)
    value = await store.discover(uid(1), uid(2), purpose="project", after_created_at=None,
        after_job_uuid=None, maximum=1, deadline=asyncio.get_running_loop().time() + 10)
    assert type(value) is context.shapes.ObservationRef and value == context.reference
    assert scenario.business_parameters[0] == (uid(1), uid(2), "project", None, None, 1)
    scenario.kind, scenario.raw = "claim", receipt(context, "claim")
    value = await invoke(store, context, "claim", lookup_only=True)
    assert value.request is context.request
    assert scenario.business_parameters[-1][-1] is True
    assert scenario.calls.count("business") == 2 and len(scenario.connections) == 2


@pytest.mark.parametrize("kind", ["discover", "claim", "find"])
async def test_sql_absence_still_commits_and_closes_before_returning_none(context, kind):
    scenario = Scenario(context, kind)
    scenario.raw = None
    assert await invoke(store_for(context, scenario), context, kind) is None
    assert scenario.calls[-2:] == ["commit", "close1"]


@pytest.mark.parametrize("field,value", [
    ("database_name", "other_database"), ("current_role", "postgres"), ("session_role", "postgres"),
    ("isolation", "repeatable read"), ("read_only", "on"), ("schemas", ["pg_catalog", "public"]),
    ("encoding", "LATIN1"), ("row_security", "off"), ("backend_pid", True), ("database_oid", 0),
    ("statement_ms", 2001), ("statement_ms", 15000), ("lock_ms", 1001), ("rolcanlogin", False),
    ("rolinherit", True), ("rolsuper", True), ("rolcreatedb", True), ("rolcreaterole", True),
    ("rolreplication", True), ("rolbypassrls", True), ("memberships", True),
])
async def test_restricted_direct_session_context_rejects_before_business(context, field, value):
    scenario = Scenario(context)
    scenario.context_changes["context1"] = {field: value}
    store = store_for(context, scenario)
    with pytest.raises(context.module.ScanStoreError) as caught:
        await invoke(store, context)
    fixed(caught.value, "media_scan_store_protocol_invalid")
    assert "prepare" not in scenario.calls and "business" not in scenario.calls and "commit" not in scenario.calls
    assert scenario.calls[-2:] == ["rollback", "close1"] and not store.poisoned


async def test_backend_identity_is_rechecked_after_the_single_business_call(context):
    scenario = Scenario(context)
    scenario.context_changes["context2"] = {"backend_pid": 4321}
    store = store_for(context, scenario)
    with pytest.raises(context.module.ScanStoreError) as caught:
        await invoke(store, context)
    fixed(caught.value, "media_scan_store_protocol_invalid")
    assert scenario.calls.count("business") == 1 and "commit" not in scenario.calls
    assert scenario.calls[-2:] == ["rollback", "close1"] and not store.poisoned


@pytest.mark.parametrize("field,value", [
    ("_proxy", object()), ("_top_xact", object()), ("_stmt_cache_enabled", True),
    ("_config", SimpleNamespace(command_timeout=2, statement_cache_size=0)),
    ("_config", SimpleNamespace(command_timeout=None, statement_cache_size=1)),
    ("_stmts_to_close", {"pending"}), ("_cancellations", {"pending"}), ("_listeners", {"channel": "callback"}),
    ("_log_listeners", {"callback"}), ("_termination_listeners", {"callback"}), ("_query_loggers", {"callback"}),
    ("_listeners", []), ("_cancellations", []), ("closed", True), ("transaction", True),
])
async def test_foreign_or_background_owned_session_is_never_rolled_back_or_closed(context, field, value):
    scenario = Scenario(context)
    scenario.fresh_changes[field] = value
    store = store_for(context, scenario)
    with pytest.raises(context.module.ScanStoreUnsettled) as caught:
        await invoke(store, context)
    fixed(caught.value, "media_scan_store_unsettled")
    assert scenario.calls == ["connect"] and store.poisoned
    assert store._owned.connection is scenario.connections[0] and store._lock.locked()
    with pytest.raises(context.module.ScanStoreUnsettled):
        await store.close()
    assert scenario.calls == ["connect"]


async def test_one_admission_and_reinitialization_cannot_replace_an_inflight_owner(context):
    scenario = Scenario(context)
    gate = scenario.gate("business")
    store = store_for(context, scenario)
    task = asyncio.create_task(invoke(store, context))
    try:
        await entered(gate)
        original_lock, original_owner = store._lock, store._owned
        for action in (lambda: invoke(store, context), store.close):
            with pytest.raises(context.module.ScanStoreError) as caught:
                await action()
            fixed(caught.value, "media_scan_store_busy")
        for worker in (uid(99), None):
            with pytest.raises(context.module.ScanStoreError) as caught:
                store.__init__(scenario.connect, tenant_id=uid(98), account_id=uid(97),
                               worker_id=worker, expected_database="other_database")
            fixed(caught.value, "media_scan_store_invalid")
        assert store._lock is original_lock and store._owned is original_owner
        assert len(scenario.connections) == 1
        gate.release.set()
        assert await task == uid(3)
        assert store._tenant == uid(1) and store._account == uid(2) and store._worker == uid(4)
    finally:
        scenario.unblock()
        await consume(task)


@pytest.mark.parametrize("offset", [-1, 0, 0.0009, 31])
async def test_expired_submillisecond_and_overlong_deadlines_do_no_io(context, offset):
    scenario = Scenario(context)
    store = store_for(context, scenario)
    error_type = context.module.ScanStoreError if offset > 30 else TimeoutError
    with pytest.raises(error_type):
        await invoke(store, context, deadline=asyncio.get_running_loop().time() + offset)
    assert scenario.calls == [] and store._owned is None and not store.poisoned


@pytest.mark.parametrize("deadline", [True, None, "10", float("nan"), float("inf"), -float("inf")])
async def test_invalid_deadline_types_are_fixed_before_connect(context, deadline):
    scenario = Scenario(context)
    store = store_for(context, scenario)
    with pytest.raises(context.module.ScanStoreError) as caught:
        # Direct call distinguishes the invalid None from invoke's default.
        await store.claim(context.request, lookup_only=False, deadline=deadline)
    fixed(caught.value, "media_scan_store_invalid")
    assert scenario.calls == []


@pytest.mark.parametrize("stage", ["connect", "begin", "settings1", "context1", "settings2",
    "prepare", "settings3", "business", "context2", "settings4", "commit", "close1"])
async def test_caller_cancel_never_cancels_driver_and_stops_at_the_current_await(context, stage):
    scenario = Scenario(context)
    gate = scenario.gate(stage)
    store = store_for(context, scenario)
    task = asyncio.create_task(invoke(store, context))
    try:
        await entered(gate)
        task.cancel("original_caller_cancel")
        # Deliver cancellation while the forward task still owns its await.
        await asyncio.sleep(0)
        gate.release.set()
        with pytest.raises(asyncio.CancelledError) as caught:
            await task
        assert caught.value.args == ("original_caller_cancel",)
        assert not scenario.driver_cancellations and not store.poisoned
        assert scenario.connections[0].closed and store._owned is None
        if stage in {"commit", "close1"}:
            assert scenario.calls.count("commit") == 1 and "rollback" not in scenario.calls
        else:
            assert "commit" not in scenario.calls and scenario.calls.count("rollback") == 1
        if stage == "prepare":
            assert "business" not in scenario.calls
            # Exception traceback ownership can legitimately retain the object.
            assert all(scenario.prepared_finalized)
        if stage == "business":
            assert "context2" not in scenario.calls
    finally:
        scenario.unblock()
        await consume(task)


async def test_prepare_completion_after_original_deadline_cannot_start_business(context):
    scenario = Scenario(context)
    prepare, close = scenario.gate("prepare"), scenario.gate("close1")
    store = store_for(context, scenario)
    loop = asyncio.get_running_loop()
    deadline = loop.time() + 0.25
    task = asyncio.create_task(invoke(store, context, deadline=deadline))
    try:
        await entered(prepare)
        while loop.time() <= deadline:
            await asyncio.sleep(max(0.001, deadline - loop.time()))
        prepare.release.set()
        await entered(close)
        assert scenario.prepared_refs[0]() is not None
        assert "business" not in scenario.calls and "commit" not in scenario.calls
        close.release.set()
        with pytest.raises(TimeoutError):
            await task
        assert not store.poisoned and all(scenario.prepared_finalized)
        assert not scenario.driver_cancellations
    finally:
        scenario.unblock()
        await consume(task)


@pytest.mark.parametrize("error_class", [asyncpg.CheckViolationError, asyncpg.LockNotAvailableError,
                                        asyncpg.QueryCanceledError, asyncpg.SerializationError])
async def test_trustworthy_server_error_rolls_back_once_without_retry(context, error_class):
    scenario = Scenario(context)
    scenario.failures["business"] = error_class("private_database_diagnostic")
    store = store_for(context, scenario)
    with pytest.raises(context.module.ScanStoreError) as caught:
        await invoke(store, context)
    fixed(caught.value, "media_scan_store_unavailable")
    assert scenario.calls.count("business") == scenario.calls.count("rollback") == 1
    assert "commit" not in scenario.calls and not store.poisoned
    scenario.failures.clear()
    assert await invoke(store, context) == uid(3)
    assert len(scenario.connections) == 2 and scenario.calls.count("business") == 2


async def test_client_connection_error_cannot_be_laundered_by_rollback_and_close(context):
    scenario = Scenario(context)
    scenario.failures["business"] = asyncpg.ConnectionDoesNotExistError("private_wire_diagnostic")
    store = store_for(context, scenario)
    with pytest.raises(context.module.ScanStoreUnsettled) as caught:
        await invoke(store, context)
    fixed(caught.value, "media_scan_store_unsettled")
    assert scenario.calls[-2:] == ["rollback", "close1"]
    assert store._owned.rollback_ack and store._owned.closed and store.poisoned
    with pytest.raises(context.module.ScanStoreUnsettled):
        await invoke(store, context)
    assert len(scenario.connections) == 1


async def test_decode_failure_never_commits_or_publishes_untrusted_receipt(context, capsys, caplog):
    scenario = Scenario(context, "capture")
    scenario.raw = '{"private_payload_sentinel":"must_never_be_formatted"}'
    store = store_for(context, scenario)
    with pytest.raises(context.module.ScanStoreError) as caught:
        await invoke(store, context, "capture")
    fixed(caught.value, "media_scan_store_protocol_invalid")
    assert "commit" not in scenario.calls and scenario.calls[-2:] == ["rollback", "close1"]
    assert not store.poisoned
    output = capsys.readouterr()
    assert "private_payload_sentinel" not in output.out + output.err + caplog.text + str(caught.value)


@pytest.mark.parametrize("stage,tag", [("begin", "BEGIN "), ("commit", "ROLLBACK"), ("rollback", "ROLLBACK ")])
async def test_transaction_tags_are_exact_and_rollback_does_not_prove_unknown_commit(context, stage, tag):
    scenario = Scenario(context)
    scenario.tags[stage] = tag
    if stage == "rollback":
        scenario.failures["business"] = asyncpg.CheckViolationError("private_tag_failure")
    store = store_for(context, scenario)
    error_type = context.module.ScanStoreError if stage == "begin" else context.module.ScanStoreUnsettled
    with pytest.raises(error_type) as caught:
        await invoke(store, context)
    code = "media_scan_store_protocol_invalid" if stage == "begin" else "media_scan_store_unsettled"
    fixed(caught.value, code)
    assert store.poisoned is (stage != "begin")


async def test_lost_commit_ack_is_permanent_even_after_later_rollback_and_close(context):
    scenario = Scenario(context, "capture")
    scenario.commit_applied_before_error = True
    scenario.failures["commit"] = ConnectionResetError("private_commit_ack_lost")
    store = store_for(context, scenario)
    with pytest.raises(context.module.ScanStoreUnsettled) as caught:
        await invoke(store, context, "capture")
    fixed(caught.value, "media_scan_store_unsettled")
    assert scenario.durable_commits == 1 and "rollback" not in scenario.calls
    assert store.poisoned and store._owned.commit_unknown and store._lock.locked()
    connection = scenario.connections[0]
    assert await connection.execute("ROLLBACK") == "ROLLBACK"
    await connection.close()
    with pytest.raises(context.module.ScanStoreUnsettled):
        await invoke(store, context, "capture")
    with pytest.raises(context.module.ScanStoreUnsettled):
        await store.close()
    assert len(scenario.connections) == 1 and scenario.calls.count("business") == 1


async def test_close_error_after_known_commit_remains_unknown_despite_local_closed_flag(context):
    scenario = Scenario(context)
    scenario.close_marks_closed_before_error = True
    scenario.failures["close1"] = ConnectionResetError("private_close_failure")
    store = store_for(context, scenario)
    with pytest.raises(context.module.ScanStoreUnsettled):
        await invoke(store, context)
    assert store._owned.commit_ack and store._owned.wire_unknown and store.poisoned
    assert scenario.calls[-2:] == ["close1", "close2"] and scenario.connections[0].closed
    assert "rollback" not in scenario.calls


async def test_one_cleanup_deadline_retains_late_failure_and_never_releases_admission(context, caplog):
    scenario = Scenario(context)
    gate = scenario.gate("close1")
    scenario.failures["close1"] = RuntimeError("private_late_close_failure")
    store = store_for(context, scenario)
    loop = asyncio.get_running_loop()
    loop_failures = []
    previous_handler = loop.get_exception_handler()
    loop.set_exception_handler(lambda _loop, event: loop_failures.append(event))
    task = asyncio.create_task(invoke(store, context))
    owner = None
    try:
        await entered(gate)
        task.cancel("original_cancel")
        # Wait until the store has established its single cleanup budget.
        while store._owned.cleanup_deadline is None:
            await asyncio.sleep(0)
        owner = store._owned
        first_deadline = owner.cleanup_deadline
        task.cancel("second_cancel")
        await asyncio.sleep(0)
        task.cancel("third_cancel")
        with pytest.raises(context.module.ScanStoreUnsettled) as caught:
            await asyncio.wait_for(asyncio.shield(task), 6)
        fixed(caught.value, "media_scan_store_unsettled")
        assert owner.cleanup_deadline == first_deadline
        assert store.poisoned and store._owned is owner and store._lock.locked()
        assert not owner.task.done() and not scenario.driver_cancellations
        assert owner.prepared is scenario.prepared_refs[0]()
        before = list(scenario.calls)
        gate.release.set()
        await consume(owner.task)
        await consume(owner.cleanup_task)
        gc.collect()
        await asyncio.sleep(0)
        assert scenario.calls == before  # No late close retry, rollback or fresh budget.
        assert owner.cleanup_deadline == first_deadline and store.poisoned and store._lock.locked()
        with pytest.raises(context.module.ScanStoreUnsettled):
            await invoke(store, context)
        assert not loop_failures and "private_late_close_failure" not in caplog.text
    finally:
        scenario.unblock()
        await consume(task)
        if owner is not None:
            await consume(owner.task)
            await consume(owner.cleanup_task)
        loop.set_exception_handler(previous_handler)


@pytest.mark.parametrize("phase", ["_forward", "_settle"])
async def test_task_creation_failure_keeps_owned_state_and_closes_only_unstarted_local_coroutine(context, monkeypatch, phase):
    scenario = Scenario(context)
    if phase == "_settle":
        scenario.failures["business"] = asyncpg.CheckViolationError("private_before_cleanup")
    store = store_for(context, scenario)
    original_create_task = asyncio.create_task
    failed_coroutines = []

    def failing_create_task(coroutine, *args, **kwargs):
        if coroutine.cr_code.co_name == phase and coroutine.cr_frame.f_globals is context.module.__dict__:
            failed_coroutines.append(coroutine)
            raise RuntimeError("private_task_factory_failure")
        return original_create_task(coroutine, *args, **kwargs)

    monkeypatch.setattr(context.module.asyncio, "create_task", failing_create_task)
    with pytest.raises(context.module.ScanStoreUnsettled) as caught:
        await invoke(store, context)
    fixed(caught.value, "media_scan_store_unsettled")
    assert len(failed_coroutines) == 1
    assert inspect.getcoroutinestate(failed_coroutines[0]) == inspect.CORO_CLOSED
    assert store.poisoned and store._lock.locked() and store._owned.stop
    if phase == "_forward":
        assert scenario.calls == [] and store._owned.task is None
    else:
        assert "business" in scenario.calls and "rollback" not in scenario.calls and "close1" not in scenario.calls
        assert store._owned.task.done() and store._owned.cleanup_task is None


async def test_callback_attachment_failure_does_not_manually_close_a_task_owned_coroutine(context, monkeypatch):
    scenario = Scenario(context)
    store = store_for(context, scenario)
    original_create_task = asyncio.create_task
    returned = []

    class CallbackRejectingTask:
        def __init__(self, task):
            self.task = task

        def add_done_callback(self, _callback):
            raise RuntimeError("private_callback_attachment_failure")

    def callback_failure(coroutine, *args, **kwargs):
        task = original_create_task(coroutine, *args, **kwargs)
        if coroutine.cr_code.co_name == "_forward" and coroutine.cr_frame.f_globals is context.module.__dict__:
            wrapped = CallbackRejectingTask(task)
            returned.append(wrapped)
            return wrapped
        return task

    monkeypatch.setattr(context.module.asyncio, "create_task", callback_failure)
    with pytest.raises(context.module.ScanStoreUnsettled):
        await invoke(store, context)
    assert store._owned.task is returned[0] and store.poisoned and store._owned.stop
    coroutine = store._owned.forward_coroutine
    assert inspect.getcoroutinestate(coroutine) == inspect.CORO_CREATED
    # Stop is observed by the retained Task itself, rather than a closed-coroutine
    # RuntimeError. This seam does not claim arbitrary custom task-factory safety.
    with pytest.raises(TimeoutError):
        await returned[0].task
    assert scenario.calls == [] and inspect.getcoroutinestate(coroutine) == inspect.CORO_CLOSED


async def test_fixed_privacy_for_store_operation_and_errors(context, capsys, caplog):
    scenario = Scenario(context)
    gate = scenario.gate("business")
    store = store_for(context, scenario)
    task = asyncio.create_task(invoke(store, context))
    try:
        await entered(gate)
        assert repr(store) == "<ScannerSqlStore private>"
        assert repr(store._owned) == "<ScannerSqlOperation private>"
        for value in (store, store._owned):
            with pytest.raises(TypeError):
                vars(value)
            for operation in (copy.copy, copy.deepcopy, pickle.dumps, lambda obj: obj.__getstate__()):
                with pytest.raises(TypeError, match=r"^media_scan_store_private$"):
                    operation(value)
        assert context.module.INTEGRATION_APPROVED is False
        scenario.failures["business"] = asyncpg.CheckViolationError("private_sql_and_secret_sentinel")
        gate.release.set()
        with pytest.raises(context.module.ScanStoreError) as caught:
            await task
        fixed(caught.value, "media_scan_store_unavailable")
        output = capsys.readouterr()
        assert "private_sql_and_secret_sentinel" not in output.out + output.err + caplog.text
        assert context.request.lease_secret.hex() not in output.out + output.err + caplog.text
    finally:
        scenario.unblock()
        await consume(task)
