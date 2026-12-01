"""Owned cookie checkout fixtures; provider truth uses its separate PG role.

All merchant/global cleanup is restricted to the UUID created here. Tenant
immutable evidence is removed through the shared transactionally restored test
helper before deleting its merchant; no global truncate or production I/O.
"""
import os
import secrets
from dataclasses import replace
from uuid import uuid4

import httpx
import pytest
from sqlalchemy import delete, select, text

from messenger_platform_api import billing_models as bm, billing_payment_models as pm, billing_refund_models as rm
from messenger_platform_api.db import tenant_session
from messenger_platform_api.main import create_app
from test_billing_api import billing_case as _billing_fixture
from test_identity import ORIGIN, identity_case as _identity_fixture
from test_postgres import db_case as _database_fixture, purge_fixture_tenants

billing_case = _billing_fixture
identity_case = _identity_fixture
db_case = _database_fixture
CHECKOUTS = "/v1/billing/checkouts"
INVOICES = "/v1/billing/invoices"


@pytest.fixture
async def payment_case(billing_case):
    from messenger_platform_api.billing_fake_provider import encrypt_merchant_secret

    case = billing_case
    fake_url = os.getenv("TEST_BILLING_FAKE_DATABASE_URL")
    ingress_url = os.getenv("TEST_BILLING_INGRESS_DATABASE_URL")
    if not fake_url or not ingress_url:
        pytest.skip("Dedicated PostgreSQL fake-payment and ingress roles required")
    if not all(url.startswith("postgresql+asyncpg://") for url in (fake_url, ingress_url)):
        pytest.fail("Payment integration tests refuse non-PostgreSQL substitutes")
    merchant_id = uuid4()
    secret = secrets.token_hex(32)
    async with case.base.admin.begin() as connection:
        await connection.execute(pm.merchants.insert().values(id=merchant_id, provider="fake",
            code="checkout-" + merchant_id.hex, key_version=1, synthetic=True,
            secret_ciphertext=encrypt_merchant_secret(secret, merchant_id, 1, case.settings.encryption_key)))
    settings = replace(case.settings, billing_fake_enabled=True,
        billing_fake_database_url=fake_url, billing_ingress_database_url=ingress_url,
        billing_merchant_id=str(merchant_id))
    original_client, original_settings = case.client, case.settings
    service = None
    try:
        app = create_app(settings, case.base.engine, case.engine)
        service = app.state.billing_payment_service
        case.billing_app, case.payment_service, case.fake_provider = app, service, service.provider
        case.payment_merchant_id, case.settings = merchant_id, settings
        await service.initialize()
        async with tenant_session(case.base.engine, case.tenant) as session:
            case.demo_price = dict((await session.execute(select(bm.prices).where(
                bm.prices.c.plan_version_id == bm.BASIC_PLAN_ID,
                bm.prices.c.currency == "RUB"))).mappings().one())
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url=ORIGIN,
            headers=dict(original_client.headers), cookies=original_client.cookies) as client:
            case.client = client
            yield case
    finally:
        case.client, case.settings = original_client, original_settings
        if service is not None:
            await service.close()
        async with case.base.admin.begin() as connection:
            await purge_fixture_tenants(connection, case.tenants)
            protected = ((pm.fake_events, "billing_fake_event_immutable"),
                (pm.raw_receipts, "billing_payment_raw_immutable"), (pm.fake_objects, "billing_fake_object_immutable"),
                *rm.IMMUTABLE_MERCHANT_TABLES.items())
            for table, trigger in protected:
                await connection.execute(text(f"ALTER TABLE {table.name} DISABLE TRIGGER {trigger}"))
            for table in (pm.fake_events, pm.raw_receipts, rm.fake_refunds, rm.fake_disputes, pm.fake_objects):
                await connection.execute(delete(table).where(table.c.merchant_id == merchant_id))
            for table, trigger in protected:
                await connection.execute(text(f"ALTER TABLE {table.name} ENABLE TRIGGER {trigger}"))
            await connection.execute(delete(pm.merchants).where(pm.merchants.c.id == merchant_id))


async def checkout(case, *, version=1, slots=2, seats=3, mode="purchase", key="synthetic-checkout",
                   price_id=None, client=None, **extra):
    body = {"expected_version": version, "price_version_id": str(price_id or case.demo_price["id"]),
        "account_slots": slots, "operator_seats": seats, "mode": mode, **extra}
    return await (client or case.client).post(CHECKOUTS,
        headers={"Idempotency-Key": key} if key is not None else {}, json=body)


async def simulate(case, identifier, *, outcome="succeeded", client=None):
    return await (client or case.client).post(f"{CHECKOUTS}/{identifier}/simulate", json={"outcome": outcome})


async def reconcile(case, identifier, *, key="synthetic-reconcile", client=None):
    return await (client or case.client).post(f"{CHECKOUTS}/{identifier}/reconcile",
        headers={"Idempotency-Key": key}, json={})


async def payment_rows(case):
    async with tenant_session(case.base.engine, case.tenant) as session:
        tenant_rows = {table.name: [dict(row) for row in (await session.execute(select(table)
            .order_by(table.c.id))).mappings()] for table in
            (bm.subscriptions, bm.periods, bm.changes, pm.invoices, pm.attempts, pm.facts, pm.object_mappings)}
    async with case.base.admin.connect() as connection:
        for table in (pm.fake_objects, pm.fake_events, pm.raw_receipts):
            tenant_rows[table.name] = [dict(row) for row in (await connection.execute(select(table)
                .where(table.c.merchant_id == case.payment_merchant_id).order_by(table.c.id))).mappings()]
    return tenant_rows
