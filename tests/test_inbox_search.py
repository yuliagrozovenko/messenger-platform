"""Private token search and membership-specific mentions on real PostgreSQL."""
import asyncio
from uuid import UUID, uuid4

import pytest
from fastapi import HTTPException
from sqlalchemy import func, select, text, update
from sqlalchemy.ext.asyncio import AsyncSession

from messenger_platform_api import inbox_collaboration_models as ic, models as m
from messenger_platform_api.db import tenant_session
from messenger_platform_api.inbox_search import search_terms
from messenger_platform_api.permissions import KEY_ACTIONS, ROLE_ACTIONS
from messenger_platform_api.security import utcnow
from test_identity import identity_case as _identity_fixture
from test_inbox_catalog import domain_snapshot, reply_create
from test_inbox_control import control_case as _control_fixture
from test_postgres import db_case as _database_fixture
from test_send_authorization_races import drain, sender, sender_context, wait_for_owned_lock

control_case = _control_fixture
db_case = _database_fixture
identity_case = _identity_fixture


@pytest.mark.parametrize("value", ["", " ", "!!!", "\0private", "\ud800", "a" * 161,
    " ".join("term" for _ in range(17))])
def test_search_query_has_unicode_byte_term_and_plaintext_bounds(value):
    with pytest.raises(HTTPException) as error:
        search_terms(value)
    assert error.value.status_code == 422 and error.value.detail == "invalid_search_query"


def test_search_uses_literal_ru_en_tokens_without_client_expression_execution():
    assert search_terms('  Привет Hello | !"literal"  ') == 'Привет Hello | !"literal"'
    assert search_terms(" ".join("term" for _ in range(16)))
    for role, actions in ROLE_ACTIONS.items():
        assert ("inbox:read" in actions) == (role in {"owner", "admin", "supervisor", "operator"})
    assert not any(action.startswith("inbox:") for action in KEY_ACTIONS)


async def note_create(case, *, client=None, text="Private searchable note", targets=(), key=None):
    return await (client or case.owner).post(f"/v1/conversations/{case.conversation_id}/notes",
        headers={"Idempotency-Key": key or f"synthetic-{uuid4().hex}"},
        json={"text": text, "mention_membership_ids": [str(value) for value in targets]})


async def search(case, *, client=None, q="searchable", scope="all", account=None, **parameters):
    return await (client or case.owner).get("/v1/inbox-search", params={"q": q, "scope": scope,
        **({"account_id": str(account)} if account else {}), **parameters})


async def test_ru_en_private_search_is_typed_query_bound_and_current_revision_only(control_case):
    case = control_case
    ids = []
    for index in range(3):
        created = await note_create(case, text=f"Секрет searchable {index}")
        assert created.status_code == 201
        ids.append(created.json()["id"])
    initial = await search(case, q="Секрет searchable", scope="notes", limit=1)
    assert initial.status_code == 200
    first = initial.json()
    assert first["has_more"] and first["items"][0]["kind"] == "note"
    assert first["items"][0]["note_version"] == 1
    seen, cursor = [first["items"][0]["id"]], first["next_cursor"]
    wrong = await search(case, q="different", scope="notes", cursor=cursor)
    assert wrong.status_code == 422 and wrong.json()["error"]["code"] == "cursor_query_conflict"
    while cursor:
        page = (await search(case, q="Секрет searchable", scope="notes", limit=1, cursor=cursor)).json()
        seen.extend(row["id"] for row in page["items"])
        cursor = page["next_cursor"]
    assert set(seen) == set(ids) and len(seen) == len(set(seen)) == 3
    identifier = ids[0]
    edited = await case.owner.patch(f"/v1/inbox-notes/{identifier}",
        headers={"Idempotency-Key": "remove-search-term"},
        json={"text": "Entirely changed private content", "mention_membership_ids": [], "expected_version": 1})
    assert edited.status_code == 200
    results = (await search(case, q="Секрет searchable", scope="notes")).json()["items"]
    assert identifier not in {row["id"] for row in results}
    exact = (await search(case, q=identifier, scope="notes")).json()["items"]
    assert len(exact) == 1 and exact[0]["note_version"] == 2


async def test_search_finds_history_outside_first_timeline_page_without_browser_filtering(control_case):
    case = control_case
    old = await note_create(case, text="VeryOldUniqueSearchToken visible retained note")
    assert old.status_code == 201
    # The older match is not in the first 50 current note timeline rows.
    for index in range(51):
        assert (await note_create(case, text=f"New unrelated note {index}")).status_code == 201
    timeline = (await case.owner.get(f"/v1/conversations/{case.conversation_id}/notes",
        params={"limit": 50})).json()["items"]
    assert old.json()["id"] not in {row["id"] for row in timeline}
    found = (await search(case, q="VeryOldUniqueSearchToken", scope="notes")).json()
    assert len(found["items"]) == 1 and found["items"][0]["id"] == old.json()["id"]


async def test_note_secret_never_matches_message_scope_or_key_reads(control_case):
    case = control_case
    secret = "PRIVATEONLYUNIQUESEARCHMARKER"
    before = await domain_snapshot(case)
    created = await note_create(case, text=secret)
    assert created.status_code == 201
    assert len((await search(case, q=secret, scope="notes")).json()["items"]) == 1
    assert (await search(case, q=secret, scope="messages")).json()["items"] == []
    assert await domain_snapshot(case) == before
    key_response = await case.owner.post("/v1/api-keys", json={"label": "Synthetic search key",
        "account_ids": [str(case.account_id)], "actions": ["messages:read", "messages:send", "events:read"]})
    assert key_response.status_code == 201
    key = key_response.json()["secret"]
    response = await case.owner.get("/v1/inbox-search", params={"q": secret}, headers={"Authorization": "Bearer " + key})
    assert response.status_code == 403 and secret not in response.text
    for path in ("/v1/messages", "/v1/events"):
        result = await case.owner.get(path, params={"account_id": str(case.account_id)},
            headers={"Authorization": "Bearer " + key})
        assert result.status_code == 200 and secret not in result.text


async def test_mention_queue_targets_only_original_membership_and_seen_is_private_monotonic(control_case):
    case = control_case
    before = await domain_snapshot(case)
    note = await note_create(case, text="Internal mention preview", targets=[case.operator_memberships[0]])
    assert note.status_code == 201
    first = await case.operators[0].get("/v1/inbox-mentions")
    second = await case.operators[1].get("/v1/inbox-mentions")
    assert first.status_code == second.status_code == 200 and second.json()["items"] == []
    queue = first.json()["items"]
    assert len(queue) == 1 and queue[0]["note_id"] == note.json()["id"]
    identifier = queue[0]["id"]
    assert (await case.operators[1].post(f"/v1/inbox-mentions/{identifier}/seen", json={})).status_code == 404
    async with tenant_session(case.base.engine, case.tenant) as session:
        counters_before = (await session.execute(select(ic.resource_usage))).mappings().one()
    results = await asyncio.gather(*(case.operators[0].post(f"/v1/inbox-mentions/{identifier}/seen", json={}) for _ in range(3)))
    assert {response.status_code for response in results} == {200}
    assert len({row.json()["seen_at"] for row in results}) == 1
    assert (await case.operators[0].get("/v1/inbox-mentions")).json()["items"] == []
    all_mentions = (await case.operators[0].get("/v1/inbox-mentions", params={"unseen": False})).json()["items"]
    assert len(all_mentions) == 1 and all_mentions[0]["seen_at"] == results[0].json()["seen_at"]
    async with tenant_session(case.base.engine, case.tenant) as session:
        assert await session.scalar(select(func.count()).select_from(ic.mention_receipts)) == 1
        assert await session.scalar(select(func.count()).select_from(ic.read_markers)) == 0
        after = (await session.execute(select(ic.resource_usage))).mappings().one()
        assert after["changes"] == counters_before["changes"]
        assert after["retained_content_bytes"] == counters_before["retained_content_bytes"]
    assert await domain_snapshot(case) == before


async def test_removed_mentions_and_redacted_notes_leave_current_queue_and_search(control_case):
    case = control_case
    note = await note_create(case, text="MentionSearchMarker", targets=[case.operator_memberships[0]])
    identifier = note.json()["id"]
    mention = (await case.operators[0].get("/v1/inbox-mentions")).json()["items"][0]["id"]
    edited = await case.owner.patch(f"/v1/inbox-notes/{identifier}", headers={"Idempotency-Key": "mention-remove"},
        json={"text": "MentionSearchMarker changed", "mention_membership_ids": [], "expected_version": 1})
    assert edited.status_code == 200
    assert (await case.operators[0].get("/v1/inbox-mentions")).json()["items"] == []
    assert (await case.operators[0].post(f"/v1/inbox-mentions/{mention}/seen", json={})).status_code == 404
    redacted = await case.owner.post(f"/v1/inbox-notes/{identifier}/redact",
        headers={"Idempotency-Key": "redact-search"}, json={"expected_version": 2})
    assert redacted.status_code == 200
    assert (await search(case, q="MentionSearchMarker", scope="notes")).json()["items"] == []
    assert (await search(case, q=identifier, scope="notes")).json()["items"] == []


async def test_target_picker_and_queue_apply_scope_before_limit_and_do_not_expose_email(control_case):
    case = control_case
    other_account = UUID(await case.account(case.owner))
    own = await case.operators[0].get(f"/v1/accounts/{case.account_id}/inbox-mention-targets")
    assert own.status_code == 200
    assert {row["membership_id"] for row in own.json()["items"]} >= {str(case.owner_membership),
        *(str(value) for value in case.operator_memberships)}
    assert not any(email in own.text for email in case.operator_emails)
    other = await case.operators[0].get(f"/v1/accounts/{other_account}/inbox-mention-targets")
    assert other.status_code == 404
    await note_create(case, targets=[case.operator_memberships[0]])
    async with case.base.admin.begin() as connection:
        await connection.execute(update(m.memberships).where(m.memberships.c.id == case.operator_memberships[0])
            .values(account_ids=[]))
    gone = await case.operators[0].get("/v1/inbox-mentions", params={"limit": 1})
    assert gone.status_code == 200 and gone.json() == {"items": [], "has_more": False, "next_cursor": None}
    search_gone = await search(case, client=case.operators[0])
    assert search_gone.status_code == 200 and search_gone.json()["items"] == []


async def test_reinvite_generation_does_not_inherit_old_mentions_or_seen_receipts(control_case):
    case = control_case
    note = await note_create(case, targets=[case.operator_memberships[0]])
    assert note.status_code == 201
    old = (await case.operators[0].get("/v1/inbox-mentions")).json()["items"][0]["id"]
    assert (await case.operators[0].post(f"/v1/inbox-mentions/{old}/seen", json={})).status_code == 200
    async with case.base.admin.begin() as connection:
        await connection.execute(update(m.memberships).where(m.memberships.c.id == case.operator_memberships[0])
            .values(revoked_at=utcnow()))
    assert (await case.operators[0].get("/v1/inbox-mentions")).status_code == 404
    async with case.base.admin.begin() as connection:
        await connection.execute(update(m.memberships).where(m.memberships.c.id == case.operator_memberships[0])
            .values(revoked_at=None))
    # Fresh authentication snapshots the new access generation of the stable ID.
    assert (await case.operators[0].get("/v1/inbox-mentions", params={"unseen": False})).json()["items"] == []
    assert (await case.operators[0].post(f"/v1/inbox-mentions/{old}/seen", json={})).status_code == 404
    new = await note_create(case, text="New invitation lifetime mention", targets=[case.operator_memberships[0]])
    assert new.status_code == 201
    current = (await case.operators[0].get("/v1/inbox-mentions")).json()["items"]
    assert len(current) == 1 and current[0]["note_id"] == new.json()["id"]


async def test_saved_reply_search_matches_current_plaintext_only_and_does_not_send(control_case):
    case = control_case
    before = await domain_snapshot(case)
    reply = await reply_create(case, title="Привет Hello", body="SnippetSearchMarker literal reply")
    assert reply.status_code == 201
    identifier = reply.json()["saved_reply"]["id"]
    found = await case.operators[0].get(f"/v1/accounts/{case.account_id}/saved-replies",
        params={"q": "Привет SnippetSearchMarker"})
    assert found.status_code == 200 and len(found.json()["items"]) == 1
    edited = await case.owner.patch(f"/v1/saved-replies/{identifier}", headers={"Idempotency-Key": "search-reply-edit"},
        json={"expected_version": 1, "title": "Entirely new title", "body": "Current draft only"})
    assert edited.status_code == 200
    old = await case.operators[0].get(f"/v1/accounts/{case.account_id}/saved-replies",
        params={"q": "SnippetSearchMarker"})
    assert old.status_code == 200 and old.json()["items"] == []
    assert await domain_snapshot(case) == before


async def test_identical_search_words_in_two_accounts_and_tenants_never_cross_scope(control_case):
    case = control_case
    marker = "IdenticalPrivateScopeSearchWord"
    own = await note_create(case, text=marker + " original permitted account")
    assert own.status_code == 201
    original_conversation = case.conversation_id
    other_account = await case.account(case.owner)
    other_send = await case.owner.post("/v1/messages", headers={"Idempotency-Key": "foreign-account-thread"},
        json=case.body(other_account))
    assert other_send.status_code == 202
    case.conversation_id = UUID(other_send.json()["conversation_id"])
    other = await note_create(case, text=marker + " forbidden second account")
    assert other.status_code == 201
    other_tenant = UUID(await case.workspace(case.owner, "Synthetic foreign search workspace"))
    foreign_account = await case.account(case.owner)
    foreign_send = await case.owner.post("/v1/messages", headers={"Idempotency-Key": "foreign-tenant-thread"},
        json=case.body(foreign_account))
    assert foreign_send.status_code == 202
    case.conversation_id = UUID(foreign_send.json()["conversation_id"])
    foreign = await note_create(case, text=marker + " forbidden foreign tenant")
    assert foreign.status_code == 201
    case.owner.headers["X-Workspace-ID"] = str(case.tenant)
    case.conversation_id = original_conversation
    result = await search(case, client=case.operators[0], q=marker, scope="notes", limit=1)
    assert result.status_code == 200
    assert {row["id"] for row in result.json()["items"]} == {own.json()["id"]}
    assert not result.json()["has_more"] and result.json()["next_cursor"] is None
    assert "forbidden second account" not in result.text and "forbidden foreign tenant" not in result.text
    assert (await search(case, client=case.operators[0], q=other.json()["id"], scope="notes")).json()["items"] == []
    assert (await search(case, q=foreign.json()["id"], scope="notes")).json()["items"] == []
    case.owner.headers["X-Workspace-ID"] = str(other_tenant)
    result = (await search(case, q=marker, scope="notes")).json()
    assert len(result["items"]) == 1 and result["items"][0]["id"] == foreign.json()["id"]
    case.owner.headers["X-Workspace-ID"] = str(case.tenant)


async def test_key_never_searches_notes_or_lists_mentions(db_case):
    case = db_case
    for path in ("/v1/inbox-search?q=private", "/v1/inbox-mentions",
            f"/v1/accounts/{case.a['account_id']}/inbox-mention-targets"):
        response = await case.client.get(path, headers=case.headers())
        assert response.status_code == 403 and response.json()["error"]["code"] == "cookie_session_required"


def observe_private_query(monkeypatch, source):
    waiting, backend = asyncio.Event(), {}
    execute = AsyncSession.execute

    async def observed(session, statement, *args, **kwargs):
        sql = str(statement)
        if sender_context.get() and sql.startswith("SELECT ") and source in sql and not waiting.is_set():
            backend["pid"] = (await execute(session, text("SELECT pg_backend_pid()"))).scalar_one()
            waiting.set()
        return await execute(session, statement, *args, **kwargs)

    monkeypatch.setattr(AsyncSession, "execute", observed)
    return waiting, backend


@pytest.mark.parametrize("route", ["search", "mentions", "saved_replies"])
async def test_logout_during_actual_private_query_wait_returns_no_snippet_or_count(control_case, monkeypatch, route):
    case = control_case
    marker = "PrivateNeverReturnAfterLogout"
    if route == "saved_replies":
        assert (await reply_create(case, body=marker)).status_code == 201
        table = ic.saved_reply_revisions
        operation = case.owner.get(f"/v1/accounts/{case.account_id}/saved-replies", params={"q": marker})
    else:
        assert (await note_create(case, text=marker, targets=[case.owner_membership])).status_code == 201
        table = ic.note_revisions
        operation = search(case, q=marker, scope="notes") if route == "search" else case.owner.get("/v1/inbox-mentions")
    waiting, backend = observe_private_query(monkeypatch, table.name)
    pending = None
    try:
        async with case.base.admin.begin() as blocker:
            blocker_pid = await blocker.scalar(text("SELECT pg_backend_pid()"))
            await blocker.execute(text(f"LOCK TABLE {table.name} IN ACCESS EXCLUSIVE MODE"))
            pending = asyncio.create_task(sender(operation))
            await wait_for_owned_lock(case.base.admin, waiting, backend, blocker_pid)
            assert (await case.owner.post("/v1/auth/logout")).status_code == 204
        response = await asyncio.wait_for(pending, 5)
        assert response.status_code == 401 and response.json()["error"]["code"] == "session_invalid"
        assert set(response.json()) == {"error"} and marker not in response.text
    finally:
        if pending:
            await drain(pending)
        else:
            operation.close()
