"""Synthetic loopback protocol peers only: no native AV, signature DB or readiness proof."""
import asyncio
import hashlib
import socket
import struct
import time
from contextlib import asynccontextmanager
from dataclasses import FrozenInstanceError, asdict
from datetime import datetime, timedelta, timezone

import pytest

from messenger_platform_jobs.media_antivirus import (
    MAX_CHUNK_BYTES,
    MAX_PAYLOAD_BYTES,
    MAX_REPLY_BYTES,
    ClamAVDatabaseSnapshot,
    ClamAVEndpoint,
    ClamAVInstreamClient,
    ClamAVTimeouts,
)


@asynccontextmanager
async def fake_clamd(handler):
    tasks, errors = set(), []

    async def accepted(reader, writer):
        task = asyncio.current_task()
        tasks.add(task)
        try:
            await handler(reader, writer)
        except (ConnectionError, asyncio.IncompleteReadError):
            pass  # Expected when an invalid/timeout peer is closed by the client.
        except Exception as error:
            errors.append(error)
        finally:
            writer.close()
            try:
                await asyncio.wait_for(writer.wait_closed(), 0.5)
            except (ConnectionError, TimeoutError):
                pass
            tasks.discard(task)

    server = await asyncio.start_server(accepted, "127.0.0.1", 0, limit=4096)
    endpoint = ClamAVEndpoint("127.0.0.1", server.sockets[0].getsockname()[1])
    try:
        yield endpoint
    finally:
        server.close()
        await server.wait_closed()
        pending = list(tasks)
        for task in pending:
            task.cancel()
        if pending:
            _, unfinished = await asyncio.wait(pending, timeout=1)
            assert not unfinished, "synthetic_peer_cleanup_failed"
        assert not errors, errors


async def receive_request(reader):
    assert await reader.readexactly(10) == b"zINSTREAM\0"
    received, chunks = bytearray(), []
    while True:
        length = struct.unpack("!I", await reader.readexactly(4))[0]
        if length == 0:
            return bytes(received), chunks
        assert 1 <= length <= MAX_CHUNK_BYTES
        chunks.append(length)
        received.extend(await reader.readexactly(length))
        assert len(received) <= MAX_PAYLOAD_BYTES


def short_timeouts(*, connect=0.2, write=0.2, read=0.2, overall=0.5):
    return ClamAVTimeouts(connect=connect, write=write, read=read, overall=overall)


@pytest.mark.parametrize("length", [1, MAX_CHUNK_BYTES - 1, MAX_CHUNK_BYTES,
                                   MAX_CHUNK_BYTES + 1, MAX_PAYLOAD_BYTES],
                         ids=["one-byte", "below-chunk", "one-chunk", "two-chunks", "max-payload"])
async def test_exact_bounded_bytes_framing_digest_and_normal_eof(length):
    data = (b"synthetic\0\xffsample" * ((length // 17) + 1))[:length]
    captured = {}

    async def handler(reader, writer):
        captured["data"], captured["chunks"] = await receive_request(reader)
        writer.write(b"stream: OK\0")
        await writer.drain()

    async with fake_clamd(handler) as endpoint:
        result = await ClamAVInstreamClient(endpoint).scan(data)
    assert captured["data"] == data
    assert sum(captured["chunks"]) == len(data)
    assert max(captured["chunks"]) <= MAX_CHUNK_BYTES
    assert result.outcome == "clean_observation" and result.code == "av_clean_observed"
    assert result.sha256 == hashlib.sha256(data).hexdigest() and result.byte_length == len(data)
    assert set(asdict(result)) == {"outcome", "sha256", "byte_length", "code"}
    with pytest.raises(FrozenInstanceError):
        result.code = "av_infected"


async def test_configured_smaller_chunks_remain_exact_and_no_dns_is_consulted(monkeypatch):
    captured = {}

    async def handler(reader, writer):
        captured["data"], captured["chunks"] = await receive_request(reader)
        writer.write(b"stream: OK\0")
        await writer.drain()

    async def no_dns(*args, **kwargs):
        raise AssertionError("literal_loopback_must_not_use_dns")

    async with fake_clamd(handler) as endpoint:
        monkeypatch.setattr(asyncio.get_running_loop(), "getaddrinfo", no_dns)
        result = await ClamAVInstreamClient(endpoint, chunk_bytes=3).scan(b"synthetic-file")
    assert result.outcome == "clean_observation"
    assert captured == {"data": b"synthetic-file", "chunks": [3, 3, 3, 3, 2]}


@pytest.mark.parametrize("reply, expected", [
    (b"stream: Synthetic.Customer-secret FOUND\0", ("infected", "av_infected")),
    (b"stream: X FOUND\0", ("infected", "av_infected")),
    (b"stream: bounded label FOUND\0", ("infected", "av_infected")),
    (b"stream: Heuristics.Limits.Exceeded.MaxFileSize FOUND\0", ("unconfirmed", "av_scan_limit")),
    (b"INSTREAM size limit exceeded. ERROR\0", ("unconfirmed", "av_scan_limit")),
    (b"stream: Synthetic.Customer-secret ERROR\0", ("unconfirmed", "av_scan_error")),
], ids=["private-label", "one-character-label", "spaces-in-label", "heuristic-limit", "stream-limit", "error"])
async def test_detection_and_errors_return_only_fixed_codes(reply, expected, caplog):
    async def handler(reader, writer):
        await receive_request(reader)
        writer.write(reply)
        await writer.drain()

    async with fake_clamd(handler) as endpoint:
        result = await ClamAVInstreamClient(endpoint).scan(b"synthetic")
    assert (result.outcome, result.code) == expected
    assert "Customer-secret" not in repr(result) and "Customer-secret" not in caplog.text
    assert result.sha256 == hashlib.sha256(b"synthetic").hexdigest()


@pytest.mark.parametrize("reply, code", [
    (b"", "av_reply_truncated"),
    (b"stream: OK", "av_reply_truncated"),
    (b"stream: OK\n", "av_reply_truncated"),
    (b"stream: OK\0junk", "av_reply_invalid"),
    (b"stream: OK\0stream: OK\0", "av_reply_invalid"),
    (b"stream: X FOUND\0stream: OK\0", "av_reply_invalid"),
    (b"\0", "av_reply_invalid"),
    (b"stream: OK \0", "av_reply_invalid"),
    (b"stream:  FOUND\0", "av_reply_invalid"),
    (b"stream: \x01 FOUND\0", "av_reply_invalid"),
    (b"stream: \xff FOUND\0", "av_reply_invalid"),
    (b"stream: X FOUND \0", "av_reply_invalid"),
    (b"stream: X\nY FOUND\0", "av_reply_invalid"),
    (b"OK\0", "av_reply_invalid"),
    (b"1: stream: OK\0", "av_reply_invalid"),
    (b"UNKNOWN COMMAND\0", "av_reply_invalid"),
    (b"X" * MAX_REPLY_BYTES, "av_reply_truncated"),
    (b"X" * (MAX_REPLY_BYTES + 1), "av_reply_too_large"),
], ids=["empty", "missing-nul", "newline", "trailing-bytes", "two-ok-records", "found-then-ok",
        "empty-record", "ok-space", "empty-label", "control-label", "nonascii-label", "found-space",
        "newline-label", "missing-prefix", "session-prefix", "unknown-command", "max-truncated", "over-bound"])
async def test_malformed_truncated_extra_or_oversize_reply_never_observes_clean(reply, code):
    async def handler(reader, writer):
        await receive_request(reader)
        writer.write(reply)
        await writer.drain()

    async with fake_clamd(handler) as endpoint:
        result = await ClamAVInstreamClient(endpoint).scan(b"synthetic")
    assert result.outcome == "unconfirmed" and result.code == code


async def test_reply_bound_includes_nul_and_accepts_exact_maximum_detection():
    prefix, suffix = b"stream: ", b" FOUND\0"
    reply = prefix + b"X" * (MAX_REPLY_BYTES - len(prefix) - len(suffix)) + suffix

    async def handler(reader, writer):
        await receive_request(reader)
        writer.write(reply)
        await writer.drain()

    async with fake_clamd(handler) as endpoint:
        result = await ClamAVInstreamClient(endpoint).scan(b"synthetic")
    assert result.outcome == "infected" and result.code == "av_infected"


async def test_fragmented_reply_is_classified_only_after_eof():
    async def handler(reader, writer):
        await receive_request(reader)
        for value in b"stream: OK\0":
            writer.write(bytes([value]))
            await writer.drain()
            await asyncio.sleep(0.001)

    async with fake_clamd(handler) as endpoint:
        result = await ClamAVInstreamClient(endpoint).scan(b"synthetic")
    assert result.outcome == "clean_observation"


async def test_nul_record_does_not_complete_scan_before_normal_eof():
    sent, release = asyncio.Event(), asyncio.Event()

    async def handler(reader, writer):
        await receive_request(reader)
        writer.write(b"stream: OK\0")
        await writer.drain()
        sent.set()
        await release.wait()

    async with fake_clamd(handler) as endpoint:
        task = asyncio.create_task(ClamAVInstreamClient(endpoint).scan(b"synthetic"))
        try:
            await asyncio.wait_for(sent.wait(), 1)
            await asyncio.sleep(0.02)
            assert not task.done()
            release.set()
            result = await asyncio.wait_for(task, 1)
        finally:
            task.cancel()
    assert result.outcome == "clean_observation"


async def test_delayed_bytes_after_ok_record_fail_closed():
    async def handler(reader, writer):
        await receive_request(reader)
        writer.write(b"stream: OK\0")
        await writer.drain()
        await asyncio.sleep(0.02)
        writer.write(b"trailing")
        await writer.drain()

    async with fake_clamd(handler) as endpoint:
        result = await ClamAVInstreamClient(endpoint).scan(b"synthetic")
    assert result.outcome == "unconfirmed" and result.code == "av_reply_invalid"


@pytest.mark.parametrize("send_ok", [False, True])
async def test_read_timeout_closes_peer_even_after_complete_ok_record(send_ok):
    disconnected = asyncio.Event()

    async def handler(reader, writer):
        await receive_request(reader)
        if send_ok:
            writer.write(b"stream: OK\0")
            await writer.drain()
        assert await reader.read() == b""
        disconnected.set()

    async with fake_clamd(handler) as endpoint:
        started = time.monotonic()
        result = await ClamAVInstreamClient(endpoint, short_timeouts(read=0.05)).scan(b"synthetic")
        await asyncio.wait_for(disconnected.wait(), 0.5)
    assert time.monotonic() - started < 1
    assert result.outcome == "unconfirmed" and result.code == "av_read_timeout"


async def test_overall_deadline_bounds_slow_drip_that_keeps_read_timeout_alive():
    async def handler(reader, writer):
        await receive_request(reader)
        for _ in range(100):
            writer.write(b"s")
            await writer.drain()
            await asyncio.sleep(0.04)

    async with fake_clamd(handler) as endpoint:
        started = time.monotonic()
        limits = short_timeouts(connect=0.15, write=0.15, read=0.15, overall=0.3)
        result = await ClamAVInstreamClient(endpoint, limits).scan(b"synthetic")
    assert time.monotonic() - started < 1
    assert result.outcome == "unconfirmed" and result.code == "av_overall_timeout"


async def test_nonlistening_loopback_port_fails_closed_with_platform_bounded_result():
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as reserved:
        reserved.bind(("127.0.0.1", 0))  # Owned bound port, deliberately not listening.
        endpoint = ClamAVEndpoint("127.0.0.1", reserved.getsockname()[1])
        result = await ClamAVInstreamClient(endpoint).scan(b"synthetic")
    # Windows may complete the configured deadline before reporting refusal.
    assert result.outcome == "unconfirmed" and result.code in {"av_unavailable", "av_connect_timeout"}


async def test_connection_refused_returns_fixed_unavailable_code_without_exception_text(monkeypatch):
    captured = []

    async def refused(sock, address):
        captured.append(sock)
        raise ConnectionRefusedError("synthetic_customer_secret")

    monkeypatch.setattr(asyncio.get_running_loop(), "sock_connect", refused)
    result = await ClamAVInstreamClient(ClamAVEndpoint("127.0.0.1", 33110)).scan(b"synthetic")
    assert result.outcome == "unconfirmed" and result.code == "av_unavailable"
    assert "synthetic_customer_secret" not in repr(result)
    assert captured[0].fileno() == -1


async def test_connect_deadline_closes_exact_socket(monkeypatch):
    captured = []

    async def blocked(sock, address):
        captured.append(sock)
        assert address == ("127.0.0.1", 33110)
        await asyncio.Event().wait()

    monkeypatch.setattr(asyncio.get_running_loop(), "sock_connect", blocked)
    limits = short_timeouts(connect=0.03)
    result = await ClamAVInstreamClient(ClamAVEndpoint("127.0.0.1", 33110), limits).scan(b"synthetic")
    assert result.code == "av_connect_timeout" and result.outcome == "unconfirmed"
    assert captured[0].fileno() == -1


async def test_write_backpressure_deadline_aborts_loopback_connection(monkeypatch):
    disconnected, captured = asyncio.Event(), []
    loop = asyncio.get_running_loop()
    original_send = loop.sock_sendall

    async def handler(reader, writer):
        assert await reader.readexactly(10) == b"zINSTREAM\0"
        assert await reader.read() == b""
        disconnected.set()

    async def blocked_send(sock, packet):
        captured.append((sock, bytes(packet)))
        if len(captured) == 1:
            return await original_send(sock, packet)
        # Model a socket under backpressure without relying on OS buffer tuning.
        await asyncio.Event().wait()

    async with fake_clamd(handler) as endpoint:
        monkeypatch.setattr(loop, "sock_sendall", blocked_send)
        result = await ClamAVInstreamClient(endpoint, short_timeouts(write=0.03)).scan(b"synthetic")
        await asyncio.wait_for(disconnected.wait(), 0.5)
    assert result.outcome == "unconfirmed" and result.code == "av_write_timeout"
    assert len(captured) == 2 and captured[0][1] == b"zINSTREAM\0"
    assert captured[1][1] == struct.pack("!I", 9) + b"synthetic"
    assert all(sock.fileno() == -1 for sock, _ in captured)


@pytest.mark.parametrize("phase", ["connect", "write", "read"])
async def test_cancellation_propagates_and_closes_exact_socket_without_wait_closed(monkeypatch, phase):
    entered, captured = asyncio.Event(), []
    loop = asyncio.get_running_loop()

    async def blocked(sock, *args):
        captured.append(sock)
        entered.set()
        await asyncio.Event().wait()

    async def handler(reader, writer):
        await reader.read()

    async with fake_clamd(handler) as endpoint:
        operation = {"connect": "sock_connect", "write": "sock_sendall", "read": "sock_recv"}[phase]
        monkeypatch.setattr(loop, operation, blocked)
        task = asyncio.create_task(ClamAVInstreamClient(endpoint).scan(b"synthetic"))
        await asyncio.wait_for(entered.wait(), 1)
        started = time.monotonic()
        task.cancel()
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(task, 0.5)
        assert time.monotonic() - started < 0.5
        assert captured and all(sock.fileno() == -1 for sock in captured)


async def test_connection_reset_after_ok_record_is_not_normal_eof(monkeypatch):
    loop, calls, captured = asyncio.get_running_loop(), [], []

    async def handler(reader, writer):
        await receive_request(reader)
        await reader.read()

    async def reset_after_record(sock, count):
        captured.append(sock)
        calls.append(count)
        if len(calls) == 1:
            return b"stream: OK\0"
        raise ConnectionResetError("synthetic_customer_secret")

    async with fake_clamd(handler) as endpoint:
        monkeypatch.setattr(loop, "sock_recv", reset_after_record)
        result = await ClamAVInstreamClient(endpoint).scan(b"synthetic")
    assert result.outcome == "unconfirmed" and result.code == "av_io_error"
    assert "synthetic_customer_secret" not in repr(result)
    assert all(sock.fileno() == -1 for sock in captured)


@pytest.mark.parametrize("host", [
    "localhost", "localhost.", "https://127.0.0.1", "127.0.0.1:3310", "/scanner.sock",
    "127.1", "2130706433", "0.0.0.0", "192.168.1.1", "93.184.216.34", "::",
    "::ffff:127.0.0.1", "::1%1", "[::1]", "127.0.0.1\n", "", "x" * 100, None, 127, True,
])
def test_nonliteral_or_nonloopback_endpoint_is_rejected(host):
    with pytest.raises(ValueError, match="^antivirus_endpoint_invalid$"):
        ClamAVEndpoint(host, 33110)


@pytest.mark.parametrize("port", [0, -1, 65536, True, False, 3310.0, "3310", None, float("nan")])
def test_invalid_port_is_rejected(port):
    with pytest.raises(ValueError, match="^antivirus_endpoint_invalid$"):
        ClamAVEndpoint("127.0.0.1", port)


def test_literal_loopback_configuration_normalizes_ipv6_without_resolving():
    assert ClamAVEndpoint("0:0:0:0:0:0:0:1", 65535).host == "::1"
    assert ClamAVEndpoint("127.0.0.2", 1).host == "127.0.0.2"


@pytest.mark.parametrize("field", ["connect", "write", "read", "overall"])
@pytest.mark.parametrize("value", [True, False, float("nan"), float("inf"), -float("inf"),
                                  0, -1, 16, "1", None, 10**1000],
                         ids=["true", "false", "nan", "infinity", "negative-infinity", "zero",
                              "negative", "above-policy", "string", "none", "huge-integer"])
def test_invalid_or_nonfinite_timeouts_are_rejected(field, value):
    with pytest.raises(ValueError, match="^antivirus_timeouts_invalid$"):
        ClamAVTimeouts(**{field: value})


def test_phase_timeout_cannot_exceed_overall_deadline():
    with pytest.raises(ValueError, match="^antivirus_timeouts_invalid$"):
        ClamAVTimeouts(connect=2, write=1, read=1, overall=1)


@pytest.mark.parametrize("chunk_bytes", [0, -1, MAX_CHUNK_BYTES + 1, True, 1.0, "1024", None])
def test_invalid_chunk_limit_is_rejected(chunk_bytes):
    with pytest.raises(ValueError, match="^antivirus_chunk_limit_invalid$"):
        ClamAVInstreamClient(ClamAVEndpoint("127.0.0.1", 33110), chunk_bytes=chunk_bytes)


@pytest.mark.parametrize("endpoint, timeouts", [(None, ClamAVTimeouts()),
    ("127.0.0.1:33110", ClamAVTimeouts()), (ClamAVEndpoint("127.0.0.1", 33110), None)])
def test_unsupported_configuration_types_are_rejected(endpoint, timeouts):
    with pytest.raises(ValueError, match="^antivirus_configuration_invalid$"):
        ClamAVInstreamClient(endpoint, timeouts)


class MutableLookingBytes(bytes):
    pass


@pytest.mark.parametrize("data, code", [
    (b"", "antivirus_payload_empty"),
    (b"X" * (MAX_PAYLOAD_BYTES + 1), "antivirus_payload_too_large"),
    (bytearray(b"synthetic"), "antivirus_payload_invalid"),
    (memoryview(b"synthetic"), "antivirus_payload_invalid"),
    (MutableLookingBytes(b"synthetic"), "antivirus_payload_invalid"),
    ("synthetic", "antivirus_payload_invalid"),
    (None, "antivirus_payload_invalid"),
], ids=["empty", "oversize", "mutable-bytearray", "memoryview", "bytes-subclass", "string", "none"])
async def test_invalid_payload_is_rejected_before_any_network(monkeypatch, data, code):
    def no_socket(*args, **kwargs):
        raise AssertionError("invalid_payload_must_not_open_socket")

    client = ClamAVInstreamClient(ClamAVEndpoint("127.0.0.1", 33110))
    monkeypatch.setattr(socket, "socket", no_socket)
    with pytest.raises(ValueError, match="^" + code + "$"):
        await client.scan(data)


VERSION = b"ClamAV 1.4.3/28162/Wed Dec  2 08:00:00 2026\0"
BUILT_AT = datetime(2026, 12, 2, 8, tzinfo=timezone.utc)


async def test_fixed_version_probe_waits_for_eof_and_compares_verified_metadata():
    async def handler(reader, writer):
        assert await reader.readexactly(9) == b"zVERSION\0"
        writer.write(VERSION[:17])
        await writer.drain()
        writer.write(VERSION[17:])
        await writer.drain()

    async with fake_clamd(handler) as endpoint:
        result = await ClamAVInstreamClient(endpoint).probe_version()
    assert result.code == "av_version_observed"
    assert result.version.engine_version == "1.4.3"
    assert result.version.daily_version == 28162
    assert result.version.reported_build_time == BUILT_AT.replace(tzinfo=None)

    snapshot = ClamAVDatabaseSnapshot("1.4.3", 28162, BUILT_AT)
    assert snapshot.match(result, now=BUILT_AT + timedelta(hours=48)) == "av_version_observed"
    assert snapshot.match(result, now=BUILT_AT + timedelta(hours=48, seconds=1)) == "av_database_stale"
    assert snapshot.match(result, now=BUILT_AT - timedelta(seconds=1)) == "av_database_stale"
    for mismatch in (
        ClamAVDatabaseSnapshot("1.4.4", 28162, BUILT_AT),
        ClamAVDatabaseSnapshot("1.4.3", 28163, BUILT_AT),
        ClamAVDatabaseSnapshot("1.4.3", 28162, BUILT_AT - timedelta(seconds=1)),
    ):
        assert mismatch.match(result, now=BUILT_AT) == "av_version_mismatch"
    with pytest.raises(ValueError, match="antivirus_database_clock_invalid"):
        snapshot.match(result, now=BUILT_AT.replace(tzinfo=None))


@pytest.mark.parametrize("reply,code", [
    (b"ClamAV 1.4.3\0", "av_reply_invalid"),
    (VERSION.replace(b"/28162/", b"/0/"), "av_reply_invalid"),
    (VERSION.replace(b"/28162/", b"/4294967296/"), "av_reply_invalid"),
    (VERSION.replace(b"Wed", b"Thu"), "av_reply_invalid"),
    (VERSION.replace(b"Dec", b"Feb").replace(b"  2", b" 31"), "av_reply_invalid"),
    (VERSION.replace(b"08:00:00", b"28:00:00"), "av_reply_invalid"),
    (VERSION.replace(b"1.4.3", b"1.4.3-rc"), "av_reply_invalid"),
    (VERSION[:-1], "av_reply_truncated"),
    (VERSION + b"\0", "av_reply_invalid"),
    (b"x" * (MAX_REPLY_BYTES + 1), "av_reply_too_large"),
])
async def test_incomplete_or_unexpected_version_is_not_a_database_observation(reply, code):
    async def handler(reader, writer):
        assert await reader.readexactly(9) == b"zVERSION\0"
        writer.write(reply)
        await writer.drain()

    async with fake_clamd(handler) as endpoint:
        result = await ClamAVInstreamClient(endpoint).probe_version()
    assert result.code == code and result.version is None
    snapshot = ClamAVDatabaseSnapshot("1.4.3", 28162, BUILT_AT)
    assert snapshot.match(result, now=BUILT_AT) == code


async def test_complete_version_record_without_peer_eof_times_out():
    async def handler(reader, writer):
        assert await reader.readexactly(9) == b"zVERSION\0"
        writer.write(VERSION)
        await writer.drain()
        assert await reader.read() == b""

    async with fake_clamd(handler) as endpoint:
        result = await ClamAVInstreamClient(endpoint, short_timeouts()).probe_version()
    assert result.code == "av_read_timeout" and result.version is None


@pytest.mark.parametrize("engine,version,built", [
    ("1.4.3-dev", 28162, BUILT_AT),
    ("1.4.3\n", 28162, BUILT_AT),
    ("1.4.3", True, BUILT_AT),
    ("1.4.3", 4294967296, BUILT_AT),
    ("1.4.3", 28162, BUILT_AT.replace(tzinfo=None)),
    ("1.4.3", 28162, BUILT_AT.replace(microsecond=1)),
])
def test_database_snapshot_requires_bounded_identity_and_exact_utc(engine, version, built):
    with pytest.raises(ValueError, match="antivirus_database_snapshot_invalid"):
        ClamAVDatabaseSnapshot(engine, version, built)
