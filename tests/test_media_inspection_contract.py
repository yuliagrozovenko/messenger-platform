"""Base profile contracts: pure bounded IPC and cancellation/admission semantics."""
import asyncio
import hashlib
import io
import json
import struct
import threading
import time
from types import SimpleNamespace

import pytest

from messenger_platform_jobs import media_inspection as public
from messenger_platform_jobs import _media_inspection_process as process
from messenger_platform_jobs._media_inspection_protocol import (
    HEADER_LIMIT, OUTPUT_LIMIT, ProtocolError, decode_response, encode_response, read_request, request_header,
)

DATA = "Русский text\n".encode()
DIGEST = hashlib.sha256(DATA).hexdigest()


def response(**changes):
    result = {"outcome": "structural_ok", "code": "structural_ok", "policy": public.POLICY,
              "media_type": "text/plain", "bytes": len(DATA), "sha256": DIGEST,
              "detail": {"characters": len(DATA.decode()), "bom_policy": "reject_U+FEFF_anywhere", "normalization": "none"},
              "antivirus": "not_run", "production_ready": False}
    result.update(changes)
    return result


def test_exact_original_bytes_roundtrip():
    stream = io.BytesIO(request_header(DATA, "text/plain", DIGEST) + DATA)
    assert read_request(stream) == (DATA, "text/plain", DIGEST)
    result = decode_response(encode_response(response()), "text/plain", len(DATA), DIGEST)
    assert result.outcome == "structural_ok"
    assert result.sha256 == DIGEST and result.byte_length == len(DATA)
    assert result.antivirus == "not_run" and result.production_ready is False


@pytest.mark.parametrize("raw", [
    b"", b"\0\0", struct.pack(">I", HEADER_LIMIT + 1),
    request_header(DATA, "text/plain", DIGEST) + DATA[:-1],
    request_header(DATA, "text/plain", DIGEST) + DATA + b"extra",
    request_header(DATA, "text/plain", "0" * 64) + DATA,
    request_header(DATA, "text/plain", DIGEST) + DATA + request_header(DATA, "text/plain", DIGEST) + DATA,
], ids=["empty", "short-prefix", "long-header", "short-body", "extra-body", "wrong-digest", "second-frame"])
def test_input_framing_fails_closed(raw):
    with pytest.raises(ProtocolError):
        read_request(io.BytesIO(raw))


@pytest.mark.parametrize("field,value", [("bytes", True), ("bytes", public.MAX_BYTES + 1),
    ("protocol", True), ("protocol", 2), ("policy", "wrong"), ("media_type", "image/svg+xml"), ("sha256", [])])
def test_input_header_schema(field, value):
    header = json.loads(request_header(DATA, "text/plain", DIGEST)[4:])
    header[field] = value
    raw = json.dumps(header).encode()
    with pytest.raises(ProtocolError):
        read_request(io.BytesIO(struct.pack(">I", len(raw)) + raw + DATA))


@pytest.mark.parametrize("raw", [
    b"x" * (OUTPUT_LIMIT + 1), b"garbage\n" + encode_response(response()),
    encode_response(response()) * 2, b'{"x":' * 600 + b'0' + b'}' * 600,
    b'{"x":"\xff"}', encode_response(response()).replace(b'"outcome":', b'"outcome":"x","outcome":', 1),
], ids=["oversized", "prefixed", "two-records", "deep-nesting", "invalid-utf8", "duplicate-keys"])
def test_output_record_fails_closed(raw):
    with pytest.raises(ProtocolError):
        decode_response(raw, "text/plain", len(DATA), DIGEST)


@pytest.mark.parametrize("changes", [
    {"policy": "unknown"}, {"production_ready": True}, {"antivirus": "clean"}, {"sha256": "0" * 64},
    {"bytes": True}, {"bytes": len(DATA) + 1}, {"extra": 1}, {"outcome": []}, {"detail": []},
    {"detail": {"characters": True, "bom_policy": "reject_U+FEFF_anywhere", "normalization": "none"}},
    {"outcome": "rejected", "code": "native exception input text", "detail": {}},
])
def test_output_schema_and_binding(changes):
    with pytest.raises(ProtocolError):
        decode_response(encode_response(response(**changes)), "text/plain", len(DATA), DIGEST)


@pytest.mark.parametrize("point", [0x061C, 0x200E, 0x200F, *range(0x202A, 0x202F), *range(0x2066, 0x206A)])
def test_complete_bidi_control_policy(point):
    from messenger_platform_jobs._media_inspection_policy import Rejected, inspect_txt
    with pytest.raises(Rejected, match="txt_bidi_control"):
        inspect_txt(("abc" + chr(point)).encode())


@pytest.fixture
def isolated_admission(monkeypatch):
    monkeypatch.setattr(public, "_GLOBAL_ADMISSION", threading.BoundedSemaphore(2))
    monkeypatch.setattr(public, "_GLOBAL_POISON", threading.Event())


@pytest.mark.parametrize("value", [True, False, "1", None, float("nan"), float("inf"), -1, 0, 5.01, 10**1000],
                         ids=["true", "false", "string", "none", "nan", "infinity", "negative", "zero", "too-long", "huge-int"])
def test_deadline_requires_exact_finite_number(value):
    with pytest.raises(ValueError, match="inspection_deadline"):
        public.MediaInspector(timeout_seconds=value)


async def entered(event):
    deadline = time.monotonic() + 3
    while time.monotonic() < deadline:
        if event.is_set():
            return
        await asyncio.sleep(public._poll_interval())
    pytest.fail("controller did not enter")


@pytest.mark.parametrize("resolution,expected", [(0.015625, 0.03125), (0.001, 0.02)],
                         ids=["windows-resolution", "fine-resolution"])
def test_poll_interval_stays_above_timer_resolution(monkeypatch, resolution, expected):
    monkeypatch.setattr(public.time, "get_clock_info", lambda _: SimpleNamespace(resolution=resolution))
    assert public._poll_interval() == expected
    assert public._poll_interval() > resolution


async def test_retained_controller_wait_does_not_spin(monkeypatch, isolated_admission):
    turns = []
    original_sleep = asyncio.sleep

    async def sleep(delay):
        turns.append(delay)
        await original_sleep(delay)

    def owned(data, media_type, digest, timeout, cancelled):
        time.sleep(0.15)
        return public.InspectionResult("unconfirmed", "inspection_internal", media_type, len(data), digest)

    monkeypatch.setattr(process, "inspect_owned", owned)
    monkeypatch.setattr(public.asyncio, "sleep", sleep)
    result = await public.MediaInspector().inspect(DATA, "text/plain")
    assert result.outcome == "unconfirmed"
    assert 1 <= len(turns) <= 32
    assert all(delay >= public._poll_interval() for delay in turns)


async def test_global_admission_across_instances_and_cancel_cleanup(monkeypatch, isolated_admission):
    started = [threading.Event(), threading.Event()]
    release = threading.Event()
    calls = []
    lock = threading.Lock()

    def owned(data, media_type, digest, timeout, cancelled):
        with lock:
            index = len(calls)
            calls.append(index)
        started[index].set()
        while not release.is_set():
            time.sleep(0.005)
        return public.InspectionResult("unconfirmed", "inspection_cancelled", media_type, len(data), digest)

    monkeypatch.setattr(process, "inspect_owned", owned)
    tasks = [asyncio.create_task(public.MediaInspector().inspect(DATA, "text/plain")) for _ in range(2)]
    try:
        await entered(started[0])
        await entered(started[1])
        with pytest.raises(public.InspectionBusy):
            await public.MediaInspector().inspect(DATA, "text/plain")
        tasks[0].cancel()
        await asyncio.sleep(0.03)
        assert not tasks[0].done()
        with pytest.raises(public.InspectionBusy):
            await public.MediaInspector().inspect(DATA, "text/plain")
    finally:
        release.set()
        await asyncio.gather(*tasks, return_exceptions=True)
    assert tasks[0].cancelled() and len(calls) == 2


async def test_cancel_cleanup_failure_poison_is_global(monkeypatch, isolated_admission):
    started = threading.Event()
    calls = []

    def owned(data, media_type, digest, timeout, cancelled):
        calls.append(1)
        started.set()
        deadline = time.monotonic() + 5
        while not cancelled.is_set() and time.monotonic() < deadline:
            time.sleep(0.005)
        raise public.InspectionContainmentError("inspection_cleanup_unconfirmed")

    monkeypatch.setattr(process, "inspect_owned", owned)
    inspector = public.MediaInspector()
    task = asyncio.create_task(inspector.inspect(DATA, "text/plain"))
    await entered(started)
    task.cancel()
    with pytest.raises(public.InspectionContainmentError):
        await task
    for next_inspector in (inspector, public.MediaInspector()):
        with pytest.raises(public.InspectionContainmentError):
            await next_inspector.inspect(DATA, "text/plain")
    assert len(calls) == 1


async def test_invalid_input_does_not_spawn_or_hold_admission(monkeypatch, isolated_admission):
    def unexpected(*args):
        pytest.fail("invalid input spawned controller")
    monkeypatch.setattr(process, "inspect_owned", unexpected)
    inspector = public.MediaInspector()
    for data, media_type in [(b"", "text/plain"), (b"x" * (public.MAX_BYTES + 1), "text/plain"),
                             (bytearray(b"x"), "text/plain"), (b"x", "image/svg+xml")]:
        with pytest.raises(ValueError):
            await inspector.inspect(data, media_type)


def test_linux_is_explicitly_unverified(monkeypatch):
    monkeypatch.setattr(process.sys, "platform", "linux")
    with pytest.raises(RuntimeError, match="inspection_platform_unverified"):
        process._adapter()


def test_environment_is_allowlisted(monkeypatch, tmp_path):
    monkeypatch.setenv("DATABASE_URL", "must-not-inherit")
    monkeypatch.setenv("MEDIA_ENCRYPTION_KEY", "must-not-inherit")
    monkeypatch.setenv("PYTHONPATH", "must-not-inherit")
    environment = process._environment(tmp_path)
    assert set(environment) <= {"SystemRoot", "WINDIR", "TEMP", "TMP", "TMPDIR", "PYTHONDONTWRITEBYTECODE", "PYTHONIOENCODING"}
    assert "must-not-inherit" not in environment.values()
