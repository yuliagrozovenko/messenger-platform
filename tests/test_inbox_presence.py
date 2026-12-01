"""Advisory hints remain scoped and never replace authoritative reply fences."""
from types import SimpleNamespace
from uuid import UUID, uuid4

from sqlalchemy import func, insert, select, text, update

from messenger_platform_api import billing_models as bm, conversation_models as cm, inbox_realtime as ir, inbox_realtime_models as rt, max_ingress_models as mi, models as m
from messenger_platform_api.db import tenant_session
from test_identity import identity_case as _identity_fixture
from test_inbox_catalog import domain_snapshot
from test_inbox_control import control, control_case as _control_fixture, control_snapshot
from test_inbox_realtime import frame, opened_stream
from test_max_raw_ingress import encoded, payload, seeded_route
from test_postgres import db_case as _database_fixture

control_case = _control_fixture
identity_case = _identity_fixture
db_case = _database_fixture


async def heartbeat(case, client, token, sequence, *, conversation=None, viewing=True, typing="none"):
    return await client.post(f"/v1/conversations/{conversation or case.conversation_id}/presence",
        json={"viewing": viewing, "typing": typing, "connection_token": token, "sequence": sequence})


async def colleagues(case, client):
    return await client.get(f"/v1/conversations/{case.conversation_id}/presence", headers={"X-MP-Bootstrap": "1"})


async def test_verified_synthetic_max_reply_typing_uses_current_generation_and_valid_destination(control_case):
    from messenger_platform_api.max_raw_ingress import ingest_raw
    case = control_case
    owner = (await case.owner.get("/v1/auth/me")).json()["id"]
    route = await seeded_route(case.base, {"tenant_id": str(case.tenant), "account_id": str(case.account_id), "user_id": owner})
    result = await ingest_raw(case.base.engine, case.settings, SimpleNamespace(synthetic_enabled=True),
        tenant_id=case.tenant, route_id=UUID(route["route_id"]), secret=route["secret"], raw=encoded(payload(mid="synthetic-max-typing")))
    async with tenant_session(case.base.engine, case.tenant) as session:
        conversation = await session.scalar(select(m.messages.c.conversation_id).join(mi.raw_receipts,
            mi.raw_receipts.c.message_id == m.messages.c.id).where(mi.raw_receipts.c.id == result["receipt_id"]))
    for identifier in (case.conversation_id, conversation):
        claimed = await case.owner.post(f"/v1/conversations/{identifier}/claim",
            headers={"Idempotency-Key": uuid4().hex}, json={"expected_control_version": 1})
        assert claimed.status_code == 200
    async with opened_stream(case, case.owner) as (_request, opened):
        token = frame(opened.ready)[1]["connection_token"]
        invalid = await heartbeat(case, case.owner, token, 1, typing="reply")
        assert invalid.status_code == 409 and invalid.json()["error"]["code"] == "typing_not_allowed"
        accepted = await heartbeat(case, case.owner, token, 2, typing="reply", conversation=conversation)
        assert accepted.status_code == 200
        target = f"/v1/conversations/{conversation}/presence"
        response = await case.operators[0].get(target, headers={"X-MP-Bootstrap": "1"})
        assert response.status_code == 200 and response.json()["items"][0]["typing"] == "reply"
        async with tenant_session(case.base.engine, case.tenant) as session:
            await session.execute(update(m.accounts).where(m.accounts.c.id == case.account_id)
                .values(generation=m.accounts.c.generation + 1))
        response = await case.operators[0].get(target, headers={"X-MP-Bootstrap": "1"})
        assert response.status_code == 200 and response.json()["items"][0]["typing"] == "none"
        async with tenant_session(case.base.engine, case.tenant) as session:
            assert await session.scalar(select(func.count()).select_from(m.usage)) == 0


async def test_presence_read_is_original_session_scoped_excludes_self_and_returns_only_safe_current_hint(control_case):
    case = control_case
    async with opened_stream(case, case.operators[0]) as (_, opened):
        token = frame(opened.ready)[1]["connection_token"]
        before, ownership = await domain_snapshot(case), await control_snapshot(case)
        posted = await heartbeat(case, case.operators[0], token, 1, typing="note")
        assert posted.status_code == 200 and set(posted.json()) == {"conversation_id", "sequence", "view_expires_at", "typing_expires_at"}
        own = await colleagues(case, case.operators[0])
        other = await colleagues(case, case.operators[1])
        assert own.status_code == other.status_code == 200 and own.json()["items"] == []
        result = other.json()
        assert set(result) == {"conversation_id", "server_time", "items", "has_more"}
        assert result["has_more"] is False and len(result["items"]) == 1
        item = result["items"][0]
        assert set(item) == {"membership_id", "viewing", "typing", "view_expires_at", "typing_expires_at"}
        assert item["membership_id"] == str(case.operator_memberships[0]) and item["typing"] == "note"
        assert "email" not in other.text and "session_id" not in other.text and "connection_token" not in other.text
        assert await domain_snapshot(case) == before and await control_snapshot(case) == ownership


async def test_stopped_sequence_cannot_be_resurrected_by_late_heartbeat_or_other_thread(control_case):
    case = control_case
    second = uuid4()
    async with tenant_session(case.base.engine, case.tenant) as session:
        await session.execute(insert(cm.conversations).values(id=second, tenant_id=case.tenant, account_id=case.account_id,
            destination_kind="chat", destination_id="synthetic-presence-second-thread", synthetic=True))
    async with opened_stream(case, case.operators[0]) as (_, opened):
        token = frame(opened.ready)[1]["connection_token"]
        assert (await heartbeat(case, case.operators[0], token, 1, typing="note")).status_code == 200
        # Stops are accepted immediately, before the ordinary five-second gate.
        stopped = await heartbeat(case, case.operators[0], token, 3, viewing=False)
        assert stopped.status_code == 200 and stopped.json()["sequence"] == 3
        late = await heartbeat(case, case.operators[0], token, 2, conversation=second, typing="note")
        assert late.status_code == 200 and late.json()["sequence"] == 3
        assert late.json()["conversation_id"] == str(case.conversation_id)
        assert (await colleagues(case, case.operators[1])).json()["items"] == []
        async with tenant_session(case.base.engine, case.tenant) as session:
            row = (await session.execute(select(rt.presence).where(rt.presence.c.connection_id == opened.connection_id))).mappings().one()
            assert row["heartbeat_sequence"] == 3 and not row["viewing"] and row["typing"] == "none" and row["conversation_id"] == case.conversation_id


async def test_typing_reply_requires_current_claim_and_loses_hint_after_assignment_change(control_case):
    case, first, second = control_case, control_case.operators[0], control_case.operators[1]
    async with opened_stream(case, first) as (_, opened):
        token = frame(opened.ready)[1]["connection_token"]
        rejected = await heartbeat(case, first, token, 1, typing="reply")
        assert rejected.status_code == 409 and rejected.json()["error"]["code"] == "typing_not_allowed"
        assert (await control(case, first, "claim")).status_code == 200
        assert (await heartbeat(case, first, token, 1, typing="reply")).status_code == 200
        assert (await colleagues(case, second)).json()["items"][0]["typing"] == "reply"
        assert (await control(case, case.owner, "assign", version=2, assignee_membership_id=str(case.operator_memberships[1]))).status_code == 200
        item = (await colleagues(case, second)).json()["items"][0]
        assert item["viewing"] and item["typing"] == "none" and item["typing_expires_at"] is None
        assert (await control_snapshot(case))[0]["assignee_membership_id"] == case.operator_memberships[1]


async def test_financial_suspension_removes_reply_typing_but_keeps_authorized_note_view(control_case):
    case, first, second = control_case, control_case.operators[0], control_case.operators[1]
    assert (await control(case, first, "claim")).status_code == 200
    async with opened_stream(case, first) as (_, opened):
        token = frame(opened.ready)[1]["connection_token"]
        assert (await heartbeat(case, first, token, 1, typing="reply")).status_code == 200
        async with tenant_session(case.base.engine, case.tenant) as session:
            await session.execute(update(bm.subscriptions).where(bm.subscriptions.c.tenant_id == case.tenant)
                .values(state="suspended", control_version=bm.subscriptions.c.control_version + 1))
        assert (await colleagues(case, second)).json()["items"][0]["typing"] == "none"
        assert (await heartbeat(case, first, token, 2, typing="none")).status_code == 200
        async with case.base.admin.begin() as connection:
            # Owned fixture time only, not a sleep or another tenant's data.
            await connection.execute(text("SET CONSTRAINTS ALL IMMEDIATE"))
            await connection.execute(text("ALTER TABLE public.inbox_presence DISABLE TRIGGER inbox_presence_guard"))
            await connection.execute(update(rt.presence).where(rt.presence.c.connection_id == opened.connection_id)
                .values(updated_at=func.clock_timestamp() - text("interval '6 seconds'"),
                    created_at=func.clock_timestamp() - text("interval '10 seconds'"),
                    view_expires_at=func.clock_timestamp() + text("interval '20 seconds'")))
            await connection.execute(text("SET CONSTRAINTS ALL IMMEDIATE"))
            await connection.execute(text("ALTER TABLE public.inbox_presence ENABLE TRIGGER inbox_presence_guard"))
        assert (await heartbeat(case, first, token, 3, typing="note")).status_code == 200
        assert (await colleagues(case, second)).json()["items"][0]["typing"] == "note"


async def test_view_ttl_and_closed_connection_hide_hints_without_changing_customer_state(control_case):
    case = control_case
    async with opened_stream(case, case.operators[0]) as (request, opened):
        token = frame(opened.ready)[1]["connection_token"]
        before = await domain_snapshot(case)
        assert (await heartbeat(case, case.operators[0], token, 1, typing="note")).status_code == 200
        async with case.base.admin.begin() as connection:
            await connection.execute(text("SET CONSTRAINTS ALL IMMEDIATE"))
            await connection.execute(text("ALTER TABLE public.inbox_presence DISABLE TRIGGER inbox_presence_guard"))
            await connection.execute(update(rt.presence).where(rt.presence.c.connection_id == opened.connection_id)
                .values(created_at=func.clock_timestamp() - text("interval '40 seconds'"),
                    updated_at=func.clock_timestamp() - text("interval '35 seconds'"),
                    view_expires_at=func.clock_timestamp() - text("interval '5 seconds'"),
                    typing_expires_at=func.clock_timestamp() - text("interval '27 seconds'")))
            await connection.execute(text("SET CONSTRAINTS ALL IMMEDIATE"))
            await connection.execute(text("ALTER TABLE public.inbox_presence ENABLE TRIGGER inbox_presence_guard"))
        assert (await colleagues(case, case.operators[1])).json()["items"] == []
        await ir.close_stream(request, opened)
        late = await heartbeat(case, case.operators[0], token, 2, typing="note")
        assert late.status_code == 410 and late.json()["error"]["code"] == "presence_connection_closed"
        assert await domain_snapshot(case) == before


async def test_token_from_other_original_actor_or_missing_csrf_cannot_change_presence(control_case):
    case = control_case
    async with opened_stream(case, case.operators[0]) as (_, opened):
        token = frame(opened.ready)[1]["connection_token"]
        other = await heartbeat(case, case.operators[1], token, 1, typing="note")
        assert other.status_code == 422 and other.json()["error"]["code"] == "invalid_presence_token"
        denied = await case.operators[0].post(f"/v1/conversations/{case.conversation_id}/presence",
            headers={"X-CSRF-Token": "invalid"}, json={"viewing": True, "typing": "note", "connection_token": token, "sequence": 1})
        assert denied.status_code == 403 and denied.json()["error"]["code"] == "csrf_invalid"
        async with tenant_session(case.base.engine, case.tenant) as session:
            assert await session.scalar(select(func.count()).select_from(rt.presence)) == 0
