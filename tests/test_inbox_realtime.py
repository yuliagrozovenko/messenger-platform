"""Original-actor cursors and actual durable Inbox signal/replay boundaries."""
import asyncio
import json
import os
from contextlib import asynccontextmanager
from dataclasses import replace
from datetime import timedelta
from uuid import uuid4

import pytest
from cryptography.fernet import Fernet
from fastapi import HTTPException, Request
from pydantic import ValidationError
from sqlalchemy import func, select, text, update
from sqlalchemy.ext.asyncio import AsyncSession

from messenger_platform_api import identity_models as im, inbox_realtime as ir, inbox_realtime_models as rt, models as m
from messenger_platform_api.db import make_engine, tenant_session
from messenger_platform_api.main import create_app
from messenger_platform_api.security import utcnow
from test_identity import identity_case as _identity_fixture
from test_inbox_catalog import domain_snapshot
from test_inbox_control import control_case as _control_fixture
from test_inbox_notes import note_snapshot
from test_inbox_search import note_create
from test_postgres import db_case as _database_fixture
from test_send_authorization_races import drain, sender, sender_context, wait_for_owned_lock

control_case = _control_fixture
identity_case = _identity_fixture
db_case = _database_fixture


def pure_actor():
    return ir.StreamActor(uuid4(), uuid4(), uuid4(), uuid4(), uuid4(), 1,
        {"mfa_generation": 2, "recovery_generation": 3, "_cookie_digest": "a" * 64})


@pytest.mark.parametrize("field", ["tenant_id", "account_id", "user_id", "session_id", "membership_id", "membership_generation", "mfa", "recovery", "cookie"])
def test_encrypted_cursor_is_bound_to_exact_original_authority_and_not_another_namespace(field):
    actor, now = pure_actor(), utcnow()
    codec = ir.CursorCodec({"active": Fernet.generate_key()}, "active")
    position = ir.StreamPosition(uuid4(), uuid4(), 9007199254740993, 19, 7)
    cursor = codec.encode(actor, position, now)
    assert len(cursor) <= 1024 and codec.decode(cursor, actor, now) == position
    assert str(position.shared_sequence) not in cursor and actor.user_id.hex not in cursor
    if field in {"mfa", "recovery", "cookie"}:
        identity = dict(actor.identity)
        key = {"mfa": "mfa_generation", "recovery": "recovery_generation", "cookie": "_cookie_digest"}[field]
        identity[key] = "b" * 64 if field == "cookie" else identity[key] + 1
        changed = replace(actor, identity=identity)
    else:
        changed = replace(actor, **{field: 2 if field == "membership_generation" else uuid4()})
    with pytest.raises(HTTPException) as error:
        codec.decode(cursor, changed, now)
    assert error.value.status_code == 422
    token = codec.connection_token(actor, uuid4(), now + timedelta(seconds=300))
    with pytest.raises(HTTPException):
        codec.decode(token, actor, now)
    with pytest.raises(HTTPException):
        codec.decode_connection(cursor, actor, now)


def test_cursor_deadline_and_rotation_preserve_old_key_only_during_explicit_overlap():
    actor, now = pure_actor(), utcnow()
    old, new = Fernet.generate_key(), Fernet.generate_key()
    position = ir.StreamPosition(uuid4(), uuid4(), 1, 2, 3)
    cursor = ir.CursorCodec({"old": old}, "old").encode(actor, position, now)
    rotating = ir.CursorCodec({"new": new, "old": old}, "new")
    assert rotating.decode(cursor, actor, now) == position
    with pytest.raises(HTTPException) as error:
        rotating.decode(cursor, actor, now + timedelta(seconds=ir.CURSOR_TTL_SECONDS + 1))
    assert error.value.status_code == 410 and error.value.detail == "cursor_expired"
    with pytest.raises(HTTPException):
        ir.CursorCodec({"new": new}, "new").decode(cursor, actor, now)


@pytest.mark.parametrize("value", ["", "ir1.active.invalid", "x" * 1025, "\ud800", "ir1.active.invalid\n", 4, None])
def test_cursor_and_presence_token_reject_malformed_or_unbounded_input(value):
    codec, actor = ir.CursorCodec({"active": Fernet.generate_key()}, "active"), pure_actor()
    for decoder in (codec.decode, codec.decode_connection):
        with pytest.raises(HTTPException) as error:
            decoder(value, actor, utcnow())
        assert error.value.status_code == 422


@pytest.mark.parametrize("sequence", [True, False, "1", 0, -1, 2**53])
def test_presence_cannot_smuggle_authority_or_unsafe_late_sequence(sequence):
    with pytest.raises(ValidationError):
        ir.PresenceRequest(viewing=True, typing="reply", connection_token="synthetic", sequence=sequence)
    with pytest.raises(ValidationError):
        ir.PresenceRequest(viewing=True, typing="none", connection_token="synthetic", sequence=1, membership_id=str(uuid4()))


@pytest.mark.parametrize("private_field", ["text", "resource_ids", "actor", "count", "resource_metadata", "response_snapshot", "destination"])
def test_wire_serializer_rejects_private_payload_fields_even_if_supplied_by_a_caller(private_field):
    payload = {"schema_version": "inbox-refresh-v1", "account_id": str(uuid4()), "synthetic": True, "reload": ["notes"]}
    payload[private_field] = "PRIVATE body that must never reach SSE"
    with pytest.raises(ValueError):
        ir.sse_frame("inbox.refresh", payload)


def request_for(case, client=None, *, method="GET", app=None):
    client = client or case.owner
    built = client.build_request(method, f"/v1/accounts/{case.account_id}/inbox-stream",
        headers={"X-MP-Bootstrap": "1"})
    return Request({"type": "http", "http_version": "1.1", "scheme": "http", "method": method,
        "path": built.url.path, "query_string": b"", "headers": [(name.lower(), value) for name, value in built.headers.raw],
        "app": app or client._transport.app, "client": ("127.0.0.1", 41001), "server": ("127.0.0.1", 5173)})


def frame(value):
    lines = value.decode("ascii").splitlines()
    return next(line[7:] for line in lines if line.startswith("event: ")), json.loads(
        next(line[6:] for line in lines if line.startswith("data: "))), next(
            (line[4:] for line in lines if line.startswith("id: ")), None)


@asynccontextmanager
async def opened_stream(case, client=None, *, cursor=None, app=None):
    request = request_for(case, client, app=app)
    actor = await ir.capture_actor(request, case.account_id)
    opened = await ir.open_stream(request, actor, cursor)
    try:
        yield request, opened
    finally:
        await ir.close_stream(request, opened)


async def feed_snapshot(case):
    async with tenant_session(case.base.engine, case.tenant) as session:
        return {table.name: [dict(row) for row in (await session.execute(select(table).where(
            table.c.tenant_id == case.tenant).order_by(table.c.id if "id" in table.c else table.c.tenant_id))).mappings()]
            for table in rt.TENANT_TABLES}


async def test_ready_precedes_get_and_commit_during_bootstrap_is_replayed_without_private_payload(control_case):
    case = control_case
    async with opened_stream(case, case.operators[0]) as (request, opened):
        kind, ready, initial_cursor = frame(opened.ready)
        assert kind == "ready" and set(ready) == {"schema_version", "account_id", "synthetic", "connection_token"}
        assert initial_cursor and ready["account_id"] == str(case.account_id)
        # The domain commit happens after ready positions but before bootstrap GET.
        created = await note_create(case, text="PRIVATE bootstrap race retained body")
        assert created.status_code == 201
        timeline = await case.operators[0].get(f"/v1/conversations/{case.conversation_id}/notes")
        assert timeline.status_code == 200 and created.json()["id"] in {item["id"] for item in timeline.json()["items"]}
        update = await ir.stream_batch(request, opened)
        kind, reload, cursor = frame(update)
        assert kind == "inbox.refresh" and "notes" in reload["reload"] and cursor != initial_cursor
        assert set(reload) == {"schema_version", "account_id", "synthetic", "reload"}
        assert "PRIVATE" not in update.decode() and created.json()["id"] not in update.decode()
        assert str(case.operator_memberships[0]) not in update.decode() and str(case.conversation_id) not in update.decode()
        assert await ir.stream_batch(request, opened) is None


async def test_personal_mention_ack_does_not_advance_another_members_cursor(control_case):
    case = control_case
    async with opened_stream(case, case.operators[0]) as (first_request, first), opened_stream(case, case.operators[1]) as (second_request, second):
        created = await note_create(case, targets=[case.operator_memberships[0]], text="PRIVATE mention receipt")
        assert created.status_code == 201
        assert await ir.stream_batch(first_request, first) and await ir.stream_batch(second_request, second)
        queue = await case.operators[0].get("/v1/inbox-mentions", params={"account_id": str(case.account_id)})
        mention_id = queue.json()["items"][0]["id"]
        assert (await case.operators[0].post(f"/v1/inbox-mentions/{mention_id}/seen", json={})).status_code == 200
        kind, payload, _ = frame(await ir.stream_batch(first_request, first))
        assert kind == "inbox.refresh" and "mentions" in payload["reload"]
        assert await ir.stream_batch(second_request, second) is None
        personal = first.position.personal_sequence
        assert (await case.operators[0].post(f"/v1/inbox-mentions/{mention_id}/seen", json={})).status_code == 200
        assert await ir.stream_batch(first_request, first) is None and first.position.personal_sequence == personal


async def test_new_api_instance_replays_same_original_cookie_cursor_after_domain_commit(control_case):
    case = control_case
    async with opened_stream(case) as (_, first):
        cursor = frame(first.ready)[2]
    assert (await note_create(case, text="Durable across API replacement")).status_code == 201
    replacement_app = create_app(case.settings, case.base.engine, case.engine)
    async with opened_stream(case, cursor=cursor, app=replacement_app) as (request, restarted):
        kind, payload, _ = frame(await ir.stream_batch(request, restarted))
        assert kind == "inbox.refresh" and "notes" in payload["reload"]
        assert await ir.stream_batch(request, restarted) is None


async def test_concurrent_stream_admission_is_atomic_across_api_instances(control_case):
    case = control_case
    apps = [create_app(case.settings, case.base.engine, case.engine) for _ in range(3)]
    requests = [request_for(case, app=app) for app in apps]
    actors = [await ir.capture_actor(request, case.account_id) for request in requests]
    results = await asyncio.gather(*(ir.open_stream(request, actor, None) for request, actor in zip(requests, actors)), return_exceptions=True)
    try:
        accepted = [item for item in results if isinstance(item, ir.OpenStream)]
        denied = [item for item in results if isinstance(item, HTTPException)]
        assert len(accepted) == 2 and len(denied) == 1 and denied[0].status_code == 429
        async with tenant_session(case.base.engine, case.tenant) as session:
            assert await session.scalar(select(func.count()).select_from(rt.connections).where(
                rt.connections.c.session_id == actors[0].session_id, rt.connections.c.closed_at.is_(None))) == 2
    finally:
        for request, result in zip(requests, results):
            if isinstance(result, ir.OpenStream):
                await ir.close_stream(request, result)


async def test_feed_capacity_rolls_back_domain_meter_and_signal_then_same_key_retry_commits_once(control_case, monkeypatch):
    case = control_case
    async with opened_stream(case) as (_, opened):
        before = (await domain_snapshot(case), await note_snapshot(case), await feed_snapshot(case))
        async with tenant_session(case.base.engine, case.tenant) as session:
            current = await session.scalar(select(func.coalesce(func.sum(rt.streams.c.event_rows), 0))
                .where(rt.streams.c.account_id == case.account_id))
        monkeypatch.setattr(ir, "EVENTS_PER_ACCOUNT", current)
        denied = await note_create(case, key="backpressure-same-intent", text="PRIVATE atomic rollback")
        assert denied.status_code == 503 and denied.json()["error"]["code"] == "inbox_stream_unavailable"
        assert (await domain_snapshot(case), await note_snapshot(case), await feed_snapshot(case)) == before
        monkeypatch.setattr(ir, "EVENTS_PER_ACCOUNT", current + 1)
        accepted = await note_create(case, key="backpressure-same-intent", text="PRIVATE atomic rollback")
        replay = await note_create(case, key="backpressure-same-intent", text="PRIVATE atomic rollback")
        assert accepted.status_code == replay.status_code == 201 and accepted.json() == replay.json()
        async with tenant_session(case.base.engine, case.tenant) as session:
            assert await session.scalar(select(func.sum(rt.streams.c.event_rows)).where(rt.streams.c.account_id == case.account_id)) == current + 1
        assert opened.position.shared_sequence < current + 1


async def test_stream_and_presence_do_not_touch_cookie_idle_or_create_customer_effects(control_case):
    case = control_case
    async with opened_stream(case) as (request, opened):
        async with case.engine.connect() as connection:
            last_seen = await connection.scalar(select(im.sessions.c.last_seen_at).where(im.sessions.c.id == opened.actor.session_id))
        before = await domain_snapshot(case)
        ready = frame(opened.ready)[1]
        body = ir.PresenceRequest(viewing=True, typing="note", connection_token=ready["connection_token"], sequence=1)
        receipt = await ir.heartbeat_presence(request_for(case, method="POST"), opened.actor, case.conversation_id, body)
        assert receipt["sequence"] == 1
        for _ in range(3):
            await ir.stream_batch(request, opened, expiry_refresh=True)
        async with case.engine.connect() as connection:
            assert await connection.scalar(select(im.sessions.c.last_seen_at).where(im.sessions.c.id == opened.actor.session_id)) == last_seen
        assert await domain_snapshot(case) == before


def observe_wait(monkeypatch, table):
    execute, waiting, backend = AsyncSession.execute, asyncio.Event(), {}
    async def observed(session, statement, *args, **kwargs):
        sql = str(statement)
        if sender_context.get() and sql.startswith(f"SELECT {table}.") and "FOR UPDATE" in sql and not waiting.is_set():
            backend["pid"] = (await execute(session, text("SELECT pg_backend_pid()"))).scalar_one()
            waiting.set()
        return await execute(session, statement, *args, **kwargs)
    monkeypatch.setattr(AsyncSession, "execute", observed)
    return waiting, backend


async def test_account_wait_rechecks_original_membership_and_rolls_back_renewal(control_case, monkeypatch):
    case = control_case
    async with opened_stream(case, case.operators[0]) as (request, opened):
        waiting, backend = observe_wait(monkeypatch, m.accounts.name)
        before, pending = await feed_snapshot(case), None
        try:
            async with tenant_session(case.base.engine, case.tenant) as blocker:
                blocker_pid = await blocker.scalar(text("SELECT pg_backend_pid()"))
                await blocker.execute(select(m.accounts.c.id).where(m.accounts.c.id == case.account_id).with_for_update(key_share=True))
                pending = asyncio.create_task(sender(ir.stream_batch(request, opened)))
                await wait_for_owned_lock(case.base.admin, waiting, backend, blocker_pid)
                async with tenant_session(case.base.engine, case.tenant) as revoker:
                    await revoker.execute(update(m.memberships).where(m.memberships.c.id == opened.actor.membership_id).values(revoked_at=utcnow()))
                await blocker.commit()
                with pytest.raises(HTTPException) as error:
                    await pending
                assert error.value.status_code == 404
            assert await feed_snapshot(case) == before
        finally:
            if pending:
                await drain(pending)


async def test_original_session_revoke_during_lease_wait_after_feed_query_never_yields_frame(control_case, monkeypatch):
    case = control_case
    async with opened_stream(case) as (request, opened):
        assert (await note_create(case, text="PRIVATE queued notification")).status_code == 201
        position, before = opened.position, await feed_snapshot(case)
        waiting, backend = observe_wait(monkeypatch, rt.connections.name)
        pending = None
        try:
            async with case.base.admin.begin() as blocker:
                blocker_pid = await blocker.scalar(text("SELECT pg_backend_pid()"))
                await blocker.execute(select(rt.connections.c.id).where(rt.connections.c.id == opened.connection_id).with_for_update())
                pending = asyncio.create_task(sender(ir.stream_batch(request, opened)))
                await wait_for_owned_lock(case.base.admin, waiting, backend, blocker_pid)
                async with case.base.admin.begin() as revoker:
                    await revoker.execute(update(im.sessions).where(im.sessions.c.id == opened.actor.session_id).values(revoked_at=utcnow()))
                await blocker.commit()
                with pytest.raises(HTTPException) as error:
                    await pending
                assert error.value.status_code == 401
            assert opened.position == position and await feed_snapshot(case) == before
        finally:
            if pending:
                await drain(pending)


async def test_compacted_prefix_invalidates_open_and_reconnect_cursor_without_silent_jump(control_case):
    case = control_case
    url = os.getenv("TEST_INBOX_REALTIME_MAINTENANCE_DATABASE_URL")
    if not url:
        pytest.skip("Dedicated realtime maintenance PostgreSQL capability required")
    engine = make_engine(url, pool_size=2, max_overflow=0)
    try:
        async with opened_stream(case) as (request, opened):
            cursor = frame(opened.ready)[2]
            assert (await note_create(case, text="Compacted retained notification")).status_code == 201
            async with case.base.admin.begin() as connection:
                await connection.execute(text("SET CONSTRAINTS ALL IMMEDIATE"))
                for trigger in rt.GUARDED_TENANT_TABLES[rt.events]:
                    await connection.execute(text(f"ALTER TABLE public.{rt.events.name} DISABLE TRIGGER {trigger}"))
                await connection.execute(update(rt.events).where(rt.events.c.tenant_id == case.tenant)
                    .values(occurred_at=func.clock_timestamp() - text("interval '2 days'")))
                await connection.execute(text("SET CONSTRAINTS ALL IMMEDIATE"))
                for trigger in rt.GUARDED_TENANT_TABLES[rt.events]:
                    await connection.execute(text(f"ALTER TABLE public.{rt.events.name} ENABLE TRIGGER {trigger}"))
            async with engine.begin() as connection:
                result = (await connection.execute(text("SELECT * FROM public.inbox_realtime_compact(:tenant,100)"),
                    {"tenant": case.tenant})).mappings().one()
                assert result["deleted_events"] > 0
            for operation in (ir.stream_batch(request, opened), ir.open_stream(request, opened.actor, cursor)):
                with pytest.raises(HTTPException) as error:
                    await operation
                assert error.value.status_code == 410 and error.value.detail == "cursor_expired"
            async with tenant_session(case.base.engine, case.tenant) as session:
                shared = (await session.execute(select(rt.streams).where(rt.streams.c.id == opened.position.shared_id))).mappings().one()
                assert shared["retained_floor"] > opened.position.shared_sequence
                budget = (await session.execute(select(rt.budgets))).mappings().one()
                assert budget["retained_bytes"] == budget["event_rows"] * ir.EVENT_BYTES
    finally:
        await engine.dispose()


async def test_key_and_developer_cannot_open_private_stream_even_with_valid_bootstrap_headers(control_case):
    case = control_case
    key = await case.owner.post("/v1/api-keys", json={"label": "Synthetic realtime denial", "account_ids": [str(case.account_id)], "actions": ["messages:read"]})
    assert key.status_code == 201
    response = await case.owner.get(f"/v1/accounts/{case.account_id}/inbox-stream", headers={"X-MP-Bootstrap": "1", "Authorization": "Bearer " + key.json()["secret"]})
    assert response.status_code == 403 and "text/event-stream" not in response.headers.get("content-type", "")
    async with tenant_session(case.base.engine, case.tenant) as session:
        await session.execute(update(m.memberships).where(m.memberships.c.id == case.operator_memberships[0]).values(role="developer"))
    response = await case.operators[0].get(f"/v1/accounts/{case.account_id}/inbox-stream", headers={"X-MP-Bootstrap": "1"})
    assert response.status_code == 403


async def test_blocked_socket_has_one_frame_no_producer_queue_and_closes_owned_lease(control_case, monkeypatch):
    case = control_case
    monkeypatch.setattr(ir, "POLL_SECONDS", 0.01)
    monkeypatch.setattr(ir, "WRITE_SECONDS", 0.03)
    async with opened_stream(case) as (request, opened):
        assert (await note_create(case, text="PRIVATE socket must never contain body")).status_code == 201
        batches, sent, blocked = [], [], asyncio.Event()
        original = ir.stream_batch
        async def batch(*args, **kwargs):
            batches.append(True)
            return await original(*args, **kwargs)
        monkeypatch.setattr(ir, "stream_batch", batch)
        async def send(message):
            sent.append(message)
            if message["type"] == "http.response.body" and b"inbox.refresh" in message.get("body", b""):
                assert case.base.engine.pool.checkedout() == 0
                blocked.set()
                await asyncio.Future()
        async def receive():
            await asyncio.Future()
        response = ir.InboxStreamResponse(request, opened)
        await asyncio.wait_for(response(request.scope, receive, send), 2)
        assert blocked.is_set() and len(batches) == 1
        assert sum(message["type"] == "http.response.body" and b"inbox.refresh" in message.get("body", b"") for message in sent) == 1
        assert "PRIVATE" not in repr(sent)
        async with tenant_session(case.base.engine, case.tenant) as session:
            lease = (await session.execute(select(rt.connections).where(rt.connections.c.id == opened.connection_id))).mappings().one()
            assert lease["closed_at"] is not None


async def test_network_write_can_take_account_and_iam_locks_because_sql_scope_has_ended(control_case, monkeypatch):
    case = control_case
    monkeypatch.setattr(ir, "POLL_SECONDS", 0.01)
    async with opened_stream(case) as (request, opened):
        assert (await note_create(case, text="Actual released SQL locks")).status_code == 201
        disconnect, delivered = asyncio.Event(), []
        async def send(message):
            if message["type"] != "http.response.body" or b"inbox.refresh" not in message.get("body", b""):
                return
            assert case.base.engine.pool.checkedout() == 0
            async with asyncio.timeout(1), tenant_session(case.base.engine, case.tenant) as other:
                await other.execute(select(m.accounts.c.id).where(m.accounts.c.id == case.account_id).with_for_update(key_share=True))
                await other.execute(select(m.memberships.c.id).where(m.memberships.c.id == opened.actor.membership_id).with_for_update())
            delivered.append(True)
            disconnect.set()
        async def receive():
            await disconnect.wait()
            return {"type": "http.disconnect"}
        await asyncio.wait_for(ir.InboxStreamResponse(request, opened)(request.scope, receive, send), 3)
        assert delivered == [True]
