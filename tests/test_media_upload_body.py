"""Raw intake component checks; no DB, sockets, route or scanner readiness."""
from __future__ import annotations

import asyncio
from contextlib import ExitStack
from dataclasses import FrozenInstanceError
import hashlib
from uuid import uuid4

import pytest

from messenger_platform_api import media_upload_body as body


RAW = [(b"content-type", b"application/octet-stream")]


def principal(*, tenant=None, user=None, session=None):
    return body.UploadPrincipal(tenant or uuid4(), user or uuid4(), session or uuid4())


def digest(data):
    return hashlib.sha256(data).hexdigest()


def deadline(seconds=1):
    return asyncio.get_running_loop().time()+seconds


async def assert_eventually_idle(pool):
    # Completion callbacks may run one loop turn after a receive's finally.
    async with asyncio.timeout(1):
        while pool.stats.active:
            await asyncio.sleep(0)
    assert pool.stats == body.AdmissionStats(0, 0, 0)


class Receiver:
    def __init__(self, messages):
        self.messages, self.calls = iter(messages), 0

    async def __call__(self):
        self.calls += 1
        try:
            return next(self.messages)
        except StopIteration:
            raise AssertionError("unexpected_extra_receive") from None


def assert_code(exc, expected):
    assert type(exc.value) is body.UploadBodyError
    assert exc.value.code == expected
    assert str(exc.value) == expected


@pytest.mark.parametrize("headers,expected", [
    (RAW, None),
    (RAW+[(b"content-length", b"1")], 1),
    ([(b"Content-Type", b"Application/Octet-Stream"), (b"Content-Length", b"1")], 1),
    (RAW+[(b"x-private", b"\x80opaque\tvalue")], None),
])
def test_framing_accepts_only_explicit_raw_policy(headers, expected):
    assert body.parse_framing(headers, 1) == expected


@pytest.mark.parametrize("headers,code", [
    ([], "upload_content_type_unsupported"),
    ([(b"content-type", b"text/plain")], "upload_content_type_unsupported"),
    (RAW+RAW, "upload_content_type_unsupported"),
    ([(b"content-type", b"application/octet-stream; charset=utf-8")], "upload_content_type_unsupported"),
    (RAW+[(b"transfer-encoding", b"chunked")], "upload_transfer_encoding_unsupported"),
    (RAW+[(b"transfer-encoding", b"identity")], "upload_transfer_encoding_unsupported"),
    (RAW+[(b"transfer-encoding", b"")], "upload_transfer_encoding_unsupported"),
    (RAW+[(b"transfer-encoding", b"chunked"), (b"content-length", b"1")], "upload_framing_invalid"),
    (RAW+[(b"content-length", b"1"), (b"content-length", b"1")], "upload_framing_invalid"),
    (RAW+[(b"content-length", b"1, 1")], "upload_framing_invalid"),
    (RAW+[(b"content-length", b"01")], "upload_framing_invalid"),
    (RAW+[(b"content-length", b" 1")], "upload_framing_invalid"),
    (RAW+[(b"content-length", b"1 ")], "upload_framing_invalid"),
    (RAW+[(b"content-length", b"+1")], "upload_framing_invalid"),
    (RAW+[(b"content-length", b"-1")], "upload_framing_invalid"),
    (RAW+[(b"content-length", b"\xff")], "upload_framing_invalid"),
    (RAW+[(b"content-length", b"")], "upload_framing_invalid"),
    (RAW+[(b"content-length", b"99999999")], "upload_framing_invalid"),
    (RAW+[(b"content-length", b"2097153")], "upload_body_too_large"),
    (RAW+[(b"content-length", b"0")], "upload_length_mismatch"),
    (RAW+[(b"content-length", b"2")], "upload_length_mismatch"),
    (RAW+[(b"content-encoding", b"gzip")], "upload_content_encoding_unsupported"),
    (RAW+[(b"content-encoding", b"identity")], "upload_content_encoding_unsupported"),
    (RAW+[(b"range", b"bytes=0-0")], "upload_range_unsupported"),
    (RAW+[(b"content-range", b"bytes 0-0/1")], "upload_range_unsupported"),
    (RAW+[(b"trailer", b"digest")], "upload_trailers_unsupported"),
    (RAW+[(b"bad name", b"value")], "upload_framing_invalid"),
    (RAW+[(b"x-private", b"SECRET\r\nother: value")], "upload_framing_invalid"),
    (RAW+[(b"x-private", b"SECRET\0")], "upload_framing_invalid"),
    (RAW+[(b"x-private", b"SECRET\x7f")], "upload_framing_invalid"),
    (RAW+[(b"x-private", b"a"*body.MAX_HEADER_BYTES)], "upload_framing_invalid"),
    (RAW+[(b"x", b"v")]*body.MAX_HEADERS, "upload_framing_invalid"),
    ([("content-type", b"application/octet-stream")], "upload_framing_invalid"),
    ([(b"content-type", "application/octet-stream")], "upload_framing_invalid"),
    ([(b"content-type",)], "upload_framing_invalid"),
    ({b"content-type": b"application/octet-stream"}, "upload_framing_invalid"),
])
@pytest.mark.asyncio
async def test_rejected_headers_never_receive(headers, code):
    receive = Receiver([])
    pool = body.ProcessUploadAdmission()
    with pool.admit(principal(), 1, deadline=deadline()) as permit:
        with pytest.raises(body.UploadBodyError) as exc:
            await body.read_body(receive, headers, permit, expected_sha256=digest(b"a"))
        assert_code(exc, code)
        assert receive.calls == 0
    assert pool.stats == body.AdmissionStats(0, 0, 0)


@pytest.mark.parametrize("length", [1, body.SLICE_BYTES-1, body.SLICE_BYTES, body.SLICE_BYTES+1, body.MAX_BYTES])
@pytest.mark.parametrize("has_length", [False, True])
@pytest.mark.asyncio
async def test_exact_intent_boundaries_with_or_without_content_length(length, has_length):
    # A frame may exceed64KiB: ASGI supplies frame size; own copying is sliced.
    payload = b"a"*length
    receive = Receiver([{"type": "http.request", "body": payload, "more_body": False}])
    headers = RAW+([(b"content-length", str(length).encode())] if has_length else [])
    pool = body.ProcessUploadAdmission()
    with pool.admit(principal(), length, deadline=deadline()) as permit:
        result = await body.read_body(receive, headers, permit, expected_sha256=digest(payload))
        assert type(result.data) is bytes
        assert (result.data, result.sha256, result.byte_length) == (payload, digest(payload), length)
        assert receive.calls == 1
        assert pool.stats == body.AdmissionStats(1, 2*length, 0)
        with pytest.raises(FrozenInstanceError):
            result.byte_length = 0
        assert "aaa" not in repr(result) and result.sha256 not in repr(result)
        del result
    assert pool.stats == body.AdmissionStats(0, 0, 0)


@pytest.mark.asyncio
async def test_multiple_frames_empty_interstitial_and_final_eof_are_exact():
    receive = Receiver([
        {"type": "http.request", "body": b"ab", "more_body": True},
        {"type": "http.request", "body": b"", "more_body": True},
        {"type": "http.request", "body": b"c", "more_body": True},
        {"type": "http.request"},
    ])
    pool = body.ProcessUploadAdmission()
    with pool.admit(principal(), 3, deadline=deadline()) as permit:
        result = await body.read_body(receive, RAW, permit, expected_sha256=digest(b"abc"))
        assert result.data == b"abc" and receive.calls == 4


@pytest.mark.parametrize("messages,length,code,calls", [
    ([{"type": "http.request", "body": b"a"}], 2, "upload_length_mismatch", 1),
    ([{"type": "http.request"}], 1, "upload_length_mismatch", 1),
    ([{"type": "http.request", "body": b"abc", "more_body": True}], 2, "upload_length_mismatch", 1),
    ([{"type": "http.request", "body": b"a"*(body.MAX_BYTES+1)}], body.MAX_BYTES, "upload_body_too_large", 1),
    ([{"type": "http.disconnect"}], 1, "upload_disconnected", 1),
    ([{"type": "websocket.receive", "body": b"a"}], 1, "upload_body_invalid", 1),
    ([{"type": "http.request", "body": bytearray(b"a")}], 1, "upload_body_invalid", 1),
    ([{"type": "http.request", "body": b"a", "more_body": 0}], 1, "upload_body_invalid", 1),
    ([{"type": "http.request", "body": b"a", "private": "SECRET"}], 1, "upload_body_invalid", 1),
    ([{"body": b"a"}], 1, "upload_body_invalid", 1),
    ([None], 1, "upload_body_invalid", 1),
])
@pytest.mark.asyncio
async def test_failure_stops_without_drain(messages, length, code, calls):
    receive = Receiver(messages+[{"type": "http.request", "body": b"NEVER_READ"}])
    pool = body.ProcessUploadAdmission()
    with pool.admit(principal(), length, deadline=deadline()) as permit:
        with pytest.raises(body.UploadBodyError) as exc:
            await body.read_body(receive, RAW, permit, expected_sha256=digest(b"x"*length))
        assert_code(exc, code)
        assert receive.calls == calls
    assert pool.stats.active == 0


@pytest.mark.asyncio
async def test_exact_size_is_not_eof_and_extra_frame_is_rejected():
    receive = Receiver([
        {"type": "http.request", "body": b"a", "more_body": True},
        {"type": "http.request", "body": b"b"},
    ])
    pool = body.ProcessUploadAdmission()
    with pool.admit(principal(), 1, deadline=deadline()) as permit:
        with pytest.raises(body.UploadBodyError) as exc:
            await body.read_body(receive, RAW, permit, expected_sha256=digest(b"a"))
        assert_code(exc, "upload_length_mismatch")
        assert receive.calls == 2


@pytest.mark.asyncio
async def test_digest_mismatch_returns_fixed_error_without_private_values():
    payload = b"PRIVATE_PAYLOAD_DO_NOT_LOG"
    receive = Receiver([{"type": "http.request", "body": payload}])
    pool = body.ProcessUploadAdmission()
    with pool.admit(principal(), len(payload), deadline=deadline()) as permit:
        with pytest.raises(body.UploadBodyError) as exc:
            await body.read_body(receive, RAW, permit, expected_sha256="0"*64)
        assert_code(exc, "upload_digest_mismatch")
        assert "PRIVATE" not in repr(exc.value) and digest(payload) not in repr(exc.value)


@pytest.mark.asyncio
async def test_receive_exception_is_not_reflected():
    async def receive():
        raise RuntimeError("PRIVATE_BODY_AND_TICKET")

    pool = body.ProcessUploadAdmission()
    with pool.admit(principal(), 1, deadline=deadline()) as permit:
        with pytest.raises(body.UploadBodyError) as exc:
            await body.read_body(receive, RAW, permit, expected_sha256=digest(b"a"))
        assert_code(exc, "upload_receive_failed")
        assert exc.value.__suppress_context__


@pytest.mark.asyncio
async def test_empty_frame_flood_has_independent_event_bound():
    receive = Receiver([{"type": "http.request", "more_body": True}]*4)
    pool = body.ProcessUploadAdmission()
    with pool.admit(principal(), 1, deadline=deadline()) as permit:
        with pytest.raises(body.UploadBodyError) as exc:
            await body.read_body(receive, RAW, permit, expected_sha256=digest(b"a"),
                limits=body.ReceiveLimits(max_events=3))
        assert_code(exc, "upload_event_limit")
        assert receive.calls == 3


@pytest.mark.parametrize("value", [True, False, 0, -1, body.MAX_BYTES+1, 1.0, "1", None])
@pytest.mark.asyncio
async def test_intent_length_configuration_is_strict(value):
    pool = body.ProcessUploadAdmission()
    with pytest.raises(ValueError, match="^upload_length_invalid$"):
        with pool.admit(principal(), value, deadline=deadline()):
            pytest.fail("invalid_intent_admitted")
    assert pool.stats == body.AdmissionStats(0, 0, 0)


@pytest.mark.parametrize("value", [True, False, float("nan"), float("inf"), float("-inf"), "15", None])
@pytest.mark.asyncio
async def test_deadline_configuration_is_strict(value):
    pool = body.ProcessUploadAdmission()
    with pytest.raises(ValueError, match="^upload_deadline_invalid$"):
        with pool.admit(principal(), 1, deadline=value):
            pytest.fail("invalid_deadline_admitted")
    assert pool.stats.active == 0


@pytest.mark.asyncio
async def test_deadline_cannot_exceed_fifteen_seconds():
    pool = body.ProcessUploadAdmission()
    with pytest.raises(ValueError, match="^upload_deadline_invalid$"):
        with pool.admit(principal(), 1, deadline=deadline(16)):
            pytest.fail("long_deadline_admitted")


@pytest.mark.asyncio
async def test_expired_deadline_rejected_before_admission():
    pool = body.ProcessUploadAdmission()
    with pytest.raises(body.UploadBodyError) as exc:
        with pool.admit(principal(), 1, deadline=deadline(-1)):
            pytest.fail("expired_deadline_admitted")
    assert_code(exc, "upload_deadline_exceeded")
    assert pool.stats.active == 0


@pytest.mark.parametrize("value", ["", "a"*63, "a"*65, "A"*64, "g"*64, b"a"*64, None])
@pytest.mark.asyncio
async def test_digest_configuration_rejected_without_receive(value):
    receive = Receiver([])
    pool = body.ProcessUploadAdmission()
    with pool.admit(principal(), 1, deadline=deadline()) as permit:
        with pytest.raises(ValueError, match="^upload_digest_invalid$"):
            await body.read_body(receive, RAW, permit, expected_sha256=value)
        assert receive.calls == 0


@pytest.mark.parametrize("limits", [
    {"idle_seconds": True}, {"idle_seconds": 0}, {"idle_seconds": -1},
    {"idle_seconds": float("nan")}, {"idle_seconds": float("inf")}, {"idle_seconds": 2.01},
    {"max_events": True}, {"max_events": 0}, {"max_events": body.MAX_EVENTS+1},
])
def test_receive_limits_cannot_expand_hard_bound(limits):
    with pytest.raises(ValueError, match="^upload_receive_limits_invalid$"):
        body.ReceiveLimits(**limits)


@pytest.mark.parametrize("limits", [
    {"max_active": 9}, {"max_active": True}, {"per_user": 3}, {"per_session": 3},
    {"per_workspace": 9}, {"max_reserved_bytes": body.PROCESS_BYTES+1},
    {"max_reserved_bytes": 0},
])
def test_admission_limits_cannot_expand_hard_bound(limits):
    with pytest.raises(ValueError, match="^upload_admission_limits_invalid$"):
        body.AdmissionLimits(**limits)


def test_principal_has_only_uuid_scope_and_private_repr():
    actor = principal()
    assert all(str(identifier) not in repr(actor)
        for identifier in (actor.tenant_id, actor.user_id, actor.session_id))
    with pytest.raises(FrozenInstanceError):
        actor.tenant_id = uuid4()
    with pytest.raises(ValueError, match="^upload_principal_invalid$"):
        body.UploadPrincipal(str(uuid4()), uuid4(), uuid4())


@pytest.mark.parametrize("cap", ["active", "bytes", "user", "session", "workspace"])
@pytest.mark.asyncio
async def test_each_failfast_capacity_dimension(cap):
    first = principal()
    if cap == "active":
        limits, second = body.AdmissionLimits(max_active=1), principal()
    elif cap == "bytes":
        limits, second = body.AdmissionLimits(max_reserved_bytes=3), principal()
    elif cap == "user":
        limits, second = body.AdmissionLimits(per_user=1), principal(tenant=first.tenant_id, user=first.user_id)
    elif cap == "session":
        limits, second = body.AdmissionLimits(per_session=1), first
    else:
        limits, second = body.AdmissionLimits(per_workspace=1), principal(tenant=first.tenant_id)
    pool = body.ProcessUploadAdmission(limits)
    with pool.admit(first, 1, deadline=deadline()):
        with pytest.raises(body.UploadBodyError) as exc:
            with pool.admit(second, 1, deadline=deadline()):
                pytest.fail("over_capacity_admitted")
        assert_code(exc, "upload_process_capacity")
        assert pool.stats == body.AdmissionStats(1, 2, 0)
    assert pool.stats == body.AdmissionStats(0, 0, 0)
    assert pool.users == pool.sessions == pool.workspaces == {}


@pytest.mark.parametrize("dimension", ["user", "session"])
@pytest.mark.asyncio
async def test_user_and_session_budgets_cannot_expand_across_workspaces(dimension):
    first = principal()
    values = {dimension: getattr(first, dimension+"_id")}
    pool = body.ProcessUploadAdmission()
    with ExitStack() as stack:
        stack.enter_context(pool.admit(first, 1, deadline=deadline()))
        stack.enter_context(pool.admit(principal(**values), 1, deadline=deadline()))
        assert pool.stats == body.AdmissionStats(2, 4, 0)
        with pytest.raises(body.UploadBodyError) as exc:
            with pool.admit(principal(**values), 1, deadline=deadline()):
                pytest.fail("global_scope_capacity_expanded")
        assert_code(exc, "upload_process_capacity")
        assert len(pool.workspaces) == 2
    assert pool.stats == body.AdmissionStats(0, 0, 0)
    assert pool.users == pool.sessions == pool.workspaces == {}


@pytest.mark.asyncio
async def test_workspace_cannot_occupy_all_default_process_slots():
    pool = body.ProcessUploadAdmission()
    tenant = uuid4()
    with ExitStack() as stack:
        for _ in range(pool.limits.per_workspace):
            stack.enter_context(pool.admit(principal(tenant=tenant), 1, deadline=deadline()))
        with pytest.raises(body.UploadBodyError) as exc:
            with pool.admit(principal(tenant=tenant), 1, deadline=deadline()):
                pytest.fail("workspace_exceeded")
        assert_code(exc, "upload_process_capacity")
        stack.enter_context(pool.admit(principal(), 1, deadline=deadline()))
        assert pool.stats.active == 5


@pytest.mark.asyncio
async def test_permit_retains_accounting_after_read_until_caller_exits():
    receive = Receiver([{"type": "http.request", "body": b"a"}])
    pool = body.ProcessUploadAdmission()
    with pool.admit(principal(), 1, deadline=deadline()) as permit:
        result = await body.read_body(receive, RAW, permit, expected_sha256=digest(b"a"))
        await asyncio.sleep(0)  # Stands only for caller scheduling, no commit claim.
        assert pool.stats == body.AdmissionStats(1, 2, 0)
        assert result.data == b"a"
        del result
    assert pool.stats == body.AdmissionStats(0, 0, 0)


@pytest.mark.asyncio
async def test_one_permit_cannot_read_twice_or_after_close():
    receive = Receiver([{"type": "http.request", "body": b"a"}])
    pool = body.ProcessUploadAdmission()
    with pool.admit(principal(), 1, deadline=deadline()) as permit:
        await body.read_body(receive, RAW, permit, expected_sha256=digest(b"a"))
        with pytest.raises(ValueError, match="^upload_permit_invalid$"):
            await body.read_body(receive, RAW, permit, expected_sha256=digest(b"a"))
    with pytest.raises(ValueError, match="^upload_permit_invalid$"):
        await body.read_body(receive, RAW, permit, expected_sha256=digest(b"a"))
    assert receive.calls == 1


@pytest.mark.asyncio
async def test_other_task_cannot_take_original_request_permit():
    receive = Receiver([])
    pool = body.ProcessUploadAdmission()
    with pool.admit(principal(), 1, deadline=deadline()) as permit:
        with pytest.raises(ValueError, match="^upload_permit_invalid$"):
            await asyncio.create_task(body.read_body(receive, RAW, permit, expected_sha256=digest(b"a")))
        assert receive.calls == 0 and pool.stats.active == 1


def test_process_admission_cannot_be_reused_in_another_loop():
    pool = body.ProcessUploadAdmission()

    async def attempt():
        with pool.admit(principal(), 1, deadline=deadline()):
            pass

    asyncio.run(attempt())
    with pytest.raises(ValueError, match="^upload_admission_loop_invalid$"):
        asyncio.run(attempt())
    assert pool.stats == body.AdmissionStats(0, 0, 0)


@pytest.mark.asyncio
async def test_idle_timeout_does_not_await_receive_cancellation():
    cancelled, release, finished = asyncio.Event(), asyncio.Event(), asyncio.Event()
    pool = body.ProcessUploadAdmission(body.AdmissionLimits(max_active=1))

    async def receive():
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            cancelled.set()
            await release.wait()
            return {"type": "http.request", "body": b"a"}
        finally:
            finished.set()

    try:
        with pool.admit(principal(), 1, deadline=deadline()) as permit:
            with pytest.raises(body.UploadBodyError) as exc:
                await body.read_body(receive, RAW, permit, expected_sha256=digest(b"a"),
                    limits=body.ReceiveLimits(idle_seconds=0.01))
            assert_code(exc, "upload_receive_timeout")
        await asyncio.wait_for(cancelled.wait(), 1)
        assert pool.stats == body.AdmissionStats(1, 2, 1)
        with pytest.raises(body.UploadBodyError) as exc:
            with pool.admit(principal(), 1, deadline=deadline()):
                pytest.fail("quarantined_slot_reused")
        assert_code(exc, "upload_process_capacity")
    finally:
        release.set()
        await asyncio.wait_for(finished.wait(), 1)
        await assert_eventually_idle(pool)


@pytest.mark.asyncio
async def test_total_deadline_is_fixed_even_for_continuous_progress():
    calls = 0

    async def receive():
        nonlocal calls
        calls += 1
        await asyncio.sleep(0.01)
        return {"type": "http.request", "body": b"a", "more_body": True}

    pool = body.ProcessUploadAdmission()
    with pool.admit(principal(), body.MAX_BYTES, deadline=deadline(0.15)) as permit:
        with pytest.raises(body.UploadBodyError) as exc:
            await body.read_body(receive, RAW, permit, expected_sha256="0"*64)
        assert_code(exc, "upload_deadline_exceeded")
    assert calls >= 1
    await assert_eventually_idle(pool)


@pytest.mark.parametrize("total_limited", [True, False])
@pytest.mark.asyncio
async def test_early_timer_wake_keeps_the_limiting_budget_cause(monkeypatch, total_limited):
    waits = 0
    pool = body.ProcessUploadAdmission()
    receive = Receiver([])

    async def early_wake(tasks, *, timeout):
        nonlocal waits
        waits += 1
        assert 0 < timeout <= (0.5 if total_limited else 0.01)
        # A coarse event loop can fire a timer before monotonic time reaches
        # its target. Never issue another receive or busy-wait to classify it.
        return set(), tasks

    with monkeypatch.context() as context:
        context.setattr(body.asyncio, "wait", early_wake)
        with pool.admit(principal(), 1, deadline=deadline(0.5 if total_limited else 1)) as permit:
            with pytest.raises(body.UploadBodyError) as exc:
                await body.read_body(receive, RAW, permit, expected_sha256=digest(b"a"),
                    limits=body.ReceiveLimits(idle_seconds=2 if total_limited else 0.01))
            assert_code(exc, "upload_deadline_exceeded" if total_limited else "upload_receive_timeout")
            assert waits == 1 and receive.calls == 0
    await assert_eventually_idle(pool)


@pytest.mark.asyncio
async def test_parent_cancellation_retains_slot_and_consumes_late_private_exception():
    started, cancelled, release, finished = (asyncio.Event() for _ in range(4))
    pool = body.ProcessUploadAdmission(body.AdmissionLimits(max_active=1))

    async def receive():
        started.set()
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            cancelled.set()
            await release.wait()
            raise RuntimeError("PRIVATE_TICKET_AND_PAYLOAD") from None
        finally:
            finished.set()

    async def route_owner():
        with pool.admit(principal(), 1, deadline=deadline()) as permit:
            return await body.read_body(receive, RAW, permit, expected_sha256=digest(b"a"))

    task = asyncio.create_task(route_owner())
    try:
        await asyncio.wait_for(started.wait(), 1)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(task, 1)
        await asyncio.wait_for(cancelled.wait(), 1)
        assert pool.stats == body.AdmissionStats(1, 2, 1)
    finally:
        release.set()
        await asyncio.wait_for(finished.wait(), 1)
        await assert_eventually_idle(pool)


def test_fixed_error_cannot_be_constructed_from_arbitrary_external_text():
    with pytest.raises(ValueError, match="^upload_error_code_invalid$"):
        body.UploadBodyError("PRIVATE_EXTERNAL_EXCEPTION")
