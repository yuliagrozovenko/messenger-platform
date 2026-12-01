"""Normal host stop with an observed in-flight upload and no client TCP EOF.

The unchanged child grants requests 3 seconds; application body-idle policy is
2 seconds. This case requires a complete application 408/upload_receive_timeout
and server EOF, normal child exit/healthy lifespan markers, then exact lease idle
and zero counters before its captured deadline. It is not a forced-cancellation
oracle and does not claim no task.cancel occurred during server shutdown.

Only headers are transmitted. The original h11 parser survives 100 Continue,
so trailing bytes, final response and EndOfMessage cannot be lost. The client
socket closes only in finally, after the normal-path server EOF/reap/SQL checks.
Public legacy/media audits cover fresh RO RR snapshots and all 95 table hashes;
only the qualified three-table receive-history whitelist may differ. No server
kill, restart, reaper, memory, scanner or production qualification follows.
Root alone executes this new source; all qualified fixtures/code stay unchanged.
"""
from __future__ import annotations

import asyncio
import json

import h11

from test_media_storage_quarantine import quarantine_scratch as _quarantine_fixture
from test_media_upload_disconnect import _HISTORY_TABLES, _audit, _close_socket, _poll_control
from test_media_upload_http import BODY, _body, _error_code, _public, _status, _usage
from test_media_upload_tcp import (
    _stop_server, media_tcp_case as _media_tcp_case_fixture, media_tcp_server as _media_tcp_server_fixture,
)


quarantine_scratch = _quarantine_fixture
media_tcp_server = _media_tcp_server_fixture
media_tcp_case = _media_tcp_case_fixture


def _checks_enabled():
    if not __debug__:
        raise RuntimeError("media_shutdown_checks_disabled")


# Imports construct no SQL fixtures or child processes. Refuse optimized mode
# during collection, before the owned scratch database can be created.
_checks_enabled()


async def _open_until_continue(case, path, ticket):
    writer = None
    try:
        async with asyncio.timeout(3):
            request = case.client.build_request("PUT", path, content=b"", headers={
                "Content-Type": "application/octet-stream", "Content-Length": str(len(BODY)),
                "X-Media-Upload-Ticket": ticket, "Expect": "100-continue", "Connection": "close"})
            protocol = h11.Connection(h11.CLIENT, max_incomplete_event_size=16384)
            outbound = protocol.send(h11.Request(method=b"PUT", target=request.url.raw_path, headers=request.headers.raw))
            if len(outbound) > 16384:
                raise AssertionError("media_shutdown_request_headers_unbounded")
            reader, writer = await asyncio.wait_for(asyncio.open_connection("127.0.0.1", case.server.port,
                limit=16384), 2)
            # The sole write: no Data, EndOfMessage, close or write_eof here.
            writer.write(outbound)
            await writer.drain()
            while True:
                event = protocol.next_event()
                if event is h11.NEED_DATA:
                    protocol.receive_data(await reader.read(16384))
                elif isinstance(event, h11.InformationalResponse) and event.status_code == 100:
                    return reader, writer, protocol
                else:
                    raise AssertionError("media_shutdown_real_continue_missing")
    except asyncio.CancelledError:
        if writer is not None:
            await _close_socket(writer)
        raise
    except Exception:
        if writer is not None:
            await _close_socket(writer)
        raise AssertionError("media_shutdown_bounded_continue_exchange_failed") from None


async def _read_idle_response_and_server_eof(reader, protocol):
    try:
        async with asyncio.timeout(6):
            status, output = None, bytearray()
            while True:
                event = protocol.next_event()
                if event is h11.NEED_DATA:
                    protocol.receive_data(await reader.read(16384))
                elif isinstance(event, h11.Response):
                    if status is not None:
                        raise AssertionError("media_shutdown_duplicate_final_response")
                    status = event.status_code
                    headers = list(event.headers)
                    if ((b"cache-control", b"no-store") not in headers
                            or (b"x-content-type-options", b"nosniff") not in headers):
                        raise AssertionError("media_shutdown_application_response_headers_missing")
                elif isinstance(event, h11.Data):
                    output.extend(event.data)
                    if status is None or len(output) > 65536:
                        raise AssertionError("media_shutdown_response_unbounded")
                elif isinstance(event, h11.EndOfMessage):
                    if status != 408:
                        raise AssertionError("media_shutdown_application_idle_status_missing")
                    _error_code(json.loads(output), "upload_receive_timeout")
                    # Do not close/half-close the client's socket to obtain EOF.
                    # Any already buffered trailing bytes also fail this check.
                    if protocol.trailing_data[0] or await reader.read(1) != b"":
                        raise AssertionError("media_shutdown_server_eof_missing")
                    return
                else:
                    raise AssertionError("media_shutdown_final_response_incomplete")
    except Exception:
        # Protocol exceptions may contain request bytes; only fixed diagnostics
        # leave this helper. CancelledError still propagates to owned cleanup.
        raise AssertionError("media_shutdown_bounded_final_response_failed") from None


async def _settle_stop(task):
    try:
        # Qualified stop owns a 5-second normal wait and bounded 3+3 fallback.
        # Shield preserves the exact direct-child cleanup on caller cancellation.
        await asyncio.wait_for(asyncio.shield(task), 12)
    except asyncio.CancelledError:
        await asyncio.wait_for(asyncio.shield(task), 12)
        raise


async def test_normal_stop_with_held_upload_allows_idle_policy_response_and_exact_cleanup(media_tcp_case):
    case = media_tcp_case
    reserved = await case.client.post("/v1/media/uploads", json=_body(case),
        headers={"Idempotency-Key": "synthetic-tcp-shutdown"})
    _status(reserved, 201)
    value = reserved.json()
    _public(value, allow_ticket=True)
    upload_id, ticket = value["upload_id"], value["upload_ticket"]
    value = None
    path = f"/v1/media/uploads/{upload_id}/content"
    before = await _audit(case)
    writer, reader_task, stop_task = None, None, None
    try:
        reader, writer, protocol = await _open_until_continue(case, path, ticket)
        held = await _poll_control(case, upload_id, "held")
        if reader.at_eof() or writer.is_closing():
            raise AssertionError("media_shutdown_socket_closed_before_held_witness")
        # Manual stop precedes fixture teardown: the imported case finalizer
        # checks held==0 before its server fixture's automatic idempotent stop.
        # Stdin stop/EOF is the child's control pipe, never this request socket.
        reader_task = asyncio.create_task(_read_idle_response_and_server_eof(reader, protocol),
            name="owned-media-shutdown-wire-reader")
        stop_task = asyncio.create_task(_stop_server(case.server), name="owned-media-inflight-stop")
        await reader_task
        await _settle_stop(stop_task)
        # Observe after child reap: no later handler can repair this evidence.
        # The original stored deadline must still be in the database's future.
        await _poll_control(case, upload_id, "idle", previous=held)
        after = await _audit(case)
        if set(after) != set(before) or {name for name in before if before[name] != after[name]} != _HISTORY_TABLES:
            raise AssertionError("media_shutdown_unexpected_inflight_row_changes")
        usage = await _usage(case)
        assert usage[0] == len(BODY) and usage[1] == 0 and usage[2]+usage[3] == 65536
    finally:
        try:
            if reader_task is not None:
                if not reader_task.done():
                    reader_task.cancel()
                await asyncio.wait_for(asyncio.gather(reader_task, return_exceptions=True), 1)
        finally:
            try:
                if writer is not None:
                    await _close_socket(writer)
            finally:
                # Failure before a stop task was created still must reap only
                # this fixture's child. Forced OS cleanup fails the stop gate.
                if stop_task is None:
                    stop_task = asyncio.create_task(_stop_server(case.server), name="owned-media-failure-stop")
                await _settle_stop(stop_task)
