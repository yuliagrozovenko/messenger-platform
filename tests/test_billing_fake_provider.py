"""Independent provider truth and signed durable intake, never real payments."""
import asyncio
from contextlib import asynccontextmanager
from dataclasses import dataclass, field, replace
from datetime import timedelta
import hashlib
import json
import os
import secrets
from uuid import UUID, uuid4

from cryptography.fernet import Fernet
from fastapi import FastAPI
import httpx
import pytest
from sqlalchemy import func, insert, select, text, update
from sqlalchemy.exc import DBAPIError
from starlette.datastructures import Headers

from messenger_platform_api import billing_payment_models as pm, models as m
from messenger_platform_api.billing_fake_provider import (KEY_VERSION_HEADER, SIGNATURE_HEADER,
    TIMESTAMP_HEADER, FakePaymentProvider, PaymentProviderError, assert_fake_provider_role,
    decrypt_merchant_secret, encrypt_merchant_secret, merchant_context, payment_request_hash,
    require_fake_enabled, validate_provider_key)
from messenger_platform_api.billing_payment_ingress import (PaymentIngress, PaymentIngressError,
    assert_payment_ingress_role, decrypt_receipt_raw, encrypt_receipt_raw, parse_payment_event,
    parse_signature_headers, router)
from messenger_platform_api.config import Settings
from messenger_platform_api.db import make_engine
from messenger_platform_api.security import sign_webhook, utcnow


def event_body(**changes):
    return {"schema_version": "fake-payment-v1", "provider": "fake", "synthetic": True,
        "event_id": str(uuid4()), "object_id": str(uuid4()), "merchant_id": str(uuid4()),
        "currency": "RUB", "amount_minor": 10000, "status": "succeeded",
        "occurred_at": utcnow().isoformat().replace("+00:00", "Z"), **changes}


def encode_event(body):
    return json.dumps(body, sort_keys=True, separators=(",", ":")).encode()


@pytest.mark.parametrize("environment,enabled", [("production", True), ("test", False),
    ("development", False), ("Test", True), ("test", 1)])
def test_fake_requires_explicit_true_in_development_or_test(environment, enabled):
    settings = Settings(database_url="postgresql+asyncpg://unused", environment=environment,
                        billing_fake_enabled=enabled, encryption_key=Fernet.generate_key().decode())
    with pytest.raises(PaymentProviderError, match="fake_payment_disabled"):
        require_fake_enabled(settings)


@pytest.mark.parametrize("value", [None, "", "space key", "тест", "\n", "x"*129, True])
def test_provider_key_rejects_coercion_whitespace_unicode_and_unbounded_values(value):
    with pytest.raises(PaymentProviderError, match="invalid_payment_provider_key"):
        validate_provider_key(value)


@pytest.mark.parametrize("amount,currency", [(True, "RUB"), (-1, "RUB"), (10**12+1, "RUB"),
    (1.0, "RUB"), ("1", "RUB"), (100, "rub"), (100, "EUR")])
def test_provider_hash_uses_strict_minor_units_and_supported_currency(amount, currency):
    with pytest.raises(PaymentProviderError):
        payment_request_hash(amount, currency)


def test_request_hash_binds_money_and_currency_with_deterministic_encoding():
    initial = payment_request_hash(10000, "RUB")
    assert len(initial) == 64 and initial == payment_request_hash(10000, "RUB")
    assert initial != payment_request_hash(10001, "RUB") != payment_request_hash(10001, "USD")


@pytest.mark.parametrize("changes", [{"tenant_id": str(uuid4())}, {"synthetic": 1},
    {"amount_minor": True}, {"amount_minor": 10**12+1}, {"currency": "EUR"},
    {"status": "pending"}, {"event_id": "not-an-id"}, {"object_id": 1},
    {"merchant_id": str(uuid4()).upper()}, {"occurred_at": "2026-10-11T00:00:00+07:00"},
    {"occurred_at": "2026-02-30T00:00:00Z"}, {"occurred_at": "infinity"}])
def test_signed_event_parser_rejects_extra_authority_and_invalid_contract(changes):
    with pytest.raises(PaymentIngressError, match="invalid_payment_event_body"):
        parse_payment_event(encode_event(event_body(**changes)))


@pytest.mark.parametrize("raw", [b"", b"x"*65537, b"\xff", b"[]", b"{\"amount_minor\":NaN}",
    b"{\"synthetic\":true,\"synthetic\":true}"], ids=["empty", "too_large", "non_utf8", "array", "nonfinite", "duplicate"])
def test_event_parser_rejects_ambiguous_json_or_unbounded_exact_bytes(raw):
    with pytest.raises(PaymentIngressError, match="invalid_payment_event_body"):
        parse_payment_event(raw)


def test_event_parser_preserves_large_minor_units_and_typed_utc_ids():
    body = event_body(amount_minor=10**12)
    parsed = parse_payment_event(encode_event(body))
    assert parsed["amount_minor"] == 10**12 and type(parsed["amount_minor"]) is int
    assert parsed["event_id"] == UUID(body["event_id"])
    assert parsed["occurred_at"].utcoffset() == timedelta(0)


def test_duplicate_or_malformed_signature_headers_are_rejected_before_storage():
    good = {TIMESTAMP_HEADER: "1790000000", KEY_VERSION_HEADER: "1", SIGNATURE_HEADER: "v1=" + "a"*64}
    assert parse_signature_headers(good) == ("1790000000", "v1=" + "a"*64, 1)
    for header, value in [(TIMESTAMP_HEADER, "+1"), (KEY_VERSION_HEADER, "01"),
                          (KEY_VERSION_HEADER, str(2**31)), (SIGNATURE_HEADER, "v1=" + "A"*64)]:
        with pytest.raises(PaymentIngressError, match="invalid_payment_signature"):
            parse_signature_headers({**good, header: value})
    duplicate = Headers(raw=[(key.lower().encode(), value.encode()) for key, value in good.items()]
                        + [(SIGNATURE_HEADER.lower().encode(), good[SIGNATURE_HEADER].encode())])
    with pytest.raises(PaymentIngressError, match="invalid_payment_signature"):
        parse_signature_headers(duplicate)


def test_secret_envelope_binds_merchant_and_key_version_without_plaintext_storage():
    key, merchant_id, secret = Fernet.generate_key().decode(), uuid4(), secrets.token_hex(32)
    row = {"id": merchant_id, "key_version": 1,
           "secret_ciphertext": encrypt_merchant_secret(secret, merchant_id, 1, key)}
    assert secret not in row["secret_ciphertext"] and decrypt_merchant_secret(row, key) == secret
    for change in ({"id": uuid4()}, {"key_version": 2}):
        with pytest.raises(PaymentProviderError, match="stored_payment_merchant_secret_invalid"):
            decrypt_merchant_secret({**row, **change}, key)


@pytest.mark.parametrize("field_name", ["id", "merchant_id", "provider_event_id", "provider_object_id",
                                       "raw_sha256", "key_version", "raw_size"])
def test_encrypted_raw_receipt_is_bound_to_every_immutable_context_field(field_name):
    key, raw = Fernet.generate_key().decode(), encode_event(event_body())
    row = {"id": uuid4(), "merchant_id": uuid4(), "provider_event_id": uuid4(),
        "provider_object_id": uuid4(), "raw_sha256": hashlib.sha256(raw).hexdigest(), "raw_size": len(raw),
        "key_version": 1}
    row["raw_ciphertext"] = encrypt_receipt_raw(raw, row, key)
    assert decrypt_receipt_raw(row, key) == raw and raw.decode() not in row["raw_ciphertext"]
    changed = {**row, field_name: 2 if field_name == "key_version" else len(raw)+1 if field_name == "raw_size"
               else "0"*64 if field_name == "raw_sha256" else uuid4()}
    with pytest.raises(PaymentIngressError, match="stored_payment_raw_invalid"):
        decrypt_receipt_raw(changed, key)


@dataclass
class ProviderCase:
    admin: object = field(repr=False)
    fake_engine: object = field(repr=False)
    ingress_engine: object = field(repr=False)
    runtime_engine: object = field(repr=False)
    settings: Settings = field(repr=False)
    secret: str = field(repr=False)
    merchant_id: UUID
    foreign_merchant_id: UUID
    provider: FakePaymentProvider = field(repr=False)
    ingress: PaymentIngress = field(repr=False)


@pytest.fixture
async def provider_case():
    urls = [os.getenv(name) for name in ("TEST_DATABASE_ADMIN_URL", "TEST_DATABASE_URL",
        "TEST_BILLING_FAKE_DATABASE_URL", "TEST_BILLING_INGRESS_DATABASE_URL")]
    if not all(urls):
        pytest.skip("Owned PostgreSQL admin/runtime/fake/ingress roles are required")
    if not all(url.startswith("postgresql+asyncpg://") for url in urls):
        pytest.fail("Payment tests refuse non-PostgreSQL substitutes")
    admin, runtime_engine, fake_engine, ingress_engine = [make_engine(url, pool_size=2, max_overflow=0) for url in urls]
    key, secret = Fernet.generate_key().decode(), secrets.token_hex(32)
    merchant_id, foreign_id = uuid4(), uuid4()
    settings = Settings(database_url=urls[1], environment="test", billing_fake_enabled=True,
        encryption_key=key, billing_fake_database_url=urls[2], billing_ingress_database_url=urls[3],
        billing_merchant_id=str(merchant_id))
    async with admin.begin() as connection:
        for identifier in (merchant_id, foreign_id):
            await connection.execute(insert(pm.merchants).values(id=identifier, provider="fake",
                code="provider-test-" + identifier.hex, key_version=1, synthetic=True,
                secret_ciphertext=encrypt_merchant_secret(secret, identifier, 1, key)))
    provider, ingress = FakePaymentProvider(fake_engine, settings, merchant_id), PaymentIngress(ingress_engine, settings, merchant_id)
    try:
        await provider.initialize()
        await ingress.initialize()
        yield ProviderCase(admin, fake_engine, ingress_engine, runtime_engine, settings, secret,
                           merchant_id, foreign_id, provider, ingress)
    finally:
        for engine in (fake_engine, ingress_engine, runtime_engine):
            await engine.dispose()
        async with admin.begin() as connection:
            for table, trigger in ((pm.raw_receipts, "billing_payment_raw_immutable"),
                (pm.fake_events, "billing_fake_event_immutable"), (pm.fake_objects, "billing_fake_object_immutable")):
                await connection.execute(text(f"ALTER TABLE {table.name} DISABLE TRIGGER {trigger}"))
                await connection.execute(table.delete().where(table.c.merchant_id.in_((merchant_id, foreign_id))))
                await connection.execute(text(f"ALTER TABLE {table.name} ENABLE TRIGGER {trigger}"))
            await connection.execute(pm.merchants.delete().where(pm.merchants.c.id.in_((merchant_id, foreign_id))))
        await admin.dispose()


async def signed_confirmation(case, *, provider_key="synthetic-payment", outcome="succeeded"):
    obj = await case.provider.create_payment(provider_key, 10000, "RUB")
    await case.provider.confirm(obj["id"], outcome)
    event = next(row for row in await case.provider.pending_events() if row["object_id"] == obj["id"])
    raw, headers = await case.provider.signed_event(event)
    return obj, event, raw, headers


async def test_actual_separate_roles_reject_runtime_admin_and_cross_domain_privileges(provider_case):
    case = provider_case
    for engine in (case.admin, case.runtime_engine, case.ingress_engine):
        async with engine.connect() as connection:
            with pytest.raises(PaymentProviderError, match="unsafe_fake_payment_database_role"):
                await assert_fake_provider_role(connection)
    for engine in (case.admin, case.runtime_engine, case.fake_engine):
        async with engine.connect() as connection:
            with pytest.raises(PaymentIngressError, match="unsafe_payment_ingress_database_role"):
                await assert_payment_ingress_role(connection)
    for engine, table in ((case.fake_engine, m.workspaces), (case.fake_engine, pm.raw_receipts),
                          (case.ingress_engine, pm.fake_objects), (case.ingress_engine, pm.invoices)):
        with pytest.raises(DBAPIError):
            async with merchant_context(engine, case.merchant_id) as session:
                await session.execute(select(table))


async def test_actual_provider_key_concurrent_replay_has_one_independent_object(provider_case):
    case = provider_case
    objects = await asyncio.gather(*(case.provider.create_payment("stable-provider-key", 10000, "RUB") for _ in range(6)))
    assert len({row["id"] for row in objects}) == 1 and all(row["state"] == "pending" for row in objects)
    with pytest.raises(PaymentProviderError, match="payment_provider_idempotency_conflict"):
        await case.provider.create_payment("stable-provider-key", 10001, "RUB")
    with pytest.raises(PaymentProviderError, match="payment_provider_idempotency_conflict"):
        await case.provider.create_payment("stable-provider-key", 10000, "USD")
    assert (await case.provider.get_payment(provider_key="stable-provider-key"))["id"] == objects[0]["id"]
    async with case.admin.connect() as connection:
        assert await connection.scalar(select(func.count()).select_from(pm.fake_objects).where(
            pm.fake_objects.c.merchant_id == case.merchant_id)) == 1
        assert await connection.scalar(select(func.count()).select_from(pm.attempts).where(
            pm.attempts.c.merchant_id == case.merchant_id)) == 0


async def test_actual_provider_truth_survives_lost_response_and_new_service_instance(provider_case):
    case = provider_case
    async def create_then_lose_response():
        await case.provider.create_payment("lost-response", 10000, "RUB")
        raise TimeoutError
    with pytest.raises(TimeoutError):
        await create_then_lose_response()
    restarted = FakePaymentProvider(case.fake_engine, case.settings, case.merchant_id)
    recovered = await restarted.get_payment(provider_key="lost-response")
    assert recovered["id"] == (await restarted.create_payment("lost-response", 10000, "RUB"))["id"]
    assert recovered["state"] == "pending"


@pytest.mark.parametrize("outcome", ["succeeded", "failed"])
async def test_actual_terminal_confirmation_emits_exactly_one_immutable_event(provider_case, outcome):
    case = provider_case
    obj = await case.provider.create_payment("one-confirmation", 10000, "RUB")
    outcomes = await asyncio.gather(*(case.provider.confirm(obj["id"], outcome) for _ in range(5)))
    assert all(row["state"] == outcome for row in outcomes)
    assert len({row["confirmed_at"] for row in outcomes}) == 1
    with pytest.raises(PaymentProviderError, match="payment_provider_terminal_conflict"):
        await case.provider.confirm(obj["id"], "failed" if outcome == "succeeded" else "succeeded")
    assert len(await case.provider.pending_events()) == 1
    with pytest.raises(DBAPIError):
        async with merchant_context(case.fake_engine, case.merchant_id) as session:
            await session.execute(update(pm.fake_events).values(body={"synthetic": True}))
    with pytest.raises(DBAPIError):
        async with merchant_context(case.fake_engine, case.merchant_id) as session:
            await session.execute(update(pm.fake_objects).values(amount_minor=1))


async def test_actual_merchant_scope_and_pool_context_do_not_leak_provider_truth(provider_case):
    case = provider_case
    own = await case.provider.create_payment("shared-visible-key", 10000, "RUB")
    foreign = FakePaymentProvider(case.fake_engine, case.settings, case.foreign_merchant_id)
    other = await foreign.create_payment("shared-visible-key", 10000, "RUB")
    assert own["id"] != other["id"]
    with pytest.raises(PaymentProviderError, match="payment_provider_object_not_found"):
        await case.provider.get_payment(object_id=other["id"])
    async with case.fake_engine.connect() as connection:
        assert (await connection.execute(select(pm.fake_objects))).all() == []
        assert (await connection.execute(select(pm.merchants))).all() == []
    assert (await case.provider.get_payment(provider_key="shared-visible-key"))["id"] == own["id"]


async def test_actual_signed_intake_commits_encrypted_pending_without_mapping_before_ack(provider_case):
    case = provider_case
    obj, _event, raw, headers = await signed_confirmation(case)
    result = await case.ingress.receive(raw, headers, merchant_id=case.merchant_id)
    restarted = PaymentIngress(case.ingress_engine, case.settings, case.merchant_id)
    receipt = await restarted.get_receipt(result["receipt_id"])
    assert receipt["state"] == "pending" and not result["duplicate"]
    assert restarted.decrypt_receipt_raw(receipt) == raw
    assert await restarted.lookup_mapping(obj["id"]) is None
    assert receipt["raw_sha256"] == hashlib.sha256(raw).hexdigest() and raw.decode() not in receipt["raw_ciphertext"]
    assert [row["id"] for row in await restarted.fetch_pending()] == [receipt["id"]]
    with pytest.raises(DBAPIError):
        async with merchant_context(case.ingress_engine, case.merchant_id) as session:
            await session.execute(update(pm.raw_receipts).values(raw_sha256="0"*64))


async def test_actual_concurrent_signed_replays_store_one_raw_receipt(provider_case):
    case = provider_case
    _obj, _event, raw, headers = await signed_confirmation(case)
    results = await asyncio.gather(*(case.ingress.receive(raw, headers) for _ in range(6)))
    assert len({row["receipt_id"] for row in results}) == 1
    assert sum(not row["duplicate"] for row in results) == 1
    await case.provider.mark_event_delivered((await case.provider.pending_events())[0]["id"])
    assert await case.provider.pending_events() == []
    async with case.admin.connect() as connection:
        assert await connection.scalar(select(func.count()).select_from(pm.raw_receipts).where(
            pm.raw_receipts.c.merchant_id == case.merchant_id)) == 1


async def test_actual_authenticated_conflicting_bytes_are_preserved_and_quarantined(provider_case):
    case = provider_case
    _obj, _event, raw, headers = await signed_confirmation(case)
    first = await case.ingress.receive(raw, headers)
    conflicting_raw = encode_event({**json.loads(raw), "amount_minor": 10001})
    conflicting_headers = {**headers, SIGNATURE_HEADER: sign_webhook(case.secret, headers[TIMESTAMP_HEADER], conflicting_raw)}
    second = await case.ingress.receive(conflicting_raw, conflicting_headers)
    conflict = await case.ingress.get_receipt(second["receipt_id"])
    assert first["receipt_id"] != second["receipt_id"]
    assert conflict["state"] == "quarantined" and conflict["error_code"] == "payment_event_conflict"
    assert case.ingress.decrypt_receipt_raw(conflict) == conflicting_raw
    assert (await case.ingress.receive(conflicting_raw, conflicting_headers))["duplicate"] is True
    assert [row["id"] for row in await case.ingress.fetch_pending()] == [first["receipt_id"]]


@pytest.mark.parametrize("invalid", ["signature", "stale", "future", "key_version", "merchant", "revoked"])
async def test_actual_invalid_authentication_does_not_persist_or_ack(provider_case, invalid):
    case = provider_case
    _obj, _event, raw, headers = await signed_confirmation(case)
    route_merchant = case.merchant_id
    if invalid == "signature":
        headers[SIGNATURE_HEADER] = "v1=" + "0"*64
    elif invalid in {"stale", "future"}:
        headers[TIMESTAMP_HEADER] = str(int(utcnow().timestamp()) + (-301 if invalid == "stale" else 301))
        headers[SIGNATURE_HEADER] = sign_webhook(case.secret, headers[TIMESTAMP_HEADER], raw)
    elif invalid == "key_version":
        headers[KEY_VERSION_HEADER] = "2"
    elif invalid == "merchant":
        route_merchant = case.foreign_merchant_id
    else:
        async with case.admin.begin() as connection:
            await connection.execute(update(pm.merchants).where(pm.merchants.c.id == case.merchant_id)
                .values(revoked_at=func.clock_timestamp()))
    with pytest.raises((PaymentIngressError, PaymentProviderError)) as rejected:
        await case.ingress.receive(raw, headers, merchant_id=route_merchant)
    assert rejected.value.status_code == 401
    async with case.admin.connect() as connection:
        assert await connection.scalar(select(func.count()).select_from(pm.raw_receipts).where(
            pm.raw_receipts.c.merchant_id == case.merchant_id)) == 0


async def test_actual_pending_backoff_is_db_deadline_bounded_and_targeted_reconcile_can_bypass(provider_case):
    case = provider_case
    obj, _event, raw, headers = await signed_confirmation(case)
    received = await case.ingress.receive(raw, headers)
    deferred = await case.ingress.mark_receipt(received["receipt_id"], "pending", "payment_mapping_pending")
    assert deferred["processing_attempts"] == 1 and deferred["processed_at"] is None
    assert deferred["next_attempt_at"] > deferred["created_at"]
    # Prove query semantics with an explicit owned DB deadline, independent of
    # machine speed or a guessed wall-clock race against the one-second delay.
    async with case.admin.begin() as connection:
        await connection.execute(update(pm.raw_receipts).where(pm.raw_receipts.c.id == received["receipt_id"])
            .values(next_attempt_at=func.clock_timestamp() + timedelta(hours=1)))
    assert await case.ingress.fetch_pending() == []
    assert [row["id"] for row in await case.ingress.fetch_pending(object_id=obj["id"])] == [received["receipt_id"]]
    terminal = await case.ingress.mark_receipt(received["receipt_id"], "processed")
    assert terminal["state"] == "processed" and terminal["processing_attempts"] == 2
    assert terminal["processed_at"] is not None
    assert await case.ingress.mark_receipt(received["receipt_id"], "processed") == terminal
    assert await case.ingress.mark_receipt(received["receipt_id"], "pending", "payment_mapping_pending") == terminal
    with pytest.raises(PaymentIngressError, match="payment_receipt_terminal_conflict"):
        await case.ingress.mark_receipt(received["receipt_id"], "quarantined", "different_reason")


async def test_actual_signing_uses_stored_event_body_and_durable_delivery_attempts(provider_case):
    case = provider_case
    _obj, event, raw, _headers = await signed_confirmation(case)
    again, _headers = await case.provider.signed_event({**event, "body": event_body(amount_minor=0)})
    assert again == raw
    pending = await case.provider.pending_events()
    assert len(pending) == 1 and pending[0]["delivery_attempts"] == 2


async def test_actual_http_storage_failure_rolls_back_raw_before_ack_and_retry_commits(provider_case, monkeypatch):
    from messenger_platform_api import billing_payment_ingress as intake
    case = provider_case
    obj, _event, raw, headers = await signed_confirmation(case)
    app = FastAPI()
    app.state.settings, app.state.billing_payment_ingress = case.settings, case.ingress
    app.include_router(router())
    original_context = intake.merchant_context

    @asynccontextmanager
    async def fail_before_commit(engine, merchant_id):
        async with original_context(engine, merchant_id) as session:
            yield session
            # The real INSERT has run; failing at the transaction boundary must
            # roll it back before the HTTP handler can acknowledge this event.
            assert await session.scalar(select(func.count()).select_from(pm.raw_receipts)) == 1
            raise DBAPIError(None, None, RuntimeError("synthetic precommit failure"))

    route = f"/v1/provider-webhooks/payments/fake/{case.merchant_id}"
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test.local") as client:
        with monkeypatch.context() as failure:
            failure.setattr(intake, "merchant_context", fail_before_commit)
            rejected = await client.post(route, content=raw, headers=headers)
        assert rejected.status_code == 503
        async with merchant_context(case.ingress_engine, case.merchant_id) as session:
            assert await session.scalar(select(func.count()).select_from(pm.raw_receipts)) == 0
        accepted = await client.post(route, content=raw, headers=headers)
        assert accepted.status_code == 200 and accepted.json()["duplicate"] is False
        # A fresh transaction under the restricted role sees committed evidence
        # after ACK; no provider mapping or subscription was needed for intake.
        stored = await case.ingress.get_receipt(accepted.json()["receipt_id"])
        assert stored["state"] == "pending" and case.ingress.decrypt_receipt_raw(stored) == raw
        assert await case.ingress.lookup_mapping(obj["id"]) is None
        repeated = await client.post(route, content=raw, headers=headers)
        assert repeated.status_code == 200 and repeated.json() == {**accepted.json(), "duplicate": True}


async def test_payment_webhook_route_returns_503_on_storage_failure_and_404_when_disabled(monkeypatch):
    key = Fernet.generate_key().decode()
    enabled = Settings(database_url="postgresql+asyncpg://unused", environment="test",
        billing_fake_enabled=True, encryption_key=key)
    app = FastAPI()
    app.state.settings = enabled
    class FailedStorage:
        async def receive(self, *_args, **_kwargs):
            raise DBAPIError(None, None, RuntimeError("synthetic failure"))
    app.state.billing_payment_ingress = FailedStorage()
    app.include_router(router())
    headers = {TIMESTAMP_HEADER: "1790000000", KEY_VERSION_HEADER: "1", SIGNATURE_HEADER: "v1=" + "a"*64}
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test.local") as client:
        route = f"/v1/provider-webhooks/payments/fake/{uuid4()}"
        assert (await client.post(route, content=encode_event(event_body()), headers=headers)).status_code == 503
        app.state.settings = replace(enabled, environment="production")
        assert (await client.post(route, content=encode_event(event_body()), headers=headers)).status_code == 404
        app.state.settings = enabled
        assert (await client.post(route, content=b"x"*65537, headers=headers)).status_code == 413
        del app.state.billing_payment_ingress
        assert (await client.post(route, content=b"{}", headers=headers)).status_code == 404
