"""Strict structural policy. Native decoding is called only by the isolated child."""
from __future__ import annotations

import hashlib
import io
import struct
import unicodedata
import warnings
import zlib

MAX_BYTES = 2 * 1024 * 1024
MAX_DIMENSION = 4096
MAX_PIXELS = 4_000_000
MAX_CHUNKS = 4096
PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"
ALLOWED_CHUNKS = {b"IHDR", b"PLTE", b"tRNS", b"IDAT", b"IEND"}
BIDI_CONTROLS = frozenset({0x061C, 0x200E, 0x200F, *range(0x202A, 0x202F), *range(0x2066, 0x206A)})
DEPTHS = {0: {1, 2, 4, 8, 16}, 2: {8, 16}, 3: {1, 2, 4, 8}, 4: {8, 16}, 6: {8, 16}}
SAMPLES = {0: 1, 2: 3, 3: 1, 4: 2, 6: 4}


class Rejected(Exception):
    def __init__(self, code):
        self.code = code
        super().__init__(code)


def require(condition, code):
    if not condition:
        raise Rejected(code)


def scanline_sizes(width, height, depth, color, interlace):
    passes = [(0, 0, 1, 1)] if interlace == 0 else [
        (0, 0, 8, 8), (4, 0, 8, 8), (0, 4, 4, 8), (2, 0, 4, 4),
        (0, 2, 2, 4), (1, 0, 2, 2), (0, 1, 1, 2)]
    rows = []
    for left, top, xstep, ystep in passes:
        pass_width = max(0, (width - left + xstep - 1) // xstep)
        pass_height = max(0, (height - top + ystep - 1) // ystep)
        if pass_width and pass_height:
            rows.extend([(pass_width * depth * SAMPLES[color] + 7) // 8] * pass_height)
    return rows


def validate_deflate(chunks, rows):
    expected = sum(length + 1 for length in rows)
    require(expected <= MAX_PIXELS * 8 + MAX_DIMENSION * 2, "png_decoded_bound")
    decoder = zlib.decompressobj()
    total, row_index, remaining = 0, 0, 0
    try:
        for compressed in chunks:
            pending = compressed
            if pending and decoder.eof:
                raise Rejected("png_zlib_trailing")
            while pending:
                output = decoder.decompress(pending, 65536)
                pending = decoder.unconsumed_tail
                require(not decoder.unused_data, "png_zlib_trailing")
                total += len(output)
                require(total <= expected, "png_scanline_length")
                offset = 0
                while offset < len(output):
                    if remaining == 0:
                        require(row_index < len(rows), "png_scanline_length")
                        require(output[offset] <= 4, "png_filter")
                        remaining = rows[row_index]
                        row_index += 1
                        offset += 1
                    count = min(remaining, len(output) - offset)
                    remaining -= count
                    offset += count
        require(decoder.eof, "png_zlib_truncated")
        require(total == expected and row_index == len(rows) and remaining == 0, "png_scanline_length")
    except zlib.error:
        raise Rejected("png_zlib_invalid") from None


def png_structure(data):
    require(data.startswith(PNG_SIGNATURE), "png_signature")
    position, count, header, palette, transparency, seen_idat, ended_idat = 8, 0, None, None, False, False, False
    payloads = []
    while position < len(data):
        count += 1
        require(count <= MAX_CHUNKS, "png_chunk_count")
        require(len(data) - position >= 12, "png_chunk_truncated")
        length = struct.unpack_from(">I", data, position)[0]
        kind = data[position + 4:position + 8]
        require(length <= MAX_BYTES and length <= len(data) - position - 12, "png_chunk_truncated")
        require(all(65 <= value <= 90 or 97 <= value <= 122 for value in kind) and 65 <= kind[2] <= 90,
                "png_chunk_name")
        start = position + 8
        payload = data[start:start + length]
        crc = struct.unpack_from(">I", data, start + length)[0]
        require(zlib.crc32(payload, zlib.crc32(kind)) & 0xFFFFFFFF == crc, "png_crc")
        require(kind in ALLOWED_CHUNKS, "png_chunk_not_allowed")
        position = start + length + 4
        require(header is not None or (kind == b"IHDR" and count == 1), "png_ihdr_order")
        if kind == b"IHDR":
            require(header is None and length == 13, "png_ihdr")
            width, height, depth, color, compression, filtering, interlace = struct.unpack(">IIBBBBB", payload)
            require(0 < width <= MAX_DIMENSION and 0 < height <= MAX_DIMENSION and width * height <= MAX_PIXELS,
                    "png_dimensions")
            require(color in DEPTHS and depth in DEPTHS[color], "png_color_depth")
            require(compression == filtering == 0 and interlace in (0, 1), "png_methods")
            header = (width, height, depth, color, interlace)
        elif kind == b"PLTE":
            require(palette is None and not seen_idat and not transparency and header[3] not in (0, 4), "png_palette_order")
            require(0 < length <= 768 and length % 3 == 0, "png_palette_length")
            palette = length // 3
            require(header[3] != 3 or palette <= 2 ** header[2], "png_palette_length")
        elif kind == b"tRNS":
            require(not transparency and not seen_idat, "png_transparency_order")
            color, depth = header[3], header[2]
            if color == 3:
                require(palette is not None and 0 < length <= palette, "png_transparency")
            elif color in (0, 2):
                require(length == (2 if color == 0 else 6), "png_transparency")
                require(all(sample <= (1 << depth) - 1 for sample in struct.unpack(">" + "H" * (length // 2), payload)),
                        "png_transparency")
            else:
                raise Rejected("png_transparency")
            transparency = True
        elif kind == b"IDAT":
            require(not ended_idat, "png_idat_order")
            require(header[3] != 3 or palette is not None, "png_palette_missing")
            seen_idat = True
            payloads.append(payload)
        elif kind == b"IEND":
            require(length == 0 and seen_idat and sum(map(len, payloads)) > 0, "png_iend")
            require(position == len(data), "png_trailing_bytes")
            width, height, depth, color, interlace = header
            validate_deflate(payloads, scanline_sizes(width, height, depth, color, interlace))
            return {"width": width, "height": height, "depth": depth, "color": color, "interlace": interlace,
                    "chunks": count, "palette_entries": palette}
        if seen_idat and kind != b"IDAT":
            ended_idat = True
    raise Rejected("png_iend_missing")


def inspect_png(data):
    structure = png_structure(data)
    from PIL import Image, ImageFile, __version__
    require(__version__ == "12.3.0", "decoder_version")
    Image.MAX_IMAGE_PIXELS = MAX_PIXELS
    ImageFile.LOAD_TRUNCATED_IMAGES = False
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("error", Image.DecompressionBombWarning)
            with Image.open(io.BytesIO(data), formats=["PNG"]) as image:
                require(image.format == "PNG" and image.size == (structure["width"], structure["height"]), "png_decoder_mismatch")
                require(getattr(image, "n_frames", 1) == 1 and not getattr(image, "is_animated", False), "png_animated")
                image.verify()
            with Image.open(io.BytesIO(data), formats=["PNG"]) as image:
                image.load()
                require(image.size == (structure["width"], structure["height"]), "png_decoder_mismatch")
                if structure["color"] == 3:
                    require(image.mode == "P", "png_decoder_mismatch")
                    require(image.getextrema()[1] < structure["palette_entries"], "png_palette_index")
                mode = image.mode
    except Rejected:
        raise
    except Exception:
        raise Rejected("png_pillow_rejected") from None
    return {**structure, "mode": mode, "pillow_version": __version__, "pillow_verify": True,
            "pillow_reopen_load": True}


def inspect_txt(data):
    try:
        decoded = data.decode("utf-8", errors="strict")
    except UnicodeDecodeError:
        raise Rejected("txt_invalid_utf8") from None
    require("\ufeff" not in decoded, "txt_bom_not_allowed")
    require(not any(unicodedata.category(character) == "Cc" and character not in "\t\r\n"
                    for character in decoded), "txt_control")
    require(not any(ord(character) in BIDI_CONTROLS for character in decoded), "txt_bidi_control")
    return {"characters": len(decoded), "bom_policy": "reject_U+FEFF_anywhere", "normalization": "none"}


def inspect(data, media_type):
    require(0 < len(data) <= MAX_BYTES, "file_size")
    if media_type == "image/png":
        detail = inspect_png(data)
    elif media_type == "text/plain":
        detail = inspect_txt(data)
    else:
        raise Rejected("media_type_not_allowed")
    return {"outcome": "structural_ok", "code": "structural_ok", "policy": "m1-structural-v1", "media_type": media_type,
            "bytes": len(data), "sha256": hashlib.sha256(data).hexdigest(), "detail": detail,
            "antivirus": "not_run", "production_ready": False}
