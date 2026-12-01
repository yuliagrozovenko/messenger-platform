"""Private one-worker Windows API child, started by an exact-Popen supervisor.

The first bounded stdin line arrives only after durable owner registration.
Reading that line is blocking: the owning parent must enforce its startup
deadline and finish the exact child's lifetime on failure. No marker or pipe
message is native death evidence. This child neither registers nor reaps SQL.
"""
from __future__ import annotations

import asyncio
from dataclasses import replace
import logging
import os
import socket
import sys
import threading

from messenger_common.media_process_bootstrap import MAX_BOOTSTRAP_FRAME_BYTES, parse_bootstrap_frame


_OWNER_ENVIRONMENT = frozenset({"MEDIA_RECOVERY_DOMAIN_ID", "MEDIA_PROCESS_OWNER_ID", "MEDIA_PROCESS_OWNER_SECRET"})
_FAILED = b"media_process_api_child_failed\n"


def _read_line(limit):
    # Raw reads avoid a buffered-stdin lock held by a daemon control reader at
    # interpreter shutdown. This bounds bytes, not blocking read duration.
    output = bytearray()
    while len(output) < limit:
        part = os.read(sys.stdin.fileno(), 1)
        if not part:
            break
        output.extend(part)
        if part == b"\n":
            break
    return bytes(output)


def _check_environment():
    if (os.name != "nt" or os.environ.get("MEDIA_UPLOADS_ENABLED") != "1"
            or os.environ.get("APP_ENV") not in {"development", "test"}
            or any(name.upper() in _OWNER_ENVIRONMENT for name in os.environ)):
        raise ValueError("media_process_api_child_environment_invalid")


def _listener(shared):
    listener = socket.fromshare(shared)
    try:
        address = listener.getsockname()
        if (listener.family != socket.AF_INET or listener.type != socket.SOCK_STREAM
                or type(address) is not tuple or len(address) != 2 or address[0] != "127.0.0.1"
                or type(address[1]) is not int or not 0 < address[1] <= 65535
                or listener.getsockopt(socket.SOL_SOCKET, socket.SO_ACCEPTCONN) != 0):
            raise ValueError("media_process_api_child_listener_invalid")
        try:
            listener.getpeername()
        except OSError:
            pass
        else:
            raise ValueError("media_process_api_child_listener_invalid")
        listener.set_inheritable(False)
        return listener
    except BaseException:
        listener.close()
        raise


def _write_status(descriptor, frame):
    if frame not in (b"READY\n", b"STOPPED\n"):
        raise ValueError("media_process_api_child_status_invalid")
    offset = 0
    while offset < len(frame):
        written = os.write(descriptor, frame[offset:])
        if written <= 0:
            raise OSError("media_process_api_child_status_failed")
        offset += written


async def _startup_lifespan_or_abort(server, control, startup):
    await startup()
    # Uvicorn checks lifespan.should_exit before create_server, but does not
    # check its own should_exit there. Cover a parent stop delivered during
    # the full original startup await, including startup.complete scheduling.
    if control['received'] or server.should_exit:
        if not server.lifespan.should_exit:
            await server.lifespan.shutdown()
        raise RuntimeError('media_process_api_child_startup_aborted')


async def _serve(listener, bootstrap, status_descriptor):
    # No main import or app construction precedes the complete private frame.
    # Root's lazy main.app keeps this explicit factory path free of a second
    # default application. Settings never read an incarnation secret from env.
    from messenger_platform_api.config import Settings
    settings = replace(Settings.from_env(), media_recovery_domain_id=bootstrap.domain_uuid,
        media_process_owner_id=bootstrap.owner_uuid, media_process_owner_secret=bootstrap.owner_secret)
    from messenger_platform_api.main import create_app
    import uvicorn

    app = create_app(settings)
    control = {"received": False, "valid": False}

    class ReadyServer(uvicorn.Server):
        async def startup(self, sockets=None):
            original_startup = self.lifespan.startup

            async def guarded_startup():
                await _startup_lifespan_or_abort(self, control, original_startup)

            self.lifespan.startup = guarded_startup
            try:
                await super().startup(sockets=sockets)
            finally:
                self.lifespan.startup = original_startup
            if self.started and not self.should_exit and not control["received"]:
                _write_status(status_descriptor, b"READY\n")

    config = uvicorn.Config(app, workers=1, loop="asyncio", http="h11", lifespan="on", reload=False,
        access_log=False, log_config=None, log_level="critical", use_colors=False,
        timeout_keep_alive=1, timeout_graceful_shutdown=3, limit_concurrency=8)
    server = ReadyServer(config)
    loop = asyncio.get_running_loop()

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

    reader = threading.Thread(target=read_control, name="owned-media-process-control", daemon=True)
    reader.start()
    # Apply an already queued parent EOF/stop before starting lifespan work.
    await asyncio.sleep(0)
    if control["received"]:
        return 1
    # Uvicorn awaits the real lifespan startup before loop.create_server(sock).
    # The socket remains non-listening until the strict0030 guard/owner check.
    await server.serve(sockets=[listener])
    if (not control["received"] or not control["valid"] or not server.started
            or getattr(server.lifespan, "startup_failed", True) is not False
            or getattr(server.lifespan, "shutdown_failed", True) is not False
            or getattr(server.lifespan, "error_occurred", True) is not False
            or getattr(app.state, "media_cleanup_healthy", False) is not True):
        return 1
    reader.join(timeout=0.2)
    if reader.is_alive():
        return 1
    _write_status(status_descriptor, b"STOPPED\n")
    return 0


def main():
    logging.disable(logging.CRITICAL)
    listener = None
    status_descriptor = error_descriptor = sink_descriptor = None
    try:
        # Keep protocol/error pipe duplicates private. All ordinary stdout and
        # stderr, including dependency prints, go to the null sink instead.
        status_descriptor = os.dup(sys.stdout.fileno())
        error_descriptor = os.dup(sys.stderr.fileno())
        sink_descriptor = os.open(os.devnull, os.O_WRONLY)
        os.dup2(sink_descriptor, sys.stdout.fileno(), inheritable=False)
        os.dup2(sink_descriptor, sys.stderr.fileno(), inheritable=False)
        os.close(sink_descriptor)
        sink_descriptor = None
        bootstrap = parse_bootstrap_frame(_read_line(MAX_BOOTSTRAP_FRAME_BYTES))
        _check_environment()
        listener = _listener(bootstrap.socket_share)
        return asyncio.run(_serve(listener, bootstrap, status_descriptor))
    except BaseException:
        # Includes Uvicorn startup SystemExit. Never print raw exceptions,
        # native errors, URLs, SQL parameters, frame data or capability values.
        try:
            os.write(error_descriptor if error_descriptor is not None else 2, _FAILED)
        except BaseException:
            pass
        return 1
    finally:
        cleanup_failed = False
        if listener is not None:
            try:
                listener.close()
            except BaseException:
                cleanup_failed = True
                try:
                    os.write(error_descriptor if error_descriptor is not None else 2, _FAILED)
                except BaseException:
                    pass
        for descriptor in (sink_descriptor, status_descriptor, error_descriptor):
            if descriptor is not None:
                try:
                    os.close(descriptor)
                except BaseException:
                    cleanup_failed = True
        if cleanup_failed:
            return 1


if __name__ == "__main__":
    raise SystemExit(main())
