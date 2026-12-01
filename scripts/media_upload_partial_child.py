"""Separate test host observing one real partial-body ASGI receive attempt.

The qualified TCP child is unchanged. PartialReceiveObserver awaits each original
receive once, returns the same event, and propagates its exceptions. A read-only
call_soon callback can witness a new pending intake receive after the proper
prefix has returned. It creates no receive task, sleep, drain or shutdown hook.
All on-disk observations contain fixed-schema integers and booleans only.
"""
import asyncio
import base64
import hashlib
import json
import logging
import os
from pathlib import Path
import re
import socket
import sys
import threading

import uvicorn


_RAW_PATH = re.compile(rb"/v1/media/uploads/[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}/content\Z")


def _raw_upload(scope):
    return (scope.get("type") == "http" and scope.get("method") == "PUT"
        and scope.get("asgi", {}).get("spec_version") == "2.3"
        and type(scope.get("raw_path")) is bytes and _RAW_PATH.fullmatch(scope["raw_path"]) is not None
        and scope.get("query_string", b"") == b"")


def _atomic_json(path, value):
    output = json.dumps(value, sort_keys=True, separators=(",", ":"))
    if len(output) > 16384 or any(type(item) not in (int, bool) for item in value.values()):
        raise ValueError("owned_media_partial_observation_invalid")
    pending = path.with_suffix(".pending")
    pending.write_text(output, encoding="ascii")
    pending.replace(path)


class PartialReceiveObserver:
    """Transparent ASGI3 wrapper; only the first exact raw PUT is observed.

    The app and synthetic-prefix oracle are injected without importing the real
    application. Retried PUTs and all other scopes pass through unchanged.
    """

    def __init__(self, app, witness_path, observation_path, *, prefix_bytes, declared_bytes, prefix_sha256):
        if (type(prefix_bytes) is not int or prefix_bytes != 4096 or type(declared_bytes) is not int
                or not prefix_bytes < declared_bytes <= 2*1024*1024
                or type(prefix_sha256) is not str or re.fullmatch(r"[0-9a-f]{64}", prefix_sha256) is None):
            raise ValueError("owned_media_partial_prefix_invalid")
        self.app, self.witness_path, self.observation_path = app, witness_path, observation_path
        self.prefix_bytes, self.declared_bytes, self.prefix_sha256 = prefix_bytes, declared_bytes, prefix_sha256
        self.selected = False
        self.digest = hashlib.sha256()
        self.receive_calls = self.receive_returns = self.nonempty_returns = self.returned_bytes = 0
        self.disconnect_returns = self.witness_disconnect_returns = self.final_body_returns = 0
        self.cancelled_receives = self.receive_errors = self.invalid_events = self.concurrent_receives = 0
        self.observer_errors = self.witness_epoch = 0
        self.all_more_body = True
        self.in_receive = self.request_finished = self.request_returned = False
        self.witness_written = self.final_report_written = False
        self.next_was_pending = self.previous_task_done = self.next_task_distinct = False
        self.pending_matches_permit = self.receive_uncancelled = False
        self.witness_disconnect_task_same = self.witness_disconnect_epoch_same = False
        self.last_payload_task = self.witness_task = None

    def _prefix_matches(self):
        return self.returned_bytes == self.prefix_bytes and self.digest.hexdigest() == self.prefix_sha256

    def _ready(self):
        return (self._prefix_matches() and self.all_more_body and self.nonempty_returns > 0
            and self.disconnect_returns == self.final_body_returns == self.cancelled_receives == 0
            and self.receive_errors == self.invalid_events == self.concurrent_receives == self.observer_errors == 0)

    def snapshot(self, stage):
        return {
            "version": 1, "pid": os.getpid(), "stage": stage,
            "prefix_bytes": self.prefix_bytes, "declared_bytes": self.declared_bytes,
            "receive_calls": self.receive_calls, "receive_returns": self.receive_returns,
            "nonempty_returns": self.nonempty_returns, "returned_bytes": self.returned_bytes,
            "disconnect_returns": self.disconnect_returns, "witness_disconnect_returns": self.witness_disconnect_returns,
            "final_body_returns": self.final_body_returns, "cancelled_receives": self.cancelled_receives,
            "receive_errors": self.receive_errors, "invalid_events": self.invalid_events,
            "concurrent_receives": self.concurrent_receives, "observer_errors": self.observer_errors,
            "witness_epoch": self.witness_epoch, "prefix_matches": self._prefix_matches(),
            "witness_task_cancelling": self.witness_task.cancelling() if self.witness_task is not None else 0,
            "witness_task_done": self.witness_task.done() if self.witness_task is not None else False,
            "witness_task_cancelled": self.witness_task.cancelled() if self.witness_task is not None else False,
            "all_more_body": self.all_more_body, "witness_written": self.witness_written,
            "next_was_pending": self.next_was_pending, "previous_task_done": self.previous_task_done,
            "next_task_distinct": self.next_task_distinct, "pending_matches_permit": self.pending_matches_permit,
            "receive_uncancelled": self.receive_uncancelled, "request_finished": self.request_finished,
            "request_returned": self.request_returned,
            "witness_disconnect_task_same": self.witness_disconnect_task_same,
            "witness_disconnect_epoch_same": self.witness_disconnect_epoch_same,
        }

    def _mark_pending(self, task, epoch):
        try:
            # This callback runs only after the original receive has yielded.
            # A synchronously returned/cancelled receive invalidates in_receive
            # before the callback gets a turn, including across newer epochs.
            if (self.witness_written or self.request_finished or not self.in_receive
                    or self.receive_calls != epoch or not self._ready()
                    or task is None or task.done() or task.cancelling() != 0
                    or self.last_payload_task is None or self.last_payload_task is task
                    or not self.last_payload_task.done()):
                return
            permits = tuple(self.app.state.media_upload_service._admission.permits)
            if (len(permits) != 1 or permits[0].pending is not task
                    or not permits[0].started or permits[0].closing):
                return
            self.witness_task, self.witness_epoch = task, epoch
            self.next_was_pending = self.previous_task_done = self.next_task_distinct = True
            self.pending_matches_permit = self.receive_uncancelled = True
            self.witness_written = True
            _atomic_json(self.witness_path, self.snapshot(1))
            # A completed receive Task retains its body result. The fixed
            # witness booleans now suffice; retain no completed prefix task.
            self.last_payload_task = None
        except Exception:
            # Instrumentation failures cannot change the original receive.
            self.observer_errors += 1
            self.witness_written = False

    def _returned(self, event, task, epoch):
        self.receive_returns += 1
        if type(event) is not dict:
            self.invalid_events += 1
            return
        if event.get("type") == "http.disconnect":
            self.disconnect_returns += 1
            self.witness_disconnect_task_same = task is self.witness_task
            self.witness_disconnect_epoch_same = epoch == self.witness_epoch
            if self.witness_written and self.witness_disconnect_task_same and self.witness_disconnect_epoch_same:
                self.witness_disconnect_returns += 1
            return
        if event.get("type") != "http.request" or type(event.get("body", b"")) is not bytes:
            self.invalid_events += 1
            return
        body = event.get("body", b"")
        if event.get("more_body", False) is not True:
            self.all_more_body = False
            self.final_body_returns += 1
        if body:
            self.nonempty_returns += 1
            self.last_payload_task = task
            if len(body) <= self.prefix_bytes-self.returned_bytes:
                self.digest.update(body)
            else:
                self.invalid_events += 1
            self.returned_bytes += len(body)

    async def __call__(self, scope, receive, send):
        if self.selected or not _raw_upload(scope):
            return await self.app(scope, receive, send)
        self.selected = True

        async def observed_receive():
            if self.in_receive:
                self.concurrent_receives += 1
            self.receive_calls += 1
            epoch, task = self.receive_calls, asyncio.current_task()
            self.in_receive = True
            try:
                if self._ready() and not self.witness_written:
                    asyncio.get_running_loop().call_soon(self._mark_pending, task, epoch)
            except Exception:
                # Diagnostic inspection/scheduling must never replace an
                # original receive return or exception with its own failure.
                self.observer_errors += 1
            try:
                event = await receive()
            except asyncio.CancelledError:
                self.cancelled_receives += 1
                raise
            except BaseException:
                self.receive_errors += 1
                raise
            finally:
                if self.receive_calls == epoch:
                    self.in_receive = False
            try:
                self._returned(event, task, epoch)
            except Exception:
                self.observer_errors += 1
            return event

        try:
            result = await self.app(scope, observed_receive, send)
            self.request_returned = True
            return result
        finally:
            self.request_finished = True
            try:
                _atomic_json(self.observation_path, self.snapshot(2))
                self.final_report_written = True
            except Exception:
                self.observer_errors += 1
            finally:
                # Only the bounded final snapshot needs the witnessed task.
                # Neither completed receive result survives the request.
                self.last_payload_task = self.witness_task = None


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


async def _serve(listener, ready, stopped, witness, observation, prefix_bytes, declared_bytes, prefix_sha256):
    from messenger_platform_api.main import app

    observed = PartialReceiveObserver(app, witness, observation,
        prefix_bytes=prefix_bytes, declared_bytes=declared_bytes, prefix_sha256=prefix_sha256)

    class ReadyServer(uvicorn.Server):
        async def startup(self, sockets=None):
            await super().startup(sockets=sockets)
            if self.started and not self.should_exit:
                _marker(ready)

    config = uvicorn.Config(observed, workers=1, loop="asyncio", http="h11", lifespan="on",
        access_log=False, log_config=None, log_level="critical", use_colors=False,
        timeout_keep_alive=1, timeout_graceful_shutdown=3, limit_concurrency=8)
    server = ReadyServer(config)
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

    reader = threading.Thread(target=read_control, name="owned-media-partial-control", daemon=True)
    reader.start()
    try:
        # Preserve the qualified host's startup-only parent-EOF handoff. The
        # receive observer and shutdown path add no sleep, task or drain.
        await asyncio.sleep(0)
        if control["received"]:
            return 1
        await server.serve(sockets=[listener])
        if (not control["received"] or not control["valid"] or not server.started
                or not observed.witness_written or not observed.final_report_written or observed.observer_errors
                or getattr(server.lifespan, "startup_failed", True) is not False
                or getattr(server.lifespan, "shutdown_failed", True) is not False
                or getattr(server.lifespan, "error_occurred", True) is not False
                or getattr(app.state, "media_cleanup_healthy", False) is not True):
            return 1
        reader.join(timeout=0.2)
        if reader.is_alive():
            return 1
        _marker(stopped)
        return 0
    finally:
        listener.close()


def main():
    logging.disable(logging.CRITICAL)
    listener = None
    try:
        data = json.loads(_read_line(65536))
        expected = {"ready_path", "stopped_path", "witness_path", "observation_path",
            "prefix_bytes", "declared_bytes", "prefix_sha256", "socket_share" if os.name == "nt" else "socket_fd"}
        if type(data) is not dict or set(data) != expected:
            raise ValueError("owned_media_partial_control_invalid")
        if os.name == "nt":
            listener = socket.fromshare(base64.b64decode(data["socket_share"], validate=True))
        else:
            listener = socket.socket(fileno=data["socket_fd"])
        if listener.getsockname()[0] != "127.0.0.1":
            raise ValueError("owned_media_partial_listener_invalid")
        paths = tuple(Path(data[name]) for name in ("ready_path", "stopped_path", "witness_path", "observation_path"))
        if (any(not path.is_absolute() for path in paths)
                or len({path.parent for path in paths}) != 1 or len(set(paths)) != 4):
            raise ValueError("owned_media_partial_markers_invalid")
        return asyncio.run(_serve(listener, *paths,
            data["prefix_bytes"], data["declared_bytes"], data["prefix_sha256"]))
    except BaseException:
        print("owned_media_partial_child_failed", file=sys.stderr, flush=True)
        return 1
    finally:
        if listener is not None:
            listener.close()


if __name__ == "__main__":
    raise SystemExit(main())
