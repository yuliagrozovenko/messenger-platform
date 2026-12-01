"""Bounded structural inspection. This module imports no native decoder.

An observation cannot promote stored media or attest antivirus/authorization.
The dedicated inspector owns one child at a time and rejects concurrent callers.
"""
from __future__ import annotations

import asyncio
from dataclasses import dataclass
import hashlib
import math
import threading
import time
from typing import Literal

POLICY = "m1-structural-v1"
MAX_BYTES = 2 * 1024 * 1024
MEDIA_TYPES = frozenset({"image/png", "text/plain"})
_GLOBAL_ADMISSION = threading.BoundedSemaphore(2)
_GLOBAL_POISON = threading.Event()


@dataclass(frozen=True, slots=True)
class InspectionResult:
    outcome: Literal["structural_ok", "rejected", "unconfirmed"]
    code: str
    media_type: str
    byte_length: int
    sha256: str
    detail: tuple[tuple[str, str | int | bool | None], ...] = ()
    policy: str = POLICY
    antivirus: Literal["not_run"] = "not_run"
    production_ready: Literal[False] = False


class InspectionBusy(RuntimeError):
    """Admission failed without retaining another input or queuing a task."""


class InspectionContainmentError(RuntimeError):
    """Cleanup could not be proved; this inspector cannot accept another call."""


def _poll_interval():
    # Proactor timers can fire up to one monotonic clock-resolution early.
    # A delay below that resolution can spin while the controller needs the GIL.
    return max(0.02, 2 * time.get_clock_info("monotonic").resolution)


class MediaInspector:
    def __init__(self, *, timeout_seconds: float = 5):
        if (type(timeout_seconds) not in (int, float) or not 0.05 <= timeout_seconds <= 5
                or not math.isfinite(timeout_seconds)):
            raise ValueError("inspection_deadline")
        self.timeout_seconds = timeout_seconds
        self._admission = threading.Lock()
        self._poisoned = False

    async def inspect(self, data: bytes, media_type: str) -> InspectionResult:
        if not self._admission.acquire(blocking=False):
            raise InspectionBusy("inspection_busy")
        admitted = _GLOBAL_ADMISSION.acquire(blocking=False)
        if not admitted:
            self._admission.release()
            raise InspectionBusy("inspection_busy")
        cancelled = threading.Event()
        completed = threading.Event()
        thread = None
        result = {}
        poll_interval = _poll_interval()
        try:
            if self._poisoned or _GLOBAL_POISON.is_set():
                raise InspectionContainmentError("inspection_containment_lost")
            if type(data) is not bytes or not 0 < len(data) <= MAX_BYTES:
                raise ValueError("inspection_input_bound")
            if type(media_type) is not str or media_type not in MEDIA_TYPES:
                raise ValueError("inspection_media_type")
            digest = hashlib.sha256(data).hexdigest()
            from ._media_inspection_process import inspect_owned

            def control():
                try:
                    result["value"] = inspect_owned(data, media_type, digest, self.timeout_seconds, cancelled)
                except BaseException as error:
                    result["error"] = error
                finally:
                    completed.set()

            # This retained controller thread moves pipes/waits on OS handles;
            # parsing is always in the child. No cancellable executor Future
            # can report completion while a late physical spawn still runs.
            thread = threading.Thread(target=control, name="media-inspection-control", daemon=False)
            thread.start()
            try:
                while not completed.is_set() or thread.is_alive():
                    await asyncio.sleep(poll_interval)
            except asyncio.CancelledError:
                cancelled.set()
                while not completed.is_set() or thread.is_alive():
                    try:
                        await asyncio.sleep(poll_interval)
                    except asyncio.CancelledError:
                        continue
                if isinstance(result.get("error"), InspectionContainmentError):
                    raise result["error"]
                raise
            if "error" in result:
                raise result["error"]
            return result["value"]
        finally:
            if isinstance(result.get("error"), InspectionContainmentError):
                self._poisoned = True
                _GLOBAL_POISON.set()
            if thread is not None and thread.ident is not None and thread.is_alive():
                # Unknown controller liveness is fatal; retain global admission.
                self._poisoned = True
                _GLOBAL_POISON.set()
                admitted = False
            data = b""
            if admitted:
                _GLOBAL_ADMISSION.release()
            self._admission.release()
