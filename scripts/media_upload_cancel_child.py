"""Test-only real host with read-only observations of Uvicorn request cancellation.

This is a separate child, not a replacement for the qualified TCP child. The
Server subclass delegates shutdown and its grace wait unchanged. Its snapshots
are synchronous: no extra yield, gather or cleanup can repair application
shutdown ordering. The bounded report contains only fixed keys, counts and
booleans, never request scopes, actor data, credentials or exception text.
"""
import asyncio
import base64
import json
import logging
import os
from pathlib import Path
import socket
import sys
import threading

import uvicorn


def _read_line(limit):
    output = bytearray()
    while len(output) < limit:
        part = os.read(sys.stdin.fileno(), 1)
        if not part:
            break
        output.extend(part)
        if part == b"\n":
            break
    return bytes(output)


def _marker(path):
    pending = path.with_suffix(".pending")
    pending.write_text(str(os.getpid()), encoding="ascii")
    pending.replace(path)


def _report(path, value):
    output = json.dumps(value, sort_keys=True, separators=(",", ":"))
    if len(output) > 16384:
        raise ValueError("owned_media_cancel_report_unbounded")
    pending = path.with_suffix(".pending")
    pending.write_text(output, encoding="ascii")
    pending.replace(path)


async def _serve(listener, ready, stopped, observation):
    # Import the real app only after main() has disabled logging. The parent
    # supplies only its fresh clone's restricted URLs and private fixture keys.
    from messenger_platform_api.main import app

    class ObservedServer(uvicorn.Server):
        def __init__(self, config):
            super().__init__(config)
            self.shutdown_calls = self.grace_wait_cancellations = self.observer_errors = 0
            self.shutdown_returned = False
            self.tracked_outer, self.outer_baselines, self.tracked_owners = (), (), ()
            self.entry = self.grace = self.post = None

        async def startup(self, sockets=None):
            await super().startup(sockets=sockets)
            if self.started and not self.should_exit:
                _marker(ready)

        def snapshot(self):
            # All access is synchronous. Do not inspect coroutine frames or
            # request scope/headers to correlate the two kinds of task.
            service = app.state.media_upload_service
            stats = service._admission.stats
            permits = tuple(service._admission.permits)
            return {
                "observer_errors": self.observer_errors,
                "server_tasks": len(self.server_state.tasks),
                "tracked_outer_count": len(self.tracked_outer),
                "tracked_outer_current": sum(task in self.server_state.tasks for task in self.tracked_outer),
                "tracked_outer_pending": sum(not task.done() for task in self.tracked_outer),
                "tracked_outer_cancelled": sum(task.cancelled() for task in self.tracked_outer),
                "tracked_outer_cancelling": sum(task.cancelling() for task in self.tracked_outer),
                "tracked_outer_cancel_delta": sum(task.cancelling()-baseline
                    for task, baseline in zip(self.tracked_outer, self.outer_baselines, strict=True)),
                "tracked_outer_baseline_zero": all(value == 0 for value in self.outer_baselines),
                "tracked_owners_count": len(self.tracked_owners),
                "tracked_owners_pending": sum(not task.done() for task in self.tracked_owners),
                "tracked_owners_cancelling": sum(task.cancelling() for task in self.tracked_owners),
                "owner_is_outer": any(owner is task for owner in self.tracked_owners for task in self.tracked_outer),
                "active": stats.active,
                "reserved_bytes": stats.reserved_bytes,
                "quarantined": stats.quarantined,
                "permit_count": len(permits),
                "permit_started": sum(permit.started for permit in permits),
                "permit_closing": sum(permit.closing for permit in permits),
                "receive_pending": sum(permit.pending is not None and not permit.pending.done() for permit in permits),
                "cleanup_tasks": len(service._cleanup_tasks),
                "cleanup_failures": service.cleanup_failures,
                "cleanup_healthy": getattr(app.state, "media_cleanup_healthy", False) is True,
                "should_exit": self.should_exit is True,
                "force_exit": self.force_exit is True,
            }

        async def _wait_tasks_to_complete(self):
            try:
                return await super()._wait_tasks_to_complete()
            except asyncio.CancelledError:
                self.grace_wait_cancellations += 1
                self.grace = self.snapshot()
                # wait_for must see its original cancellation. This observer
                # neither cancels a request nor changes the real grace wait.
                raise

        async def shutdown(self, sockets=None):
            self.shutdown_calls += 1
            self.tracked_outer = tuple(self.server_state.tasks)
            self.outer_baselines = tuple(task.cancelling() for task in self.tracked_outer)
            permits = tuple(app.state.media_upload_service._admission.permits)
            # BaseHTTPMiddleware may run the actual upload in an inner AnyIO
            # task. Preserve it separately; pointer equality is not required.
            self.tracked_owners = tuple(permit.owner_task for permit in permits)
            self.entry = self.snapshot()
            await super().shutdown(sockets=sockets)
            # This is the first observation after real shutdown. In particular
            # do not gather request tasks, yield once, or call drain_cleanup.
            self.post = self.snapshot()
            self.shutdown_returned = True
            _report(observation, {
                "version": 1, "pid": os.getpid(), "shutdown_calls": self.shutdown_calls,
                "grace_wait_cancellations": self.grace_wait_cancellations,
                "shutdown_returned": self.shutdown_returned,
                "entry": self.entry, "grace": self.grace, "post": self.post,
            })

    config = uvicorn.Config(app, workers=1, loop="asyncio", http="h11", lifespan="on",
        access_log=False, log_config=None, log_level="critical", use_colors=False,
        timeout_keep_alive=1, timeout_graceful_shutdown=3, limit_concurrency=8)
    server = ObservedServer(config)
    loop = asyncio.get_running_loop()
    control = {"received": False, "valid": False}

    def request_stop(valid):
        control.update(received=True, valid=valid)
        server.should_exit = True

    def read_control():
        try:
            command = _read_line(16)
            valid = command in (b"stop\n", b"")
        except Exception:
            valid = False
        try:
            loop.call_soon_threadsafe(request_stop, valid)
        except RuntimeError:
            pass

    reader = threading.Thread(target=read_control, name="owned-media-cancel-control", daemon=True)
    reader.start()
    try:
        # This inherited startup handoff is outside the observed shutdown path.
        await asyncio.sleep(0)
        if control["received"]:
            return 1
        await server.serve(sockets=[listener])
        if (not control["received"] or not control["valid"] or not server.started
                or not server.shutdown_returned or not observation.exists()
                or getattr(server.lifespan, "startup_failed", True) is not False
                or getattr(server.lifespan, "shutdown_failed", True) is not False
                or getattr(server.lifespan, "error_occurred", True) is not False
                or getattr(app.state, "media_cleanup_healthy", False) is not True):
            return 1
        reader.join(timeout=0.2)
        if reader.is_alive():
            return 1
        # Lifecycle marker only: the parent independently requires the complete
        # observation report and durable post-reap lease/source invariants.
        _marker(stopped)
        return 0
    finally:
        listener.close()


def main():
    logging.disable(logging.CRITICAL)
    listener = None
    try:
        data = json.loads(_read_line(65536))
        expected = {"ready_path", "stopped_path", "observation_path",
            "socket_share" if os.name == "nt" else "socket_fd"}
        if type(data) is not dict or set(data) != expected:
            raise ValueError("owned_media_cancel_control_invalid")
        if os.name == "nt":
            listener = socket.fromshare(base64.b64decode(data["socket_share"], validate=True))
        else:
            listener = socket.socket(fileno=data["socket_fd"])
        if listener.getsockname()[0] != "127.0.0.1":
            raise ValueError("owned_media_cancel_listener_invalid")
        ready, stopped, observation = (Path(data[name]) for name in
            ("ready_path", "stopped_path", "observation_path"))
        if (any(not path.is_absolute() for path in (ready, stopped, observation))
                or len({ready.parent, stopped.parent, observation.parent}) != 1
                or len({ready, stopped, observation}) != 3):
            raise ValueError("owned_media_cancel_markers_invalid")
        return asyncio.run(_serve(listener, ready, stopped, observation))
    except BaseException:
        print("owned_media_cancel_child_failed", file=sys.stderr, flush=True)
        return 1
    finally:
        if listener is not None:
            listener.close()


if __name__ == "__main__":
    raise SystemExit(main())
