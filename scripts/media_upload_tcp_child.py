"""Test-only direct Uvicorn child with one inherited owned loopback listener.

Settings come only from the parent's explicit environment whitelist. Stdin first
carries socket/marker metadata, then remains open as the parent's lifetime pipe.
Neither credentials nor HTTP headers are printed. This is not a production host.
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
    # Raw descriptor reads avoid leaving a buffered-stdin lock held by the
    # daemon reader if application startup fails before the parent closes it.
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


async def _serve(listener, ready, stopped):
    # Import only after logging is disabled and the sanitized child environment
    # is installed by Popen; main.app is the real application entry point.
    from messenger_platform_api.main import app

    class ReadyServer(uvicorn.Server):
        async def startup(self, sockets=None):
            await super().startup(sockets=sockets)
            if self.started and not self.should_exit:
                _marker(ready)

    config = uvicorn.Config(app, workers=1, loop="asyncio", http="h11", lifespan="on",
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
            # A default-executor readline could keep asyncio.run alive after a
            # startup failure. This sole daemon thread cannot hold child exit.
            command = _read_line(16)
            valid = command in (b"stop\n", b"")
        except Exception:
            valid = False
        try:
            loop.call_soon_threadsafe(request_stop, valid)
        except RuntimeError:
            # The event loop already closed after an abnormal startup/serve.
            pass

    reader = threading.Thread(target=read_control, name="owned-media-tcp-control", daemon=True)
    reader.start()
    try:
        # Let an already received parent EOF take effect before serving.
        await asyncio.sleep(0)
        if control["received"]:
            return 1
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
        # This marker is distinct from readiness and follows actual lifespan
        # shutdown/drain and serve return, with no lifespan startup/shutdown
        # failure; forced termination cannot create it.
        _marker(stopped)
        return 0
    finally:
        listener.close()


def main():
    logging.disable(logging.CRITICAL)
    listener = None
    try:
        data = json.loads(_read_line(65536))
        expected = {"ready_path", "stopped_path", "socket_share" if os.name == "nt" else "socket_fd"}
        if type(data) is not dict or set(data) != expected:
            raise ValueError("owned_media_tcp_control_invalid")
        if os.name == "nt":
            listener = socket.fromshare(base64.b64decode(data["socket_share"], validate=True))
        else:
            listener = socket.socket(fileno=data["socket_fd"])
        if listener.getsockname()[0] != "127.0.0.1":
            raise ValueError("owned_media_tcp_listener_invalid")
        ready, stopped = Path(data["ready_path"]), Path(data["stopped_path"])
        if not ready.is_absolute() or not stopped.is_absolute() or ready.parent != stopped.parent:
            raise ValueError("owned_media_tcp_markers_invalid")
        return asyncio.run(_serve(listener, ready, stopped))
    except BaseException:
        # Includes Uvicorn's startup SystemExit. No raw exception/SQL/URL output.
        print("owned_media_tcp_child_failed", file=sys.stderr, flush=True)
        return 1
    finally:
        if listener is not None:
            listener.close()


if __name__ == "__main__":
    raise SystemExit(main())
