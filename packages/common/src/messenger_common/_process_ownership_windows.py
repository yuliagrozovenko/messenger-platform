"""Unwired Windows retained-handle process observation, not SQL authorization.

The trusted controller must own the exact Popen from creation and exclusively
control its lifetime: no external closing/replacing of its raw handle, changing
pid/wait, or concurrent Popen mutation during capture/observation. This adapter
duplicates that handle; it never opens a PID, stops a process or owns Popen's
handle. Linux, supervisor restart and host/boot identity are separate gates.

An exit record is a typed local observation, not an unforgeable capability or a
database death attestation. The caller still owns the process and its stdio.
"""
from __future__ import annotations

import ctypes as c
from ctypes import wintypes as w
from dataclasses import dataclass
import os
import subprocess
import threading
from time import monotonic as _monotonic


_WAIT_OBJECT_0, _WAIT_TIMEOUT = 0, 258
_DUPLICATE_SAME_ACCESS, _HANDLE_FLAG_INHERIT = 2, 1
_MAX_HANDLE = (1 << (c.sizeof(c.c_void_p) * 8)) - 1
_MAX_TIMEOUT_SECONDS = 60


class OwnedProcessInspectionError(RuntimeError):
    """Only fixed private diagnostics; never native error text or process data."""

    def __init__(self, code):
        self.code = code
        super().__init__(code)


@dataclass(frozen=True, slots=True)
class OwnedProcessIdentity:
    pid: int
    creation_time_100ns: int


@dataclass(frozen=True, slots=True, init=False)
class VerifiedOwnedProcessExit:
    """Created after exact-handle signal and the owned Popen.wait/reap."""

    identity: OwnedProcessIdentity
    exit_code: int


def _kernel():
    if os.name != "nt":
        raise OwnedProcessInspectionError("owned_process_platform_unverified")
    try:
        kernel = c.WinDLL("kernel32", use_last_error=True)
        signatures = {
            "GetCurrentProcess": ([], w.HANDLE),
            "DuplicateHandle": ([w.HANDLE, w.HANDLE, w.HANDLE, c.POINTER(w.HANDLE), w.DWORD, w.BOOL, w.DWORD], w.BOOL),
            "GetHandleInformation": ([w.HANDLE, c.POINTER(w.DWORD)], w.BOOL),
            "GetProcessId": ([w.HANDLE], w.DWORD),
            "GetProcessTimes": ([w.HANDLE, *([c.POINTER(w.FILETIME)] * 4)], w.BOOL),
            "WaitForSingleObject": ([w.HANDLE, w.DWORD], w.DWORD),
            "GetExitCodeProcess": ([w.HANDLE, c.POINTER(w.DWORD)], w.BOOL),
            "CloseHandle": ([w.HANDLE], w.BOOL),
        }
        for name, (arguments, result) in signatures.items():
            function = getattr(kernel, name)
            function.argtypes, function.restype = arguments, result
        return kernel
    except Exception:
        raise OwnedProcessInspectionError("owned_process_capture_unverified") from None


def _handle_number(value):
    try:
        if not isinstance(value, int) or isinstance(value, bool):
            raise ValueError
        number = int(value)
        if not 0 < number < _MAX_HANDLE:
            raise ValueError
        return number
    except Exception:
        raise OwnedProcessInspectionError("owned_process_invalid") from None


def _identity(kernel, handle):
    pid = kernel.GetProcessId(handle)
    times = [w.FILETIME() for _ in range(4)]
    if type(pid) is not int or not 0 < pid <= 0xFFFFFFFF:
        raise OwnedProcessInspectionError("owned_process_identity_changed")
    if not kernel.GetProcessTimes(handle, *(c.byref(value) for value in times)):
        raise OwnedProcessInspectionError("owned_process_identity_changed")
    birth = (times[0].dwHighDateTime << 32) | times[0].dwLowDateTime
    if not 0 < birth <= 0xFFFFFFFFFFFFFFFF:
        raise OwnedProcessInspectionError("owned_process_identity_changed")
    return OwnedProcessIdentity(pid, birth)


class RetainedWindowsProcessHandle:
    """Own only a noninheritable duplicate of one already-owned Popen handle.

    Waits share one finite deadline, including local lock acquisition and reap.
    close() refuses a concurrent observation instead of closing a waited handle.
    None means no verified exit was obtained, including a busy/expired wait.
    """

    def __init__(self):
        raise OwnedProcessInspectionError("owned_process_invalid")

    def __repr__(self):
        return "RetainedWindowsProcessHandle()"

    @property
    def identity(self):
        return self._identity

    def _require_open(self):
        if self._handle is None:
            raise OwnedProcessInspectionError("owned_process_handle_closed")

    def _check_identity(self):
        self._require_open()
        if (type(self._process.pid) is not int or self._process.pid != self._identity.pid
                or _handle_number(self._process._handle) != self._source_handle
                or _identity(self._kernel, self._handle) != self._identity):
            raise OwnedProcessInspectionError("owned_process_identity_changed")

    def poll_verified_exit(self):
        return self.wait_for_verified_exit(timeout_seconds=0)

    def wait_for_verified_exit(self, *, timeout_seconds):
        if (type(timeout_seconds) not in (int, float)
                or not 0 <= timeout_seconds <= _MAX_TIMEOUT_SECONDS):
            raise OwnedProcessInspectionError("owned_process_timeout_invalid")
        deadline = _monotonic() + timeout_seconds
        if not self._lock.acquire(timeout=max(0, deadline - _monotonic())):
            return None
        try:
            self._require_open()
            try:
                self._check_identity()
                milliseconds = min(60_000, int(max(0, deadline - _monotonic()) * 1000))
                state = self._kernel.WaitForSingleObject(self._handle, milliseconds)
                if state == _WAIT_TIMEOUT:
                    return None
                if state != _WAIT_OBJECT_0:
                    raise OwnedProcessInspectionError("owned_process_wait_unverified")
                self._check_identity()
                before = w.DWORD()
                if not self._kernel.GetExitCodeProcess(self._handle, c.byref(before)):
                    raise OwnedProcessInspectionError("owned_process_exit_unverified")
            except OwnedProcessInspectionError:
                raise
            except Exception:
                raise OwnedProcessInspectionError("owned_process_wait_unverified") from None
            try:
                # 259 is a valid exit code after a signaled process handle.
                # Reap exactly the Popen whose existing handle was captured.
                reaped = self._process.wait(timeout=max(0, deadline - _monotonic()))
                if type(reaped) is not int or not 0 <= reaped <= 0xFFFFFFFF or reaped != before.value:
                    raise OwnedProcessInspectionError("owned_process_reap_unverified")
                self._check_identity()
                after = w.DWORD()
                if (self._kernel.WaitForSingleObject(self._handle, 0) != _WAIT_OBJECT_0
                        or not self._kernel.GetExitCodeProcess(self._handle, c.byref(after))
                        or after.value != before.value):
                    raise OwnedProcessInspectionError("owned_process_reap_unverified")
            except OwnedProcessInspectionError:
                raise
            except Exception:
                raise OwnedProcessInspectionError("owned_process_reap_unverified") from None
            result = object.__new__(VerifiedOwnedProcessExit)
            object.__setattr__(result, "identity", self._identity)
            object.__setattr__(result, "exit_code", after.value)
            return result
        finally:
            self._lock.release()

    def close(self):
        if not self._lock.acquire(blocking=False):
            raise OwnedProcessInspectionError("owned_process_busy")
        try:
            handle, self._handle = self._handle, None
            if handle is None:
                return
            # Detach before the one native close attempt. Ambiguous failure
            # must never lead to closing a subsequently reused handle value.
            try:
                if not self._kernel.CloseHandle(handle):
                    raise OwnedProcessInspectionError("owned_process_close_unverified")
            except Exception:
                raise OwnedProcessInspectionError("owned_process_close_unverified") from None
        finally:
            self._lock.release()


def capture_owned_popen(process):
    """Capture an exclusively owned exact Popen; do not accept a PID or proxy."""
    if type(process) is not subprocess.Popen:
        raise OwnedProcessInspectionError("owned_process_invalid")
    try:
        if type(process.pid) is not int or not 0 < process.pid <= 0xFFFFFFFF:
            raise OwnedProcessInspectionError("owned_process_invalid")
        source = _handle_number(process._handle)
    except Exception:
        raise OwnedProcessInspectionError("owned_process_invalid") from None
    kernel = _kernel()
    duplicate = w.HANDLE()
    owned_handle, returned = None, False
    try:
        current = kernel.GetCurrentProcess()
        copied = kernel.DuplicateHandle(current, source, current, c.byref(duplicate), 0, False, _DUPLICATE_SAME_ACCESS)
        handle = _handle_number(duplicate.value)
        if not copied or handle == source:
            raise OwnedProcessInspectionError("owned_process_capture_unverified")
        owned_handle = handle
        flags = w.DWORD()
        if not kernel.GetHandleInformation(handle, c.byref(flags)) or flags.value & _HANDLE_FLAG_INHERIT:
            raise OwnedProcessInspectionError("owned_process_capture_unverified")
        identity = _identity(kernel, handle)
        if identity.pid != process.pid or _handle_number(process._handle) != source:
            raise OwnedProcessInspectionError("owned_process_capture_unverified")
        owner = object.__new__(RetainedWindowsProcessHandle)
        owner._kernel, owner._handle, owner._source_handle = kernel, handle, source
        owner._process, owner._identity, owner._lock = process, identity, threading.Lock()
        returned = True
        return owner
    except Exception:
        raise OwnedProcessInspectionError("owned_process_capture_unverified") from None
    finally:
        # Contracts independently checked by root:
        # https://learn.microsoft.com/windows/win32/api/handleapi/nf-handleapi-duplicatehandle
        # https://learn.microsoft.com/windows/win32/api/handleapi/nf-handleapi-closehandle
        # Output from a failed/raising DuplicateHandle does not establish handle
        # ownership. Close only a distinct duplicate from a confirmed success;
        # also clean it if later inspection propagates a control interruption.
        # An interrupt around the FFI return can leave ownership unknown: do not
        # claim a hard no-leak guarantee or close an unverified output handle.
        if not returned and owned_handle is not None:
            try:
                kernel.CloseHandle(owned_handle)
            except Exception:
                pass
