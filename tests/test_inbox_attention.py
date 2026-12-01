"""Actual personal reads and admission-frozen replies, including late failures."""
from uuid import UUID, uuid4

import pytest
from pydantic import ValidationError
from sqlalchemy import func, select

from messenger_platform_api import inbox_collaboration_models as ic, models as m
from messenger_platform_api.db import tenant_session
from messenger_platform_api.inbox_attention import SeenRequest
from messenger_platform_api.provider_inbox import (
    IncomingText, StatusReceipt, ReceiptProof, ingest_event, issue_connector_credential,
)
from messenger_platform_api.security import utcnow
from messenger_platform_jobs.worker import Worker
from test_identity import identity_case as _identity_fixture
from test_inbox_control import control_case as _control_fixture
from test_postgres import db_case as _database_fixture

db_case = _database_fixture
identity_case = _identity_fixture
control_case = _control_fixture


@pytest.mark.parametrize("value", [True, False, "1", -1, 2**63, 1.1])
def test_panel_sequence_is_a_bounded_strict_integer(value):
    with pytest.raises(ValidationError):
        SeenRequest(incoming_sequence=value)


async def connector(case):
    async with tenant_session(case.base.engine, case.tenant) as session:
        generation = await session.scalar(select(m.accounts.c.generation).where(m.accounts.c.id == case.account_id))
    return await issue_connector_credential(case.base.engine, case.settings,
        tenant_id=case.tenant, account_id=case.account_id, generation=generation)


async def incoming(case, grant, *, source="live"):
    event = IncomingText(provider_event_id="synthetic-" + uuid4().hex,
        provider_message_id="synthetic-" + uuid4().hex, provider_chat_id="synthetic-control-thread",
        occurred_at=utcnow(), text="Synthetic incoming attention", source=source)
    result = await ingest_event(case.base.engine, case.settings, grant["token"], event)
    async with tenant_session(case.base.engine, case.tenant) as session:
        return dict((await session.execute(select(m.messages).where(
            m.messages.c.id == result["message_id"]))).mappings().one())


async def detail(case, client=None):
    response = await (client or case.owner).get(f"/v1/conversations/{case.conversation_id}")
    assert response.status_code == 200
    return response.json()


async def send(case, key):
    response = await case.owner.post(f"/v1/conversations/{case.conversation_id}/messages",
        headers={"Idempotency-Key": key}, json={"text":"Synthetic manual reply", "expected_control_version":1})
    assert response.status_code == 202
    return response.json()


async def test_get_history_notes_and_provider_read_are_independent_from_panel_read(control_case):
    case = control_case
    grant = await connector(case)
    first = await incoming(case, grant)
    imported = await incoming(case, grant, source="history_import")
    for client in (case.owner, *case.operators):
        attention = (await detail(case, client))["attention"]
        assert attention["last_inbound_live_sequence"] == first["conversation_sequence"]
        assert attention["unread"] and attention["needs_reply"]
        assert (await client.get(f"/v1/conversations/{case.conversation_id}/messages")).status_code == 200
    created = await case.operators[0].post(f"/v1/conversations/{case.conversation_id}/notes",
        headers={"Idempotency-Key":"independent-note"}, json={"text":"Synthetic private note"})
    assert created.status_code == 201
    route = f"/v1/conversations/{case.conversation_id}/seen"
    bad = await case.operators[0].post(route, json={"incoming_sequence":imported["conversation_sequence"]})
    assert bad.status_code == 422
    marked = await case.operators[0].post(route, json={"incoming_sequence":first["conversation_sequence"]})
    assert marked.status_code == 200 and not marked.json()["attention"]["unread"]
    assert marked.json()["attention"]["needs_reply"]
    assert (await detail(case, case.operators[1]))["attention"]["unread"]
    repeated = await case.operators[0].post(route, json={"incoming_sequence":0})
    assert repeated.json() == marked.json()
    next_incoming = await incoming(case, grant)
    old = await case.operators[0].post(route, json={"incoming_sequence":first["conversation_sequence"]})
    assert old.json()["attention"]["unread"]
    assert old.json()["attention"]["last_inbound_live_sequence"] == next_incoming["conversation_sequence"]
    async with tenant_session(case.base.engine, case.tenant) as session:
        assert await session.scalar(select(func.count()).select_from(ic.read_markers)) == 1
        assert await session.scalar(select(func.count()).select_from(m.usage)) == 0
        assert await session.scalar(select(ic.resource_usage.c.markers)) == 1


async def test_queued_reply_covers_only_original_incoming_and_confirmed_answer_survives_late_failure(control_case):
    case = control_case
    grant = await connector(case)
    first = await incoming(case, grant)
    accepted = await send(case, "coverage-original")
    assert (await detail(case))["attention"]["needs_reply"]
    second = await incoming(case, grant)
    worker = Worker(case.base.engine, case.settings)
    assert await worker.process_one(case.tenant)
    state = (await detail(case))["attention"]
    assert state["last_answered_inbound_sequence"] == first["conversation_sequence"]
    assert state["last_inbound_live_sequence"] == second["conversation_sequence"] and state["needs_reply"]
    async with tenant_session(case.base.engine, case.tenant) as session:
        row = (await session.execute(select(m.messages).where(m.messages.c.id == UUID(accepted["message_id"]))))
        message = dict(row.mappings().one())
        assert message["reply_confirmed_at"] is not None
        assert message["reply_covers_incoming_sequence"] == first["conversation_sequence"]
    replay = await send(case, "coverage-original")
    assert replay["message_id"] == accepted["message_id"]
    receipt = StatusReceipt(provider_event_id="synthetic-failed-after-accepted", provider_message_id=message["provider_message_id"],
        provider_chat_id="synthetic-control-thread", occurred_at=utcnow(), command_id=UUID(accepted["operation_id"]),
        status="failed", evidence=ReceiptProof(kind="simulator_fixture", provider_status="failed", reference="synthetic-proof"))
    await ingest_event(case.base.engine, case.settings, grant["token"], receipt)
    assert (await detail(case))["attention"] == state
    latest = await send(case, "coverage-second")
    assert await worker.process_one(case.tenant)
    answered = (await detail(case))["attention"]
    assert answered["last_answered_inbound_sequence"] == second["conversation_sequence"]
    assert not answered["needs_reply"] and answered["unread"]
    assert latest["message_id"] != accepted["message_id"]


async def test_failed_unknown_and_provider_accepted_do_not_mark_personal_reads(control_case):
    case = control_case
    grant = await connector(case)
    first = await incoming(case, grant)
    worker = Worker(case.base.engine, case.settings)
    for index, status in enumerate(("failed", "outcome_unknown", "provider_accepted")):
        accepted = await send(case, "terminal-" + str(index))
        async with tenant_session(case.base.engine, case.tenant) as session:
            message = (await session.execute(select(m.messages).where(m.messages.c.id == UUID(accepted["message_id"]))))
            await worker.finish(session, message.mappings().one(), status,
                provider_message_id="synthetic-provider-proof" if status == "provider_accepted" else None)
        attention = (await detail(case))["attention"]
        assert attention["needs_reply"] == (status != "provider_accepted") and attention["unread"]
    async with tenant_session(case.base.engine, case.tenant) as session:
        assert await session.scalar(select(func.count()).select_from(ic.read_markers)) == 0
    seen = await case.owner.post(f"/v1/conversations/{case.conversation_id}/seen",
        json={"incoming_sequence":first["conversation_sequence"]})
    assert not seen.json()["attention"]["unread"] and not seen.json()["attention"]["needs_reply"]


async def test_keys_cannot_filter_or_receive_private_attention_labels(control_case):
    case = control_case
    grant = await connector(case)
    await incoming(case, grant)
    key = (await case.owner.post("/v1/api-keys", json={"label":"Synthetic attention key",
        "account_ids":[str(case.account_id)], "actions":["messages:read","accounts:read"]})).json()["secret"]
    headers = {"Authorization":"Bearer " + key}
    response = await case.owner.get(f"/v1/conversations/{case.conversation_id}", headers=headers)
    assert response.status_code == 200 and "attention" not in response.json() and "labels" not in response.json()
    for parameter in ("unread=true", "needs_reply=true", "q=Synthetic", "label_id=" + uuid4().hex):
        filtered = await case.owner.get("/v1/conversations?" + parameter, headers=headers)
        assert filtered.status_code == 403 and filtered.json()["error"]["code"] == "cookie_session_required"
    rejected = await case.owner.post(f"/v1/conversations/{case.conversation_id}/seen", headers=headers,
        json={"incoming_sequence":1})
    assert rejected.status_code == 403
