"""Narrow media authority against existing parents; PG races use exact owned fixtures."""
import asyncio
from dataclasses import FrozenInstanceError, replace
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from uuid import uuid4

import pytest
from fastapi import HTTPException, Request
from sqlalchemy import func, insert, select, text, update
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncSession

from messenger_platform_api import identity_models as im, media_auth as ma, models as m
from messenger_platform_api.db import tenant_session
from messenger_platform_api.permissions import ROLE_ACTIONS
from messenger_platform_api.security import utcnow
from test_identity import ORIGIN, identity_case as _identity_fixture
from test_inbox_control import control_case as _control_fixture
from test_inbox_realtime import request_for
from test_inbox_stream_identity import session_row
from test_postgres import db_case as _database_fixture
from test_send_authorization_races import drain, sender, sender_context, wait_for_owned_lock


identity_case = _identity_fixture
db_case = _database_fixture
control_case = _control_fixture


def pure_actor():
    now = datetime.now(timezone.utc)
    return ma.MediaActor(*(uuid4() for _ in range(6)), 1, 2, 3, now,
                         now + timedelta(hours=1), now + timedelta(minutes=30), "a" * 64, "inbox:write")


def pure_request(*, method="GET", extra=(), remove=()):
    headers = [(b"origin", ORIGIN.encode()), (b"x-mp-bootstrap", b"1"),
               (b"x-workspace-id", str(uuid4()).encode())]
    headers = [(name, value) for name, value in headers if name not in remove]
    headers.extend(extra)
    async def forbidden_receive():
        raise AssertionError("authority_must_not_receive_body")
    return Request({"type": "http", "method": method, "path": "/synthetic-media",
        "headers": headers, "app": SimpleNamespace(state=SimpleNamespace(
            settings=SimpleNamespace(public_origin=ORIGIN)))}, receive=forbidden_receive)


def altered_request(request, *, extra=(), remove=()):
    scope = dict(request.scope)
    scope["headers"] = [(name, value) for name, value in scope["headers"] if name.lower() not in remove]
    scope["headers"].extend(extra)
    async def forbidden_receive():
        raise AssertionError("authority_must_not_receive_body")
    return Request(scope, receive=forbidden_receive)


def observe_session_lock(monkeypatch, table):
    execute, waiting, backend = AsyncSession.execute, asyncio.Event(), {}
    async def observed(session, statement, *args, **kwargs):
        if (sender_context.get() and str(statement).startswith(f"SELECT {table}.")
                and getattr(statement, "_for_update_arg", None) is not None and not waiting.is_set()):
            backend["pid"] = (await execute(session, text("SELECT pg_backend_pid()"))).scalar_one()
            waiting.set()
        return await execute(session, statement, *args, **kwargs)
    monkeypatch.setattr(AsyncSession, "execute", observed)
    return waiting, backend


def observe_identity_lock(monkeypatch, table):
    execute, waiting, backend = AsyncConnection.execute, asyncio.Event(), {}
    async def observed(connection, statement, *args, **kwargs):
        if (sender_context.get() and str(statement).startswith(f"SELECT {table}.")
                and getattr(statement, "_for_update_arg", None) is not None and not waiting.is_set()):
            backend["pid"] = (await execute(connection, text("SELECT pg_backend_pid()"))).scalar_one()
            waiting.set()
        return await execute(connection, statement, *args, **kwargs)
    monkeypatch.setattr(AsyncConnection, "execute", observed)
    return waiting, backend


async def enter_scope(request, actor, entered=None):
    async with ma.media_scope(request, actor) as ctx:
        if entered is not None:
            entered.set()
        return await ma.final_media_gate(request, ctx)


@pytest.mark.parametrize("parent_write", [None, 0, 1, "true", b"true", object()])
async def test_parent_write_option_rejects_nonbool_before_identity_or_database(monkeypatch, parent_write):
    async def forbidden_identity(*_arguments, **_options):
        raise AssertionError("invalid_parent_write_must_not_enter_identity")
    monkeypatch.setattr(ma, "stream_cookie_user", forbidden_identity)
    with pytest.raises(ValueError, match="^media_parent_write_invalid$"):
        async with ma.media_scope(pure_request(), pure_actor(), parent_write=parent_write):
            raise AssertionError("invalid_parent_write_must_not_yield")


def test_actor_is_frozen_and_cookie_digest_is_not_in_repr_or_a_retained_identity_mapping():
    actor = pure_actor()
    assert actor.cookie_digest not in repr(actor) and not hasattr(actor, "identity")
    assert not hasattr(actor, "session")
    with pytest.raises(FrozenInstanceError):
        actor.action = "inbox:read"
    with pytest.raises(FrozenInstanceError):
        actor.cookie_digest = "b" * 64


@pytest.mark.parametrize("action", [None, True, "messages:send", "inbox:unknown"],
                         ids=["none", "bool", "unrelated", "unknown"])
async def test_only_fixed_media_actions_are_accepted_before_identity_or_body(action):
    with pytest.raises(ValueError, match="^media_action_invalid$"):
        await ma.capture_media_actor(pure_request(), uuid4(), action=action)
    with pytest.raises(ValueError, match="^media_action_invalid$"):
        replace(pure_actor(), action=action)


@pytest.mark.parametrize("name,value,status,code", [
    (b"authorization", b"", 403, "cookie_session_required"),
    (b"x-workspace-id", b"00000000-0000-0000-0000-000000000000", 400, "workspace_required"),
    (b"origin", ORIGIN.encode(), 403, "origin_not_allowed"),
    (b"x-mp-bootstrap", b"1", 403, "bootstrap_header_required"),
    (b"x-csrf-token", b"synthetic", 403, "csrf_invalid"),
    (b"cookie", b"synthetic=1", 401, "session_invalid"),
    (b"sec-fetch-site", b"same-origin", 403, "origin_not_allowed"),
], ids=["authorization", "workspace", "origin", "bootstrap", "csrf", "cookie", "fetch-site"])
async def test_ambiguous_raw_headers_fail_before_identity_and_receive(monkeypatch, name, value, status, code):
    async def forbidden_identity(*args, **kwargs):
        raise AssertionError("ambiguous_header_must_not_enter_identity")
    monkeypatch.setattr(ma, "stream_cookie_user", forbidden_identity)
    # Some defaults already contain one occurrence; explicitly replace then add two.
    request = pure_request(remove=(name,), extra=[(name, value), (name.upper(), value)])
    with pytest.raises(HTTPException) as error:
        await ma.capture_media_actor(request, uuid4())
    assert (error.value.status_code, error.value.detail) == (status, code)


@pytest.mark.parametrize("name,length,code", [
    (b"x-workspace-id", 37, "workspace_required"), (b"origin", 2049, "origin_not_allowed"),
    (b"x-mp-bootstrap", 2, "bootstrap_header_required"), (b"x-csrf-token", 129, "csrf_invalid"),
    (b"cookie", 4097, "session_invalid"), (b"sec-fetch-site", 33, "origin_not_allowed"),
], ids=["workspace", "origin", "bootstrap", "csrf", "cookie", "fetch-site"])
async def test_relevant_header_sizes_are_bounded_before_identity(name, length, code):
    request = pure_request(remove=(name,), extra=[(name, b"X" * length)])
    with pytest.raises(HTTPException) as error:
        await ma.capture_media_actor(request, uuid4())
    assert error.value.detail == code


@pytest.mark.parametrize("values", [
    [ORIGIN.encode() + b"/synthetic", b"https://other.example/synthetic"],
    [ORIGIN.encode() + b"/" + b"X" * 2048],
    [ORIGIN.encode() + b"/synthetic\xff"],
    [ORIGIN.encode() + b"/synthetic\0"],
    [ORIGIN.encode() + b"/synthetic\r"],
    [ORIGIN.encode() + b"/synthetic\n"],
], ids=["duplicate", "oversize", "nonascii", "nul", "cr", "lf"])
async def test_ambiguous_or_invalid_referer_fallback_is_rejected_before_identity_and_body(monkeypatch, values):
    async def forbidden_identity(*args, **kwargs):
        raise AssertionError("invalid_referer_must_not_enter_identity")
    monkeypatch.setattr(ma, "stream_cookie_user", forbidden_identity)
    request = pure_request(remove=(b"origin", b"sec-fetch-site"),
                           extra=[(b"referer", value) for value in values])
    with pytest.raises(HTTPException) as error:
        await ma.capture_media_actor(request, uuid4())
    assert (error.value.status_code, error.value.detail) == (403, "origin_not_allowed")


async def test_valid_same_origin_referer_fallback_reaches_identity_without_receiving_body(monkeypatch):
    async def reached_identity(*args, **kwargs):
        raise HTTPException(401, "synthetic_identity_reached")
    monkeypatch.setattr(ma, "stream_cookie_user", reached_identity)
    request = pure_request(remove=(b"origin", b"sec-fetch-site"),
                           extra=[(b"referer", ORIGIN.encode() + b"/synthetic")])
    with pytest.raises(HTTPException) as error:
        await ma.capture_media_actor(request, uuid4())
    assert (error.value.status_code, error.value.detail) == (401, "synthetic_identity_reached")


@pytest.mark.parametrize("action", ["inbox:write", "inbox:manage"])
@pytest.mark.parametrize("method", ["GET", "HEAD", "OPTIONS"])
async def test_safe_method_cannot_authorize_a_write_action(action, method):
    with pytest.raises(HTTPException) as error:
        await ma.capture_media_actor(pure_request(method=method), uuid4(), action=action)
    assert (error.value.status_code, error.value.detail) == (403, "action_not_allowed")


async def test_capture_deadline_includes_identity_wait_and_does_not_receive(monkeypatch):
    async def blocked_identity(*args, **kwargs):
        await asyncio.Event().wait()
    monkeypatch.setattr(ma, "stream_cookie_user", blocked_identity)
    monkeypatch.setattr(ma, "AUTHORITY_SECONDS", 0.01)
    with pytest.raises(HTTPException) as error:
        await asyncio.wait_for(ma.capture_media_actor(pure_request(), uuid4()), 0.5)
    assert (error.value.status_code, error.value.detail) == (503, "media_authority_unavailable")


@pytest.mark.parametrize("action,owner,method", [
    ("inbox:read", False, "GET"), ("inbox:write", False, "PUT"), ("inbox:manage", True, "DELETE"),
    ("inbox:read", False, "POST"),
], ids=["operator-read", "operator-write", "owner-manage", "read-authorized-post"])
async def test_scoped_actor_and_final_gates_never_touch_idle_or_hold_sql_through_io(control_case, action, owner, method):
    case = control_case
    request = altered_request(request_for(case, case.owner if owner else case.operators[0], method=method))
    actor = await ma.capture_media_actor(request, case.conversation_id, action=action)
    before = await session_row(case, actor.session_id)
    assert (actor.tenant_id, actor.account_id, actor.conversation_id) == (
        case.tenant, case.account_id, case.conversation_id)
    assert actor.action == action and actor.cookie_digest not in repr(actor)
    async with ma.media_scope(request, actor) as ctx:
        assert ctx.actor is actor and ctx.conversation["id"] == case.conversation_id
        now = await ma.final_media_gate(request, ctx)
        assert now >= actor.authenticated_at
    assert await session_row(case, actor.session_id) == before
    assert case.base.engine.pool.checkedout() == 0 and case.engine.pool.checkedout() == 0
    # Simulated I/O boundary can independently take both domain and IAM locks.
    async with asyncio.timeout(1), tenant_session(case.base.engine, case.tenant) as other:
        await other.execute(select(m.accounts.c.id).where(m.accounts.c.id == actor.account_id)
                            .with_for_update(key_share=True))
        await other.execute(select(m.memberships.c.id).where(m.memberships.c.id == actor.membership_id)
                            .with_for_update())
    with pytest.raises(ValueError, match="^media_scope_closed$"):
        await ma.final_media_gate(request, ctx)


@pytest.mark.parametrize("role", ["developer", "billing_viewer"])
async def test_non_inbox_roles_cannot_capture_a_parent(control_case, role):
    case = control_case
    async with case.base.admin.begin() as connection:
        await connection.execute(update(m.memberships).where(m.memberships.c.id == case.operator_memberships[0])
                                 .values(role=role))
    with pytest.raises(HTTPException) as error:
        await ma.capture_media_actor(request_for(case, case.operators[0]), case.conversation_id)
    assert (error.value.status_code, error.value.detail) == (403, "action_not_allowed")


async def test_operator_cannot_capture_manage_and_read_post_still_requires_csrf(control_case):
    case = control_case
    request = request_for(case, case.operators[0], method="POST")
    with pytest.raises(HTTPException) as error:
        await ma.capture_media_actor(request, case.conversation_id, action="inbox:manage")
    assert (error.value.status_code, error.value.detail) == (403, "action_not_allowed")
    invalid = altered_request(request, remove=(b"x-csrf-token",), extra=[(b"x-csrf-token", b"invalid")])
    with pytest.raises(HTTPException) as error:
        await ma.capture_media_actor(invalid, case.conversation_id, action="inbox:read")
    assert (error.value.status_code, error.value.detail) == (403, "csrf_invalid")


async def test_foreign_scope_unknown_parent_and_other_workspace_are_indistinguishable(control_case):
    case = control_case
    request = request_for(case, case.operators[0])
    async with case.base.admin.begin() as connection:
        await connection.execute(update(m.memberships).where(m.memberships.c.id == case.operator_memberships[0])
                                 .values(account_ids=[]))
    for parent in (case.conversation_id, uuid4()):
        with pytest.raises(HTTPException) as error:
            await ma.capture_media_actor(request, parent)
        assert (error.value.status_code, error.value.detail) == (404, "not_found")
    foreign = altered_request(request, remove=(b"x-workspace-id",),
        extra=[(b"x-workspace-id", case.base.b["tenant_id"].encode())])
    with pytest.raises(HTTPException) as error:
        await ma.capture_media_actor(foreign, case.conversation_id)
    assert (error.value.status_code, error.value.detail) == (404, "not_found")


@pytest.mark.parametrize("status", ["deleting", "deleted"])
async def test_unavailable_account_is_not_exposed_at_capture(control_case, status):
    case = control_case
    async with case.base.admin.begin() as connection:
        await connection.execute(update(m.accounts).where(m.accounts.c.id == case.account_id).values(status=status))
    with pytest.raises(HTTPException) as error:
        await ma.capture_media_actor(request_for(case), case.conversation_id)
    assert (error.value.status_code, error.value.detail) == (404, "not_found")


async def test_new_cookie_cannot_replace_original_actor_even_for_same_user(control_case):
    case, client = control_case, control_case.operators[0]
    actor = await ma.capture_media_actor(request_for(case, client), case.conversation_id)
    await case.login(client, case.operator_emails[0])
    with pytest.raises(HTTPException) as error:
        await enter_scope(request_for(case, client), actor)
    assert (error.value.status_code, error.value.detail) == (401, "session_invalid")


async def test_owner_requires_current_verified_mfa_even_with_unchanged_generation(control_case):
    case = control_case
    request = request_for(case, method="PUT")
    actor = await ma.capture_media_actor(request, case.conversation_id, action="inbox:write")
    async with ma.media_scope(request, actor) as ctx:
        async with case.engine.begin() as connection:
            await connection.execute(update(im.sessions).where(im.sessions.c.id == actor.session_id)
                                     .values(mfa_verified=False))
        with pytest.raises(HTTPException) as error:
            await ma.final_media_gate(request, ctx)
        assert (error.value.status_code, error.value.detail) == (403, "mfa_required")


@pytest.mark.parametrize("change", ["member_revoked", "member_reactivated", "session_revoked"])
async def test_account_wait_rechecks_exact_original_before_scope_yields(control_case, monkeypatch, change):
    case = control_case
    request = request_for(case, case.operators[0], method="PUT")
    actor = await ma.capture_media_actor(request, case.conversation_id, action="inbox:write")
    waiting, backend = observe_session_lock(monkeypatch, m.accounts.name)
    entered, pending = asyncio.Event(), None
    try:
        async with tenant_session(case.base.engine, case.tenant) as blocker:
            blocker_pid = await blocker.scalar(text("SELECT pg_backend_pid()"))
            await blocker.execute(select(m.accounts.c.id).where(m.accounts.c.id == case.account_id)
                                  .with_for_update(key_share=True))
            pending = asyncio.create_task(sender(enter_scope(request, actor, entered)))
            await wait_for_owned_lock(case.base.admin, waiting, backend, blocker_pid)
            async with case.base.admin.begin() as revoker:
                if change == "session_revoked":
                    await revoker.execute(update(im.sessions).where(im.sessions.c.id == actor.session_id)
                                          .values(revoked_at=utcnow()))
                else:
                    await revoker.execute(update(m.memberships).where(m.memberships.c.id == actor.membership_id)
                                          .values(revoked_at=utcnow()))
                    if change == "member_reactivated":
                        await revoker.execute(update(m.memberships).where(m.memberships.c.id == actor.membership_id)
                                              .values(revoked_at=None))
            await blocker.commit()
        with pytest.raises(HTTPException) as error:
            await asyncio.wait_for(pending, 3)
        assert error.value.status_code == (401 if change == "session_revoked" else 404)
        assert not entered.is_set()
    finally:
        if pending is not None:
            await drain(pending)


async def test_identity_generation_change_during_membership_wait_is_rechecked_before_yield(control_case, monkeypatch):
    case = control_case
    request = request_for(case, case.operators[0], method="PUT")
    actor = await ma.capture_media_actor(request, case.conversation_id, action="inbox:write")
    waiting, backend = observe_session_lock(monkeypatch, m.memberships.name)
    pending = None
    try:
        async with case.base.admin.begin() as blocker:
            blocker_pid = await blocker.scalar(text("SELECT pg_backend_pid()"))
            await blocker.execute(select(m.memberships.c.id).where(m.memberships.c.id == actor.membership_id)
                                  .with_for_update())
            pending = asyncio.create_task(sender(enter_scope(request, actor)))
            await wait_for_owned_lock(case.base.admin, waiting, backend, blocker_pid)
            async with case.engine.begin() as revoker:
                await revoker.execute(update(im.credentials).where(im.credentials.c.user_id == actor.user_id)
                                      .values(mfa_generation=im.credentials.c.mfa_generation + 1))
        with pytest.raises(HTTPException) as error:
            await asyncio.wait_for(pending, 3)
        assert (error.value.status_code, error.value.detail) == (401, "session_invalid")
    finally:
        if pending is not None:
            await drain(pending)


@pytest.mark.parametrize("change", ["revocation", "absolute_expiry", "inactivity",
                                  "mfa_generation", "recovery_generation"])
async def test_final_gate_revalidates_original_after_actual_identity_lock_wait(control_case, monkeypatch, change):
    case = control_case
    request = request_for(case, case.operators[0], method="PUT")
    actor = await ma.capture_media_actor(request, case.conversation_id, action="inbox:write")
    table = "user_credentials" if change.endswith("generation") else "user_sessions"
    waiting, backend = observe_identity_lock(monkeypatch, table)
    pending = None
    try:
        async with ma.media_scope(request, actor) as ctx:
            async with case.engine.begin() as blocker:
                blocker_pid = await blocker.scalar(text("SELECT pg_backend_pid()"))
                now = await blocker.scalar(select(func.clock_timestamp()))
                if change.endswith("generation"):
                    await blocker.execute(update(im.credentials).where(im.credentials.c.user_id == actor.user_id)
                        .values(**{change: getattr(im.credentials.c, change) + 1}))
                else:
                    values = {"revoked_at": now} if change == "revocation" else (
                        {"expires_at": now - timedelta(seconds=1)} if change == "absolute_expiry" else
                        {"last_seen_at": now - timedelta(minutes=31)})
                    await blocker.execute(update(im.sessions).where(im.sessions.c.id == actor.session_id).values(**values))
                pending = asyncio.create_task(sender(ma.final_media_gate(request, ctx)))
                await wait_for_owned_lock(case.base.admin, waiting, backend, blocker_pid)
            with pytest.raises(HTTPException) as error:
                await asyncio.wait_for(pending, 3)
            assert (error.value.status_code, error.value.detail) == (401, "session_invalid")
    finally:
        if pending is not None:
            await drain(pending)


async def test_final_gate_does_not_fall_back_to_read_permission(control_case, monkeypatch):
    case = control_case
    request = request_for(case, case.operators[0], method="PUT")
    actor = await ma.capture_media_actor(request, case.conversation_id, action="inbox:write")
    async with ma.media_scope(request, actor) as ctx:
        monkeypatch.setitem(ROLE_ACTIONS, "operator", ROLE_ACTIONS["operator"] - {"inbox:write"})
        assert "inbox:read" in ROLE_ACTIONS["operator"]
        with pytest.raises(HTTPException) as error:
            await ma.final_media_gate(request, ctx)
        assert (error.value.status_code, error.value.detail) == (403, "action_not_allowed")


async def test_deadline_uses_db_clock_after_deferred_checks_and_identity_wait(control_case, monkeypatch):
    case = control_case
    request = request_for(case, case.operators[0], method="PUT")
    actor = await ma.capture_media_actor(request, case.conversation_id, action="inbox:write")
    waiting, backend = observe_identity_lock(monkeypatch, "user_credentials")
    pending = None
    try:
        async with ma.media_scope(request, actor) as ctx:
            async with case.engine.begin() as blocker:
                blocker_pid = await blocker.scalar(text("SELECT pg_backend_pid()"))
                await blocker.execute(select(im.credentials.c.user_id).where(im.credentials.c.user_id == actor.user_id)
                                      .with_for_update())
                deadline = await blocker.scalar(select(func.clock_timestamp())) + timedelta(milliseconds=200)
                pending = asyncio.create_task(sender(ma.final_media_gate(request, ctx, deadline=deadline)))
                await wait_for_owned_lock(case.base.admin, waiting, backend, blocker_pid)
                async with asyncio.timeout(1), case.base.admin.connect() as clock:
                    while await clock.scalar(select(func.clock_timestamp())) < deadline:
                        await asyncio.sleep(0.005)
            with pytest.raises(HTTPException) as error:
                await asyncio.wait_for(pending, 3)
            assert (error.value.status_code, error.value.detail) == (410, "media_authority_expired")
    finally:
        if pending is not None:
            await drain(pending)


async def test_expired_final_deadline_rolls_back_and_commit_finishes_scope(control_case):
    case = control_case
    request = request_for(case, case.operators[0], method="PUT")
    actor = await ma.capture_media_actor(request, case.conversation_id, action="inbox:write")
    rejected, accepted = uuid4(), uuid4()
    with pytest.raises(HTTPException) as error:
        async with ma.media_scope(request, actor) as ctx:
            await ctx.session.execute(insert(m.audit).values(id=rejected, tenant_id=case.tenant,
                actor_user_id=actor.user_id, action="synthetic.media.authority.rejected"))
            await ma.final_media_gate(request, ctx, deadline=ctx.now - timedelta(microseconds=1), commit=True)
    assert (error.value.status_code, error.value.detail) == (410, "media_authority_expired")
    async with ma.media_scope(request, actor) as ctx:
        await ctx.session.execute(insert(m.audit).values(id=accepted, tenant_id=case.tenant,
            actor_user_id=actor.user_id, action="synthetic.media.authority.accepted"))
        await ma.final_media_gate(request, ctx, deadline=ctx.now + timedelta(seconds=10), commit=True)
        with pytest.raises(ValueError, match="^media_scope_closed$"):
            await ma.final_media_gate(request, ctx)
    async with tenant_session(case.base.engine, case.tenant) as session:
        ids = set((await session.execute(select(m.audit.c.id).where(m.audit.c.id.in_([rejected, accepted])))).scalars())
    assert ids == {accepted}


async def test_cancellation_during_owned_account_wait_releases_all_sql(control_case, monkeypatch):
    case = control_case
    request = request_for(case, case.operators[0], method="PUT")
    actor = await ma.capture_media_actor(request, case.conversation_id, action="inbox:write")
    waiting, backend = observe_session_lock(monkeypatch, m.accounts.name)
    pending = None
    try:
        async with tenant_session(case.base.engine, case.tenant) as blocker:
            blocker_pid = await blocker.scalar(text("SELECT pg_backend_pid()"))
            await blocker.execute(select(m.accounts.c.id).where(m.accounts.c.id == case.account_id)
                                  .with_for_update(key_share=True))
            pending = asyncio.create_task(sender(enter_scope(request, actor)))
            await wait_for_owned_lock(case.base.admin, waiting, backend, blocker_pid)
            pending.cancel()
            with pytest.raises(asyncio.CancelledError):
                await asyncio.wait_for(pending, 1)
        assert case.base.engine.pool.checkedout() == 0 and case.engine.pool.checkedout() == 0
        assert await enter_scope(request, actor)
    finally:
        if pending is not None:
            await drain(pending)
