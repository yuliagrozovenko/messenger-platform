"""Original financial authority after owned PostgreSQL and provider waits.

Only fixture-owned tenant, merchant and identity rows participate. The lock
barrier proves this request is actually blocked by this test's backend; provider
barriers exercise the durable commit-to-response boundary without network I/O.
"""
import asyncio
from uuid import UUID

import httpx
import pytest
from sqlalchemy import func, select, text, update

from messenger_platform_api import billing_models as bm
from messenger_platform_api import billing_payment_models as pm
from messenger_platform_api import billing_refund_models as rm
from messenger_platform_api import identity_models as im
from messenger_platform_api.db import tenant_session
from billing_payment_fixture import (
    CHECKOUTS,
    billing_case as _billing_fixture,
    db_case as _database_fixture,
    identity_case as _identity_fixture,
    payment_case as _payment_fixture,
)
from test_billing_allocations import observe_guard
from test_billing_refunds_api import (
    DISPUTES, REFUNDS, confirm, financial, issue, paid, snapshot,
)
from test_identity import ORIGIN
from test_mfa_recovery import recovery_login
from test_send_authorization_races import drain, sender, wait_for_owned_lock

payment_case = _payment_fixture
billing_case = _billing_fixture
identity_case = _identity_fixture
db_case = _database_fixture


async def session_identifier(case):
    response = await case.client.get("/v1/auth/me")
    assert response.status_code == 200
    return UUID(response.json()["session_id"])


async def remove_original_authority(case, identifier, mutation):
    # Identity uses a separate role/transaction and does not need the held
    # tenant subscription guard. No shared PostgreSQL roles are modified.
    values = {"revoked_at": func.clock_timestamp()} if mutation == "session" else {"mfa_verified": False}
    async with case.engine.begin() as connection:
        result = await connection.execute(update(im.sessions).where(
            im.sessions.c.id == identifier).values(**values))
        assert result.rowcount == 1


def assert_authority_denied(response, mutation):
    assert response.status_code == (401 if mutation == "session" else 403)
    assert response.json()["error"]["code"] == ("session_invalid" if mutation == "session" else "mfa_required")
    assert set(response.json()) == {"error"}


async def operation_request(case, operation):
    """Prepare independent evidence before installing this operation's barrier."""
    payment = await paid(case)
    context = {"payment": payment}
    if operation in {"refund_replay", "refund_confirm", "refund_reconcile", "refund_read"}:
        issued = await issue(case, payment, key="authority-refund")
        assert issued.status_code == 201
        context["refund_id"] = issued.json()["id"]
    if operation in {"dispute_replay", "dispute_resolve", "dispute_read"}:
        opened = await case.client.post(f"{CHECKOUTS}/{payment['id']}/dispute",
            headers={"Idempotency-Key": "authority-dispute"}, json={"expected_version": 3})
        assert opened.status_code == 201
        context["dispute_id"] = (await financial(case, payment))["dispute"]["id"]

    def request():
        if operation in {"refund_issue", "refund_replay"}:
            return issue(case, payment, key="authority-refund")
        if operation == "refund_confirm":
            return confirm(case, context["refund_id"])
        if operation == "refund_reconcile":
            return case.client.post(f"{REFUNDS}/{context['refund_id']}/reconcile",
                headers={"Idempotency-Key": "authority-reconcile"}, json={})
        if operation in {"dispute_open", "dispute_replay"}:
            return case.client.post(f"{CHECKOUTS}/{payment['id']}/dispute",
                headers={"Idempotency-Key": "authority-dispute"}, json={"expected_version": 3})
        if operation == "dispute_resolve":
            return case.client.post(f"{DISPUTES}/{context['dispute_id']}/simulate", json={"outcome": "won"})
        if operation == "refund_read":
            return case.client.get(f"{REFUNDS}/{context['refund_id']}")
        if operation == "dispute_read":
            return case.client.get(f"{DISPUTES}/{context['dispute_id']}")
        raise AssertionError("Unknown authority operation")

    return request, context


@pytest.mark.parametrize("operation", [
    "refund_issue", "refund_replay", "refund_confirm", "refund_reconcile",
    "dispute_open", "dispute_replay", "dispute_resolve", "refund_read", "dispute_read",
])
@pytest.mark.parametrize("mutation", ["session", "mfa"])
async def test_financial_commands_and_reads_recheck_original_authority_after_actual_subscription_wait(
        payment_case, monkeypatch, operation, mutation):
    case = payment_case
    request, _ = await operation_request(case, operation)
    original_session = await session_identifier(case)
    before = await snapshot(case)
    waiting, backend = observe_guard(monkeypatch)
    pending = None
    try:
        async with tenant_session(case.base.engine, case.tenant) as blocker:
            blocker_pid = await blocker.scalar(text("SELECT pg_backend_pid()"))
            await blocker.execute(select(bm.subscriptions).with_for_update())
            pending = asyncio.create_task(sender(request()))
            await wait_for_owned_lock(case.base.admin, waiting, backend, blocker_pid)
            await remove_original_authority(case, original_session, mutation)
        assert_authority_denied(await asyncio.wait_for(pending, 5), mutation)
    finally:
        if pending is not None:
            await drain(pending)
    # Neither the durable command nor independent provider truth may change
    # when authorization is lost before the command's commit boundary.
    assert await snapshot(case) == before


PROVIDER_OPERATIONS = [
    ("refund_issue", "create_refund", "billing.refund"),
    ("refund_confirm", "confirm_refund", "billing.fake_refund_confirm"),
    ("dispute_open", "open_dispute", "billing.fake_dispute_open"),
    ("dispute_resolve", "resolve_dispute", "billing.fake_dispute_resolve"),
]


@pytest.mark.parametrize("operation,method,action", PROVIDER_OPERATIONS)
@pytest.mark.parametrize("mutation", ["session", "mfa"])
async def test_committed_financial_effect_survives_provider_wait_but_original_response_authority_does_not(
        payment_case, monkeypatch, operation, method, action, mutation):
    case = payment_case
    request, context = await operation_request(case, operation)
    original_session = await session_identifier(case)
    before = await snapshot(case)
    original = getattr(case.fake_provider, method)
    entered, resume = asyncio.Event(), asyncio.Event()
    calls = []

    async def provider_wait(*args, **kwargs):
        # A separate tenant transaction can acquire the writer guard NOWAIT:
        # authorization and its exact command are already durable, no tenant
        # row locks are held across the independent provider call.
        async with tenant_session(case.base.engine, case.tenant) as session:
            await session.execute(select(bm.subscriptions).with_for_update(nowait=True))
            rows = (await session.execute(select(bm.changes).where(
                bm.changes.c.action == action))).mappings().all()
            assert len(rows) == 1
            assert rows[0]["actor_session_id"] == original_session
            assert rows[0]["actor_membership_id"] == case.member_id
            calls.append(rows[0]["id"])
        entered.set()
        await resume.wait()
        return await original(*args, **kwargs)

    monkeypatch.setattr(case.fake_provider, method, provider_wait)
    pending = asyncio.create_task(request())
    try:
        await asyncio.wait_for(entered.wait(), 5)
        await remove_original_authority(case, original_session, mutation)
        resume.set()
        assert_authority_denied(await asyncio.wait_for(pending, 10), mutation)
    finally:
        resume.set()
        await drain(pending)
    assert len(calls) == 1
    after = await snapshot(case)
    # Accepted authorization still executes exactly once. The denied HTTP
    # response must not roll back or erase provider truth/paid evidence.
    assert after[pm.facts.name] == before[pm.facts.name]
    assert after[pm.invoices.name] == before[pm.invoices.name]
    assert after[pm.fake_objects.name] == before[pm.fake_objects.name]
    if operation == "refund_issue":
        assert len(after[rm.refund_attempts.name]) == len(after[rm.fake_refunds.name]) == 1
        assert after[rm.refund_attempts.name][0]["state"] == "pending"
        assert after[rm.refund_facts.name] == []
    elif operation == "refund_confirm":
        assert after[rm.refund_attempts.name][0]["id"] == UUID(context["refund_id"])
        assert after[rm.refund_attempts.name][0]["state"] == "confirmed"
        assert len(after[rm.refund_facts.name]) == 1
        assert after[rm.fake_refunds.name][0]["state"] == "succeeded"
    elif operation == "dispute_open":
        assert len(after[rm.fake_disputes.name]) == len(after[rm.dispute_facts.name]) == 1
        assert after[rm.dispute_facts.name][0]["status"] == "opened"
        assert len(after[rm.financial_blocks.name]) == 1
    else:
        assert after[rm.fake_disputes.name][0]["id"] == UUID(context["dispute_id"])
        assert after[rm.fake_disputes.name][0]["status"] == "won"
        assert {row["status"] for row in after[rm.dispute_facts.name]} == {"opened", "won"}
        assert len(after[rm.financial_blocks.name]) == 1


@pytest.mark.parametrize("operation,method,action", [
    ("refund_issue", "create_refund", "billing.refund"),
    ("dispute_open", "open_dispute", "billing.fake_dispute_open"),
])
async def test_fresh_mfa_session_cannot_replace_the_original_waiting_request_but_can_replay_its_actor_command(
        payment_case, monkeypatch, operation, method, action):
    case = payment_case
    request, context = await operation_request(case, operation)
    original_session = await session_identifier(case)
    original = getattr(case.fake_provider, method)
    entered, resume = asyncio.Event(), asyncio.Event()

    async def provider_wait(*args, **kwargs):
        entered.set()
        await resume.wait()
        return await original(*args, **kwargs)

    monkeypatch.setattr(case.fake_provider, method, provider_wait)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=case.billing_app),
            base_url=ORIGIN, headers={"Origin": ORIGIN, "X-Workspace-ID": str(case.tenant)}) as fresh:
        pending = asyncio.create_task(request())
        try:
            await asyncio.wait_for(entered.wait(), 5)
            # Actual recovery login creates another MFA session for the same
            # user and revokes prior sessions, including the blocked request's.
            logged_in = await recovery_login(case, case.email, case.recovery[0], fresh)
            assert logged_in.status_code == 200
            assert UUID(logged_in.json()["session_id"]) != original_session
            resume.set()
            assert_authority_denied(await asyncio.wait_for(pending, 10), "session")
        finally:
            resume.set()
            await drain(pending)
        monkeypatch.setattr(case.fake_provider, method, original)
        before = await snapshot(case)
        command = next(row for row in before[bm.changes.name] if row["action"] == action)
        assert command["actor_session_id"] == original_session
        payment = context["payment"]
        if operation == "refund_issue":
            replay = await issue(case, payment, key="authority-refund", client=fresh)
            assert replay.status_code == 201
            assert replay.json() == command["response_snapshot"]
        else:
            replay = await fresh.post(f"{CHECKOUTS}/{payment['id']}/dispute",
                headers={"Idempotency-Key": "authority-dispute"}, json={"expected_version": 3})
            assert replay.status_code == 201
            assert replay.json()["command_id"] == str(command["id"])
            assert replay.json()["control_version"] == command["response_snapshot"]["control_version"]
        after = await snapshot(case)
        assert after[bm.subscriptions.name] == before[bm.subscriptions.name]
        assert after[bm.changes.name] == before[bm.changes.name]
        for table in (rm.refund_facts, rm.dispute_facts, rm.financial_blocks, pm.fake_events,
                      rm.fake_refunds, rm.fake_disputes):
            assert after[table.name] == before[table.name]
