"""Independent fake refund/dispute boundaries; never actual merchant activity."""
import asyncio
from dataclasses import dataclass, field
from datetime import timedelta
from functools import partial
import json
import os
import secrets
from uuid import UUID, uuid4

from cryptography.fernet import Fernet
import pytest
from sqlalchemy import func, insert, select, text, update
from sqlalchemy.exc import DBAPIError

from messenger_platform_api import billing_payment_models as pm, billing_refund_models as rm
from messenger_platform_api.billing_fake_financial import (financial_event_body, financial_uuid,
    refund_request_hash, validate_refund_money)
from messenger_platform_api.billing_fake_provider import (SIGNATURE_HEADER, TIMESTAMP_HEADER,
    FakePaymentProvider, PaymentProviderError, assert_fake_provider_role, encrypt_merchant_secret,
    merchant_context)
from messenger_platform_api.billing_payment_ingress import parse_payment_event
from messenger_platform_api.config import Settings
from messenger_platform_api.db import make_engine
from messenger_platform_api.security import sign_webhook, utcnow
from test_billing_payment_authority import hold_merchant, observe_insert
from test_send_authorization_races import drain, sender, wait_for_owned_lock


@pytest.mark.parametrize("amount,currency", [(0, "RUB"), (-1, "RUB"), (True, "RUB"),
    (1.0, "RUB"), ("1", "RUB"), (10**12+1, "RUB"), (1, "EUR"), (1, "rub")])
def test_refund_money_is_positive_strict_bounded_minor_units(amount, currency):
    with pytest.raises(PaymentProviderError):
        validate_refund_money(amount, currency)


@pytest.mark.parametrize("value", [None, True, 1, "x", uuid4().hex,
    "550E8400-E29B-41D4-A716-446655440000"])
def test_financial_identity_rejects_noncanonical_or_coerced_ids(value):
    with pytest.raises(PaymentProviderError, match="invalid_financial_object_id"):
        financial_uuid(value)


def test_refund_hash_binds_original_payment_money_and_currency():
    parent = uuid4()
    initial = refund_request_hash(parent, 100, "RUB")
    assert len(initial) == 64 and initial == refund_request_hash(str(parent), 100, "RUB")
    assert initial != refund_request_hash(uuid4(), 100, "RUB")
    assert initial != refund_request_hash(parent, 101, "RUB")
    assert initial != refund_request_hash(parent, 100, "USD")


@pytest.mark.parametrize("kind,status,revision", [("refund", "succeeded", None),
    ("refund", "failed", None), ("dispute", "opened", 1), ("dispute", "won", 2), ("dispute", "lost", 2)])
def test_financial_wire_body_preserves_parent_and_has_discriminated_authority(kind, status, revision):
    row = {"id": uuid4(), "payment_object_id": uuid4(), "amount_minor": 100,
           "currency": "USD", "provider_key": "frozen-refund-key", "revision": revision}
    event_id, merchant_id, now = uuid4(), uuid4(), utcnow()
    body = financial_event_body(event_id, merchant_id, row, kind, status, now)
    expected = {"schema_version", "provider", "synthetic", "event_id", "object_id", "merchant_id",
                "currency", "amount_minor", "status", "occurred_at", "kind", "financial_object_id",
                "provider_key" if kind == "refund" else "revision"}
    assert set(body) == expected and body["synthetic"] is True
    assert body["object_id"] == str(row["payment_object_id"])
    assert body["financial_object_id"] == str(row["id"])
    parsed = parse_payment_event(json.dumps(body, sort_keys=True, separators=(",", ":")).encode())
    assert parsed["event_id"] == event_id and parsed["merchant_id"] == merchant_id
    assert parsed["object_id"] == row["payment_object_id"] and parsed["financial_object_id"] == row["id"]
    assert parsed["occurred_at"] == now and parsed["occurred_at"].utcoffset() == timedelta(0)


@dataclass
class FinancialCase:
    admin: object = field(repr=False)
    fake_engine: object = field(repr=False)
    runtime_engine: object = field(repr=False)
    settings: Settings = field(repr=False)
    secret: str = field(repr=False)
    merchant_id: UUID
    foreign_merchant_id: UUID
    provider: FakePaymentProvider = field(repr=False)


@pytest.fixture
async def financial_case():
    names = ("TEST_DATABASE_ADMIN_URL", "TEST_BILLING_FAKE_DATABASE_URL", "TEST_DATABASE_URL")
    urls = [os.getenv(name) for name in names]
    if not all(urls):
        pytest.skip("Owned PostgreSQL admin/fake/runtime roles are required")
    if not all(url.startswith("postgresql+asyncpg://") for url in urls):
        pytest.fail("Financial tests refuse non-PostgreSQL substitutes")
    admin, fake_engine, runtime_engine = [make_engine(url, pool_size=2, max_overflow=0) for url in urls]
    key, secret, merchant_id, foreign_id = Fernet.generate_key().decode(), secrets.token_hex(32), uuid4(), uuid4()
    settings = Settings(database_url=urls[2], environment="test", billing_fake_enabled=True,
        encryption_key=key, billing_fake_database_url=urls[1], billing_merchant_id=str(merchant_id))
    async with admin.begin() as connection:
        for identifier in (merchant_id, foreign_id):
            await connection.execute(insert(pm.merchants).values(id=identifier, provider="fake",
                code="financial-test-" + identifier.hex, key_version=1, synthetic=True,
                secret_ciphertext=encrypt_merchant_secret(secret, identifier, 1, key)))
    provider = FakePaymentProvider(fake_engine, settings, merchant_id)
    try:
        await provider.initialize()
        yield FinancialCase(admin, fake_engine, runtime_engine, settings, secret, merchant_id, foreign_id, provider)
    finally:
        for engine in (fake_engine, runtime_engine):
            await engine.dispose()
        async with admin.begin() as connection:
            protected = ((pm.fake_events, "billing_fake_event_immutable"),
                (pm.raw_receipts, "billing_payment_raw_immutable"),
                *rm.IMMUTABLE_MERCHANT_TABLES.items(), (pm.fake_objects, "billing_fake_object_immutable"))
            for table, trigger in protected:
                await connection.execute(text(f"ALTER TABLE {table.name} DISABLE TRIGGER {trigger}"))
            for table, _trigger in protected:
                await connection.execute(table.delete().where(table.c.merchant_id.in_((merchant_id, foreign_id))))
            await connection.execute(text("SET CONSTRAINTS ALL IMMEDIATE"))
            for table, trigger in protected:
                await connection.execute(text(f"ALTER TABLE {table.name} ENABLE TRIGGER {trigger}"))
            await connection.execute(pm.merchants.delete().where(pm.merchants.c.id.in_((merchant_id, foreign_id))))
        await admin.dispose()


async def succeeded_payment(case, *, key="financial-parent", amount=10000, provider=None):
    provider = provider or case.provider
    payment = await provider.create_payment(key, amount, "RUB")
    return await provider.confirm(payment["id"])


async def financial_events(case, kind=None):
    events = await case.provider.pending_events()
    return [row for row in events if row["type"].startswith(kind + ".")] if kind else events


async def financial_snapshot(case):
    async with case.admin.connect() as connection:
        return {table.name: [dict(row) for row in (await connection.execute(select(table).where(
            table.c.merchant_id == case.merchant_id).order_by(table.c.id))).mappings()]
            for table in (pm.fake_objects, pm.fake_events, rm.fake_refunds, rm.fake_disputes)}


async def test_actual_refund_stable_key_concurrent_replay_binds_parent_and_exact_money(financial_case):
    case = financial_case
    parent = await succeeded_payment(case)
    rows = await asyncio.gather(*(case.provider.create_refund("stable-refund", parent["id"], 1000, "RUB") for _ in range(6)))
    assert len({row["id"] for row in rows}) == 1 and all(row["state"] == "pending" for row in rows)
    other = await succeeded_payment(case, key="other-parent")
    for amount, currency, identifier in ((1001, "RUB", parent["id"]),
        (1000, "USD", parent["id"]), (1000, "RUB", other["id"])):
        with pytest.raises(PaymentProviderError, match="refund_provider_idempotency_conflict"):
            await case.provider.create_refund("stable-refund", identifier, amount, currency)
    assert (await case.provider.get_refund(provider_key="stable-refund"))["id"] == rows[0]["id"]
    assert (await case.provider.get_refund(refund_id=rows[0]["id"]))["payment_object_id"] == parent["id"]
    assert len((await financial_snapshot(case))[rm.fake_refunds.name]) == 1


async def test_actual_concurrent_refunds_reserve_remote_balance_and_confirmed_failure_releases(financial_case):
    case = financial_case
    parent = await succeeded_payment(case)
    results = await asyncio.gather(*(case.provider.create_refund("balance-" + str(index), parent["id"], 6000, "RUB")
        for index in range(2)), return_exceptions=True)
    successes = [row for row in results if isinstance(row, dict)]
    failures = [error for error in results if isinstance(error, PaymentProviderError)]
    assert len(successes) == len(failures) == 1 and failures[0].code == "refund_provider_balance_exceeded"
    original = successes[0]
    # Caller uncertainty cannot release an independently persisted pending row.
    restarted = FakePaymentProvider(case.fake_engine, case.settings, case.merchant_id)
    assert (await restarted.get_refund(refund_id=original["id"]))["state"] == "pending"
    with pytest.raises(PaymentProviderError, match="refund_provider_balance_exceeded"):
        await restarted.create_refund("still-reserved", parent["id"], 5000, "RUB")
    await restarted.confirm_refund(original["id"], outcome="failed")
    full = await restarted.create_refund("released-remote-balance", parent["id"], 10000, "RUB")
    await restarted.confirm_refund(full["id"])
    with pytest.raises(PaymentProviderError, match="refund_provider_balance_exceeded"):
        await restarted.create_refund("over-full", parent["id"], 1, "RUB")
    assert await case.provider.get_payment(object_id=parent["id"]) == parent


async def test_actual_partial_refunds_sum_to_full_with_one_event_each_and_no_payment_mutation(financial_case):
    case = financial_case
    parent = await succeeded_payment(case)
    first = await case.provider.create_refund("partial-one", parent["id"], 4000, "RUB")
    second = await case.provider.create_refund("partial-two", parent["id"], 6000, "RUB")
    confirmed = await asyncio.gather(*(case.provider.confirm_refund(first["id"]) for _ in range(5)))
    assert len({row["confirmed_at"] for row in confirmed}) == 1
    await case.provider.confirm_refund(second["id"])
    events = await financial_events(case, "refund")
    assert len(events) == 2 and sum(row["body"]["amount_minor"] for row in events) == 10000
    assert all(row["object_id"] == parent["id"] for row in events)
    with pytest.raises(PaymentProviderError, match="refund_provider_terminal_conflict"):
        await case.provider.confirm_refund(first["id"], outcome="failed")
    with pytest.raises(PaymentProviderError, match="refund_provider_balance_exceeded"):
        await case.provider.create_refund("one-too-many", parent["id"], 1, "RUB")
    assert await case.provider.get_payment(object_id=parent["id"]) == parent


async def test_actual_lost_create_and_confirm_responses_survive_cold_provider_restart(financial_case):
    case = financial_case
    parent = await succeeded_payment(case)
    async def create_then_lose_response():
        await case.provider.create_refund("lost-refund-response", parent["id"], 3500, "RUB")
        raise TimeoutError
    with pytest.raises(TimeoutError):
        await create_then_lose_response()
    cold = FakePaymentProvider(case.fake_engine, case.settings, case.merchant_id)
    pending = await cold.get_refund(provider_key="lost-refund-response")
    assert pending == await cold.create_refund("lost-refund-response", parent["id"], 3500, "RUB")
    async def confirm_then_lose_response():
        await cold.confirm_refund(pending["id"])
        raise TimeoutError
    with pytest.raises(TimeoutError):
        await confirm_then_lose_response()
    cold_again = FakePaymentProvider(case.fake_engine, case.settings, case.merchant_id)
    terminal = await cold_again.get_refund(refund_id=pending["id"])
    assert terminal["state"] == "succeeded" and terminal == await cold_again.confirm_refund(pending["id"])
    assert len(await financial_events(case, "refund")) == 1


@pytest.mark.parametrize("outcome", ["won", "lost"])
async def test_actual_dispute_revisions_are_monotonic_and_historical_event_truth_survives(financial_case, outcome):
    case = financial_case
    parent = await succeeded_payment(case)
    opened = await asyncio.gather(*(case.provider.open_dispute(parent["id"]) for _ in range(5)))
    assert len({row["id"] for row in opened}) == 1 and all(row["revision"] == 1 for row in opened)
    identifier = opened[0]["id"]
    terminal = await asyncio.gather(*(case.provider.resolve_dispute(identifier, outcome=outcome) for _ in range(5)))
    assert all(row["status"] == outcome and row["revision"] == 2 for row in terminal)
    assert len({row["occurred_at"] for row in terminal}) == 1
    assert (await case.provider.open_dispute(parent["id"])) == terminal[0]
    assert (await case.provider.get_dispute(identifier)) == terminal[0]
    with pytest.raises(PaymentProviderError, match="dispute_provider_terminal_conflict"):
        await case.provider.resolve_dispute(identifier, outcome="lost" if outcome == "won" else "won")
    events = sorted(await financial_events(case, "dispute"), key=lambda row: row["body"]["revision"])
    assert [row["type"] for row in events] == ["dispute.opened", "dispute." + outcome]
    assert events[0]["body"]["occurred_at"] == opened[0]["occurred_at"].isoformat().replace("+00:00", "Z")
    assert await case.provider.get_financial_event(events[0]["id"]) == events[0]
    assert await case.provider.get_financial_event(events[1]["id"]) == events[1]
    assert await case.provider.get_payment(object_id=parent["id"]) == parent


@pytest.mark.parametrize("outcome", ["won", "lost"])
async def test_actual_dispute_blocks_new_refunds_but_existing_refund_can_finish(financial_case, outcome):
    case = financial_case
    parent = await succeeded_payment(case)
    existing = await case.provider.create_refund("issued-before-dispute", parent["id"], 3000, "RUB")
    dispute = await case.provider.open_dispute(parent["id"])
    assert await case.provider.create_refund("issued-before-dispute", parent["id"], 3000, "RUB") == existing
    with pytest.raises(PaymentProviderError, match="refund_provider_dispute_blocked"):
        await case.provider.create_refund("issued-after-dispute", parent["id"], 1000, "RUB")
    assert (await case.provider.confirm_refund(existing["id"]))["state"] == "succeeded"
    await case.provider.resolve_dispute(dispute["id"], outcome=outcome)
    if outcome == "lost":
        with pytest.raises(PaymentProviderError, match="refund_provider_dispute_blocked"):
            await case.provider.create_refund("terminal-new-refund", parent["id"], 1000, "RUB")
    else:
        assert (await case.provider.create_refund("terminal-new-refund", parent["id"], 7000, "RUB"))["state"] == "pending"


async def test_actual_refund_and_open_dispute_race_share_original_payment_guard(financial_case):
    case = financial_case
    parent = await succeeded_payment(case)
    results = await asyncio.gather(case.provider.create_refund("racing-dispute", parent["id"], 10000, "RUB"),
        case.provider.open_dispute(parent["id"]), return_exceptions=True)
    dispute = results[1]
    assert isinstance(dispute, dict) and dispute["status"] == "opened"
    if isinstance(results[0], PaymentProviderError):
        assert results[0].code == "refund_provider_dispute_blocked"
        assert (await financial_snapshot(case))[rm.fake_refunds.name] == []
    else:
        refund = results[0]
        assert refund["state"] == "pending" and (await case.provider.confirm_refund(refund["id"]))["state"] == "succeeded"


async def test_actual_financial_objects_require_remote_succeeded_positive_payment_and_exact_currency(financial_case):
    case = financial_case
    for key, amount, terminal in (("pending-parent", 100, None), ("failed-parent", 100, "failed"),
                                  ("zero-parent", 0, "succeeded")):
        parent = await case.provider.create_payment(key, amount, "RUB")
        if terminal:
            await case.provider.confirm(parent["id"], terminal)
        with pytest.raises(PaymentProviderError, match="invalid_refund_payment_state"):
            await case.provider.create_refund("invalid-" + key, parent["id"], 1, "RUB")
        with pytest.raises(PaymentProviderError, match="invalid_refund_payment_state"):
            await case.provider.open_dispute(parent["id"])
    parent = await succeeded_payment(case)
    with pytest.raises(PaymentProviderError, match="refund_provider_currency_conflict"):
        await case.provider.create_refund("foreign-currency", parent["id"], 100, "USD")
    for amount in (True, 0, -1, 1.0, 9999, 10001):
        with pytest.raises(PaymentProviderError, match="invalid_dispute_amount"):
            await case.provider.open_dispute(parent["id"], amount_minor=amount)


async def test_actual_financial_hmac_uses_stored_body_and_original_parent_event_context(financial_case):
    case = financial_case
    parent = await succeeded_payment(case)
    refund = await case.provider.create_refund("signed-refund", parent["id"], 1500, "RUB")
    await case.provider.confirm_refund(refund["id"])
    dispute = await case.provider.open_dispute(parent["id"])
    await case.provider.resolve_dispute(dispute["id"], outcome="lost")
    for event in await financial_events(case):
        if event["type"].startswith("payment."):
            continue
        raw, headers = await case.provider.signed_event({**event, "body": {"tenant_id": str(uuid4())}})
        assert headers[SIGNATURE_HEADER] == sign_webhook(case.secret, headers[TIMESTAMP_HEADER], raw)
        parsed = parse_payment_event(raw)
        assert parsed["object_id"] == parent["id"] and parsed["event_id"] == event["id"]
        assert parsed["financial_object_id"] == (refund["id"] if parsed["kind"] == "refund" else dispute["id"])
        assert json.loads(raw) == event["body"]
        again, _headers = await case.provider.signed_event(event)
        assert raw == again
        stored = await case.provider.get_financial_event(event["id"])
        assert stored["delivery_attempts"] == 2


async def test_actual_financial_role_rls_and_pool_scope_prevent_cross_merchant_or_tenant_reads(financial_case):
    case = financial_case
    parent = await succeeded_payment(case)
    own = await case.provider.create_refund("scope-key", parent["id"], 1000, "RUB")
    foreign = FakePaymentProvider(case.fake_engine, case.settings, case.foreign_merchant_id)
    other_parent = await succeeded_payment(case, provider=foreign)
    other = await foreign.create_refund("scope-key", other_parent["id"], 1000, "RUB")
    dispute = await foreign.open_dispute(other_parent["id"])
    with pytest.raises(PaymentProviderError, match="refund_provider_object_not_found"):
        await case.provider.get_refund(refund_id=other["id"])
    with pytest.raises(PaymentProviderError, match="dispute_provider_object_not_found"):
        await case.provider.get_dispute(dispute["id"])
    with pytest.raises(PaymentProviderError, match="payment_provider_object_not_found"):
        await case.provider.create_refund("other-parent-id", other_parent["id"], 100, "RUB")
    async with case.fake_engine.connect() as connection:
        assert (await connection.execute(select(rm.fake_refunds))).all() == []
        assert (await connection.execute(select(rm.fake_disputes))).all() == []
    for table in rm.TENANT_TABLES:
        with pytest.raises(DBAPIError):
            async with merchant_context(case.fake_engine, case.merchant_id) as session:
                await session.execute(select(table))
    for table in rm.MERCHANT_TABLES:
        with pytest.raises(DBAPIError):
            async with merchant_context(case.runtime_engine, case.merchant_id) as session:
                await session.execute(select(table))
    for engine in (case.admin, case.runtime_engine):
        async with engine.connect() as connection:
            with pytest.raises(PaymentProviderError, match="unsafe_fake_payment_database_role"):
                await assert_fake_provider_role(connection)
    assert (await case.provider.get_refund(provider_key="scope-key"))["id"] == own["id"]


async def test_actual_direct_provider_writes_cannot_bypass_balance_or_immutable_evidence(financial_case):
    case = financial_case
    parent = await succeeded_payment(case)
    refund = await case.provider.create_refund("db-guard-refund", parent["id"], 6000, "RUB")
    with pytest.raises(DBAPIError):
        async with merchant_context(case.fake_engine, case.merchant_id) as session:
            await session.execute(insert(rm.fake_refunds).values(id=uuid4(), merchant_id=case.merchant_id,
                payment_object_id=parent["id"], provider_key="db-balance-overrun",
                request_hash=refund_request_hash(parent["id"], 5000, "RUB"), amount_minor=5000,
                currency="RUB", state="pending", synthetic=True))
    for table, identifier, values in ((rm.fake_refunds, refund["id"], {"amount_minor": 1}),
                                    (pm.fake_objects, parent["id"], {"state": "failed"})):
        with pytest.raises(DBAPIError):
            async with merchant_context(case.fake_engine, case.merchant_id) as session:
                await session.execute(update(table).where(table.c.id == identifier).values(**values))
    dispute = await case.provider.open_dispute(parent["id"])
    await case.provider.resolve_dispute(dispute["id"], outcome="lost")
    with pytest.raises(DBAPIError):
        async with merchant_context(case.fake_engine, case.merchant_id) as session:
            await session.execute(update(rm.fake_disputes).where(rm.fake_disputes.c.id == dispute["id"])
                .values(status="opened", revision=1))
    with pytest.raises(DBAPIError):
        async with merchant_context(case.fake_engine, case.merchant_id) as session:
            await session.execute(insert(rm.fake_refunds).values(id=uuid4(), merchant_id=case.merchant_id,
                payment_object_id=parent["id"], provider_key="db-dispute-bypass",
                request_hash=refund_request_hash(parent["id"], 100, "RUB"), amount_minor=100,
                currency="RUB", state="pending", synthetic=True))
    assert await case.provider.get_payment(object_id=parent["id"]) == parent


@pytest.mark.parametrize("operation", ["create_refund", "confirm_refund", "open_dispute", "resolve_dispute"])
async def test_actual_financial_merchant_fk_wait_rechecks_revocation_and_rolls_back(financial_case, monkeypatch, operation):
    case = financial_case
    parent = await succeeded_payment(case)
    if operation == "create_refund":
        table = rm.fake_refunds
        action = partial(case.provider.create_refund, "revoked-refund", parent["id"], 1000, "RUB")
    elif operation == "confirm_refund":
        refund = await case.provider.create_refund("revoked-confirm", parent["id"], 1000, "RUB")
        table, action = pm.fake_events, partial(case.provider.confirm_refund, refund["id"])
    elif operation == "open_dispute":
        table, action = rm.fake_disputes, partial(case.provider.open_dispute, parent["id"])
    else:
        dispute = await case.provider.open_dispute(parent["id"])
        table, action = pm.fake_events, partial(case.provider.resolve_dispute, dispute["id"], outcome="lost")
    before = await financial_snapshot(case)
    waiting, backend = observe_insert(monkeypatch, table)
    pending = None
    try:
        async with case.admin.begin() as blocker:
            blocker_pid = await hold_merchant(blocker, case.merchant_id)
            pending = asyncio.create_task(sender(action()))
            await wait_for_owned_lock(case.admin, waiting, backend, blocker_pid)
            await blocker.execute(update(pm.merchants).where(pm.merchants.c.id == case.merchant_id)
                .values(revoked_at=func.clock_timestamp()))
        with pytest.raises(PaymentProviderError, match="invalid_payment_merchant") as rejected:
            await asyncio.wait_for(pending, 5)
        assert rejected.value.status_code == 401 and await financial_snapshot(case) == before
    finally:
        if pending is not None:
            await drain(pending)
