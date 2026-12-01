"""Feed exhaustion preserves bounded raw evidence and recovers without replay."""
import httpx
import pytest
from uuid import UUID, uuid4
from sqlalchemy import func, insert, select, update

from messenger_platform_api import inbox_realtime as realtime, max_ingress_models as mi, models as m
from messenger_platform_api import max_raw_ingress as raw_ingress
from messenger_platform_api.db import tenant_session
from test_max_raw_ingress import BOT_B, encoded, fixture_app, headers, payload, seeded_route, stored
from test_postgres import allocate_fixture_account, db_case as _database_fixture

db_case = _database_fixture


@pytest.mark.parametrize("stale_generation", [False, True])
async def test_durable_pending_raw_recovery_rechecks_connector_and_never_replays(db_case, monkeypatch, stale_generation):
    case = db_case
    route = await seeded_route(case)
    app = fixture_app(case)
    first = encoded(payload(mid="synthetic-feed-first"))
    second = encoded(payload(mid="synthetic-feed-pending"))
    monkeypatch.setattr(realtime, "EVENTS_PER_ACCOUNT", 1)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://fixture.invalid") as client:
        assert (await client.post(route["path"], headers=headers(route), content=first)).status_code == 200
        blocked = await client.post(route["path"], headers=headers(route), content=second)
        assert blocked.status_code == 503 and blocked.json()["error"]["code"] == "max_ingress_backpressure"
        receipts = await stored(case, route, mi.raw_receipts)
        pending = next(row for row in receipts if row["state"] == "received")
        assert len(receipts) == 2 and pending["processed_at"] is None and pending["message_id"] is None
        assert raw_ingress.decrypt_receipt_raw(pending, case.settings.encryption_key) == second
        assert len(await stored(case, route, m.messages)) == 1
        assert len(await stored(case, route, m.events)) == 1
        assert len(await stored(case, route, realtime.rt.events)) == 1
        # Repeated unsuccessful processing leaves all saved raw evidence intact.
        assert (await client.post(route["path"], headers=headers(route), content=second)).status_code == 503
        assert next(row for row in await stored(case, route, mi.raw_receipts) if row["id"] == pending["id"]) == pending
        monkeypatch.setattr(realtime, "EVENTS_PER_ACCOUNT", 100)
        if stale_generation:
            async with tenant_session(case.engine, route["tenant_id"]) as session:
                await session.execute(update(m.accounts).where(m.accounts.c.id == route["account_id"])
                    .values(generation=m.accounts.c.generation + 1))
        assert await raw_ingress.project_one_pending(case.engine, case.settings, route["tenant_id"])
        assert not await raw_ingress.project_one_pending(case.engine, case.settings, route["tenant_id"])
        after = next(row for row in await stored(case, route, mi.raw_receipts) if row["id"] == pending["id"])
        assert after["raw_ciphertext"] == pending["raw_ciphertext"]
        assert after["raw_sha256"] == pending["raw_sha256"] and after["processed_at"] is not None
        if stale_generation:
            assert after["state"] == "quarantined" and after["error_code"] == "max_webhook_route_inactive"
        else:
            assert after["state"] == "processed" and after["error_code"] is None
            assert (await client.post(route["path"], headers=headers(route), content=second)).status_code == 200
        for table in (m.messages, m.events, realtime.rt.events):
            assert len(await stored(case, route, table)) == (1 if stale_generation else 2)
        async with tenant_session(case.engine, route["tenant_id"]) as session:
            assert await session.scalar(select(func.count()).select_from(m.usage)) == 0


async def test_exhausted_pending_raw_budget_rejects_new_evidence_without_ack(db_case, monkeypatch):
    case = db_case
    route = await seeded_route(case)
    monkeypatch.setattr(realtime, "EVENTS_PER_ACCOUNT", 1)
    monkeypatch.setattr(raw_ingress, "MAX_PENDING_PER_ACCOUNT", 1)
    app = fixture_app(case)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://fixture.invalid") as client:
        for index, expected in ((1, 200), (2, 503), (3, 503)):
            response = await client.post(route["path"], headers=headers(route), content=encoded(payload(mid="synthetic-" + str(index))))
            assert response.status_code == expected
        receipts = await stored(case, route, mi.raw_receipts)
        assert len(receipts) == 2 and sum(row["state"] == "received" for row in receipts) == 1
        assert len(await stored(case, route, m.messages)) == 1


async def test_full_pending_account_does_not_starve_healthy_pending_account(db_case, monkeypatch):
    case = db_case
    blocked = await seeded_route(case)
    tenant, healthy_id = UUID(case.a["tenant_id"]), uuid4()
    async with tenant_session(case.engine, tenant) as session:
        await session.execute(insert(m.accounts).values(id=healthy_id, tenant_id=tenant,
            name="Synthetic pending healthy", connector_type="simulator", status="connected"))
        await allocate_fixture_account(session, tenant, healthy_id)
    healthy = await seeded_route(case, {**case.a, "account_id": str(healthy_id)}, bot_id=BOT_B)
    monkeypatch.setattr(realtime, "EVENTS_PER_ACCOUNT", 1)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=fixture_app(case)), base_url="http://fixture.invalid") as client:
        for route in (blocked, healthy):
            for index, expected in ((1, 200), (2, 503)):
                response = await client.post(route["path"], headers=headers(route),
                    content=encoded(payload(route["bot_id"], mid="synthetic-fair-" + str(index))))
                assert response.status_code == expected
    monkeypatch.setattr(realtime, "EVENTS_PER_ACCOUNT", 2)
    async with tenant_session(case.engine, tenant) as session:
        await session.execute(select(m.accounts.c.id).where(m.accounts.c.id == blocked["account_id"])
            .with_for_update(key_share=True))
        prepared = await realtime.prepare_stream(session, tenant, blocked["account_id"], synthetic=True)
        await realtime.append_refresh(session, prepared, ("attention",))
    assert await raw_ingress.project_one_pending(case.engine, case.settings, tenant)
    assert not await raw_ingress.project_one_pending(case.engine, case.settings, tenant)
    async with tenant_session(case.engine, tenant) as session:
        assert await session.scalar(select(func.count()).select_from(mi.raw_receipts).where(
            mi.raw_receipts.c.account_id == blocked["account_id"], mi.raw_receipts.c.state == "received")) == 1
        assert not await session.scalar(select(func.count()).select_from(mi.raw_receipts).where(
            mi.raw_receipts.c.account_id == healthy_id, mi.raw_receipts.c.state == "received"))
        assert await session.scalar(select(func.count()).select_from(m.messages).where(m.messages.c.account_id == healthy_id)) == 2


async def test_received_raw_cannot_be_reauthenticated_by_rotated_route_secret(db_case, monkeypatch):
    case = db_case
    route = await seeded_route(case)
    pending_raw = encoded(payload(mid="synthetic-original-secret-pending"))
    monkeypatch.setattr(realtime, "EVENTS_PER_ACCOUNT", 1)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=fixture_app(case)),
            base_url="http://fixture.invalid") as client:
        accepted = await client.post(route["path"], headers=headers(route),
            content=encoded(payload(mid="synthetic-original-secret-processed")))
        assert accepted.status_code == 200
        blocked = await client.post(route["path"], headers=headers(route), content=pending_raw)
        assert blocked.status_code == 503 and blocked.json()["error"]["code"] == "max_ingress_backpressure"
        receipts = await stored(case, route, mi.raw_receipts)
        original = dict(next(row for row in receipts if row["state"] == "received"))
        assert len(receipts) == 2 and original["auth_secret_version"] == 1
        assert original["processed_at"] is None and original["message_id"] is None
        assert raw_ingress.decrypt_receipt_raw(original, case.settings.encryption_key) == pending_raw

        # This is the trusted synthetic controller boundary, under its account
        # mutex. The same route, connection, generation and event body remain;
        # only the currently valid authentication secret/version changes.
        fresh_secret = "Synthetic_rotated_receipt_secret_v2"
        route_id = UUID(route["route_id"])
        async with tenant_session(case.engine, route["tenant_id"]) as session:
            await session.execute(select(m.accounts.c.id).where(m.accounts.c.id == route["account_id"])
                .with_for_update(key_share=True))
            await session.execute(update(mi.routes).where(mi.routes.c.id == route_id)
                .values(secret_version=2, secret_verifier=raw_ingress.secret_verifier(route_id, fresh_secret)))
        current_route = dict(next(row for row in await stored(case, route, mi.routes) if row["id"] == route_id))
        assert current_route["secret_version"] == 2 and current_route["generation"] == original["generation"]
        assert current_route["connection_id"] == original["connection_id"]
        tables = (mi.raw_receipts, mi.incoming_events, m.messages, m.events, m.outbox, m.usage,
            m.deliveries, realtime.rt.streams, realtime.rt.events, realtime.rt.budgets)
        before = {}
        for table in tables:
            keys = tuple(column.name for column in table.primary_key.columns)
            before[table.name] = {tuple(row[key] for key in keys): dict(row) for row in await stored(case, route, table)}
        assert len(before[m.messages.name]) == len(before[m.events.name]) == 1 and not before[m.usage.name]

        # Remove feed pressure first: the rejection must come from original
        # receipt provenance, even though the new request authenticates today.
        monkeypatch.setattr(realtime, "EVENTS_PER_ACCOUNT", 100)
        fresh_route = {**route, "secret": fresh_secret}
        for _ in range(2):
            retry = await client.post(route["path"], headers=headers(fresh_route), content=pending_raw)
            assert retry.status_code == 409 and retry.json()["error"]["code"] == "max_received_evidence_scope_conflict"
        retained = dict(next(row for row in await stored(case, route, mi.raw_receipts) if row["id"] == original["id"]))
        assert retained == original
        assert retained["raw_ciphertext"] == original["raw_ciphertext"]
        assert raw_ingress.decrypt_receipt_raw(retained, case.settings.encryption_key) == pending_raw
        assert dict(next(row for row in await stored(case, route, mi.routes) if row["id"] == route_id)) == current_route
        for table in tables:
            keys = tuple(column.name for column in table.primary_key.columns)
            after = {tuple(row[key] for key in keys): dict(row) for row in await stored(case, route, table)}
            assert after == before[table.name]
