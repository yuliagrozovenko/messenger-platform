"""Thread linkage, isolation, pagination and universal send policy on PostgreSQL."""
from datetime import timedelta
from uuid import UUID, uuid4

import pytest
from fastapi import HTTPException
from sqlalchemy import event as sqlalchemy_event, func, insert, select, update
from sqlalchemy.exc import DBAPIError, OperationalError

from messenger_platform_api import conversation_models as cm, models as m
from messenger_platform_api.db import tenant_session
from messenger_platform_api.inbox import decode_cursor, ensure_conversation, send_policy_error
from messenger_platform_api.provider_inbox import IncomingText, ingest_event, issue_connector_credential
from messenger_platform_api.security import utcnow
from messenger_platform_jobs.worker import Worker
from test_postgres import db_case as _fixture

db_case = _fixture


def thread_policy(**overrides):
    return {"control_mode": "shared", "status": "open", "control_version": 1,
        "assignee_membership_id": None, **overrides}


@pytest.mark.parametrize("value", ["!", "a" * 300, "WzEsMl0", "WyIyMDI2LTEwLTExIiwieCJd", "é"])
def test_cursor_cannot_supply_unbounded_or_untyped_authority(value):
    with pytest.raises(HTTPException) as exc:
        decode_cursor(value)
    assert exc.value.detail == "invalid_cursor"


def test_manual_and_assignment_policy_distinguish_integration_and_operator():
    member = uuid4()
    manual = thread_policy(control_mode="manual", assignee_membership_id=member)
    assert send_policy_error(manual, actor_origin="integration", membership_id=member) == "automation_paused"
    assert send_policy_error(manual, actor_origin="operator", membership_id=member,
        expected_version=1, role="operator") is None
    assert send_policy_error(manual, actor_origin="operator", membership_id=uuid4(), role="owner") == "ownership_conflict"
    assert send_policy_error(thread_policy(), actor_origin="operator", membership_id=member,
        role="operator") == "assignment_required"
    assert send_policy_error(thread_policy(), actor_origin="operator", membership_id=member, role="owner") is None
    assert send_policy_error(thread_policy(), actor_origin="operator", membership_id=member,
        expected_version=2, role="owner") == "ownership_conflict"


async def send(case, *, demo=None, identifier="same-provider-chat-id", idem="example"):
    response = await case.client.post("/v1/messages", headers=case.headers(demo, idem),
        json=case.body(demo, destination={"chat_id": identifier}))
    assert response.status_code == 202
    return response.json()


async def test_threads_same_provider_ids_are_scoped_and_key_read_compatible(db_case):
    case = db_case
    sent = [await send(case, demo=demo) for demo in (case.a, case.b)]
    assert sent[0]["conversation_id"] != sent[1]["conversation_id"]
    for demo, accepted in zip((case.a, case.b), sent, strict=True):
        listed = await case.client.get("/v1/conversations", headers=case.headers(demo))
        assert listed.status_code == 200 and len(listed.json()["items"]) == 1
        thread = listed.json()["items"][0]
        assert thread["id"] == accepted["conversation_id"]
        assert thread["synthetic"] is True and not thread["history_only"]
        assert thread["last_message"]["actor_origin"] == "integration"
        assert thread["allowed_actions"] == []
    for suffix in ("", "/messages"):
        response = await case.client.get("/v1/conversations/" + sent[1]["conversation_id"] + suffix,
            headers=case.headers())
        assert response.status_code == 404
    assert (await case.client.get("/v1/conversations", params={"account_id": case.b["account_id"]},
        headers=case.headers())).status_code == 404


async def test_timeline_sequence_survives_replay_status_and_equal_timestamps(db_case):
    case, tenant = db_case, UUID(db_case.a["tenant_id"])
    results = [await send(case, idem=f"sequence-{index}") for index in range(4)]
    assert [row["conversation_sequence"] for row in results] == [1, 2, 3, 4]
    replay = await send(case, idem="sequence-0")
    assert replay["message_id"] == results[0]["message_id"] and replay["conversation_sequence"] == 1
    async with tenant_session(case.engine, tenant) as session:
        await session.execute(update(m.messages).values(created_at=utcnow()))
    worker = Worker(case.engine, case.settings)
    for _ in range(4):
        assert await worker.process_one(tenant)
    cursor, seen = None, []
    for _ in range(3):
        params = {"limit": 2}
        if cursor is not None:
            params["before_sequence"] = cursor
        result = await case.client.get(f"/v1/conversations/{results[0]['conversation_id']}/messages",
            headers=case.headers(), params=params)
        assert result.status_code == 200
        seen.extend(row["conversation_sequence"] for row in result.json()["items"])
        cursor = result.json()["next_before_sequence"]
        if cursor is None:
            break
    assert seen == [4, 3, 2, 1]
    async with tenant_session(case.engine, tenant) as session:
        row = (await session.execute(select(cm.conversations))).mappings().one()
        assert row["next_sequence"] == row["last_live_sequence"] == 4


async def test_list_cursor_uses_uuid_tiebreaker_without_duplicate_or_skip(db_case):
    case, tenant = db_case, UUID(db_case.a["tenant_id"])
    results = [await send(case, identifier=f"tied-thread-{index}", idem=f"tied-{index}") for index in range(4)]
    async with tenant_session(case.engine, tenant) as session:
        stamp = utcnow()
        await session.execute(update(cm.conversations).values(created_at=stamp, last_activity_at=stamp))
    cursor, seen = None, []
    for _ in range(4):
        params = {"limit": 1}
        if cursor:
            params["cursor"] = cursor
        response = await case.client.get("/v1/conversations", params=params, headers=case.headers())
        assert response.status_code == 200
        seen.extend(row["id"] for row in response.json()["items"])
        cursor = response.json()["next_cursor"]
    assert seen == sorted((row["conversation_id"] for row in results), reverse=True)
    assert len(set(seen)) == 4 and cursor is None


@pytest.mark.parametrize("route,parameter", [("timeline", "before_sequence"), ("events", "after")])
async def test_sequence_cursor_respects_postgres_bigint_boundary(db_case, route, parameter):
    case = db_case
    sent = await send(case)
    path = f"/v1/conversations/{sent['conversation_id']}/messages" if route == "timeline" else "/v1/events"
    params = {} if route == "timeline" else {"account_id": case.a["account_id"]}
    invalid = await case.client.get(path, headers=case.headers(), params={**params, parameter: 2**63})
    assert invalid.status_code == 422 and invalid.json()["error"]["code"] == "invalid_request"
    valid = await case.client.get(path, headers=case.headers(), params={**params, parameter: 2**63-1})
    assert valid.status_code == 200


@pytest.mark.parametrize("version", [2**63, True, "1"])
async def test_reply_control_version_rejects_overflow_and_coercion_before_mutation(db_case, version):
    case = db_case
    sent = await send(case)
    response = await case.client.post(f"/v1/conversations/{sent['conversation_id']}/messages",
        headers=case.headers(idem="invalid-control-version"),
        json={"text": "Synthetic rejected version", "expected_control_version": version})
    assert response.status_code == 422 and response.json()["error"]["code"] == "invalid_request"
    async with tenant_session(case.engine, UUID(case.a["tenant_id"])) as session:
        assert await session.scalar(select(cm.conversations.c.next_sequence)) == 1
        assert await session.scalar(select(func.count()).select_from(m.messages)) == 1


async def test_history_and_late_provider_time_do_not_replace_live_preview_or_activity(db_case):
    case, tenant, account = db_case, UUID(db_case.a["tenant_id"]), UUID(db_case.a["account_id"])
    grant = await issue_connector_credential(case.engine, case.settings, tenant_id=tenant, account_id=account, generation=1)
    def event(mid, *, source="live", days=0):
        return IncomingText(provider_event_id=mid, provider_message_id=mid,
            provider_chat_id="history-thread", occurred_at=utcnow() - timedelta(days=days),
            text="Synthetic " + mid, source=source)
    history = await ingest_event(case.engine, case.settings, grant["token"], event("old", source="history_import", days=90))
    initial = await case.client.get("/v1/conversations", headers=case.headers())
    thread = initial.json()["items"][0]
    assert thread["history_only"] and thread["last_activity_at"] is None and "last_message" not in thread
    assert (await case.client.get("/v1/conversations", headers=case.headers(),
        params={"queue": "unassigned"})).json()["items"] == []
    live = event("live", days=30)
    await ingest_event(case.engine, case.settings, grant["token"], live)
    detail = (await case.client.get("/v1/conversations/" + thread["id"], headers=case.headers())).json()
    activity = detail["last_activity_at"]
    await ingest_event(case.engine, case.settings, grant["token"], event("import-later", source="history_import"))
    await ingest_event(case.engine, case.settings, grant["token"], live)
    async with tenant_session(case.engine, tenant) as session:
        await session.execute(update(m.accounts).values(generation=2))
    renewed = await issue_connector_credential(case.engine, case.settings, tenant_id=tenant, account_id=account, generation=2)
    repeat = await ingest_event(case.engine, case.settings, renewed["token"], live)
    assert repeat["duplicate"] and repeat["message_id"] != history["message_id"]
    detail = (await case.client.get("/v1/conversations/" + thread["id"], headers=case.headers())).json()
    assert detail["last_activity_at"] == activity and detail["last_message"]["content"]["text"] == "Synthetic live"
    async with tenant_session(case.engine, tenant) as session:
        row = (await session.execute(select(cm.conversations))).mappings().one()
        assert row["next_sequence"] == 3 and row["last_live_sequence"] == 2
        assert await session.scalar(select(func.count()).select_from(m.events)) == 1
        assert await session.scalar(select(func.count()).select_from(m.usage)) == 0


async def test_manual_blocks_new_reserve_and_queued_dispatch_only_for_its_thread(db_case):
    case, tenant = db_case, UUID(db_case.a["tenant_id"])
    queued = await send(case)
    async with tenant_session(case.engine, tenant) as session:
        await session.execute(update(cm.conversations).where(cm.conversations.c.id == UUID(queued["conversation_id"]))
            .values(control_mode="manual", control_version=2))
    replay = await send(case)
    assert replay["message_id"] == queued["message_id"]
    blocked = await case.client.post("/v1/messages", headers=case.headers(idem="blocked"), json=case.body())
    assert blocked.status_code == 409 and blocked.json()["error"]["code"] == "automation_paused"
    other = await send(case, identifier="another-thread", idem="other")
    worker = Worker(case.engine, case.settings)
    assert await worker.process_one(tenant) and await worker.process_one(tenant)
    failed = (await case.client.get("/v1/messages/" + queued["message_id"], headers=case.headers())).json()
    healthy = (await case.client.get("/v1/messages/" + other["message_id"], headers=case.headers())).json()
    assert failed["status"] == "failed" and failed["error_code"] == "automation_paused"
    assert healthy["status"] == "provider_accepted"
    async with tenant_session(case.engine, tenant) as session:
        quota = (await session.execute(select(m.quotas))).mappings().one()
        assert (quota["reserved"], quota["committed"]) == (0, 1)
        assert await session.scalar(select(func.count()).select_from(m.messages)) == 2
        assert await session.scalar(select(func.count()).select_from(m.attempts)) == 1


async def test_reassigned_operator_snapshot_is_not_dispatched(db_case):
    case, tenant = db_case, UUID(db_case.a["tenant_id"])
    queued = await send(case)
    async with tenant_session(case.engine, tenant) as session:
        member = (await session.execute(select(m.memberships))).mappings().one()
        await session.execute(update(m.memberships).values(all_accounts=True))
        await session.execute(update(cm.conversations).values(assignee_membership_id=member["id"], control_version=2))
        await session.execute(update(m.messages).values(api_key_id=None, actor_origin="operator",
            actor_user_id=member["user_id"], actor_membership_id=member["id"], conversation_control_version=1))
    assert await Worker(case.engine, case.settings).process_one(tenant)
    result = (await case.client.get("/v1/messages/" + queued["message_id"], headers=case.headers())).json()
    assert result["status"] == "failed" and result["error_code"] == "ownership_conflict"
    async with tenant_session(case.engine, tenant) as session:
        assert await session.scalar(select(m.usage.c.state)) == "released"
        assert await session.scalar(select(func.count()).select_from(m.attempts)) == 0


async def test_failed_acceptance_rolls_back_thread_sequence_contact_and_reserve(db_case):
    case, tenant = db_case, UUID(db_case.a["tenant_id"])
    def fail(connection, cursor, statement, parameters, context, many):
        if statement.startswith("INSERT INTO outbox_jobs"):
            raise OperationalError("synthetic write rollback", None, Exception("synthetic"))
    sqlalchemy_event.listen(case.engine.sync_engine, "before_cursor_execute", fail)
    try:
        response = await case.client.post("/v1/messages", headers=case.headers(), json=case.body())
        assert response.status_code == 503
    finally:
        sqlalchemy_event.remove(case.engine.sync_engine, "before_cursor_execute", fail)
    async with tenant_session(case.engine, tenant) as session:
        for table in (cm.contacts, cm.conversations, m.messages, m.outbox, m.usage):
            assert await session.scalar(select(func.count()).select_from(table)) == 0
        assert await session.scalar(select(m.quotas.c.reserved)) == 0
    successful = await send(case)
    assert successful["conversation_sequence"] == 1


async def test_contacts_identity_and_runtime_rls_fk_preserve_typed_account_scope(db_case):
    case, tenant, account = db_case, UUID(db_case.a["tenant_id"]), UUID(db_case.a["account_id"])
    thread_ids = []
    for demo in (case.a, case.b):
        async with tenant_session(case.engine, UUID(demo["tenant_id"])) as session:
            await session.execute(select(m.accounts).with_for_update(key_share=True))
            for kind in ("user", "chat"):
                row = await ensure_conversation(session, tenant_id=UUID(demo["tenant_id"]),
                    account_id=UUID(demo["account_id"]), destination_kind=kind,
                    destination_id="9007199254740993", synthetic=True, authenticated_incoming=kind == "user")
                thread_ids.append(row["id"])
    assert len(set(thread_ids)) == 4
    async with tenant_session(case.engine, tenant) as session:
        contact = (await session.execute(select(cm.contacts))).mappings().one()
        assert contact["identity_evidence"] == "authenticated_incoming"
        assert await session.scalar(select(func.count()).select_from(cm.conversations)) == 2
        assert not await session.scalar(select(cm.conversations.c.id).where(cm.conversations.c.id == thread_ids[-1]))
    result = await case.client.get("/v1/contacts/" + str(contact["id"]), headers=case.headers())
    assert result.status_code == 200 and result.json()["provider_user_id"] == "9007199254740993"
    assert (await case.client.get("/v1/contacts/" + str(contact["id"]), headers=case.headers(case.b))).status_code == 404
    with pytest.raises(DBAPIError):
        async with tenant_session(case.engine, tenant) as session:
            await session.execute(insert(cm.conversations).values(id=uuid4(), tenant_id=tenant,
                account_id=account, destination_kind="chat", destination_id="cannot-be-user-contact",
                primary_contact_id=contact["id"], synthetic=True))
    with pytest.raises(DBAPIError):
        async with tenant_session(case.engine, tenant) as session:
            await session.execute(update(cm.changes).values(action="claim"))
