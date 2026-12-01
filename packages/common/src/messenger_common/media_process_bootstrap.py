"""Pure private bootstrap framing; no environment, I/O or process authority.

The returned value contains a secret and must remain inside the owned parent/
child startup path. Its fixed representation is not a logging permission.
"""
from __future__ import annotations

import base64
import json
from uuid import UUID


MAX_BOOTSTRAP_FRAME_BYTES = 4096
_INVALID = "media_process_bootstrap_invalid"
_KEYS = frozenset({"version", "domain_uuid", "owner_uuid", "owner_secret", "socket_share"})
_HEX = frozenset("0123456789abcdef")


class MediaProcessBootstrap:
    """Immutable private startup data with no automatic secret representation."""

    __slots__ = ("domain_uuid", "owner_uuid", "owner_secret", "socket_share")

    def __init__(self):
        raise ValueError(_INVALID)

    def __repr__(self):
        return "MediaProcessBootstrap()"

    def __str__(self):
        return "MediaProcessBootstrap()"

    def __setattr__(self, name, value):
        raise AttributeError("media_process_bootstrap_immutable")

    def __delattr__(self, name):
        raise AttributeError("media_process_bootstrap_immutable")

    def __getstate__(self):
        raise TypeError("media_process_bootstrap_serialization_forbidden")

    def __reduce_ex__(self, protocol):
        raise TypeError("media_process_bootstrap_serialization_forbidden")


def _unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(_INVALID)
        result[key] = value
    return result


def _canonical_uuid(value):
    if type(value) is not str or len(value) != 36:
        raise ValueError(_INVALID)
    parsed = UUID(value)
    if str(parsed) != value or parsed.int == 0:
        raise ValueError(_INVALID)


def parse_bootstrap_frame(frame):
    """Accept one bounded ASCII JSON line; errors never include supplied data.

    Only the trailing LF is framing. There is no socket construction, native
    inspection, registration, startup deadline or capability verification here.
    """
    try:
        if (type(frame) is not bytes or not 1 < len(frame) <= MAX_BOOTSTRAP_FRAME_BYTES
                or not frame.endswith(b"\n") or frame.count(b"\n") != 1 or b"\r" in frame):
            raise ValueError(_INVALID)
        data = json.loads(frame[:-1].decode("ascii"), object_pairs_hook=_unique_object)
        if type(data) is not dict or set(data) != _KEYS or type(data["version"]) is not int or data["version"] != 1:
            raise ValueError(_INVALID)
        _canonical_uuid(data["domain_uuid"])
        _canonical_uuid(data["owner_uuid"])
        secret = data["owner_secret"]
        if type(secret) is not str or len(secret) != 64 or any(value not in _HEX for value in secret):
            raise ValueError(_INVALID)
        encoded = data["socket_share"]
        if type(encoded) is not str or not 0 < len(encoded) <= 2048:
            raise ValueError(_INVALID)
        shared = base64.b64decode(encoded.encode("ascii"), validate=True)
        if not 0 < len(shared) <= 1024 or base64.b64encode(shared).decode("ascii") != encoded:
            raise ValueError(_INVALID)
        result = object.__new__(MediaProcessBootstrap)
        for name in ("domain_uuid", "owner_uuid", "owner_secret"):
            object.__setattr__(result, name, data[name])
        object.__setattr__(result, "socket_share", shared)
        return result
    except Exception:
        raise ValueError(_INVALID) from None
