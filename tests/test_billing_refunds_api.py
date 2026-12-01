"""Actual owner refund commands and financial reads over independent fake truth."""
import asyncio
import json
from uuid import UUID, uuid4

import httpx
import pytest
from pydantic import ValidationError
from sqlalchemy import func, insert, select, text, update

from messenger_platform_api import billing_models as bm, billing_payment_models as pm, billing_refund_models as rm
from messenger_platform_api import identity_models as im, models as m
from messenger_platform_api.billing_refunds import RefundRequest
from messenger_platform_api.db import tenant_session
from billing_payment_fixture import (CHECKOUTS, checkout, simulate,
    payment_case as _payment_fixture, billing_case as _billing_fixture,
    identity_case as _identity_fixture, db_case as _database_fixture)
from test_billing_allocations import observe_guard
from test_billing_api import role_fixture
from test_identity import ORIGIN
from test_send_authorization_races import drain, sender, wait_for_owned_lock

payment_case = _payment_fixture
billing_case = _billing_fixture
identity_case = _identity_fixture
db_case = _database_fixture
REFUNDS = "/v1/billing/refunds"
DISPUTES = "/v1/billing/disputes"
BLOCKS = "/v1/billing/financial-blocks"


@pytest.mark.parametrize("amount", [True, False, "1", 1.0, 0, -1, 10**12+1])
def test_refund_request_rejects_coercion_nonpositive_or_unbounded_money(amount):
    with pytest.raises(ValidationError):
        RefundRequest(expected_version=1, payment_attempt_id=uuid4(), amount_minor=amount)


@pytest.mark.parametrize("field", ["currency", "merchant_id", "tenant_id", "provider_refund_id",
                                   "provider_key", "actor_user_id", "invoice_id"])
def test_refund_request_cannot_accept_client_financial_authority(field):
    with pytest.raises(ValidationError):
        RefundRequest(expected_version=1, payment_attempt_id=uuid4(), amount_minor=1, **{field: str(uuid4())})


async def paid(case):
    issued = await checkout(case)
    assert issued.status_code == 201
    confirmed = await simulate(case, issued.json()["id"])
    assert confirmed.status_code == 200 and confirmed.json()["state"] == "applied"
    return confirmed.json()


async def issue(case, payment, *, amount=1000, version=3, key="owner-refund", client=None, **extra):
    return await (client or case.client).post(REFUNDS,
        headers={"Idempotency-Key": key} if key is not None else {},
        json={"expected_version": version, "payment_attempt_id": payment["id"], "amount_minor": amount, **extra})


async def confirm(case, identifier, *, outcome="succeeded", client=None):
    return await (client or case.client).post(f"{REFUNDS}/{identifier}/simulate", json={"outcome": outcome})


async def financial(case, payment):
    response = await case.client.get(f"{CHECKOUTS}/{payment['id']}/financial")
    assert response.status_code == 200
    return response.json()


async def subscription(case):
    response = await case.client.get("/v1/billing/subscription")
    assert response.status_code == 200
    return response.json()


async def snapshot(case):
    async with tenant_session(case.base.engine, case.tenant) as session:
        result = {table.name: [dict(row) for row in (await session.execute(select(table)
            .order_by(table.c.id))).mappings()] for table in
            (bm.subscriptions, bm.changes, pm.invoices, pm.facts, *rm.TENANT_TABLES)}
    async with case.base.admin.connect() as connection:
        for table in (pm.fake_objects, pm.fake_events, *rm.MERCHANT_TABLES):
            result[table.name] = [dict(row) for row in (await connection.execute(select(table).where(
                table.c.merchant_id == case.payment_merchant_id).order_by(table.c.id))).mappings()]
    return result


async def test_refund_commits_actor_reservation_and_frozen201_before_unlocked_provider_io(payment_case, monkeypatch):
    case = payment_case
    payment = await paid(case)
    original = case.fake_provider.create_refund
    observed = []

    async def independent_create(provider_key, parent_id, amount_minor, currency):
        async with tenant_session(case.base.engine, case.tenant) as session:
            sub = (await session.execute(select(bm.subscriptions).with_for_update(nowait=True))).mappings().one()
            row = (await session.execute(select(rm.refund_attempts))).mappings().one()
            journal = (await session.execute(select(bm.changes).where(bm.changes.c.action == "billing.refund"))).mappings().one()
            assert sub["control_version"] == 4 and row["provider_key"] == provider_key
            assert (amount_minor, currency, parent_id) == (1000, "RUB", UUID(payment["provider_object_id"]))
            assert journal["actor_membership_id"] == case.member_id
            assert journal["response_snapshot"]["id"] == str(row["id"])
            observed.append(row["id"])
        return await original(provider_key, parent_id, amount_minor, currency)

    monkeypatch.setattr(case.fake_provider, "create_refund", independent_create)
    response = await issue(case, payment)
    assert response.status_code == 201
    frozen = response.json()
    assert set(frozen) == {"id", "payment_attempt_id", "invoice_id", "control_version", "provider", "synthetic"}
    assert frozen["control_version"] == 4 and frozen["synthetic"] is True
    view = (await case.client.get(f"{REFUNDS}/{frozen['id']}")).json()
    assert view["state"] == "pending" and view["amount_minor"] == 1000 and len(observed) == 1
    money = (await financial(case, payment))["balance"]
    assert money == {"paid_minor": payment["invoice"]["amount_minor"], "refunded_minor": 0,
                     "reserved_minor": 1000, "available_minor": payment["invoice"]["amount_minor"] - 1000}
    assert all(type(value) is int for value in money.values())
    for forbidden in ("provider_key", "request_hash", "secret_ciphertext", "raw_ciphertext", "actor_session_id"):
        assert forbidden not in json.dumps(view)


async def test_refund_same_key_concurrency_frozen_replay_and_changed_payload_conflict(payment_case):
    case = payment_case
    payment = await paid(case)
    responses = await asyncio.gather(*(issue(case, payment) for _ in range(3)))
    assert all(response.status_code == 201 and response.json() == responses[0].json() for response in responses)
    frozen = responses[0].json()
    assert (await confirm(case, frozen["id"])).json()["state"] == "confirmed"
    assert (await issue(case, payment)).json() == frozen
    before = await snapshot(case)
    changed = await issue(case, payment, amount=1001)
    assert changed.status_code == 409 and changed.json()["error"]["code"] == "idempotency_conflict"
    stale = await issue(case, payment, key="stale-version")
    assert stale.status_code == 409 and stale.json()["error"]["code"] == "billing_state_conflict"
    assert stale.json()["subscription"]["control_version"] == 4
    assert await snapshot(case) == before
    assert len(before[rm.refund_attempts.name]) == len(before[rm.refund_facts.name]) == len(before[rm.fake_refunds.name]) == 1


async def test_partial_then_full_refund_once_suspends_and_preserves_original_paid_evidence(payment_case):
    case = payment_case
    payment = await paid(case)
    before = await snapshot(case)
    first = await issue(case, payment, amount=1000)
    first_id = first.json()["id"]
    assert (await confirm(case, first_id)).json()["state"] == "confirmed"
    assert (await subscription(case))["state"] == "active"
    remaining = payment["invoice"]["amount_minor"] - 1000
    second = await issue(case, payment, amount=remaining, version=4, key="remaining-refund")
    assert second.status_code == 201
    assert (await confirm(case, second.json()["id"])).json()["state"] == "confirmed"
    current = await subscription(case)
    assert current["state"] == "suspended" and current["control_version"] == 6
    replay = await issue(case, payment, amount=remaining, version=4, key="remaining-refund")
    assert replay.status_code == 201 and replay.json() == second.json()
    for number in range(2):
        checked = await case.client.post(f"{REFUNDS}/{second.json()['id']}/reconcile",
            headers={"Idempotency-Key": "full-reconcile-" + str(number)}, json={})
        assert checked.status_code == 200 and checked.json()["state"] == "confirmed"
    assert (await subscription(case))["control_version"] == 6
    after = await snapshot(case)
    assert after[pm.invoices.name] == before[pm.invoices.name] and after[pm.facts.name] == before[pm.facts.name]
    assert after[pm.fake_objects.name] == before[pm.fake_objects.name]
    assert len(after[rm.refund_facts.name]) == 2 and len(after[rm.financial_blocks.name]) == 1
    assert (await financial(case, payment))["balance"]["available_minor"] == 0
    rejected = await issue(case, payment, amount=1, version=6, key="exhausted-refund")
    assert rejected.status_code == 409 and rejected.json()["error"]["code"] == "refund_balance_exceeded"


async def test_lost_refund_response_retains_reserve_and_recovers_one_remote_object(payment_case, monkeypatch):
    case = payment_case
    payment = await paid(case)
    original = case.fake_provider.create_refund
    remote_ids = []

    async def lost_after_commit(*args):
        row = await original(*args)
        remote_ids.append(row["id"])
        raise TimeoutError("synthetic refund response lost")

    monkeypatch.setattr(case.fake_provider, "create_refund", lost_after_commit)
    issued = await issue(case, payment, amount=payment["invoice"]["amount_minor"])
    assert issued.status_code == 201
    view = (await case.client.get(f"{REFUNDS}/{issued.json()['id']}")).json()
    assert view["state"] == "unknown" and view["provider_refund_id"] is None
    assert (await financial(case, payment))["balance"]["available_minor"] == 0
    monkeypatch.setattr(case.fake_provider, "create_refund", original)
    await case.fake_provider.confirm_refund(remote_ids[0], outcome="failed")
    recovered = await case.client.post(f"{REFUNDS}/{issued.json()['id']}/reconcile",
        headers={"Idempotency-Key": "lost-response-reconcile"}, json={})
    assert recovered.status_code == 200 and recovered.json()["state"] == "failed"
    assert recovered.json()["provider_refund_id"] == str(remote_ids[0])
    money = (await financial(case, payment))["balance"]
    assert money["available_minor"] == money["paid_minor"] and money["reserved_minor"] == 0
    rows = await snapshot(case)
    assert len(rows[rm.fake_refunds.name]) == 1 and rows[rm.refund_facts.name] == []


async def test_dispute_command_commits_parent_before_io_latest_revision_and_won_policy(payment_case, monkeypatch):
    case = payment_case
    payment = await paid(case)
    original = case.fake_provider.open_dispute
    observed = []

    async def independent_dispute(parent_id, **kwargs):
        async with tenant_session(case.base.engine, case.tenant) as session:
            sub = (await session.execute(select(bm.subscriptions).with_for_update(nowait=True))).mappings().one()
            command = (await session.execute(select(bm.changes).where(
                bm.changes.c.action == "billing.fake_dispute_open"))).mappings().one()
            assert sub["control_version"] == 4
            assert command["response_snapshot"]["provider_object_id"] == str(parent_id)
            assert command["response_snapshot"]["outcome"] is None
            observed.append(command["id"])
        return await original(parent_id, **kwargs)

    monkeypatch.setattr(case.fake_provider, "open_dispute", independent_dispute)
    route = f"{CHECKOUTS}/{payment['id']}/dispute"
    issued = await case.client.post(route, headers={"Idempotency-Key": "open-dispute"}, json={"expected_version": 3})
    assert issued.status_code == 201 and len(observed) == 1
    frozen = issued.json()
    assert set(frozen) == {"command_id", "payment_attempt_id", "invoice_id", "control_version", "provider", "synthetic"}
    projection = await financial(case, payment)
    dispute_id = projection["dispute"]["id"]
    assert projection["refund_blocked"] and projection["dispute"]["revision"] == 1
    blocked = await issue(case, payment, version=5)
    assert blocked.status_code == 409 and blocked.json()["error"]["code"] == "refund_dispute_blocked"
    won = await case.client.post(f"{DISPUTES}/{dispute_id}/simulate", json={"outcome": "won"})
    assert won.status_code == 200 and won.json()["status"] == "won" and won.json()["revision"] == 2
    latest = (await case.client.get(DISPUTES)).json()["items"]
    assert len(latest) == 1 and latest[0]["status"] == "won"
    assert (await case.client.get(f"{DISPUTES}/{dispute_id}")).json() == won.json()
    assert not (await financial(case, payment))["refund_blocked"]
    assert (await subscription(case))["state"] == "suspended" and (await subscription(case))["control_version"] == 5
    assert (await issue(case, payment, version=5)).status_code == 201
    monkeypatch.setattr(case.fake_provider, "open_dispute", original)
    replay = await case.client.post(route, headers={"Idempotency-Key": "open-dispute"}, json={"expected_version": 3})
    assert replay.status_code == 201 and replay.json() == frozen
    assert (await case.client.get(f"{DISPUTES}/{dispute_id}")).json()["status"] == "won"


@pytest.mark.parametrize("failure_point", ["before", "after"])
async def test_unknown_dispute_command_replays_same_frozen_identity_without_second_provider_dispute(payment_case, monkeypatch, failure_point):
    case = payment_case
    payment = await paid(case)
    original = case.fake_provider.open_dispute

    async def uncertain_open(*args):
        if failure_point == "after":
            await original(*args)
        raise TimeoutError("synthetic dispute uncertainty")

    route = f"{CHECKOUTS}/{payment['id']}/dispute"
    headers, body = {"Idempotency-Key": "recover-dispute-command"}, {"expected_version": 3}
    monkeypatch.setattr(case.fake_provider, "open_dispute", uncertain_open)
    response = await case.client.post(route, headers=headers, json=body)
    assert response.status_code == 503 and response.json()["error"]["code"] == "dispute_provider_unknown"
    rows = await snapshot(case)
    commands = [row for row in rows[bm.changes.name] if row["action"] == "billing.fake_dispute_open"]
    assert len(commands) == 1 and commands[0]["response_snapshot"]["provider_object_id"] == payment["provider_object_id"]
    monkeypatch.setattr(case.fake_provider, "open_dispute", original)
    replay = await case.client.post(route, headers=headers, json=body)
    assert replay.status_code == 201 and replay.json()["command_id"] == str(commands[0]["id"])
    assert replay.json()["control_version"] == 4
    assert (await financial(case, payment))["dispute"]["status"] == "opened"
    recovered = await snapshot(case)
    assert len(recovered[rm.fake_disputes.name]) == len(recovered[rm.dispute_facts.name]) == 1
    assert len([row for row in recovered[bm.changes.name] if row["action"] == "billing.fake_dispute_open"]) == 1


async def test_refund_reads_roles_account_scope_foreign_ids_and_mutations_are_cookie_only(payment_case):
    case = payment_case
    payment = await paid(case)
    issued = await issue(case, payment)
    identifier = issued.json()["id"]
    reads = (REFUNDS, f"{REFUNDS}/{identifier}", DISPUTES, BLOCKS, f"{CHECKOUTS}/{payment['id']}/financial")
    for role in ("admin", "billing_viewer"):
        await role_fixture(case, role)
        assert all(response.status_code == 200 for response in [await case.client.get(route) for route in reads])
        assert (await issue(case, payment, version=4, key="role-" + role)).status_code == 403
        assert (await confirm(case, identifier)).status_code == 403
        assert (await case.client.post(f"{REFUNDS}/{identifier}/reconcile",
            headers={"Idempotency-Key": "denied-reconcile"}, json={})).status_code == 403
        assert (await case.client.post(f"{CHECKOUTS}/{payment['id']}/dispute",
            headers={"Idempotency-Key": "denied-dispute"}, json={"expected_version": 4})).status_code == 403
    for role in ("developer", "operator", "supervisor"):
        await role_fixture(case, role)
        assert all(response.status_code == 403 for response in [await case.client.get(route) for route in reads])
    await role_fixture(case, "owner")
    for route in (REFUNDS, DISPUTES, BLOCKS):
        assert (await case.client.get(route, params={"limit": 101})).status_code == 422
        assert (await case.client.get(route, params={"limit": 0})).status_code == 422
    assert (await case.client.get(f"{DISPUTES}/{uuid4()}")).status_code == 404
    await case.workspace(case.client, "Synthetic financial foreign workspace")
    assert (await case.client.get(REFUNDS)).json()["items"] == []
    assert (await case.client.get(DISPUTES)).json()["items"] == []
    for route in (f"{REFUNDS}/{identifier}", f"{CHECKOUTS}/{payment['id']}/financial"):
        assert (await case.client.get(route)).status_code == 404
    assert (await confirm(case, identifier)).status_code == 404
    case.client.headers["X-Workspace-ID"] = str(case.tenant)
    response = await case.client.get(REFUNDS, params={"payment_attempt_id": payment["id"], "tenant_id": case.base.a["tenant_id"]})
    assert response.status_code == 200 and response.json()["items"][0]["id"] == identifier


async def test_refund_api_key_csrf_mfa_and_extra_authority_leave_no_financial_effect(payment_case):
    case = payment_case
    payment = await paid(case)
    before = await snapshot(case)
    for key in (None, "space key"):
        assert (await issue(case, payment, key=key)).status_code == 400
    for field in ("merchant_id", "currency", "tenant_id", "invoice_id", "provider_key"):
        assert (await issue(case, payment, **{field: str(uuid4())})).status_code == 422
    denied = await case.client.post(REFUNDS, headers={"Idempotency-Key": "csrf-refund", "X-CSRF-Token": "invalid"},
        json={"expected_version": 3, "payment_attempt_id": payment["id"], "amount_minor": 1})
    assert denied.status_code == 403 and await snapshot(case) == before
    async with tenant_session(case.base.engine, case.tenant) as session:
        await session.execute(update(m.memberships).where(m.memberships.c.id == case.member_id).values(all_accounts=True))
    account = await case.account(case.client)
    key = await case.client.post("/v1/api-keys", json={"label": "Synthetic financial no authority",
        "account_ids": [account], "actions": ["accounts:read"]})
    assert key.status_code == 201
    # Creating the account/key is an authorized fixture effect with its own
    # billing journal. Financial denial assertions begin after that setup.
    before = await snapshot(case)
    headers = {"Authorization": "Bearer " + key.json()["secret"]}
    for route in (REFUNDS, DISPUTES, BLOCKS, f"{CHECKOUTS}/{payment['id']}/financial"):
        denied = await case.client.get(route, headers=headers)
        assert denied.status_code == 403 and denied.json()["error"]["code"] == "user_session_required"
    denied = await case.client.post(REFUNDS, headers={**headers, "Idempotency-Key": "key-refund"},
        json={"expected_version": 3, "payment_attempt_id": payment["id"], "amount_minor": 1})
    assert denied.status_code == 403 and denied.json()["error"]["code"] == "user_session_required"
    session_id = UUID((await case.client.get("/v1/auth/me")).json()["session_id"])
    async with case.engine.begin() as connection:
        await connection.execute(update(im.sessions).where(im.sessions.c.id == session_id).values(mfa_verified=False))
    denied = await issue(case, payment)
    assert denied.status_code == 403 and denied.json()["error"]["code"] == "mfa_required"
    after = await snapshot(case)
    assert after[rm.refund_attempts.name] == after[rm.refund_facts.name] == []
    assert after[bm.changes.name] == before[bm.changes.name]


async def test_original_session_revoked_during_refund_issuance_provider_wait_cannot_read_frozen201(payment_case, monkeypatch):
    case = payment_case
    payment = await paid(case)
    original = case.fake_provider.create_refund
    entered, resume = asyncio.Event(), asyncio.Event()

    async def provider_wait(*args):
        entered.set()
        await resume.wait()
        return await original(*args)

    monkeypatch.setattr(case.fake_provider, "create_refund", provider_wait)
    pending = asyncio.create_task(issue(case, payment))
    try:
        await asyncio.wait_for(entered.wait(), 5)
        assert (await case.client.post("/v1/auth/logout")).status_code == 204
        resume.set()
        rejected = await asyncio.wait_for(pending, 5)
        assert rejected.status_code == 401 and rejected.json()["error"]["code"] == "session_invalid"
    finally:
        resume.set()
        await drain(pending)
    rows = await snapshot(case)
    assert len(rows[rm.refund_attempts.name]) == len(rows[rm.fake_refunds.name]) == 1
    assert rows[rm.refund_facts.name] == [] and rows[rm.refund_attempts.name][0]["state"] == "pending"


async def test_another_mfa_owner_cannot_borrow_frozen_refund_or_confirmation_key(payment_case):
    case = payment_case
    payment = await paid(case)
    issued = await issue(case, payment)
    assert (await confirm(case, issued.json()["id"])).status_code == 200
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=case.billing_app),
        base_url=ORIGIN, headers={"Origin": ORIGIN}) as colleague:
        await case.login(colleague, await case.register(colleague))
        await case.mfa(colleague)
        member = uuid4()
        async with tenant_session(case.base.engine, case.tenant) as session:
            await session.execute(insert(m.memberships).values(id=member, tenant_id=case.tenant,
                user_id=case.users[-1], role="owner", all_accounts=False, account_ids=[]))
            await session.execute(insert(bm.seat_allocations).values(id=uuid4(), tenant_id=case.tenant,
                membership_id=member, state="allocated", allocated_at=func.clock_timestamp(), synthetic=True))
        colleague.headers["X-Workspace-ID"] = str(case.tenant)
        before = await snapshot(case)
        replay = await issue(case, payment, client=colleague)
        assert replay.status_code == 409 and replay.json()["error"]["code"] == "idempotency_conflict"
        replay = await confirm(case, issued.json()["id"], client=colleague)
        assert replay.status_code == 409 and replay.json()["error"]["code"] == "idempotency_conflict"
        after = await snapshot(case)
        for table in (bm.subscriptions, bm.changes, rm.refund_facts, rm.fake_refunds, pm.fake_events):
            assert after[table.name] == before[table.name]


async def test_logout_during_actual_subscription_wait_prevents_refund_reservation_and_provider_call(payment_case, monkeypatch):
    case = payment_case
    payment = await paid(case)
    before = await snapshot(case)
    waiting, backend = observe_guard(monkeypatch)
    pending = None
    try:
        async with tenant_session(case.base.engine, case.tenant) as blocker:
            blocker_pid = await blocker.scalar(text("SELECT pg_backend_pid()"))
            await blocker.execute(select(bm.subscriptions).with_for_update())
            pending = asyncio.create_task(sender(issue(case, payment)))
            await wait_for_owned_lock(case.base.admin, waiting, backend, blocker_pid)
            assert (await case.client.post("/v1/auth/logout")).status_code == 204
        denied = await asyncio.wait_for(pending, 5)
        assert denied.status_code == 401 and denied.json()["error"]["code"] == "session_invalid"
    finally:
        if pending is not None:
            await drain(pending)
    assert await snapshot(case) == before


async def test_logout_during_refund_provision_wait_prevents_durable_confirmation_command(payment_case, monkeypatch):
    case = payment_case
    payment = await paid(case)
    issued = await issue(case, payment)
    before = await snapshot(case)
    original = case.fake_provider.create_refund
    entered, resume = asyncio.Event(), asyncio.Event()

    async def provider_wait(*args):
        entered.set()
        await resume.wait()
        return await original(*args)

    monkeypatch.setattr(case.fake_provider, "create_refund", provider_wait)
    pending = asyncio.create_task(confirm(case, issued.json()["id"]))
    try:
        await asyncio.wait_for(entered.wait(), 5)
        assert (await case.client.post("/v1/auth/logout")).status_code == 204
        resume.set()
        denied = await asyncio.wait_for(pending, 5)
        assert denied.status_code == 401 and denied.json()["error"]["code"] == "session_invalid"
    finally:
        resume.set()
        await drain(pending)
    after = await snapshot(case)
    for table in (bm.subscriptions, bm.changes, rm.refund_facts, pm.fake_events, rm.fake_refunds):
        assert after[table.name] == before[table.name]


async def test_default_off_refund_dispute_effects_are_absent_and_financial_reads_empty(billing_case):
    case = billing_case
    for route in (REFUNDS, DISPUTES, BLOCKS):
        response = await case.client.get(route)
        assert response.status_code == 200 and response.json()["items"] == []
    for route, body, status in ((REFUNDS, {"expected_version": 1, "payment_attempt_id": str(uuid4()), "amount_minor": 1}, 405),
        (f"{REFUNDS}/{uuid4()}/simulate", {"outcome": "succeeded"}, 404),
        (f"{REFUNDS}/{uuid4()}/reconcile", {}, 404),
        (f"{CHECKOUTS}/{uuid4()}/dispute", {"expected_version": 1}, 404),
        (f"{DISPUTES}/{uuid4()}/simulate", {"outcome": "won"}, 404)):
        assert (await case.client.post(route, headers={"Idempotency-Key": "disabled-financial"}, json=body)).status_code == status
    schema = (await case.client.get("/openapi.json")).json()["paths"]
    assert "post" not in schema[REFUNDS]
    assert not any(path.endswith("/dispute") for path in schema)
