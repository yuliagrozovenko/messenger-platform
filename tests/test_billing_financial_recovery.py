"""Committed synthetic commands survive crashes before provider I/O."""
import asyncio
import os
from pathlib import Path
import subprocess
from uuid import uuid4

import pytest
from sqlalchemy import select

from messenger_platform_api import billing_models as bm, billing_refund_models as rm
from messenger_platform_api.billing_payment_apply import BillingPaymentService
from messenger_platform_api.db import tenant_session
from scripts.local import MODULE_DIRS, ROOT, local_child_environment, local_python_runtime
from billing_payment_fixture import (payment_case as _payment_fixture, billing_case as _billing_fixture,
    identity_case as _identity_fixture, db_case as _database_fixture)
from test_billing_refunds_api import paid, issue, confirm, financial, subscription, snapshot

payment_case = _payment_fixture
billing_case = _billing_fixture
identity_case = _identity_fixture
db_case = _database_fixture


async def open_dispute(case, payment, *, key="financial-recovery-open"):
    version = (await subscription(case))["control_version"]
    return await case.client.post(f"/v1/billing/checkouts/{payment['id']}/dispute",
        headers={"Idempotency-Key": key}, json={"expected_version": version})


async def unavailable(*args, **kwargs):
    raise TimeoutError("synthetic crash before external effect")


@pytest.mark.parametrize("action", ["refund_confirm", "dispute_open", "dispute_resolve"])
async def test_cold_controller_executes_durable_command_without_api_replay(payment_case, monkeypatch, action):
    case = payment_case
    payment = await paid(case)
    if action == "refund_confirm":
        refund = await issue(case, payment, amount=payment["invoice"]["amount_minor"])
        assert refund.status_code == 201
        with monkeypatch.context() as interrupted:
            interrupted.setattr(case.fake_provider, "confirm_refund", unavailable)
            assert (await confirm(case, refund.json()["id"])).status_code == 503
    elif action == "dispute_open":
        with monkeypatch.context() as interrupted:
            interrupted.setattr(case.fake_provider, "open_dispute", unavailable)
            assert (await open_dispute(case, payment)).status_code == 503
    else:
        assert (await open_dispute(case, payment)).status_code == 201
        dispute_id = (await financial(case, payment))["dispute"]["id"]
        with monkeypatch.context() as interrupted:
            interrupted.setattr(case.fake_provider, "resolve_dispute", unavailable)
            response = await case.client.post(f"/v1/billing/disputes/{dispute_id}/simulate", json={"outcome": "won"})
            assert response.status_code == 503
    before = await snapshot(case)
    cold = BillingPaymentService(case.base.engine, case.settings, case.fake_provider, case.payment_service.ingress)
    assert await cold.reconcile_tenant(case.tenant)
    view = await financial(case, payment)
    if action == "refund_confirm":
        assert view["balance"]["refunded_minor"] == payment["invoice"]["amount_minor"]
        assert view["balance"]["reserved_minor"] == 0
    else:
        assert view["dispute"]["status"] == ("won" if action == "dispute_resolve" else "opened")
    assert len(view["blocks"]) == 1 and (await subscription(case))["state"] == "suspended"
    after = await snapshot(case)
    commands = [row for row in before[bm.changes.name] if row["action"].startswith("billing.fake_")]
    assert [row for row in after[bm.changes.name] if row["action"].startswith("billing.fake_")] == commands
    calls = []
    method = {"refund_confirm": "confirm_refund", "dispute_open": "open_dispute", "dispute_resolve": "resolve_dispute"}[action]

    async def no_repeat(*args, **kwargs):
        calls.append(True)
        raise AssertionError("Terminal command must be excluded before provider I/O")

    with monkeypatch.context() as terminal:
        terminal.setattr(case.fake_provider, method, no_repeat)
        await cold.reconcile_tenant(case.tenant)
    assert calls == [] and await snapshot(case) == after


async def test_opposite_terminal_commands_do_not_repeat_after_independent_outcome_fact(payment_case, monkeypatch):
    case = payment_case
    payment = await paid(case)
    refund = await issue(case, payment, amount=1000)
    identifier = refund.json()["id"]
    # Both committed commands lost their responses before any remote effect.
    with monkeypatch.context() as interrupted:
        interrupted.setattr(case.fake_provider, "confirm_refund", unavailable)
        assert (await confirm(case, identifier, outcome="succeeded")).status_code == 503
        assert (await confirm(case, identifier, outcome="failed")).status_code == 503
    await case.payment_service.reconcile_tenant(case.tenant)
    async with tenant_session(case.base.engine, case.tenant) as session:
        result = (await session.execute(select(rm.refund_attempts))).mappings().one()
        assert result["state"] == "confirmed"
        assert await session.scalar(select(rm.refund_facts.c.amount_minor)) == 1000
    after = await snapshot(case)
    await case.payment_service.reconcile_tenant(case.tenant)
    assert await snapshot(case) == after


async def cold_jobs(case):
    settings = case.settings
    env = {name: value for name, value in os.environ.items() if name.lower() in
        {"path", "pathext", "systemroot", "systemdrive", "windir", "comspec", "temp", "tmp", "userprofile", "localappdata"}}
    env.update(APP_ENV="test", APP_ENCRYPTION_KEY=settings.encryption_key,
        DATABASE_URL=settings.database_url, BILLING_FAKE_ENABLED="1",
        BILLING_FAKE_DATABASE_URL=settings.billing_fake_database_url,
        BILLING_INGRESS_DATABASE_URL=settings.billing_ingress_database_url,
        BILLING_MERCHANT_ID=settings.billing_merchant_id,
        WORKER_GROUP="financial-recovery-" + uuid4().hex,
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


async def test_two_actual_cold_jobs_recover_unexecuted_full_refund_command(payment_case, monkeypatch):
    case = payment_case
    payment = await paid(case)
    refund = await issue(case, payment, amount=payment["invoice"]["amount_minor"])
    assert refund.status_code == 201
    with monkeypatch.context() as interrupted:
        interrupted.setattr(case.fake_provider, "confirm_refund", unavailable)
        assert (await confirm(case, refund.json()["id"])).status_code == 503
    await cold_jobs(case)
    view = await financial(case, payment)
    assert view["balance"]["reserved_minor"] == 0
    assert view["balance"]["refunded_minor"] == payment["invoice"]["amount_minor"]
    assert len(view["blocks"]) == 1
    assert (await subscription(case))["state"] == "suspended"
