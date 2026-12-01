"""Actual cookie/API, immutable invoice and independent payment truth checks.

Only synthetic owned merchants are used. SQL waits are observed by backend PID;
payment confirmation and reconciliation exercise their distinct database roles.
"""
import asyncio
import json
import traceback
from datetime import timedelta
from uuid import UUID, uuid4

import httpx
import pytest
from sqlalchemy import func, insert, select, text, update

from messenger_platform_api import billing_models as bm, billing_payment_models as pm
from messenger_platform_api import identity_models as im, models as m
from messenger_platform_api.billing_entitlements import lock_subscription
from messenger_platform_api.db import tenant_session
from messenger_platform_jobs.worker import Worker
from billing_payment_fixture import (CHECKOUTS, INVOICES, checkout, simulate, reconcile, payment_rows,
    payment_case as _payment_fixture, billing_case as _billing_fixture,
    identity_case as _identity_fixture, db_case as _database_fixture)
from test_billing_allocations import observe_guard
from test_billing_api import cancel, role_fixture
from test_identity import ORIGIN
from test_send_authorization_races import drain, sender, wait_for_owned_lock

payment_case = _payment_fixture
billing_case = _billing_fixture
identity_case = _identity_fixture
db_case = _database_fixture


async def details(case, identifier):
    response = await case.client.get(f"{CHECKOUTS}/{identifier}")
    assert response.status_code == 200
    return response.json()


async def current_subscription(case):
    response = await case.client.get("/v1/billing/subscription")
    assert response.status_code == 200
    return response.json()


def assert_one_payment(rows, *, applied=True):
    assert len(rows[pm.invoices.name]) == len(rows[pm.attempts.name]) == len(rows[pm.facts.name]) == 1
    assert len(rows[pm.object_mappings.name]) == len(rows[pm.fake_objects.name]) == 1
    assert len(rows[pm.fake_events.name]) == 1
    assert rows[pm.fake_objects.name][0]["state"] == "succeeded"
    assert rows[pm.facts.name][0]["amount_minor"] == rows[pm.invoices.name][0]["amount_minor"]
    assert rows[pm.facts.name][0]["currency"] == rows[pm.invoices.name][0]["currency"]
    assert len([row for row in rows[bm.changes.name] if row["action"] == "payment.paid"]) == 1
    applications = [row for row in rows[bm.changes.name] if row["action"] == "subscription.payment_applied"]
    assert len(applications) == int(applied)


async def test_owner_checkout_prices_on_server_and_invoice_commits_before_unlocked_provider_io(payment_case, monkeypatch):
    case = payment_case
    original = case.fake_provider.create_payment
    observed = []

    async def independent_create(provider_key, amount_minor, currency):
        # The invoice and current intent are visible to another transaction, and
        # the controller owns no subscription lock across external adapter I/O.
        async with tenant_session(case.base.engine, case.tenant) as session:
            subscription = (await session.execute(select(bm.subscriptions).with_for_update(nowait=True))).mappings().one()
            invoice = (await session.execute(select(pm.invoices))).mappings().one()
            attempt = (await session.execute(select(pm.attempts))).mappings().one()
            assert subscription["current_intent_id"] == attempt["id"]
            assert attempt["invoice_id"] == invoice["id"] and attempt["provider_key"] == provider_key
            assert (amount_minor, currency) == (invoice["amount_minor"], invoice["currency"])
            observed.append(dict(invoice))
        return await original(provider_key, amount_minor, currency)

    monkeypatch.setattr(case.fake_provider, "create_payment", independent_create)
    issued = await checkout(case, slots=3, seats=4)
    assert issued.status_code == 201
    result = issued.json()
    assert set(result) == {"id", "invoice_id", "control_version", "provider", "synthetic"}
    assert result["control_version"] == 2 and result["provider"] == "fake" and result["synthetic"] is True
    view = await details(case, result["id"])
    assert view["state"] == "pending" and view["payment_status"] == "unpaid"
    assert UUID(view["provider_object_id"]) and view["synthetic"] is True
    invoice = view["invoice"]
    assert invoice["id"] == result["invoice_id"] and invoice["price_version_id"] == str(case.demo_price["id"])
    assert (invoice["amount_minor"], invoice["currency"], invoice["precision"]) == (11500, "RUB", 2)
    assert type(invoice["amount_minor"]) is int
    assert (invoice["account_slots"], invoice["operator_seats"]) == (3, 4)
    assert invoice["synthetic"] is True and invoice["kind"] == "purchase"
    assert len(observed) == 1 and observed[0]["predecessor_period_id"] == case.period_id
    assert observed[0]["target_ends_at"] - observed[0]["target_begins_at"] == timedelta(days=30)
    assert (await case.client.get(INVOICES)).json()["items"] == [invoice]
    assert (await case.client.get(f"{INVOICES}/{result['invoice_id']}")).json() == invoice
    # Safe JSON views cannot expose provider idempotency/signing/encryption data.
    serialized = json.dumps(view)
    for forbidden in ("secret_ciphertext", "raw_ciphertext", "provider_key", "request_hash"):
        assert forbidden not in serialized


async def test_checkout_strict_authority_and_money_inputs_csrf_mfa_leave_no_payment_effect(payment_case):
    case = payment_case
    before = await payment_rows(case)
    for field, values in {"version": (True, "1", 1.0, 0, 2**63-1),
                          "slots": (True, "2", 2.0, 0, 1001),
                          "seats": (False, "3", 3.0, 0, 1001)}.items():
        for value in values:
            response = await checkout(case, **{field: value})
            assert response.status_code == 422 and response.json()["error"]["code"] == "invalid_request"
    for field, value in {"tenant_id": str(case.base.a["tenant_id"]), "actor_user_id": str(uuid4()),
                         "amount_minor": 1, "currency": "USD", "price_snapshot": {}, "subscription_id": str(uuid4())}.items():
        assert (await checkout(case, **{field: value})).status_code == 422
    assert (await checkout(case, mode="upgrade")).status_code == 422
    assert (await checkout(case, key=None)).status_code == 400
    assert (await checkout(case, key="two words")).status_code == 400
    body = {"expected_version": 1, "price_version_id": str(case.demo_price["id"]),
        "account_slots": 2, "operator_seats": 3, "mode": "purchase"}
    csrf = await case.client.post(CHECKOUTS, headers={"Idempotency-Key": "invalid-csrf", "X-CSRF-Token": "invalid"}, json=body)
    assert csrf.status_code == 403
    session_id = UUID((await case.client.get("/v1/auth/me")).json()["session_id"])
    async with case.engine.begin() as connection:
        await connection.execute(update(im.sessions).where(im.sessions.c.id == session_id).values(mfa_verified=False))
    denied = await checkout(case)
    assert denied.status_code == 403 and denied.json()["error"]["code"] == "mfa_required"
    assert await payment_rows(case) == before


async def test_checkout_cas_race_and_exact_actor_replay_survive_paid_state(payment_case):
    case = payment_case
    contenders = await asyncio.gather(*(checkout(case, key=f"checkout-cas-{number}") for number in range(2)))
    assert sorted(response.status_code for response in contenders) == [201, 409]
    winning_index = next(index for index, response in enumerate(contenders) if response.status_code == 201)
    issued = contenders[winning_index].json()
    failed = next(response for response in contenders if response.status_code == 409)
    assert failed.json()["error"]["code"] == "billing_state_conflict"
    assert failed.json()["subscription"]["control_version"] == 2
    responses = await asyncio.gather(*(checkout(case, key=f"checkout-cas-{winning_index}") for _ in range(2)))
    assert all(response.status_code == 201 and response.json() == issued for response in responses)
    assert (await simulate(case, issued["id"])).json()["state"] == "applied"
    replay = await checkout(case, key=f"checkout-cas-{winning_index}")
    assert replay.status_code == 201 and replay.json() == issued
    changed = await checkout(case, key=f"checkout-cas-{winning_index}", slots=3)
    assert changed.status_code == 409 and changed.json()["error"]["code"] == "idempotency_conflict"
    rows = await payment_rows(case)
    assert_one_payment(rows)
    assert len(rows[bm.periods.name]) == 2
    assert len([row for row in rows[bm.changes.name] if row["action"] == "billing.checkout"]) == 1
    assert (await current_subscription(case))["control_version"] == 3


async def test_another_mfa_owner_cannot_replay_first_actor_checkout_key(payment_case):
    case = payment_case
    issued = await checkout(case)
    assert issued.status_code == 201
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
        before = await payment_rows(case)
        forbidden = await checkout(case, client=colleague)
        assert forbidden.status_code == 409 and forbidden.json()["error"]["code"] == "idempotency_conflict"
        assert set(forbidden.json()) == {"error"} and await payment_rows(case) == before


async def test_financial_read_roles_empty_account_scope_api_key_and_foreign_object_boundaries(payment_case):
    case = payment_case
    issued = await checkout(case)
    assert issued.status_code == 201
    value = issued.json()
    reads = (CHECKOUTS, INVOICES, f"{CHECKOUTS}/{value['id']}", f"{INVOICES}/{value['invoice_id']}")
    for role in ("admin", "billing_viewer"):
        await role_fixture(case, role)
        read_responses = [await case.client.get(route) for route in reads]
        assert all(response.status_code == 200 for response in read_responses)
        before = await payment_rows(case)
        assert (await checkout(case, version=2, key="role-denied-" + role)).status_code == 403
        assert (await simulate(case, value["id"])).status_code == 403
        assert (await reconcile(case, value["id"])).status_code == 403
        assert await payment_rows(case) == before
    for role in ("developer", "operator", "supervisor"):
        await role_fixture(case, role)
        read_responses = [await case.client.get(route) for route in reads]
        assert all(response.status_code == 403 for response in read_responses)
    await role_fixture(case, "owner")
    async with tenant_session(case.base.engine, case.tenant) as session:
        await session.execute(update(m.memberships).where(m.memberships.c.id == case.member_id).values(all_accounts=True))
    account = await case.account(case.client)
    created_key = await case.client.post("/v1/api-keys", json={"label": "Synthetic no billing authority",
        "account_ids": [account], "actions": ["accounts:read"]})
    assert created_key.status_code == 201
    headers = {"Authorization": "Bearer " + created_key.json()["secret"]}
    for route in reads:
        response = await case.client.get(route, headers=headers)
        assert response.status_code == 403 and response.json()["error"]["code"] == "user_session_required"
    response = await case.client.post(CHECKOUTS, headers={**headers, "Idempotency-Key": "key-cannot-checkout"},
        json={"expected_version": 2, "price_version_id": str(case.demo_price["id"]),
              "account_slots": 2, "operator_seats": 3, "mode": "purchase"})
    assert response.status_code == 403 and response.json()["error"]["code"] == "user_session_required"
    response = await case.client.post(f"{CHECKOUTS}/{value['id']}/simulate", headers=headers, json={"outcome": "succeeded"})
    assert response.status_code == 403 and response.json()["error"]["code"] == "user_session_required"
    response = await case.client.post(f"{CHECKOUTS}/{value['id']}/reconcile",
        headers={**headers, "Idempotency-Key": "key-cannot-reconcile"}, json={})
    assert response.status_code == 403 and response.json()["error"]["code"] == "user_session_required"
    await case.workspace(case.client, "Synthetic second billing workspace")
    assert (await case.client.get(CHECKOUTS)).json()["items"] == []
    assert (await case.client.get(INVOICES)).json()["items"] == []
    for route in reads[2:]:
        assert (await case.client.get(route)).status_code == 404
    case.client.headers["X-Workspace-ID"] = str(case.tenant)
    queried = await case.client.get(f"{INVOICES}/{value['invoice_id']}", params={"tenant_id": case.base.a["tenant_id"]})
    assert queried.status_code == 200 and queried.json()["id"] == value["invoice_id"]


async def test_duplicate_fake_confirmation_activates_once_and_preserves_invoice_evidence(payment_case):
    case = payment_case
    issued = await checkout(case)
    assert issued.status_code == 201
    value = issued.json()
    frozen_invoice = (await payment_rows(case))[pm.invoices.name]
    responses = await asyncio.gather(*(simulate(case, value["id"]) for _ in range(3)))
    assert all(response.status_code == 200 and response.json()["state"] == "applied" for response in responses)
    for number in range(3):
        repeated = await reconcile(case, value["id"], key=f"paid-reconcile-{number}")
        assert repeated.status_code == 200 and repeated.json()["payment_status"] == "paid"
    opposite = await simulate(case, value["id"], outcome="failed")
    assert opposite.status_code == 409
    rows = await payment_rows(case)
    assert_one_payment(rows)
    assert rows[pm.invoices.name] == frozen_invoice
    assert len(rows[bm.periods.name]) == 2 and len(rows[pm.raw_receipts.name]) == 1
    subscription = await current_subscription(case)
    assert subscription["state"] == "active" and subscription["control_version"] == 3
    assert subscription["current_period"]["id"] == str(rows[pm.invoices.name][0]["target_period_id"])


async def test_cancellation_before_independent_paid_proof_keeps_fact_without_activation(payment_case):
    case = payment_case
    issued = await checkout(case)
    assert issued.status_code == 201
    assert (await cancel(case, version=2)).status_code == 200
    confirmed = await simulate(case, issued.json()["id"])
    assert confirmed.status_code == 200 and confirmed.json()["state"] == "paid_unapplied"
    assert confirmed.json()["payment_status"] == "paid"
    replay = await reconcile(case, issued.json()["id"])
    assert replay.status_code == 200 and replay.json()["state"] == "paid_unapplied"
    rows = await payment_rows(case)
    assert_one_payment(rows, applied=False)
    assert len(rows[bm.periods.name]) == 1
    subscription = rows[bm.subscriptions.name][0]
    assert subscription["current_period_id"] == case.period_id
    assert subscription["cancel_at_period_end"] is True and subscription["control_version"] == 3


async def test_superseded_checkout_paid_proof_cannot_activate_its_obsolete_plan(payment_case):
    case = payment_case
    first = await checkout(case, key="superseded-basic")
    assert first.status_code == 201
    async with tenant_session(case.base.engine, case.tenant) as session:
        team_price = await session.scalar(select(bm.prices.c.id).where(
            bm.prices.c.plan_version_id == bm.TEAM_PLAN_ID, bm.prices.c.currency == "RUB"))
    second = await checkout(case, version=2, price_id=team_price, slots=10, seats=10, key="current-team")
    assert second.status_code == 201
    obsolete = await simulate(case, first.json()["id"])
    assert obsolete.status_code == 200 and obsolete.json()["state"] == "paid_unapplied"
    assert obsolete.json()["payment_status"] == "paid"
    current = await current_subscription(case)
    assert current["state"] == "trialing" and current["current_period"]["id"] == str(case.period_id)
    applied = await simulate(case, second.json()["id"])
    assert applied.status_code == 200 and applied.json()["state"] == "applied"
    active = await current_subscription(case)
    assert active["plan_version_id"] == str(bm.TEAM_PLAN_ID)
    assert active["entitlements"]["account_slots"] == active["entitlements"]["operator_seats"] == 10
    assert active["control_version"] == 4
    repeated = await reconcile(case, first.json()["id"], key="obsolete-proof-again")
    assert repeated.status_code == 200 and repeated.json()["state"] == "paid_unapplied"
    assert await current_subscription(case) == active
    rows = await payment_rows(case)
    assert len(rows[pm.invoices.name]) == len(rows[pm.facts.name]) == len(rows[pm.fake_objects.name]) == 2
    assert len(rows[bm.periods.name]) == 2
    assert len([row for row in rows[bm.changes.name] if row["action"] == "subscription.payment_applied"]) == 1


async def test_failed_independent_payment_has_no_paid_fact_or_entitlement_and_can_be_replaced(payment_case):
    case = payment_case
    issued = await checkout(case)
    assert issued.status_code == 201
    failed = await simulate(case, issued.json()["id"], outcome="failed")
    assert failed.status_code == 200 and failed.json()["state"] == "failed"
    assert failed.json()["payment_status"] == "unpaid"
    assert (await simulate(case, issued.json()["id"], outcome="failed")).status_code == 200
    assert (await simulate(case, issued.json()["id"])).status_code == 409
    rows = await payment_rows(case)
    assert rows[pm.facts.name] == [] and len(rows[pm.fake_events.name]) == 1
    assert len(rows[bm.periods.name]) == 1 and rows[bm.subscriptions.name][0]["current_period_id"] == case.period_id
    assert rows[bm.subscriptions.name][0]["control_version"] == 2
    replacement = await checkout(case, version=2, key="replace-failed-checkout")
    assert replacement.status_code == 201
    assert (await simulate(case, replacement.json()["id"])).json()["state"] == "applied"
    rows = await payment_rows(case)
    assert len(rows[pm.invoices.name]) == len(rows[pm.fake_objects.name]) == 2
    assert len(rows[pm.facts.name]) == 1 and len(rows[bm.periods.name]) == 2
    assert rows[bm.subscriptions.name][0]["control_version"] == 4


async def test_paid_purchase_retains_old_queued_reservation_and_late_settlement(payment_case):
    case = payment_case
    async with tenant_session(case.base.engine, case.tenant) as session:
        await session.execute(update(m.memberships).where(m.memberships.c.id == case.member_id).values(all_accounts=True))
    account = await case.account(case.client)
    sent = await case.client.post("/v1/messages", headers={"Idempotency-Key": "old-period-before-payment"},
        json=case.body(account))
    assert sent.status_code == 202
    issued = await checkout(case)
    assert issued.status_code == 201
    assert (await simulate(case, issued.json()["id"])).json()["state"] == "applied"
    async with tenant_session(case.base.engine, case.tenant) as session:
        current = await session.scalar(select(bm.subscriptions.c.current_period_id))
        assert current != case.period_id
        assert await session.scalar(select(bm.periods.c.reserved).where(bm.periods.c.id == case.period_id)) == 1
        quota = (await session.execute(select(m.quotas))).mappings().one()
        assert quota["reserved"] == quota["committed"] == 0 and quota["current_billing_period_id"] == current
    worker = Worker(case.base.engine, case.settings)
    assert await worker.process_one(case.tenant) and not await worker.process_one(case.tenant)
    async with tenant_session(case.base.engine, case.tenant) as session:
        periods = {row["id"]: row for row in (await session.execute(select(bm.periods))).mappings()}
        assert (periods[case.period_id]["reserved"], periods[case.period_id]["committed"]) == (0, 1)
        assert (periods[current]["reserved"], periods[current]["committed"]) == (0, 0)
        ledger = (await session.execute(select(m.usage))).mappings().one()
        assert ledger["billing_period_id"] == case.period_id and ledger["state"] == "committed"
        quota = (await session.execute(select(m.quotas))).mappings().one()
        assert quota["reserved"] == quota["committed"] == 0


async def test_prepaid_renewal_waits_for_boundary_and_survives_expiry_control_version(payment_case):
    case = payment_case
    first = await checkout(case)
    assert first.status_code == 201
    assert (await simulate(case, first.json()["id"])).json()["state"] == "applied"
    async with tenant_session(case.base.engine, case.tenant) as session:
        sub, period, now = await lock_subscription(session, case.tenant)
        predecessor = period["id"]
        boundary = now + timedelta(seconds=4)
        await session.execute(update(bm.periods).where(bm.periods.c.id == predecessor).values(ends_at=boundary))
        version = sub["control_version"]
    issued = await checkout(case, version=version, mode="renewal", key="prepaid-renewal")
    assert issued.status_code == 201
    confirmed = await simulate(case, issued.json()["id"])
    assert confirmed.status_code == 200 and confirmed.json()["state"] == "awaiting_period"
    assert confirmed.json()["payment_status"] == "paid"
    assert (await current_subscription(case))["current_period"]["id"] == str(predecessor)

    async def elapsed():
        async with case.base.engine.connect() as connection:
            while await connection.scalar(select(func.clock_timestamp())) <= boundary:
                await asyncio.sleep(.01)

    await asyncio.wait_for(elapsed(), 8)
    worker = Worker(case.base.engine, case.settings)
    assert await worker.maintain_billing(case.tenant, force=True)
    expired = await current_subscription(case)
    assert expired["control_version"] > issued.json()["control_version"]
    assert expired["current_period"]["id"] == str(predecessor)
    assert await case.payment_service.process_one(case.tenant)
    view = await details(case, issued.json()["id"])
    assert view["state"] == "applied" and view["payment_status"] == "paid"
    active = await current_subscription(case)
    assert active["state"] == "active" and active["current_period"]["id"] == view["invoice"]["target_period_id"]
    rows = await payment_rows(case)
    assert len(rows[pm.facts.name]) == 2 and len(rows[bm.periods.name]) == 3
    assert len([row for row in rows[bm.changes.name] if row["action"] == "subscription.payment_applied"]) == 2
    assert not await case.payment_service.process_one(case.tenant)


async def test_capacity_change_between_checkout_and_proof_waits_without_deleting_accounts(payment_case):
    case = payment_case
    async with tenant_session(case.base.engine, case.tenant) as session:
        await session.execute(update(bm.subscriptions).values(account_slot_limit=5))
        await session.execute(update(m.memberships).where(m.memberships.c.id == case.member_id).values(all_accounts=True))
    issued = await checkout(case, slots=2)
    assert issued.status_code == 201
    accounts = [await case.account(case.client) for _ in range(3)]
    confirmed = await simulate(case, issued.json()["id"])
    assert confirmed.status_code == 200 and confirmed.json()["state"] == "awaiting_capacity"
    assert confirmed.json()["payment_status"] == "paid"
    async with tenant_session(case.base.engine, case.tenant) as session:
        assert await session.scalar(select(func.count()).select_from(m.accounts)) == 3
        assert await session.scalar(select(bm.subscriptions.c.current_period_id)) == case.period_id
        assert await session.scalar(select(bm.subscriptions.c.account_slot_limit)) == 5
    assert (await case.client.post(f"/v1/accounts/{accounts[-1]}/deallocate")).status_code == 200
    applied = await reconcile(case, issued.json()["id"])
    assert applied.status_code == 200 and applied.json()["state"] == "applied"
    rows = await payment_rows(case)
    assert_one_payment(rows)
    assert rows[bm.subscriptions.name][0]["account_slot_limit"] == 2
    async with tenant_session(case.base.engine, case.tenant) as session:
        assert await session.scalar(select(func.count()).select_from(m.accounts)) == 3
        assert await session.scalar(select(func.count()).select_from(bm.account_allocations)
            .where(bm.account_allocations.c.state == "allocated")) == 2


async def test_lost_provider_create_response_reconciles_one_independent_object_with_stable_key(payment_case, monkeypatch):
    case = payment_case
    original = case.fake_provider.create_payment
    called = []

    async def lost_after_commit(provider_key, amount_minor, currency):
        remote = await original(provider_key, amount_minor, currency)
        called.append((provider_key, remote["id"]))
        raise TimeoutError("synthetic response lost after independent durable commit")

    monkeypatch.setattr(case.fake_provider, "create_payment", lost_after_commit)
    issued = await checkout(case)
    assert issued.status_code == 201
    view = await details(case, issued.json()["id"])
    assert view["state"] == "unknown" and view["payment_status"] == "unpaid" and view["provider_object_id"] is None
    rows = await payment_rows(case)
    assert len(rows[pm.fake_objects.name]) == 1 and rows[pm.object_mappings.name] == []
    assert rows[pm.attempts.name][0]["provider_key"] == called[0][0]
    monkeypatch.setattr(case.fake_provider, "create_payment", original)
    # The payment was created and confirmed even though the tenant projection
    # never saw the create response. Reconcile uses that same durable key.
    await case.fake_provider.confirm(called[0][1])
    reconciled = await reconcile(case, issued.json()["id"])
    assert reconciled.status_code == 200 and reconciled.json()["state"] == "applied"
    assert reconciled.json()["provider_object_id"] == str(called[0][1])
    replay = await checkout(case)
    assert replay.status_code == 201 and replay.json() == issued.json()
    rows = await payment_rows(case)
    assert_one_payment(rows)
    assert rows[pm.fake_objects.name][0]["id"] == called[0][1]


async def test_provider_sql_schema_failure_is_explicit_and_preserves_recoverable_invoice(payment_case, monkeypatch):
    from messenger_platform_api.billing_fake_provider import merchant_context

    case = payment_case

    async def broken_schema(*_args):
        # Exercise a real ProgrammingError with the restricted provider role;
        # the failed transaction changes neither schema nor provider truth.
        async with merchant_context(case.fake_provider.engine, case.payment_merchant_id) as session:
            await session.execute(text("SELECT nonexistent_payment_column FROM billing_fake_objects"))

    with monkeypatch.context() as fault:
        fault.setattr(case.fake_provider, "create_payment", broken_schema)
        with pytest.raises(RuntimeError, match="^billing_payment_invariant_failure$") as rejected:
            await checkout(case)
    assert rejected.value.__cause__ is None and rejected.value.__suppress_context__
    assert "nonexistent_payment_column" not in "".join(traceback.format_exception(rejected.value))
    rows = await payment_rows(case)
    assert len(rows[pm.invoices.name]) == len(rows[pm.attempts.name]) == 1
    attempt = rows[pm.attempts.name][0]
    assert attempt["state"] == "created" and attempt["error_code"] is None
    assert rows[pm.object_mappings.name] == rows[pm.fake_objects.name] == rows[pm.facts.name] == []
    # The already committed invoice/journal keeps its stable identity. A cold
    # retry after schema repair can provision and apply it exactly once.
    replay = await checkout(case)
    assert replay.status_code == 201 and replay.json()["id"] == str(attempt["id"])
    recovered = await reconcile(case, replay.json()["id"])
    assert recovered.status_code == 200 and recovered.json()["state"] == "pending"
    assert (await simulate(case, replay.json()["id"])).status_code == 200
    assert_one_payment(await payment_rows(case))


async def test_logout_during_owned_subscription_lock_wait_prevents_invoice_and_provider_call(payment_case, monkeypatch):
    case = payment_case
    before = await payment_rows(case)
    waiting, backend = observe_guard(monkeypatch)
    pending = None
    try:
        async with tenant_session(case.base.engine, case.tenant) as blocker:
            blocker_pid = await blocker.scalar(text("SELECT pg_backend_pid()"))
            await blocker.execute(select(bm.subscriptions).with_for_update())
            pending = asyncio.create_task(sender(checkout(case)))
            await wait_for_owned_lock(case.base.admin, waiting, backend, blocker_pid)
            assert (await case.client.post("/v1/auth/logout")).status_code == 204
        result = await asyncio.wait_for(pending, 5)
        assert result.status_code == 401 and result.json()["error"]["code"] == "session_invalid"
    finally:
        if pending:
            await drain(pending)
    assert await payment_rows(case) == before


async def test_logout_during_provider_provision_wait_prevents_fake_confirmation_effect(payment_case, monkeypatch):
    case = payment_case
    issued = await checkout(case)
    assert issued.status_code == 201
    before = await payment_rows(case)
    original = case.fake_provider.create_payment
    entered, resume = asyncio.Event(), asyncio.Event()

    async def provider_wait(provider_key, amount_minor, currency):
        entered.set()
        await resume.wait()
        return await original(provider_key, amount_minor, currency)

    monkeypatch.setattr(case.fake_provider, "create_payment", provider_wait)
    pending = asyncio.create_task(simulate(case, issued.json()["id"]))
    try:
        await asyncio.wait_for(entered.wait(), 5)
        assert (await case.client.post("/v1/auth/logout")).status_code == 204
        resume.set()
        rejected = await asyncio.wait_for(pending, 5)
        assert rejected.status_code == 401 and rejected.json()["error"]["code"] == "session_invalid"
    finally:
        resume.set()
        await drain(pending)
    after = await payment_rows(case)
    for table in (bm.subscriptions, bm.periods, bm.changes, pm.invoices, pm.fake_objects):
        assert after[table.name] == before[table.name]
    assert after[pm.fake_events.name] == after[pm.raw_receipts.name] == after[pm.facts.name] == []
    assert after[pm.attempts.name][0]["state"] == "pending"


async def test_default_disabled_fake_mutations_do_not_create_financial_or_provider_data(billing_case):
    case = billing_case
    assert (await case.client.get(CHECKOUTS)).json()["items"] == []
    assert (await case.client.get(INVOICES)).json()["items"] == []
    body = {"expected_version": 1, "price_version_id": str(uuid4()),
        "account_slots": 2, "operator_seats": 3, "mode": "purchase"}
    for route, payload, status in ((CHECKOUTS, body, 405),
            (f"{CHECKOUTS}/{uuid4()}/simulate", {"outcome": "succeeded"}, 404),
            (f"{CHECKOUTS}/{uuid4()}/reconcile", {}, 404)):
        response = await case.client.post(route, headers={"Idempotency-Key": "disabled-checkout"}, json=payload)
        assert response.status_code == status
    schema = (await case.client.get("/openapi.json")).json()["paths"]
    assert "post" not in schema[CHECKOUTS]
    assert not any(path.endswith(("/simulate", "/reconcile")) for path in schema)
    async with tenant_session(case.base.engine, case.tenant) as session:
        for table in (pm.invoices, pm.attempts, pm.facts, pm.object_mappings):
            assert await session.scalar(select(func.count()).select_from(table)) == 0
        assert await session.scalar(select(bm.subscriptions.c.control_version)) == 1
