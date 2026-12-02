"""Bounded loopback observations for ClamAV VERSION and INSTREAM.

Only fixed commands and caller-owned immutable bytes go to the peer. Socket
observations are separate from daemon provenance and durable media authority.
Protocol: https://docs.clamav.net/manual/Usage/ClamdProtocol.html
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
from datetime import datetime, timedelta, timezone
from typing import Literal


MAX_PAYLOAD_BYTES = 2 * 1024 * 1024
MAX_CHUNK_BYTES = 64 * 1024
MAX_REPLY_BYTES = 4096

AntivirusOutcome = Literal["clean_observation", "infected", "unconfirmed"]
AntivirusCode = Literal[
    "av_clean_observed", "av_infected", "av_connect_timeout", "av_write_timeout",
    "av_read_timeout", "av_overall_timeout", "av_unavailable", "av_io_error",
    "av_reply_too_large", "av_reply_invalid", "av_reply_truncated",
    "av_scan_error", "av_scan_limit", "av_version_observed", "av_version_mismatch", "av_database_stale",
]


@dataclass(frozen=True)
class AntivirusObservation:
    """A response for these exact bytes; never sufficient to promote media."""

    outcome: AntivirusOutcome
    sha256: str
    byte_length: int
    code: AntivirusCode


_ENGINE_VERSION = re.compile(rb"[0-9]{1,4}\.[0-9]{1,4}\.[0-9]{1,4}")
_VERSION_REPLY = re.compile(rb"ClamAV (" + _ENGINE_VERSION.pattern + rb")/([1-9][0-9]{0,9})/"
    rb"(Mon|Tue|Wed|Thu|Fri|Sat|Sun) (Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)"
    rb" ( [1-9]|[12][0-9]|3[01]) ([0-9]{2}):([0-9]{2}):([0-9]{2}) ([0-9]{4})\x00")
_MONTHS = b"Jan Feb Mar Apr May Jun Jul Aug Sep Oct Nov Dec".split()
_WEEKDAYS = b"Mon Tue Wed Thu Fri Sat Sun".split()


@dataclass(frozen=True)
class ClamAVVersion:
    engine_version: str
    daily_version: int
    # The daemon writes a ctime value in its own timezone.
    reported_build_time: datetime


@dataclass(frozen=True)
class ClamAVVersionObservation:
    version: ClamAVVersion | None
    code: AntivirusCode


@dataclass(frozen=True)
class ClamAVDatabaseSnapshot:
    """Expected engine and daily database identity from a verified deployment."""

    engine_version: str
    daily_version: int
    built_at: datetime

    def __post_init__(self):
        if (type(self.engine_version) is not str or not self.engine_version.isascii()
                or not _ENGINE_VERSION.fullmatch(self.engine_version.encode("ascii"))
                or type(self.daily_version) is not int or not 1 <= self.daily_version < 2**32
                or type(self.built_at) is not datetime or self.built_at.tzinfo is not timezone.utc
                or self.built_at.microsecond != 0):
            raise ValueError("antivirus_database_snapshot_invalid")

    def match(self, observation: ClamAVVersionObservation, *, now: datetime) -> AntivirusCode:
        """Compare an observation with preverified metadata, using UTC daemon config."""
        if type(now) is not datetime or now.tzinfo is not timezone.utc:
            raise ValueError("antivirus_database_clock_invalid")
        if observation.version is None:
            return observation.code
        version = observation.version
        if (version.engine_version != self.engine_version or version.daily_version != self.daily_version
                or version.reported_build_time != self.built_at.replace(tzinfo=None)):
            return "av_version_mismatch"
        if not timedelta(0) <= now - self.built_at <= timedelta(hours=48):
            return "av_database_stale"
        return observation.code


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


def _parse_version(reply: bytes) -> ClamAVVersion:
    if not reply.endswith(b"\0"):
        raise _ScanFailure("av_reply_truncated")
    match = _VERSION_REPLY.fullmatch(reply)
    if not match:
        raise _ScanFailure("av_reply_invalid")
    engine, version, weekday, month, day, hour, minute, second, year = match.groups()
    daily = int(version)
    try:
        built_at = datetime(int(year), _MONTHS.index(month) + 1, int(day), int(hour), int(minute), int(second))
    except ValueError:
        raise _ScanFailure("av_reply_invalid") from None
    if not 1 <= daily < 2**32 or _WEEKDAYS[built_at.weekday()] != weekday:
        raise _ScanFailure("av_reply_invalid")
    return ClamAVVersion(engine.decode("ascii"), daily, built_at)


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
        try:
            outcome, code = _classify(await self._exchange(data))
        except _ScanFailure as error:
            outcome, code = "unconfirmed", error.code
        return AntivirusObservation(outcome, digest, len(data), code)

    async def probe_version(self) -> ClamAVVersionObservation:
        """Read the fixed VERSION command as an observation of the loopback daemon."""
        try:
            version = _parse_version(await self._exchange(None))
        except _ScanFailure as error:
            return ClamAVVersionObservation(None, error.code)
        return ClamAVVersionObservation(version, "av_version_observed")

    async def _exchange(self, data: bytes | None) -> bytes:
        sock = None
        phase = "connect"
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
                command = b"zINSTREAM\0" if data is not None else b"zVERSION\0"
                await _phase(loop.sock_sendall(sock, command), self.timeouts.write, "av_write_timeout")
                if data is not None:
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
                        return bytes(reply)
                    reply.extend(part)
                    if len(reply) > MAX_REPLY_BYTES:
                        raise _ScanFailure("av_reply_too_large")
                    if b"\0" in reply and reply.index(0) != len(reply) - 1:
                        raise _ScanFailure("av_reply_invalid")
        except TimeoutError:
            raise _ScanFailure("av_overall_timeout") from None
        except OSError:
            raise _ScanFailure("av_unavailable" if phase == "connect" else "av_io_error") from None
        finally:
            if sock is not None:
                try:
                    sock.close()
                except OSError:
                    pass


def main(argv=None) -> int:
    import argparse
    import json

    parser = argparse.ArgumentParser(description="Check a local ClamAV daemon against verified database metadata")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, required=True)
    parser.add_argument("--engine-version", required=True)
    parser.add_argument("--daily-version", type=int, required=True)
    parser.add_argument("--built-at", required=True, help="Verified daily database build time in UTC, to the second")
    args = parser.parse_args(argv)
    try:
        snapshot = ClamAVDatabaseSnapshot(args.engine_version, args.daily_version, datetime.fromisoformat(args.built_at))
        client = ClamAVInstreamClient(ClamAVEndpoint(args.host, args.port))
    except ValueError:
        parser.error("invalid_clamav_probe_configuration")
    observation = asyncio.run(client.probe_version())
    code = snapshot.match(observation, now=datetime.now(timezone.utc))
    result = {"code": code}
    if observation.version is not None:
        result.update(engine_version=observation.version.engine_version, daily_version=observation.version.daily_version,
                      reported_build_time=observation.version.reported_build_time.isoformat())
    print(json.dumps(result, sort_keys=True))
    return 0 if code == "av_version_observed" else 1


if __name__ == "__main__":
    raise SystemExit(main())
