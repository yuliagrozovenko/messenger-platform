"""One direct interpreter and one inherited loopback socket; no process manager.

The harness supplies socket metadata over stdin, never credentials or HTTP keys.
The readiness marker is written only after Uvicorn's application startup finishes.
"""
import asyncio
import base64
import json
import logging
import os
from pathlib import Path
import socket
import sys

import uvicorn


def main():
    # Unexpected startup exceptions must not serialize SQL/URLs or environment.
    logging.disable(logging.CRITICAL)
    listener = None
    try:
        data = json.loads(sys.stdin.buffer.readline(65536))
        if os.name == "nt":
            listener = socket.fromshare(base64.b64decode(data["socket_share"], validate=True))
        else:
            listener = socket.socket(fileno=data["socket_fd"])
        if listener.getsockname()[0] != "127.0.0.1":
            raise ValueError("literal_loopback_listener_required")
        marker = Path(data["ready_path"])

        class ReadyServer(uvicorn.Server):
            async def startup(self, sockets=None):
                await super().startup(sockets=sockets)
                if self.started:
                    marker.write_text(str(os.getpid()), encoding="ascii")

        config = uvicorn.Config(data.get("app", "messenger_platform_api.main:app"), workers=1,
            loop="asyncio", access_log=False, log_config=None, log_level="critical", use_colors=False)
        ReadyServer(config).run(sockets=[listener])
        return 0
    except (Exception, asyncio.CancelledError):
        print("owned_api_child_failed", file=sys.stderr, flush=True)
        return 1
    finally:
        if listener is not None:
            listener.close()


if __name__ == "__main__":
    raise SystemExit(main())
