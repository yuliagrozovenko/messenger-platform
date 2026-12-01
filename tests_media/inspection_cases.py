"""Synthetic PNG/TXT cases; accepted PNG is decoded only in the owned child."""
import struct
import zlib

from messenger_platform_jobs._media_inspection_policy import MAX_BYTES, PNG_SIGNATURE, scanline_sizes

def chunk(kind, payload=b""):
    return struct.pack(">I", len(payload)) + kind + payload + struct.pack(">I", zlib.crc32(kind + payload) & 0xFFFFFFFF)


def ihdr(width=2, height=2, depth=8, color=2, compression=0, filtering=0, interlace=0):
    return chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, depth, color, compression, filtering, interlace))


def compressed_rows(width=2, height=2, depth=8, color=2, interlace=0, filter_byte=0):
    return zlib.compress(b"".join(bytes([filter_byte]) + bytes(length)
                                for length in scanline_sizes(width, height, depth, color, interlace)))


def png(width=2, height=2, depth=8, color=2, interlace=0, before=b"", compressed=None):
    content = compressed_rows(width, height, depth, color, interlace) if compressed is None else compressed
    return PNG_SIGNATURE + ihdr(width, height, depth, color, interlace=interlace) + before + chunk(b"IDAT", content) + chunk(b"IEND")


def fixtures():
    samples = []
    def add(name, data, code=None, mime="image/png"):
        samples.append((name, data, mime, code))
    basic = png()
    header = PNG_SIGNATURE + ihdr()
    encoded = compressed_rows()
    end = chunk(b"IEND")
    add("png-rgb", basic)
    add("png-rgba", png(color=6))
    add("png-gray-alpha", png(color=4))
    add("png-gray-16", png(depth=16, color=0))
    add("png-gray-1", png(depth=1, color=0))
    add("png-palette", png(depth=1, color=3, before=chunk(b"PLTE", b"\0\0\0\xff\xff\xff")))
    add("png-palette-transparency", png(depth=1, color=3,
        before=chunk(b"PLTE", b"\0\0\0\xff\xff\xff") + chunk(b"tRNS", b"\0\xff")))
    add("png-gray-transparency", png(color=0, before=chunk(b"tRNS", b"\0\0")))
    add("png-adam7", png(width=9, height=7, interlace=1))
    add("png-dimension-boundary", png(width=4096, height=1, depth=1, color=0))
    add("png-pixel-boundary", png(width=2000, height=2000))
    add("png-split-idat", header + chunk(b"IDAT", encoded[:3]) + chunk(b"IDAT", encoded[3:]) + end)
    add("png-empty-idat", header + chunk(b"IDAT") + chunk(b"IDAT", encoded) + end)
    add("png-signature", b"X" + basic[1:], "png_signature")
    add("png-truncated", basic[:-3], "png_chunk_truncated")
    add("png-no-iend", basic[:-12], "png_iend_missing")
    add("png-trailing", basic + b"not-png", "png_trailing_bytes")
    add("png-concatenated", basic + basic, "png_trailing_bytes")
    bad_crc = bytearray(basic)
    bad_crc[29] ^= 1
    add("png-bad-crc", bytes(bad_crc), "png_crc")
    for name, values in [
        ("width-zero", {"width": 0}), ("width-over", {"width": 4097}),
        ("height-over", {"height": 4097}), ("pixels-over", {"width": 2001, "height": 2000})]:
        add("png-" + name, PNG_SIGNATURE + ihdr(**values) + chunk(b"IDAT", encoded) + end, "png_dimensions")
    add("png-bad-depth", PNG_SIGNATURE + ihdr(depth=4) + chunk(b"IDAT", encoded) + end, "png_color_depth")
    add("png-bad-color", PNG_SIGNATURE + ihdr(color=5) + chunk(b"IDAT", encoded) + end, "png_color_depth")
    for name, values in [("compression", {"compression": 1}), ("filter-method", {"filtering": 1}),
                         ("interlace", {"interlace": 2})]:
        add("png-bad-" + name, PNG_SIGNATURE + ihdr(**values) + chunk(b"IDAT", encoded) + end, "png_methods")
    add("png-duplicate-ihdr", header + ihdr() + chunk(b"IDAT", encoded) + end, "png_ihdr")
    add("png-idat-before-ihdr", PNG_SIGNATURE + chunk(b"IDAT", encoded) + end, "png_ihdr_order")
    add("png-empty-image", header + end, "png_iend")
    add("png-palette-missing", png(color=3), "png_palette_missing")
    add("png-palette-length", png(color=3, before=chunk(b"PLTE", b"bad!")), "png_palette_length")
    add("png-palette-depth-over", png(depth=1, color=3, before=chunk(b"PLTE", bytes(9))), "png_palette_length")
    add("png-palette-index-over", png(width=1, height=1, color=3, before=chunk(b"PLTE", bytes(3)),
        compressed=zlib.compress(b"\0\xff")), "png_palette_index")
    add("png-palette-after-idat", header + chunk(b"IDAT", encoded) + chunk(b"PLTE", bytes(3)) + end, "png_palette_order")
    add("png-gray-palette", png(color=0, before=chunk(b"PLTE", bytes(3))), "png_palette_order")
    add("png-rgba-trns", png(color=6, before=chunk(b"tRNS", b"\0")), "png_transparency")
    add("png-index-trns-before-palette", png(color=3, before=chunk(b"tRNS", b"\0")), "png_transparency")
    add("png-trns-after-idat", header + chunk(b"IDAT", encoded) + chunk(b"tRNS", bytes(6)) + end,
        "png_transparency_order")
    add("png-static-allowlist", png(before=chunk(b"tEXt", b"ignored-text")), "png_chunk_not_allowed")
    add("png-apng-actl", png(before=chunk(b"acTL", struct.pack(">II", 2, 0))), "png_chunk_not_allowed")
    add("png-apng-fdat", png(before=chunk(b"fdAT", bytes(4))), "png_chunk_not_allowed")
    add("png-unknown-critical", png(before=chunk(b"ABCD")), "png_chunk_not_allowed")
    add("png-reserved-bit", png(before=chunk(b"abca")), "png_chunk_name")
    add("png-iend-not-empty", header + chunk(b"IDAT", encoded) + chunk(b"IEND", b"!"), "png_iend")
    add("png-false-chunk-length", header + struct.pack(">I", MAX_BYTES) + b"IDAT" + end, "png_chunk_truncated")
    add("png-chunk-count", header + chunk(b"IDAT") * 4096 + chunk(b"IDAT", encoded) + end, "png_chunk_count")
    add("png-zlib-truncated", png(compressed=encoded[:-2]), "png_zlib_truncated")
    add("png-zlib-invalid", png(compressed=b"broken-deflate"), "png_zlib_invalid")
    add("png-zlib-second-member", png(compressed=encoded + zlib.compress(b"hidden")), "png_zlib_trailing")
    add("png-zlib-extra-output", png(compressed=zlib.compress(bytes(15))), "png_scanline_length")
    add("png-zlib-short-output", png(compressed=zlib.compress(bytes(13))), "png_scanline_length")
    add("png-row-filter", png(compressed=compressed_rows(filter_byte=5)), "png_filter")
    add("png-oversize", PNG_SIGNATURE + bytes(MAX_BYTES), "file_size")
    add("txt-utf8", "Русский / English 👩‍💻\n\tстрока\r\n".encode(), mime="text/plain")
    add("txt-boundary", b"a" * MAX_BYTES, mime="text/plain")
    add("txt-empty", b"", "file_size", "text/plain")
    add("txt-over", b"a" * (MAX_BYTES + 1), "file_size", "text/plain")
    add("txt-invalid-utf8", b"\xff", "txt_invalid_utf8", "text/plain")
    add("txt-overlong-utf8", b"\xc0\x80", "txt_invalid_utf8", "text/plain")
    add("txt-surrogate-utf8", b"\xed\xa0\x80", "txt_invalid_utf8", "text/plain")
    add("txt-leading-bom", b"\xef\xbb\xbfplain", "txt_bom_not_allowed", "text/plain")
    add("txt-inner-bom", "plain\ufefftext".encode(), "txt_bom_not_allowed", "text/plain")
    add("txt-nul", b"plain\0text", "txt_control", "text/plain")
    add("txt-escape", b"plain\x1btext", "txt_control", "text/plain")
    add("txt-del", b"plain\x7ftext", "txt_control", "text/plain")
    add("txt-c1", "plain\u0085text".encode(), "txt_control", "text/plain")
    add("txt-bidi", "plain\u202etext".encode(), "txt_bidi_control", "text/plain")
    for name, point in [("arabic-mark", 0x061C), ("left-mark", 0x200E), ("right-mark", 0x200F)]:
        add("txt-bidi-" + name, ("plain" + chr(point) + "text").encode(), "txt_bidi_control", "text/plain")
    add("txt-declared-png", b"plain text", "png_signature", "image/png")
    add("png-declared-text", basic, "txt_invalid_utf8", "text/plain")
    add("unsupported-type", b"plain text", "media_type_not_allowed", "text/html")
    return samples

