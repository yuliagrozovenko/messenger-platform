"""Private conversation predicates, cursor scopes and post-wait note expiry."""
import asyncio
import base64
import json
from uuid import UUID, uuid4

import pytest
from sqlalchemy import case as sql_case, func, insert, select, text, update
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncSession

from messenger_platform_api import (
    conversation_models as cm, identity_models as im, inbox_collaboration_models as ic, models as m,
)
from messenger_platform_api.db import tenant_session
from messenger_platform_api.provider_inbox import IncomingText, ingest_event, issue_connector_credential
from messenger_platform_api.security import utcnow
from messenger_platform_jobs.worker import Worker
from test_identity import identity_case as _identity_fixture
from test_inbox_catalog import label_create
from test_inbox_control import control_case as _control_fixture
from test_inbox_read_races import wait_for_key_deadline
from test_inbox_search import note_create
from test_postgres import db_case as _database_fixture
from test_send_authorization_races import drain, sender, sender_context, wait_for_owned_lock

control_case = _control_fixture
identity_case = _identity_fixture
db_case = _database_fixture


async def incoming(case, *, destination="synthetic-control-thread", body="Public customer Привет Hello",
        account=None, identifier=None):
    account = account or case.account_id
    async with tenant_session(case.base.engine, case.tenant) as session:
        generation = await session.scalar(select(m.accounts.c.generation).where(m.accounts.c.id == account))
    grant = await issue_connector_credential(case.base.engine, case.settings, tenant_id=case.tenant,
        account_id=account, generation=generation)
    identity = identifier or f"synthetic-{uuid4().hex}"
    return await ingest_event(case.base.engine, case.settings, grant["token"], IncomingText(
        provider_event_id=identity, provider_message_id=identity, provider_chat_id=destination,
        occurred_at=utcnow(), text=body))


async def list_threads(case, *, client=None, **parameters):
    return await (client or case.owner).get("/v1/conversations", params=parameters)


async def three_note_threads(case, *, body="SharedPrivateFilterToken"):
    original = case.conversation_id
    identifiers = [original, uuid4(), uuid4()]
    async with tenant_session(case.base.engine, case.tenant) as session:
        for index, identifier in enumerate(identifiers[1:]):
            await session.execute(insert(cm.conversations).values(id=identifier, tenant_id=case.tenant,
                account_id=case.account_id, destination_kind="chat",
                destination_id=f"synthetic-private-filter-{index}", synthetic=True))
    try:
        for identifier in identifiers:
            case.conversation_id = identifier
            assert (await note_create(case, text=body)).status_code == 201
    finally:
        case.conversation_id = original
    return identifiers


async def test_conversation_q_matches_ru_en_messages_and_current_notes_without_private_preview(control_case):
    case = control_case
    await incoming(case)
    note = await note_create(case, text="PrivateNoteOnly Привет Hello")
    assert note.status_code == 201
    for query in ("Привет Hello", "PrivateNoteOnly", "Public customer"):
        response = await list_threads(case, q=query, account_id=str(case.account_id))
        assert response.status_code == 200
        assert {row["id"] for row in response.json()["items"]} == {str(case.conversation_id)}
        assert response.json()["next_cursor"] is None
        assert "PrivateNoteOnly" not in response.text
    edited = await case.owner.patch(f"/v1/inbox-notes/{note.json()['id']}",
        headers={"Idempotency-Key": "filter-current-note-version"},
        json={"expected_version": 1, "text": "New CurrentNoteOnly", "mention_membership_ids": []})
    assert edited.status_code == 200
    assert (await list_threads(case, q="PrivateNoteOnly")).json()["items"] == []
    assert len((await list_threads(case, q="CurrentNoteOnly")).json()["items"]) == 1
    redacted = await case.owner.post(f"/v1/inbox-notes/{note.json()['id']}/redact",
        headers={"Idempotency-Key": "filter-redacted-note"}, json={"expected_version": 2})
    assert redacted.status_code == 200
    assert (await list_threads(case, q="CurrentNoteOnly")).json()["items"] == []


@pytest.mark.parametrize("change", ["q", "label_id", "unread", "needs_reply", "account_id", "queue", "status"])
async def test_private_conversation_cursor_is_bound_to_all_filter_parameters(control_case, change):
    case = control_case
    identifiers = await three_note_threads(case)
    first = await list_threads(case, q="SharedPrivateFilterToken", limit=1)
    assert first.status_code == 200 and first.json()["next_cursor"]
    parameters = {"q": "SharedPrivateFilterToken", "limit": 1, "cursor": first.json()["next_cursor"]}
    values = {"q": "DifferentFilterToken", "label_id": str(uuid4()), "unread": True,
        "needs_reply": True, "account_id": str(case.account_id), "queue": "mine", "status": "resolved"}
    if change == "label_id":
        parameters["label_id"] = (await label_create(case)).json()["label"]["id"]
    else:
        parameters[change] = values[change]
    altered = await list_threads(case, **parameters)
    assert altered.status_code == 422 and altered.json()["error"]["code"] == "cursor_query_conflict"
    seen, cursor = [first.json()["items"][0]["id"]], first.json()["next_cursor"]
    while cursor:
        page = (await list_threads(case, q="SharedPrivateFilterToken", limit=1, cursor=cursor)).json()
        seen.extend(row["id"] for row in page["items"])
        cursor = page["next_cursor"]
    assert len(seen) == len(set(seen)) == 3 and set(seen) == {str(value) for value in identifiers}


async def test_private_cursor_does_not_survive_reinvited_membership_generation(control_case):
    case = control_case
    await three_note_threads(case)
    first = (await list_threads(case, client=case.operators[0], q="SharedPrivateFilterToken", limit=1)).json()
    assert first["next_cursor"]
    membership = case.operator_memberships[0]
    async with case.base.admin.begin() as connection:
        await connection.execute(update(m.memberships).where(m.memberships.c.id == membership).values(revoked_at=utcnow()))
    assert (await list_threads(case, client=case.operators[0], q="SharedPrivateFilterToken")).status_code == 404
    async with case.base.admin.begin() as connection:
        await connection.execute(update(m.memberships).where(m.memberships.c.id == membership).values(revoked_at=None))
    response = await list_threads(case, client=case.operators[0], q="SharedPrivateFilterToken", limit=1,
        cursor=first["next_cursor"])
    assert response.status_code == 422 and response.json()["error"]["code"] == "cursor_query_conflict"
    refreshed = await list_threads(case, client=case.operators[0], q="SharedPrivateFilterToken", limit=1)
    assert refreshed.status_code == 200 and refreshed.json()["next_cursor"]


async def test_private_cursor_is_bound_to_effective_account_scope_even_with_same_generation(control_case):
    case = control_case
    await three_note_threads(case)
    first = (await list_threads(case, client=case.operators[0], q="SharedPrivateFilterToken", limit=1)).json()
    assert first["next_cursor"]
    other = UUID(await case.account(case.owner))
    await incoming(case, account=other, destination="synthetic-expanded-filter-scope", body="SharedPrivateFilterToken")
    async with case.base.admin.begin() as connection:
        await connection.execute(update(m.memberships).where(m.memberships.c.id == case.operator_memberships[0])
            .values(account_ids=[case.account_id, other]))
    altered = await list_threads(case, client=case.operators[0], q="SharedPrivateFilterToken", limit=1,
        cursor=first["next_cursor"])
    assert altered.status_code == 422 and altered.json()["error"]["code"] == "cursor_query_conflict"
    refreshed = await list_threads(case, client=case.operators[0], q="SharedPrivateFilterToken", limit=100)
    assert refreshed.status_code == 200 and len(refreshed.json()["items"]) == 4


async def test_scoped_private_match_cannot_influence_next_cursor_from_foreign_account(control_case):
    case = control_case
    marker = "SameAccountScopePrivateFilter"
    assert (await note_create(case, text=marker)).status_code == 201
    other_account = UUID(await case.account(case.owner))
    await incoming(case, destination="synthetic-private-other-account", body=marker, account=other_account)
    response = await list_threads(case, client=case.operators[0], q=marker, limit=1)
    assert response.status_code == 200
    assert {row["id"] for row in response.json()["items"]} == {str(case.conversation_id)}
    assert response.json()["next_cursor"] is None
    if "has_more" in response.json():
        assert response.json()["has_more"] is False
    assert (await list_threads(case, client=case.operators[0], q=marker, account_id=str(other_account))).status_code == 404
    async with case.base.admin.begin() as connection:
        await connection.execute(update(m.memberships).where(m.memberships.c.id == case.operator_memberships[0])
            .values(account_ids=[]))
    gone = await list_threads(case, client=case.operators[0], q=marker, limit=1)
    assert gone.status_code == 200 and gone.json()["items"] == [] and gone.json()["next_cursor"] is None


async def test_unread_and_needs_reply_filters_remain_independent_of_note_labels_and_queued_reply(control_case):
    case = control_case
    await incoming(case, body="AwaitingIncomingFilterMarker")
    assert len((await list_threads(case, unread=True)).json()["items"]) == 1
    assert len((await list_threads(case, needs_reply=True)).json()["items"]) == 1
    before = (await case.owner.get(f"/v1/conversations/{case.conversation_id}")).json()["attention"]
    assert before["unread"] and before["needs_reply"]
    assert (await note_create(case, text="Internal note does not answer customer")).status_code == 201
    label_id = (await label_create(case)).json()["label"]["id"]
    assert (await case.owner.put(f"/v1/conversations/{case.conversation_id}/labels",
        headers={"Idempotency-Key": "filter-label-state"},
        json={"expected_labels_version": 1, "label_ids": [label_id]})).status_code == 200
    assert len((await list_threads(case, label_id=label_id, unread=True, needs_reply=True)).json()["items"]) == 1
    seen = await case.owner.post(f"/v1/conversations/{case.conversation_id}/seen",
        json={"incoming_sequence": before["last_inbound_live_sequence"]})
    assert seen.status_code == 200
    assert (await list_threads(case, unread=True)).json()["items"] == []
    assert len((await list_threads(case, needs_reply=True)).json()["items"]) == 1
    queued = await case.owner.post(f"/v1/conversations/{case.conversation_id}/messages",
        headers={"Idempotency-Key": "actual-filter-customer-reply"},
        json={"text": "Synthetic response", "expected_control_version": 1})
    assert queued.status_code == 202
    assert len((await list_threads(case, needs_reply=True)).json()["items"]) == 1
    assert await Worker(case.base.engine, case.settings).process_one(case.tenant)
    assert (await list_threads(case, needs_reply=True)).json()["items"] == []
    assert len((await list_threads(case, needs_reply=False)).json()["items"]) == 1


@pytest.mark.parametrize("parameters", [{"q": "private"}, {"label_id": str(uuid4())},
    {"unread": True}, {"needs_reply": True}])
async def test_api_key_rejects_all_private_conversation_filter_parameters(db_case, parameters):
    response = await db_case.client.get("/v1/conversations", params=parameters, headers=db_case.headers())
    assert response.status_code == 403 and response.json()["error"]["code"] == "cookie_session_required"


async def test_legacy_public_cursor_remains_two_field_compatible(db_case):
    case = db_case
    for index in range(2):
        response = await case.client.post("/v1/messages", headers=case.headers(idem=f"legacy-filter-cursor-{index}"),
            json=case.body(destination={"chat_id": f"legacy-cursor-thread-{index}"}))
        assert response.status_code == 202
    first = (await case.client.get("/v1/conversations", params={"limit": 1}, headers=case.headers())).json()
    cursor = first["next_cursor"]
    payload = json.loads(base64.urlsafe_b64decode(cursor + "=" * (-len(cursor) % 4)))
    assert type(payload) is list and len(payload) == 2
    second = await case.client.get("/v1/conversations", params={"limit": 1, "cursor": cursor}, headers=case.headers())
    assert second.status_code == 200 and second.json()["items"][0]["id"] != first["items"][0]["id"]


async def test_note_only_match_expiring_during_actual_final_identity_wait_returns_no_cursor(control_case, monkeypatch):
    case = control_case
    marker = "PrivateConversationOnlyExpiryMarker"
    identifiers = await three_note_threads(case, body=marker)
    session_id = UUID((await case.owner.get("/v1/auth/me")).json()["session_id"])
    async with case.base.admin.begin() as connection:
        await connection.execute(text("SELECT set_config('app.tenant_id',:tenant,true)"), {"tenant": str(case.tenant)})
        await connection.execute(text("SELECT * FROM public.inbox_storage_prepare(:tenant)"), {"tenant": case.tenant})
        await connection.execute(text("ALTER TABLE inbox_note_revisions DISABLE TRIGGER inbox_note_revision_immutable"))
        await connection.execute(text("ALTER TABLE inbox_note_revisions DISABLE TRIGGER inbox_storage_source_delta"))
        deadline = await connection.scalar(select(func.clock_timestamp() + text("INTERVAL '2 seconds'")))
        await connection.execute(update(ic.note_revisions).where(ic.note_revisions.c.tenant_id == case.tenant,
            ic.note_revisions.c.conversation_id.in_(identifiers)).values(body_expires_at=deadline))
        await connection.execute(text("SET CONSTRAINTS ALL IMMEDIATE"))
        await connection.execute(text("ALTER TABLE inbox_note_revisions ENABLE TRIGGER inbox_note_revision_immutable"))
        await connection.execute(text("ALTER TABLE inbox_note_revisions ENABLE TRIGGER inbox_storage_source_delta"))
    queried, proceed, waiting, backend, query_clock = asyncio.Event(), asyncio.Event(), asyncio.Event(), {}, {}
    session_execute, connection_execute = AsyncSession.execute, AsyncConnection.execute

    async def pause_after_source(session, statement, *args, **kwargs):
        result = await session_execute(session, statement, *args, **kwargs)
        sql = str(statement)
        if (sender_context.get() and sql.startswith("SELECT conversations.")
                and "inbox_note_revisions" in sql and not queried.is_set()):
            query_clock["at"] = (await session_execute(session, select(func.clock_timestamp()))).scalar_one()
            queried.set()
            await proceed.wait()
        return result

    async def observe_identity(connection, statement, *args, **kwargs):
        if (sender_context.get() and queried.is_set() and str(statement).startswith("SELECT user_sessions.")
                and not waiting.is_set()):
            backend["pid"] = (await connection_execute(connection, text("SELECT pg_backend_pid()"))).scalar_one()
            waiting.set()
        return await connection_execute(connection, statement, *args, **kwargs)

    monkeypatch.setattr(AsyncSession, "execute", pause_after_source)
    monkeypatch.setattr(AsyncConnection, "execute", observe_identity)
    pending = asyncio.create_task(sender(list_threads(case, q=marker, limit=1)))
    try:
        await asyncio.wait_for(queried.wait(), 5)
        assert query_clock["at"] < deadline
        async with case.base.admin.begin() as blocker:
            blocker_pid = await blocker.scalar(text("SELECT pg_backend_pid()"))
            await blocker.execute(select(im.sessions).where(im.sessions.c.id == session_id).with_for_update())
            proceed.set()
            await wait_for_owned_lock(case.base.admin, waiting, backend, blocker_pid)
            await wait_for_key_deadline(case.base.admin, deadline)
        response = await asyncio.wait_for(pending, 5)
        assert response.status_code == 200 and response.json()["items"] == []
        assert response.json()["next_cursor"] is None and marker not in response.text
        if "has_more" in response.json():
            assert not response.json()["has_more"]
    finally:
        proceed.set()
        await drain(pending)


async def test_oldest_activity_paginates_tied_conversations_without_reusing_cursor_for_newest(control_case):
    case = control_case
    identifiers = await three_note_threads(case)
    timestamp = utcnow()
    async with tenant_session(case.base.engine, case.tenant) as session:
        await session.execute(update(cm.conversations).where(cm.conversations.c.id.in_(identifiers))
            .values(created_at=timestamp,
                last_activity_at=sql_case((cm.conversations.c.last_activity_at.is_not(None), timestamp))))
    params = {"account_id": str(case.account_id), "limit": 1}
    first = await list_threads(case, sort="oldest", **params)
    assert first.status_code == 200 and first.json()["next_cursor"]
    cursor = first.json()["next_cursor"]
    wrong_order = await list_threads(case, cursor=cursor, **params)
    assert wrong_order.status_code == 422
    seen = [first.json()["items"][0]["id"]]
    while cursor:
        response = await list_threads(case, cursor=cursor, sort="oldest", **params)
        assert response.status_code == 200
        page = response.json()
        seen.extend(row["id"] for row in page["items"])
        cursor = page["next_cursor"]
    assert seen == sorted(map(str, identifiers))
    newest = await list_threads(case, **params)
    assert newest.json()["items"][0]["id"] == seen[-1]
