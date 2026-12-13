"""Real expand migration against an owned pre-0013 database, never a rollback."""
import asyncio
import hashlib
import json
import os
from pathlib import Path
from uuid import UUID, uuid4

from alembic import command
from alembic.config import Config
import asyncpg
import httpx
import pytest
from sqlalchemy import text
from sqlalchemy.engine import make_url

from messenger_platform_api.bootstrap import create_demo
from messenger_platform_api.config import Settings
from messenger_platform_api.db import make_engine
from messenger_platform_api.main import create_app


async def test_actual_expand_backfills_legacy_row_and_preserves_replay():
    admin_url = os.getenv("TEST_DATABASE_ADMIN_URL")
    runtime_url = os.getenv("TEST_DATABASE_URL")
    if not admin_url or not runtime_url:
        pytest.skip("Real PostgreSQL test database required")
    for value in (admin_url, runtime_url):
        url = make_url(value)
        if url.host != "127.0.0.1" or url.port != 55432 or url.database != "messenger_platform_test":
            pytest.fail("Migration rehearsal refuses any other database or remote host")
    name, marker = "mp_destination_" + uuid4().hex, uuid4().hex
    admin_source = make_url(admin_url)
    control = await asyncpg.connect(host=admin_source.host, port=admin_source.port,
        user=admin_source.username, password=admin_source.password, database="postgres")
    admin_target = admin_source.set(database=name).render_as_string(hide_password=False)
    runtime_target = make_url(runtime_url).set(database=name).render_as_string(hide_password=False)
    config = Config()
    config.set_main_option("script_location", str(Path(__file__).resolve().parents[1] / "apps/api/migrations"))
    config.set_main_option("sqlalchemy.url", admin_target.replace("%", "%%"))
    created, admin, runtime = False, None, None
    try:
        await control.execute(f'CREATE DATABASE "{name}"')
        created = True
        await control.execute(f'COMMENT ON DATABASE "{name}" IS \'{marker}\'')
        await asyncio.to_thread(command.upgrade, config, "0012")
        admin = make_engine(admin_target, pool_size=2, max_overflow=0)
        demo = await create_demo(admin, name="Synthetic expand migration")
        message_id, operation_id = uuid4(), uuid4()
        old_payload = {"account_id": demo["account_id"], "destination": {"chat_id": "0001:business:no-phone"},
            "content": {"type": "text", "text": "Synthetic preserved legacy"}, "client_reference": None,
            "expires_at": None, "not_before": None, "queue_if_offline": False}
        old_hash = hashlib.sha256(json.dumps(old_payload, ensure_ascii=False, sort_keys=True,
            separators=(",", ":")).encode()).hexdigest()
        async with admin.begin() as connection:
            await connection.execute(text("""INSERT INTO messages
                (id,tenant_id,account_id,api_key_id,operation_id,idempotency_key,request_hash,
                 idempotency_expires_at,chat_id,text,status,not_before,expires_at)
                VALUES (:id,:tenant,:account,:key,:operation,'pre-expand',:hash,
                 now()+interval '7 days',:chat,:body,'queued',now(),now()+interval '1 hour')"""),
                {"id": message_id, "tenant": UUID(demo["tenant_id"]), "account": UUID(demo["account_id"]),
                 "key": UUID(demo["api_key_id"]), "operation": operation_id, "hash": old_hash,
                 "chat": old_payload["destination"]["chat_id"], "body": old_payload["content"]["text"]})
            await connection.execute(text("UPDATE messenger_accounts SET status='disconnected'"))
            await connection.execute(text("UPDATE workspace_quotas SET send_limit=0"))
        await asyncio.to_thread(command.upgrade, config, "0013")
        async with admin.connect() as connection:
            row = (await connection.execute(text("SELECT * FROM messages WHERE id=:id"),
                {"id": message_id})).mappings().one()
            assert row["request_hash"] == old_hash and row["request_hash_version"] == 1
            assert row["destination_kind"] == "chat" and row["destination_id"] == "0001:business:no-phone"
            assert row["chat_id"] == row["destination_id"] and row["observed_provider_chat_id"] is None
            assert row["synthetic"] is True
            assert await connection.scalar(text("SELECT version_num FROM alembic_version")) == "0013"
        # Release the pre-cutover admin session. Revision 0030 refuses other
        # writer-capable sessions, including idle connections held by this pool.
        await admin.dispose()
        await asyncio.to_thread(command.upgrade, config, "0030")
        runtime = make_engine(runtime_target, pool_size=2, max_overflow=0)
        app = create_app(Settings(database_url=runtime_target, environment="test"), runtime)
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test.local") as client:
            headers = {"Authorization": "Bearer " + demo["api_key"], "Idempotency-Key": "pre-expand"}
            for destination in ({"chat_id": "0001:business:no-phone"}, {"kind": "chat", "id": "0001:business:no-phone"}):
                response = await client.post("/v1/messages", headers=headers,
                    json={**old_payload, "destination": destination})
                assert response.status_code == 202 and response.json()["message_id"] == str(message_id)
        async with admin.connect() as connection:
            assert await connection.scalar(text("SELECT count(*) FROM messages")) == 1
            assert await connection.scalar(text("SELECT reserved FROM workspace_quotas")) == 0
    finally:
        if runtime:
            await runtime.dispose()
        if admin:
            await admin.dispose()
        if created:
            saved = await control.fetchval("SELECT shobj_description(oid,'pg_database') FROM pg_database WHERE datname=$1", name)
            if saved != marker:
                raise RuntimeError("Owned migration target marker changed; refusing cleanup")
            await control.execute(f'DROP DATABASE "{name}"')
        await control.close()
