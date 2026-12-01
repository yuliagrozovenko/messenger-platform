"""Actual no-site interpreter import gate; independent of the optional extra."""
import json
from pathlib import Path
import subprocess
import sys

from messenger_platform_jobs import _media_inspection_process as process
from messenger_platform_jobs.media_inspection import MediaInspector


def test_jobs_media_imports_do_not_load_native_decoder():
    jobs = str(Path(__file__).resolve().parents[1] / "apps/jobs")
    source = ("import sys,json;sys.path.insert(0," + repr(jobs) + ");"
        "import messenger_platform_jobs.media_inspection;"
        "import messenger_platform_jobs._media_inspection_protocol;"
        "import messenger_platform_jobs._media_inspection_policy;"
        "import messenger_platform_jobs._media_inspection_process;"
        "import messenger_platform_jobs._media_inspection_child;"
        "print(json.dumps({'native_imported':any(k=='PIL' or k.startswith('PIL.') for k in sys.modules)}))")
    executable = str(Path(getattr(sys, "_base_executable", sys.executable)).resolve())
    result = subprocess.run([executable, "-I", "-S", "-c", source], capture_output=True, timeout=5, check=True)
    assert result.stderr == b""
    assert json.loads(result.stdout) == {"native_imported": False}


async def test_missing_decoder_has_no_inprocess_fallback(monkeypatch):
    jobs = str(Path(__file__).resolve().parents[1] / "apps/jobs")
    executable = str(Path(getattr(sys, "_base_executable", sys.executable)).resolve())
    source = ("import sys,runpy;sys.path.insert(0," + repr(jobs)
              + ");runpy.run_module('messenger_platform_jobs._media_inspection_child',run_name='__main__')")
    monkeypatch.setattr(process, "_command", lambda: [executable, "-I", "-S", "-c", source])
    # Structurally valid 1x1 grayscale PNG; missing Pillow is reached after pure checks.
    import struct
    import zlib

    def chunk(kind, data):
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data) & 0xFFFFFFFF)

    data = (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", 1, 1, 8, 0, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(b"\0\0")) + chunk(b"IEND", b""))
    result = await MediaInspector().inspect(data, "image/png")
    assert result.outcome == "unconfirmed"
    assert result.code == ("decoder_unavailable" if sys.platform == "win32" else "inspection_platform_unverified")
