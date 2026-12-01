"""Worker protocol checks: scripted SQL seams, real AEAD, no native decoder.

The inspector method is patched; the actual bridge and bounded blob crypto run.
These tests cannot qualify SQL predicates, physical process cleanup or antivirus.
"""
from __future__ import annotations

import asyncio
import copy
from contextlib import asynccontextmanager
from dataclasses import replace
import hashlib
import gc
import importlib.util
import json
from pathlib import Path
import pickle
import sys
import threading
from uuid import UUID, uuid4
import weakref

import pytest

from messenger_platform_api.media_blob_crypto import MediaBlobBinding, MediaKeyRing, seal_blob
from messenger_platform_jobs.media_inspection import InspectionContainmentError, InspectionResult, MediaInspector
from messenger_platform_jobs.media_scan_types import (
    CaptureReceipt, ProjectionReceipt, ScanClaim, ScanDescriptor, ScanEnvelope,
)


PAYLOAD = b"local synthetic scanner text"
TENANT, ACCOUNT, WORKER, JOB = (UUID(int=value) for value in (1, 2, 3, 4))


@pytest.fixture
def worker_module():
    path = (Path(__file__).resolve().parents[1] / "apps/jobs/messenger_platform_jobs/media_scan_worker.py")
    name = "_media_scan_worker_test_" + uuid4().hex
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    try:
        spec.loader.exec_module(module)
        # Each test owns an isolated synthetic process-admission seam.
        module._PROCESS_PERMIT = threading.BoundedSemaphore(1)
        module._PROCESS_POISON = threading.Event()
        yield module
    finally:
        sys.modules.pop(name, None)


async def bounded(awaitable, seconds=1.0):
    return await asyncio.wait_for(awaitable, timeout=seconds)


async def settle_injected(task, release):
    """Always drain a deliberately cancellation-suppressing injected operation."""
    release.set()
    if task is not None and not task.done():
        task.cancel()
    if task is not None:
        await bounded(asyncio.gather(task, return_exceptions=True))


async def test_late_private_failure_is_consumed_without_releasing_poisoned_admission(setup, monkeypatch):
    module, store, _, _, make = setup
    release = asyncio.Event()
    never = asyncio.Event()
    consumed, reported = [], []
    original_consumer = module._consume_owned_failure

    def consume(task):
        consumed.append((id(task), task.done(), task.cancelled()))
        original_consumer(task)

    async def late_failure():
        try:
            await never.wait()
        except asyncio.CancelledError:
            await release.wait()
            raise RuntimeError("synthetic private SQL parameters must not be logged")

    monkeypatch.setattr(module, "_consume_owned_failure", consume)
    store.before["discover_project"] = [late_failure]
    worker = make(turn_seconds=0.03, cleanup_seconds=0.03)
    loop = asyncio.get_running_loop()
    previous_handler = loop.get_exception_handler()
    loop.set_exception_handler(lambda _loop, context: reported.append(context))
    task = None
    try:
        with pytest.raises(module.ScanWorkerError, match="media_scan_worker_cleanup_unconfirmed"):
            await bounded(worker.turn())
        task = worker._owned_task
        assert task is not None and not task.done()
        assert worker.poisoned and worker._has_permit
        release.set()
        async with asyncio.timeout(0.5):
            while not task.done():
                await asyncio.sleep(0.001)
        await asyncio.sleep(0)
        assert consumed == [(id(task), True, False)]
        assert worker.poisoned and worker._has_permit and worker._owned_task is task
        assert not module._PROCESS_PERMIT.acquire(blocking=False)
        reference = weakref.ref(task)
        task = None
        del worker
        gc.collect()
        await asyncio.sleep(0)
        assert reference() is None
        assert reported == []
    finally:
        loop.set_exception_handler(previous_handler)
        if task is not None:
            await settle_injected(task, release)
        else:
            release.set()


class Store:
    def __init__(self, module, keyring, *, candidate=JOB):
        self.module, self.keyring, self.candidate = module, keyring, candidate
        self.events = []
        self.active = 0
        self.before = {}
        self.after = {}
        self.claim_record = None
        self.capture_record = None
        self.project_record = None
        self.discovered_project = None
        self.claim_calls = []
        self.capture_calls = []
        self.finish_calls = []
        self.project_calls = []
        self.envelope_changes = {}
        self.capture_reply = None
        self.project_reply = None

    async def hook(self, mapping, method):
        queue = mapping.get(method, [])
        if queue:
            await queue.pop(0)()

    @asynccontextmanager
    async def transaction(self, name):
        self.active += 1
        self.events.append((name, "enter"))
        try:
            await self.hook(self.before, name)
            yield
            await self.hook(self.after, name)
        finally:
            self.active -= 1
            self.events.append((name, "exit"))

    async def discover(self, tenant_id, account_id, *, purpose, after_created_at,
                       after_job_uuid, maximum, deadline):
        assert (tenant_id, account_id, maximum, after_created_at, after_job_uuid) == (TENANT, ACCOUNT, 1, None, None)
        async with self.transaction("discover_" + purpose):
            return self.discovered_project if purpose == "project" else self.candidate

    async def claim(self, request, *, lookup_only, deadline):
        self.claim_calls.append((request, lookup_only, deadline))
        async with self.transaction("claim"):
            if self.claim_record is None and not lookup_only:
                stamp = 1_800_000_000_000_000
                descriptor = ScanDescriptor(UUID(int=7), UUID(int=8), UUID(int=9), 2, 1,
                    len(PAYLOAD), hashlib.sha256(PAYLOAD).hexdigest(), "text/plain")
                self.claim_record = ScanClaim(request, descriptor, 1, stamp, stamp + 45_000_000,
                    stamp + 1, stamp + 3_600_000_000)
            self.events.append(("claim", "commit_ack_boundary"))
            return self.claim_record

    async def read_envelope(self, claim, *, deadline):
        async with self.transaction("read"):
            request, descriptor = claim.request, claim.descriptor
            binding = MediaBlobBinding(request.tenant_id, request.account_id,
                descriptor.conversation_id, descriptor.upload_id, descriptor.blob_id,
                descriptor.sha256, descriptor.byte_length, descriptor.media_type)
            encrypted = seal_blob(binding, PAYLOAD, self.keyring)
            values = {"claim": claim, "key_id": encrypted.key_id, "ciphertext": encrypted.ciphertext,
                "payload_nonce": encrypted.payload_nonce, "wrapped_dek": encrypted.wrapped_dek,
                "wrap_nonce": encrypted.wrap_nonce, "aad_version": encrypted.aad_version,
                "wrap_version": encrypted.wrap_version}
            values.update(self.envelope_changes)
            return ScanEnvelope(**values)

    async def find_observation(self, reference, *, deadline):
        async with self.transaction("find"):
            if self.capture_record is None:
                return None
            assert self.capture_record.reference == reference
            return replace(self.capture_record, replay=True)

    async def capture(self, claim, observation, *, deadline):
        self.capture_calls.append((claim, observation, deadline))
        async with self.transaction("capture"):
            assert observation.claim is claim
            self.capture_record = CaptureReceipt(observation.reference(), claim.claimed_at_us + 2)
            self.events.append(("capture", "commit_ack_boundary"))
            return self.capture_reply or self.capture_record

    async def project(self, reference, *, deadline):
        self.project_calls.append((reference, deadline))
        async with self.transaction("project"):
            if self.project_record is None:
                self.project_record = ProjectionReceipt(reference, UUID(int=12), "retry_wait",
                    1_800_000_000_000_003, 1_800_000_030_000_002)
            return self.project_reply or self.project_record

    async def finish_cleanup(self, claim, finish_id, code, *, deadline):
        self.finish_calls.append((claim, finish_id, code, deadline))
        async with self.transaction("finish"):
            return "already_settled" if self.capture_record is not None else "settled"


@pytest.fixture
def setup(worker_module, monkeypatch):
    keyring = MediaKeyRing("test_key", {"test_key": b"k" * 32})
    store = Store(worker_module, keyring)
    inspections = []

    async def inspect(self, data, media_type):
        assert store.active == 0
        assert ("claim", "exit") in store.events and ("read", "exit") in store.events
        assert data == PAYLOAD and media_type == "text/plain"
        inspections.append(data)
        store.events.append(("inspect", "settled"))
        return InspectionResult("structural_ok", "structural_ok", media_type, len(data),
            hashlib.sha256(data).hexdigest(), (("private_detail_is_not_persisted", True),))

    monkeypatch.setattr(MediaInspector, "inspect", inspect)

    def make(*, selected_store=store, **limits):
        return worker_module.ScannerWorker(selected_store, keyring, MediaInspector(),
            tenant_id=TENANT, account_id=ACCOUNT, worker_id=WORKER, **limits)

    return worker_module, store, keyring, inspections, make


async def fail_private():
    raise RuntimeError("private SQL parameters and identity must not appear")


async def test_claim_ack_read_closed_sql_real_aead_then_capture_and_project(setup):
    module, store, _, inspections, make = setup
    worker = make()
    assert await bounded(worker.turn()) is module.ScanTurnOutcome.PROJECTED
    names = store.events
    assert names.index(("claim", "exit")) < names.index(("read", "enter"))
    assert names.index(("read", "exit")) < names.index(("inspect", "settled"))
    assert names.index(("inspect", "settled")) < names.index(("capture", "enter"))
    assert names.index(("capture", "exit")) < names.index(("project", "enter"))
    assert inspections == [PAYLOAD] and store.active == 0
    assert store.capture_calls[0][2] <= store.claim_calls[0][2]
    assert worker.pending_capture is None and store.finish_calls == []
    body = store.capture_calls[0][1].canonical_bytes()
    assert b"private_detail" not in body and b"av_gate_closed" in body
    await worker.close()


async def test_durable_project_discovery_wins_without_claim_or_payload(setup):
    module, store, _, inspections, make = setup
    worker = make()
    assert await bounded(worker.turn()) is module.ScanTurnOutcome.PROJECTED
    reference = store.capture_record.reference
    store.discovered_project, store.project_record = reference, None
    store.claim_calls.clear()
    before = len(inspections)
    assert await bounded(worker.turn()) is module.ScanTurnOutcome.PROJECTED
    assert store.claim_calls == [] and len(inspections) == before
    assert store.events[-4:] == [("discover_project", "enter"), ("discover_project", "exit"),
                                ("project", "enter"), ("project", "exit")]
    await worker.close()


async def test_project_failure_preserves_captured_ref_and_never_rescans(setup):
    module, store, _, inspections, make = setup
    store.before["project"] = [fail_private]
    worker = make()
    with pytest.raises(module.ScanWorkerError) as caught:
        await bounded(worker.turn())
    assert caught.value.phase is module.ScanPhase.PROJECT
    assert str(caught.value) == "media_scan_worker_unavailable"
    assert "private SQL" not in repr(caught.value) and caught.value.__suppress_context__
    assert store.capture_record is not None and worker.pending_capture is None
    assert await bounded(worker.turn()) is module.ScanTurnOutcome.PROJECTED
    assert len(inspections) == len(store.capture_calls) == len(store.claim_calls) == 1
    assert len(store.project_calls) == 2
    await worker.close()


async def test_lost_capture_ack_finds_same_pair_without_native_repeat(setup):
    module, store, _, inspections, make = setup
    store.after["capture"] = [fail_private]
    worker = make()
    with pytest.raises(module.ScanWorkerError) as caught:
        await bounded(worker.turn())
    assert caught.value.phase is module.ScanPhase.CAPTURE
    pending = worker.pending_capture
    assert pending is not None and pending.observation is store.capture_calls[0][1]
    assert await bounded(worker.turn()) is module.ScanTurnOutcome.PROJECTED
    assert len(inspections) == len(store.capture_calls) == 1
    assert store.finish_calls == [] and worker.pending_capture is None
    await worker.close()


async def test_lost_claim_ack_uses_lookup_only_same_nonce_before_native(setup):
    module, store, _, inspections, make = setup
    store.after["claim"] = [fail_private]
    worker = make()
    with pytest.raises(module.ScanWorkerError):
        await bounded(worker.turn())
    assert inspections == []
    original = store.claim_calls[0][0]
    assert await bounded(worker.turn()) is module.ScanTurnOutcome.PROJECTED
    assert [row[1] for row in store.claim_calls] == [False, True]
    assert store.claim_calls[1][0] is original
    assert len(inspections) == 1
    await worker.close()


async def test_late_claim_recovery_returns_history_then_finishes_without_read(setup):
    module, store, _, inspections, make = setup
    store.after["claim"] = [fail_private]
    worker = make(turn_seconds=0.04, cleanup_seconds=0.3)
    with pytest.raises(module.ScanWorkerError):
        await bounded(worker.turn())
    await asyncio.sleep(max(0, worker._attempt_deadline - asyncio.get_running_loop().time()) + 0.02)
    assert await bounded(worker.turn()) is module.ScanTurnOutcome.ATTEMPT_FINISHED
    assert [row[1] for row in store.claim_calls] == [False, True]
    assert inspections == [] and ("read", "enter") not in store.events
    assert store.finish_calls[0][2] == "attempt_deadline"
    await worker.close()


async def test_deadline_ambiguous_claim_absent_never_reacquires(setup):
    module, store, _, inspections, make = setup
    release = asyncio.Event()
    store.before["claim"] = [release.wait]
    worker = make(turn_seconds=0.03, cleanup_seconds=0.3)
    try:
        with pytest.raises(TimeoutError):
            await bounded(worker.turn())
        assert store.claim_record is None and inspections == []
        assert await bounded(worker.turn()) is module.ScanTurnOutcome.CLAIM_ABSENT
        assert [row[1] for row in store.claim_calls] == [False, True]
        assert store.claim_calls[0][0] is store.claim_calls[1][0]
        assert store.capture_calls == [] and store.finish_calls == []
        await worker.close()
    finally:
        release.set()


async def test_capture_after_original_deadline_is_find_only_then_no_verdict_finish(setup):
    module, store, _, inspections, make = setup
    release = asyncio.Event()
    store.before["capture"] = [release.wait]
    worker = make(turn_seconds=0.05, cleanup_seconds=0.3)
    try:
        with pytest.raises(TimeoutError):
            await bounded(worker.turn())
        original = worker.pending_capture
        assert original is not None and store.capture_record is None
        # Proactor timers can fire before the monotonic deadline. This case
        # specifically exercises recovery after it, not an early timeout retry.
        await asyncio.sleep(max(0, original.original_deadline
            - asyncio.get_running_loop().time()) + 0.025)
        assert await bounded(worker.turn()) is module.ScanTurnOutcome.ATTEMPT_FINISHED
        assert len(store.capture_calls) == len(inspections) == 1
        assert store.finish_calls[0][2] == "attempt_deadline"
        assert worker.pending_capture is None
        await worker.close()
    finally:
        release.set()


async def test_capture_committed_before_timeout_is_found_after_deadline_without_finish(setup):
    module, store, _, inspections, make = setup
    release = asyncio.Event()
    store.after["capture"] = [release.wait]
    worker = make(turn_seconds=0.05, cleanup_seconds=0.3)
    try:
        with pytest.raises(TimeoutError):
            await bounded(worker.turn())
        assert store.capture_record is not None and worker.pending_capture is not None
        assert await bounded(worker.turn()) is module.ScanTurnOutcome.PROJECTED
        assert len(store.capture_calls) == len(inspections) == 1
        assert store.finish_calls == []
        await worker.close()
    finally:
        release.set()


async def test_original_budget_includes_discovery_and_does_not_extend_at_claim(setup):
    module, store, _, inspections, make = setup
    seen_deadlines = []

    async def delay():
        await asyncio.sleep(0.02)

    store.before["discover_project"] = [delay]
    store.before["discover_claim"] = [delay]
    worker = make(turn_seconds=0.025, cleanup_seconds=0.3)
    with pytest.raises(TimeoutError):
        await bounded(worker.turn())
    seen_deadlines.extend(row[2] for row in store.claim_calls)
    assert seen_deadlines == [] and inspections == []
    assert store.active == 0
    await worker.close()


async def test_real_aead_tamper_never_calls_inspector_and_finishes(setup):
    module, store, _, inspections, make = setup
    store.envelope_changes["ciphertext"] = b"x" * (len(PAYLOAD) + 16)
    worker = make()
    with pytest.raises(module.ScanWorkerError) as caught:
        await bounded(worker.turn())
    assert caught.value.phase is module.ScanPhase.INSPECT
    assert inspections == [] and store.capture_calls == []
    assert len(store.finish_calls) == 1 and store.finish_calls[0][2] == "envelope_unavailable"
    assert store.active == 0
    await worker.close()


async def test_mismatched_envelope_is_rejected_before_pipeline(setup):
    module, store, _, inspections, make = setup
    worker = make()

    async def wrong_claim():
        original = store.claim_record
        store.envelope_changes["claim"] = replace(original,
            descriptor=replace(original.descriptor, blob_id=UUID(int=999)))

    store.before["read"] = [wrong_claim]
    with pytest.raises(module.ScanWorkerError) as caught:
        await bounded(worker.turn())
    assert caught.value.code == "media_scan_worker_protocol_invalid"
    assert caught.value.phase is module.ScanPhase.READ_ENVELOPE
    assert inspections == [] and len(store.finish_calls) == 1
    await worker.close()


async def test_mismatched_capture_receipt_keeps_original_pending_context(setup):
    module, store, _, inspections, make = setup
    worker = make()

    async def bad_reply():
        store.capture_reply = replace(store.capture_record,
            reference=replace(store.capture_record.reference, account_id=UUID(int=999)))

    store.after["capture"] = [bad_reply]
    # The scripted return expression precedes its contextmanager post-ACK hook;
    # choose the wrong receipt before capture enters to exercise return binding.
    async def wrong_capture(claim, observation, *, deadline):
        store.capture_calls.append((claim, observation, deadline))
        store.capture_record = CaptureReceipt(observation.reference(), claim.claimed_at_us + 2)
        return replace(store.capture_record, reference=replace(observation.reference(), job_id=UUID(int=999)))

    store.capture = wrong_capture
    with pytest.raises(module.ScanWorkerError) as caught:
        await bounded(worker.turn())
    assert caught.value.code == "media_scan_worker_protocol_invalid"
    assert worker.pending_capture is not None
    assert await bounded(worker.turn()) is module.ScanTurnOutcome.PROJECTED
    assert len(inspections) == len(store.capture_calls) == 1
    await worker.close()


async def test_singleton_permit_survives_uncertain_capture_across_instances(setup):
    module, store, keyring, inspections, make = setup
    store.after["capture"] = [fail_private]
    first = make()
    second_store = Store(module, keyring, candidate=None)
    second = make(selected_store=second_store)
    with pytest.raises(module.ScanWorkerError):
        await bounded(first.turn())
    with pytest.raises(module.ScanWorkerError) as caught:
        await bounded(second.turn())
    assert caught.value.code == "media_scan_worker_busy" and second_store.events == []
    assert await bounded(first.turn()) is module.ScanTurnOutcome.PROJECTED
    assert await bounded(second.turn()) is module.ScanTurnOutcome.IDLE
    assert len(inspections) == 1
    await first.close()
    await second.close()


async def test_worker_with_owned_permit_cannot_be_copied_pickled_or_serialized(setup):
    module, store, _, _, make = setup
    store.after["capture"] = [fail_private]
    worker = make()
    with pytest.raises(module.ScanWorkerError):
        await bounded(worker.turn())
    assert worker._has_permit and worker.pending_capture is not None
    assert repr(worker) == "<ScannerWorker private>"
    for convert in (vars, json.dumps, copy.copy, copy.deepcopy, pickle.dumps):
        with pytest.raises(TypeError):
            convert(worker)
    with pytest.raises(TypeError, match=r"^media_scan_worker_private$"):
        worker.__getstate__()
    assert worker._has_permit and not worker.poisoned
    assert await bounded(worker.turn()) is module.ScanTurnOutcome.PROJECTED
    await worker.close()


async def test_repeated_cancel_during_capture_settles_sql_then_recovers_same_pair(setup):
    module, store, _, inspections, make = setup
    entered, cancelled, release = asyncio.Event(), asyncio.Event(), asyncio.Event()

    async def settle_commit():
        entered.set()
        try:
            await release.wait()
        except asyncio.CancelledError:
            cancelled.set()
            while not release.is_set():
                try:
                    await release.wait()
                except asyncio.CancelledError:
                    continue

    store.after["capture"] = [settle_commit]
    worker = make(cleanup_seconds=0.5)
    task = asyncio.create_task(worker.turn())
    try:
        await bounded(entered.wait())
        task.cancel()
        await bounded(cancelled.wait())
        task.cancel()
        await asyncio.sleep(0)
        assert not task.done() and store.active == 1 and store.finish_calls == []
        assert worker.pending_capture is not None
        release.set()
        with pytest.raises(asyncio.CancelledError):
            await bounded(task)
        assert store.active == 0 and not worker.poisoned
        assert await bounded(worker.turn()) is module.ScanTurnOutcome.PROJECTED
        assert len(store.capture_calls) == len(inspections) == 1
        assert store.finish_calls == []
        await worker.close()
    finally:
        release.set()
        if worker._owned_task is not None:
            await bounded(asyncio.gather(worker._owned_task, return_exceptions=True))
        await settle_injected(task, release)


async def test_repeated_native_cancellation_waits_for_injected_cleanup(setup, monkeypatch):
    module, store, keyring, _, make = setup
    entered, cancelled, release = asyncio.Event(), asyncio.Event(), asyncio.Event()
    calls = []

    async def blocking(self, data, media_type):
        assert store.active == 0
        calls.append(data)
        entered.set()
        try:
            await release.wait()
        except asyncio.CancelledError:
            cancelled.set()
            while not release.is_set():
                try:
                    await release.wait()
                except asyncio.CancelledError:
                    continue
            raise
        return InspectionResult("structural_ok", "structural_ok", media_type, len(data), hashlib.sha256(data).hexdigest())

    monkeypatch.setattr(MediaInspector, "inspect", blocking)
    first = make(cleanup_seconds=0.5)
    other_store = Store(module, keyring, candidate=None)
    other = make(selected_store=other_store)
    task = asyncio.create_task(first.turn())
    try:
        await bounded(entered.wait())
        task.cancel()
        await bounded(cancelled.wait())
        task.cancel()
        await asyncio.sleep(0)
        assert not task.done() and store.finish_calls == []
        with pytest.raises(module.ScanWorkerError) as caught:
            await bounded(other.turn())
        assert caught.value.code == "media_scan_worker_busy"
        release.set()
        with pytest.raises(asyncio.CancelledError):
            await bounded(task)
        assert len(calls) == 1 and store.active == 0
        assert store.finish_calls[0][2] == "attempt_cancelled"
        assert not first.poisoned
        assert await bounded(other.turn()) is module.ScanTurnOutcome.IDLE
        await first.close()
        await other.close()
    finally:
        await settle_injected(task, release)


async def test_unknown_native_cleanup_poison_retains_owned_task_and_permit(setup, monkeypatch):
    module, store, keyring, _, make = setup
    entered, cancelled, release = asyncio.Event(), asyncio.Event(), asyncio.Event()

    async def stuck(self, data, media_type):
        entered.set()
        try:
            await release.wait()
        except asyncio.CancelledError:
            cancelled.set()
            while not release.is_set():
                try:
                    await release.wait()
                except asyncio.CancelledError:
                    continue
            raise

    monkeypatch.setattr(MediaInspector, "inspect", stuck)
    worker = make(cleanup_seconds=0.03)
    other = make(selected_store=Store(module, keyring, candidate=None))
    task = asyncio.create_task(worker.turn())
    owned = None
    try:
        await bounded(entered.wait())
        task.cancel()
        await bounded(cancelled.wait())
        with pytest.raises(module.ScanWorkerError) as caught:
            await bounded(task)
        assert caught.value.code == "media_scan_worker_cleanup_unconfirmed"
        owned = worker._owned_task
        assert owned is not None and not owned.done() and worker.poisoned
        assert worker._has_permit and store.finish_calls == []
        with pytest.raises(module.ScanWorkerError) as blocked:
            await bounded(other.turn())
        assert blocked.value.code == "media_scan_worker_poisoned"
    finally:
        release.set()
        if owned is not None:
            await bounded(asyncio.gather(owned, return_exceptions=True))
        await settle_injected(task, release)


async def test_store_settlement_unknown_poison_never_sends_finish(setup):
    module, store, _, inspections, make = setup

    async def unsettled():
        raise module.ScanStoreUnsettled()

    store.before["read"] = [unsettled]
    worker = make()
    with pytest.raises(module.ScanWorkerError) as caught:
        await bounded(worker.turn())
    assert caught.value.code == "media_scan_worker_cleanup_unconfirmed"
    assert worker.poisoned and store.finish_calls == [] and inspections == []


async def test_containment_error_is_not_a_structural_or_cleanup_verdict(setup, monkeypatch):
    module, store, _, _, make = setup

    async def failed(self, data, media_type):
        raise InspectionContainmentError("inspection_cleanup_unconfirmed")

    monkeypatch.setattr(MediaInspector, "inspect", failed)
    worker = make()
    with pytest.raises(module.ScanWorkerError):
        await bounded(worker.turn())
    assert worker.poisoned and store.capture_calls == [] and store.finish_calls == []


async def test_close_refuses_active_turn_then_is_idempotent(setup, monkeypatch):
    module, store, _, _, make = setup
    entered, release = asyncio.Event(), asyncio.Event()

    async def waiting(self, data, media_type):
        entered.set()
        await release.wait()
        return InspectionResult("structural_ok", "structural_ok", media_type, len(data), hashlib.sha256(data).hexdigest())

    monkeypatch.setattr(MediaInspector, "inspect", waiting)
    worker = make()
    task = asyncio.create_task(worker.turn())
    try:
        await bounded(entered.wait())
        with pytest.raises(module.ScanWorkerError) as caught:
            await worker.close()
        assert caught.value.code == "media_scan_worker_busy" and caught.value.phase is module.ScanPhase.CLOSE
        assert not task.done()
        release.set()
        assert await bounded(task) is module.ScanTurnOutcome.PROJECTED
        await worker.close()
        await worker.close()
        with pytest.raises(module.ScanWorkerError) as closed:
            await worker.turn()
        assert closed.value.code == "media_scan_worker_closed"
    finally:
        await settle_injected(task, release)


async def test_close_unknown_claim_looks_up_without_acquisition_or_native(setup):
    module, store, _, inspections, make = setup
    store.after["claim"] = [fail_private]
    worker = make()
    with pytest.raises(module.ScanWorkerError):
        await bounded(worker.turn())
    await worker.close()
    assert [row[1] for row in store.claim_calls] == [False, True]
    assert inspections == [] and store.finish_calls[0][2] == "attempt_cancelled"


@pytest.mark.parametrize("option,value", [("turn_seconds", True), ("turn_seconds", 30.1),
    ("turn_seconds", float("nan")), ("cleanup_seconds", 5.1), ("cleanup_seconds", 0)])
def test_constructor_rejects_bad_budgets(setup, option, value):
    _, _, _, _, make = setup
    with pytest.raises(ValueError, match=r"^media_scan_worker_invalid$"):
        make(**{option: value})
