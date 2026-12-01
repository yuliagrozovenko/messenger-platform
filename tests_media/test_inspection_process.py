"""Real Windows child/Job faults. Explicit profile; no skipped native gates."""
import asyncio
import ctypes
from ctypes import wintypes
import json
import os
from pathlib import Path
import sys
import threading
import time

import pytest

from messenger_platform_jobs import media_inspection as public
from messenger_platform_jobs import _media_inspection_process as process
from messenger_platform_jobs import _media_inspection_windows as windows

DATA = b"bounded text"


@pytest.fixture(autouse=True)
def native_platform(monkeypatch):
    assert sys.platform == "win32", "Linux inspection adapter is disabled pending actual containment proof"
    monkeypatch.setattr(public, "_GLOBAL_POISON", threading.Event())
    monkeypatch.setattr(public, "_GLOBAL_ADMISSION", threading.BoundedSemaphore(2))


def install(monkeypatch, owner, code):
    executable = process._command()[0]
    monkeypatch.setattr(process, "_adapter", lambda: owner)
    monkeypatch.setattr(process, "_command", lambda: [executable, "-I", "-c", code])


def closed(owner):
    assert owner.last_cleanup["active_processes"] == 0
    assert owner.last_cleanup["direct_handle_reaped"] is True
    assert owner.process is owner.thread is owner.job is None
    assert all(stream.closed for stream in owner._streams)
    assert not owner._raw_fds


async def wait_spawn(owner, task):
    deadline = time.monotonic() + 3
    while time.monotonic() < deadline:
        if owner.pid is not None:
            return
        if task.done():
            error = task.exception() if not task.cancelled() else None
            result = task.result() if error is None and not task.cancelled() else None
            pytest.fail(json.dumps({"barrier": "controller_finished_before_spawn", "phase": owner.phase,
                "failure": owner.last_failure, "cleanup": owner.last_cleanup,
                "exception": type(error).__name__ if error is not None else None,
                "outcome": result.outcome if result is not None else None,
                "code": result.code if result is not None else None}))
        await asyncio.sleep(public._poll_interval())
    pytest.fail(json.dumps({"barrier": "spawn_deadline", "phase": owner.phase,
                           "failure": owner.last_failure, "cleanup": owner.last_cleanup}))


async def cleanup_task(task, owner):
    if not task.done():
        task.cancel()
    outcome = (await asyncio.gather(task, return_exceptions=True))[0]
    if owner.last_cleanup is not None:
        closed(owner)
    else:
        assert owner.pid is None and owner.process is owner.thread is owner.job is None
        assert all(stream.closed for stream in owner._streams) and not owner._raw_fds
    if isinstance(outcome, BaseException) and not isinstance(outcome, asyncio.CancelledError):
        raise outcome


async def test_actual_timeout_kills_entire_job(monkeypatch):
    owner = windows.WindowsProcess()
    install(monkeypatch, owner, "import time;time.sleep(60)")
    result = await public.MediaInspector(timeout_seconds=0.15).inspect(DATA, "text/plain")
    assert result.outcome == "unconfirmed" and result.code == "inspection_timeout"
    closed(owner)


async def test_actual_cancel_waits_for_physical_cleanup(monkeypatch):
    owner = windows.WindowsProcess()
    install(monkeypatch, owner, "import time;time.sleep(60)")
    inspector = public.MediaInspector()
    task = asyncio.create_task(inspector.inspect(DATA, "text/plain"))
    try:
        await wait_spawn(owner, task)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        closed(owner)
    finally:
        await cleanup_task(task, owner)


@pytest.mark.parametrize("fault", ["atomic_attribute", "create_failure", "post_create_exception",
    "resume_failure", "membership_failure", "diagnostic_failure", "constructor_failure", "restore_failure"])
async def test_actual_spawn_faults_are_retained_and_reaped(monkeypatch, fault):
    class Owner(windows.WindowsProcess):
        diagnostic_calls = 0

        def diagnostics(self):
            self.diagnostic_calls += 1
            if fault == "diagnostic_failure" and self.diagnostic_calls == 2:
                raise RuntimeError("injected_diagnostic_failure")
            return super().diagnostics()

        def start(self, *args):
            super().start(*args)
            if fault == "constructor_failure":
                raise RuntimeError("injected_constructor_failure")

    owner = Owner()
    code = "import time;time.sleep(60)"
    install(monkeypatch, owner, code)
    deleted = []
    real_delete = owner.kernel.DeleteProcThreadAttributeList

    def delete(*args):
        deleted.append(1)
        return real_delete(*args)

    owner.kernel.DeleteProcThreadAttributeList = delete
    if fault == "atomic_attribute":
        real_update = owner.kernel.UpdateProcThreadAttribute
        owner.kernel.UpdateProcThreadAttribute = lambda *args: False if args[2] == 0x2000D else real_update(*args)
    elif fault == "create_failure":
        monkeypatch.setattr(process, "_command", lambda: [str(Path(sys.executable).parent / "missing-inspection-python.exe")])
    elif fault == "post_create_exception":
        real_create = owner.kernel.CreateProcessW

        def create(*args):
            assert real_create(*args)
            raise RuntimeError("injected_after_native_create")

        owner.kernel.CreateProcessW = create
    elif fault == "resume_failure":
        owner.kernel.ResumeThread = lambda *_: 0xFFFFFFFF
    elif fault == "membership_failure":
        owner.kernel.IsProcessInJob = lambda *_: False
    elif fault == "restore_failure":
        real_restore = windows.os.set_handle_inheritable
        injected = []

        def restore(handle, flag):
            if flag is False and not injected:
                injected.append(1)
                raise OSError("injected_first_restore")
            return real_restore(handle, flag)

        monkeypatch.setattr(windows.os, "set_handle_inheritable", restore)
    result = await public.MediaInspector().inspect(DATA, "text/plain")
    assert result.outcome == "unconfirmed" and result.code == "inspection_process"
    assert len(deleted) == 1
    if fault not in {"atomic_attribute", "create_failure"}:
        assert owner.pid is not None
    closed(owner)


async def test_pipe_constructor_failure_closes_raw_descriptors(monkeypatch):
    owner = windows.WindowsProcess()
    install(monkeypatch, owner, "import time;time.sleep(60)")
    descriptors = []
    real_pipe = windows.os.pipe

    def pipe():
        pair = real_pipe()
        descriptors.extend(pair)
        return pair

    def fail(*args, **kwargs):
        raise OSError("injected_fdopen")

    monkeypatch.setattr(windows.os, "pipe", pipe)
    monkeypatch.setattr(windows.os, "fdopen", fail)
    result = await public.MediaInspector().inspect(DATA, "text/plain")
    assert result.outcome == "unconfirmed"
    closed(owner)
    assert len(descriptors) == 2
    for descriptor in descriptors:
        with pytest.raises(OSError):
            os.fstat(descriptor)


@pytest.mark.parametrize("fault", ["nonblocking_setup", "read_failure", "write_failure", "zero_progress"])
async def test_actual_nonblocking_pipe_fault_is_bounded(monkeypatch, fault):
    owner = windows.WindowsProcess()
    install(monkeypatch, owner, "import time;time.sleep(60)")
    original_set = process.os.set_blocking
    original_read, original_write = process.os.read, process.os.write

    def set_blocking(descriptor, blocking):
        if fault == "nonblocking_setup" and descriptor == owner.stdout.fileno():
            raise OSError("injected_nonblocking_setup")
        return original_set(descriptor, blocking)

    def read(descriptor, count):
        if fault == "read_failure" and descriptor == owner.stdout.fileno():
            raise OSError("injected_pipe_read")
        return original_read(descriptor, count)

    def write(descriptor, data):
        if fault == "write_failure" and descriptor == owner.stdin.fileno():
            raise OSError("injected_pipe_write")
        if fault == "zero_progress" and descriptor == owner.stdin.fileno():
            return 0
        return original_write(descriptor, data)

    monkeypatch.setattr(process.os, "set_blocking", set_blocking)
    monkeypatch.setattr(process.os, "read", read)
    monkeypatch.setattr(process.os, "write", write)
    result = await public.MediaInspector(timeout_seconds=0.15).inspect(DATA, "text/plain")
    assert result.outcome == "unconfirmed"
    assert result.code == ("inspection_timeout" if fault == "zero_progress" else
                           "inspection_process" if fault == "nonblocking_setup" else "inspection_pipe")
    closed(owner)


async def test_blocked_two_megabyte_input_remains_cancellable(monkeypatch):
    owner = windows.WindowsProcess()
    install(monkeypatch, owner, "import time;time.sleep(60)")
    task = asyncio.create_task(public.MediaInspector().inspect(b"a" * public.MAX_BYTES, "text/plain"))
    try:
        await wait_spawn(owner, task)
        await asyncio.sleep(0.1)  # Parent event loop remains available during blocked write.
        assert not task.done()
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        closed(owner)
    finally:
        await cleanup_task(task, owner)


@pytest.mark.parametrize("code", ["data=bytearray(512*1024*1024)", "while True: pass"])
async def test_actual_resource_limits_fail_closed(monkeypatch, code):
    class Owner(windows.WindowsProcess):
        limits_confirmed = False

        def diagnostics(self):
            limits = windows._Limits()
            assert self.kernel.QueryInformationJobObject(self.job, 9, ctypes.byref(limits), ctypes.sizeof(limits), None)
            assert limits.process_memory == limits.job_memory == windows.MEMORY_LIMIT
            assert limits.basic.process_time == windows.CPU_SECONDS * 10_000_000
            assert limits.basic.processes == 8 and limits.basic.flags & 0x2000
            self.limits_confirmed = True
            return super().diagnostics()

    owner = Owner()
    install(monkeypatch, owner, code)
    result = await public.MediaInspector().inspect(DATA, "text/plain")
    assert result.outcome == "unconfirmed" and owner.limits_confirmed
    closed(owner)


async def test_exited_parent_live_descendants_are_killed(monkeypatch):
    class Owner(windows.WindowsProcess):
        calls = 0
        had_live_descendants = False

        def diagnostics(self):
            self.calls += 1
            if self.calls == 2:
                deadline = time.monotonic() + 3
                while self.poll() is None and time.monotonic() < deadline:
                    time.sleep(0.005)
                assert self.poll() is not None
                self.had_live_descendants = self.accounting()["active_processes"] > 0
                assert self.had_live_descendants
                raise RuntimeError("injected_diagnostic_after_exit")
            return super().diagnostics()

    owner = Owner()
    code = ("import subprocess,sys,os;subprocess.Popen([sys.executable,'-I','-c',"
            "'import time;time.sleep(60)'],creationflags=subprocess.CREATE_NO_WINDOW);os._exit(0)")
    install(monkeypatch, owner, code)
    result = await public.MediaInspector().inspect(DATA, "text/plain")
    assert result.outcome == "unconfirmed" and owner.had_live_descendants
    closed(owner)


@pytest.mark.parametrize("code", ["import os;os._exit(7)",
    "import sys;sys.stdout.buffer.write(b'x'*8192);sys.stdout.flush()",
    "import sys;sys.stderr.write('native diagnostic must never surface');sys.stderr.flush()"])
async def test_actual_crash_and_bounded_output(monkeypatch, code):
    owner = windows.WindowsProcess()
    install(monkeypatch, owner, code)
    result = await public.MediaInspector().inspect(DATA, "text/plain")
    assert result.outcome == "unconfirmed"
    assert "native diagnostic" not in repr(result)
    closed(owner)


async def test_parent_loss_kill_on_close_is_not_inherited(tmp_path):
    jobs = str(Path(__file__).resolve().parents[1] / "apps/jobs")
    executable = process._command()[0]
    child_code = ("import subprocess,sys,time,os;subprocess.Popen([sys.executable,'-I','-c',"
        "'import time;time.sleep(60)'],creationflags=subprocess.CREATE_NO_WINDOW);"
        "os.write(sys.stdout.fileno(),b'descendant_entered\\n');time.sleep(60)")
    code = ("import sys,time,json,os\nsys.path.insert(0," + repr(jobs) + ")\np=None\ntry:\n"
        " from messenger_platform_jobs._media_inspection_windows import WindowsProcess\n"
        " p=WindowsProcess()\n p.start([sys.executable,'-I','-c'," + repr(child_code) + "],"
        "{'SystemRoot':os.environ['SystemRoot']}," + repr(str(tmp_path)) + ")\n"
        " assert p.stdout.readline()==b'descendant_entered\\n'\n time.sleep(0.1)\n"
        " print(json.dumps({'members':p.process_ids(),'job_inheritable':os.get_handle_inheritable(p.job)}),flush=True)\n"
        " time.sleep(60)\nexcept BaseException as error:\n"
        " diagnostic={'exception':type(error).__name__[:64],'phase':p.phase if p else 'initialize',"
        "'failure':p.last_failure if p else None}\n"
        " os.write(2,json.dumps(diagnostic).encode('ascii')+b'\\n')\n sys.exit(2)\n"
        "finally:\n if p is not None:\n  try:p.stop()\n  finally:p.close()\n")
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.OpenProcess.argtypes, kernel.OpenProcess.restype = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD], wintypes.HANDLE
    kernel.WaitForSingleObject.argtypes, kernel.WaitForSingleObject.restype = [wintypes.HANDLE, wintypes.DWORD], wintypes.DWORD
    kernel.TerminateProcess.argtypes, kernel.TerminateProcess.restype = [wintypes.HANDLE, wintypes.UINT], wintypes.BOOL
    kernel.CloseHandle.argtypes, kernel.CloseHandle.restype = [wintypes.HANDLE], wintypes.BOOL
    supervisor = await asyncio.create_subprocess_exec(executable, "-I", "-c", code,
        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
        env=process._environment(tmp_path), creationflags=0x08000000, limit=1024)
    handles = []
    try:
        line = await asyncio.wait_for(supervisor.stdout.readline(), timeout=5)
        if not line:
            await asyncio.wait_for(supervisor.wait(), timeout=3)
            raw_error = await asyncio.wait_for(supervisor.stderr.read(1025), timeout=1)
            diagnostic = {"stderr_present": bool(raw_error), "stderr_json": "unconfirmed"}
            if len(raw_error) <= 1024:
                try:
                    parsed = json.loads(raw_error)
                    if (type(parsed) is dict and set(parsed) == {"exception", "phase", "failure"}
                            and type(parsed["exception"]) is str and parsed["exception"].isidentifier()
                            and parsed["phase"] in {"initialize", "initialized", "create_job", "job_limits", "create_pipes",
                                "attribute_size", "attribute_initialize", "stdio_inheritance", "stdio_attribute",
                                "atomic_job_attribute", "create_process", "verify_membership", "resume", "running", "spawn_cleanup"}):
                        diagnostic = {"exception": parsed["exception"], "phase": parsed["phase"]}
                        failure = parsed["failure"]
                        if type(failure) is dict:
                            diagnostic.update({key: value for key, value in failure.items() if key in
                                {"errno", "winerror", "native_error"} and type(value) is int and 0 <= value <= 0xFFFFFFFF})
                except (ValueError, UnicodeError):
                    pass
            pytest.fail(json.dumps({"barrier": "supervisor_exit", "returncode": supervisor.returncode, **diagnostic}))
        assert 0 < len(line) <= 1024
        observation = json.loads(line)
        assert observation["job_inheritable"] is False
        assert 2 <= len(observation["members"]) <= 8
        for pid in observation["members"]:
            handle = kernel.OpenProcess(0x100000 | 0x1, False, pid)
            assert handle
            handles.append(handle)
            assert kernel.WaitForSingleObject(handle, 0) == 258
        supervisor.kill()
        await asyncio.wait_for(supervisor.wait(), timeout=3)
        assert all(kernel.WaitForSingleObject(handle, 3000) == 0 for handle in handles)
    finally:
        cleanup_failures = []
        try:
            if supervisor.returncode is None:
                try:
                    supervisor.kill()
                except ProcessLookupError:
                    pass
                except Exception:
                    cleanup_failures.append("supervisor_terminate")
            try:
                await asyncio.wait_for(supervisor.wait(), timeout=3)
            except Exception:
                cleanup_failures.append("supervisor_reap")
        finally:
            for handle in handles:
                try:
                    if kernel.WaitForSingleObject(handle, 0) == 258:
                        kernel.TerminateProcess(handle, 1)
                    if kernel.WaitForSingleObject(handle, 3000) != 0:
                        cleanup_failures.append("descendant_reap")
                except Exception:
                    cleanup_failures.append("descendant_terminate")
                finally:
                    if not kernel.CloseHandle(handle):
                        cleanup_failures.append("descendant_handle_close")
        assert not cleanup_failures, cleanup_failures
