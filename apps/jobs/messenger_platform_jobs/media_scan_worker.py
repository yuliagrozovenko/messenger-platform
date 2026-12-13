"""Bounded closed-AV scanner orchestration with explicitly injected storage.

The store owns short SQL scopes and publishes committed receipts. This module
opens no database, reads no configuration and calls no antivirus. Unknown
physical or SQL settlement poisons admission and retains its owned task.
Startup, the SQL adapter and scheduler are separate integration boundaries.
"""
from __future__ import annotations

import asyncio
from enum import Enum
import math
import threading
from typing import Literal, Protocol
from uuid import UUID, uuid4

from messenger_platform_api.media_blob_crypto import MediaKeyRing
from messenger_platform_jobs.media_inspection import MediaInspector, InspectionContainmentError
from messenger_platform_jobs.media_scan_inspection import inspect_claimed_blob
from messenger_platform_jobs.media_scan_types import (
    CaptureReceipt, CleanupFinish, ObservationRef, PendingCapture, ProjectionReceipt,
    ScanClaim, ScanClaimRequest, ScanEnvelope, ScanObservation,
)


_PROCESS_PERMIT = threading.BoundedSemaphore(1)
_PROCESS_POISON = threading.Event()


def _consume_owned_failure(task):
    # Retrieving a late exception prevents asyncio from printing private adapter
    # diagnostics if a poisoned owner is later discarded. This callback neither
    # proves settlement nor releases the task reference, permit or poison.
    try:
        task.exception()
    except asyncio.CancelledError:
        pass


class ScanPhase(str, Enum):
    ADMISSION = "admission"
    DISCOVER_PROJECT = "discover_project"
    DISCOVER_CLAIM = "discover_claim"
    CLAIM = "claim"
    READ_ENVELOPE = "read_envelope"
    INSPECT = "inspect"
    FIND_OBSERVATION = "find_observation"
    CAPTURE = "capture"
    PROJECT = "project"
    FINISH = "finish"
    CLOSE = "close"


class ScanTurnOutcome(str, Enum):
    IDLE = "idle"
    CLAIM_ABSENT = "claim_absent"
    PROJECTED = "projected"
    PROJECTION_PENDING = "projection_pending"
    ATTEMPT_FINISHED = "attempt_finished"


class ScanWorkerError(RuntimeError):
    """A fixed code and typed phase, never the underlying exception or inputs."""

    __slots__ = ("code", "phase")

    def __init__(self, code: str, phase: ScanPhase):
        if type(phase) is not ScanPhase or type(code) is not str or code not in {
            "media_scan_worker_busy", "media_scan_worker_closed", "media_scan_worker_poisoned",
            "media_scan_worker_unavailable", "media_scan_worker_protocol_invalid",
            "media_scan_worker_cleanup_failed", "media_scan_worker_cleanup_unconfirmed"}:
            raise ValueError("media_scan_worker_invalid")
        self.code, self.phase = code, phase
        super().__init__(code)


class ScanStoreUnsettled(RuntimeError):
    """The adapter cannot prove its operation/connection physically settled."""

    def __init__(self):
        super().__init__("media_scan_store_unsettled")


class ScannerStore(Protocol):
    """All methods own and close SQL before returning/raising.

    Unknown settlement MUST raise ScanStoreUnsettled. Other exceptions may have
    an unknown commit ACK, but have no outstanding connection/SQL task. Returned
    claim/envelope/receipts must be exact immutable validated types. All methods
    are account-scoped, including cold metadata-only discovery/find/project.
    """

    async def discover(self, tenant_id: UUID, account_id: UUID, *,
                       purpose: Literal["claim", "project"], after_created_at,
                       after_job_uuid: UUID | None, maximum: int,
                       deadline: float) -> UUID | ObservationRef | None: ...

    async def claim(self, request: ScanClaimRequest, *, lookup_only: bool,
                    deadline: float) -> ScanClaim | None: ...

    async def read_envelope(self, claim: ScanClaim, *, deadline: float) -> ScanEnvelope: ...

    async def find_observation(self, reference: ObservationRef, *,
                               deadline: float) -> CaptureReceipt | None: ...

    async def capture(self, claim: ScanClaim, observation: ScanObservation, *,
                      deadline: float) -> CaptureReceipt: ...

    async def project(self, reference: ObservationRef, *, deadline: float) -> ProjectionReceipt: ...

    async def finish_cleanup(self, claim: ScanClaim, finish_id: UUID, code: str, *,
                             deadline: float) -> Literal["settled", "already_settled"]: ...


class ScannerWorker:
    """One fixed account, one payload and one recoverable metadata context.

    close() refuses an active turn; the owner first cancels/awaits that turn.
    A poisoned worker retains its process permit/task for supervisor handling.
    No timeout, absence or worker UUID is interpreted as physical death.
    """

    __slots__ = ("_store", "_keyring", "_inspector", "_tenant", "_account", "_worker",
        "_turn_seconds", "_cleanup_seconds", "_lock", "_has_permit", "_closed", "_poisoned",
        "_phase", "_owned_task", "_cleanup_deadline", "_deferred_cancel", "_request", "_claim",
        "_pending", "_projection", "_finish", "_attempt_deadline", "_proof_deadline",
        "_native_started", "_native_settled")

    def __init__(self, store: ScannerStore, keyring: MediaKeyRing, inspector: MediaInspector, *,
                 tenant_id: UUID, account_id: UUID, worker_id: UUID,
                 turn_seconds: float = 30, cleanup_seconds: float = 5):
        valid_numbers = all(type(value) in (int, float) and 0 < value <= maximum
            and math.isfinite(value) for value, maximum in ((turn_seconds, 30), (cleanup_seconds, 5)))
        valid_ids = all(type(value) is UUID and value.int != 0 for value in (tenant_id, account_id, worker_id))
        try:
            valid_store = all(callable(getattr(store, name, None)) for name in (
                "discover", "claim", "read_envelope", "find_observation", "capture", "project", "finish_cleanup"))
        except Exception:
            valid_store = False
        if (not valid_numbers or not valid_ids or not valid_store
                or type(keyring) is not MediaKeyRing or type(inspector) is not MediaInspector):
            raise ValueError("media_scan_worker_invalid")
        self._store, self._keyring, self._inspector = store, keyring, inspector
        self._tenant, self._account, self._worker = tenant_id, account_id, worker_id
        self._turn_seconds, self._cleanup_seconds = float(turn_seconds), float(cleanup_seconds)
        self._lock = threading.Lock()
        self._has_permit = self._closed = self._poisoned = False
        self._phase = ScanPhase.ADMISSION
        self._owned_task = self._cleanup_deadline = self._deferred_cancel = None
        self._request = self._claim = self._pending = self._projection = self._finish = None
        self._attempt_deadline = self._proof_deadline = None
        self._native_started, self._native_settled = False, True

    def __repr__(self):
        return "<ScannerWorker private>"

    def __copy__(self):
        raise TypeError("media_scan_worker_private")

    def __deepcopy__(self, memo):
        raise TypeError("media_scan_worker_private")

    def __reduce_ex__(self, protocol):
        raise TypeError("media_scan_worker_private")

    def __getstate__(self):
        raise TypeError("media_scan_worker_private")

    @property
    def poisoned(self) -> bool:
        return self._poisoned or _PROCESS_POISON.is_set()

    @property
    def pending_capture(self) -> PendingCapture | None:
        return self._pending

    def _error(self, code, phase=None):
        return ScanWorkerError(code, self._phase if phase is None else phase)

    def _poison(self):
        self._poisoned = True
        _PROCESS_POISON.set()

    def _protocol(self, valid):
        if valid is not True:
            raise self._error("media_scan_worker_protocol_invalid") from None

    def _reference(self, value):
        self._protocol(type(value) is ObservationRef and value.tenant_id == self._tenant
                       and value.account_id == self._account)
        return value

    def _validate_claim(self, value):
        self._protocol(type(value) is ScanClaim and value.request == self._request)
        return value

    def _capture_receipt(self, value, reference):
        self._protocol(type(value) is CaptureReceipt and value.reference == reference)
        return value

    def _cleanup_limit(self):
        if self._cleanup_deadline is None:
            self._cleanup_deadline = asyncio.get_running_loop().time() + self._cleanup_seconds
        return self._cleanup_deadline

    async def _settle(self, task):
        """Retain the same task and cleanup deadline through repeated cancellation."""
        deadline = self._cleanup_limit()
        while not task.done():
            if asyncio.get_running_loop().time() >= deadline:
                self._poison()
                raise self._error("media_scan_worker_cleanup_unconfirmed") from None
            try:
                async with asyncio.timeout_at(deadline):
                    await asyncio.shield(task)
            except asyncio.CancelledError:
                if task.done():
                    break
                continue
            except TimeoutError:
                if not task.done():
                    self._poison()
                    raise self._error("media_scan_worker_cleanup_unconfirmed") from None
            except BaseException:
                break
        if not task.cancelled():
            error = task.exception()  # Retrieve the owned exception; never format it.
            if isinstance(error, (InspectionContainmentError, ScanStoreUnsettled)):
                self._poison()
                raise self._error("media_scan_worker_cleanup_unconfirmed") from None

    async def _call(self, awaitable, phase, deadline, *, cleanup=False):
        self._phase = phase
        if asyncio.get_running_loop().time() >= deadline:
            if hasattr(awaitable, "close"):
                awaitable.close()
            raise TimeoutError()
        if self._owned_task is not None:
            if not self._owned_task.done():
                self._poison()
                if hasattr(awaitable, "close"):
                    awaitable.close()
                raise self._error("media_scan_worker_cleanup_unconfirmed") from None
            self._owned_task = None
        task = asyncio.create_task(awaitable)
        task.add_done_callback(_consume_owned_failure)
        self._owned_task = task
        try:
            while True:
                try:
                    async with asyncio.timeout_at(deadline):
                        result = await asyncio.shield(task)
                    if not cleanup and asyncio.get_running_loop().time() >= deadline:
                        raise TimeoutError()
                    return result
                except asyncio.CancelledError as error:
                    if cleanup and not task.cancelled():
                        self._deferred_cancel = self._deferred_cancel or error
                        if task.done():
                            return task.result()
                        continue
                    task.cancel()
                    await self._settle(task)
                    raise
                except TimeoutError:
                    task.cancel()
                    await self._settle(task)
                    raise
        except (InspectionContainmentError, ScanStoreUnsettled):
            self._poison()
            raise self._error("media_scan_worker_cleanup_unconfirmed") from None
        finally:
            if task.done():
                self._owned_task = None
            else:
                # The retained task reference and permit survive this exception.
                self._poison()

    def _tighten(self, claim, request_started):
        remaining = min(claim.deadline_us, claim.quarantine_expires_us) - claim.server_now_us
        self._proof_deadline = min(self._proof_deadline,
            request_started + remaining / 1_000_000 - 0.25)
        if self._proof_deadline <= asyncio.get_running_loop().time():
            raise TimeoutError()

    def _clear_attempt(self):
        self._request = self._claim = self._pending = self._finish = None
        self._attempt_deadline = self._proof_deadline = None
        self._native_started, self._native_settled = False, True

    def _has_attempt(self):
        return self._request is not None or self._claim is not None or self._pending is not None or self._finish is not None

    async def _project(self, reference, deadline):
        self._projection = self._reference(reference)
        result = await self._call(self._store.project(reference, deadline=deadline), ScanPhase.PROJECT, deadline)
        self._protocol(type(result) is ProjectionReceipt and result.reference == reference)
        self._projection = None
        return ScanTurnOutcome.PROJECTED

    async def _finish_claim(self, code):
        self._protocol(self._claim is not None and self._native_settled)
        if self._finish is None:
            self._finish = CleanupFinish(self._claim, uuid4(), code)
        finish = self._finish
        deadline = self._cleanup_limit()
        result = await self._call(self._store.finish_cleanup(finish.claim, finish.finish_id,
            finish.code, deadline=deadline), ScanPhase.FINISH, deadline, cleanup=True)
        self._protocol(type(result) is str and result in {"settled", "already_settled"})
        self._clear_attempt()
        return ScanTurnOutcome.ATTEMPT_FINISHED

    async def _capture(self, deadline):
        pending = self._pending
        self._protocol(type(pending) is PendingCapture)
        deadline = min(deadline, pending.original_deadline)
        if asyncio.get_running_loop().time() >= deadline:
            raise TimeoutError()
        reference = pending.observation.reference()
        result = await self._call(self._store.capture(pending.claim, pending.observation,
            deadline=deadline), ScanPhase.CAPTURE, deadline)
        self._capture_receipt(result, reference)
        self._projection = reference
        self._clear_attempt()
        if asyncio.get_running_loop().time() >= deadline:
            return ScanTurnOutcome.PROJECTION_PENDING
        return await self._project(reference, deadline)

    async def _inspect(self):
        self._protocol(self._claim is not None and not self._native_started)
        started = asyncio.get_running_loop().time()
        value = await self._call(self._store.read_envelope(self._claim, deadline=self._proof_deadline),
                                 ScanPhase.READ_ENVELOPE, self._proof_deadline)
        self._protocol(type(value) is ScanEnvelope
            and value.claim.request == self._request
            and value.claim.canonical_bytes() == self._claim.canonical_bytes())
        self._claim = value.claim  # Fresh server-now only; immutable identity is equal.
        self._tighten(self._claim, started)
        self._native_started, self._native_settled = True, False
        try:
            result = await self._call(inspect_claimed_blob(value, self._keyring, self._inspector,
                observation_id=uuid4(), deadline=self._proof_deadline), ScanPhase.INSPECT, self._proof_deadline)
        finally:
            # The exact bridge promises settlement on every non-containment exit.
            # _call retains/poisons an unfinished task or containment exception.
            if self._owned_task is None and not self.poisoned:
                self._native_settled = True
            value = None
        self._protocol(type(result) is ScanObservation and result.claim is self._claim)
        # Set before the first capture await, even if COMMIT ACK is then lost.
        self._pending = PendingCapture(self._claim, result, float(self._proof_deadline))
        return await self._capture(self._proof_deadline)

    async def _recover(self, turn_deadline, *, closing=False):
        if self._pending is not None:
            pending = self._pending
            reference = pending.observation.reference()
            receipt = await self._call(self._store.find_observation(reference, deadline=turn_deadline),
                ScanPhase.FIND_OBSERVATION, turn_deadline, cleanup=closing)
            if receipt is not None:
                self._capture_receipt(receipt, reference)
                self._projection = reference
                self._clear_attempt()
                if closing:
                    return ScanTurnOutcome.PROJECTION_PENDING
                return await self._project(reference, turn_deadline)
            if not closing and asyncio.get_running_loop().time() < pending.original_deadline:
                return await self._capture(min(turn_deadline, pending.original_deadline))
            # Absence is not proof. This same owner knows its native task settled;
            # finish is a distinct no-verdict RPC, never late capture permission.
            return await self._finish_claim("attempt_cancelled" if closing else "attempt_deadline")
        if self._claim is None and self._request is not None:
            started = asyncio.get_running_loop().time()
            value = await self._call(self._store.claim(self._request, lookup_only=True, deadline=turn_deadline),
                ScanPhase.CLAIM, turn_deadline, cleanup=closing)
            if value is None:
                self._clear_attempt()
                return ScanTurnOutcome.CLAIM_ABSENT
            self._claim = self._validate_claim(value)
            if (not closing and asyncio.get_running_loop().time() < self._attempt_deadline
                    and not self._native_started):
                self._tighten(self._claim, started)
                return await self._inspect()
            return await self._finish_claim("attempt_cancelled" if closing else "attempt_deadline")
        if self._claim is not None:
            # A prior physically settled failure/finish ACK outage. Never rescan.
            return await self._finish_claim("attempt_cancelled" if closing else "envelope_unavailable")
        return ScanTurnOutcome.IDLE

    async def _run(self, deadline):
        if self._projection is not None:
            return await self._project(self._projection, deadline)
        if self._has_attempt():
            return await self._recover(deadline)
        reference = await self._call(self._store.discover(self._tenant, self._account,
            purpose="project", after_created_at=None, after_job_uuid=None, maximum=1, deadline=deadline),
            ScanPhase.DISCOVER_PROJECT, deadline)
        if reference is not None:
            return await self._project(self._reference(reference), deadline)
        job_id = await self._call(self._store.discover(self._tenant, self._account,
            purpose="claim", after_created_at=None, after_job_uuid=None, maximum=1, deadline=deadline),
            ScanPhase.DISCOVER_CLAIM, deadline)
        if job_id is None:
            return ScanTurnOutcome.IDLE
        self._protocol(type(job_id) is UUID and job_id.int != 0)
        self._request = ScanClaimRequest(self._tenant, self._account, job_id, self._worker, uuid4(), uuid4())
        self._attempt_deadline = self._proof_deadline = deadline
        started = asyncio.get_running_loop().time()
        value = await self._call(self._store.claim(self._request, lookup_only=False, deadline=deadline),
                                 ScanPhase.CLAIM, deadline)
        if value is None:
            self._clear_attempt()
            return ScanTurnOutcome.CLAIM_ABSENT
        self._claim = self._validate_claim(value)
        self._tighten(self._claim, started)
        return await self._inspect()

    async def _failure_cleanup(self, primary):
        if self.poisoned or self._pending is not None or self._claim is None:
            return
        if not self._native_settled or self._owned_task is not None:
            self._poison()
            raise self._error("media_scan_worker_cleanup_unconfirmed") from None
        code = ("attempt_cancelled" if isinstance(primary, asyncio.CancelledError)
                else "attempt_deadline" if isinstance(primary, TimeoutError) else "envelope_unavailable")
        await self._finish_claim(code)

    def _admit(self):
        if self.poisoned:
            raise self._error("media_scan_worker_poisoned", ScanPhase.ADMISSION)
        if self._closed:
            raise self._error("media_scan_worker_closed", ScanPhase.ADMISSION)
        if not self._lock.acquire(blocking=False):
            raise self._error("media_scan_worker_busy", ScanPhase.ADMISSION)
        if self.poisoned or self._closed:
            self._lock.release()
            raise self._error("media_scan_worker_poisoned" if self.poisoned else "media_scan_worker_closed",
                              ScanPhase.ADMISSION)
        if not self._has_permit:
            if not _PROCESS_PERMIT.acquire(blocking=False):
                self._lock.release()
                raise self._error("media_scan_worker_busy", ScanPhase.ADMISSION)
            self._has_permit = True

    def _release_if_quiescent(self):
        if not self.poisoned and self._owned_task is None and not self._has_attempt() and self._has_permit:
            _PROCESS_PERMIT.release()
            self._has_permit = False

    async def turn(self) -> ScanTurnOutcome:
        self._admit()
        self._cleanup_deadline = self._deferred_cancel = None
        started = asyncio.get_running_loop().time()
        deadline = started + self._turn_seconds
        # If both reads fall on one clock tick, the store must still see at
        # most the allowed budget after subtracting the start time.
        if deadline - started > self._turn_seconds:
            deadline = math.nextafter(deadline, started)
        try:
            result = await self._run(deadline)
            if self._deferred_cancel is not None:
                raise self._deferred_cancel
            return result
        except BaseException as primary:
            failed_phase = self._phase
            if not self.poisoned:
                try:
                    await self._failure_cleanup(primary)
                except BaseException:
                    if self.poisoned:
                        raise self._error("media_scan_worker_cleanup_unconfirmed", failed_phase) from None
                    raise self._error("media_scan_worker_cleanup_failed", ScanPhase.FINISH) from None
            if self.poisoned:
                raise self._error("media_scan_worker_cleanup_unconfirmed", failed_phase) from None
            if not isinstance(primary, Exception) or isinstance(primary, (TimeoutError, ScanWorkerError)):
                raise
            raise self._error("media_scan_worker_unavailable", failed_phase) from None
        finally:
            self._release_if_quiescent()
            self._lock.release()

    async def close(self) -> None:
        """Quiescent metadata settlement only; active caller must settle turn first."""
        if not self._lock.acquire(blocking=False):
            raise self._error("media_scan_worker_busy", ScanPhase.CLOSE)
        self._closed = True
        self._cleanup_deadline = self._deferred_cancel = None
        try:
            if self.poisoned:
                raise self._error("media_scan_worker_cleanup_unconfirmed", ScanPhase.CLOSE)
            if self._has_attempt():
                await self._recover(self._cleanup_limit(), closing=True)
            if self._deferred_cancel is not None:
                raise self._deferred_cancel
        except (asyncio.CancelledError, ScanWorkerError):
            raise
        except BaseException:
            raise self._error("media_scan_worker_cleanup_failed", ScanPhase.CLOSE) from None
        finally:
            self._release_if_quiescent()
            self._lock.release()
