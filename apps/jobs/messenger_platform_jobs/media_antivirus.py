"""Bounded INSTREAM observations, not scanner readiness or a clean-file attestation.

The peer must be a literal loopback address configured by the application. Only
the caller's immutable, bounded bytes are sent; no paths or other commands exist.
Protocol: https://docs.clamav.net/manual/Usage/ClamdProtocol.html
Native engine/database provenance and media promotion are separate gates.
"""
from __future__ import annotations

import asyncio
import hashlib
import ipaddress
import math
import re
import socket
import struct
from dataclasses import dataclass
from typing import Literal


MAX_PAYLOAD_BYTES = 2 * 1024 * 1024
MAX_CHUNK_BYTES = 64 * 1024
MAX_REPLY_BYTES = 4096

AntivirusOutcome = Literal["clean_observation", "infected", "unconfirmed"]
AntivirusCode = Literal[
    "av_clean_observed", "av_infected", "av_connect_timeout", "av_write_timeout",
    "av_read_timeout", "av_overall_timeout", "av_unavailable", "av_io_error",
    "av_reply_too_large", "av_reply_invalid", "av_reply_truncated",
    "av_scan_error", "av_scan_limit",
]


@dataclass(frozen=True)
class AntivirusObservation:
    """A response for these exact bytes; never sufficient to promote media."""

    outcome: AntivirusOutcome
    sha256: str
    byte_length: int
    code: AntivirusCode


@dataclass(frozen=True)
class ClamAVEndpoint:
    host: str
    port: int

    def __post_init__(self):
        if type(self.host) is not str or not 1 <= len(self.host) <= 45 or "%" in self.host:
            raise ValueError("antivirus_endpoint_invalid")
        try:
            address = ipaddress.ip_address(self.host)
        except ValueError:
            raise ValueError("antivirus_endpoint_invalid") from None
        if (not address.is_loopback or getattr(address, "ipv4_mapped", None) is not None
                or type(self.port) is not int or not 1 <= self.port <= 65535):
            raise ValueError("antivirus_endpoint_invalid")
        object.__setattr__(self, "host", str(address))


@dataclass(frozen=True)
class ClamAVTimeouts:
    connect: float = 1.0
    write: float = 3.0
    read: float = 5.0
    overall: float = 15.0

    def __post_init__(self):
        values = (self.connect, self.write, self.read, self.overall)
        if any(type(value) not in (int, float)
               or (type(value) is float and not math.isfinite(value)) for value in values):
            raise ValueError("antivirus_timeouts_invalid")
        if not 0 < self.overall <= 15 or any(not 0 < value <= self.overall for value in values[:3]):
            raise ValueError("antivirus_timeouts_invalid")


class _ScanFailure(Exception):
    def __init__(self, code: AntivirusCode):
        self.code = code


async def _phase(awaitable, seconds: float, code: AntivirusCode):
    try:
        async with asyncio.timeout(seconds):
            return await awaitable
    except TimeoutError:
        raise _ScanFailure(code) from None


def _classify(reply: bytes) -> tuple[AntivirusOutcome, AntivirusCode]:
    if not reply.endswith(b"\0"):
        return "unconfirmed", "av_reply_truncated"
    if reply.count(b"\0") != 1:
        return "unconfirmed", "av_reply_invalid"
    if reply == b"stream: OK\0":
        return "clean_observation", "av_clean_observed"
    if reply == b"INSTREAM size limit exceeded. ERROR\0":
        return "unconfirmed", "av_scan_limit"
    if re.fullmatch(rb"stream: [\x21-\x7e](?:[\x20-\x7e]*[\x21-\x7e])? FOUND\x00", reply):
        if reply.startswith(b"stream: Heuristics.Limits.Exceeded"):
            return "unconfirmed", "av_scan_limit"
        return "infected", "av_infected"
    if re.fullmatch(rb"stream: [\x21-\x7e](?:[\x20-\x7e]*[\x21-\x7e])? ERROR\x00", reply):
        return "unconfirmed", "av_scan_error"
    return "unconfirmed", "av_reply_invalid"


@dataclass(frozen=True)
class ClamAVInstreamClient:
    endpoint: ClamAVEndpoint
    timeouts: ClamAVTimeouts = ClamAVTimeouts()
    chunk_bytes: int = MAX_CHUNK_BYTES

    def __post_init__(self):
        if type(self.endpoint) is not ClamAVEndpoint or type(self.timeouts) is not ClamAVTimeouts:
            raise ValueError("antivirus_configuration_invalid")
        if type(self.chunk_bytes) is not int or not 1 <= self.chunk_bytes <= MAX_CHUNK_BYTES:
            raise ValueError("antivirus_chunk_limit_invalid")

    async def scan(self, data: bytes) -> AntivirusObservation:
        """One connection/command; cancellation propagates after synchronous close.

        Reject invalid input before any socket is opened. All returned observations
        carry the client-computed digest/length. Socket operations use asyncio's
        nonblocking APIs: there is no background thread, pooled connection,
        unbounded ``wait_closed`` or cancellation-suppressing cleanup coroutine.
        """
        if type(data) is not bytes:
            raise ValueError("antivirus_payload_invalid")
        if not data:
            raise ValueError("antivirus_payload_empty")
        if len(data) > MAX_PAYLOAD_BYTES:
            raise ValueError("antivirus_payload_too_large")
        digest = hashlib.sha256(data).hexdigest()
        sock = None
        phase = "connect"
        outcome: AntivirusOutcome = "unconfirmed"
        code: AntivirusCode = "av_io_error"
        try:
            async with asyncio.timeout(self.timeouts.overall):
                loop = asyncio.get_running_loop()
                family = socket.AF_INET6 if ":" in self.endpoint.host else socket.AF_INET
                sock = socket.socket(family, socket.SOCK_STREAM)
                sock.setblocking(False)
                sock.setsockopt(socket.SOL_SOCKET, socket.SO_SNDBUF, MAX_CHUNK_BYTES)
                # A validated numeric address goes directly to sock_connect's
                # inet_pton path; no hostname, proxy or DNS discovery is accepted.
                await _phase(loop.sock_connect(sock, (self.endpoint.host, self.endpoint.port)),
                             self.timeouts.connect, "av_connect_timeout")
                phase = "write"
                await _phase(loop.sock_sendall(sock, b"zINSTREAM\0"), self.timeouts.write, "av_write_timeout")
                for offset in range(0, len(data), self.chunk_bytes):
                    chunk = data[offset:offset + self.chunk_bytes]
                    await _phase(loop.sock_sendall(sock, struct.pack("!I", len(chunk)) + chunk),
                                 self.timeouts.write, "av_write_timeout")
                await _phase(loop.sock_sendall(sock, b"\0\0\0\0"), self.timeouts.write, "av_write_timeout")
                phase = "read"
                reply = bytearray()
                while True:
                    part = await _phase(loop.sock_recv(sock, min(1024, MAX_REPLY_BYTES + 1 - len(reply))),
                                        self.timeouts.read, "av_read_timeout")
                    if not part:
                        # A NUL record alone is insufficient: non-session commands
                        # must end with normal EOF, without a trailing record/byte.
                        outcome, code = _classify(bytes(reply))
                        break
                    reply.extend(part)
                    if len(reply) > MAX_REPLY_BYTES:
                        raise _ScanFailure("av_reply_too_large")
                    if b"\0" in reply and reply.index(0) != len(reply) - 1:
                        raise _ScanFailure("av_reply_invalid")
        except _ScanFailure as error:
            code = error.code
        except TimeoutError:
            code = "av_overall_timeout"
        except OSError:
            code = "av_unavailable" if phase == "connect" else "av_io_error"
        finally:
            if sock is not None:
                try:
                    sock.close()
                except OSError:
                    pass
        return AntivirusObservation(outcome, digest, len(data), code)
