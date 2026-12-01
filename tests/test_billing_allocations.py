"""Finite demo allocation behavior with owned PostgreSQL concurrency barriers."""
import asyncio
from datetime import timedelta
from uuid import UUID, uuid4

import httpx
import pytest
from sqlalchemy import func, select, text, update
from sqlalchemy.ext.asyncio import AsyncSession

from messenger_platform_api import billing_models as bm, management, models as m
from messenger_platform_api.billing_entitlements import (SEAT_ROLES, active_allocation,
    init_subscription, require_subscription_policy)
from messenger_platform_api.db import tenant_session
from messenger_platform_api.main import create_app
from messenger_platform_api.security import utcnow
from messenger_platform_jobs.worker import Worker
from test_identity import identity_case as _identity_fixture, ORIGIN
from test_invitations import invitation_token
from test_postgres import db_case as _db_fixture
from test_send_authorization_races import drain, sender, sender_context, wait_for_owned_lock

identity_case = _identity_fixture
db_case = _db_fixture


@pytest.mark.parametrize("state,offset,grace_offset,cancel,expected", [
    ("trialing", -1, None, False, None), ("trialing", 0, None, False, "subscription_expired"),
    ("active", -1, None, False, None), ("active", 1, None, False, "subscription_expired"),
    ("past_due", -1, None, False, "billing_suspended"),
    ("past_due", 0, None, False, "subscription_expired"),
    ("past_due", 1, None, True, "subscription_expired"),
    ("suspended", -1, None, False, "billing_suspended"),
    ("canceled", 1, None, False, "subscription_expired"),
    ("grace_period", 1, 2, False, None),
    ("grace_period", 1, 1, False, "subscription_expired"),
    ("grace_period", -1, None, False, "subscription_expired"),
    ("grace_period", -1, 2, True, None),
    ("grace_period", 0, 2, True, "subscription_expired"),
    ("grace_period", 1, 2, True, "subscription_expired"),
    ("grace_period", -1, -1, True, "subscription_expired"),
])
def test_pure_effective_policy_uses_finite_utc_deadlines(state, offset, grace_offset, cancel, expected):
    end = utcnow()
    period = {"begins_at": end - timedelta(days=7), "ends_at": end}
    subscription = {"state": state, "cancel_at_period_end": cancel,
        "grace_ends_at": None if grace_offset is None else end + timedelta(seconds=grace_offset)}
    assert require_subscription_policy(subscription, period, end + timedelta(seconds=offset)) == expected


@pytest.mark.parametrize("values", [
    {"send_limit": True}, {"send_limit": 2**31}, {"account_slot_limit": 0},
    {"operator_seat_limit": 1001}, {"storage_bytes_limit": -1}, {"duration": timedelta(days=367)},
])
async def test_pure_initialization_refuses_unbounded_or_coerced_caps(values):
    with pytest.raises(ValueError):
        await init_subscription(None, uuid4(), **values)


async def owner_workspace(case):
    await case.login(case.client, await case.register(case.client))
    await case.mfa(case.client)
    return UUID(await case.workspace(case.client))


async def create_account(case, *, name="Synthetic allocation", key=None):
    headers = {"Idempotency-Key": key} if key else {}
    return await case.client.post("/v1/accounts", headers=headers,
        json={"name": name, "connector_type": "simulator"})


async def count_active(engine, tenant, table):
    async with tenant_session(engine, tenant) as session:
        now = await session.scalar(select(func.clock_timestamp()))
        return await session.scalar(select(func.count()).select_from(table).where(active_allocation(table, now)))


async def test_new_workspace_has_finite_trial_period_quota_and_owner_seat(identity_case):
    case = identity_case
    tenant = await owner_workspace(case)
    async with tenant_session(case.base.engine, tenant) as session:
        sub = (await session.execute(select(bm.subscriptions))).mappings().one()
        period = (await session.execute(select(bm.periods))).mappings().one()
        quota = (await session.execute(select(m.quotas))).mappings().one()
        seat = (await session.execute(select(bm.seat_allocations))).mappings().one()
        owner = (await session.execute(select(m.memberships))).mappings().one()
        assert (sub["state"], sub["billing_mode"], sub["plan_version_id"]) == ("trialing", "fake", bm.BASIC_PLAN_ID)
        assert (sub["account_slot_limit"], sub["operator_seat_limit"], sub["storage_bytes_limit"]) == (2, 3, 10 * 1024 * 1024)
        assert period["ends_at"] - period["begins_at"] == timedelta(days=7)
        assert sub["current_period_id"] == quota["current_billing_period_id"] == period["id"]
        assert period["send_limit"] == quota["send_limit"] == 10000
        assert (period["reserved"], period["committed"]) == (0, 0)
        assert seat["membership_id"] == owner["id"] and seat["state"] == "allocated"
        assert sub["synthetic"] and period["synthetic"] and seat["synthetic"]


async def test_concurrent_creates_cannot_overbook_slots_or_leak_failed_account(identity_case):
    case = identity_case
    tenant = await owner_workspace(case)
    responses = await asyncio.gather(*(create_account(case, name=f"Synthetic concurrent {number}") for number in range(3)))
    assert sorted(response.status_code for response in responses) == [201, 201, 409]
    failed = next(response for response in responses if response.status_code == 409)
    assert failed.json()["error"]["code"] == "account_slot_limit"
    async with tenant_session(case.base.engine, tenant) as session:
        assert await session.scalar(select(func.count()).select_from(m.accounts)) == 2
        rows = (await session.execute(select(bm.account_allocations))).mappings().all()
        assert len(rows) == 2 and all(row["state"] == "reserved" for row in rows)
        assert all(row["reservation_expires_at"] - row["reserved_at"] == timedelta(minutes=15) for row in rows)
        assert await session.scalar(select(func.count()).select_from(bm.changes).where(bm.changes.c.action == "account.created")) == 2
        assert await session.scalar(select(func.count()).select_from(m.audit).where(m.audit.c.action == "account.created")) == 2


async def test_create_replay_is_actor_bound_and_survives_suspension_without_new_slot(identity_case):
    case = identity_case
    tenant = await owner_workspace(case)
    first = await case.account(case.client)
    key = await case.client.post("/v1/api-keys", json={"label": "Synthetic account creator", "account_ids": [first],
        "actions": ["accounts:create"]})
    assert key.status_code == 201
    created = await create_account(case, key="synthetic-create-replay")
    assert created.status_code == 201
    async with tenant_session(case.base.engine, tenant) as session:
        await session.execute(update(bm.subscriptions).values(state="suspended"))
    replay = await create_account(case, key="synthetic-create-replay")
    assert replay.status_code == 201 and replay.json() == created.json()
    changed = await create_account(case, key="synthetic-create-replay", name="Different payload")
    assert changed.status_code == 409 and changed.json()["error"]["code"] == "idempotency_conflict"
    foreign_actor = await case.client.post("/v1/accounts", headers={"Idempotency-Key": "synthetic-create-replay",
        "Authorization": "Bearer " + key.json()["secret"]},
        json={"name": "Synthetic allocation", "connector_type": "simulator"})
    assert foreign_actor.status_code == 409 and foreign_actor.json()["error"]["code"] == "idempotency_conflict"
    fresh = await create_account(case)
    assert fresh.status_code == 409 and fresh.json()["error"]["code"] == "billing_suspended"
    assert await count_active(case.base.engine, tenant, bm.account_allocations) == 2


async def test_concurrent_same_create_key_returns_one_account_and_reservation(identity_case):
    case = identity_case
    tenant = await owner_workspace(case)
    replies = await asyncio.gather(*(create_account(case, key="synthetic-same-create-key") for _ in range(3)))
    assert all(reply.status_code == 201 for reply in replies)
    assert len({reply.json()["id"] for reply in replies}) == 1
    async with tenant_session(case.base.engine, tenant) as session:
        assert await session.scalar(select(func.count()).select_from(m.accounts)) == 1
        assert await session.scalar(select(func.count()).select_from(bm.account_allocations)) == 1
        assert await session.scalar(select(func.count()).select_from(bm.changes)) == 1


async def test_reconnect_stop_and_deallocate_preserve_one_allocation_and_transcript(identity_case):
    case = identity_case
    tenant = await owner_workspace(case)
    first, second = await case.account(case.client), await case.account(case.client)
    sent = await case.client.post("/v1/messages", headers={"Idempotency-Key": "synthetic-preserved-transcript"},
        json=case.body(first))
    assert sent.status_code == 202
    for operation in ("start", "restart", "stop"):
        assert (await case.client.post(f"/v1/accounts/{first}/{operation}")).status_code == 200
        assert await count_active(case.base.engine, tenant, bm.account_allocations) == 2
    denied = await create_account(case)
    assert denied.status_code == 409
    async with tenant_session(case.base.engine, tenant) as session:
        before = (await session.execute(select(m.accounts).where(m.accounts.c.id == UUID(first)))).mappings().one()
        allocation_id = await session.scalar(select(bm.account_allocations.c.id).where(bm.account_allocations.c.account_id == UUID(first)))
    deallocated = await case.client.post(f"/v1/accounts/{first}/deallocate")
    assert deallocated.status_code == 200 and deallocated.json()["generation"] == before["generation"] + 1
    assert await count_active(case.base.engine, tenant, bm.account_allocations) == 1
    assert (await case.client.get("/v1/messages/" + sent.json()["message_id"])).status_code == 200
    assert (await case.client.post(f"/v1/accounts/{first}/start")).status_code == 200
    async with tenant_session(case.base.engine, tenant) as session:
        row = (await session.execute(select(bm.account_allocations).where(bm.account_allocations.c.account_id == UUID(first)))).mappings().one()
        assert row["id"] == allocation_id and row["state"] == "allocated"
        assert await session.scalar(select(func.count()).select_from(bm.account_allocations)) == 2
    assert (await case.client.post(f"/v1/accounts/{second}/stop")).status_code == 200


async def test_expired_reservation_late_start_reacquires_only_if_capacity_available(identity_case):
    case = identity_case
    tenant = await owner_workspace(case)
    old = await create_account(case)
    assert old.status_code == 201
    account = UUID(old.json()["id"])
    async with tenant_session(case.base.engine, tenant) as session:
        now = await session.scalar(select(func.clock_timestamp()))
        await session.execute(update(bm.account_allocations).where(bm.account_allocations.c.account_id == account)
            .values(reserved_at=now - timedelta(minutes=16), reservation_expires_at=now - timedelta(minutes=1)))
        identifier = await session.scalar(select(bm.account_allocations.c.id))
    first, _ = await case.account(case.client), await case.account(case.client)
    denied = await case.client.post(f"/v1/accounts/{account}/start")
    assert denied.status_code == 409 and denied.json()["error"]["code"] == "account_slot_limit"
    async with tenant_session(case.base.engine, tenant) as session:
        assert await session.scalar(select(m.accounts.c.status).where(m.accounts.c.id == account)) == "created"
        assert await session.scalar(select(bm.account_allocations.c.state).where(bm.account_allocations.c.id == identifier)) == "released"
    assert (await case.client.post(f"/v1/accounts/{first}/deallocate")).status_code == 200
    assert (await case.client.post(f"/v1/accounts/{account}/start")).status_code == 200
    async with tenant_session(case.base.engine, tenant) as session:
        assert await session.scalar(select(bm.account_allocations.c.state).where(bm.account_allocations.c.id == identifier)) == "allocated"
    assert await count_active(case.base.engine, tenant, bm.account_allocations) == 2


async def test_account_audit_failure_rolls_back_slot_account_and_idempotency(identity_case, monkeypatch):
    case = identity_case
    tenant = await owner_workspace(case)
    original = management.record

    async def fail(auth, action, object_id):
        if action == "account.created":
            raise RuntimeError("Synthetic transaction fault")
        await original(auth, action, object_id)

    monkeypatch.setattr(management, "record", fail)
    with pytest.raises(RuntimeError, match="Synthetic transaction fault"):
        await create_account(case, key="synthetic-rolled-back-account")
    async with tenant_session(case.base.engine, tenant) as session:
        for table in (m.accounts, bm.account_allocations, bm.changes):
            assert await session.scalar(select(func.count()).select_from(table)) == 0
    monkeypatch.setattr(management, "record", original)
    assert (await create_account(case, key="synthetic-rolled-back-account")).status_code == 201


async def invite(case, email, role="operator", account=None):
    return await case.client.post("/v1/invitations", json={"email": email, "role": role,
        "account_ids": [account] if account else []})


async def test_concurrent_invitation_reservations_enforce_seats_and_release_supersede_revoke(identity_case):
    case = identity_case
    tenant = await owner_workspace(case)
    responses = await asyncio.gather(*(invite(case, f"synthetic-seat-{uuid4().hex}@example.com") for _ in range(3)))
    assert sorted(response.status_code for response in responses) == [201, 201, 409]
    failed = next(response for response in responses if response.status_code == 409)
    assert failed.json()["error"]["code"] == "operator_seat_limit"
    accepted_ids = [response.json()["id"] for response in responses if response.status_code == 201]
    assert await count_active(case.base.engine, tenant, bm.seat_allocations) == 3
    assert (await case.client.delete("/v1/invitations/" + accepted_ids[0])).status_code == 204
    email = f"synthetic-supersede-{uuid4().hex}@example.com"
    first = await invite(case, email)
    second = await invite(case, email)
    assert first.status_code == second.status_code == 201
    assert await count_active(case.base.engine, tenant, bm.seat_allocations) == 3
    async with tenant_session(case.base.engine, tenant) as session:
        old = (await session.execute(select(bm.seat_allocations).where(
            bm.seat_allocations.c.invitation_id == UUID(first.json()["id"])))).mappings().one()
        assert old["state"] == "released"
        assert await session.scalar(select(m.invitations.c.revoked_at).where(m.invitations.c.id == UUID(first.json()["id"])))


async def test_invitation_accept_transfers_one_seat_role_change_and_revoke_are_atomic(identity_case):
    case = identity_case
    tenant = await owner_workspace(case)
    account = await case.account(case.client)
    app = create_app(case.settings, case.base.engine, case.engine)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url=ORIGIN,
            headers={"Origin": ORIGIN}) as recipient:
        email = await case.register(recipient)
        await case.login(recipient, email)
        invitation = await invite(case, email, account=account)
        assert invitation.status_code == 201
        identifier = UUID(invitation.json()["id"])
        async with tenant_session(case.base.engine, tenant) as session:
            original_id = await session.scalar(select(bm.seat_allocations.c.id).where(bm.seat_allocations.c.invitation_id == identifier))
        token = invitation_token(case, email)
        accepted = await recipient.post("/v1/invitations/accept", json={"token": token})
        assert accepted.status_code == 200
        assert await count_active(case.base.engine, tenant, bm.seat_allocations) == 2
        members = (await case.client.get("/v1/memberships")).json()["items"]
        member = next(row for row in members if row["role"] == "operator")
        async with tenant_session(case.base.engine, tenant) as session:
            transferred = (await session.execute(select(bm.seat_allocations).where(bm.seat_allocations.c.id == original_id))).mappings().one()
            assert transferred["membership_id"] == UUID(member["id"]) and transferred["invitation_id"] is None
            assert transferred["state"] == "allocated" and transferred["reservation_expires_at"] is None
        path = "/v1/memberships/" + member["id"]
        assert (await case.client.patch(path, json={"role": "developer", "account_ids": [account]})).status_code == 200
        assert await count_active(case.base.engine, tenant, bm.seat_allocations) == 1
        assert (await case.client.patch(path, json={"role": "supervisor", "account_ids": [account]})).status_code == 200
        assert await count_active(case.base.engine, tenant, bm.seat_allocations) == 2
        assert (await case.client.patch(path, json={"role": "supervisor", "account_ids": [account], "revoked": True})).status_code == 200
        assert await count_active(case.base.engine, tenant, bm.seat_allocations) == 1
        assert set(SEAT_ROLES) == {"owner", "admin", "supervisor", "operator"}


async def test_expired_invitation_seat_released_from_capacity(identity_case):
    case = identity_case
    tenant = await owner_workspace(case)
    email = f"synthetic-expired-seat-{uuid4().hex}@example.com"
    invitation = await invite(case, email)
    assert invitation.status_code == 201
    identifier = UUID(invitation.json()["id"])
    async with tenant_session(case.base.engine, tenant) as session:
        now = await session.scalar(select(func.clock_timestamp()))
        await session.execute(update(m.invitations).where(m.invitations.c.id == identifier).values(expires_at=now - timedelta(seconds=1)))
        await session.execute(update(bm.seat_allocations).where(bm.seat_allocations.c.invitation_id == identifier)
            .values(reserved_at=now - timedelta(hours=1), reservation_expires_at=now - timedelta(seconds=1)))
    replacement = await invite(case, f"synthetic-replacement-seat-{uuid4().hex}@example.com")
    assert replacement.status_code == 201
    async with tenant_session(case.base.engine, tenant) as session:
        assert await session.scalar(select(bm.seat_allocations.c.state).where(bm.seat_allocations.c.invitation_id == identifier)) == "released"
    assert await count_active(case.base.engine, tenant, bm.seat_allocations) == 2


async def test_concurrent_non_counted_role_promotions_cannot_overbook_seats(identity_case):
    case = identity_case
    tenant = await owner_workspace(case)
    account = await case.account(case.client)
    app = create_app(case.settings, case.base.engine, case.engine)
    for _ in range(2):
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url=ORIGIN,
                headers={"Origin": ORIGIN}) as recipient:
            email = await case.register(recipient)
            await case.login(recipient, email)
            invitation = await invite(case, email, role="developer", account=account)
            assert invitation.status_code == 201
            assert (await recipient.post("/v1/invitations/accept", json={"token": invitation_token(case, email)})).status_code == 200
    members = (await case.client.get("/v1/memberships")).json()["items"]
    developers = [member for member in members if member["role"] == "developer"]
    assert len(developers) == 2
    async with tenant_session(case.base.engine, tenant) as session:
        await session.execute(update(bm.subscriptions).values(operator_seat_limit=2))
    responses = await asyncio.gather(*(case.client.patch("/v1/memberships/" + member["id"],
        json={"role": "operator", "account_ids": [account]}) for member in developers))
    assert sorted(response.status_code for response in responses) == [200, 409]
    assert next(response for response in responses if response.status_code == 409).json()["error"]["code"] == "operator_seat_limit"
    assert await count_active(case.base.engine, tenant, bm.seat_allocations) == 2
    async with tenant_session(case.base.engine, tenant) as session:
        rows = (await session.execute(select(m.memberships.c.role).where(m.memberships.c.role != "owner"))).scalars().all()
        assert sorted(rows) == ["developer", "operator"]


def observe_guard(monkeypatch):
    waiting, backend = asyncio.Event(), {}
    original = AsyncSession.execute

    async def observed(session, statement, *args, **kwargs):
        lock = getattr(statement, "_for_update_arg", None)
        if sender_context.get() and str(statement).startswith("SELECT billing_subscriptions.") and lock is not None and not waiting.is_set():
            backend["pid"] = (await original(session, text("SELECT pg_backend_pid()"))).scalar_one()
            waiting.set()
        return await original(session, statement, *args, **kwargs)

    monkeypatch.setattr(AsyncSession, "execute", observed)
    return waiting, backend


@pytest.mark.parametrize("operation", ["create", "start", "invite"])
async def test_logout_during_actual_subscription_wait_cannot_mutate_allocations(identity_case, monkeypatch, operation):
    case = identity_case
    tenant = await owner_workspace(case)
    created = await create_account(case)
    account = UUID(created.json()["id"])
    waiting, backend = observe_guard(monkeypatch)
    pending = None
    try:
        async with tenant_session(case.base.engine, tenant) as blocker:
            blocker_pid = await blocker.scalar(text("SELECT pg_backend_pid()"))
            await blocker.execute(select(bm.subscriptions).with_for_update())
            request = create_account(case) if operation == "create" else case.client.post(f"/v1/accounts/{account}/start") if operation == "start" else invite(case, f"synthetic-wait-seat-{uuid4().hex}@example.com")
            pending = asyncio.create_task(sender(request))
            await wait_for_owned_lock(case.base.admin, waiting, backend, blocker_pid)
            assert (await case.client.post("/v1/auth/logout")).status_code == 204
        result = await asyncio.wait_for(pending, 5)
        assert result.status_code == 401 and result.json()["error"]["code"] == "session_invalid"
        async with tenant_session(case.base.engine, tenant) as session:
            assert await session.scalar(select(func.count()).select_from(m.accounts)) == 1
            assert await session.scalar(select(m.accounts.c.status).where(m.accounts.c.id == account)) == "created"
            assert await session.scalar(select(func.count()).select_from(m.invitations)) == 0
            assert await session.scalar(select(func.count()).select_from(bm.seat_allocations)) == 1
    finally:
        if pending:
            await drain(pending)


async def test_key_expiry_during_actual_subscription_wait_cannot_create_account(identity_case, monkeypatch):
    case = identity_case
    tenant = await owner_workspace(case)
    first = await case.account(case.client)
    created_key = await case.client.post("/v1/api-keys", json={"label": "Synthetic expiring creator",
        "account_ids": [first], "actions": ["accounts:create"]})
    assert created_key.status_code == 201
    identifier = UUID(created_key.json()["id"])
    async with tenant_session(case.base.engine, tenant) as session:
        deadline = await session.scalar(select(func.clock_timestamp())) + timedelta(seconds=2)
        await session.execute(update(m.api_keys).where(m.api_keys.c.id == identifier).values(expires_at=deadline))
    waiting, backend = observe_guard(monkeypatch)
    pending = None
    try:
        async with tenant_session(case.base.engine, tenant) as blocker:
            blocker_pid = await blocker.scalar(text("SELECT pg_backend_pid()"))
            await blocker.execute(select(bm.subscriptions).with_for_update())
            request = case.client.post("/v1/accounts", headers={"Authorization": "Bearer " + created_key.json()["secret"]},
                json={"name": "Synthetic expired key request", "connector_type": "simulator"})
            pending = asyncio.create_task(sender(request))
            await wait_for_owned_lock(case.base.admin, waiting, backend, blocker_pid)

            async def elapsed():
                async with case.base.admin.connect() as connection:
                    while await connection.scalar(select(func.clock_timestamp())) <= deadline:
                        await asyncio.sleep(0.01)

            await asyncio.wait_for(elapsed(), 5)
        result = await asyncio.wait_for(pending, 5)
        assert result.status_code == 401 and result.json()["error"]["code"] == "invalid_api_key"
        async with tenant_session(case.base.engine, tenant) as session:
            assert await session.scalar(select(func.count()).select_from(m.accounts)) == 1
            assert await session.scalar(select(func.count()).select_from(bm.account_allocations)) == 1
    finally:
        if pending:
            await drain(pending)


async def test_accept_logout_during_subscription_wait_rolls_back_member_and_seat_transfer(identity_case, monkeypatch):
    case = identity_case
    tenant = await owner_workspace(case)
    account = await case.account(case.client)
    app = create_app(case.settings, case.base.engine, case.engine)
    waiting, backend = observe_guard(monkeypatch)
    pending = None
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url=ORIGIN,
            headers={"Origin": ORIGIN}) as recipient:
        email = await case.register(recipient)
        await case.login(recipient, email)
        invitation = await invite(case, email, account=account)
        assert invitation.status_code == 201
        identifier = UUID(invitation.json()["id"])
        try:
            async with tenant_session(case.base.engine, tenant) as blocker:
                blocker_pid = await blocker.scalar(text("SELECT pg_backend_pid()"))
                await blocker.execute(select(bm.subscriptions).with_for_update())
                pending = asyncio.create_task(sender(recipient.post("/v1/invitations/accept", json={"token": invitation_token(case, email)})))
                await wait_for_owned_lock(case.base.admin, waiting, backend, blocker_pid)
                assert (await recipient.post("/v1/auth/logout")).status_code == 204
            response = await asyncio.wait_for(pending, 5)
            assert response.status_code == 401 and response.json()["error"]["code"] == "session_invalid"
            async with tenant_session(case.base.engine, tenant) as session:
                assert await session.scalar(select(func.count()).select_from(m.memberships)) == 1
                assert await session.scalar(select(m.invitations.c.used_at).where(m.invitations.c.id == identifier)) is None
                row = (await session.execute(select(bm.seat_allocations).where(bm.seat_allocations.c.invitation_id == identifier))).mappings().one()
                assert row["state"] == "reserved" and row["membership_id"] is None
        finally:
            if pending:
                await drain(pending)


async def test_membership_scope_changed_during_account_wait_is_rechecked(identity_case, monkeypatch):
    case = identity_case
    tenant = await owner_workspace(case)
    created = await create_account(case)
    account = UUID(created.json()["id"])
    waiting, backend = asyncio.Event(), {}
    original = AsyncSession.execute

    async def observed(session, statement, *args, **kwargs):
        if sender_context.get() and str(statement).startswith("SELECT messenger_accounts.") and getattr(statement, "_for_update_arg", None) is not None and not waiting.is_set():
            backend["pid"] = (await original(session, text("SELECT pg_backend_pid()"))).scalar_one()
            waiting.set()
        return await original(session, statement, *args, **kwargs)

    monkeypatch.setattr(AsyncSession, "execute", observed)
    pending = None
    try:
        async with tenant_session(case.base.engine, tenant) as blocker:
            blocker_pid = await blocker.scalar(text("SELECT pg_backend_pid()"))
            await blocker.execute(select(m.accounts).where(m.accounts.c.id == account).with_for_update())
            pending = asyncio.create_task(sender(case.client.post(f"/v1/accounts/{account}/start")))
            await wait_for_owned_lock(case.base.admin, waiting, backend, blocker_pid)
            await blocker.execute(update(m.memberships).values(role="admin", all_accounts=False, account_ids=[]))
        result = await asyncio.wait_for(pending, 5)
        assert result.status_code == 404 and result.json()["error"]["code"] == "not_found"
        async with tenant_session(case.base.engine, tenant) as session:
            assert await session.scalar(select(m.accounts.c.status).where(m.accounts.c.id == account)) == "created"
            assert await session.scalar(select(bm.account_allocations.c.state)) == "reserved"
    finally:
        if pending:
            await drain(pending)


async def test_trial_expiration_disallows_new_admission_but_preserves_read_and_release(identity_case):
    case = identity_case
    tenant = await owner_workspace(case)
    account = await case.account(case.client)
    sent = await case.client.post("/v1/messages", headers={"Idempotency-Key": "synthetic-history-before-expiry"}, json=case.body(account))
    assert sent.status_code == 202
    async with tenant_session(case.base.engine, tenant) as session:
        now = await session.scalar(select(func.clock_timestamp()))
        await session.execute(update(bm.periods).values(begins_at=now - timedelta(days=8), ends_at=now - timedelta(days=1)))
    for request in (create_account(case), case.client.post(f"/v1/accounts/{account}/restart"), invite(case, f"synthetic-after-expiry-{uuid4().hex}@example.com")):
        result = await request
        assert result.status_code == 409 and result.json()["error"]["code"] == "subscription_expired"
    assert (await case.client.get("/v1/messages/" + sent.json()["message_id"])).status_code == 200
    assert (await case.client.post(f"/v1/accounts/{account}/deallocate")).status_code == 200
    async with tenant_session(case.base.engine, tenant) as session:
        assert await session.scalar(select(bm.subscriptions.c.state)) == "suspended"
        assert await session.scalar(select(func.count()).select_from(bm.changes).where(bm.changes.c.action == "subscription.expired")) == 1
        assert await session.scalar(select(func.count()).select_from(m.audit).where(m.audit.c.action == "subscription.expired")) == 1


@pytest.mark.parametrize("state,cancel,expected", [
    ("past_due", False, "suspended"),
    ("past_due", True, "canceled"),
    ("grace_period", True, "canceled"),
    ("grace_period", False, "grace_period"),
])
async def test_jobs_materialize_past_due_and_scheduled_grace_expiry_once(identity_case, state, cancel, expected):
    case = identity_case
    tenant = await owner_workspace(case)
    async with tenant_session(case.base.engine, tenant) as session:
        now = await session.scalar(select(func.clock_timestamp()))
        await session.execute(update(bm.subscriptions).values(
            state=state, grace_ends_at=now + timedelta(days=2)))
    if cancel:
        cancellation = await case.client.post("/v1/billing/subscription/cancel",
            headers={"Idempotency-Key": "synthetic-deadline-cancellation"}, json={"expected_version": 1})
        assert cancellation.status_code == 200
        assert cancellation.json()["cancel_at_period_end"] is True
        assert cancellation.json()["control_version"] == 2
    prior_version = 1 + int(cancel)
    async with tenant_session(case.base.engine, tenant) as session:
        now = await session.scalar(select(func.clock_timestamp()))
        await session.execute(update(bm.periods).values(
            begins_at=now - timedelta(days=8), ends_at=now - timedelta(days=1)))
    # Reads expose effective policy before jobs but do not write a transition.
    before = await case.client.get("/v1/billing/subscription")
    assert before.status_code == 200
    assert before.json()["state"] == expected and before.json()["control_version"] == prior_version
    async with tenant_session(case.base.engine, tenant) as session:
        assert await session.scalar(select(bm.subscriptions.c.state)) == state
        assert await session.scalar(select(func.count()).select_from(bm.changes)
            .where(bm.changes.c.action == "subscription.expired")) == 0
    worker = Worker(case.base.engine, case.base.settings)
    expired = expected != "grace_period"
    assert await worker.maintain_billing(tenant, force=True) is expired
    assert not await worker.maintain_billing(tenant, force=True)
    async with tenant_session(case.base.engine, tenant) as session:
        subscription = (await session.execute(select(bm.subscriptions))).mappings().one()
        assert subscription["state"] == expected
        assert subscription["control_version"] == prior_version + int(expired)
        changes = (await session.execute(select(bm.changes)
            .where(bm.changes.c.action == "subscription.expired"))).mappings().all()
        assert len(changes) == int(expired)
        if expired:
            assert changes[0]["control_version"] == prior_version + 1
            assert changes[0]["response_snapshot"]["state"] == expected
        assert await session.scalar(select(func.count()).select_from(m.audit)
            .where(m.audit.c.action == "subscription.expired")) == int(expired)
        assert await session.scalar(select(func.count()).select_from(bm.changes)
            .where(bm.changes.c.action == "subscription.cancel_at_period_end")) == int(cancel)
    admission = await create_account(case)
    assert admission.status_code == (409 if expired else 201)
    if expired:
        assert admission.json()["error"]["code"] == "subscription_expired"


def test_pure_billing_permissions_are_cookie_scoped_without_key_scope_expansion():
    from messenger_platform_api.permissions import KEY_ACTIONS, ROLE_ACTIONS
    assert "billing:read" in ROLE_ACTIONS["owner"] & ROLE_ACTIONS["admin"] & ROLE_ACTIONS["billing_viewer"]
    assert "billing:write" in ROLE_ACTIONS["owner"]
    assert all("billing:write" not in ROLE_ACTIONS[role] for role in ("admin", "billing_viewer", "developer", "operator", "supervisor"))
    assert "billing:read" not in KEY_ACTIONS and "billing:write" not in KEY_ACTIONS
