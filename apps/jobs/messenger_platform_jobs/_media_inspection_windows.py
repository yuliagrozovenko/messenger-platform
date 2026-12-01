"""Private Windows10+ Job adapter with atomic creation-time enrollment.

JOB_LIST closes the parent-death gap before explicit suspended membership check.
Only the three child stdio handles are inherited; the Job handle never is.
https://learn.microsoft.com/windows/win32/api/processthreadsapi/nf-processthreadsapi-updateprocthreadattribute
"""
from __future__ import annotations

import ctypes as c
from ctypes import wintypes as w
import os
import subprocess
import time

MEMORY_LIMIT = 256 * 1024 * 1024
CPU_SECONDS = 3


class _BasicLimits(c.Structure):
    _fields_ = [("process_time", c.c_int64), ("job_time", c.c_int64), ("flags", w.DWORD),
                ("min_working", c.c_size_t), ("max_working", c.c_size_t), ("processes", w.DWORD),
                ("affinity", c.c_size_t), ("priority", w.DWORD), ("scheduling", w.DWORD)]


class _IoCounters(c.Structure):
    _fields_ = [(name, c.c_uint64) for name in ("read_ops", "write_ops", "other_ops", "read", "write", "other")]


class _Limits(c.Structure):
    _fields_ = [("basic", _BasicLimits), ("io", _IoCounters), ("process_memory", c.c_size_t),
                ("job_memory", c.c_size_t), ("peak_process", c.c_size_t), ("peak_job", c.c_size_t)]


class _Accounting(c.Structure):
    _fields_ = [(name, c.c_int64) for name in ("user", "kernel", "period_user", "period_kernel")] + [
        (name, w.DWORD) for name in ("page_faults", "total", "active", "terminated")]


class _Startup(c.Structure):
    _fields_ = [("cb", w.DWORD), ("reserved", w.LPWSTR), ("desktop", w.LPWSTR), ("title", w.LPWSTR),
                ("x", w.DWORD), ("y", w.DWORD), ("xsize", w.DWORD), ("ysize", w.DWORD),
                ("xchars", w.DWORD), ("ychars", w.DWORD), ("fill", w.DWORD), ("flags", w.DWORD),
                ("show", w.WORD), ("reserved_size", w.WORD), ("reserved_data", c.POINTER(c.c_byte)),
                ("stdin", w.HANDLE), ("stdout", w.HANDLE), ("stderr", w.HANDLE)]


class _StartupEx(c.Structure):
    _fields_ = [("startup", _Startup), ("attributes", c.c_void_p)]


class _ProcessInfo(c.Structure):
    _fields_ = [("process", w.HANDLE), ("thread", w.HANDLE), ("pid", w.DWORD), ("tid", w.DWORD)]


def _kernel():
    kernel = c.WinDLL("kernel32", use_last_error=True)
    signatures = {
        "CreateJobObjectW": ([c.c_void_p, w.LPCWSTR], w.HANDLE),
        "SetInformationJobObject": ([w.HANDLE, c.c_int, c.c_void_p, w.DWORD], w.BOOL),
        "QueryInformationJobObject": ([w.HANDLE, c.c_int, c.c_void_p, w.DWORD, c.c_void_p], w.BOOL),
        "TerminateJobObject": ([w.HANDLE, w.UINT], w.BOOL),
        "IsProcessInJob": ([w.HANDLE, w.HANDLE, c.POINTER(w.BOOL)], w.BOOL),
        "InitializeProcThreadAttributeList": ([c.c_void_p, w.DWORD, w.DWORD, c.POINTER(c.c_size_t)], w.BOOL),
        "UpdateProcThreadAttribute": ([c.c_void_p, w.DWORD, c.c_size_t, c.c_void_p,
                                        c.c_size_t, c.c_void_p, c.c_void_p], w.BOOL),
        "DeleteProcThreadAttributeList": ([c.c_void_p], None),
        "CreateProcessW": ([w.LPCWSTR, w.LPWSTR, c.c_void_p, c.c_void_p, w.BOOL, w.DWORD,
                             c.c_void_p, w.LPCWSTR, c.POINTER(_StartupEx), c.POINTER(_ProcessInfo)], w.BOOL),
        "ResumeThread": ([w.HANDLE], w.DWORD),
        "WaitForSingleObject": ([w.HANDLE, w.DWORD], w.DWORD),
        "GetExitCodeProcess": ([w.HANDLE, c.POINTER(w.DWORD)], w.BOOL),
        "TerminateProcess": ([w.HANDLE, w.UINT], w.BOOL),
        "CloseHandle": ([w.HANDLE], w.BOOL),
    }
    for name, (arguments, result) in signatures.items():
        function = getattr(kernel, name)
        function.argtypes, function.restype = arguments, result
    return kernel


class WindowsProcess:
    """State is retained before every fallible spawn/enrollment/resume step."""
    def __init__(self):
        self.kernel = _kernel()
        self.job = self.process = self.thread = None
        self.pid = self.returncode = None
        self.stdin = self.stdout = self.stderr = None
        self._streams, self._raw_fds = [], set()
        self.last_cleanup = None
        self.phase = "initialized"
        self.last_failure = self.last_native_error = None

    def _fail(self, code):
        self.last_native_error = c.get_last_error()
        raise RuntimeError(code)

    def _pipe(self):
        read_fd, write_fd = os.pipe()
        self._raw_fds.update((read_fd, write_fd))
        streams = []
        for descriptor, mode in ((read_fd, "rb"), (write_fd, "wb")):
            stream = os.fdopen(descriptor, mode, buffering=0)
            self._streams.append(stream)
            self._raw_fds.remove(descriptor)
            streams.append(stream)
        return streams

    def start(self, command, environment, cwd):
        try:
            self._start(command, environment, cwd)
        except BaseException as error:
            def number(value):
                return value if type(value) is int and 0 <= value <= 0xFFFFFFFF else None
            self.last_failure = {"phase": self.phase, "exception": type(error).__name__[:64],
                                 "errno": number(getattr(error, "errno", None)),
                                 "winerror": number(getattr(error, "winerror", None)),
                                 "native_error": number(self.last_native_error)}
            raise

    def _start(self, command, environment, cwd):
        import msvcrt

        self.phase = "create_job"
        self.job = self.kernel.CreateJobObjectW(None, None)
        if not self.job:
            self._fail("inspection_job_create")
        limits = _Limits()
        limits.basic.flags = 0x2000 | 0x100 | 0x200 | 0x2 | 0x8
        limits.basic.process_time = CPU_SECONDS * 10_000_000
        limits.basic.processes = 8
        limits.process_memory = limits.job_memory = MEMORY_LIMIT
        self.phase = "job_limits"
        if not self.kernel.SetInformationJobObject(self.job, 9, c.byref(limits), c.sizeof(limits)):
            self._fail("inspection_job_limits")
        self.phase = "create_pipes"
        child_input, self.stdin = self._pipe()
        self.stdout, child_output = self._pipe()
        self.stderr, child_error = self._pipe()
        child_streams = (child_input, child_output, child_error)
        handles = (w.HANDLE * 3)(*(msvcrt.get_osfhandle(stream.fileno()) for stream in child_streams))
        jobs = (w.HANDLE * 1)(self.job)
        size = c.c_size_t()
        self.phase = "attribute_size"
        self.kernel.InitializeProcThreadAttributeList(None, 2, 0, c.byref(size))
        if not 0 < size.value <= 65536:
            self._fail("inspection_attribute_size")
        storage = c.create_string_buffer(size.value)
        initialized = False
        old_flags = {}
        try:
            self.phase = "attribute_initialize"
            if not self.kernel.InitializeProcThreadAttributeList(storage, 2, 0, c.byref(size)):
                self._fail("inspection_attribute_create")
            initialized = True
            self.phase = "stdio_inheritance"
            for handle in handles:
                old_flags[handle] = os.get_handle_inheritable(handle)
                os.set_handle_inheritable(handle, True)
            for attribute, value in ((0x20002, handles), (0x2000D, jobs)):
                self.phase = "stdio_attribute" if attribute == 0x20002 else "atomic_job_attribute"
                if not self.kernel.UpdateProcThreadAttribute(storage, 0, attribute, value, c.sizeof(value), None, None):
                    self._fail("inspection_atomic_enrollment")
            startup = _StartupEx()
            startup.startup.cb = c.sizeof(startup)
            startup.startup.flags = 0x100 | 0x1  # USESTDHANDLES | USESHOWWINDOW; SW_HIDE=0.
            startup.startup.stdin, startup.startup.stdout, startup.startup.stderr = handles
            startup.attributes = c.cast(storage, c.c_void_p)
            info = _ProcessInfo()
            block = c.create_unicode_buffer("\0".join(f"{key}={value}" for key, value in sorted(environment.items())) + "\0\0")
            line = c.create_unicode_buffer(subprocess.list2cmdline(command))
            self.phase = "create_process"
            try:
                created = self.kernel.CreateProcessW(command[0], line, None, None, True,
                    0x80000 | 0x400 | 0x08000000 | 0x4, block, str(cwd), c.byref(startup), c.byref(info))
            finally:
                # Retain even a fault raised after the native call populated info.
                self.process, self.thread, self.pid = info.process, info.thread, int(info.pid) or None
            if not created:
                self._fail("inspection_process_create")
            self.phase = "verify_membership"
            self.diagnostics()
            self.phase = "resume"
            if self.kernel.ResumeThread(self.thread) == 0xFFFFFFFF:
                self._fail("inspection_process_resume")
            self.phase = "running"
        finally:
            cleanup_failed = False
            for handle, flag in old_flags.items():
                try:
                    os.set_handle_inheritable(handle, flag)
                except Exception:
                    cleanup_failed = True
            if initialized:
                try:
                    self.kernel.DeleteProcThreadAttributeList(storage)
                except Exception:
                    cleanup_failed = True
            for stream in child_streams:
                try:
                    stream.close()
                except Exception:
                    cleanup_failed = True
            if cleanup_failed:
                self.phase = "spawn_cleanup"
                raise RuntimeError("inspection_spawn_cleanup")

    def diagnostics(self):
        included = w.BOOL()
        if (not self.kernel.IsProcessInJob(self.process, self.job, c.byref(included)) or not included.value):
            raise RuntimeError("inspection_membership")
        return self.accounting()

    def accounting(self):
        value = _Accounting()
        if not self.kernel.QueryInformationJobObject(self.job, 1, c.byref(value), c.sizeof(value), None):
            raise RuntimeError("inspection_job_accounting")
        return {"active_processes": value.active, "total_processes": value.total}

    def process_ids(self):
        """Only this owned Job's bounded membership, for containment evidence."""
        class Members(c.Structure):
            _fields_ = [("assigned", w.DWORD), ("count", w.DWORD), ("ids", c.c_size_t * 16)]
        members = Members()
        if not self.kernel.QueryInformationJobObject(self.job, 3, c.byref(members), c.sizeof(members), None):
            raise RuntimeError("inspection_job_members")
        if members.assigned > 8 or members.count > 8 or members.count != members.assigned:
            raise RuntimeError("inspection_job_members_bound")
        return [int(members.ids[index]) for index in range(members.count)]

    def poll(self):
        if self.process is None:
            return None
        state = self.kernel.WaitForSingleObject(self.process, 0)
        if state == 258:
            return None
        if state != 0:
            raise RuntimeError("inspection_process_wait")
        code = w.DWORD()
        if not self.kernel.GetExitCodeProcess(self.process, c.byref(code)):
            raise RuntimeError("inspection_process_exit")
        self.returncode = code.value
        return self.returncode

    def stop(self, timeout=3):
        deadline = time.monotonic() + timeout
        failed = False
        # Terminate the exact handle even if creation-time enrollment diagnostics
        # failed; do not condition ownership on a successful start() return.
        if self.process is not None:
            if self.kernel.WaitForSingleObject(self.process, 0) == 258:
                terminated = self.kernel.TerminateProcess(self.process, 1)
                if not terminated and self.kernel.WaitForSingleObject(self.process, 0) != 0:
                    failed = True
        if self.job is not None:
            failed |= not bool(self.kernel.TerminateJobObject(self.job, 1))
        signaled = self.process is None
        if self.process is not None:
            signaled = self.kernel.WaitForSingleObject(self.process, max(0, int((deadline - time.monotonic()) * 1000))) == 0
        active = 0
        if self.job is not None:
            while (active := self.accounting()["active_processes"]) and time.monotonic() < deadline:
                time.sleep(0.01)
        self.last_cleanup = {"platform": "windows_job", "pid": self.pid,
                             "direct_handle_reaped": signaled, "active_processes": active}
        if failed or not signaled or active:
            raise RuntimeError("inspection_cleanup_unconfirmed")
        return self.last_cleanup

    def close(self):
        failed = False
        for stream in self._streams:
            try:
                stream.close()
            except Exception:
                failed = True
        for descriptor in self._raw_fds:
            try:
                os.close(descriptor)
            except OSError:
                failed = True
        self._raw_fds.clear()
        for name in ("thread", "process", "job"):
            handle = getattr(self, name)
            if handle:
                failed |= not bool(self.kernel.CloseHandle(handle))
                setattr(self, name, None)
        if failed:
            raise RuntimeError("inspection_handle_close")
