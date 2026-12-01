"""Three owned-clone TCP framing cases; only root executes this source.

Malformed headers are serialized directly, written and drained as chosen bytes.
A separate valid h11 request primes only the response parser; its output is
discarded. No client request normalizer sees the actual malformed headers.
Every negative/replay exchange sends headers only, rejects any informational
response and requires a complete, bounded final EndOfMessage.

These cases prove no persisted row changes or receive claim after a reserved
intent, not zero authorization SQL reads. Parser400 is separate from API JSON
422/413. Identical CL duplicates/comma lists are intentionally accepted by the
installed server h11 normalization before committed replay. Header casing is
not an obfuscation bypass; underscore names are different, and absent CL is
allowed by the API. No proxy/request-smuggling, scanner or production claim.
"""
from __future__ import annotations

import asyncio
from dataclasses import dataclass
import json

import h11
import sqlalchemy as sa

from test_media_storage_quarantine import (
    _fingerprints, _table_names, quarantine_scratch as _quarantine_fixture,
)
from test_media_upload_http import (
    BODY, _assert_ciphertext_decrypts, _body, _error_code, _public, _status, _usage,
)
from test_media_upload_tcp import (
    _assert_no_held, _wire, media_tcp_case as _media_tcp_case_fixture,
    media_tcp_server as _media_tcp_server_fixture,
)


quarantine_scratch = _quarantine_fixture
media_tcp_server = _media_tcp_server_fixture
media_tcp_case = _media_tcp_case_fixture
_HEADER_LIMIT, _BODY_LIMIT = 16384, 65536
_WIRE_LIMIT = _HEADER_LIMIT+_BODY_LIMIT
_OCTETS = (b"Content-Type", b"application/octet-stream")


def _checks_enabled():
    if not __debug__:
        raise RuntimeError("media_framing_checks_disabled")


# Refuse optimized mode at collection, before the SQL-owning scratch fixture.
# Imported fixture definitions perform no SQL, child startup or credential read.
_checks_enabled()


@dataclass(frozen=True, repr=False)
class RawReply:
    status: int
    headers: tuple[tuple[bytes, bytes], ...]
    body: bytes
    request_header_bytes: int
    drained_header_bytes: int
    body_bytes_sent: int
    informationals: tuple[int, ...]


def _request_bytes(case, path, ticket, framing):
    request = case.client.build_request("PUT", path, content=b"", headers={
        "X-Media-Upload-Ticket": ticket, "Expect": "100-continue", "Connection": "close"})
    # HTTPX provides genuine Cookie/CSRF/Origin/Host values only. Remove its
    # automatically generated CL before manually appending the wire variants.
    headers = [(name, value) for name, value in request.headers.raw
        if name.lower() not in {b"content-length", b"transfer-encoding", b"content-type"}]
    headers.extend(framing)
    target = request.url.raw_path
    if (not target.startswith(b"/v1/media/uploads/") or len(target) > 256
            or any(char < 33 or char > 126 for char in target) or len(headers) > 128):
        raise AssertionError("media_framing_request_shape_invalid")
    lines = [b"PUT "+target+b" HTTP/1.1"]
    for name, value in headers:
        if (type(name) is not bytes or type(value) is not bytes or not name
                or b"\r" in name or b"\n" in name or b"\r" in value or b"\n" in value):
            raise AssertionError("media_framing_header_shape_invalid")
        # Preserve repeated names, casing and comma values exactly as supplied.
        lines.append(name+b": "+value)
    outbound = b"\r\n".join(lines)+b"\r\n\r\n"
    if len(outbound) > _HEADER_LIMIT:
        raise AssertionError("media_framing_request_headers_unbounded")
    return outbound


def _response_protocol():
    protocol = h11.Connection(h11.CLIENT, max_incomplete_event_size=_HEADER_LIMIT)
    # This normal request is response-state priming only. The returned bytes
    # are deliberately discarded and are never written to any transport.
    protocol.send(h11.Request(method=b"PUT", target=b"/response-state-only", headers=[
        (b"Host", b"response-state.invalid"), (b"Content-Length", b"1"),
        (b"Expect", b"100-continue"), (b"Connection", b"close")]))
    return protocol


async def _close_socket(writer):
    writer.close()
    try:
        await asyncio.wait_for(writer.wait_closed(), 1)
    except OSError:
        pass
    except TimeoutError:
        raise AssertionError("media_framing_owned_socket_close_timeout") from None


async def _raw_exchange(case, path, ticket, framing):
    outbound = _request_bytes(case, path, ticket, framing)
    protocol = _response_protocol()
    reader, writer = await asyncio.wait_for(asyncio.open_connection("127.0.0.1", case.server.port,
        limit=_HEADER_LIMIT), 2)
    try:
        # The sole socket write contains the manually assembled headers only:
        # no Data, EndOfMessage, write_eof or request-normalizer output is sent.
        writer.write(outbound)
        await writer.drain()
        drained_header_bytes, body_bytes_sent = len(outbound), 0
        status, headers, wire_bytes, output, informationals = None, (), 0, bytearray(), []
        while True:
            event = protocol.next_event()
            if event is h11.NEED_DATA:
                part = await reader.read(_HEADER_LIMIT)
                wire_bytes += len(part)
                if wire_bytes > _WIRE_LIMIT:
                    raise AssertionError("media_framing_response_wire_unbounded")
                protocol.receive_data(part)
            elif isinstance(event, h11.InformationalResponse):
                informationals.append(event.status_code)
                raise AssertionError("media_framing_headers_only_body_demand")
            elif isinstance(event, h11.Response):
                if status is not None:
                    raise AssertionError("media_framing_multiple_final_responses")
                status, headers = event.status_code, tuple(event.headers)
            elif isinstance(event, h11.Data):
                output.extend(event.data)
                if status is None or len(output) > _BODY_LIMIT:
                    raise AssertionError("media_framing_response_body_unbounded")
            elif isinstance(event, h11.EndOfMessage):
                if status is None:
                    raise AssertionError("media_framing_final_status_missing")
                return RawReply(status, headers, bytes(output), len(outbound), drained_header_bytes,
                    body_bytes_sent, tuple(informationals))
            elif event is h11.PAUSED or isinstance(event, h11.ConnectionClosed):
                raise AssertionError("media_framing_final_response_incomplete")
            else:
                raise AssertionError("media_framing_response_event_invalid")
    finally:
        await _close_socket(writer)


async def _raw_headers_only(case, path, ticket, framing):
    try:
        async with asyncio.timeout(10):
            reply = await _raw_exchange(case, path, ticket, framing)
        if (not 0 < reply.request_header_bytes <= _HEADER_LIMIT
                or reply.drained_header_bytes != reply.request_header_bytes
                or reply.body_bytes_sent != 0 or reply.informationals):
            raise AssertionError("media_framing_headers_only_exchange_invalid")
        return reply
    except Exception:
        # HTTP parsers and transports may otherwise quote private request or
        # response bytes. Never attach raw diagnostics, headers or payloads.
        raise AssertionError("media_framing_bounded_raw_exchange_failed") from None


def _api_payload(reply, expected):
    content_types = [value for name, value in reply.headers if name == b"content-type"]
    if (reply.status != expected or len(content_types) != 1
            or content_types[0].split(b";", 1)[0] != b"application/json"
            or (b"cache-control", b"no-store") not in reply.headers
            or (b"x-content-type-options", b"nosniff") not in reply.headers):
        raise AssertionError("media_framing_api_response_shape_invalid")
    try:
        value = json.loads(reply.body)
    except Exception:
        raise AssertionError("media_framing_api_json_invalid") from None
    _public(value)
    return value


def _parser_rejection(reply):
    content_types = [value for name, value in reply.headers if name == b"content-type"]
    # Uvicorn maps all h11.RemoteProtocolError, including TE's 501 hint, to400.
    # This response precedes ASGI and need not carry application safe headers.
    if (reply.status != 400 or len(content_types) != 1
            or content_types[0].split(b";", 1)[0] != b"text/plain"
            or (b"connection", b"close") not in reply.headers
            or reply.body != b"Invalid HTTP request received."):
        raise AssertionError("media_framing_parser400_response_invalid")


async def _evidence(case):
    try:
        async with asyncio.timeout(8):
            async with case.fixture.admin.connect() as connection, connection.begin():
                await connection.execute(sa.text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY"))
                tables = [*await _table_names(connection), "alembic_version"]
                fingerprints = await _fingerprints(connection, tables)
                if len(fingerprints) != 95 or await connection.scalar(sa.text(
                        "SELECT version_num FROM public.alembic_version")) != "0029":
                    raise AssertionError("media_framing_owned_schema_mismatch")
            return fingerprints, await _usage(case)
    except Exception:
        raise AssertionError("media_framing_bounded_evidence_failed") from None


async def _unchanged(case, before):
    if await _evidence(case) != before:
        raise AssertionError("media_framing_persisted_rows_changed")
    await _assert_no_held(case.fixture)


async def _reserve(case, key):
    try:
        response = await case.client.post("/v1/media/uploads", json=_body(case),
            headers={"Idempotency-Key": key})
        _status(response, 201)
        value = response.json()
        _public(value, allow_ticket=True)
        return value["upload_id"], value["upload_ticket"]
    except Exception:
        raise AssertionError("media_framing_genuine_intent_failed") from None


async def test_tcp_headers_only_application_framing_denials_preserve_rows(media_tcp_case):
    case = media_tcp_case
    upload_id, ticket = await _reserve(case, "synthetic-tcp-application-framing")
    path, length = f"/v1/media/uploads/{upload_id}/content", str(len(BODY)).encode("ascii")
    before = await _evidence(case)
    variants = (
        ((_OCTETS, (b"tRaNsFeR-EnCoDiNg", b"chunked")), 422, "upload_transfer_encoding_unsupported"),
        ((_OCTETS, (b"Content-Length", length), (b"Transfer-Encoding", b"chunked")),
            422, "upload_framing_invalid"),
        ((_OCTETS, (b"cOnTeNt-LeNgTh", b"0"+length)), 422, "upload_framing_invalid"),
        ((_OCTETS, (b"Content-Length", str(len(BODY)+1).encode("ascii"))), 422, "upload_length_mismatch"),
        ((_OCTETS, (b"cOnTeNt-TyPe", b"application/octet-stream"), (b"Content-Length", length)),
            422, "upload_content_type_unsupported"),
        ((_OCTETS, (b"Content-Length", b"2097153")), 413, "upload_body_too_large"),
    )
    for framing, status, code in variants:
        reply = await _raw_headers_only(case, path, ticket, framing)
        _error_code(_api_payload(reply, status), code)
        await _unchanged(case, before)
    # The existing intent reservation remains; no receive, blob/job allocation
    # or other persisted change was added, including the >2MiB CL rejection.
    usage = await _usage(case)
    if usage[0] != len(BODY) or usage[1] != 0 or usage[2]+usage[3] != 65536:
        raise AssertionError("media_framing_reserved_usage_changed")


async def test_tcp_headers_only_h11_framing_rejections_preserve_rows(media_tcp_case):
    case = media_tcp_case
    upload_id, ticket = await _reserve(case, "synthetic-tcp-parser-framing")
    path, length = f"/v1/media/uploads/{upload_id}/content", str(len(BODY)).encode("ascii")
    other = str(len(BODY)+1).encode("ascii")
    before = await _evidence(case)
    variants = (
        (_OCTETS, (b"Content-Length", length), (b"cOnTeNt-LeNgTh", other)),
        (_OCTETS, (b"Content-Length", length+b", "+other)),
        (_OCTETS, (b"Transfer-Encoding", b"gzip")),
        (_OCTETS, (b"Transfer-Encoding", b"chunked"), (b"tRaNsFeR-EnCoDiNg", b"chunked")),
    )
    for framing in variants:
        reply = await _raw_headers_only(case, path, ticket, framing)
        _parser_rejection(reply)
        await _unchanged(case, before)


async def test_tcp_identical_content_length_is_normalized_before_committed_replay(media_tcp_case):
    case = media_tcp_case
    upload_id, ticket = await _reserve(case, "synthetic-tcp-normalized-framing")
    path, length = f"/v1/media/uploads/{upload_id}/content", str(len(BODY)).encode("ascii")
    # Calibrate the real server's Expect path with the already qualified writer.
    # These are the only request body bytes in this test; both raw replays below
    # use the separate headers-only writer and must never receive100.
    committed = await _wire(case, path, ticket, send_body=True)
    _public(committed.payload)
    if (len(BODY) <= 65536 or committed.status != 202 or committed.informationals != (100,)
            or committed.body_bytes_sent != len(BODY) or type(committed.payload) is not dict
            or committed.payload.get("state") != "quarantined"
            or committed.payload.get("version") != 2):
        raise AssertionError("media_framing_real_continue_calibration_failed")
    await _assert_ciphertext_decrypts(case, upload_id)
    await _assert_no_held(case.fixture)
    before = await _evidence(case)
    variants = (
        (_OCTETS, (b"Content-Length", length), (b"cOnTeNt-LeNgTh", length)),
        (_OCTETS, (b"cOnTeNt-LeNgTh", length+b", "+length)),
    )
    for framing in variants:
        reply = await _raw_headers_only(case, path, ticket, framing)
        if _api_payload(reply, 202) != committed.payload:
            raise AssertionError("media_framing_normalized_commit_replay_changed")
        await _unchanged(case, before)
    # h11/_headers.py deduplicates identical raw CL strings and identical comma
    # items before ASGI. No assertion claims the API saw the original copies.
    usage = await _usage(case)
    if usage[0] != 0 or usage[1] != len(BODY) or usage[2]+usage[3] != 65536:
        raise AssertionError("media_framing_committed_usage_changed")
