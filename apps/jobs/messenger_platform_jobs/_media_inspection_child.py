"""Fixed child entry. Never run inside the API or ordinary jobs process."""
from __future__ import annotations

import sys


def main():
    # On Linux the public selector remains disabled. This limit setup is for
    # direct future adapter validation, before input parsing/native imports.
    if sys.platform == "linux":
        from ._media_inspection_linux import child_limits
        child_limits()
    from ._media_inspection_protocol import ProtocolError, encode_response, read_request
    from .media_inspection import POLICY

    try:
        data, media_type, digest = read_request(sys.stdin.buffer)
    except ProtocolError:
        return 2
    result = {"outcome": "unconfirmed", "code": "inspection_internal", "policy": POLICY,
              "media_type": media_type, "bytes": len(data), "sha256": digest, "detail": {},
              "antivirus": "not_run", "production_ready": False}
    try:
        from ._media_inspection_policy import Rejected, inspect
        result = inspect(data, media_type)
    except ImportError:
        result["code"] = "decoder_unavailable"
    except Rejected as error:
        result.update(outcome="unconfirmed" if error.code == "decoder_version" else "rejected", code=error.code)
    except Exception:
        pass
    finally:
        data = b""
    sys.stdout.buffer.write(encode_response(result))
    sys.stdout.buffer.flush()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
