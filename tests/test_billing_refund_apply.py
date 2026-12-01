"""Actual independent financial intake/application, owned synthetic fixtures."""
import json
from uuid import UUID, uuid4

import pytest
from sqlalchemy import insert, select

from messenger_platform_api import billing_models as bm, billing_payment_models as pm, billing_refund_models as rm
from messenger_platform_api.billing_entitlements import lock_subscription
from messenger_platform_api.billing_payment_apply import BillingPaymentService
from messenger_platform_api.billing_refund_apply import refund_balance
from messenger_platform_api.db import tenant_session
from messenger_platform_api.security import sign_webhook
from billing_payment_fixture import (checkout, simulate, payment_case as _payment_fixture,
    billing_case as _billing_fixture, identity_case as _identity_fixture, db_case as _database_fixture)
from test_billing_checkout import details, current_subscription

payment_case = _payment_fixture
billing_case = _billing_fixture
identity_case = _identity_fixture
db_case = _database_fixture


async def paid_checkout(case, **kwargs):
    response = await checkout(case, **kwargs)
    assert response.status_code == 201
    identifier = UUID(response.json()["id"])
    assert (await simulate(case, identifier)).status_code == 200
    return identifier, await details(case, identifier)


async def reserve(case, payment_id, amount):
    identifier = uuid4()
    async with tenant_session(case.base.engine, case.tenant) as session:
        sub, _, _ = await lock_subscription(session, case.tenant)
        payment = (await session.execute(select(pm.attempts).where(pm.attempts.c.id == payment_id))).mappings().one()
        invoice = (await session.execute(select(pm.invoices).where(pm.invoices.c.id == payment["invoice_id"]))).mappings().one()
        await session.execute(insert(rm.refund_attempts).values(id=identifier, tenant_id=case.tenant,
            subscription_id=sub["id"], payment_attempt_id=payment_id, invoice_id=invoice["id"],
            merchant_id=case.payment_merchant_id, provider_key="refund-" + identifier.hex,
            amount_minor=amount, currency=invoice["currency"], synthetic=True))
    return identifier


async def financial_rows(case):
    async with tenant_session(case.base.engine, case.tenant) as session:
        return {table.name: [dict(row) for row in (await session.execute(select(table).order_by(table.c.id))).mappings()]
                for table in (*rm.TENANT_TABLES, bm.subscriptions, bm.periods, bm.changes, pm.facts)}


async def refund_remote(case, identifier, outcome="succeeded"):
    assert await case.payment_service.provision_refund(case.tenant, identifier)
    async with tenant_session(case.base.engine, case.tenant) as session:
        remote_id = await session.scalar(select(rm.refund_attempts.c.provider_refund_id).where(rm.refund_attempts.c.id == identifier))
    await case.fake_provider.confirm_refund(remote_id, outcome=outcome)
    return remote_id


async def test_partial_then_cumulative_full_holds_period_once_without_rewriting_paid_evidence(payment_case):
    case = payment_case
    payment, view = await paid_checkout(case)
    before = await financial_rows(case)
    amount = view["invoice"]["amount_minor"]
    first = await reserve(case, payment, amount // 2)
    await refund_remote(case, first)
    await case.payment_service.process_one(case.tenant)
    partial = await financial_rows(case)
    assert partial[rm.financial_blocks.name] == []
    assert partial[bm.subscriptions.name] == before[bm.subscriptions.name]
    second = await reserve(case, payment, amount - amount // 2)
    await refund_remote(case, second)
    await case.payment_service.process_one(case.tenant)
    full = await financial_rows(case)
    assert len(full[rm.refund_facts.name]) == 2 and len(full[rm.financial_blocks.name]) == 1
    assert full[bm.subscriptions.name][0]["state"] == "suspended"
    assert full[bm.subscriptions.name][0]["control_version"] == before[bm.subscriptions.name][0]["control_version"] + 1
    assert full[bm.periods.name] == before[bm.periods.name] and full[pm.facts.name] == before[pm.facts.name]
    for identifier in (first, second):
        await case.payment_service.reconcile_refund(case.tenant, identifier)
    await case.payment_service.reconcile_one(case.tenant, payment)
    assert await financial_rows(case) == full
    async with tenant_session(case.base.engine, case.tenant) as session:
        balance = await refund_balance(session, payment)
    assert balance == {"paid_minor": amount, "refunded_minor": amount, "reserved_minor": 0, "available_minor": 0}


async def test_receipt_before_lost_response_binding_recovers_independent_terminal_truth(payment_case, monkeypatch):
    case = payment_case
    payment, view = await paid_checkout(case)
    identifier = await reserve(case, payment, view["invoice"]["amount_minor"])
    original = case.fake_provider.create_refund
    remote_rows = []

    async def confirm_before_lost_response(*args):
        remote = await original(*args)
        remote_rows.append(remote)
        await case.fake_provider.confirm_refund(remote["id"])
        raise TimeoutError("synthetic response loss")

    with monkeypatch.context() as loss:
        loss.setattr(case.fake_provider, "create_refund", confirm_before_lost_response)
        assert not await case.payment_service.provision_refund(case.tenant, identifier)
    rows = await financial_rows(case)
    assert rows[rm.refund_attempts.name][0]["state"] == "unknown"
    assert rows[rm.refund_attempts.name][0]["provider_refund_id"] is None
    await case.payment_service.process_one(case.tenant)
    rows = await financial_rows(case)
    assert rows[rm.refund_attempts.name][0]["state"] == "confirmed"
    assert rows[rm.refund_attempts.name][0]["provider_refund_id"] == remote_rows[0]["id"]
    assert len(rows[rm.refund_facts.name]) == len(rows[rm.financial_blocks.name]) == 1


async def test_unknown_reserve_survives_timeout_and_only_independent_failed_event_releases(payment_case, monkeypatch):
    case = payment_case
    payment, view = await paid_checkout(case)
    amount = view["invoice"]["amount_minor"]
    identifier = await reserve(case, payment, amount)
    original = case.fake_provider.create_refund

    async def lost(*args):
        await original(*args)
        raise TimeoutError("synthetic lost response")

    with monkeypatch.context() as loss:
        loss.setattr(case.fake_provider, "create_refund", lost)
        assert not await case.payment_service.provision_refund(case.tenant, identifier)
    async with tenant_session(case.base.engine, case.tenant) as session:
        assert (await refund_balance(session, payment))["available_minor"] == 0
    await refund_remote(case, identifier, "failed")
    await case.payment_service.process_one(case.tenant)
    rows = await financial_rows(case)
    assert rows[rm.refund_attempts.name][0]["state"] == "failed"
    assert rows[rm.refund_facts.name] == rows[rm.financial_blocks.name] == []
    async with tenant_session(case.base.engine, case.tenant) as session:
        assert (await refund_balance(session, payment))["available_minor"] == amount


async def test_financial_projection_rollback_and_crash_after_commit_before_raw_marker_are_recoverable(payment_case, monkeypatch):
    case = payment_case
    payment, view = await paid_checkout(case)
    identifier = await reserve(case, payment, view["invoice"]["amount_minor"])
    await refund_remote(case, identifier)
    await case.payment_service.pump_events()
    receipt = (await case.payment_service.ingress.fetch_pending(tenant_id=case.tenant))[0]
    before = await financial_rows(case)
    from messenger_platform_api import billing_payment_apply

    async def fail_journal(*args):
        raise RuntimeError("synthetic projection interruption")

    with monkeypatch.context() as failure:
        failure.setattr(billing_payment_apply, "payment_journal", fail_journal)
        with pytest.raises(RuntimeError, match="synthetic projection interruption"):
            await case.payment_service.apply_receipt(receipt)
    assert await financial_rows(case) == before
    original_mark = case.payment_service.ingress.mark_receipt

    async def lost_marker(*args, **kwargs):
        raise OSError("synthetic marker response loss")

    with monkeypatch.context() as failure:
        failure.setattr(case.payment_service.ingress, "mark_receipt", lost_marker)
        with pytest.raises(OSError):
            await case.payment_service.apply_receipt(receipt)
    committed = await financial_rows(case)
    assert len(committed[rm.refund_facts.name]) == len(committed[rm.financial_blocks.name]) == 1
    assert (await case.payment_service.ingress.get_receipt(receipt["id"]))["state"] == "pending"
    assert await case.payment_service.apply_receipt(receipt)
    assert await financial_rows(case) == committed
    assert (await original_mark(receipt["id"], "processed"))["state"] == "processed"


async def test_valid_signature_with_forged_financial_body_cannot_create_fact_or_hold(payment_case):
    case = payment_case
    payment, view = await paid_checkout(case)
    identifier = await reserve(case, payment, 100)
    await refund_remote(case, identifier)
    event = (await case.fake_provider.pending_events())[0]
    raw, headers = await case.fake_provider.signed_event(event)
    body = json.loads(raw)
    body["amount_minor"] += 1
    forged = json.dumps(body, sort_keys=True, separators=(",", ":")).encode()
    from messenger_platform_api.billing_fake_provider import decrypt_merchant_secret
    async with case.base.admin.connect() as connection:
        merchant = (await connection.execute(select(pm.merchants).where(pm.merchants.c.id == case.payment_merchant_id))).mappings().one()
    secret = decrypt_merchant_secret(merchant, case.settings.encryption_key)
    # Header names are the actual provider contract, not tenant authority.
    from messenger_platform_api.billing_fake_provider import SIGNATURE_HEADER, TIMESTAMP_HEADER
    headers[SIGNATURE_HEADER] = sign_webhook(secret, headers[TIMESTAMP_HEADER], forged)
    receipt = await case.payment_service.ingress.receive(forged, headers)
    await case.payment_service.apply_receipt(await case.payment_service.ingress.get_receipt(receipt["receipt_id"]))
    rows = await financial_rows(case)
    assert rows[rm.refund_facts.name] == rows[rm.financial_blocks.name] == []
    assert (await case.payment_service.ingress.get_receipt(receipt["receipt_id"]))["state"] == "quarantined"


async def test_out_of_order_dispute_terminal_then_opened_keeps_terminal_and_one_hold(payment_case):
    case = payment_case
    _, view = await paid_checkout(case)
    before = await current_subscription(case)
    remote = await case.fake_provider.open_dispute(UUID(view["provider_object_id"]))
    await case.fake_provider.resolve_dispute(remote["id"], outcome="won")
    await case.payment_service.pump_events()
    receipts = await case.payment_service.ingress.fetch_pending(tenant_id=case.tenant)
    assert len(receipts) == 2
    for receipt in reversed(receipts):
        await case.payment_service.apply_receipt(receipt)
    rows = await financial_rows(case)
    assert sorted(row["revision"] for row in rows[rm.dispute_facts.name]) == [1, 2]
    assert max(rows[rm.dispute_facts.name], key=lambda row: row["revision"])["status"] == "won"
    assert len(rows[rm.financial_blocks.name]) == 1
    assert rows[bm.subscriptions.name][0]["control_version"] == before["control_version"] + 1
    assert rows[bm.subscriptions.name][0]["state"] == "suspended"


async def test_full_refunded_prepaid_renewal_never_activates_target_period(payment_case):
    case = payment_case
    await paid_checkout(case)
    sub = await current_subscription(case)
    payment, view = await paid_checkout(case, version=sub["control_version"], mode="renewal", key="renewal-financial-hold")
    assert view["state"] == "awaiting_period"
    before = await financial_rows(case)
    identifier = await reserve(case, payment, view["invoice"]["amount_minor"])
    await refund_remote(case, identifier)
    await case.payment_service.process_one(case.tenant)
    rows = await financial_rows(case)
    assert len(rows[rm.financial_blocks.name]) == 1
    assert rows[bm.subscriptions.name] == before[bm.subscriptions.name]
    assert (await details(case, payment))["state"] == "paid_unapplied"
    assert (await details(case, payment))["error_code"] == "billing_financial_block"
    assert rows[bm.periods.name] == before[bm.periods.name]


async def test_cold_controller_recovers_unknown_refund_from_stable_key(payment_case, monkeypatch):
    case = payment_case
    payment, view = await paid_checkout(case)
    identifier = await reserve(case, payment, view["invoice"]["amount_minor"])
    original = case.fake_provider.create_refund
    remote_rows = []

    async def lost(*args):
        remote_rows.append(await original(*args))
        raise TimeoutError("synthetic lost create")

    with monkeypatch.context() as loss:
        loss.setattr(case.fake_provider, "create_refund", lost)
        await case.payment_service.provision_refund(case.tenant, identifier)
    await case.fake_provider.confirm_refund(remote_rows[0]["id"])
    cold = BillingPaymentService(case.base.engine, case.settings, case.fake_provider, case.payment_service.ingress)
    assert await cold.reconcile_tenant(case.tenant)
    rows = await financial_rows(case)
    assert rows[rm.refund_attempts.name][0]["state"] == "confirmed"
    assert len(rows[rm.refund_facts.name]) == 1


async def test_dispute_before_paid_projection_stays_pending_and_fences_activation(payment_case, monkeypatch):
    case = payment_case
    issued = await checkout(case)
    assert issued.status_code == 201
    payment_id = UUID(issued.json()["id"])
    view = await details(case, payment_id)
    await case.fake_provider.confirm(UUID(view["provider_object_id"]))
    await case.fake_provider.open_dispute(UUID(view["provider_object_id"]))
    await case.payment_service.pump_events()
    receipts = await case.payment_service.ingress.fetch_pending(tenant_id=case.tenant)
    financial = next(row for row in receipts if b'fake-financial-v2' in case.payment_service.ingress.decrypt_receipt_raw(row))
    payment = next(row for row in receipts if row["id"] != financial["id"])
    assert not await case.payment_service.apply_receipt(financial)
    assert await case.payment_service.provision(case.tenant, payment_id)

    async def lost_existing_payment_response(*args):
        raise TimeoutError("synthetic response uncertainty while financial fence is held")

    with monkeypatch.context() as failure:
        failure.setattr(case.fake_provider, "create_payment", lost_existing_payment_response)
        assert not await case.payment_service.provision(case.tenant, payment_id)
    assert (await case.payment_service.ingress.get_receipt(financial["id"]))["state"] == "pending"
    assert await case.payment_service.apply_receipt(payment)
    view = await details(case, payment_id)
    assert view["payment_status"] == "paid" and view["state"] == "paid_unapplied"
    assert view["error_code"] == "financial_evidence_pending"
    assert (await current_subscription(case))["state"] == "trialing"
    assert await case.payment_service.apply_receipt(financial)
    view = await details(case, payment_id)
    assert view["state"] == "paid_unapplied" and view["error_code"] == "billing_financial_block"
    rows = await financial_rows(case)
    assert len(rows[rm.dispute_facts.name]) == len(rows[rm.financial_blocks.name]) == 1
    assert len(rows[bm.periods.name]) == 1 and rows[bm.periods.name][0]["kind"] == "trial"
