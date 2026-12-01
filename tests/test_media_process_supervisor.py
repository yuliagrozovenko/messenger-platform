"""Synthetic retained-process controller seams; root alone executes this file.

No real process, native handle, environment, credential, connection or database
is used. The fake store distinguishes an RPC result from its transaction's
commit acknowledgement; these checks are not physical-death or SQL evidence.
"""
from __future__ import annotations

import asyncio
import copy
from contextlib import asynccontextmanager
from contextvars import ContextVar
import hashlib
import json
import pickle
import subprocess
from uuid import UUID

import pytest
from sqlalchemy.exc import SQLAlchemyError

from messenger_platform_api import media_process_supervisor as supervisor
from messenger_platform_api.media_process_owner import MediaProcessOwner


DOMAIN = UUID("c6e868ee-7a1b-4c41-9144-9a51cef5a70c")
SUPERVISOR = UUID("39697e83-5f66-4c46-8ca4-e430940101cf")
HOST = UUID("ef49a456-a6fd-4421-960e-e008927af1d9")
OTHER_OWNER = UUID("ca599d4d-d1cb-4693-9878-7a6831d52ad7")
PRIVATE = "synthetic_supervisor_private_failure_must_not_escape"
UNAVAILABLE = "media_process_supervisor_unavailable"
NATIVE_UNAVAILABLE = "media_process_supervisor_native_unavailable"
_PREFIX = "SELECT public."
_ROLE = "messenger_media_supervisor"


def _proof(identity, exit_code=259):
    # Only this native seam constructs synthetic observations. No public
    # controller method accepts them from its caller.
    proof = object.__new__(supervisor.VerifiedOwnedProcessExit)
    object.__setattr__(proof, "identity", identity)
    object.__setattr__(proof, "exit_code", exit_code)
    return proof


class _Retained:
    def __init__(self, store):
        self.identity = supervisor.OwnedProcessIdentity(41, 0x123456789ABC)
        self.store, self.outcome, self.calls, self.closed = store, None, [], 0

    def wait_for_verified_exit(self, *, timeout_seconds):
        assert not self.store.sql_context.get(), "native_wait_inside_sql_transaction"
        self.calls.append(timeout_seconds)
        if isinstance(self.outcome, BaseException):
            raise self.outcome
        return self.outcome

    def close(self):
        assert not self.store.sql_context.get(), "native_close_inside_sql_transaction"
        self.closed += 1


class _Session:
    def __init__(self, store, transaction_id):
        self.store, self.transaction_id = store, transaction_id
        self.active = store.transaction_active
        self.row = copy.deepcopy(store.row)
        self.bindings = copy.deepcopy(store.bindings)
        self.rpc = None

    def in_transaction(self):
        return self.active

    async def scalar(self, statement, parameters=None):
        source = str(statement)
        if source == "SELECT current_user":
            self.store.roles.append(self.transaction_id)
            return self.store.role
        assert source.startswith(_PREFIX), "unexpected_controller_sql"
        name = source[len(_PREFIX):].split("(", 1)[0]
        assert self.rpc is None, "more_than_one_rpc_in_transaction"
        assert name in {
            "media_process_owner_register", "media_process_owner_mark_dead",
            "media_process_owner_discover", "media_process_receive_reap", "media_process_owner_retire",
        }
        self.rpc = name
        values = dict(parameters)
        self.store.calls.append((self.transaction_id, name, values))
        if self.store.pause_rpc == name:
            self.store.pause_rpc = None
            self.store.entered.set()
            await self.store.proceed.wait()
        self.store.raise_fault(name, "query")
        if self.store.reply is not None and self.store.reply[0] == name:
            _, result = self.store.reply
            self.store.reply = None
            return result
        if name == "media_process_owner_register":
            if self.row is None:
                self.row = {"registration": values, "state": "alive", "exit_code": None}
                return {"registered": True}
            assert self.row["registration"] == values, "registration_identity_changed_on_retry"
            if self.row["state"] != "alive":
                raise SQLAlchemyError(PRIVATE)
            return {"registered": False}
        assert values["domain_uuid"] == DOMAIN
        owner = values["owner_uuid"]
        if name == "media_process_owner_mark_dead":
            if self.row is None:
                raise SQLAlchemyError(PRIVATE)
            identity = {key: value for key, value in self.row["registration"].items()
                if key != "owner_secret_verifier"}
            assert {key: value for key, value in values.items() if key != "exit_code"} == identity
            first = self.row["state"] == "alive"
            if not first:
                assert self.row["exit_code"] == values["exit_code"]
            self.row.update(state="dead", exit_code=values["exit_code"])
            return {"marked": first}
        if name == "media_process_owner_discover":
            assert values == {"domain_uuid": DOMAIN, "owner_uuid": owner,
                "after_upload_uuid": None, "maximum": 8}
            assert self.row is None or self.row["state"] == "dead"
            items = [{key: value for key, value in item.items() if key != "owner_uuid"}
                for item in self.bindings if item["owner_uuid"] == owner]
            return {"items": sorted(items, key=lambda item: item["upload_id"])[:8]}
        if name == "media_process_receive_reap":
            assert self.row is not None and self.row["state"] == "dead"
            for item in self.bindings:
                if item["upload_id"] != str(values["upload_uuid"]):
                    continue
                if self.store.stale_upload == item["upload_id"]:
                    self.store.stale_upload = None
                    item.update(owner_uuid=OTHER_OWNER, lease_id=str(UUID(int=900)), generation=2)
                if (item["owner_uuid"] != owner or item["lease_id"] != str(values["lease_uuid"])
                        or item["generation"] != values["lease_generation"]):
                    return {"released": False}
                self.bindings.remove(item)
                return {"released": True}
            return {"released": False}
        assert name == "media_process_owner_retire"
        assert self.row is None or self.row["state"] == "dead"
        assert not any(item["owner_uuid"] == owner for item in self.bindings)
        retired = self.row is not None
        self.row = None
        return {"retired": retired}


class _Store:
    def __init__(self):
        self.row, self.bindings, self.calls, self.roles = None, [], [], []
        self.active, self.transactions, self.commits = 0, 0, []
        self.role, self.transaction_active = _ROLE, True
        self.fault, self.reply, self.pause_rpc, self.stale_upload = None, None, None, None
        self.entered, self.proceed = asyncio.Event(), asyncio.Event()
        self.before_commit = None
        self.sql_context = ContextVar("synthetic_supervisor_sql_context", default=False)

    def raise_fault(self, name, phase):
        if self.fault is not None and self.fault[:2] == (name, phase):
            _, _, failure = self.fault
            self.fault = None
            raise failure

    @asynccontextmanager
    async def transaction(self):
        self.transactions += 1
        session = _Session(self, self.transactions)
        self.active += 1
        token = self.sql_context.set(True)
        try:
            yield session
            assert session.rpc is not None, "empty_controller_transaction"
            if self.before_commit is not None:
                self.before_commit(session.rpc)
            self.row, self.bindings = session.row, session.bindings
            self.commits.append((session.transaction_id, session.rpc))
            # The durable state already changed. The caller did not receive ACK.
            self.raise_fault(session.rpc, "commit_ack")
        finally:
            session.active = False
            self.active -= 1
            self.sql_context.reset(token)

    def add_bindings(self, owner_id, count):
        self.bindings.extend({"upload_id": str(UUID(int=100 + i)), "lease_id": str(UUID(int=200 + i)),
            "generation": 1, "owner_uuid": owner_id} for i in range(count))


@pytest.fixture
def scene(monkeypatch):
    store = _Store()
    retained = _Retained(store)
    process = object.__new__(subprocess.Popen)
    process._child_created = False
    process.pid, process._handle, process.returncode = retained.identity.pid, 100, None
    captures, terminations = [], []

    def capture(value):
        assert value is process and store.active == 0
        captures.append(value)
        return retained

    def terminate():
        assert store.active == 0
        terminations.append(process)

    process.terminate = terminate
    monkeypatch.setattr(supervisor, "capture_owned_popen", capture)
    owned = supervisor.capture_owned_media_process(process, domain_id=DOMAIN, supervisor_id=SUPERVISOR,
        supervisor_epoch=1, host_id=HOST)
    assert captures == [process]
    yield store, process, retained, owned, terminations
    # Close only the synthetic duplicate. No child or native handle exists here.
    try:
        owned.close()
    except RuntimeError:
        pass


def _unavailable():
    return pytest.raises(RuntimeError, match="^" + UNAVAILABLE + "$")


def _no_capability(owned):
    with _unavailable():
        _ = owned.capability


async def _registered(scene, count=0):
    store, _, retained, owned, _ = scene
    capability = await owned.register(store.transaction)
    store.add_bindings(capability.owner_id, count)
    retained.outcome = _proof(retained.identity)
    assert owned.observe_exit(timeout_seconds=0) is retained.outcome
    return capability


async def test_capability_is_published_only_after_exact_registration_commit_ack(scene):
    store, _, retained, owned, _ = scene
    _no_capability(owned)
    store.before_commit = lambda name: _no_capability(owned)
    capability = await owned.register(store.transaction)
    assert type(capability) is MediaProcessOwner and owned.capability is capability
    assert capability.domain_id == DOMAIN and capability.owner_id.int != 0
    assert type(capability._secret) is bytes and len(capability._secret) == 32
    assert len(store.calls) == 1
    _, name, values = store.calls[0]
    assert name == "media_process_owner_register"
    assert values == {"domain_uuid": DOMAIN, "owner_uuid": capability.owner_id,
        "owner_secret_verifier": hashlib.sha256(capability._secret).digest(), "supervisor_uuid": SUPERVISOR,
        "supervisor_epoch": 1, "host_uuid": HOST, "driver": "windows-retained-v1",
        "native_pid": retained.identity.pid, "native_birth": retained.identity.creation_time_100ns}
    assert "owner_secret" not in values and capability._secret.hex() not in str(values)
    assert store.active == 0 and store.roles == [store.calls[0][0]]


async def test_lost_register_ack_reuses_same_identity_and_accepts_exact_false_replay(scene):
    store, _, _, owned, _ = scene
    store.fault = ("media_process_owner_register", "commit_ack", SQLAlchemyError(PRIVATE))
    with _unavailable() as error:
        await owned.register(store.transaction)
    assert PRIVATE not in str(error.value) and error.value.__suppress_context__
    _no_capability(owned)
    assert store.row is not None and store.row["state"] == "alive"
    original = dict(store.calls[0][2])
    capability = await owned.register(store.transaction)
    assert owned.capability is capability and store.calls[1][2] == original
    assert capability.owner_id == original["owner_uuid"]
    assert len(store.commits) == 2 and len(store.calls) == 2


async def test_distinct_owned_children_get_fresh_incarnations_and_independent_private_secrets(scene, monkeypatch):
    first_store, _, _, first, _ = scene
    first_capability = await first.register(first_store.transaction)
    second_store = _Store()
    second_retained = _Retained(second_store)
    second_retained.identity = supervisor.OwnedProcessIdentity(42, 0x123456789ABD)
    second_process = object.__new__(subprocess.Popen)
    second_process._child_created = False
    second_process.pid, second_process._handle, second_process.returncode = 42, 101, None

    def capture(value):
        assert value is second_process
        return second_retained

    monkeypatch.setattr(supervisor, "capture_owned_popen", capture)
    second = supervisor.capture_owned_media_process(second_process, domain_id=DOMAIN, supervisor_id=SUPERVISOR,
        supervisor_epoch=1, host_id=HOST)
    try:
        second_capability = await second.register(second_store.transaction)
        assert second_capability.owner_id != first_capability.owner_id
        assert second_capability._secret != first_capability._secret
        assert first_store.calls[0][2]["owner_secret_verifier"] != second_store.calls[0][2]["owner_secret_verifier"]
    finally:
        second.close()


@pytest.mark.parametrize("field,value", [
    ("domain_id", UUID(int=0)), ("domain_id", str(DOMAIN)),
    ("supervisor_id", None), ("host_id", UUID(int=0)),
    ("supervisor_epoch", True), ("supervisor_epoch", 0), ("supervisor_epoch", 1 << 63),
])
def test_invalid_capture_identity_fails_before_native_capture(monkeypatch, field, value):
    def forbidden(*args, **kwargs):
        pytest.fail("invalid_input_reached_native_capture")

    monkeypatch.setattr(supervisor, "capture_owned_popen", forbidden)
    process = object.__new__(subprocess.Popen)
    process._child_created = False
    values = {"domain_id": DOMAIN, "supervisor_id": SUPERVISOR, "supervisor_epoch": 1, "host_id": HOST}
    values[field] = value
    with pytest.raises(ValueError, match="^media_process_supervisor_invalid$"):
        supervisor.capture_owned_media_process(process, **values)


async def test_controller_and_capability_have_no_automatic_private_serialization(scene):
    store, _, retained, owned, _ = scene
    capability = await owned.register(store.transaction)
    verifier = store.calls[0][2]["owner_secret_verifier"]
    for private in (capability._secret.hex(), verifier.hex(), str(DOMAIN), str(capability.owner_id),
            str(HOST), str(SUPERVISOR), str(retained.identity.creation_time_100ns)):
        assert private not in repr(owned) and private not in str(owned)
    for encode in (vars, json.dumps, pickle.dumps, copy.copy, copy.deepcopy):
        with pytest.raises(TypeError):
            encode(owned)
    with pytest.raises((ValueError, TypeError)):
        supervisor.OwnedMediaProcess()


async def test_live_timeout_and_termination_request_never_authorize_sql_recovery(scene):
    store, process, retained, owned, terminations = scene
    await owned.register(store.transaction)
    before = list(store.calls)
    assert owned.observe_exit(timeout_seconds=0) is None
    owned.request_termination()
    assert terminations == [process] and process.returncode is None
    assert owned.observe_exit(timeout_seconds=0.01) is None
    with _unavailable():
        await owned.reconcile(store.transaction)
    assert store.calls == before and retained.outcome is None


async def test_termination_request_permanently_fences_capability_and_public_registration_before_death(scene):
    store, process, retained, owned, terminations = scene
    await owned.register(store.transaction)
    before = list(store.calls)
    owned.request_termination()
    assert terminations == [process] and process.returncode is None
    _no_capability(owned)
    with _unavailable():
        await owned.register(store.transaction)
    with _unavailable():
        await owned.reconcile(store.transaction)
    assert store.calls == before and retained.outcome is None
    # A termination request only fenced bootstrap; exact native death is still
    # necessary and remains usable for later durable reconciliation.
    retained.outcome = _proof(retained.identity)
    assert owned.observe_exit(timeout_seconds=0) is retained.outcome
    assert await owned.reconcile(store.transaction) == 0
    assert store.row is None and not store.bindings


async def test_ambiguous_termination_failure_also_permanently_fences_bootstrap_but_preserves_exact_recovery(scene):
    store, process, retained, owned, terminations = scene
    await owned.register(store.transaction)
    before = list(store.calls)

    def ambiguous_termination():
        terminations.append(process)
        raise OSError(PRIVATE)

    process.terminate = ambiguous_termination
    with pytest.raises(RuntimeError, match="^" + NATIVE_UNAVAILABLE + "$") as error:
        owned.request_termination()
    assert PRIVATE not in str(error.value) and error.value.__suppress_context__
    assert terminations == [process] and process.returncode is None
    _no_capability(owned)
    with _unavailable():
        await owned.register(store.transaction)
    assert owned.observe_exit(timeout_seconds=0) is None
    with _unavailable():
        await owned.reconcile(store.transaction)
    assert store.calls == before
    retained.outcome = _proof(retained.identity)
    assert owned.observe_exit(timeout_seconds=0) is retained.outcome
    assert await owned.reconcile(store.transaction) == 0
    assert store.row is None and not store.bindings


async def test_no_public_method_accepts_caller_supplied_death_proof(scene):
    store, _, retained, owned, _ = scene
    proof = _proof(retained.identity)
    with pytest.raises(TypeError):
        await owned.reconcile(store.transaction, proof=proof)
    with pytest.raises(TypeError):
        owned.observe_exit(timeout_seconds=0, proof=proof)
    assert not store.calls and not retained.calls
    _no_capability(owned)


@pytest.mark.parametrize("malformed", ["wrong-type", "wrong-identity-type", "wrong-pid", "wrong-birth",
    "bool-exit", "negative-exit", "oversized-exit"])
def test_native_seam_must_return_exact_matching_typed_exit(scene, malformed):
    store, _, retained, owned, _ = scene
    identity, exit_code = retained.identity, 259
    if malformed == "wrong-identity-type":
        identity = object()
    elif malformed == "wrong-pid":
        identity = supervisor.OwnedProcessIdentity(identity.pid + 1, identity.creation_time_100ns)
    elif malformed == "wrong-birth":
        identity = supervisor.OwnedProcessIdentity(identity.pid, identity.creation_time_100ns + 1)
    elif malformed == "bool-exit":
        exit_code = True
    elif malformed == "negative-exit":
        exit_code = -1
    elif malformed == "oversized-exit":
        exit_code = 1 << 32
    retained.outcome = object() if malformed == "wrong-type" else _proof(identity, exit_code)
    with pytest.raises(RuntimeError, match="^" + NATIVE_UNAVAILABLE + "$"):
        owned.observe_exit(timeout_seconds=0)
    assert not store.calls
    _no_capability(owned)


def test_native_failure_is_private_and_cannot_later_silently_mint_death_proof(scene):
    store, _, retained, owned, _ = scene
    retained.outcome = OSError(PRIVATE)
    with pytest.raises(RuntimeError, match="^" + NATIVE_UNAVAILABLE + "$") as error:
        owned.observe_exit(timeout_seconds=0)
    assert PRIVATE not in str(error.value) and error.value.__suppress_context__
    retained.outcome = _proof(retained.identity)
    with pytest.raises(RuntimeError, match="^" + NATIVE_UNAVAILABLE + "$"):
        owned.observe_exit(timeout_seconds=0)
    assert len(retained.calls) == 1 and not store.calls


async def test_exact_eight_bindings_recover_one_rpc_per_transaction_and_repeated_recovery_is_empty(scene, monkeypatch):
    store, _, retained, owned, _ = scene
    await _registered(scene, 8)
    assert len(retained.calls) == 1
    _no_capability(owned)
    budgets, real_timeout = [], asyncio.timeout

    def budget(seconds):
        budgets.append(seconds)
        return real_timeout(seconds)

    monkeypatch.setattr(supervisor.asyncio, "timeout", budget)
    assert await owned.reconcile(store.transaction) == 8
    assert budgets == [10], "reconciliation_budget_restarted_per_rpc_or_commit"
    names = [name for _, name, _ in store.calls]
    assert names == ["media_process_owner_register", "media_process_owner_mark_dead",
        "media_process_owner_discover", *["media_process_receive_reap"] * 8,
        "media_process_owner_discover", "media_process_owner_retire"]
    assert len({transaction for transaction, _, _ in store.calls}) == len(store.calls)
    assert len(store.roles) == len(store.calls) and store.active == 0
    assert store.row is None and not store.bindings
    assert store.commits == [(transaction, name) for transaction, name, _ in store.calls]
    before = list(store.calls)
    assert await owned.reconcile(store.transaction) == 0
    assert store.calls == before and len(retained.calls) == 1
    with _unavailable():
        await owned.register(store.transaction)
    assert store.calls == before


async def test_stale_discovery_cannot_release_new_owner_generation(scene):
    store, _, _, owned, _ = scene
    await _registered(scene, 1)
    store.stale_upload = store.bindings[0]["upload_id"]
    assert await owned.reconcile(store.transaction) == 0
    assert store.row is None
    assert store.bindings == [{"upload_id": str(UUID(int=100)), "lease_id": str(UUID(int=900)),
        "generation": 2, "owner_uuid": OTHER_OWNER}]


async def test_retirement_requires_fresh_empty_final_discovery_and_retry_remains_bounded(scene):
    store, _, _, owned, _ = scene
    await _registered(scene, 1)
    store.reply = ("media_process_owner_discover", {"items": []})
    with _unavailable():
        await owned.reconcile(store.transaction)
    assert store.row["state"] == "dead" and len(store.bindings) == 1
    assert not any(name == "media_process_owner_retire" for _, name, _ in store.calls)
    assert await owned.reconcile(store.transaction) == 1
    assert store.row is None and not store.bindings


@pytest.mark.parametrize("rpc", ["media_process_owner_mark_dead", "media_process_receive_reap",
    "media_process_owner_retire"])
async def test_lost_recovery_commit_ack_retries_exact_facts_without_register_or_native_reobservation(scene, rpc):
    store, _, retained, owned, _ = scene
    await _registered(scene, 1)
    store.fault = (rpc, "commit_ack", SQLAlchemyError(PRIVATE))
    with _unavailable() as error:
        await owned.reconcile(store.transaction)
    assert PRIVATE not in str(error.value) and error.value.__suppress_context__
    _no_capability(owned)
    assert await owned.reconcile(store.transaction) == (1 if rpc == "media_process_owner_mark_dead" else 0)
    assert store.row is None and not store.bindings and len(retained.calls) == 1
    calls = [values for _, name, values in store.calls if name == rpc]
    if rpc == "media_process_receive_reap":
        # The unknown-ACK release really committed, so fresh discovery is empty.
        # Do not invent an acknowledged release or recreate the old binding.
        assert len(calls) == 1
    else:
        assert len(calls) == 2 and calls[0] == calls[1]
    assert len([name for _, name, _ in store.calls if name == "media_process_owner_register"]) == 1
    before = list(store.calls)
    with _unavailable():
        await owned.register(store.transaction)
    assert store.calls == before


@pytest.mark.parametrize("phase", ["query", "commit_ack"])
@pytest.mark.parametrize("kind", ["timeout", "cancelled"])
async def test_original_timeout_and_cancellation_survive_without_resetting_registration_identity(scene, phase, kind):
    store, _, _, owned, _ = scene
    failure = TimeoutError(PRIVATE) if kind == "timeout" else asyncio.CancelledError(PRIVATE)
    store.fault = ("media_process_owner_register", phase, failure)
    with pytest.raises(type(failure)) as error:
        await owned.register(store.transaction)
    assert error.value is failure and store.active == 0
    _no_capability(owned)
    first = dict(store.calls[0][2])
    capability = await owned.register(store.transaction)
    assert store.calls[1][2] == first and capability.owner_id == first["owner_uuid"]


async def test_database_outage_keeps_proof_and_permanently_disables_registration_until_recovery_retry(scene):
    store, _, retained, owned, _ = scene
    await _registered(scene, 2)
    store.fault = ("media_process_owner_mark_dead", "query", SQLAlchemyError(PRIVATE))
    with _unavailable():
        await owned.reconcile(store.transaction)
    assert store.row["state"] == "alive" and len(store.bindings) == 2
    _no_capability(owned)
    before = list(store.calls)
    with _unavailable():
        await owned.register(store.transaction)
    assert store.calls == before
    # Even if the native seam becomes unavailable, the exact cached observation
    # remains sufficient for the same pending SQL reconciliation.
    retained.outcome = AssertionError("native_observation_must_be_cached")
    assert await owned.reconcile(store.transaction) == 2
    assert store.row is None and not store.bindings and len(retained.calls) == 1


async def test_cached_exact_exit_survives_observation_duplicate_close_for_pending_database_recovery(scene):
    store, _, retained, owned, terminations = scene
    await _registered(scene, 1)
    owned.close()
    assert retained.closed == 1 and not terminations
    _no_capability(owned)
    assert await owned.reconcile(store.transaction) == 1
    assert store.row is None and not store.bindings and len(retained.calls) == 1


async def test_missing_owner_after_ack_is_not_death_or_permission_to_register_again(scene):
    store, _, retained, owned, _ = scene
    await _registered(scene)
    store.row = None
    for _ in range(2):
        with _unavailable():
            await owned.reconcile(store.transaction)
    names = [name for _, name, _ in store.calls]
    assert names == ["media_process_owner_register", "media_process_owner_mark_dead", "media_process_owner_mark_dead"]
    assert len(retained.calls) == 1 and store.row is None
    with _unavailable():
        await owned.register(store.transaction)
    assert [name for _, name, _ in store.calls] == names


@pytest.mark.parametrize("phase", ["query", "commit_ack"])
async def test_dead_child_with_uncertain_registration_settles_exact_identity_before_first_death_attempt(scene, phase):
    store, _, retained, owned, _ = scene
    store.fault = ("media_process_owner_register", phase, SQLAlchemyError(PRIVATE))
    with _unavailable():
        await owned.register(store.transaction)
    initial = dict(store.calls[0][2])
    assert (store.row is None) is (phase == "query")
    retained.outcome = _proof(retained.identity)
    assert owned.observe_exit(timeout_seconds=0) is retained.outcome
    _no_capability(owned)
    assert await owned.reconcile(store.transaction) == 0
    assert store.row is None and not store.bindings
    calls = [(name, values) for _, name, values in store.calls]
    assert [name for name, _ in calls] == ["media_process_owner_register", "media_process_owner_register",
        "media_process_owner_mark_dead", "media_process_owner_discover", "media_process_owner_discover",
        "media_process_owner_retire"]
    assert calls[0][1] == calls[1][1] == initial
    before = list(store.calls)
    with _unavailable():
        await owned.register(store.transaction)
    assert store.calls == before and store.row is None


async def test_inflight_and_queued_registration_settle_before_recovery_and_cannot_resurrect_retired_owner(scene):
    store, _, retained, owned, _ = scene
    store.pause_rpc = "media_process_owner_register"
    first = asyncio.create_task(owned.register(store.transaction))
    await store.entered.wait()
    second = asyncio.create_task(owned.register(store.transaction))
    # Queue the second registration behind the first controller operation.
    await asyncio.sleep(0)
    _no_capability(owned)
    retained.outcome = _proof(retained.identity)
    assert owned.observe_exit(timeout_seconds=0) is retained.outcome
    recovery = asyncio.create_task(owned.reconcile(store.transaction))
    # Reconcile must fence registration before awaiting the occupied control lock.
    await asyncio.sleep(0)
    store.proceed.set()
    for task in (first, second):
        with _unavailable():
            await task
    assert await recovery == 0
    assert store.row is None and not store.bindings
    names = [name for _, name, _ in store.calls]
    assert names == ["media_process_owner_register", "media_process_owner_mark_dead",
        "media_process_owner_discover", "media_process_owner_discover", "media_process_owner_retire"]
    before = list(store.calls)
    for _ in range(2):
        with _unavailable():
            await owned.register(store.transaction)
    assert store.calls == before and store.row is None


@pytest.mark.parametrize("result", [None, {"registered": 1}, {"registered": True, "private": PRIVATE}])
async def test_malformed_registration_ack_does_not_publish_capability(scene, result):
    store, _, _, owned, _ = scene
    store.reply = ("media_process_owner_register", result)
    with _unavailable() as error:
        await owned.register(store.transaction)
    assert PRIVATE not in str(error.value)
    _no_capability(owned)


@pytest.mark.parametrize("fault", ["wrong-role", "inactive-transaction"])
async def test_controller_requires_exact_narrow_role_and_callers_active_transaction(scene, fault):
    store, _, _, owned, _ = scene
    if fault == "wrong-role":
        store.role = "postgres"
    else:
        store.transaction_active = False
    with _unavailable():
        await owned.register(store.transaction)
    assert not store.calls and store.row is None
    _no_capability(owned)


@pytest.mark.parametrize("malformed", ["over-eight", "duplicate", "noncanonical-uuid", "bool-generation"])
async def test_discovery_is_bounded_and_strict_before_any_reap_or_retire(scene, malformed):
    store, _, _, owned, _ = scene
    await _registered(scene)
    items = [{"upload_id": str(UUID(int=100 + i)), "lease_id": str(UUID(int=200 + i)), "generation": 1}
        for i in range(9 if malformed == "over-eight" else 1)]
    if malformed == "duplicate":
        items.append(dict(items[0]))
    elif malformed == "noncanonical-uuid":
        items[0]["upload_id"] = UUID(items[0]["upload_id"]).hex
    elif malformed == "bool-generation":
        items[0]["generation"] = True
    store.reply = ("media_process_owner_discover", {"items": items})
    with _unavailable():
        await owned.reconcile(store.transaction)
    assert store.row["state"] == "dead"
    assert not any(name in {"media_process_receive_reap", "media_process_owner_retire"}
        for _, name, _ in store.calls)


def test_closing_only_duplicate_never_requests_termination_and_revokes_future_capability(scene):
    store, _, retained, owned, terminations = scene
    owned.close()
    assert retained.closed == 1 and not terminations and not retained.calls and not store.calls
    _no_capability(owned)
    owned.close()
    assert retained.closed == 1


def test_busy_native_lifetime_observation_does_not_close_or_terminate_or_authorize_recovery(scene):
    store, _, retained, owned, terminations = scene
    assert owned._lifetime_lock.acquire(blocking=False)
    try:
        assert owned.observe_exit(timeout_seconds=0) is None
        with pytest.raises(RuntimeError, match="^" + NATIVE_UNAVAILABLE + "$"):
            owned.close()
        with pytest.raises(RuntimeError, match="^" + NATIVE_UNAVAILABLE + "$"):
            owned.request_termination()
        _no_capability(owned)
    finally:
        owned._lifetime_lock.release()
    assert not retained.calls and not retained.closed and not terminations and not store.calls
