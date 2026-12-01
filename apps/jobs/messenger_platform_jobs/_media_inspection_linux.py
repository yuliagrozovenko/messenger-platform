"""Unverified Linux process-group adapter, disabled in the public selector.

Process groups/PDEATHSIG alone do not contain arbitrary native descendants after
parent SIGKILL. No production opt-in bypass exists; actual Linux containment and
supervisor scope must be proved before enabling this adapter.
"""
from __future__ import annotations

import os
import signal
import subprocess
import time


def child_limits():
    import resource

    resource.setrlimit(resource.RLIMIT_AS, (256 * 1024 * 1024,) * 2)
    resource.setrlimit(resource.RLIMIT_CPU, (3, 3))
    resource.setrlimit(resource.RLIMIT_FSIZE, (0, 0))
    resource.setrlimit(resource.RLIMIT_NOFILE, (32, 32))
    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))


class UnverifiedLinuxProcess:
    """Private validation target only; never selected by MediaInspector."""
    def __init__(self):
        self.process = None
        self.stdin = self.stdout = self.stderr = None
        self.pid = None
        self.last_cleanup = None

    def start(self, command, environment, cwd):
        self.process = subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
            stderr=subprocess.PIPE, env=environment, cwd=cwd, start_new_session=True, close_fds=True, bufsize=0)
        self.pid = self.process.pid
        self.stdin, self.stdout, self.stderr = self.process.stdin, self.process.stdout, self.process.stderr

    def diagnostics(self):
        if os.getpgid(self.pid) != self.pid:
            raise RuntimeError("inspection_process_group")
        return {"process_group": self.pid}

    def poll(self):
        return self.process.poll() if self.process is not None else None

    def stop(self, timeout=3):
        if self.process is None:
            return {"active_processes": 0, "direct_handle_reaped": True, "pid": None}
        try:
            os.killpg(self.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        self.process.wait(timeout=timeout)
        deadline = time.monotonic() + timeout
        while True:
            try:
                os.killpg(self.pid, 0)
            except ProcessLookupError:
                break
            if time.monotonic() >= deadline:
                raise RuntimeError("inspection_cleanup_unconfirmed")
            time.sleep(0.01)
        self.last_cleanup = {"platform": "linux_unverified_group", "pid": self.pid,
                             "active_processes": 0, "direct_handle_reaped": True}
        return self.last_cleanup

    def close(self):
        for stream in (self.stdin, self.stdout, self.stderr):
            if stream is not None:
                stream.close()
