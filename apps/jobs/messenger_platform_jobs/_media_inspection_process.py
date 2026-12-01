"""Owned child supervision and bounded pipe transport, no native decoding."""
from __future__ import annotations

import os
from pathlib import Path
import sys
import sysconfig
import tempfile
import time

from ._media_inspection_protocol import OUTPUT_LIMIT, ProtocolError, decode_response, request_header
from .media_inspection import InspectionContainmentError, InspectionResult


def _adapter():
    if sys.platform == "win32":
        from ._media_inspection_windows import WindowsProcess
        return WindowsProcess()
    # Linux group/resource implementation is retained for future CI, but its
    # parent-loss/descendant contract has not been proved on actual Linux.
    raise RuntimeError("inspection_platform_unverified")


def _command():
    executable = Path(getattr(sys, "_base_executable", sys.executable)).resolve(strict=True)
    jobs = str(Path(__file__).resolve().parent.parent)
    paths = list(dict.fromkeys([jobs, sysconfig.get_path("purelib"), sysconfig.get_path("platlib")]))
    code = ("import sys,runpy;sys.path[:0]=" + repr(paths)
            + ";runpy.run_module('messenger_platform_jobs._media_inspection_child',run_name='__main__')")
    return [str(executable), "-I", "-c", code]


def _environment(temp):
    # No inherited PATH/PYTHONPATH, DB URLs, keys, tickets, tenant IDs or labels.
    environment = {key: os.environ[key] for key in ("SystemRoot", "WINDIR") if key in os.environ}
    environment.update({"TEMP": str(temp), "TMP": str(temp), "TMPDIR": str(temp),
                        "PYTHONDONTWRITEBYTECODE": "1", "PYTHONIOENCODING": "utf-8"})
    return environment


class _Transport:
    def __init__(self, child, header, data):
        self.child = child
        self.parts = (memoryview(header), memoryview(data))
        self.part, self.offset = 0, 0
        self.output = bytearray()
        self.stderr = False
        self.failure = False
        self.total = 0
        self.eof = [False, False]
        self.nonblocking = False

    def _read(self, index, source):
        if self.eof[index] or self.failure:
            return
        try:
            chunk = os.read(source.fileno(), 1024)
        except BlockingIOError:
            return
        except BrokenPipeError:
            self.eof[index] = True
        except Exception:
            self.failure = True
        else:
            if not chunk:
                self.eof[index] = True
                return
            self.total += len(chunk)
            if self.total > OUTPUT_LIMIT:
                self.failure = True
            elif index:
                self.stderr = True
            else:
                self.output.extend(chunk)

    def _write(self):
        if self.part == len(self.parts) or self.failure:
            return
        try:
            view = self.parts[self.part]
            written = os.write(self.child.stdin.fileno(), view[self.offset:self.offset + 4096])
            self.offset += written
            if self.offset == len(view):
                self.part += 1
                self.offset = 0
            if self.part == len(self.parts):
                self.child.stdin.close()
                self.parts = ()
                self.part = 0
        except BlockingIOError:
            pass
        except Exception:
            self.failure = True

    def start(self):
        # CPython3.12+ supports nonblocking Windows pipes. Only parent ends are
        # changed; no thread can hold FileIO while another path closes it.
        for stream in (self.child.stdin, self.child.stdout, self.child.stderr):
            os.set_blocking(stream.fileno(), False)
        self.nonblocking = True

    def step(self):
        self._read(0, self.child.stdout)
        self._read(1, self.child.stderr)
        self._write()

    def finish(self, timeout=0.25):
        # The owned Job has stopped before this finite drain. Never read from
        # a pipe whose nonblocking setup did not finish successfully.
        deadline = time.monotonic() + timeout
        while self.nonblocking and not all(self.eof) and not self.failure:
            self._read(0, self.child.stdout)
            self._read(1, self.child.stderr)
            if time.monotonic() >= deadline:
                self.failure = True
            if not all(self.eof) and not self.failure:
                time.sleep(0.001)
        self.parts = ()


def inspect_owned(data, media_type, digest, timeout, cancelled):
    child = transport = None
    code = "inspection_internal"
    output = b""
    cleanup_failed = False
    deadline = time.monotonic() + timeout
    with tempfile.TemporaryDirectory(prefix="messenger-media-inspection-") as temp:
        try:
            child = _adapter()  # Retain the owner before any physical spawn.
            if cancelled.is_set():
                code = "inspection_cancelled"
            else:
                child.start(_command(), _environment(temp), temp)
                child.diagnostics()
                transport = _Transport(child, request_header(data, media_type, digest), data)
                transport.start()
                while True:
                    if cancelled.is_set():
                        code = "inspection_cancelled"
                        break
                    if time.monotonic() >= deadline:
                        code = "inspection_timeout"
                        break
                    transport.step()
                    if transport.failure:
                        code = "inspection_pipe"
                        break
                    status = child.poll()
                    if status is not None:
                        code = "inspection_exit" if status else "output_pending"
                        break
                    time.sleep(0.001)
        except Exception as error:
            code = "inspection_platform_unverified" if str(error) == "inspection_platform_unverified" else "inspection_process"
        finally:
            if child is not None:
                try:
                    child.stop(timeout=3)
                except BaseException:
                    cleanup_failed = True
                if transport is not None:
                    try:
                        transport.finish(timeout=0.25)
                    except BaseException:
                        cleanup_failed = True
                    if not cleanup_failed:
                        output = bytes(transport.output)
                try:
                    child.close()
                except BaseException:
                    cleanup_failed = True
            data_length = len(data)
            data = b""
        if cleanup_failed:
            raise InspectionContainmentError("inspection_cleanup_unconfirmed")
        if code == "output_pending" and transport is not None:
            if transport.failure or transport.stderr:
                code = "inspection_pipe"
            else:
                try:
                    return decode_response(output, media_type, data_length, digest)
                except ProtocolError:
                    code = "inspection_output"
        return InspectionResult("unconfirmed", code, media_type, data_length, digest)
