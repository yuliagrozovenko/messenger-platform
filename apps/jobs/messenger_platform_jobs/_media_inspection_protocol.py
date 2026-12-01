"""Small, exact, digest-bound IPC records; no native imports or input logging."""
from __future__ import annotations

import hashlib
import json
import re
import struct

from .media_inspection import InspectionResult, MAX_BYTES, MEDIA_TYPES, POLICY

HEADER_LIMIT = 1024
OUTPUT_LIMIT = 4096
PROTOCOL = 1
FAILURE_CODES = frozenset("""file_size media_type_not_allowed inspection_internal decoder_unavailable
decoder_version png_decoded_bound png_zlib_trailing png_scanline_length png_filter png_zlib_truncated
png_zlib_invalid png_signature png_chunk_count png_chunk_truncated png_chunk_name png_crc
png_chunk_not_allowed png_ihdr_order png_ihdr png_dimensions png_color_depth png_methods
png_palette_order png_palette_length png_transparency_order png_transparency png_palette_missing
png_iend png_trailing_bytes png_iend_missing png_decoder_mismatch png_palette_index png_animated
png_pillow_rejected txt_invalid_utf8 txt_bom_not_allowed txt_control txt_bidi_control""".split())


class ProtocolError(ValueError):
    pass


def _pairs(entries):
    result = {}
    for name, value in entries:
        if name in result:
            raise ProtocolError("duplicate_key")
        result[name] = value
    return result


def _record(raw, limit):
    if not 0 < len(raw) <= limit:
        raise ProtocolError("record_bound")
    try:
        text = raw.decode("utf-8", errors="strict")
        lines = text.splitlines()
        if len(lines) != 1 or not lines[0].startswith("{") or not lines[0].endswith("}"):
            raise ProtocolError("one_record_required")
        value = json.loads(lines[0], object_pairs_hook=_pairs)
    except (ValueError, UnicodeError, RecursionError):
        raise ProtocolError("record_json") from None
    if type(value) is not dict:
        raise ProtocolError("record_schema")
    return value


def _integer(value, low, high):
    return type(value) is int and low <= value <= high


def request_header(data, media_type, digest):
    value = {"protocol": PROTOCOL, "policy": POLICY, "media_type": media_type,
             "bytes": len(data), "sha256": digest}
    raw = json.dumps(value, separators=(",", ":")).encode("ascii")
    if len(raw) > HEADER_LIMIT:
        raise ProtocolError("header_bound")
    return struct.pack(">I", len(raw)) + raw


def _read_exact(source, length):
    parts, remaining = [], length
    while remaining:
        part = source.read(remaining)
        if not part:
            raise ProtocolError("input_truncated")
        parts.append(part)
        remaining -= len(part)
    return b"".join(parts)


def read_request(source):
    length = struct.unpack(">I", _read_exact(source, 4))[0]
    if not 0 < length <= HEADER_LIMIT:
        raise ProtocolError("header_bound")
    value = _record(_read_exact(source, length), HEADER_LIMIT)
    if set(value) != {"protocol", "policy", "media_type", "bytes", "sha256"}:
        raise ProtocolError("input_schema")
    if type(value["protocol"]) is not int or value["protocol"] != PROTOCOL or value["policy"] != POLICY:
        raise ProtocolError("input_version")
    if type(value["media_type"]) is not str or value["media_type"] not in MEDIA_TYPES:
        raise ProtocolError("input_type")
    if not _integer(value["bytes"], 1, MAX_BYTES):
        raise ProtocolError("input_bound")
    if type(value["sha256"]) is not str or not re.fullmatch("[0-9a-f]{64}", value["sha256"]):
        raise ProtocolError("input_hash")
    data = _read_exact(source, value["bytes"])
    if source.read(1) or hashlib.sha256(data).hexdigest() != value["sha256"]:
        raise ProtocolError("input_binding")
    return data, value["media_type"], value["sha256"]


def encode_response(result):
    raw = json.dumps(result, ensure_ascii=True, separators=(",", ":")).encode("ascii") + b"\n"
    if len(raw) > OUTPUT_LIMIT:
        raise ProtocolError("output_bound")
    return raw


def decode_response(raw, media_type, byte_length, digest):
    value = _record(raw, OUTPUT_LIMIT)
    names = {"outcome", "code", "policy", "media_type", "bytes", "sha256", "detail", "antivirus", "production_ready"}
    if set(value) != names or value["policy"] != POLICY or value["media_type"] != media_type:
        raise ProtocolError("output_schema")
    if not _integer(value["bytes"], 1, MAX_BYTES) or value["bytes"] != byte_length:
        raise ProtocolError("output_length")
    if type(value["sha256"]) is not str or value["sha256"] != digest:
        raise ProtocolError("output_digest")
    if value["antivirus"] != "not_run" or value["production_ready"] is not False:
        raise ProtocolError("output_attestation")
    outcome, code, detail = value["outcome"], value["code"], value["detail"]
    if type(outcome) is not str or type(code) is not str or type(detail) is not dict:
        raise ProtocolError("output_types")
    if outcome in ("rejected", "unconfirmed"):
        if code not in FAILURE_CODES or detail:
            raise ProtocolError("output_failure")
    elif outcome == "structural_ok" and code == "structural_ok":
        _validate_detail(detail, media_type, byte_length)
    else:
        raise ProtocolError("output_outcome")
    return InspectionResult(outcome, code, media_type, byte_length, digest, tuple(sorted(detail.items())))


def _validate_detail(detail, media_type, byte_length):
    if media_type == "text/plain":
        if (set(detail) != {"characters", "bom_policy", "normalization"}
                or not _integer(detail["characters"], 1, byte_length)
                or detail["bom_policy"] != "reject_U+FEFF_anywhere" or detail["normalization"] != "none"):
            raise ProtocolError("output_text")
        return
    names = {"width", "height", "depth", "color", "interlace", "chunks", "palette_entries", "mode",
             "pillow_version", "pillow_verify", "pillow_reopen_load"}
    if set(detail) != names:
        raise ProtocolError("output_png")
    depths = {0: {1, 2, 4, 8, 16}, 2: {8, 16}, 3: {1, 2, 4, 8}, 4: {8, 16}, 6: {8, 16}}
    if (not _integer(detail["width"], 1, 4096) or not _integer(detail["height"], 1, 4096)
            or detail["width"] * detail["height"] > 4_000_000
            or not _integer(detail["color"], 0, 6) or detail["color"] not in depths
            or type(detail["depth"]) is not int or detail["depth"] not in depths[detail["color"]]
            or not _integer(detail["interlace"], 0, 1) or not _integer(detail["chunks"], 3, 4096)):
        raise ProtocolError("output_png_bounds")
    palette = detail["palette_entries"]
    if ((palette is not None and not _integer(palette, 1, 256))
            or (detail["color"] == 3 and not _integer(palette, 1, 2 ** detail["depth"]))):
        raise ProtocolError("output_palette")
    if (type(detail["mode"]) is not str or detail["mode"] not in {"1", "L", "LA", "P", "RGB", "RGBA", "I", "I;16"}
            or detail["pillow_version"] != "12.3.0" or detail["pillow_verify"] is not True
            or detail["pillow_reopen_load"] is not True):
        raise ProtocolError("output_decoder")
