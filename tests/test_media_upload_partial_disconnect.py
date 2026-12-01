"""Real partial-prefix delivery before TCP EOF, with a transparent ASGI witness.

Only root executes this source. Pure observer tests need no database or child.
The actual case uses a fresh marked clone, real cookie/MFA and main.app/h11;
qualified child, fixtures, product and SQL are unchanged. Safe witness/report
files have fixed int/bool schemas; payload, headers, hashes and private values
never enter them. Receipt of 4096 proper prefix bytes is bound to a subsequent
pending physical intake receive before client EOF, not merely writer.drain.
"""
from __future__ import annotations

import asyncio
import base64
from dataclasses import dataclass
import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import socket
import subprocess
from types import SimpleNamespace

import h11
import httpx
import pytest
import sqlalchemy as sa

from messenger_platform_api.media_blob_crypto import MediaKeyRing
from scripts import media_upload_partial_child as partial_child
from test_media_storage_quarantine import quarantine_scratch as _quarantine_fixture
from test_media_upload_disconnect import _HISTORY_TABLES, _audit, _close_socket, _poll_control
from test_media_upload_http import BODY, _assert_ciphertext_decrypts, _body, _public, _status, _usage
from test_media_upload_tcp import (
    ROOT, TcpServer, _assert_no_held, _authenticate, _child_environment, _identity_url, _stop_server, _wait_ready,
)


quarantine_scratch = _quarantine_fixture
_PREFIX_BYTES, _HEADER_LIMIT = 4096, 16384
OBSERVATION_COUNT_FIELDS = frozenset({
    "version", "pid", "stage", "prefix_bytes", "declared_bytes", "receive_calls", "receive_returns",
    "nonempty_returns", "returned_bytes", "disconnect_returns", "witness_disconnect_returns", "final_body_returns",
    "cancelled_receives", "receive_errors", "invalid_events", "concurrent_receives", "observer_errors", "witness_epoch",
    "witness_task_cancelling",
})
OBSERVATION_BOOL_FIELDS = frozenset({
    "prefix_matches", "all_more_body", "witness_written", "next_was_pending", "previous_task_done",
    "next_task_distinct", "pending_matches_permit", "receive_uncancelled", "request_finished", "request_returned",
    "witness_disconnect_task_same", "witness_disconnect_epoch_same",
    "witness_task_done", "witness_task_cancelled",
})
_PROOF_BOOLS = ("prefix_matches", "all_more_body", "witness_written", "next_was_pending", "previous_task_done",
    "next_task_distinct", "pending_matches_permit", "receive_uncancelled")
_FAILURE_COUNTS = ("final_body_returns", "cancelled_receives", "receive_errors", "invalid_events",
    "concurrent_receives", "observer_errors", "witness_task_cancelling")


def _checks_enabled():
    if not __debug__:
        raise RuntimeError("media_partial_checks_disabled")


_checks_enabled()


@dataclass(repr=False)
class PartialServer(TcpServer):
    witness: Path
    observation: Path


async def _settle_stop(task):
    try:
        await asyncio.wait_for(asyncio.shield(task), 12)
    except asyncio.CancelledError:
        await asyncio.wait_for(asyncio.shield(task), 12)
        raise


@pytest.fixture
async def media_partial_server(quarantine_scratch, tmp_path):
    fixture = quarantine_scratch
    identity_url = _identity_url(fixture)
    if not re.fullmatch(r"mp_media_quarantine_[a-f0-9]{32}", fixture.database):
        raise AssertionError("media_partial_owned_database_name_invalid")
    async with fixture.admin.connect() as connection:
        owned = (await connection.execute(sa.text("SELECT current_database(),shobj_description(oid,'pg_database') "
            "FROM pg_database WHERE datname=current_database()"))).one()
        if tuple(owned) != (fixture.database, fixture.marker):
            raise AssertionError("media_partial_owned_database_marker_invalid")
    listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    server = None
    try:
        option = socket.SO_EXCLUSIVEADDRUSE if os.name == "nt" else socket.SO_REUSEADDR
        listener.setsockopt(socket.SOL_SOCKET, option, 1)
        listener.bind(("127.0.0.1", 0))
        listener.listen(32)
        port = listener.getsockname()[1]
        origin, mail = f"http://127.0.0.1:{port}", tmp_path / "synthetic-partial-mail"
        key_id, key = "synthetic_partial", secrets.token_bytes(32)
        executable, env = _child_environment(fixture, identity_url, origin, mail, key_id, key)
        ready, stopped = tmp_path / "partial.ready", tmp_path / "partial.stopped"
        witness, observation = tmp_path / "partial.witness.json", tmp_path / "partial.observation.json"
        process = subprocess.Popen([executable, "-m", "scripts.media_upload_partial_child"], cwd=ROOT, env=env,
            stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, close_fds=True,
            creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0,
            **({"pass_fds": (listener.fileno(),)} if os.name != "nt" else {}))
        server = PartialServer(process, listener, ready, stopped, origin, port,
            MediaKeyRing(key_id, {key_id: key}), mail, witness, observation)
        control = {"ready_path": str(ready), "stopped_path": str(stopped),
            "witness_path": str(witness), "observation_path": str(observation),
            "prefix_bytes": _PREFIX_BYTES, "declared_bytes": len(BODY),
            "prefix_sha256": hashlib.sha256(BODY[:_PREFIX_BYTES]).hexdigest()}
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
            await _settle_stop(asyncio.create_task(_stop_server(server), name="owned-media-partial-host-stop"))


@pytest.fixture
async def media_partial_case(quarantine_scratch, media_partial_server):
    async with httpx.AsyncClient(base_url=media_partial_server.origin, trust_env=False, http2=False,
            headers={"Origin": media_partial_server.origin, "X-MP-Bootstrap": "1"},
            timeout=httpx.Timeout(10, connect=2), limits=httpx.Limits(max_connections=2, max_keepalive_connections=1)) as client:
        try:
            yield await _authenticate(quarantine_scratch, media_partial_server, client)
        finally:
            await asyncio.wait_for(_assert_no_held(quarantine_scratch), 3)


def _read_observation(path, *, pid, stage):
    try:
        with path.open("rb") as source:
            raw = source.read(16385)
        if not 1 <= len(raw) <= 16384:
            raise ValueError("size")
        value = json.loads(raw)
        if (type(value) is not dict or set(value) != OBSERVATION_COUNT_FIELDS | OBSERVATION_BOOL_FIELDS
                or any(type(value[field]) is not int or not 0 <= value[field] <= 2**31-1 for field in OBSERVATION_COUNT_FIELDS)
                or any(type(value[field]) is not bool for field in OBSERVATION_BOOL_FIELDS)
                or (value["version"], value["pid"], value["stage"], value["prefix_bytes"], value["declared_bytes"])
                    != (1, pid, stage, _PREFIX_BYTES, len(BODY))
                or value["returned_bytes"] != _PREFIX_BYTES or value["nonempty_returns"] < 1
                or any(value[field] is not True for field in _PROOF_BOOLS)
                or any(value[field] != 0 for field in _FAILURE_COUNTS)):
            raise ValueError("proof")
        if stage == 1:
            if (value["receive_calls"] != value["receive_returns"]+1 or value["receive_calls"] < 2
                    or value["witness_epoch"] != value["receive_calls"]
                    or value["disconnect_returns"] != 0 or value["witness_disconnect_returns"] != 0
                    or value["request_finished"] or value["request_returned"]
                    or value["witness_task_done"] or value["witness_task_cancelled"]
                    or value["witness_disconnect_task_same"] or value["witness_disconnect_epoch_same"]):
                raise ValueError("pending")
        elif stage == 2:
            if (value["receive_calls"] != value["receive_returns"]
                    or value["witness_epoch"] != value["receive_calls"]
                    or value["disconnect_returns"] != 1 or value["witness_disconnect_returns"] != 1
                    or not value["request_finished"] or not value["request_returned"]
                    or not value["witness_task_done"] or value["witness_task_cancelled"]
                    or not value["witness_disconnect_task_same"] or not value["witness_disconnect_epoch_same"]):
                raise ValueError("disconnect")
        else:
            raise ValueError("stage")
        return value
    except Exception:
        raise AssertionError("media_partial_safe_receive_observation_invalid") from None


async def _poll_observation(server, *, stage):
    path = server.witness if stage == 1 else server.observation
    try:
        async with asyncio.timeout(2):
            while not path.exists():
                if server.process.poll() is not None:
                    raise AssertionError("media_partial_child_exited_before_observation")
                await asyncio.sleep(0.01)
            return _read_observation(path, pid=server.process.pid, stage=stage)
    except Exception:
        raise AssertionError("media_partial_bounded_receive_observation_failed") from None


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
                raise AssertionError("media_partial_request_headers_unbounded")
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
                    raise AssertionError("media_partial_real_continue_missing")
    except asyncio.CancelledError:
        if writer is not None:
            await _close_socket(writer)
        raise
    except Exception:
        if writer is not None:
            await _close_socket(writer)
        raise AssertionError("media_partial_bounded_continue_exchange_failed") from None


async def _send_prefix_then_observed_eof(case, upload_id, reader, writer, protocol):
    tasks = []
    try:
        loop = asyncio.get_running_loop()
        deadline = loop.time()+1.25
        async with asyncio.timeout_at(deadline):
            # The sole Data write is a proper prefix. There is no EndOfMessage,
            # write_eof, socket close or h11 retry before both actual witnesses.
            writer.write(protocol.send(h11.Data(data=BODY[:_PREFIX_BYTES])))
            await writer.drain()
            tasks = [asyncio.create_task(_poll_control(case, upload_id, "held"), name="owned-media-partial-held"),
                asyncio.create_task(_poll_observation(case.server, stage=1), name="owned-media-partial-prefix-proof")]
            held, _ = await asyncio.gather(*tasks)
            if reader.at_eof() or writer.is_closing() or loop.time() >= deadline:
                raise AssertionError("media_partial_socket_or_pre_eof_budget_invalid")
            # Initiate client EOF immediately, still inside the single1.25s
            # budget. Waiting for its local close cannot make the proof true.
            writer.close()
        await _close_socket(writer)
        return held
    except Exception:
        raise AssertionError("media_partial_prefix_before_client_eof_not_proven") from None
    finally:
        for task in tasks:
            if not task.done():
                task.cancel()
        if tasks:
            await asyncio.wait_for(asyncio.gather(*tasks, return_exceptions=True), 1)


async def test_actual_partial_body_disconnect_releases_exact_lease_then_original_ticket_retries(media_partial_case):
    case = media_partial_case
    reserved = await case.client.post("/v1/media/uploads", json=_body(case),
        headers={"Idempotency-Key": "synthetic-tcp-partial-eof"})
    _status(reserved, 201)
    value = reserved.json()
    _public(value, allow_ticket=True)
    upload_id, ticket = value["upload_id"], value["upload_ticket"]
    value = None
    path = f"/v1/media/uploads/{upload_id}/content"
    before = await _audit(case)
    writer, stop_task = None, None
    try:
        reader, writer, protocol = await _open_until_continue(case, path, ticket)
        held = await _send_prefix_then_observed_eof(case, upload_id, reader, writer, protocol)
        witness = _read_observation(case.server.witness, pid=case.server.process.pid, stage=1)
        observation = await _poll_observation(case.server, stage=2)
        await _poll_control(case, upload_id, "idle", previous=held)
        after_release = await _audit(case)
        if (set(after_release) != set(before)
                or {name for name in before if before[name] != after_release[name]} != _HISTORY_TABLES):
            raise AssertionError("media_partial_unexpected_failed_attempt_row_changes")
        usage = await _usage(case)
        assert usage[0] == len(BODY) and usage[1] == 0 and usage[2]+usage[3] == 65536
        response = await case.client.put(path, content=BODY,
            headers={"Content-Type": "application/octet-stream", "X-Media-Upload-Ticket": ticket})
        _status(response, 202)
        _public(response.json())
        assert response.json()["state"] == "quarantined" and response.json()["version"] == 2
        await _poll_control(case, upload_id, "committed", previous=held)
        await _assert_ciphertext_decrypts(case, upload_id)
        await _audit(case)
        usage = await _usage(case)
        assert usage[0] == 0 and usage[1] == len(BODY) and usage[2]+usage[3] == 65536
        # The original first-attempt evidence must survive the retry unchanged.
        if (_read_observation(case.server.witness, pid=case.server.process.pid, stage=1) != witness
                or _read_observation(case.server.observation, pid=case.server.process.pid, stage=2) != observation):
            raise AssertionError("media_partial_retry_changed_first_attempt_evidence")
        stop_task = asyncio.create_task(_stop_server(case.server), name="owned-media-partial-normal-stop")
        await _settle_stop(stop_task)
    finally:
        try:
            if writer is not None:
                await _close_socket(writer)
        finally:
            if stop_task is None:
                stop_task = asyncio.create_task(_stop_server(case.server), name="owned-media-partial-failure-stop")
            await _settle_stop(stop_task)


def _observer_scope():
    return {"type": "http", "method": "PUT", "asgi": {"spec_version": "2.3"},
        "raw_path": b"/v1/media/uploads/00000000-0000-0000-0000-000000000001/content", "query_string": b""}


class _ObserverApp:
    def __init__(self, run):
        self.run = run
        self.permit = SimpleNamespace(pending=None, started=True, closing=False)
        self.state = SimpleNamespace(media_upload_service=SimpleNamespace(
            _admission=SimpleNamespace(permits=[self.permit])))

    async def __call__(self, scope, receive, send):
        return await self.run(receive, self.permit)


def _observer(app, tmp_path):
    return partial_child.PartialReceiveObserver(app, tmp_path / "partial.witness.json", tmp_path / "partial.observation.json",
        prefix_bytes=_PREFIX_BYTES, declared_bytes=len(BODY),
        prefix_sha256=hashlib.sha256(BODY[:_PREFIX_BYTES]).hexdigest())


async def _unused_send(message):
    raise AssertionError("observer_must_forward_original_send_without_using_it")


async def test_observer_returns_same_event_and_app_result_without_next_receive(tmp_path):
    event = {"type": "http.request", "body": BODY[:_PREFIX_BYTES], "more_body": True}
    expected_result = object()

    async def run(receive, permit):
        result = await receive()
        if result is not event:
            raise AssertionError("observer_changed_original_event_identity")
        return expected_result

    async def receive():
        return event

    observer = _observer(_ObserverApp(run), tmp_path)
    assert await observer(_observer_scope(), receive, _unused_send) is expected_result
    await asyncio.sleep(0)
    assert not observer.witness_path.exists() and observer.receive_returns == 1


async def test_observer_original_receive_exception_is_same_instance(tmp_path):
    failure = RuntimeError("synthetic_observer_receive_failure")

    async def run(receive, permit):
        await receive()

    async def receive():
        raise failure

    observer = _observer(_ObserverApp(run), tmp_path)
    with pytest.raises(RuntimeError) as caught:
        await observer(_observer_scope(), receive, _unused_send)
    assert caught.value is failure and not observer.witness_path.exists()
    assert observer.receive_errors == 1


@pytest.mark.parametrize("fault", ["inspection", "report-io"])
@pytest.mark.parametrize("outcome", ["success", "receive-error", "app-error"])
async def test_observer_instrumentation_fault_preserves_original_result_or_exception(tmp_path, monkeypatch, fault, outcome):
    event = {"type": "http.request", "body": BODY[:_PREFIX_BYTES], "more_body": True}
    result = object()
    receive_failure = RuntimeError("synthetic_original_receive_error")
    app_failure = RuntimeError("synthetic_original_app_error")
    calls = 0

    async def original_receive():
        nonlocal calls
        calls += 1
        if outcome == "receive-error":
            raise receive_failure
        return event

    async def run(receive, permit):
        if await receive() is not event:
            raise AssertionError("observer_fault_changed_original_event_identity")
        if outcome == "app-error":
            raise app_failure
        return result

    observer = _observer(_ObserverApp(run), tmp_path)

    def inspection_failure():
        raise RuntimeError("synthetic_observer_inspection_error")

    def report_failure(*args, **kwargs):
        raise OSError("synthetic_observer_report_error")

    if fault == "inspection":
        monkeypatch.setattr(observer, "_ready", inspection_failure)
    else:
        monkeypatch.setattr(partial_child, "_atomic_json", report_failure)
    if outcome == "success":
        assert await observer(_observer_scope(), original_receive, _unused_send) is result
    else:
        with pytest.raises(RuntimeError) as caught:
            await observer(_observer_scope(), original_receive, _unused_send)
        assert caught.value is (receive_failure if outcome == "receive-error" else app_failure)
    assert calls == 1 and observer.observer_errors == 1
    assert not observer.witness_path.exists()
    assert observer.last_payload_task is None and observer.witness_task is None


@pytest.mark.parametrize("changes", [{"method": "POST"}, {"query_string": b"x=1"},
    {"raw_path": b"/v1/media/uploads/00000000-0000-0000-0000-000000000001/content/"},
    {"asgi": {"spec_version": "2.4"}}])
async def test_observer_nonmatching_scope_is_unchanged_passthrough(tmp_path, changes):
    event = {"type": "http.request", "body": BODY[:_PREFIX_BYTES], "more_body": True}

    async def run(receive, permit):
        if await receive() is not event:
            raise AssertionError("observer_changed_passthrough_event_identity")

    async def receive():
        return event

    observer = _observer(_ObserverApp(run), tmp_path)
    assert await observer({**_observer_scope(), **changes}, receive, _unused_send) is None
    assert not observer.selected and not observer.witness_path.exists() and not observer.observation_path.exists()


@pytest.mark.parametrize("mode", ["proper", "wrong-prefix", "no-permit", "final-body",
    "synchronous-disconnect", "synchronous-cancel", "cancel-after-witness", "witness-io"])
async def test_observer_pending_witness_requires_real_prefix_and_next_pending_permit(tmp_path, monkeypatch, mode):
    next_entered, finish = asyncio.Event(), asyncio.Event()
    prefix = b"x"*_PREFIX_BYTES if mode == "wrong-prefix" else BODY[:_PREFIX_BYTES]
    first = {"type": "http.request", "body": prefix, "more_body": mode != "final-body"}
    disconnected = {"type": "http.disconnect"}
    failure = asyncio.CancelledError("synthetic_observer_receive_cancel")
    calls = 0

    async def original_receive():
        nonlocal calls
        calls += 1
        if calls == 1:
            return first
        next_entered.set()
        if mode == "synchronous-cancel":
            raise failure
        if mode != "synchronous-disconnect":
            await finish.wait()
        return disconnected

    async def run(receive, permit):
        first_task = asyncio.create_task(receive())
        permit.pending = first_task
        if await first_task is not first:
            raise AssertionError("observer_changed_prefix_event_identity")
        next_task = asyncio.create_task(receive())
        permit.pending = None if mode == "no-permit" else next_task
        try:
            if await next_task is not disconnected:
                raise AssertionError("observer_changed_disconnect_event_identity")
        finally:
            if not next_task.done():
                next_task.cancel()
                await asyncio.gather(next_task, return_exceptions=True)

    observer = _observer(_ObserverApp(run), tmp_path)
    if mode == "witness-io":
        original_atomic_json = partial_child._atomic_json

        def fail_witness_write(path, value):
            if value["stage"] == 1:
                raise OSError("synthetic_observer_witness_io_error")
            return original_atomic_json(path, value)

        monkeypatch.setattr(partial_child, "_atomic_json", fail_witness_write)
    request = asyncio.create_task(observer(_observer_scope(), original_receive, _unused_send))
    try:
        await asyncio.wait_for(next_entered.wait(), 1)
        # The callback was enqueued before the original second receive first
        # suspended. A turn lets it inspect pending state, never manufacture it.
        await asyncio.sleep(0)
        if mode in {"proper", "cancel-after-witness"}:
            _read_observation(observer.witness_path, pid=os.getpid(), stage=1)
        else:
            assert not observer.witness_path.exists()
        if mode == "cancel-after-witness":
            request.cancel()
        else:
            finish.set()
        if mode in {"synchronous-cancel", "cancel-after-witness"}:
            with pytest.raises(asyncio.CancelledError):
                await asyncio.wait_for(asyncio.shield(request), 1)
            assert observer.cancelled_receives == 1
        else:
            await asyncio.wait_for(asyncio.shield(request), 1)
        if mode == "proper":
            _read_observation(observer.observation_path, pid=os.getpid(), stage=2)
            before = observer.observation_path.read_bytes()
            # The next matching PUT is a pure passthrough, with a different
            # body. It must not mutate first-attempt counters or either file.
            calls = 0
            first["body"] = b"synthetic-retry-body"
            assert await observer(_observer_scope(), original_receive, _unused_send) is None
            assert observer.observation_path.read_bytes() == before
        else:
            assert observer.witness_disconnect_returns == 0
            with pytest.raises(AssertionError, match="^media_partial_safe_receive_observation_invalid$"):
                _read_observation(observer.observation_path, pid=os.getpid(), stage=2)
    finally:
        finish.set()
        if not request.done():
            request.cancel()
        await asyncio.gather(request, return_exceptions=True)
