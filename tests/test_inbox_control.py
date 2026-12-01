"""Conversation control tests; durable/race evidence requires real PostgreSQL."""
import asyncio
from types import SimpleNamespace
from uuid import UUID, uuid4

import httpx
import pytest
from fastapi import HTTPException
from pydantic import ValidationError
from sqlalchemy import func, insert, select, text, update
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncSession

from messenger_platform_api import conversation_models as cm, models as m
from messenger_platform_api.db import tenant_session
from messenger_platform_api.inbox_control import (
    AssignRequest, ControlActor, ControlRequest, StatusRequest, control_actions, control_request_hash, control_values,
)
from messenger_platform_api.inbox import conversation_view
from messenger_platform_api.main import create_app
from messenger_platform_api.permissions import KEY_ACTIONS, ROLE_ACTIONS
from messenger_platform_api.security import utcnow
from test_identity import identity_case as _identity_fixture, ORIGIN
from test_postgres import db_case as _database_fixture
from test_send_authorization_races import drain, observe_sender_lock, sender, wait_for_owned_lock

identity_case = _identity_fixture
db_case = _database_fixture


def pure_case(role="operator", *, assignee="self", mode="shared", status="open"):
    account, membership = uuid4(), uuid4()
    member = {"id": membership, "user_id": uuid4(), "role": role, "all_accounts": False,
              "account_ids": [account], "revoked_at": None}
    auth = SimpleNamespace(key_id=None, role=role, membership_id=membership, account_ids=[account])
    conversation = {"account_id": account, "assignee_membership_id": membership if assignee == "self" else
                    (uuid4() if assignee == "other" else None), "control_mode": mode, "status": status}
    return auth, conversation, member


@pytest.mark.parametrize("value", [True, False, "1", 0, -1, 2**63-1])
def test_control_version_requires_bounded_strict_positive_integer(value):
    with pytest.raises(ValidationError):
        ControlRequest(expected_control_version=value)


def test_control_requests_reject_extra_actor_scope_and_invented_status():
    with pytest.raises(ValidationError):
        ControlRequest(expected_control_version=1, actor_user_id=str(uuid4()))
    with pytest.raises(ValidationError):
        AssignRequest(expected_control_version=1)
    with pytest.raises(ValidationError):
        StatusRequest(expected_control_version=1, status="snoozed")


@pytest.mark.parametrize("role", ["owner", "admin", "supervisor", "operator", "developer", "billing_viewer"])
def test_inbox_permissions_do_not_expand_key_control_or_developer_transcript(role):
    can_read = role in {"owner", "admin", "supervisor", "operator"}
    assert ("conversations:read" in ROLE_ACTIONS[role]) == can_read
    assert ("contacts:read" in ROLE_ACTIONS[role]) == can_read
    assert ("conversations:claim" in ROLE_ACTIONS[role]) == can_read
    assert ("conversations:assign" in ROLE_ACTIONS[role]) == (role in {"owner", "admin", "supervisor"})
    assert not any(action.startswith("conversations:") or action == "contacts:read" for action in KEY_ACTIONS)


@pytest.mark.parametrize("role", ["owner", "admin", "supervisor", "operator"])
def test_control_actions_claim_self_release_manual_and_status_tokens(role):
    auth, conversation, member = pure_case(role, assignee=None)
    actions = control_actions(auth, conversation, member)
    assert "claim" in actions and "takeover" not in actions and "release" not in actions
    assert ("assign" in actions) == (role != "operator")
    conversation["assignee_membership_id"] = member["id"]
    actions = control_actions(auth, conversation, member)
    assert {"release", "takeover", "resolve"} <= set(actions) and "claim" not in actions
    conversation.update(control_mode="manual", status="resolved")
    actions = control_actions(auth, conversation, member)
    assert {"release", "resume_automation", "reopen"} <= set(actions) and "takeover" not in actions


@pytest.mark.parametrize("kind", ["key", "developer", "billing", "scope", "revoked", "unknown_member"])
def test_control_actions_are_hidden_without_cookie_role_scope_and_membership(kind):
    auth, conversation, member = pure_case()
    if kind == "key":
        auth.key_id = uuid4()
    elif kind in ("developer", "billing"):
        member["role"] = "developer" if kind == "developer" else "billing_viewer"
    elif kind == "scope":
        member["account_ids"] = []
    elif kind == "revoked":
        member["revoked_at"] = utcnow()
    else:
        auth.membership_id = None
        member = None
    assert control_actions(auth, conversation, member) == []


@pytest.mark.parametrize("action", ["release", "takeover", "resume-automation", "status"])
def test_operator_cannot_control_another_assignee(action):
    _, conversation, member = pure_case(assignee="other")
    body = StatusRequest(expected_control_version=1, status="resolved") if action == "status" else ControlRequest(
        expected_control_version=1)
    with pytest.raises(HTTPException) as error:
        control_values(action, body, conversation, member)
    assert error.value.status_code == 409 and error.value.detail == "ownership_conflict"


def test_manager_override_is_explicit_assignment_and_cannot_take_over_another_assignee():
    _, conversation, member = pure_case("supervisor", assignee="other", mode="manual")
    with pytest.raises(HTTPException):
        control_values("takeover", ControlRequest(expected_control_version=1), conversation, member)
    assert control_values("assign", AssignRequest(expected_control_version=1, assignee_membership_id=None),
                          conversation, member) == {"assignee_membership_id": None}
    assert control_values("resume-automation", ControlRequest(expected_control_version=1), conversation, member) == {
        "control_mode": "shared"}
    assert conversation["control_mode"] == "manual"  # transition does not mutate the source/evidence.


@pytest.mark.parametrize("invalid", ["missing", "scope", "revoked", "developer", "billing"])
def test_assignment_requires_live_scoped_transcript_and_send_membership(invalid):
    _, conversation, member = pure_case("admin", assignee=None)
    target = {**member, "id": uuid4(), "role": "operator"}
    if invalid == "missing":
        target = None
    elif invalid == "scope":
        target["account_ids"] = []
    elif invalid == "revoked":
        target["revoked_at"] = utcnow()
    else:
        target["role"] = "developer" if invalid == "developer" else "billing_viewer"
    body = AssignRequest(expected_control_version=1, assignee_membership_id=uuid4())
    with pytest.raises(HTTPException) as error:
        control_values("assign", body, conversation, member, target)
    assert error.value.status_code == 404


def test_control_hash_binds_actor_action_intent_but_survives_new_session():
    actor = ControlActor(uuid4(), uuid4(), uuid4(), uuid4())
    body = ControlRequest(expected_control_version=1)
    hashed = control_request_hash("claim", body, actor)
    assert len(hashed) == 64
    assert control_request_hash("claim", body, ControlActor(actor.tenant_id, actor.user_id, uuid4(), actor.membership_id)) == hashed
    assert control_request_hash("release", body, actor) != hashed
    assert control_request_hash("claim", ControlRequest(expected_control_version=2), actor) != hashed
    assert control_request_hash("claim", body, ControlActor(actor.tenant_id, uuid4(), actor.session_id, actor.membership_id)) != hashed


def test_key_thread_summary_does_not_advertise_cookie_only_reply_endpoint():
    auth, conversation, _ = pure_case("admin", assignee=None)
    auth.key_id, auth.actions = uuid4(), ["messages:read", "messages:send"]
    conversation.update(id=uuid4(), destination_kind="chat", destination_id="synthetic-contract",
        primary_contact_id=None, control_version=1, last_live_sequence=0, last_activity_at=None,
        created_at=utcnow(), synthetic=True)
    assert conversation_view(conversation, auth)["allowed_actions"] == []


@pytest.fixture
async def control_case(identity_case):
    case = identity_case
    case.owner = case.client
    await case.login(case.owner, await case.register(case.owner))
    await case.mfa(case.owner)
    case.tenant = UUID(await case.workspace(case.owner))
    case.account_id = UUID(await case.account(case.owner))
    case.conversation_id = uuid4()
    async with tenant_session(case.base.engine, case.tenant) as session:
        await session.execute(insert(cm.conversations).values(id=case.conversation_id, tenant_id=case.tenant,
            account_id=case.account_id, destination_kind="chat", destination_id="synthetic-control-thread", synthetic=True))
        case.owner_membership = await session.scalar(select(m.memberships.c.id).where(m.memberships.c.user_id == case.users[-1]))
    case.operators, case.operator_memberships, case.operator_emails = [], [], []
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=case.owner._transport.app), base_url=ORIGIN,
        headers={"Origin": ORIGIN}) as first, httpx.AsyncClient(
        transport=httpx.ASGITransport(app=case.owner._transport.app), base_url=ORIGIN,
        headers={"Origin": ORIGIN}) as second:
        for client in (first, second):
            email = await case.register(client)
            await case.login(client, email)
            membership = uuid4()
            async with case.base.admin.begin() as connection:
                await connection.execute(insert(m.memberships).values(id=membership, tenant_id=case.tenant,
                    user_id=case.users[-1], role="operator", all_accounts=False, account_ids=[case.account_id]))
            client.headers["X-Workspace-ID"] = str(case.tenant)
            case.operators.append(client)
            case.operator_memberships.append(membership)
            case.operator_emails.append(email)
        yield case


async def control(case, client, action, version=1, *, key=None, **values):
    route = f"/v1/conversations/{case.conversation_id}/{action}"
    send = client.patch if action == "status" else client.post
    return await send(route, headers={"Idempotency-Key": key or f"synthetic-{uuid4().hex}"},
                      json={"expected_control_version": version, **values})


async def control_snapshot(case):
    async with tenant_session(case.base.engine, case.tenant) as session:
        conversation = dict((await session.execute(select(cm.conversations).where(
            cm.conversations.c.id == case.conversation_id))).mappings().one())
        changes = [dict(row) for row in (await session.execute(select(cm.changes).where(
            cm.changes.c.conversation_id == case.conversation_id).order_by(cm.changes.c.control_version))).mappings()]
        audits = [dict(row) for row in (await session.execute(select(m.audit).where(
            m.audit.c.object_id == case.conversation_id).order_by(m.audit.c.id))).mappings()]
        counts = {table.name: await session.scalar(select(func.count()).select_from(table).where(
            table.c.account_id == case.account_id)) for table in (m.messages, m.outbox, m.usage)}
        return conversation, changes, audits, counts


async def test_two_operators_claim_one_version_and_replay_without_second_change(control_case):
    case = control_case
    keys = ["operator-first-claim", "operator-second-claim"]
    responses = await asyncio.gather(*(control(case, client, "claim", key=keys[index])
                                      for index, client in enumerate(case.operators)))
    assert sorted(response.status_code for response in responses) == [200, 409]
    index = next(index for index, response in enumerate(responses) if response.status_code == 200)
    winner, loser = case.operators[index], case.operators[1-index]
    assert responses[1-index].json()["error"]["code"] == "ownership_conflict"
    accepted = responses[index].json()
    row, changes, audits, counts = await control_snapshot(case)
    assert row["control_version"] == 2 and row["assignee_membership_id"] == case.operator_memberships[index]
    assert len(changes) == len(audits) == 1 and changes[0]["response_snapshot"] == accepted
    assert set(counts.values()) == {0}
    replay = await control(case, winner, "claim", key=keys[index])
    assert replay.status_code == 200 and replay.json() == accepted
    conflict = await control(case, loser, "claim", key=keys[index])
    assert conflict.status_code == 409 and conflict.json()["error"]["code"] == "idempotency_conflict"
    changed = await control(case, winner, "claim", version=2, key=keys[index])
    assert changed.status_code == 409 and changed.json()["error"]["code"] == "idempotency_conflict"
    assert await control_snapshot(case) == (row, changes, audits, counts)


async def test_durable_control_flow_restart_and_old_snapshot_replay(control_case):
    case, operator = control_case, control_case.operators[0]
    first = await control(case, operator, "claim", key="durable-claim")
    assert first.status_code == 200
    takeover = await control(case, operator, "takeover", version=2)
    assert takeover.status_code == 200 and takeover.json()["conversation"]["control_mode"] == "manual"
    resolved = await control(case, operator, "status", version=3, status="resolved")
    assert resolved.status_code == 200
    resumed = await control(case, operator, "resume-automation", version=4)
    assert resumed.status_code == 200 and resumed.json()["conversation"]["status"] == "resolved"
    released = await control(case, operator, "release", version=5)
    assert released.status_code == 200
    row, changes, audits, counts = await control_snapshot(case)
    assert (row["control_version"], row["assignee_membership_id"], row["control_mode"], row["status"]) == (
        6, None, "shared", "resolved")
    assert [change["control_version"] for change in changes] == [2, 3, 4, 5, 6]
    assert [change["action"] for change in changes] == ["claim", "takeover", "status", "resume_automation", "release"]
    assert len(audits) == 5 and set(counts.values()) == {0}
    restarted_app = create_app(case.settings, case.base.engine, case.engine)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=restarted_app), base_url=ORIGIN,
        headers=dict(operator.headers), cookies=operator.cookies) as restarted:
        replay = await control(case, restarted, "claim", key="durable-claim")
        assert replay.status_code == 200 and replay.json() == first.json()
    # A newly authenticated session recovers the same committed user's result.
    await case.login(operator, case.operator_emails[0])
    replay = await control(case, operator, "claim", key="durable-claim")
    assert replay.status_code == 200 and replay.json() == first.json()
    assert await control_snapshot(case) == (row, changes, audits, counts)


async def test_manager_assignment_is_explicit_and_manual_mode_survives_release(control_case):
    case = control_case
    assigned = await control(case, case.owner, "assign", assignee_membership_id=str(case.operator_memberships[1]))
    assert assigned.status_code == 200
    foreign = await control(case, case.operators[0], "takeover", version=2)
    assert foreign.status_code == 409
    taken = await control(case, case.operators[1], "takeover", version=2)
    assert taken.status_code == 200
    owner_shortcut = await control(case, case.owner, "release", version=3)
    assert owner_shortcut.status_code == 409
    cleared = await control(case, case.owner, "assign", version=3, assignee_membership_id=None)
    assert cleared.status_code == 200
    assert cleared.json()["conversation"]["assignee_membership_id"] is None
    assert cleared.json()["conversation"]["control_mode"] == "manual"
    resumed = await control(case, case.owner, "resume-automation", version=4)
    assert resumed.status_code == 200


async def test_scoped_assignee_dropdown_does_not_expose_identity_or_membership_management(control_case):
    case = control_case
    route = f"/v1/accounts/{case.account_id}/inbox-assignees"
    response = await case.owner.get(route)
    assert response.status_code == 200
    data = response.json()
    assert not data["has_more"]
    assert {item["membership_id"] for item in data["items"]} == {
        str(case.owner_membership), *(str(value) for value in case.operator_memberships)}
    assert all(set(item) == {"membership_id", "user_id", "role"} for item in data["items"])
    assert "email" not in response.text and "verifier" not in response.text
    assert (await case.operators[0].get(route)).status_code == 403
    async with tenant_session(case.base.engine, case.tenant) as session:
        await session.execute(update(m.memberships).where(m.memberships.c.id == case.operator_memberships[1])
            .values(account_ids=[]))
    response = await case.owner.get(route)
    assert response.status_code == 200
    assert str(case.operator_memberships[1]) not in response.text
    assert (await case.owner.get(f"/v1/accounts/{case.base.b['account_id']}/inbox-assignees")).status_code == 404


async def test_semantic_noop_still_has_distinct_durable_control_version(control_case):
    case = control_case
    first = await control(case, case.owner, "status", status="open", key="noop-first")
    assert first.status_code == 200 and first.json()["conversation"]["control_version"] == 2
    second = await control(case, case.owner, "status", version=2, status="open", key="noop-second")
    assert second.status_code == 200 and second.json()["conversation"]["control_version"] == 3
    row, changes, audits, _ = await control_snapshot(case)
    assert row["status"] == "open" and len(changes) == len(audits) == 2
    assert all(change["old_status"] == change["new_status"] == "open" for change in changes)


async def test_control_http_intent_validation_precedes_durable_changes(control_case):
    case = control_case
    before = await control_snapshot(case)
    route = f"/v1/conversations/{case.conversation_id}/claim"
    missing = await case.operators[0].post(route, json={"expected_control_version": 1})
    assert missing.status_code == 400 and missing.json()["error"]["code"] == "idempotency_key_required"
    too_long = await case.operators[0].post(route, headers={"Idempotency-Key": "x"*129},
        json={"expected_control_version": 1})
    assert too_long.status_code == 400
    invalid = await case.operators[0].post(route, headers={"Idempotency-Key": "invalid-intent"},
        json={"expected_control_version": True})
    assert invalid.status_code == 422
    assert await control_snapshot(case) == before


@pytest.mark.parametrize("invalid", ["scope", "revoked", "developer", "billing", "foreign"])
async def test_assignment_rejects_ineligible_target_without_mutation(control_case, invalid):
    case, target = control_case, control_case.operator_memberships[1]
    if invalid == "foreign":
        async with tenant_session(case.base.engine, UUID(case.base.b["tenant_id"])) as session:
            target = await session.scalar(select(m.memberships.c.id))
    else:
        values = {"account_ids": []} if invalid == "scope" else {"revoked_at": utcnow()} if invalid == "revoked" else {
            "role": "developer" if invalid == "developer" else "billing_viewer"}
        async with tenant_session(case.base.engine, case.tenant) as session:
            await session.execute(update(m.memberships).where(m.memberships.c.id == target).values(**values))
    before = await control_snapshot(case)
    response = await control(case, case.owner, "assign", assignee_membership_id=str(target))
    assert response.status_code == 404
    assert await control_snapshot(case) == before


async def test_key_csrf_scope_and_developer_cannot_control(control_case):
    case = control_case
    key = await case.owner.post("/v1/api-keys", json={"label": "Synthetic control denial", "account_ids": [str(case.account_id)],
        "actions": ["messages:send", "messages:read", "accounts:read"]})
    assert key.status_code == 201
    before = await control_snapshot(case)
    response = await case.owner.post(f"/v1/conversations/{case.conversation_id}/claim", headers={
        "Authorization": "Bearer "+key.json()["secret"], "Idempotency-Key": "key-cannot-claim"},
        json={"expected_control_version": 1})
    assert response.status_code == 403 and response.json()["error"]["code"] == "user_session_required"
    csrf = await case.operators[0].post(f"/v1/conversations/{case.conversation_id}/claim",
        headers={"X-CSRF-Token": "incorrect", "Idempotency-Key": "bad-csrf"}, json={"expected_control_version": 1})
    assert csrf.status_code == 403
    async with tenant_session(case.base.engine, case.tenant) as session:
        await session.execute(update(m.memberships).where(m.memberships.c.id == case.operator_memberships[0])
            .values(role="developer"))
        await session.execute(update(m.memberships).where(m.memberships.c.id == case.operator_memberships[1])
            .values(account_ids=[]))
    assert (await control(case, case.operators[0], "claim")).status_code == 403
    assert (await control(case, case.operators[1], "claim")).status_code == 404
    assert await control_snapshot(case) == before


@pytest.mark.parametrize("revocation", ["scope", "role", "membership", "logout", "target_scope"])
async def test_control_revalidates_actor_and_target_after_real_account_wait(control_case, monkeypatch, revocation):
    case = control_case
    waiting, backend = observe_sender_lock(monkeypatch, "account")
    before, pending = await control_snapshot(case), None
    target_race = revocation == "target_scope"
    client = case.owner if target_race else case.operators[0]
    action, extra = ("assign", {"assignee_membership_id": str(case.operator_memberships[1])}) if target_race else ("claim", {})
    try:
        async with tenant_session(case.base.engine, case.tenant) as blocker:
            blocker_pid = await blocker.scalar(text("SELECT pg_backend_pid()"))
            await blocker.execute(select(m.accounts).where(m.accounts.c.id == case.account_id).with_for_update())
            pending = asyncio.create_task(sender(control(case, client, action, key="control-wait", **extra)))
            await wait_for_owned_lock(case.base.admin, waiting, backend, blocker_pid)
            if revocation == "logout":
                assert (await client.post("/v1/auth/logout")).status_code == 204
            else:
                membership = case.operator_memberships[1] if target_race else case.operator_memberships[0]
                values = {"role": "developer"} if revocation == "role" else {"revoked_at": utcnow()} if revocation == "membership" else {
                    "account_ids": []}
                async with tenant_session(case.base.engine, case.tenant) as session:
                    await session.execute(update(m.memberships).where(m.memberships.c.id == membership).values(**values))
        response = await asyncio.wait_for(pending, 5)
        assert response.status_code in (401, 403, 404)
        assert await control_snapshot(case) == before
    finally:
        if pending:
            await drain(pending)


async def test_journal_failure_rolls_back_control_before_response(control_case, monkeypatch):
    case = control_case
    before, execute = await control_snapshot(case), AsyncSession.execute

    async def fail_journal(session, statement, *args, **kwargs):
        if str(statement).startswith("INSERT INTO conversation_changes "):
            return await execute(session, text("SELECT 1/0"))
        return await execute(session, statement, *args, **kwargs)

    monkeypatch.setattr(AsyncSession, "execute", fail_journal)
    response = await control(case, case.operators[0], "claim")
    assert response.status_code == 503 and response.json()["error"]["code"] == "storage_unavailable"
    assert await control_snapshot(case) == before


async def test_logout_during_audit_wait_rolls_back_journal_and_control(control_case, monkeypatch):
    case = control_case
    before, execute = await control_snapshot(case), AsyncSession.execute
    reached, resume = asyncio.Event(), asyncio.Event()

    async def pause_after_audit(session, statement, *args, **kwargs):
        result = await execute(session, statement, *args, **kwargs)
        if str(statement).startswith("INSERT INTO audit_log "):
            reached.set()
            await resume.wait()
        return result

    monkeypatch.setattr(AsyncSession, "execute", pause_after_audit)
    task = asyncio.create_task(control(case, case.operators[0], "claim", key="audit-wait"))
    try:
        await asyncio.wait_for(reached.wait(), 5)
        assert (await case.operators[0].post("/v1/auth/logout")).status_code == 204
        resume.set()
        response = await asyncio.wait_for(task, 5)
        assert response.status_code == 401
        assert await control_snapshot(case) == before
    finally:
        resume.set()
        await drain(task)


async def test_journal_is_append_only_and_conversation_scope_fk_cannot_assign_foreign_member(control_case):
    case = control_case
    assert (await control(case, case.operators[0], "claim")).status_code == 200
    async with tenant_session(case.base.engine, case.tenant) as session:
        assert await session.scalar(text("SELECT relrowsecurity AND relforcerowsecurity FROM pg_class WHERE relname='conversation_changes'"))
    for mutation in (cm.changes.update().values(action="status"), cm.changes.delete()):
        with pytest.raises(DBAPIError):
            async with tenant_session(case.base.engine, case.tenant) as session:
                await session.execute(mutation)
    async with tenant_session(case.base.engine, UUID(case.base.b["tenant_id"])) as session:
        foreign_member = await session.scalar(select(m.memberships.c.id))
        assert not (await session.execute(select(cm.changes))).all()
    with pytest.raises(DBAPIError):
        async with tenant_session(case.base.engine, case.tenant) as session:
            await session.execute(update(cm.conversations).where(cm.conversations.c.id == case.conversation_id)
                .values(assignee_membership_id=foreign_member))
