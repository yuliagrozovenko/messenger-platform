"""Real PostgreSQL tests. Deliberately no SQLite/in-memory fallback."""
import os
from dataclasses import dataclass, field
from uuid import UUID, uuid4

import httpx
import pytest
from cryptography.fernet import Fernet
from sqlalchemy import insert, select, text
from sqlalchemy.exc import DBAPIError

from messenger_platform_api.bootstrap import create_demo
from messenger_platform_api.config import Settings
from messenger_platform_api.db import make_engine, tenant_session
from messenger_platform_api.main import create_app, assert_runtime_role
from messenger_platform_api import models as m


async def allocate_fixture_account(session, tenant_id, account_id):
    """Explicit connected fixture; production accounts use the lifecycle guard."""
    from messenger_platform_api.billing_entitlements import activate_account_slot, lock_subscription
    subscription, _, now = await lock_subscription(session, tenant_id)
    await activate_account_slot(session, subscription, account_id, now)


async def purge_fixture_tenants(connection, tenant_ids):
    """Admin teardown of exact synthetic IDs, with trigger restoration on rollback.

The production journal remains immutable. DISABLE/DELETE/ENABLE are in the
caller's one transaction, and the table lock prevents another journal writer
from observing the temporary teardown privilege.
"""
    from messenger_platform_api import billing_models as bm, billing_payment_models as pm, billing_refund_models as rm
    from messenger_platform_api import inbox_collaboration_models as ic
    from messenger_platform_api import inbox_realtime_models as rt
    from messenger_platform_api import inbox_storage_models as storage
    if not tenant_ids:
        return
    if any(not isinstance(tenant, UUID) for tenant in tenant_ids):
        raise ValueError("Fixture teardown requires exact UUID tenant IDs")
    await connection.execute(bm.subscriptions.update().where(bm.subscriptions.c.tenant_id.in_(tenant_ids))
        .values(current_intent_id=None))
    await connection.execute(text("SET CONSTRAINTS ALL IMMEDIATE"))
    # Keep both subscription cycles deferred while their exact tenant tree is
    # removed, then validate the final empty tree before restoring guards.
    await connection.execute(text("SET CONSTRAINTS ALL DEFERRED"))
    present = set((await connection.execute(text("SELECT tablename FROM pg_tables WHERE schemaname='public'"))).scalars())
    triggers = [(table, trigger) for table, trigger in {bm.changes: "billing_change_immutable",
        **pm.IMMUTABLE_TENANT_TABLES, **rm.IMMUTABLE_TENANT_TABLES}.items() if table.name in present]
    triggers += [(table, trigger) for table, guards in ic.GUARDED_TENANT_TABLES.items()
        if table.name in present for trigger in guards]
    triggers += [(table, trigger) for table, guards in rt.GUARDED_TENANT_TABLES.items()
        if table.name in present for trigger in guards]
    triggers += [(table, trigger) for table, guards in storage.GUARDED_TENANT_TABLES.items()
        if table.name in present for trigger in guards]
    installed = set((await connection.execute(text("""SELECT c.relname,t.tgname FROM pg_trigger t
        JOIN pg_class c ON c.oid=t.tgrelid WHERE c.relnamespace='public'::regnamespace AND NOT t.tgisinternal"""))).all())
    triggers = list(dict.fromkeys((table, trigger) for table, trigger in triggers if (table.name, trigger) in installed))
    for table, trigger in triggers:
        await connection.execute(text(f'ALTER TABLE "{table.name}" DISABLE TRIGGER "{trigger}"'))
    for table in reversed(m.metadata.sorted_tables):
        if table.name not in present:
            continue  # Historical migration rehearsals retain their own schema revision.
        if table is m.workspaces:
            field = table.c.id
        elif "tenant_id" in table.c:
            field = table.c.tenant_id
        else:
            continue  # Global users/catalog/provider truth are never a tenant-tree delete.
        await connection.execute(table.delete().where(field.in_(tenant_ids)))
    # Flush deferred foreign-key events before ALTER restores immutable triggers.
    await connection.execute(text("SET CONSTRAINTS ALL IMMEDIATE"))
    for table, trigger in triggers:
        await connection.execute(text(f'ALTER TABLE "{table.name}" ENABLE TRIGGER "{trigger}"'))


@dataclass
class DatabaseCase:
    admin: object
    engine: object
    settings: Settings
    a: dict = field(repr=False)
    b: dict = field(repr=False)
    client: httpx.AsyncClient = field(repr=False)

    def headers(self, demo=None, idem="example"):
        return {"Authorization": "Bearer " + (demo or self.a)["api_key"], "Idempotency-Key": idem}

    def body(self, demo=None, **overrides):
        return {"account_id": (demo or self.a)["account_id"], "destination": {"chat_id": "same-provider-chat-id"},
                "content": {"type": "text", "text": "Synthetic integration test"}, **overrides}


@pytest.fixture
async def db_case():
    admin_url, runtime_url = os.getenv("TEST_DATABASE_ADMIN_URL"), os.getenv("TEST_DATABASE_URL")
    if not admin_url or not runtime_url:
        pytest.skip("Real PostgreSQL required: set TEST_DATABASE_ADMIN_URL and TEST_DATABASE_URL; run migrations first")
    if not admin_url.startswith("postgresql+asyncpg://") or not runtime_url.startswith("postgresql+asyncpg://"):
        pytest.fail("Integration tests refuse non-PostgreSQL substitutes")
    admin, engine = make_engine(admin_url), make_engine(runtime_url)
    async with engine.connect() as connection:
        await assert_runtime_role(connection)
    settings = Settings(database_url=runtime_url, environment="test", allow_loopback_webhooks=True,
                        encryption_key=Fernet.generate_key().decode())
    a = await create_demo(admin, name="Synthetic tenant A")
    b = await create_demo(admin, name="Synthetic tenant B")
    app = create_app(settings, engine)
    try:
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test.local") as client:
            yield DatabaseCase(admin, engine, settings, a, b, client)
    finally:
        # Only remove the two fixture-created tenant trees, never a global truncate.
        async with admin.begin() as connection:
            ids = [UUID(a["tenant_id"]), UUID(b["tenant_id"])]
            await purge_fixture_tenants(connection, ids)
            await connection.execute(m.users.delete().where(m.users.c.id.in_([UUID(a["user_id"]), UUID(b["user_id"])])))
        await admin.dispose()
        await engine.dispose()


async def test_runtime_role_rls_and_pool_context(db_case):
    case = db_case
    async with case.engine.connect() as connection:
        await assert_runtime_role(connection)
        assert (await connection.execute(select(m.accounts.c.id))).all() == []
        policies = await connection.scalar(text("SELECT count(*) FROM pg_class WHERE relname='messenger_accounts' AND relrowsecurity AND relforcerowsecurity"))
        assert policies == 1
    for demo in (case.a, case.b, case.a, case.b):
        async with tenant_session(case.engine, UUID(demo["tenant_id"])) as session:
            rows = (await session.execute(select(m.accounts.c.id))).scalars().all()
            assert rows == [UUID(demo["account_id"])]
    async with case.engine.connect() as connection:
        assert (await connection.execute(select(m.accounts.c.id))).all() == []


async def test_composite_fk_rejects_other_tenant_account(db_case):
    case = db_case
    response = await case.client.post("/v1/messages", headers=case.headers(), json=case.body())
    assert response.status_code == 202
    # Valid current tenant but foreign account: RLS alone cannot catch this.
    # The composite reference must independently refuse it.
    with pytest.raises(DBAPIError):
        async with tenant_session(case.engine, UUID(case.a["tenant_id"])) as session:
            period_id = await session.scalar(select(m.quotas.c.current_billing_period_id))
            await session.execute(insert(m.usage).values(id=uuid4(), tenant_id=UUID(case.a["tenant_id"]),
                account_id=UUID(case.b["account_id"]), message_id=UUID(response.json()["message_id"]),
                state="reserved", billing_period_id=period_id))
    with pytest.raises(DBAPIError):
        async with tenant_session(case.engine, UUID(case.a["tenant_id"])) as session:
            await session.execute(insert(m.accounts).values(id=uuid4(), tenant_id=UUID(case.b["tenant_id"]),
                name="invalid", connector_type="simulator", status="connected"))


async def test_runtime_cannot_read_users_or_mutate_audit_history(db_case):
    with pytest.raises(DBAPIError):
        async with tenant_session(db_case.engine, UUID(db_case.a["tenant_id"])) as session:
            await session.execute(select(m.users))
    with pytest.raises(DBAPIError):
        async with tenant_session(db_case.engine, UUID(db_case.a["tenant_id"])) as session:
            await session.execute(m.audit.delete())
