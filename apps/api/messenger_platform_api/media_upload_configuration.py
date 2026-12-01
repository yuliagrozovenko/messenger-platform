"""Pure bounded media-key configuration parser; never reads environment or files."""
from __future__ import annotations

import base64
import json

from .media_blob_crypto import MediaKeyRing, _valid_key_id


MAX_CONFIGURATION_BYTES = 2048
_BASE64URL = frozenset("ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-_")


def _object(pairs):
    # Applies to every JSON object, including objects an exact root schema
    # would later reject. Escaped duplicate names decode before this hook.
    if len(pairs) > 8:
        raise ValueError("invalid_media_configuration_object")
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("invalid_media_configuration_object")
        result[key] = value
    return result


def _constant(_value):
    raise ValueError("invalid_media_configuration_number")


def parse_media_keyring(value: str) -> MediaKeyRing:
    """Parse exact purpose-specific key configuration without reflecting its value.

    JSON whitespace/order and ordinary escaping are allowed. Decoded key IDs and
    padded base64url strings must themselves be canonical. No implicit fallback,
    key generation, file loading or key logging is performed.
    """
    try:
        # A character check bounds the UTF8 allocation before the byte check.
        if type(value) is not str or not 1 <= len(value) <= MAX_CONFIGURATION_BYTES:
            raise ValueError("invalid_media_configuration_shape")
        if len(value.encode("utf-8")) > MAX_CONFIGURATION_BYTES:
            raise ValueError("invalid_media_configuration_shape")
        parsed = json.loads(value, object_pairs_hook=_object, parse_constant=_constant)
        if type(parsed) is not dict or set(parsed) != {"active_key_id", "keys"}:
            raise ValueError("invalid_media_configuration_shape")
        active, keys = parsed["active_key_id"], parsed["keys"]
        if not _valid_key_id(active) or type(keys) is not dict or not 1 <= len(keys) <= 8 or active not in keys:
            raise ValueError("invalid_media_configuration_shape")
        decoded = {}
        for key_id, encoded in keys.items():
            if (not _valid_key_id(key_id) or type(encoded) is not str or len(encoded) != 44
                    or not encoded.isascii() or encoded[-1] != "="
                    or any(char not in _BASE64URL for char in encoded[:-1])):
                raise ValueError("invalid_media_configuration_key")
            key = base64.b64decode(encoded, altchars=b"-_", validate=True)
            if len(key) != 32 or base64.urlsafe_b64encode(key).decode("ascii") != encoded:
                raise ValueError("invalid_media_configuration_key")
            decoded[key_id] = key
        return MediaKeyRing(active, decoded)
    except (ValueError, TypeError, RecursionError):
        raise ValueError("media_upload_configuration_invalid") from None
