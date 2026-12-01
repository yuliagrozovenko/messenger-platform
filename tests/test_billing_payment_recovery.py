"""Bounded backlog fairness and cold worker recovery with owned synthetic truth."""
import asyncio
import os
from pathlib import Path
import subprocess
from uuid import UUID, uuid4

from sqlalchemy import func, insert, select

from messenger_platform_api import billing_models as bm, billing_payment_models as pm
from messenger_platform_api.db import tenant_session
from scripts.local import MODULE_DIRS, ROOT, local_child_environment, local_python_runtime
from billing_payment_fixture import (checkout, payment_rows, payment_case as _payment_fixture,
    billing_case as _billing_fixture, identity_case as _identity_fixture, db_case as _database_fixture)
from test_billing_checkout import assert_one_payment, details

payment_case = _payment_fixture
billing_case = _billing_fixture
identity_case = _identity_fixture
db_case = _database_fixture


async def lost_create(case, monkeypatch, *, version=1, key="lost-recovery"):
    original = case.fake_provider.create_payment
    created = []

    async def lost_response(provider_key, amount_minor, currency):
        remote = await original(provider_key, amount_minor, currency)
        created.append(remote)
        raise TimeoutError("synthetic durable response loss")

    with monkeypatch.context() as failure:
        failure.setattr(case.fake_provider, "create_payment", lost_response)
        issued = await checkout(case, version=version, key=key)
    assert issued.status_code == 201 and len(created) == 1
    return issued.json(), created[0]


async def test_worker_prioritizes_current_unknown_after_twenty_unpaid_intents(payment_case, monkeypatch):
    case = payment_case
    older = []
    for index in range(20):
        issued = await checkout(case, version=index + 1, key=f"older-unpaid-{index}")
        assert issued.status_code == 201
        older.append(UUID(issued.json()["id"]))
    issued, remote = await lost_create(case, monkeypatch, version=21)
    await case.fake_provider.confirm(remote["id"])
    assert (await details(case, issued["id"]))["state"] == "unknown"
    assert await case.payment_service.reconcile_tenant(case.tenant)
    assert (await details(case, issued["id"]))["state"] == "applied"
    # Updating old pending attempts rotates the remaining bounded backlog too.
    async with tenant_session(case.base.engine, case.tenant) as session:
        assert await session.scalar(select(func.count()).select_from(pm.attempts)
            .where(pm.attempts.c.id.in_(older), pm.attempts.c.state == "pending")) == 20
        assert await session.scalar(select(func.count()).select_from(pm.facts)) == 1
    seen = []
    original = case.payment_service.provision

    async def observed(tenant, identifier):
        seen.append(identifier)
        return await original(tenant, identifier)

    monkeypatch.setattr(case.payment_service, "provision", observed)
    await case.payment_service.reconcile_tenant(case.tenant, limit=10)
    await case.payment_service.reconcile_tenant(case.tenant, limit=10)
    assert set(seen) == set(older) and len(seen) == 20


async def test_foreign_receipt_backlog_cannot_hide_bound_tenant_payment(payment_case):
    case = payment_case
    own = await checkout(case)
    assert own.status_code == 201
    own_view = await details(case, own.json()["id"])
    async with tenant_session(case.base.engine, case.tenant) as session:
        template = dict((await session.execute(select(pm.invoices))).mappings().one())
    foreign = UUID(await case.workspace(case.client, "Synthetic unrelated payment backlog"))
    case.client.headers["X-Workspace-ID"] = str(case.tenant)
    async with tenant_session(case.base.engine, foreign) as session:
        foreign_sub = (await session.execute(select(bm.subscriptions))).mappings().one()
    pending = []
    for index in range(101):
        remote = await case.fake_provider.create_payment(f"foreign-backlog-{index}", template["amount_minor"], template["currency"])
        await case.fake_provider.confirm(remote["id"])
        pending.append((uuid4(), uuid4(), remote))
    async with tenant_session(case.base.engine, foreign) as session:
        for invoice_id, attempt_id, remote in pending:
            invoice = {**template, "id": invoice_id, "tenant_id": foreign,
                "subscription_id": foreign_sub["id"], "predecessor_period_id": foreign_sub["current_period_id"],
                "target_period_id": uuid4()}
            await session.execute(insert(pm.invoices).values(**invoice))
            await session.execute(insert(pm.attempts).values(id=attempt_id, tenant_id=foreign,
                subscription_id=foreign_sub["id"], invoice_id=invoice_id, merchant_id=case.payment_merchant_id,
                provider_key=remote["provider_key"], provider_object_id=remote["id"], state="pending"))
            await session.execute(insert(pm.object_mappings).values(id=uuid4(), tenant_id=foreign,
                attempt_id=attempt_id, merchant_id=case.payment_merchant_id, provider_object_id=remote["id"]))
    # Persist all 101 older receipts before this tenant's receipt. Their mappings
    # are known but their tenant has no processing turn in this scenario.
    await case.payment_service.pump_events(limit=100)
    await case.payment_service.pump_events(limit=100)
    await case.fake_provider.confirm(UUID(own_view["provider_object_id"]))
    await case.payment_service.pump_events(limit=100)
    assert len(await case.payment_service.ingress.fetch_pending()) == 100
    targeted = await case.payment_service.ingress.fetch_pending(tenant_id=case.tenant)
    assert len(targeted) == 1 and targeted[0]["provider_object_id"] == UUID(own_view["provider_object_id"])
    await case.payment_service.process_one(case.tenant)
    assert (await details(case, own.json()["id"]))["state"] == "applied"
    async with tenant_session(case.base.engine, foreign) as session:
        assert await session.scalar(select(func.count()).select_from(pm.facts)) == 0
        assert await session.scalar(select(func.count()).select_from(pm.attempts)
            .where(pm.attempts.c.state == "pending")) == 101


async def test_two_cold_job_processes_recover_lost_mapping_and_do_not_repeat_payment(payment_case, monkeypatch):
    case = payment_case
    issued, remote = await lost_create(case, monkeypatch)
    await case.fake_provider.confirm(remote["id"])
    settings = case.settings
    env = {name: value for name, value in os.environ.items() if name.lower() in
        {"path", "pathext", "systemroot", "systemdrive", "windir", "comspec", "temp", "tmp", "userprofile", "localappdata"}}
    env.update(APP_ENV="test", APP_ENCRYPTION_KEY=settings.encryption_key,
        DATABASE_URL=settings.database_url, BILLING_FAKE_ENABLED="1",
        BILLING_FAKE_DATABASE_URL=settings.billing_fake_database_url,
        BILLING_INGRESS_DATABASE_URL=settings.billing_ingress_database_url,
        BILLING_MERCHANT_ID=settings.billing_merchant_id,
        WORKER_GROUP="payment-recovery-" + uuid4().hex,
        ALLOW_PUBLIC_WEBHOOKS="0", DATABASE_POOL_SIZE="2", DATABASE_MAX_OVERFLOW="0",
        PYTHONPATH=os.pathsep.join(str(ROOT / directory) for directory in MODULE_DIRS))
    executable, env = local_python_runtime(local_child_environment(env, "jobs"))
    assert not any(name in env for name in ("DATABASE_ADMIN_URL", "IDENTITY_DATABASE_URL", "TEST_DATABASE_URL"))
    pids = []
    for _turn in range(2):
        child = await asyncio.create_subprocess_exec(executable, "-m", "messenger_platform_jobs",
            "--once", "--tenants", str(case.tenant), env=env, cwd=Path(ROOT),
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0)
        pids.append(child.pid)
        try:
            assert await asyncio.wait_for(child.wait(), timeout=30) == 0
        finally:
            if child.returncode is None:
                child.terminate()
                try:
                    await asyncio.wait_for(child.wait(), timeout=5)
                except TimeoutError:
                    child.kill()
                    await child.wait()
        assert child.returncode == 0
    assert len(set(pids)) == 2
    assert (await details(case, issued["id"]))["state"] == "applied"
    rows = await payment_rows(case)
    assert_one_payment(rows)
    assert len(rows[pm.raw_receipts.name]) == 1 and rows[pm.raw_receipts.name][0]["state"] == "processed"
    assert rows[pm.fake_events.name][0]["delivery_state"] == "delivered"
