"""Private note durability, actor fences, retention and shared storage on PostgreSQL."""
import asyncio
import hashlib
from datetime import timedelta
from uuid import UUID, uuid4

import httpx
import pytest
from pydantic import ValidationError
from sqlalchemy import func, insert, select, text, update
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncSession

from messenger_platform_api import (
    billing_models as bm, conversation_models as cm, identity_models as im,
    inbox_collaboration_models as ic, models as m,
)
from messenger_platform_api.db import tenant_session
from messenger_platform_api.inbox_notes import NoteBody, NoteEdit, NoteRedact
from messenger_platform_api.main import create_app
from messenger_platform_api.security import utcnow
from test_identity import ORIGIN, identity_case as _identity_fixture
from test_inbox_catalog import domain_snapshot
from test_inbox_control import control_case as _control_fixture
from test_inbox_read_races import observe_read, wait_for_key_deadline
from test_inbox_search import note_create, observe_private_query
from test_postgres import db_case as _database_fixture
from test_send_authorization_races import drain, observe_sender_lock, sender, sender_context, wait_for_owned_lock

control_case = _control_fixture
db_case = _database_fixture
identity_case = _identity_fixture


@pytest.mark.parametrize("value", ["", " ", "\0secret", "\ud800", "a" * 4001])
def test_note_text_is_bounded_plaintext(value):
    with pytest.raises(ValidationError):
        NoteBody(text=value)


@pytest.mark.parametrize("version", [True, False, "1", 0, -1, 2**63-1])
def test_note_edit_redact_versions_are_strict_positive_bounded(version):
    with pytest.raises(ValidationError):
        NoteEdit(text="Synthetic", expected_version=version)
    with pytest.raises(ValidationError):
        NoteRedact(expected_version=version)


def test_note_does_not_infer_mention_from_text_or_accept_duplicate_extra_authority():
    note = NoteBody(text="@owner <script>synthetic</script> 🌟")
    assert note.mention_membership_ids == [] and note.text.endswith("🌟")
    member = uuid4()
    with pytest.raises(ValidationError):
        NoteBody(text="Synthetic", mention_membership_ids=[member, member])
    with pytest.raises(ValidationError):
        NoteBody(text="Synthetic", mention_membership_ids=[uuid4() for _ in range(11)])
    with pytest.raises(ValidationError):
        NoteBody(text="Synthetic", account_id=str(uuid4()))


async def note_snapshot(case):
    async with tenant_session(case.base.engine, case.tenant) as session:
        values = {table.name: [dict(row) for row in (await session.execute(select(table).where(
            table.c.tenant_id == case.tenant).order_by(table.c.id if "id" in table.c else table.c.tenant_id))).mappings()]
            for table in (ic.notes, ic.note_revisions, ic.note_mentions, ic.mention_receipts,
                ic.changes, ic.resource_usage)}
        values["account_private_sequence"] = await session.scalar(select(m.accounts.c.next_inbox_sequence)
            .where(m.accounts.c.id == case.account_id))
        values["conversation_note_sequence"] = await session.scalar(select(cm.conversations.c.next_note_sequence)
            .where(cm.conversations.c.id == case.conversation_id))
        values["audit"] = [dict(row) for row in (await session.execute(select(m.audit).where(
            m.audit.c.tenant_id == case.tenant, m.audit.c.action.like("inbox.%")).order_by(m.audit.c.id))).mappings()]
        return values


async def edit_note(case, identifier, *, client=None, key=None, version=1, body="Updated private note", targets=()):
    return await (client or case.owner).patch(f"/v1/inbox-notes/{identifier}",
        headers={"Idempotency-Key": key or f"synthetic-{uuid4().hex}"},
        json={"expected_version": version, "text": body,
            "mention_membership_ids": [str(value) for value in targets]})


async def test_duplicate_note_command_commits_one_note_revision_mentions_change_and_utf8_meter(control_case):
    case = control_case
    body = "Private Unicode заметка 🌟"
    existing = await case.owner.post("/v1/messages", headers={"Idempotency-Key": "public-before-private-note"},
        json=case.body(str(case.account_id)))
    assert existing.status_code == 202
    before = await domain_snapshot(case)
    results = await asyncio.gather(*(note_create(case, client=case.operators[0], text=body,
        targets=[case.operator_memberships[1]], key="same-private-intent") for _ in range(4)))
    assert {row.status_code for row in results} == {201}
    assert len({row.json()["id"] for row in results}) == 1
    assert all("text" not in row.json() for row in results)
    snapshot = await note_snapshot(case)
    assert len(snapshot[ic.notes.name]) == len(snapshot[ic.note_revisions.name]) == len(snapshot[ic.note_mentions.name]) == 1
    assert len(snapshot[ic.changes.name]) == len(snapshot["audit"]) == 1
    revision = snapshot[ic.note_revisions.name][0]
    change = snapshot[ic.changes.name][0]
    usage = snapshot[ic.resource_usage.name][0]
    assert revision["body"] == body and revision["original_content_bytes"] == len(body.encode("utf-8"))
    assert revision["content_hash"] == hashlib.sha256(body.encode("utf-8")).hexdigest()
    assert (usage["notes"], usage["revisions"], usage["mentions"], usage["changes"]) == (1, 1, 1, 1)
    assert usage["retained_content_bytes"] == len(body.encode("utf-8")) + change["retained_metadata_bytes"]
    assert body not in str(change["response_snapshot"]) and body not in str(change["resource_metadata"])
    assert body not in str(snapshot["audit"])
    assert snapshot["account_private_sequence"] == snapshot["conversation_note_sequence"] == 1
    assert await domain_snapshot(case) == before


async def test_distinct_concurrent_append_notes_both_persist_without_ownership_cas(control_case):
    case = control_case
    results = await asyncio.gather(*(note_create(case, client=client, text=f"Independent append {index}",
        key=f"parallel-append-{index}") for index, client in enumerate(case.operators)))
    assert {row.status_code for row in results} == {201}
    assert len({row.json()["id"] for row in results}) == 2
    snapshot = await note_snapshot(case)
    assert sorted(row["note_sequence"] for row in snapshot[ic.notes.name]) == [1, 2]
    assert sorted(row["sequence"] for row in snapshot[ic.changes.name]) == [1, 2]


async def test_lost_response_survives_new_app_and_new_session_with_same_original_membership(control_case):
    case = control_case
    actor = case.operators[0]
    body, key = "Unknown-response original body", "unknown-private-response"
    # Deliberately ignore this accepted response, as a client with a lost ACK.
    accepted = await note_create(case, client=actor, text=body, key=key)
    assert accepted.status_code == 201
    before = await note_snapshot(case)
    restarted_app = create_app(case.settings, case.base.engine, case.engine)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=restarted_app), base_url=ORIGIN,
            headers=dict(actor.headers), cookies=actor.cookies) as restarted:
        replay = await note_create(case, client=restarted, text=body, key=key)
        assert replay.status_code == 201 and replay.json() == accepted.json()
    await case.login(actor, case.operator_emails[0])
    replay = await note_create(case, client=actor, text=body, key=key)
    assert replay.status_code == 201 and replay.json() == accepted.json()
    assert await note_snapshot(case) == before


@pytest.mark.parametrize("conflict", ["text", "targets", "actor"])
async def test_note_key_hash_binds_original_text_structured_targets_and_actor(control_case, conflict):
    case = control_case
    secret = "Private original text must not appear in conflict"
    first = await note_create(case, client=case.operators[0], text=secret,
        targets=[case.operator_memberships[1]], key="bound-note-key")
    assert first.status_code == 201
    before = await note_snapshot(case)
    result = await note_create(case, client=case.operators[1] if conflict == "actor" else case.operators[0],
        text="Different intent" if conflict == "text" else secret,
        targets=[] if conflict == "targets" else [case.operator_memberships[1]], key="bound-note-key")
    assert result.status_code == 409 and result.json()["error"]["code"] == "idempotency_conflict"
    assert secret not in result.text and await note_snapshot(case) == before


async def test_edit_cas_retains_history_then_redact_hides_all_user_facing_revisions(control_case):
    case = control_case
    old = "RetainedOldPrivateRevision"
    created = await note_create(case, client=case.operators[0], text=old, targets=[case.operator_memberships[1]])
    identifier = created.json()["id"]
    before = await domain_snapshot(case)
    denied = await edit_note(case, identifier, client=case.operators[1])
    assert denied.status_code == 403
    edits = await asyncio.gather(*(edit_note(case, identifier, client=case.operators[0],
        key=f"note-edit-race-{index}", body=f"New retained revision {index}") for index in range(2)))
    assert sorted(row.status_code for row in edits) == [200, 409]
    history = (await case.operators[1].get(f"/v1/inbox-notes/{identifier}/revisions")).json()["items"]
    assert [row["version"] for row in history] == [2, 1] and history[1]["text"] == old
    async with tenant_session(case.base.engine, case.tenant) as session:
        before_redact = await session.scalar(select(ic.resource_usage.c.retained_content_bytes))
    redacted = await case.owner.post(f"/v1/inbox-notes/{identifier}/redact",
        headers={"Idempotency-Key": "redact-private"}, json={"expected_version": 2})
    assert redacted.status_code == 200 and redacted.json()["version"] == 3
    detail = (await case.operators[0].get(f"/v1/inbox-notes/{identifier}")).json()
    assert detail["redacted"] and detail["text"] is None and detail["mentions"] == [] and detail["allowed_actions"] == []
    history_response = await case.owner.get(f"/v1/inbox-notes/{identifier}/revisions")
    assert old not in history_response.text
    assert len(history_response.json()["items"]) == 3
    assert all(row["text"] is None and row["mentions"] == [] for row in history_response.json()["items"])
    assert (await edit_note(case, identifier, version=3, body="No resurrection")).status_code == 409
    replay = await note_create(case, client=case.operators[0], text=old,
        targets=[case.operator_memberships[1]], key=next(row["idempotency_key"] for row in
            (await note_snapshot(case))[ic.changes.name] if row["action"] == "note_create"))
    assert replay.status_code == 201 and replay.json() == created.json() and old not in replay.text
    snapshot = await note_snapshot(case)
    assert any(row["body"] == old for row in snapshot[ic.note_revisions.name])
    assert snapshot[ic.resource_usage.name][0]["retained_content_bytes"] > before_redact
    assert await domain_snapshot(case) == before


@pytest.mark.parametrize("kind", ["missing", "foreign", "scope", "revoked", "developer", "billing"])
async def test_invalid_mention_target_rolls_back_entire_note_and_all_resources(control_case, kind):
    case, target = control_case, control_case.operator_memberships[1]
    if kind == "missing":
        target = uuid4()
    elif kind == "foreign":
        async with tenant_session(case.base.engine, UUID(case.base.b["tenant_id"])) as session:
            target = await session.scalar(select(m.memberships.c.id))
    else:
        values = {"account_ids": []} if kind == "scope" else {"revoked_at": utcnow()} if kind == "revoked" else {
            "role": "developer" if kind == "developer" else "billing_viewer"}
        async with case.base.admin.begin() as connection:
            await connection.execute(update(m.memberships).where(m.memberships.c.id == target).values(**values))
    before = await note_snapshot(case)
    response = await note_create(case, targets=[case.operator_memberships[0], target], key="invalid-target-atomic")
    assert response.status_code == 404 and response.json()["error"]["code"] == "mention_target_not_found"
    assert await note_snapshot(case) == before


async def test_private_note_queries_are_cookie_only_scoped_and_do_not_widen_key_or_developer(control_case):
    case = control_case
    created = await note_create(case, text="Unexposed scoped note")
    identifier = created.json()["id"]
    key = await case.owner.post("/v1/api-keys", json={"label": "Synthetic private isolation",
        "account_ids": [str(case.account_id)], "actions": ["messages:read", "messages:send"]})
    assert key.status_code == 201
    for suffix in ("", "/revisions"):
        response = await case.owner.get(f"/v1/inbox-notes/{identifier}{suffix}",
            headers={"Authorization": "Bearer " + key.json()["secret"]})
        assert response.status_code == 403 and "Unexposed scoped note" not in response.text
    async with case.base.admin.begin() as connection:
        await connection.execute(update(m.memberships).where(m.memberships.c.id == case.operator_memberships[0])
            .values(account_ids=[]))
        await connection.execute(update(m.memberships).where(m.memberships.c.id == case.operator_memberships[1])
            .values(role="developer"))
    assert (await case.operators[0].get(f"/v1/inbox-notes/{identifier}")).status_code == 404
    for private_id in (identifier, str(uuid4())):
        assert (await case.operators[1].get(f"/v1/inbox-notes/{private_id}")).status_code == 403


async def test_note_precommit_sql_fault_rolls_back_body_revision_mentions_journal_and_meter(control_case, monkeypatch):
    case, execute = control_case, AsyncSession.execute
    before = await note_snapshot(case)

    async def fail_change(session, statement, *args, **kwargs):
        if str(statement).startswith("INSERT INTO inbox_changes "):
            return await execute(session, text("SELECT 1/0"))
        return await execute(session, statement, *args, **kwargs)

    monkeypatch.setattr(AsyncSession, "execute", fail_change)
    response = await note_create(case, text="Rollback-private-payload", targets=[case.operator_memberships[0]])
    assert response.status_code == 503 and "Rollback-private-payload" not in response.text
    assert await note_snapshot(case) == before


async def test_shared_workspace_budget_serializes_two_accounts_last_available_note(control_case):
    case = control_case
    other_account = UUID(await case.account(case.owner))
    other_conversation = uuid4()
    async with tenant_session(case.base.engine, case.tenant) as session:
        await session.execute(insert(cm.conversations).values(id=other_conversation, tenant_id=case.tenant,
            account_id=other_account, destination_kind="chat", destination_id="synthetic-other-storage-thread", synthetic=True))
    payload = "Same length retained content"
    assert (await note_create(case, text=payload, key="storage-intent-0000")).status_code == 201
    async with tenant_session(case.base.engine, case.tenant) as session:
        usage = (await session.execute(select(ic.resource_usage))).mappings().one()
        first = (await session.execute(select(ic.changes).where(ic.changes.c.idempotency_key == "storage-intent-0000"))).mappings().one()
        delta = len(payload.encode()) + first["retained_metadata_bytes"]
    async with case.base.admin.begin() as connection:
        await connection.execute(update(bm.subscriptions).where(bm.subscriptions.c.tenant_id == case.tenant)
            .values(storage_bytes_limit=usage["retained_content_bytes"] + delta))
    operations = [case.owner.post(f"/v1/conversations/{conversation}/notes",
        headers={"Idempotency-Key": f"storage-intent-{index:04d}"},
        json={"text": payload, "mention_membership_ids": []})
        for index, conversation in enumerate((case.conversation_id, other_conversation), 1)]
    results = await asyncio.gather(*operations)
    assert sorted(row.status_code for row in results) == [201, 409]
    failed = next(row for row in results if row.status_code == 409)
    assert failed.json()["error"]["code"] == "inbox_storage_limit"
    snapshot = await note_snapshot(case)
    assert len(snapshot[ic.notes.name]) == len(snapshot[ic.note_revisions.name]) == len(snapshot[ic.changes.name]) == 2
    assert snapshot[ic.resource_usage.name][0]["notes"] == 2
    assert snapshot[ic.resource_usage.name][0]["retained_content_bytes"] == usage["retained_content_bytes"] + delta


async def test_downgrade_over_occupancy_preserves_replay_read_and_redaction_but_rejects_new_content(control_case):
    case = control_case
    payload = "Kept private payload under lower cap"
    created = await note_create(case, text=payload, key="retained-overcap")
    assert created.status_code == 201
    identifier = created.json()["id"]
    before = await note_snapshot(case)
    async with case.base.admin.begin() as connection:
        await connection.execute(update(bm.subscriptions).where(bm.subscriptions.c.tenant_id == case.tenant)
            .values(storage_bytes_limit=0))
    replay = await note_create(case, text=payload, key="retained-overcap")
    assert replay.status_code == 201 and replay.json() == created.json()
    assert await note_snapshot(case) == before
    detail = (await case.owner.get(f"/v1/inbox-notes/{identifier}")).json()
    assert detail["text"] == payload
    blocked = await note_create(case, text="New private content")
    assert blocked.status_code == 409 and blocked.json()["error"]["code"] == "inbox_storage_limit"
    redacted = await case.owner.post(f"/v1/inbox-notes/{identifier}/redact",
        headers={"Idempotency-Key": "overcap-redact"}, json={"expected_version": 1})
    assert redacted.status_code == 200
    after = await note_snapshot(case)
    assert after[ic.resource_usage.name][0]["retained_content_bytes"] > before[ic.resource_usage.name][0]["retained_content_bytes"]
    assert any(row["body"] == payload for row in after[ic.note_revisions.name])


@pytest.mark.parametrize("revocation", ["scope", "role", "membership", "logout", "target_scope", "target_revoke"])
async def test_note_actor_and_target_revalidate_after_actual_account_lock_wait(control_case, monkeypatch, revocation):
    case = control_case
    waiting, backend = observe_sender_lock(monkeypatch, "account")
    before, pending = await note_snapshot(case), None
    target_race = revocation.startswith("target_")
    client = case.owner if target_race else case.operators[0]
    try:
        async with tenant_session(case.base.engine, case.tenant) as blocker:
            blocker_pid = await blocker.scalar(text("SELECT pg_backend_pid()"))
            await blocker.execute(select(m.accounts).where(m.accounts.c.id == case.account_id).with_for_update())
            pending = asyncio.create_task(sender(note_create(case, client=client, text="Fenced rollback note",
                targets=[case.operator_memberships[1]] if target_race else [], key="actual-note-account-wait")))
            await wait_for_owned_lock(case.base.admin, waiting, backend, blocker_pid)
            if revocation == "logout":
                assert (await client.post("/v1/auth/logout")).status_code == 204
            else:
                target = case.operator_memberships[1] if target_race else case.operator_memberships[0]
                values = {"role": "developer"} if revocation == "role" else {"revoked_at": utcnow()} if revocation in (
                    "membership", "target_revoke") else {"account_ids": []}
                async with case.base.admin.begin() as connection:
                    await connection.execute(update(m.memberships).where(m.memberships.c.id == target).values(**values))
        response = await asyncio.wait_for(pending, 5)
        assert response.status_code in (401, 403, 404) and "Fenced rollback note" not in response.text
        assert await note_snapshot(case) == before
    finally:
        if pending:
            await drain(pending)


async def test_target_scope_revalidation_after_real_iam_row_wait_rolls_back_all_edges(control_case, monkeypatch):
    case, target = control_case, control_case.operator_memberships[1]
    waiting, backend = observe_read(monkeypatch, m.memberships, iam=True)
    before, pending = await note_snapshot(case), None
    try:
        async with tenant_session(case.base.engine, case.tenant) as blocker:
            blocker_pid = await blocker.scalar(text("SELECT pg_backend_pid()"))
            await blocker.execute(select(m.memberships).where(m.memberships.c.id == target).with_for_update())
            pending = asyncio.create_task(sender(note_create(case, targets=[case.operator_memberships[0], target],
                key="actual-target-iam-wait")))
            await wait_for_owned_lock(case.base.admin, waiting, backend, blocker_pid)
            await blocker.execute(update(m.memberships).where(m.memberships.c.id == target).values(account_ids=[]))
        response = await asyncio.wait_for(pending, 5)
        assert response.status_code == 404 and response.json()["error"]["code"] == "mention_target_not_found"
        assert await note_snapshot(case) == before
    finally:
        if pending:
            await drain(pending)


@pytest.mark.parametrize("route", ["detail", "history", "timeline"])
async def test_note_text_never_returns_after_logout_during_real_query_wait(control_case, monkeypatch, route):
    case = control_case
    payload = "Private body after logout forbidden"
    created = await note_create(case, text=payload)
    identifier = created.json()["id"]
    path = f"/v1/conversations/{case.conversation_id}/notes" if route == "timeline" else f"/v1/inbox-notes/{identifier}" \
        + ("/revisions" if route == "history" else "")
    waiting, backend = observe_private_query(monkeypatch, ic.note_revisions.name)
    pending = None
    try:
        async with case.base.admin.begin() as blocker:
            blocker_pid = await blocker.scalar(text("SELECT pg_backend_pid()"))
            await blocker.execute(text("LOCK TABLE inbox_note_revisions IN ACCESS EXCLUSIVE MODE"))
            pending = asyncio.create_task(sender(case.owner.get(path)))
            await wait_for_owned_lock(case.base.admin, waiting, backend, blocker_pid)
            assert (await case.owner.post("/v1/auth/logout")).status_code == 204
        response = await asyncio.wait_for(pending, 5)
        assert response.status_code == 401 and payload not in response.text and set(response.json()) == {"error"}
    finally:
        if pending:
            await drain(pending)


async def test_expired_retained_command_key_never_creates_second_note(control_case):
    case = control_case
    accepted = await note_create(case, text="Expired key original", key="expired-private-key")
    assert accepted.status_code == 201
    # Scoped admin fixture rewrite preserves the >=7d window and all retained
    # content; only the synthetic command timestamp is moved into the past.
    async with case.base.admin.begin() as connection:
        await connection.execute(text("SELECT set_config('app.tenant_id',:tenant,true)"), {"tenant": str(case.tenant)})
        await connection.execute(text("SELECT * FROM public.inbox_storage_prepare(:tenant)"), {"tenant": case.tenant})
        await connection.execute(text("ALTER TABLE inbox_changes DISABLE TRIGGER inbox_change_immutable"))
        await connection.execute(update(ic.changes).where(ic.changes.c.tenant_id == case.tenant,
            ic.changes.c.note_id == UUID(accepted.json()["id"]),
            ic.changes.c.idempotency_key == "expired-private-key").values(
                occurred_at=utcnow() - timedelta(days=9), idempotency_expires_at=utcnow() - timedelta(days=1)))
        await connection.execute(text("SET CONSTRAINTS ALL IMMEDIATE"))
        await connection.execute(text("ALTER TABLE inbox_changes ENABLE TRIGGER inbox_change_immutable"))
    before = await note_snapshot(case)
    response = await note_create(case, text="Expired key original", key="expired-private-key")
    assert response.status_code == 409 and response.json()["error"]["code"] == "idempotency_expired"
    assert await note_snapshot(case) == before


@pytest.mark.parametrize("route", ["detail", "history", "timeline", "search", "mentions"])
async def test_content_expiry_after_actual_final_identity_row_wait_never_returns_body(control_case, monkeypatch, route):
    case = control_case
    payload = "PrivateFinalIdentityExpiryMarker"
    note = await note_create(case, text=payload, targets=[case.owner_membership])
    assert note.status_code == 201
    identifier = UUID(note.json()["id"])
    session_id = UUID((await case.owner.get("/v1/auth/me")).json()["session_id"])
    async with case.base.admin.begin() as connection:
        await connection.execute(text("SELECT set_config('app.tenant_id',:tenant,true)"), {"tenant": str(case.tenant)})
        await connection.execute(text("SELECT * FROM public.inbox_storage_prepare(:tenant)"), {"tenant": case.tenant})
        await connection.execute(text("ALTER TABLE inbox_note_revisions DISABLE TRIGGER inbox_note_revision_immutable"))
        await connection.execute(text("ALTER TABLE inbox_note_revisions DISABLE TRIGGER inbox_storage_source_delta"))
        deadline = await connection.scalar(update(ic.note_revisions).where(ic.note_revisions.c.tenant_id == case.tenant,
            ic.note_revisions.c.note_id == identifier).values(body_expires_at=func.clock_timestamp() + text("INTERVAL '2 seconds'"))
            .returning(ic.note_revisions.c.body_expires_at))
        await connection.execute(text("SET CONSTRAINTS ALL IMMEDIATE"))
        await connection.execute(text("ALTER TABLE inbox_note_revisions ENABLE TRIGGER inbox_note_revision_immutable"))
        await connection.execute(text("ALTER TABLE inbox_note_revisions ENABLE TRIGGER inbox_storage_source_delta"))
    queried, continue_read, waiting, backend = asyncio.Event(), asyncio.Event(), asyncio.Event(), {}
    source_clock = {}
    session_execute, connection_execute = AsyncSession.execute, AsyncConnection.execute

    async def pause_after_source(session, statement, *args, **kwargs):
        result = await session_execute(session, statement, *args, **kwargs)
        if (sender_context.get() and str(statement).startswith("SELECT ")
                and ic.note_revisions.name in str(statement) and not queried.is_set()):
            source_clock["at"] = (await session_execute(session, select(func.clock_timestamp()))).scalar_one()
            queried.set()
            await continue_read.wait()
        return result

    async def observe_identity(connection, statement, *args, **kwargs):
        if (sender_context.get() and queried.is_set() and str(statement).startswith("SELECT user_sessions.")
                and not waiting.is_set()):
            backend["pid"] = (await connection_execute(connection, text("SELECT pg_backend_pid()"))).scalar_one()
            waiting.set()
        return await connection_execute(connection, statement, *args, **kwargs)

    monkeypatch.setattr(AsyncSession, "execute", pause_after_source)
    monkeypatch.setattr(AsyncConnection, "execute", observe_identity)
    path, params = {
        "detail": (f"/v1/inbox-notes/{identifier}", {}),
        "history": (f"/v1/inbox-notes/{identifier}/revisions", {}),
        "timeline": (f"/v1/conversations/{case.conversation_id}/notes", {}),
        "search": ("/v1/inbox-search", {"q": payload, "scope": "notes"}),
        "mentions": ("/v1/inbox-mentions", {}),
    }[route]
    pending = asyncio.create_task(sender(case.owner.get(path, params=params)))
    try:
        await asyncio.wait_for(queried.wait(), 5)
        assert source_clock["at"] < deadline
        async with case.base.admin.begin() as blocker:
            blocker_pid = await blocker.scalar(text("SELECT pg_backend_pid()"))
            await blocker.execute(select(im.sessions).where(im.sessions.c.id == session_id).with_for_update())
            continue_read.set()
            await wait_for_owned_lock(case.base.admin, waiting, backend, blocker_pid)
            await wait_for_key_deadline(case.base.admin, deadline)
        response = await asyncio.wait_for(pending, 5)
        assert response.status_code == 200 and payload not in response.text
        if route == "detail":
            assert response.json()["content_expired"] and response.json()["text"] is None
        elif route in ("search", "mentions"):
            assert response.json() == {"items": [], "has_more": False, "next_cursor": None}
        else:
            assert all(row["content_expired"] and row["text"] is None for row in response.json()["items"])
    finally:
        continue_read.set()
        await drain(pending)
