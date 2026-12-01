"""Observed real Uvicorn grace cancellation of one partial in-flight upload.

Root alone executes this new source. The qualified TCP child/fixtures, API and
SQL remain unchanged. A separate passthrough observer records real shutdown and
net request-task cancellation, without adding a gather/yield/drain. The actual
upload handler may be an inner middleware task and is observed separately.

Correct body-prefix bytes keep the real receive alive beyond the 3-second host
grace, at <=0.25s cadence with hard byte/time bounds. No client EOF or complete
body is sent. A complete pinned-host 500 and server EOF accompany, but cannot
replace, mandatory grace-expiry/cancellation evidence. After physical child
reap the same lease must be idle, all counters zero before its original DB
deadline, and the reservation intact. Neither 408 nor OS process termination
qualifies. No dead-process repair/reaper, scanner, RSS or production claim.
"""
from __future__ import annotations

import asyncio
import base64
from dataclasses import dataclass, field
import json
import os
from pathlib import Path
import re
import secrets
import socket
import subprocess

import h11
import httpx
import pytest
import sqlalchemy as sa

from messenger_platform_api.media_blob_crypto import MediaKeyRing
from test_media_storage_quarantine import quarantine_scratch as _quarantine_fixture
from test_media_upload_disconnect import _HISTORY_TABLES, _audit, _close_socket, _poll_control
from test_media_upload_http import BODY, _body, _public, _status, _usage
from test_media_upload_tcp import (
    ROOT, TcpServer, _assert_no_held, _authenticate, _child_environment, _identity_url, _wait_ready,
)


quarantine_scratch = _quarantine_fixture
_HEADER_LIMIT, _RESPONSE_LIMIT, _DRIP_BYTES = 16384, 65536, 64
_COUNT_FIELDS = {
    "observer_errors", "server_tasks", "tracked_outer_count", "tracked_outer_current",
    "tracked_outer_pending", "tracked_outer_cancelled", "tracked_outer_cancelling",
    "tracked_outer_cancel_delta", "tracked_owners_count", "tracked_owners_pending",
    "tracked_owners_cancelling", "active", "reserved_bytes", "quarantined", "permit_count",
    "permit_started", "permit_closing", "receive_pending", "cleanup_tasks", "cleanup_failures",
}
_BOOL_FIELDS = {"tracked_outer_baseline_zero", "owner_is_outer", "cleanup_healthy", "should_exit", "force_exit"}


def _checks_enabled():
    if not __debug__:
        raise RuntimeError("media_cancel_checks_disabled")


# Refuse optimized mode before the owned clone or direct child can be created.
_checks_enabled()


@dataclass(repr=False)
class CancelServer(TcpServer):
    observation: Path
    forced_cleanup: bool = False


@dataclass(repr=False)
class DripState:
    final_seen: asyncio.Event
    first_written: asyncio.Event = field(default_factory=asyncio.Event)
    sent: int = 0
    max_gap_ns: int = 0
    write_failed: bool = False


async def _stop_cancel_server(server):
    process = server.process
    try:
        if process.stdin is not None and not process.stdin.closed:
            try:
                if process.poll() is None:
                    process.stdin.write(b"stop\n")
                    process.stdin.flush()
            except (BrokenPipeError, OSError):
                pass
            finally:
                try:
                    process.stdin.close()
                except (BrokenPipeError, OSError):
                    pass
        try:
            # 0.1s connection shutdown +3s grace +2.1s application observation
            # +bounded engine disposal margin. Qualified TCP stop stays at5s.
            await asyncio.to_thread(process.wait, timeout=8)
        except subprocess.TimeoutExpired:
            server.forced_cleanup = True
            if process.poll() is None:
                process.terminate()
            try:
                await asyncio.to_thread(process.wait, timeout=3)
            except subprocess.TimeoutExpired:
                if process.poll() is None:
                    process.kill()
                await asyncio.to_thread(process.wait, timeout=3)
    except Exception:
        raise AssertionError("media_cancel_owned_child_cleanup_failed") from None
    finally:
        server.listener.close()
    if (server.forced_cleanup or process.poll() != 0 or server.listener.fileno() != -1
            or not server.stopped.exists() or server.stopped.read_text(encoding="ascii") != str(process.pid)):
        raise AssertionError("media_cancel_normal_child_exit_not_proven")


async def _settle_stop(task):
    try:
        await asyncio.wait_for(asyncio.shield(task), 16)
    except asyncio.CancelledError:
        # Parent cancellation must not abandon its one direct child or replace
        # its bounded8+3+3 cleanup with a different process ownership mechanism.
        await asyncio.wait_for(asyncio.shield(task), 16)
        raise


@pytest.fixture
async def media_cancel_server(quarantine_scratch, tmp_path):
    fixture = quarantine_scratch
    identity_url = _identity_url(fixture)
    if not re.fullmatch(r"mp_media_quarantine_[a-f0-9]{32}", fixture.database):
        raise AssertionError("media_cancel_owned_database_name_invalid")
    async with fixture.admin.connect() as connection:
        owned = (await connection.execute(sa.text("SELECT current_database(),shobj_description(oid,'pg_database') "
            "FROM pg_database WHERE datname=current_database()"))).one()
        if tuple(owned) != (fixture.database, fixture.marker):
            raise AssertionError("media_cancel_owned_database_marker_invalid")
    listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    server = None
    try:
        option = socket.SO_EXCLUSIVEADDRUSE if os.name == "nt" else socket.SO_REUSEADDR
        listener.setsockopt(socket.SOL_SOCKET, option, 1)
        listener.bind(("127.0.0.1", 0))
        listener.listen(32)
        port = listener.getsockname()[1]
        origin, mail = f"http://127.0.0.1:{port}", tmp_path / "synthetic-cancel-mail"
        key_id, key = "synthetic_cancel", secrets.token_bytes(32)
        executable, env = _child_environment(fixture, identity_url, origin, mail, key_id, key)
        ready, stopped = tmp_path / "cancel.ready", tmp_path / "cancel.stopped"
        observation = tmp_path / "cancel.observation.json"
        process = subprocess.Popen([executable, "-m", "scripts.media_upload_cancel_child"], cwd=ROOT, env=env,
            stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, close_fds=True,
            creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0,
            **({"pass_fds": (listener.fileno(),)} if os.name != "nt" else {}))
        server = CancelServer(process, listener, ready, stopped, origin, port,
            MediaKeyRing(key_id, {key_id: key}), mail, observation)
        control = {"ready_path": str(ready), "stopped_path": str(stopped), "observation_path": str(observation)}
        if os.name == "nt":
            control["socket_share"] = base64.b64encode(listener.share(process.pid)).decode("ascii")
        else:
            control["socket_fd"] = listener.fileno()
        process.stdin.write(json.dumps(control).encode("ascii")+b"\n")
        process.stdin.flush()
        await _wait_ready(server)
        yield server
    finally:
        if server is None:
            listener.close()
        else:
            cleanup = asyncio.create_task(_stop_cancel_server(server), name="owned-media-cancel-host-cleanup")
            await _settle_stop(cleanup)


@pytest.fixture
async def media_cancel_case(quarantine_scratch, media_cancel_server):
    async with httpx.AsyncClient(base_url=media_cancel_server.origin, trust_env=False, http2=False,
            headers={"Origin": media_cancel_server.origin, "X-MP-Bootstrap": "1"},
            timeout=httpx.Timeout(10, connect=2), limits=httpx.Limits(max_connections=2, max_keepalive_connections=1)) as client:
        try:
            yield await _authenticate(quarantine_scratch, media_cancel_server, client)
        finally:
            await asyncio.wait_for(_assert_no_held(quarantine_scratch), 3)


async def _open_until_continue(case, path, ticket):
    writer = None
    try:
        async with asyncio.timeout(3):
            request = case.client.build_request("PUT", path, content=b"", headers={
                "Content-Type": "application/octet-stream", "Content-Length": str(len(BODY)),
                "X-Media-Upload-Ticket": ticket, "Expect": "100-continue", "Connection": "close"})
            protocol = h11.Connection(h11.CLIENT, max_incomplete_event_size=_HEADER_LIMIT)
            outbound = protocol.send(h11.Request(method=b"PUT", target=request.url.raw_path, headers=request.headers.raw))
            if len(outbound) > _HEADER_LIMIT:
                raise AssertionError("media_cancel_request_headers_unbounded")
            reader, writer = await asyncio.wait_for(asyncio.open_connection("127.0.0.1", case.server.port,
                limit=_HEADER_LIMIT), 2)
            writer.write(outbound)
            await writer.drain()
            while True:
                event = protocol.next_event()
                if event is h11.NEED_DATA:
                    protocol.receive_data(await reader.read(_HEADER_LIMIT))
                elif isinstance(event, h11.InformationalResponse) and event.status_code == 100:
                    return reader, writer, protocol
                else:
                    raise AssertionError("media_cancel_real_continue_missing")
    except asyncio.CancelledError:
        if writer is not None:
            await _close_socket(writer)
        raise
    except Exception:
        if writer is not None:
            await _close_socket(writer)
        raise AssertionError("media_cancel_bounded_continue_exchange_failed") from None


async def _drip_body_prefix(writer, protocol, state):
    loop, previous_write_ns = asyncio.get_running_loop(), None
    try:
        async with asyncio.timeout(12):
            while not state.final_seen.is_set():
                if state.sent >= _DRIP_BYTES or state.sent >= len(BODY):
                    raise AssertionError("media_cancel_drip_byte_bound_exceeded")
                # First write happens as soon as this task is scheduled; the
                # caller awaits that write before starting held-lease polling.
                writer.write(protocol.send(h11.Data(data=BODY[state.sent:state.sent+1])))
                await writer.drain()
                written_ns = int(loop.time()*1_000_000_000)
                if previous_write_ns is not None:
                    state.max_gap_ns = max(state.max_gap_ns, written_ns-previous_write_ns)
                previous_write_ns = written_ns
                state.sent += 1
                state.first_written.set()
                # Schedule at0.20s; the success path separately requires every
                # actual completed-write gap to remain <=0.25s.
                await asyncio.sleep(0.20)
    except (ConnectionError, OSError):
        # A peer close may reach write before the concurrently owned reader.
        # This cannot pass by itself: complete500/EOF and native cancellation
        # observations remain mandatory, with no client close/half-close.
        state.write_failed = True
    except asyncio.CancelledError:
        raise
    except Exception:
        raise AssertionError("media_cancel_bounded_body_drip_failed") from None


async def _read_cancel_response_and_server_eof(reader, protocol, state):
    try:
        async with asyncio.timeout(8):
            status, output = None, bytearray()
            while True:
                event = protocol.next_event()
                if event is h11.NEED_DATA:
                    protocol.receive_data(await reader.read(_HEADER_LIMIT))
                elif isinstance(event, h11.Response):
                    state.final_seen.set()
                    if status is not None or event.status_code != 500:
                        raise AssertionError("media_cancel_host_500_missing")
                    status = event.status_code
                    if (b"connection", b"close") not in list(event.headers):
                        raise AssertionError("media_cancel_host_close_header_missing")
                elif isinstance(event, h11.Data):
                    output.extend(event.data)
                    if status is None or len(output) > _RESPONSE_LIMIT:
                        raise AssertionError("media_cancel_host_response_unbounded")
                elif isinstance(event, h11.EndOfMessage):
                    if status != 500 or not output:
                        raise AssertionError("media_cancel_host_final_response_incomplete")
                    if protocol.trailing_data[0] or await reader.read(1) != b"":
                        raise AssertionError("media_cancel_server_eof_missing")
                    return
                else:
                    raise AssertionError("media_cancel_host_final_response_incomplete")
    except Exception:
        raise AssertionError("media_cancel_bounded_host_response_failed") from None


def _verify_observation(server):
    try:
        with server.observation.open("rb") as source:
            raw = source.read(16385)
        if not 1 <= len(raw) <= 16384:
            raise ValueError("report_size")
        value = json.loads(raw)
        if (type(value) is not dict or set(value) != {"version", "pid", "shutdown_calls",
                "grace_wait_cancellations", "shutdown_returned", "entry", "grace", "post"}
                or any(type(value[name]) is not int for name in
                    ("version", "pid", "shutdown_calls", "grace_wait_cancellations"))
                or (value["version"], value["pid"], value["shutdown_calls"], value["grace_wait_cancellations"])
                    != (1, server.process.pid, 1, 1) or value["shutdown_returned"] is not True):
            raise ValueError("report_shape")
        for name in ("entry", "grace", "post"):
            snapshot = value[name]
            if (type(snapshot) is not dict or set(snapshot) != _COUNT_FIELDS | _BOOL_FIELDS
                    or any(type(snapshot[field]) is not int or not 0 <= snapshot[field] <= 2**31-1
                        for field in _COUNT_FIELDS)
                    or any(type(snapshot[field]) is not bool for field in _BOOL_FIELDS)
                    or snapshot["observer_errors"] != 0 or snapshot["cleanup_failures"] != 0
                    or not snapshot["tracked_outer_baseline_zero"] or not snapshot["should_exit"]
                    or snapshot["force_exit"] or snapshot["tracked_outer_count"] != 1
                    or snapshot["tracked_owners_count"] != 1):
                raise ValueError("snapshot_shape")
        for name in ("entry", "grace"):
            snapshot = value[name]
            expected = {"server_tasks": 1, "tracked_outer_current": 1, "tracked_outer_pending": 1,
                "tracked_outer_cancelling": 0, "tracked_outer_cancel_delta": 0, "tracked_owners_pending": 1,
                "active": 1, "reserved_bytes": 2*len(BODY), "quarantined": 0,
                "permit_count": 1, "permit_started": 1, "permit_closing": 0, "cleanup_tasks": 0}
            if any(snapshot[field] != expected_value for field, expected_value in expected.items()):
                raise ValueError("live_request_missing")
        post = value["post"]
        # cancelling() is net cancel-minus-uncancel, not exact call history.
        # h11 catches BaseException, so task.cancelled() need not be true.
        if (post["tracked_outer_cancel_delta"] <= 0 or not post["cleanup_healthy"]
                or any(post[field] != 0 for field in ("server_tasks", "tracked_outer_current",
                    "tracked_outer_pending", "tracked_owners_pending", "active", "reserved_bytes", "quarantined",
                    "permit_count", "permit_started", "permit_closing", "receive_pending", "cleanup_tasks"))):
            raise ValueError("cancel_or_shutdown_cleanup_missing")
    except Exception:
        raise AssertionError("media_cancel_real_grace_cancellation_not_proven") from None


async def test_grace_expiry_cancels_partial_upload_and_releases_exact_lease_before_deadline(media_cancel_case):
    case = media_cancel_case
    reserved = await case.client.post("/v1/media/uploads", json=_body(case),
        headers={"Idempotency-Key": "synthetic-tcp-grace-cancel"})
    _status(reserved, 201)
    value = reserved.json()
    _public(value, allow_ticket=True)
    upload_id, ticket = value["upload_id"], value["upload_ticket"]
    value = None
    before = await _audit(case)
    writer, sender, reader_task, stop_task = None, None, None, None
    state = DripState(asyncio.Event())
    try:
        reader, writer, protocol = await _open_until_continue(case,
            f"/v1/media/uploads/{upload_id}/content", ticket)
        sender = asyncio.create_task(_drip_body_prefix(writer, protocol, state), name="owned-media-cancel-drip")
        # The body must already be progressing before the <=3s SQL held poll;
        # otherwise that poll could consume the application's2s idle allowance.
        await asyncio.wait_for(state.first_written.wait(), 1)
        held = await _poll_control(case, upload_id, "held")
        if reader.at_eof() or writer.is_closing() or sender.done():
            raise AssertionError("media_cancel_socket_or_drip_ended_before_stop")
        reader_task = asyncio.create_task(_read_cancel_response_and_server_eof(reader, protocol, state),
            name="owned-media-cancel-wire-reader")
        stop_task = asyncio.create_task(_stop_cancel_server(case.server), name="owned-media-cancel-stop")
        await reader_task
        await asyncio.wait_for(asyncio.shield(sender), 1)
        await _settle_stop(stop_task)
        if (not 2 <= state.sent <= _DRIP_BYTES or state.sent >= len(BODY)
                or state.max_gap_ns > 250_000_000):
            raise AssertionError("media_cancel_partial_body_bounds_missing")
        _verify_observation(case.server)
        # No running child/handler can repair evidence after this physical reap.
        # The existing observer also requires every receive counter exactly0,
        # reserved upload/version1 intact, no blob/job, and original deadline.
        await _poll_control(case, upload_id, "idle", previous=held)
        after = await _audit(case)
        if set(after) != set(before) or {name for name in before if before[name] != after[name]} != _HISTORY_TABLES:
            raise AssertionError("media_cancel_unexpected_inflight_row_changes")
        usage = await _usage(case)
        assert usage[0] == len(BODY) and usage[1] == 0 and usage[2]+usage[3] == 65536
    finally:
        state.final_seen.set()
        try:
            pending = [task for task in (sender, reader_task) if task is not None]
            for task in pending:
                if not task.done():
                    task.cancel()
            if pending:
                await asyncio.wait_for(asyncio.gather(*pending, return_exceptions=True), 1)
        finally:
            try:
                if stop_task is None:
                    stop_task = asyncio.create_task(_stop_cancel_server(case.server), name="owned-media-cancel-failure-stop")
                await _settle_stop(stop_task)
            finally:
                # Never send client EOF to make the success witness happen.
                # Even failure closes the request only after owned child reap.
                if writer is not None:
                    await _close_socket(writer)
