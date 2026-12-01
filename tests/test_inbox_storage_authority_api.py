"""Sealed Inbox writer cutover on actual PostgreSQL; no external channel I/O."""
import asyncio
from types import SimpleNamespace
from uuid import UUID, uuid4

import pytest
from fastapi import HTTPException
from sqlalchemy import func, insert, select, text, update
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncSession

from messenger_platform_api import (
    billing_models as bm, conversation_models as cm, inbox_collaboration_core as core,
    inbox_collaboration_models as ic, inbox_realtime_models as rt, inbox_storage_models as storage, models as m,
)
from messenger_platform_api.db import tenant_session
from test_identity import identity_case as _identity_fixture
from test_inbox_attention import connector, incoming
from test_inbox_catalog import domain_snapshot, label_create, reply_create
from test_inbox_control import control_case as _control_fixture
from test_inbox_search import note_create
from test_postgres import db_case as _database_fixture
from test_send_authorization_races import drain, sender, sender_context, wait_for_owned_lock

db_case = _database_fixture
identity_case = _identity_fixture
control_case = _control_fixture


async def storage_snapshot(case):
    async with tenant_session(case.base.engine, case.tenant) as session:
        result = {}
        for table in (*ic.TENANT_TABLES, *rt.TENANT_TABLES, cm.conversations):
            ordering = table.c.id if "id" in table.c else table.c.tenant_id
            result[table.name] = [dict(row) for row in (await session.execute(select(table)
                .where(table.c.tenant_id == case.tenant).order_by(ordering))).mappings()]
        result["private_sequences"] = list((await session.execute(select(m.accounts.c.id,
            m.accounts.c.next_inbox_sequence).where(m.accounts.c.tenant_id == case.tenant)
            .order_by(m.accounts.c.id))).all())
        result["private_audit"] = [dict(row) for row in (await session.execute(select(m.audit)
            .where(m.audit.c.tenant_id == case.tenant, m.audit.c.action.like("inbox.%"))
            .order_by(m.audit.c.id))).mappings()]
    # Protected evidence has no runtime SELECT grant. Exact fixture-tenant
    # administrator reads also prove rollback/replay does not leak proof rows.
    async with case.base.admin.connect() as connection:
        for table in storage.TENANT_TABLES:
            result[table.name] = [dict(row) for row in (await connection.execute(select(table)
                .where(table.c.tenant_id == case.tenant).order_by(*table.primary_key.columns))).mappings()]
    result["shadow"] = result[storage.resource_usage.name]
    return result


def assert_exact_shadow(snapshot):
    usage, = snapshot[ic.resource_usage.name]
    shadow, = snapshot["shadow"]
    assert shadow["inbox_measured_bytes"] == usage["retained_content_bytes"]
    for name in core.RESOURCE_COUNTERS:
        assert shadow["inbox_measured_" + name] == usage[name]
    assert usage["policy_version"] == 1
    for name in ("media_payload_reserved_bytes", "media_payload_retained_bytes",
            "media_metadata_reserved_bytes", "media_metadata_retained_bytes"):
        assert shadow[name] == 0


async def lower_cap(case, cap, *, suspended=False):
    async with case.base.admin.begin() as connection:
        await connection.execute(update(bm.subscriptions).where(bm.subscriptions.c.tenant_id == case.tenant)
            .values(storage_bytes_limit=cap, **({"state": "suspended"} if suspended else {})))


@pytest.mark.parametrize(("message", "state", "status"), [
    ("inbox_storage_limit", "23514", 409),
    ("inbox_resource_limit", "23514", 429),
    ("prefix inbox_storage_limit", "23514", None),
    ("inbox_storage_limit", "42501", None),
    ("inbox_storage_cleanup_invalid", "23514", None),
])
async def test_only_exact_server_limit_messages_keep_existing_http_contract(message, state, status):
    cause = RuntimeError("synthetic database detail")
    cause.message = message
    original = RuntimeError("never expose database detail")
    original.sqlstate, original.__cause__ = state, cause
    failure = DBAPIError(None, None, original)

    class BrokenSession:
        async def execute(self, *args):
            raise failure

    with pytest.raises(HTTPException if status else DBAPIError) as error:
        await core._storage_rpc(SimpleNamespace(session=BrokenSession()), "SELECT synthetic", {})
    if status:
        assert (error.value.status_code, error.value.detail) == (status, message)
    else:
        assert error.value is failure


async def test_real_cross_account_cap_race_rolls_back_losing_source_receipt_shadow_and_feed(control_case, monkeypatch):
    case = control_case
    other_account, other_conversation = UUID(await case.account(case.owner)), uuid4()
    async with tenant_session(case.base.engine, case.tenant) as session:
        await session.execute(insert(cm.conversations).values(id=other_conversation, tenant_id=case.tenant,
            account_id=other_account, destination_kind="chat", destination_id="synthetic-storage-race", synthetic=True))
    payload = "Synthetic Unicode storage заметка 🌟"
    assert (await note_create(case, text=payload, key="storage-cap-0000")).status_code == 201
    before = await storage_snapshot(case)
    change, = before[ic.changes.name]
    usage, = before[ic.resource_usage.name]
    growth = len(payload.encode("utf-8")) + change["retained_metadata_bytes"]
    await lower_cap(case, usage["retained_content_bytes"] + growth)
    waiting, backends, execute = asyncio.Event(), {}, AsyncSession.execute

    async def observed(session, statement, *args, **kwargs):
        if sender_context.get() and str(statement).startswith("SELECT billing_subscriptions."):
            pid = (await execute(session, text("SELECT pg_backend_pid()"))).scalar_one()
            backends[pid] = {"pid": pid}
            if len(backends) == 2:
                waiting.set()
        return await execute(session, statement, *args, **kwargs)

    monkeypatch.setattr(AsyncSession, "execute", observed)
    pending = []
    try:
        async with case.base.admin.begin() as blocker:
            blocker_pid = await blocker.scalar(text("SELECT pg_backend_pid()"))
            await blocker.execute(select(bm.subscriptions).where(bm.subscriptions.c.tenant_id == case.tenant)
                .with_for_update())
            pending = [asyncio.create_task(sender(case.owner.post(f"/v1/conversations/{conversation}/notes",
                headers={"Idempotency-Key": f"storage-cap-{index:04d}"}, json={"text": payload})))
                for index, conversation in enumerate((case.conversation_id, other_conversation), 1)]
            await asyncio.wait_for(waiting.wait(), 5)
            async def inspect_owned_queue():
                # A later waiter can be soft-blocked by an earlier waiter,
                # rather than naming the granted lock holder directly.
                async with case.base.admin.connect() as observer:
                    while True:
                        await observer.execute(text("SELECT pg_stat_clear_snapshot()"))
                        rows = (await observer.execute(text("""SELECT pid,wait_event_type,pg_blocking_pids(pid) AS blockers
                            FROM pg_stat_activity WHERE pid=ANY(:pids)"""), {"pids": list(backends)})).mappings().all()
                        graph = {row["pid"]: row["blockers"] for row in rows}
                        def reaches_blocker(pid, seen):
                            return pid == blocker_pid or pid not in seen and any(
                                reaches_blocker(parent, seen | {pid}) for parent in graph.get(pid, ()))
                        if (len(rows) == 2 and all(row["wait_event_type"] == "Lock" and
                                reaches_blocker(row["pid"], set()) for row in rows)):
                            return
                        await asyncio.sleep(0.02)
            await asyncio.wait_for(inspect_owned_queue(), 5)
        responses = await asyncio.wait_for(asyncio.gather(*pending), 10)
    finally:
        for task in pending:
            await drain(task)
    assert sorted(response.status_code for response in responses) == [201, 409]
    rejected = next(response for response in responses if response.status_code == 409)
    assert rejected.json()["error"]["code"] == "inbox_storage_limit"
    after = await storage_snapshot(case)
    assert len(after[ic.notes.name]) == len(after[ic.note_revisions.name]) == len(after[ic.changes.name]) == 2
    assert len(after["private_audit"]) == 2
    assert after[ic.resource_usage.name][0]["retained_content_bytes"] == usage["retained_content_bytes"] + growth
    assert_exact_shadow(after)


@pytest.mark.parametrize("kind", ["note", "label", "saved_reply"])
async def test_zero_cap_rejects_new_intent_atomically_even_when_payload_charge_is_zero(control_case, kind):
    case = control_case
    await lower_cap(case, 0)
    before, domain_before = await storage_snapshot(case), await domain_snapshot(case)
    response = await {"note": lambda: note_create(case), "label": lambda: label_create(case),
        "saved_reply": lambda: reply_create(case)}[kind]()
    assert response.status_code == 409 and response.json()["error"]["code"] == "inbox_storage_limit"
    assert await storage_snapshot(case) == before
    assert await domain_snapshot(case) == domain_before


@pytest.mark.parametrize("kind", ["note", "label", "saved_reply"])
async def test_existing_first_cleanup_and_exact_replay_work_above_cap_without_active_billing(control_case, kind):
    case = control_case
    created = await {"note": lambda: note_create(case, key="cleanup-original"),
        "label": lambda: label_create(case, key="cleanup-original"),
        "saved_reply": lambda: reply_create(case, key="cleanup-original")}[kind]()
    assert created.status_code == 201
    response_key = {"note": None, "label": "label", "saved_reply": "saved_reply"}[kind]
    identifier = created.json()[response_key]["id"] if response_key else created.json()["id"]
    route = {"note": f"/v1/inbox-notes/{identifier}/redact", "label": f"/v1/inbox-labels/{identifier}/archive",
        "saved_reply": f"/v1/saved-replies/{identifier}/archive"}[kind]
    before = await storage_snapshot(case)
    await lower_cap(case, 0, suspended=True)
    original_replay = await {"note": lambda: note_create(case, key="cleanup-original"),
        "label": lambda: label_create(case, key="cleanup-original"),
        "saved_reply": lambda: reply_create(case, key="cleanup-original")}[kind]()
    assert original_replay.status_code == 201 and original_replay.json() == created.json()
    assert await storage_snapshot(case) == before
    cleaned = await case.owner.post(route, headers={"Idempotency-Key": "cleanup-first"}, json={"expected_version": 1})
    assert cleaned.status_code == 200
    after = await storage_snapshot(case)
    assert after[ic.resource_usage.name][0]["retained_content_bytes"] > before[ic.resource_usage.name][0]["retained_content_bytes"]
    assert len(after[ic.changes.name]) == 2
    assert_exact_shadow(after)
    replay = await case.owner.post(route, headers={"Idempotency-Key": "cleanup-first"}, json={"expected_version": 1})
    assert replay.status_code == 200 and replay.json() == cleaned.json()
    repeated = await case.owner.post(route, headers={"Idempotency-Key": "cleanup-second"}, json={"expected_version": 2})
    assert repeated.status_code == 409
    assert await storage_snapshot(case) == after
    if kind == "note":
        assert any(row["body"] is not None for row in after[ic.note_revisions.name])
    elif kind == "saved_reply":
        assert any(row["body"] is not None for row in after[ic.saved_reply_revisions.name])


@pytest.mark.parametrize("operation", ["direct_cache", "source_without_charge", "charge_without_source"])
async def test_runtime_cannot_forge_cache_or_commit_unpaired_source_and_charge(control_case, operation):
    case = control_case
    assert (await label_create(case, key="seed-forgery")).status_code == 201
    before = await storage_snapshot(case)
    async with tenant_session(case.base.engine, case.tenant) as session:
        user_id = await session.scalar(select(m.memberships.c.user_id).where(m.memberships.c.id == case.owner_membership))
    with pytest.raises(DBAPIError) as error:
        async with tenant_session(case.base.engine, case.tenant) as session:
            if operation == "direct_cache":
                await session.execute(update(ic.resource_usage).where(ic.resource_usage.c.tenant_id == case.tenant)
                    .values(retained_content_bytes=ic.resource_usage.c.retained_content_bytes + 1))
            else:
                await session.execute(text("SELECT * FROM public.inbox_storage_prepare(:tenant)"), {"tenant": case.tenant})
                if operation == "source_without_charge":
                    await session.execute(insert(ic.labels).values(id=uuid4(), tenant_id=case.tenant,
                        account_id=case.account_id, name="Synthetic forged source", name_key="synthetic forged source",
                        color="blue", version=1, creator_user_id=user_id, creator_membership_id=case.owner_membership,
                        synthetic=True))
                else:
                    await session.execute(text("SELECT * FROM public.inbox_storage_charge(:tenant,0,0,0,0,0,1)"),
                        {"tenant": case.tenant})
                await session.execute(text("SET CONSTRAINTS ALL IMMEDIATE"))
    assert error.value.orig.sqlstate == ("42501" if operation == "direct_cache" else "23514")
    assert await storage_snapshot(case) == before


async def test_original_cookie_revalidated_after_real_sealed_prepare_usage_wait(control_case, monkeypatch):
    case = control_case
    assert (await note_create(case, key="usage-wait-seed")).status_code == 201
    before, waiting, backend = await storage_snapshot(case), asyncio.Event(), {}
    execute = AsyncSession.execute

    async def observed(session, statement, *args, **kwargs):
        if (sender_context.get() and "FROM public.inbox_storage_prepare(" in str(statement)
                and not waiting.is_set()):
            backend["pid"] = (await execute(session, text("SELECT pg_backend_pid()"))).scalar_one()
            waiting.set()
        return await execute(session, statement, *args, **kwargs)

    monkeypatch.setattr(AsyncSession, "execute", observed)
    pending = None
    try:
        async with case.base.admin.begin() as blocker:
            blocker_pid = await blocker.scalar(text("SELECT pg_backend_pid()"))
            await blocker.execute(select(ic.resource_usage).where(ic.resource_usage.c.tenant_id == case.tenant)
                .with_for_update())
            pending = asyncio.create_task(sender(note_create(case, key="usage-wait-revoked")))
            await wait_for_owned_lock(case.base.admin, waiting, backend, blocker_pid)
            assert (await case.owner.post("/v1/auth/logout")).status_code == 204
        response = await asyncio.wait_for(pending, 5)
        assert response.status_code == 401
        assert await storage_snapshot(case) == before
    finally:
        if pending is not None:
            await drain(pending)


async def test_existing_read_marker_advance_is_prepared_without_extra_marker_charge(control_case):
    case = control_case
    grant = await connector(case)
    first = await incoming(case, grant)
    route = f"/v1/conversations/{case.conversation_id}/seen"
    assert (await case.owner.post(route, json={"incoming_sequence": first["conversation_sequence"]})).status_code == 200
    before = await storage_snapshot(case)
    second = await incoming(case, grant)
    advanced = await case.owner.post(route, json={"incoming_sequence": second["conversation_sequence"]})
    assert advanced.status_code == 200 and not advanced.json()["attention"]["unread"]
    after = await storage_snapshot(case)
    for name in ("retained_content_bytes", *core.RESOURCE_COUNTERS):
        assert after[ic.resource_usage.name][0][name] == before[ic.resource_usage.name][0][name]
    assert after[ic.read_markers.name][0]["seen_inbound_sequence"] == second["conversation_sequence"]
    assert_exact_shadow(after)


async def test_existing_unseen_mention_receipt_gets_prepared_before_zero_growth_update(control_case):
    case = control_case
    created = await note_create(case, targets=[case.operator_memberships[0]], key="unseen-receipt-note")
    assert created.status_code == 201
    async with tenant_session(case.base.engine, case.tenant) as session:
        await session.execute(select(m.accounts).where(m.accounts.c.id == case.account_id)
            .with_for_update(key_share=True))
        await session.execute(select(m.memberships).where(m.memberships.c.id == case.operator_memberships[0])
            .with_for_update(read=True))
        mention = (await session.execute(select(ic.note_mentions))).mappings().one()
        await session.execute(text("SELECT * FROM public.inbox_storage_prepare(:tenant)"), {"tenant": case.tenant})
        await session.execute(text("SELECT * FROM public.inbox_storage_charge(:tenant,0,0,0,0,1)"),
            {"tenant": case.tenant})
        receipt_id = uuid4()
        await session.execute(insert(ic.mention_receipts).values(id=receipt_id, tenant_id=case.tenant,
            account_id=case.account_id, mention_id=mention["id"],
            target_membership_id=mention["target_membership_id"], target_user_id=mention["target_user_id"],
            target_membership_generation=mention["target_membership_generation"], seen_at=None, synthetic=True))
    before = await storage_snapshot(case)
    response = await case.operators[0].post(f"/v1/inbox-mentions/{mention['id']}/seen", json={})
    assert response.status_code == 200 and response.json()["seen_at"]
    after = await storage_snapshot(case)
    assert len(after[ic.mention_receipts.name]) == 1
    assert after[ic.mention_receipts.name][0]["id"] == receipt_id
    assert after[ic.mention_receipts.name][0]["seen_at"] is not None
    for name in ("retained_content_bytes", *core.RESOURCE_COUNTERS):
        assert after[ic.resource_usage.name][0][name] == before[ic.resource_usage.name][0][name]
    assert_exact_shadow(after)


async def test_private_resource_wire_policy_and_exact_utf8_charge_remain_policy_one(control_case):
    case, payload = control_case, "Synthetic 私用 🌟"
    assert (await note_create(case, text=payload, key="policy-one")).status_code == 201
    snapshot = await storage_snapshot(case)
    usage, = snapshot[ic.resource_usage.name]
    receipt, = snapshot[ic.changes.name]
    # The pure codec remains revoked from the runtime role; inspect the exact
    # fixture receipt through the test administrator, without widening grants.
    async with case.base.admin.connect() as connection:
        measured = await connection.scalar(text("SELECT octet_length(public.inbox_change_metadata_v1(c)) "
            "FROM public.inbox_changes c WHERE c.id=:id AND c.tenant_id=:tenant"),
            {"id": receipt["id"], "tenant": case.tenant})
    async with tenant_session(case.base.engine, case.tenant) as session:
        assert await session.scalar(select(func.count()).select_from(m.usage)) == 0
    assert measured == receipt["retained_metadata_bytes"]
    assert usage["retained_content_bytes"] == len(payload.encode("utf-8")) + measured
    result = (await case.owner.get("/v1/inbox-resources")).json()
    assert set(result) == {"policy_version", "meter", "retained_content_bytes", "storage_bytes_limit",
        "counters", "limits", "partial_meter"}
    assert result["policy_version"] == 1 and result["meter"] == "retained_inbox_logical_utf8" and result["partial_meter"]
    assert result["retained_content_bytes"] == usage["retained_content_bytes"]
    assert result["counters"] == {name: usage[name] for name in core.RESOURCE_COUNTERS}
    assert_exact_shadow(snapshot)
