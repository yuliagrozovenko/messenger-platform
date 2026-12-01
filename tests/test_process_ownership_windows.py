"""Unwired ownership fault seams plus one explicit Windows owned-child gate.

Root executes these tests. The native test is not cross-platform evidence and
never looks up or stops a PID that it did not itself create.
"""
import ctypes as c
from ctypes import wintypes as w
from dataclasses import FrozenInstanceError
import os
from pathlib import Path
import subprocess
import sys

import pytest

from messenger_common import _process_ownership_windows as ownership


PRIVATE = "synthetic_private_native_error_do_not_echo"


def _write(pointer, kind, value):
    c.cast(pointer, c.POINTER(kind))[0] = value


class Kernel:
    def __init__(self):
        self.pid, self.birth, self.exit_code = 41, 0x123456789ABC, 259
        self.state, self.fault = 258, None
        self.calls, self.closed = [], []

    def GetCurrentProcess(self):
        return -1

    def DuplicateHandle(self, current, source, target, output, access, inherit, options):
        self.calls.append(("duplicate", current, source, target, access, inherit, options))
        _write(output, w.HANDLE, 200)
        if self.fault == "duplicate-raise":
            raise OSError(PRIVATE)
        return self.fault != "duplicate-false"

    def GetHandleInformation(self, handle, output):
        self.calls.append(("flags", handle))
        _write(output, w.DWORD, 1 if self.fault == "inheritable" else 0)
        return self.fault != "flags-false"

    def GetProcessId(self, handle):
        self.calls.append(("pid", handle))
        return self.pid

    def GetProcessTimes(self, handle, creation, exit_time, kernel_time, user_time):
        self.calls.append(("birth", handle))
        value = w.FILETIME()
        value.dwLowDateTime, value.dwHighDateTime = self.birth & 0xFFFFFFFF, self.birth >> 32
        _write(creation, w.FILETIME, value)
        return self.fault != "birth-false"

    def WaitForSingleObject(self, handle, milliseconds):
        self.calls.append(("wait", handle, milliseconds))
        if self.fault == "wait-raise":
            raise OSError(PRIVATE)
        return self.state

    def GetExitCodeProcess(self, handle, output):
        self.calls.append(("exit", handle))
        _write(output, w.DWORD, self.exit_code)
        return self.fault != "exit-false"

    def CloseHandle(self, handle):
        self.closed.append(handle)
        return self.fault != "close-false"


@pytest.fixture
def captured(monkeypatch):
    kernel, reaps = Kernel(), []
    # Exact Popen type, but no child/native handle is created for seam tests.
    process = object.__new__(subprocess.Popen)
    process._child_created = False
    process.pid, process._handle, process.returncode = kernel.pid, 100, None

    def reap(timeout=None):
        reaps.append(timeout)
        process.returncode = kernel.exit_code
        return kernel.exit_code

    process.wait = reap
    monkeypatch.setattr(ownership, "_kernel", lambda: kernel)
    owner = ownership.capture_owned_popen(process)
    yield kernel, process, owner, reaps
    owner.close()


def _private_error(code):
    return pytest.raises(ownership.OwnedProcessInspectionError, match="^" + code + "$")


def test_capture_duplicates_only_the_exact_existing_handle_noninheritable(captured):
    kernel, process, owner, reaps = captured
    assert kernel.calls[0] == ("duplicate", -1, 100, -1, 0, False, 2)
    assert owner.identity == ownership.OwnedProcessIdentity(process.pid, kernel.birth)
    assert owner._handle == 200 and process._handle == 100 and not kernel.closed and not reaps
    assert repr(owner) == "RetainedWindowsProcessHandle()"
    with pytest.raises(FrozenInstanceError):
        owner.identity.pid = 99


@pytest.mark.parametrize("invalid", ["proxy", "pid-bool", "pid-zero", "handle-zero"])
def test_capture_refuses_pid_proxies_and_invalid_owned_process_state(monkeypatch, invalid):
    process = object.__new__(subprocess.Popen)
    process._child_created = False
    process.pid, process._handle = 41, 100
    if invalid == "proxy":
        process = object()
    elif invalid == "pid-bool":
        process.pid = True
    elif invalid == "pid-zero":
        process.pid = 0
    else:
        process._handle = 0
    monkeypatch.setattr(ownership, "_kernel", lambda: pytest.fail("native_api_for_invalid_input"))
    with _private_error("owned_process_invalid"):
        ownership.capture_owned_popen(process)


@pytest.mark.parametrize("fault", ["duplicate-false", "duplicate-raise", "flags-false", "inheritable", "pid", "birth-false", "birth-zero"])
def test_capture_failure_closes_only_its_duplicate_and_has_fixed_errors(monkeypatch, fault):
    kernel = Kernel()
    kernel.fault = fault
    if fault == "pid":
        kernel.pid += 1
    if fault == "birth-zero":
        kernel.birth = 0
    process = object.__new__(subprocess.Popen)
    process._child_created = False
    process.pid, process._handle = 41, 100
    monkeypatch.setattr(ownership, "_kernel", lambda: kernel)
    with _private_error("owned_process_capture_unverified") as error:
        ownership.capture_owned_popen(process)
    assert PRIVATE not in str(error.value)
    assert kernel.closed == ([] if fault in {"duplicate-false", "duplicate-raise"} else [200])
    assert process._handle == 100


def test_control_interruption_after_confirmed_duplicate_closes_only_that_duplicate(monkeypatch):
    kernel = Kernel()
    process = object.__new__(subprocess.Popen)
    process._child_created = False
    process.pid, process._handle = 41, 100

    def interrupted(*args):
        raise KeyboardInterrupt

    monkeypatch.setattr(kernel, "GetProcessTimes", interrupted)
    monkeypatch.setattr(ownership, "_kernel", lambda: kernel)
    with pytest.raises(KeyboardInterrupt):
        ownership.capture_owned_popen(process)
    assert kernel.closed == [200] and process._handle == 100


def test_live_poll_and_timeout_never_read_exit_or_reap_or_close(captured):
    kernel, process, owner, reaps = captured
    identity = owner.identity
    assert owner.poll_verified_exit() is None
    assert owner.wait_for_verified_exit(timeout_seconds=0.05) is None
    assert owner.identity is identity and process.returncode is None and not reaps and not kernel.closed
    assert not any(call[0] == "exit" for call in kernel.calls)


@pytest.mark.parametrize("exit_code", [0, 259, 0xC000013A])
def test_signaled_exit_requires_exact_popen_reap_including_valid_exit_259(captured, exit_code):
    kernel, process, owner, reaps = captured
    kernel.state, kernel.exit_code = 0, exit_code
    result = owner.wait_for_verified_exit(timeout_seconds=1)
    assert type(result) is ownership.VerifiedOwnedProcessExit
    assert result.identity == owner.identity and result.exit_code == process.returncode == exit_code
    assert len(reaps) == 1 and 0 <= reaps[0] <= 1
    assert [call[0] for call in kernel.calls].count("exit") == 2
    with pytest.raises(FrozenInstanceError):
        result.exit_code = 0


@pytest.mark.parametrize("field", ["pid", "birth"])
def test_identity_change_prevents_even_a_signaled_handle_from_qualifying(captured, field):
    kernel, process, owner, reaps = captured
    kernel.state = 0
    setattr(kernel, field, getattr(kernel, field) + 1)
    with _private_error("owned_process_identity_changed"):
        owner.poll_verified_exit()
    assert not reaps and not kernel.closed and process.returncode is None


@pytest.mark.parametrize("failure", ["wait-failed", "wait-raise"])
def test_failed_native_wait_is_not_death_even_with_still_active_exit_code(captured, failure):
    kernel, process, owner, reaps = captured
    kernel.state = 0xFFFFFFFF
    kernel.fault = failure
    with _private_error("owned_process_wait_unverified") as error:
        owner.poll_verified_exit()
    assert PRIVATE not in str(error.value) and not reaps and process.returncode is None


def test_native_exit_query_failure_after_signal_does_not_qualify(captured):
    kernel, process, owner, reaps = captured
    kernel.state, kernel.fault = 0, "exit-false"
    with _private_error("owned_process_exit_unverified"):
        owner.poll_verified_exit()
    assert not reaps and process.returncode is None


@pytest.mark.parametrize("failure", ["timeout", "native-error", "wrong-exit"])
def test_missing_or_inconsistent_direct_reap_never_mints_a_record(captured, failure):
    kernel, process, owner, reaps = captured
    kernel.state = 0

    def reap(timeout=None):
        reaps.append(timeout)
        if failure == "timeout":
            raise subprocess.TimeoutExpired(PRIVATE, timeout)
        if failure == "native-error":
            raise OSError(PRIVATE)
        return kernel.exit_code + 1

    process.wait = reap
    with _private_error("owned_process_reap_unverified") as error:
        owner.poll_verified_exit()
    assert PRIVATE not in str(error.value) and len(reaps) == 1 and not kernel.closed


def test_identity_is_checked_again_after_popen_wait(captured):
    kernel, process, owner, reaps = captured
    kernel.state = 0

    def reap(timeout=None):
        reaps.append(timeout)
        kernel.birth += 1
        return kernel.exit_code

    process.wait = reap
    with _private_error("owned_process_identity_changed"):
        owner.poll_verified_exit()
    assert len(reaps) == 1


def test_close_is_idempotent_never_closes_borrowed_handle_and_closed_is_not_death(captured):
    kernel, process, owner, reaps = captured
    owner.close()
    owner.close()
    assert kernel.closed == [200] and process._handle == 100 and not reaps
    with _private_error("owned_process_handle_closed"):
        owner.poll_verified_exit()


def test_failed_close_detaches_once_and_cannot_produce_death(captured):
    kernel, process, owner, reaps = captured
    kernel.fault = "close-false"
    with _private_error("owned_process_close_unverified"):
        owner.close()
    owner.close()
    assert kernel.closed == [200] and process._handle == 100 and not reaps
    with _private_error("owned_process_handle_closed"):
        owner.poll_verified_exit()


def test_busy_observation_cannot_close_or_inspect_a_handle_concurrently(captured):
    kernel, process, owner, reaps = captured
    count = len(kernel.calls)
    assert owner._lock.acquire(blocking=False)
    try:
        assert owner.poll_verified_exit() is None
        with _private_error("owned_process_busy"):
            owner.close()
        assert len(kernel.calls) == count and not reaps and not kernel.closed
    finally:
        owner._lock.release()
    assert owner._handle == 200 and process._handle == 100


def test_native_wait_and_reap_consume_one_original_deadline(captured, monkeypatch):
    kernel, process, owner, reaps = captured
    kernel.state = 0
    ticks = iter([10, 10, 10.25, 10.75])
    monkeypatch.setattr(ownership, "_monotonic", lambda: next(ticks))
    result = owner.wait_for_verified_exit(timeout_seconds=1)
    assert result.exit_code == 259
    assert [call for call in kernel.calls if call[0] == "wait"] == [("wait", 200, 750), ("wait", 200, 0)]
    assert reaps == [0.25] and process.returncode == 259


def test_actual_hidden_owned_windows_child_live_timeout_exit259_and_original_handle_survival():
    assert os.name == "nt", "Windows ownership gate requires actual Windows; Linux remains unqualified"
    executable = str(Path(getattr(sys, "_base_executable", sys.executable)).resolve())
    # Absolute isolated base Python needs no inherited application/DB credentials.
    allowed = {"systemroot", "systemdrive", "windir", "comspec", "temp", "tmp"}
    environment = {key: value for key, value in os.environ.items() if key.lower() in allowed}
    process = subprocess.Popen([executable, "-I", "-S", "-c",
        "import sys;sys.stdin.buffer.read(1);sys.exit(259)"], stdin=subprocess.PIPE,
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, env=environment,
        close_fds=True, creationflags=subprocess.CREATE_NO_WINDOW)
    owners, forced = [], False
    try:
        first = ownership.capture_owned_popen(process)
        owners.append(first)
        assert first.identity.pid == process.pid and first.identity.creation_time_100ns > 0
        assert first.poll_verified_exit() is None
        assert first.wait_for_verified_exit(timeout_seconds=0.02) is None
        first.close()
        first.close()
        with _private_error("owned_process_handle_closed"):
            first.poll_verified_exit()
        # Capturing again proves closing the duplicate did not steal/close Popen.
        second = ownership.capture_owned_popen(process)
        owners.append(second)
        assert second.identity == first.identity and second.poll_verified_exit() is None
        process.stdin.write(b"x")
        process.stdin.flush()
        result = second.wait_for_verified_exit(timeout_seconds=5)
        assert type(result) is ownership.VerifiedOwnedProcessExit
        assert result.identity == first.identity and result.exit_code == process.returncode == 259
    finally:
        try:
            if process.stdin is not None and not process.stdin.closed:
                process.stdin.close()
            try:
                process.wait(timeout=3)
            except subprocess.TimeoutExpired:
                forced = True
                process.terminate()
                try:
                    process.wait(timeout=2)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait(timeout=2)
        finally:
            for owner in owners:
                owner.close()
    assert not forced, "owned_child_required_forced_cleanup"
