"""Real owned Windows structural child, synthetic claims; no PostgreSQL or AV."""
import asyncio
import json
import struct
import sys
from uuid import uuid4
import zlib

import pytest

from messenger_platform_jobs.media_inspection import MediaInspector
from messenger_platform_jobs.media_scan_inspection import inspect_claimed_blob
from test_media_scan_inspection import synthetic_envelope


def synthetic_png():
    def chunk(kind, data):
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))

    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", 1, 1, 8, 6, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(b"\0\xff\0\0\xff")) + chunk(b"IEND", b""))


@pytest.mark.parametrize("data,mime,outcome,code", [
    (b"synthetic UTF-8 \xd0\x90\r\n", "text/plain", "structural_ok", "structural_ok"),
    (b"synthetic \xe2\x80\xae bidi", "text/plain", "rejected", "txt_bidi_control"),
    (synthetic_png(), "image/png", "structural_ok", "structural_ok"),
    (synthetic_png()[:-1] + b"\0", "image/png", "rejected", "png_crc"),
])
async def test_actual_aead_to_retained_windows_child(data, mime, outcome, code, monkeypatch, tmp_path):
    assert sys.platform == "win32", "this profile requires the qualified Windows adapter"
    from messenger_platform_jobs._media_inspection_windows import WindowsProcess

    cleanup = []
    original_stop = WindowsProcess.stop

    def stop_owned(child, timeout=3):
        result = original_stop(child, timeout)
        cleanup.append((result.copy(), child.accounting()))
        return result

    monkeypatch.setattr(WindowsProcess, "stop", stop_owned)
    envelope, ring = synthetic_envelope(data, mime)
    observation = await inspect_claimed_blob(envelope, ring, MediaInspector(),
        observation_id=uuid4(), deadline=asyncio.get_running_loop().time() + 10)
    assert (observation.outcome, observation.code) == (outcome, code)
    assert observation.av_outcome == "not_run" and observation.av_code == "av_gate_closed"
    assert observation.claim is envelope.claim
    assert len(cleanup) == 1
    assert cleanup[0][0]["direct_handle_reaped"] is True
    assert cleanup[0][0]["active_processes"] == 0
    assert cleanup[0][1]["active_processes"] == 0
    # Windows venv may use a launcher and interpreter inside this same Job.
    assert 1 <= cleanup[0][1]["total_processes"] <= 8
    (tmp_path / "owned-cleanup.json").write_text(json.dumps({
        "mime": mime, "outcome": outcome, "code": code,
        "direct_handle_reaped": cleanup[0][0]["direct_handle_reaped"],
        **cleanup[0][1], "antivirus": "not_run",
    }, sort_keys=True) + "\n", encoding="utf-8")
