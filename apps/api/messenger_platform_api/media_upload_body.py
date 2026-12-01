"""Unwired, stdlib-only raw-upload intake; no authority or AV attestation.

Call only after original actor capture and committed durable admission have
closed every SQL scope. Keep the process context through storage/final fences.
The caller owns transport abort and bounded durable-lease reconciliation. The
helper cannot bound a frame that the ASGI server has already allocated; it bounds
its own copies and handles an accepted frame in <=64KiB pieces.
"""
from __future__ import annotations

import asyncio
from contextlib import contextmanager
from dataclasses import dataclass, field
import hashlib
import hmac
from typing import Awaitable, Callable
from uuid import UUID


MAX_BYTES = 2*1024*1024
PROCESS_BYTES = 32*1024*1024
SLICE_BYTES = 64*1024
MAX_SECONDS = 15
MAX_IDLE_SECONDS = 2
MAX_EVENTS = 4096
MAX_HEADERS = 128
MAX_HEADER_BYTES = 16384
TOKEN_BYTES = frozenset(b"!#$%&'*+-.^_`|~0123456789abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ")


class UploadBodyError(Exception):
    """A fixed internal code; no ASGI message, payload or exception text."""
    def __init__(self, code: str):
        allowed = {"upload_framing_invalid", "upload_transfer_encoding_unsupported", "upload_body_too_large",
            "upload_length_mismatch", "upload_disconnected", "upload_body_invalid", "upload_receive_failed",
            "upload_receive_timeout", "upload_deadline_exceeded", "upload_event_limit", "upload_digest_mismatch",
            "upload_process_capacity", "upload_content_type_unsupported", "upload_content_encoding_unsupported",
            "upload_range_unsupported", "upload_trailers_unsupported"}
        if type(code) is not str or code not in allowed:
            raise ValueError("upload_error_code_invalid")
        self.code = code
        super().__init__(code)


def _length(value):
    if type(value) is not int or not 1 <= value <= MAX_BYTES:
        raise ValueError("upload_length_invalid")
    return value


def parse_framing(raw_headers, expected_length: int) -> int | None:
    """Raw octet stream only; CL optional/unique/canonical, every TE rejected.

    This conservative policy does not infer HTTP version or proxy chunking.
    The exact intent length is always mandatory, independent of HTTP framing.
    """
    _length(expected_length)
    if type(raw_headers) not in (list, tuple) or len(raw_headers) > MAX_HEADERS:
        raise UploadBodyError("upload_framing_invalid")
    lengths, content_types, transfer, total = [], [], False, 0
    forbidden = set()
    for header in raw_headers:
        if type(header) not in (list, tuple) or len(header) != 2:
            raise UploadBodyError("upload_framing_invalid")
        name, value = header
        if (type(name) is not bytes or type(value) is not bytes or not 1 <= len(name) <= 128
                or any(char not in TOKEN_BYTES for char in name)):
            raise UploadBodyError("upload_framing_invalid")
        total += len(name)+len(value)
        if total > MAX_HEADER_BYTES:
            raise UploadBodyError("upload_framing_invalid")
        if any(char < 32 and char != 9 or char == 127 for char in value):
            raise UploadBodyError("upload_framing_invalid")
        lower = name.lower()
        if lower == b"content-length":
            lengths.append(value)
        elif lower == b"transfer-encoding":
            transfer = True
        elif lower == b"content-type":
            content_types.append(value)
        elif lower in {b"content-encoding", b"range", b"content-range", b"trailer"}:
            forbidden.add(lower)
    if len(lengths) > 1 or transfer and lengths:
        raise UploadBodyError("upload_framing_invalid")
    if transfer:
        raise UploadBodyError("upload_transfer_encoding_unsupported")
    if (len(content_types) != 1 or content_types[0].lower() != b"application/octet-stream"):
        raise UploadBodyError("upload_content_type_unsupported")
    if b"content-encoding" in forbidden:
        raise UploadBodyError("upload_content_encoding_unsupported")
    if b"range" in forbidden or b"content-range" in forbidden:
        raise UploadBodyError("upload_range_unsupported")
    if b"trailer" in forbidden:
        raise UploadBodyError("upload_trailers_unsupported")
    if not lengths:
        return None
    value = lengths[0]
    if (not 1 <= len(value) <= 7 or any(char < 48 or char > 57 for char in value)
            or len(value) > 1 and value.startswith(b"0")):
        raise UploadBodyError("upload_framing_invalid")
    declared = int(value)
    if declared > MAX_BYTES:
        raise UploadBodyError("upload_body_too_large")
    if declared != expected_length:
        raise UploadBodyError("upload_length_mismatch")
    return declared


@dataclass(frozen=True)
class UploadPrincipal:
    tenant_id: UUID = field(repr=False)
    user_id: UUID = field(repr=False)
    session_id: UUID = field(repr=False)

    def __post_init__(self):
        if any(type(value) is not UUID for value in (self.tenant_id, self.user_id, self.session_id)):
            raise ValueError("upload_principal_invalid")


@dataclass(frozen=True)
class ReceiveLimits:
    idle_seconds: float = MAX_IDLE_SECONDS
    max_events: int = MAX_EVENTS

    def __post_init__(self):
        # Comparisons reject NaN/Inf/huge integers without float conversion.
        if (type(self.idle_seconds) not in (int, float) or not 0 < self.idle_seconds <= MAX_IDLE_SECONDS
                or type(self.max_events) is not int or not 1 <= self.max_events <= MAX_EVENTS):
            raise ValueError("upload_receive_limits_invalid")


@dataclass(frozen=True)
class AdmissionLimits:
    max_active: int = 8
    per_user: int = 2
    per_session: int = 2
    per_workspace: int = 4
    max_reserved_bytes: int = PROCESS_BYTES

    def __post_init__(self):
        pairs = ((self.max_active, 8), (self.per_user, 2), (self.per_session, 2),
            (self.per_workspace, 8), (self.max_reserved_bytes, PROCESS_BYTES))
        if any(type(value) is not int or not 1 <= value <= ceiling for value, ceiling in pairs):
            raise ValueError("upload_admission_limits_invalid")


@dataclass(frozen=True)
class AdmissionStats:
    active: int
    reserved_bytes: int
    quarantined: int


@dataclass(frozen=True)
class ReceivedBody:
    data: bytes = field(repr=False)
    sha256: str = field(repr=False)
    byte_length: int


class _Permit:
    """Local process accounting, never authentication or a durable capability."""
    __slots__ = ("owner", "principal", "expected_length", "deadline", "owner_task", "started", "closing", "released", "pending", "cancel_sent")

    def __init__(self, owner, principal, expected_length, deadline):
        self.owner, self.principal = owner, principal
        self.expected_length, self.deadline = expected_length, deadline
        self.owner_task = asyncio.current_task()
        self.started = self.closing = self.released = self.cancel_sent = False
        self.pending = None

    def claim(self):
        self.require_open()
        if self.started:
            raise ValueError("upload_permit_invalid")
        self.started = True

    def require_open(self):
        if (self.closing or self.released or self not in self.owner.permits
                or asyncio.current_task() is not self.owner_task):
            raise ValueError("upload_permit_invalid")
        if asyncio.get_running_loop() is not self.owner.loop:
            raise ValueError("upload_admission_loop_invalid")

    def track(self, task):
        if self.pending is not None and not self.pending.done():
            raise ValueError("upload_receive_already_pending")
        self.pending, self.cancel_sent = task, False
        task.add_done_callback(self.finished)

    def finished(self, task):
        if not task.cancelled():
            task.exception()  # Consume late failures; never log native exception text.
        if self.pending is task:
            self.pending = None
        if self.closing:
            self.release_if_finished()

    def cancel_pending(self):
        if self.pending is not None and not self.pending.done() and not self.cancel_sent:
            self.cancel_sent = True
            self.pending.cancel()

    def close(self):
        self.closing = True
        self.cancel_pending()
        self.release_if_finished()

    def release_if_finished(self):
        if not self.released and (self.pending is None or self.pending.done()):
            self.released = True
            self.owner.release(self)


class ProcessUploadAdmission:
    """One event loop, fail-fast admission; no waiters or retained empty keys.

    Logical reservation is2*length for mutable intake+immutable result copies.
    ASGI/server buffers, encryption/storage copies and process RSS are separate.
    """
    def __init__(self, limits: AdmissionLimits = AdmissionLimits()):
        if type(limits) is not AdmissionLimits:
            raise ValueError("upload_admission_limits_invalid")
        self.limits, self.loop, self.permits = limits, None, set()
        self.users, self.sessions, self.workspaces = {}, {}, {}
        self.reserved_bytes = 0

    @property
    def stats(self):
        return AdmissionStats(len(self.permits), self.reserved_bytes,
            sum(permit.closing and not permit.released for permit in self.permits))

    @contextmanager
    def admit(self, principal: UploadPrincipal, expected_length: int, *, deadline: float):
        if type(principal) is not UploadPrincipal:
            raise ValueError("upload_principal_invalid")
        _length(expected_length)
        loop = asyncio.get_running_loop()
        if self.loop is not None and self.loop is not loop:
            raise ValueError("upload_admission_loop_invalid")
        now = loop.time()
        if type(deadline) not in (int, float) or not 0 < deadline <= now+MAX_SECONDS:
            raise ValueError("upload_deadline_invalid")
        if deadline <= now:
            raise UploadBodyError("upload_deadline_exceeded")
        user, session, workspace = principal.user_id, principal.session_id, principal.tenant_id
        size = 2*expected_length
        if (len(self.permits) >= self.limits.max_active or self.reserved_bytes+size > self.limits.max_reserved_bytes
                or self.users.get(user, 0) >= self.limits.per_user
                or self.sessions.get(session, 0) >= self.limits.per_session
                or self.workspaces.get(workspace, 0) >= self.limits.per_workspace):
            raise UploadBodyError("upload_process_capacity")
        self.loop = loop
        permit = _Permit(self, principal, expected_length, deadline)
        self.permits.add(permit)
        self.reserved_bytes += size
        for counters, key in ((self.users, user), (self.sessions, session), (self.workspaces, workspace)):
            counters[key] = counters.get(key, 0)+1
        try:
            yield permit
        finally:
            # Never await a receive that can suppress cancellation. Its one
            # process slot/budget stays quarantined until its actual completion.
            permit.close()

    def release(self, permit):
        if permit not in self.permits:
            return
        self.permits.remove(permit)
        self.reserved_bytes -= 2*permit.expected_length
        principal = permit.principal
        for counters, key in ((self.users, principal.user_id),
                (self.sessions, principal.session_id), (self.workspaces, principal.tenant_id)):
            counters[key] -= 1
            if not counters[key]:
                del counters[key]


async def _receive_once(receive):
    return await receive()


async def read_body(receive: Callable[[], Awaitable[dict]], raw_headers, permit: _Permit, *,
        expected_sha256: str, limits: ReceiveLimits = ReceiveLimits()) -> ReceivedBody:
    """One attempt, no drain/retry, immutable exact bytes; no cleanup await.

    A hostile receive suppressing cancellation retains its already bounded
    process slot and byte budget. It cannot create unbounded replacement tasks.
    """
    if type(permit) is not _Permit or type(limits) is not ReceiveLimits or not callable(receive):
        raise ValueError("upload_reader_arguments_invalid")
    if (type(expected_sha256) is not str or len(expected_sha256) != 64
            or any(char not in "0123456789abcdef" for char in expected_sha256)):
        raise ValueError("upload_digest_invalid")
    parse_framing(raw_headers, permit.expected_length)
    permit.claim()
    loop = asyncio.get_running_loop()
    if loop.time() >= permit.deadline:
        raise UploadBodyError("upload_deadline_exceeded")
    buffer, offset, digest = bytearray(permit.expected_length), 0, hashlib.sha256()
    try:
        for _ in range(limits.max_events):
            permit.require_open()
            remaining = permit.deadline-loop.time()
            if remaining <= 0:
                raise UploadBodyError("upload_deadline_exceeded")
            task = asyncio.create_task(_receive_once(receive), name="media-upload-receive")
            permit.track(task)
            total_limited = remaining <= limits.idle_seconds
            done, _ = await asyncio.wait({task}, timeout=min(limits.idle_seconds, remaining))
            permit.require_open()
            if loop.time() >= permit.deadline:
                raise UploadBodyError("upload_deadline_exceeded")
            if not done:
                # Coarse event-loop timers may fire before loop.time reaches
                # the selected boundary. Preserve the limiting timer's cause
                # without retrying or extending the original budget.
                raise UploadBodyError("upload_deadline_exceeded" if total_limited else "upload_receive_timeout")
            if task.cancelled():
                raise UploadBodyError("upload_receive_failed")
            try:
                part = task.result()
            except Exception:
                raise UploadBodyError("upload_receive_failed") from None
            if type(part) is not dict or type(part.get("type")) is not str:
                raise UploadBodyError("upload_body_invalid")
            if part["type"] == "http.disconnect":
                raise UploadBodyError("upload_disconnected")
            if part["type"] != "http.request" or set(part)-{"type", "body", "more_body"}:
                raise UploadBodyError("upload_body_invalid")
            data, more = part.get("body", b""), part.get("more_body", False)
            if type(data) is not bytes or type(more) is not bool:
                raise UploadBodyError("upload_body_invalid")
            if len(data)+offset > MAX_BYTES:
                raise UploadBodyError("upload_body_too_large")
            if len(data) > permit.expected_length-offset:
                raise UploadBodyError("upload_length_mismatch")
            view = memoryview(data)
            for position in range(0, len(data), SLICE_BYTES):
                if loop.time() >= permit.deadline:
                    raise UploadBodyError("upload_deadline_exceeded")
                piece = view[position:position+SLICE_BYTES]
                buffer[offset:offset+len(piece)] = piece
                digest.update(piece)
                offset += len(piece)
            if not more:
                if offset != permit.expected_length:
                    raise UploadBodyError("upload_length_mismatch")
                actual = digest.hexdigest()
                if not hmac.compare_digest(actual, expected_sha256):
                    raise UploadBodyError("upload_digest_mismatch")
                result = ReceivedBody(bytes(buffer), actual, offset)
                if loop.time() >= permit.deadline:
                    raise UploadBodyError("upload_deadline_exceeded")
                return result
        raise UploadBodyError("upload_event_limit")
    finally:
        permit.cancel_pending()
        buffer.clear()
