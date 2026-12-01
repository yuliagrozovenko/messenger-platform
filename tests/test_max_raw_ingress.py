"""Synthetic MAX HTTP bodies on actual PostgreSQL; no external provider I/O."""

import asyncio
from contextlib import asynccontextmanager
from datetime import timedelta
import hashlib
import json
import os
from types import SimpleNamespace
from uuid import UUID, uuid4

import httpx
from fastapi import FastAPI
from pydantic import SecretStr
import pytest
from sqlalchemy import event as sqlalchemy_event, func, insert, select, update
from sqlalchemy.exc import DBAPIError, OperationalError, TimeoutError as DatabasePoolTimeout

from messenger_connector_max.bot_api import MaxBotIdentityClient
from messenger_platform_api import connection_models as cm, max_ingress_models as mi, models as m
from messenger_platform_api import max_raw_ingress as raw_ingress
from messenger_platform_api.config import Settings
from messenger_platform_api.db import make_engine, tenant_session
from messenger_platform_api.main import create_app
from messenger_platform_api.security import encrypt_secret, utcnow
from test_postgres import db_case as _database_fixture

db_case = _database_fixture
BOT_A, BOT_B = "918001", "918002"
USER = "9007199254740993"
TOKEN = "synthetic-provider-token-for-mock-only"


def payload(bot_id=BOT_A, *, mid="synthetic-same-mid", text="Synthetic incoming MAX text", chat_type="dialog"):
    return {"update_type": "message_created", "timestamp": 1791460000125,
        "message": {"sender": {"user_id": int(USER), "is_bot": False},
            "recipient": {"chat_type": chat_type, "chat_id": -42,
                "user_id": int(bot_id) if chat_type == "dialog" else None},
            "timestamp": 1791460000000, "body": {"mid": mid, "seq": 9007199254740995, "text": text}}}


def encoded(body=None):
    return json.dumps(payload() if body is None else body, ensure_ascii=False,
        sort_keys=True, separators=(",", ":")).encode("utf-8")


def probe(bot_id=BOT_A):
    def respond(request):
        assert request.method == "GET" and request.url.path == "/me"
        assert request.headers["Authorization"] == TOKEN
        return httpx.Response(200, json={"user_id": int(bot_id), "is_bot": True})
    return MaxBotIdentityClient(transport=httpx.MockTransport(respond))


async def seeded_route(case, demo=None, *, bot_id=BOT_A, generation=1):
    """Privileged synthetic fixture: actually invoke the injected /me mock.

    This is not a public shortcut around onboarding, and its token never leaves
    the fixture. API onboarding is covered separately by connection tests.
    """
    demo = case.a if demo is None else demo
    identity = await probe(bot_id).verify_identity(SecretStr(TOKEN))
    tenant, account = UUID(demo["tenant_id"]), UUID(demo["account_id"])
    attempt_id, connection_id, now = uuid4(), uuid4(), utcnow()
    async with tenant_session(case.engine, tenant) as session:
        await session.execute(select(m.accounts.c.id).where(m.accounts.c.id == account).with_for_update(key_share=True))
        await session.execute(update(m.accounts).where(m.accounts.c.id == account).values(
            connector_type="max_bot_api", status="test_connected", generation=generation))
        await session.execute(update(cm.connections).where(cm.connections.c.account_id == account,
            cm.connections.c.state == "ready").values(state="superseded", token_ciphertext=None))
        owner = await session.scalar(select(cm.identity_owners.c.provider_bot_id).where(
            cm.identity_owners.c.account_id == account))
        if owner is None:
            await session.execute(insert(cm.identity_owners).values(
                provider_bot_id=bot_id, tenant_id=tenant, account_id=account))
        else:
            assert owner == bot_id
        await session.execute(insert(cm.attempts).values(id=attempt_id, tenant_id=tenant, account_id=account,
            generation=generation, actor_user_id=UUID(demo["user_id"]), actor_session_id=uuid4(),
            state="succeeded", synthetic=True, expires_at=now + timedelta(minutes=5), finished_at=now))
        connection = (await session.execute(insert(cm.connections).values(id=connection_id, tenant_id=tenant,
            account_id=account, attempt_id=attempt_id, generation=generation, provider_bot_id=bot_id,
            state="ready", token_ciphertext=encrypt_secret(TOKEN, case.settings.encryption_key), synthetic=True,
            verification_source="mock_max_get_me", contract_version="max-bot-v1",
            verified_at=identity.verified_at).returning(cm.connections))).mappings().one()
        route = await raw_ingress.issue_webhook_route(session, case.settings, connection)
    return {**route, "tenant_id": tenant, "account_id": account, "connection_id": connection_id,
        "generation": generation, "bot_id": bot_id}


def headers(route):
    return {raw_ingress.SECRET_HEADER: route["secret"], "Content-Type": "application/json"}


def fixture_app(case, *, enabled=True):
    return create_app(case.settings, case.engine, max_identity_probe=probe() if enabled else None)


async def stored(case, route, table):
    async with tenant_session(case.engine, route["tenant_id"]) as session:
        return (await session.execute(select(table))).mappings().all()


def raw_row(raw=b"\xffSynthetic raw bytes"):
    return {"id": uuid4(), "tenant_id": uuid4(), "account_id": uuid4(),
        "connection_id": uuid4(), "route_id": uuid4(), "generation": 1, "auth_secret_version": 1,
        "raw_sha256": hashlib.sha256(raw).hexdigest(), "raw_size": len(raw), "content_encoding": "identity"}


def test_max_secret_verifier_is_separate_case_sensitive_and_route_bound():
    route = uuid4()
    assert raw_ingress.secret_verifier(route, "Synthetic_secret-A") != raw_ingress.secret_verifier(route, "synthetic_secret-A")
    assert raw_ingress.secret_verifier(route, "Synthetic_secret-A") != raw_ingress.secret_verifier(uuid4(), "Synthetic_secret-A")
    assert len(raw_ingress.secret_verifier(route, "Synthetic_secret-A")) == 64


@pytest.mark.parametrize("secret", ["", "1234", "x" * 257, "has space", "secret\n", "секрет"])
def test_max_secret_verifier_rejects_unpublished_format_without_values(secret):
    with pytest.raises(raw_ingress.MaxIngressError) as failure:
        raw_ingress.secret_verifier(uuid4(), secret)
    assert str(failure.value) == "invalid_max_webhook_secret"


def test_max_raw_codec_preserves_exact_bytes_and_authenticates_all_context():
    from cryptography.fernet import Fernet
    key, raw = Fernet.generate_key().decode(), b'\xff{"synthetic_sensitive":"exact raw bytes"}'
    row = raw_row(raw)
    row["raw_ciphertext"] = raw_ingress.encrypt_receipt_raw(raw, row, key)
    assert raw_ingress.decrypt_receipt_raw(row, key) == raw
    for field, value in (("id", uuid4()), ("tenant_id", uuid4()), ("account_id", uuid4()),
            ("route_id", uuid4()), ("connection_id", uuid4()), ("generation", 2),
            ("auth_secret_version", 2), ("raw_sha256", "0" * 64), ("raw_size", len(raw) + 1),
            ("content_encoding", "unsupported")):
        with pytest.raises(raw_ingress.MaxIngressError, match="stored_max_raw_invalid"):
            raw_ingress.decrypt_receipt_raw({**row, field: value}, key)
    with pytest.raises(raw_ingress.MaxIngressError, match="stored_max_raw_invalid"):
        raw_ingress.decrypt_receipt_raw(row, Fernet.generate_key().decode())
    with pytest.raises(raw_ingress.MaxIngressError, match="max_webhook_body_too_large"):
        raw_ingress.encrypt_receipt_raw(b"x" * (raw_ingress.MAX_RAW_BYTES + 1), row, key)


def test_max_raw_codec_preserves_explicit_legacy_ciphertext_without_reinterpreting_encoding():
    import base64
    from cryptography.fernet import Fernet
    key, raw = Fernet.generate_key().decode(), b"Synthetic pre-migration raw bytes"
    row = {**raw_row(raw), "content_encoding": "legacy"}
    context = raw_ingress._raw_context(row)
    context.pop("content_encoding")
    row["raw_ciphertext"] = encrypt_secret(json.dumps({"schema_version": "max-raw-v1",
        "context": context, "raw_b64": base64.b64encode(raw).decode("ascii")}), key)
    assert raw_ingress.decrypt_receipt_raw(row, key) == raw
    for change in ({"content_encoding": "identity"}, {"content_encoding": "unsupported"}, {"route_id": uuid4()}):
        with pytest.raises(raw_ingress.MaxIngressError, match="stored_max_raw_invalid"):
            raw_ingress.decrypt_receipt_raw({**row, **change}, key)


@pytest.mark.parametrize("environment", ["production", "staging"])
async def test_max_real_environment_cannot_enable_ingress_by_injected_boolean(environment):
    settings = Settings(database_url="unused", environment=environment)
    with pytest.raises(raw_ingress.MaxIngressError, match="max_ingress_disabled"):
        await raw_ingress.ingest_raw(None, settings, SimpleNamespace(synthetic_enabled=True),
            tenant_id=uuid4(), route_id=uuid4(), secret="synthetic-secret", raw=b"{}")


async def test_max_database_pool_exhaustion_returns_retryable_503_without_body_storage(monkeypatch):
    @asynccontextmanager
    async def unavailable_session(engine, tenant_id):
        raise DatabasePoolTimeout("Synthetic unavailable connection pool")
        yield  # pragma: no cover -- ensure the helper is an async context manager

    monkeypatch.setattr(raw_ingress, "tenant_session", unavailable_session)
    app = FastAPI()
    app.state.settings = Settings(database_url="unused", environment="test")
    app.state.max_connection_service = SimpleNamespace(synthetic_enabled=True)
    app.state.engine = None
    app.include_router(raw_ingress.router())
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test.local") as client:
        response = await client.post(f"/v1/provider-webhooks/max/{uuid4()}/{uuid4()}",
            content=encoded(), headers={raw_ingress.SECRET_HEADER: "synthetic-secret"})
    assert response.status_code == 503 and response.headers["Retry-After"] == "5"
    assert response.json() == {"detail": "max_ingress_storage_unavailable"}


async def test_max_public_ingress_commits_text_events_and_scoped_webhook_before_200(db_case):
    case = db_case
    endpoint = await case.client.post("/v1/webhook-endpoints", headers=case.headers(),
        json={"account_id": case.a["account_id"], "url": "http://127.0.0.1:19101/synthetic-only"})
    assert endpoint.status_code == 201
    route = await seeded_route(case)
    body = payload()
    body.update(tenant_id=case.b["tenant_id"], account_id=case.b["account_id"], synthetic=False)
    raw = encoded(body)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=fixture_app(case)), base_url="http://test.local") as client:
        result = await client.post(route["path"], content=raw, headers=headers(route))
    assert result.status_code == 200 and result.json() == {"success": True, "synthetic": True}
    receipts = await stored(case, route, mi.raw_receipts)
    messages = await stored(case, route, m.messages)
    events = await stored(case, route, m.events)
    deliveries = await stored(case, route, m.deliveries)
    assert len(receipts) == len(messages) == len(events) == len(deliveries) == 1
    receipt, message, event = receipts[0], messages[0], events[0]
    assert receipt["state"] == "processed" and receipt["synthetic"] is True
    assert receipt["tenant_id"] == route["tenant_id"] and receipt["account_id"] == route["account_id"]
    assert raw_ingress.decrypt_receipt_raw(receipt, case.settings.encryption_key) == raw
    assert message["direction"] == "inbound" and message["status"] == "received" and message["synthetic"] is True
    assert message["destination_kind"] == "user" and message["destination_id"] == USER and message["chat_id"] is None
    assert message["observed_provider_chat_id"] == "-42" and message["operation_id"] is None
    assert event["body"]["synthetic"] is True and event["body"]["connection_generation"] == 1
    assert event["body"]["workspace_id"] == str(route["tenant_id"])
    assert event["body"]["payload"]["destination"] == {"kind": "user", "id": USER}
    assert event["body"]["payload"]["provider_sequence"] == "9007199254740995"
    assert event["body"]["payload"]["sender_user_id"] == USER
    assert deliveries[0]["event_id"] == event["id"]
    assert len(await stored(case, route, mi.incoming_events)) == 1
    for table in (m.outbox, m.usage):
        assert await stored(case, route, table) == []
    async with tenant_session(case.engine, route["tenant_id"]) as session:
        quota = (await session.execute(select(m.quotas))).mappings().one()
        assert quota["reserved"] == quota["committed"] == 0
    assert (await case.client.get(f"/v1/messages/{message['id']}", headers=case.headers())).json()["destination"] == {
        "kind": "user", "id": USER}
    async with tenant_session(case.engine, UUID(case.b["tenant_id"])) as session:
        assert await session.scalar(select(func.count()).select_from(mi.raw_receipts)) == 0
        assert await session.scalar(select(func.count()).select_from(m.messages)) == 0


async def test_max_concurrent_duplicate_semantic_retry_and_conflict_emit_one_message(db_case):
    case, raw = db_case, encoded()
    route = await seeded_route(case)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=fixture_app(case)), base_url="http://test.local") as client:
        results = await asyncio.gather(*(client.post(route["path"], content=raw, headers=headers(route)) for _ in range(6)))
        assert {result.status_code for result in results} == {200}
        assert len(await stored(case, route, mi.raw_receipts)) == 1
        semantic_retry = json.dumps(payload(), indent=2).encode()
        assert (await client.post(route["path"], content=semantic_retry, headers=headers(route))).status_code == 200
        assert (await client.post(route["path"], content=encoded(payload(text="Conflicting synthetic text")),
            headers=headers(route))).status_code == 200
    receipts = await stored(case, route, mi.raw_receipts)
    assert sorted(receipt["state"] for receipt in receipts) == ["duplicate", "processed", "quarantined"]
    conflict = next(receipt for receipt in receipts if receipt["state"] == "quarantined")
    assert conflict["error_code"] == "max_incoming_identity_conflict" and conflict["message_id"] is None
    for table in (m.messages, m.events, mi.incoming_events):
        assert len(await stored(case, route, table)) == 1
    assert (await stored(case, route, m.messages))[0]["text"] == payload()["message"]["body"]["text"]


async def test_max_old_generation_is_rejected_and_new_generation_does_not_replay_message(db_case):
    case = db_case
    first = await seeded_route(case)
    app = fixture_app(case)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test.local") as client:
        assert (await client.post(first["path"], content=encoded(), headers=headers(first))).status_code == 200
        second = await seeded_route(case, generation=2)
        assert (await client.post(first["path"], content=encoded(), headers=headers(first))).status_code == 409
        assert (await client.post(second["path"], content=encoded(), headers=headers(second))).status_code == 200
    assert sorted(row["state"] for row in await stored(case, first, mi.raw_receipts)) == ["duplicate", "processed"]
    assert len(await stored(case, first, m.messages)) == len(await stored(case, first, m.events)) == 1
    assert len(await stored(case, first, mi.incoming_events)) == 1


async def test_max_tenants_same_sender_chat_and_message_ids_are_isolated(db_case):
    case = db_case
    routes = [await seeded_route(case, demo, bot_id=bot) for demo, bot in ((case.a, BOT_A), (case.b, BOT_B))]
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=fixture_app(case)), base_url="http://test.local") as client:
        for route in routes:
            result = await client.post(route["path"], content=encoded(payload(route["bot_id"])), headers=headers(route))
            assert result.status_code == 200
        foreign_path = f"/v1/provider-webhooks/max/{routes[0]['tenant_id']}/{routes[1]['route_id']}"
        assert (await client.post(foreign_path, content=encoded(payload(BOT_B)), headers=headers(routes[1]))).status_code == 401
        assert (await client.post(routes[1]["path"], content=encoded(payload(BOT_B)), headers=headers(routes[0]))).status_code == 401
    messages = [(await stored(case, route, m.messages))[0] for route in routes]
    assert messages[0]["id"] != messages[1]["id"]
    assert messages[0]["provider_message_id"] == messages[1]["provider_message_id"] == "synthetic-same-mid"
    assert messages[0]["destination_id"] == messages[1]["destination_id"] == USER
    assert (await case.client.get(f"/v1/messages/{messages[1]['id']}", headers=case.headers())).status_code == 404
    async with case.engine.connect() as connection:
        for table in (mi.routes, mi.raw_receipts, mi.incoming_events):
            assert (await connection.execute(select(table))).all() == []
    for route in (routes[0], routes[1], routes[0]):
        for table in (mi.routes, mi.raw_receipts, mi.incoming_events):
            assert all(row["tenant_id"] == route["tenant_id"] for row in await stored(case, route, table))
    with pytest.raises(DBAPIError):
        async with tenant_session(case.engine, routes[0]["tenant_id"]) as session:
            await session.execute(insert(mi.raw_receipts).values(id=uuid4(), tenant_id=routes[0]["tenant_id"],
                account_id=routes[0]["account_id"], connection_id=routes[0]["connection_id"],
                route_id=UUID(routes[1]["route_id"]), generation=1, auth_secret_version=1,
                raw_sha256="0" * 64, raw_ciphertext="synthetic-invalid-FK", raw_size=0, state="quarantined"))


@pytest.mark.parametrize("invalid", ["missing", "duplicate", "wrong", "case", "api_key", "connector", "query"])
async def test_max_invalid_auth_never_persists_raw_body(db_case, invalid):
    case = db_case
    route = await seeded_route(case)
    path, supplied = route["path"], headers(route)
    if invalid == "missing":
        supplied = {}
    elif invalid == "duplicate":
        supplied = [(raw_ingress.SECRET_HEADER, route["secret"]), (raw_ingress.SECRET_HEADER, route["secret"])]
    elif invalid == "wrong":
        supplied = {raw_ingress.SECRET_HEADER: "wrong-synthetic-secret"}
    elif invalid == "case":
        supplied = {raw_ingress.SECRET_HEADER: route["secret"].swapcase()}
    elif invalid == "api_key":
        supplied = case.headers()
    elif invalid == "connector":
        supplied = {raw_ingress.SECRET_HEADER: "ci_" + route["tenant_id"].hex + "_" + uuid4().hex + "_synthetic-secret"}
    else:
        path += "?secret=" + route["secret"]
        supplied = {}
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=fixture_app(case)), base_url="http://test.local") as client:
        assert (await client.post(path, content=encoded(), headers=supplied)).status_code == 401
    for table in (mi.raw_receipts, mi.incoming_events, m.messages, m.events):
        assert await stored(case, route, table) == []
    assert (await stored(case, route, mi.routes))[0]["admission_count"] == 0


async def test_max_default_application_has_no_fixture_ingress_even_with_valid_secret(db_case):
    case = db_case
    route = await seeded_route(case)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=fixture_app(case, enabled=False)),
            base_url="http://test.local") as client:
        response = await client.post(route["path"], content=encoded(), headers=headers(route))
    assert response.status_code == 409 and response.json()["error"]["code"] == "max_ingress_disabled"
    assert await stored(case, route, mi.raw_receipts) == []


@pytest.mark.parametrize("raw", [
    b"", b"{", b"[]", b"\xff", b'{"update_type":"bot_started"}',
    b'{"update_type":"message_created","update_type":"bot_started"}',
    b'{"ignored":1e999}', b'{"ignored":"\\ud800"}',
    b'{"ignored":' + b"[" * 65 + b"0" + b"]" * 65 + b"}",
])
async def test_max_authentic_malformed_and_unsupported_raw_are_durable_quarantine(db_case, raw):
    case = db_case
    route = await seeded_route(case)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=fixture_app(case)), base_url="http://test.local") as client:
        for _ in range(2):
            assert (await client.post(route["path"], content=raw, headers=headers(route))).status_code == 200
    receipt = (await stored(case, route, mi.raw_receipts))[0]
    assert len(await stored(case, route, mi.raw_receipts)) == 1
    assert receipt["state"] == "quarantined" and receipt["message_id"] is None and receipt["synthetic"] is True
    assert receipt["error_code"] in ("invalid_provider_payload", "unsupported_update_type")
    assert raw_ingress.decrypt_receipt_raw(receipt, case.settings.encryption_key) == raw
    for table in (m.messages, m.events, m.deliveries, m.outbox, m.usage, mi.incoming_events):
        assert await stored(case, route, table) == []


@pytest.mark.parametrize("reason", ["media", "recipient", "sender_bot", "self_echo", "content_encoding"])
async def test_max_authentic_out_of_scope_receipts_are_quarantined_without_fabricated_messages(db_case, reason):
    case = db_case
    route = await seeded_route(case)
    body, supplied = payload(), headers(route)
    if reason == "media":
        body["message"]["body"]["attachments"] = [{"type": "image", "payload": {"token": "synthetic-media"}}]
    elif reason == "recipient":
        body["message"]["recipient"]["user_id"] = int(BOT_B)
    elif reason == "sender_bot":
        body["message"]["sender"]["is_bot"] = True
    elif reason == "self_echo":
        body["message"]["sender"]["user_id"] = int(BOT_A)
    else:
        supplied["Content-Encoding"] = "gzip"
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=fixture_app(case)), base_url="http://test.local") as client:
        assert (await client.post(route["path"], content=encoded(body), headers=supplied)).status_code == 200
    assert (await stored(case, route, mi.raw_receipts))[0]["state"] == "quarantined"
    assert await stored(case, route, m.messages) == [] and await stored(case, route, m.events) == []


@pytest.mark.parametrize("encoding_order", [("gzip", "identity"), ("identity", "gzip")])
async def test_max_unsupported_encoding_never_poisons_a_later_valid_identical_body(db_case, encoding_order):
    case = db_case
    route, raw = await seeded_route(case), encoded()
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=fixture_app(case)), base_url="http://test.local") as client:
        for content_encoding in (*encoding_order, *encoding_order):
            response = await client.post(route["path"], content=raw,
                headers={**headers(route), "Content-Encoding": content_encoding})
            assert response.status_code == 200
    receipts = await stored(case, route, mi.raw_receipts)
    assert len(receipts) == 2
    by_encoding = {receipt["content_encoding"]: receipt for receipt in receipts}
    assert by_encoding["identity"]["state"] == "processed" and by_encoding["identity"]["error_code"] is None
    assert by_encoding["unsupported"]["state"] == "quarantined"
    assert by_encoding["unsupported"]["error_code"] == "unsupported_content_encoding"
    assert by_encoding["unsupported"]["message_id"] is None
    for receipt in receipts:
        assert raw_ingress.decrypt_receipt_raw(receipt, case.settings.encryption_key) == raw
    assert len(await stored(case, route, m.messages)) == len(await stored(case, route, m.events)) == 1
    assert len(await stored(case, route, mi.incoming_events)) == 1


async def test_max_negative_chat_destination_is_not_confused_with_user_destination(db_case):
    case = db_case
    route = await seeded_route(case)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=fixture_app(case)), base_url="http://test.local") as client:
        assert (await client.post(route["path"], content=encoded(payload(chat_type="chat")),
            headers=headers(route))).status_code == 200
    message = (await stored(case, route, m.messages))[0]
    assert message["destination_kind"] == "chat" and message["destination_id"] == message["chat_id"] == "-42"
    assert (await stored(case, route, m.events))[0]["body"]["payload"]["destination"] == {"chat_id": "-42"}


async def test_max_body_limit_is_exact_and_oversize_is_never_acknowledged(db_case):
    case = db_case
    route = await seeded_route(case)
    boundary = b"x" * raw_ingress.MAX_RAW_BYTES
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=fixture_app(case)), base_url="http://test.local") as client:
        assert (await client.post(route["path"], content=boundary, headers=headers(route))).status_code == 200
        assert (await client.post(route["path"], content=boundary + b"x", headers=headers(route))).status_code == 413
    receipts = await stored(case, route, mi.raw_receipts)
    assert len(receipts) == 1 and receipts[0]["state"] == "quarantined"
    assert len(receipts[0]["raw_ciphertext"]) <= raw_ingress.MAX_CIPHERTEXT_BYTES
    assert raw_ingress.decrypt_receipt_raw(receipts[0], case.settings.encryption_key) == boundary


async def test_max_route_admission_rejects_with_retry_after_without_storage(db_case, monkeypatch):
    case = db_case
    route = await seeded_route(case)
    monkeypatch.setattr(raw_ingress, "MAX_REQUESTS_PER_MINUTE", 0)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=fixture_app(case)), base_url="http://test.local") as client:
        response = await client.post(route["path"], content=encoded(), headers=headers(route))
    assert response.status_code == 429 and 1 <= int(response.headers["Retry-After"]) <= 60
    assert await stored(case, route, mi.raw_receipts) == []
    assert (await stored(case, route, mi.routes))[0]["admission_count"] == 0


@pytest.mark.parametrize("stage", ["auth", "receipt", "projection", "commit"])
async def test_max_storage_failure_does_not_ack_or_leave_partial_projection(db_case, stage):
    case = db_case
    route = await seeded_route(case)
    armed = False

    def before_query(conn, cursor, statement, parameters, context, executemany):
        nonlocal armed
        if statement.startswith("INSERT INTO max_raw_receipts"):
            armed = True
        fail = ((stage == "auth" and "FROM max_webhook_routes" in statement)
            or (stage == "receipt" and statement.startswith("INSERT INTO max_raw_receipts"))
            or (stage == "projection" and statement.startswith("INSERT INTO event_log")))
        if fail:
            raise OperationalError("Synthetic storage failure", {}, Exception("Synthetic failure"))

    def before_commit(connection):
        if stage == "commit" and armed:
            raise OperationalError("Synthetic failed commit", {}, Exception("Synthetic failure"))

    sqlalchemy_event.listen(case.engine.sync_engine, "before_cursor_execute", before_query)
    sqlalchemy_event.listen(case.engine.sync_engine, "commit", before_commit)
    try:
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=fixture_app(case)), base_url="http://test.local") as client:
            response = await client.post(route["path"], content=encoded(), headers=headers(route))
        assert response.status_code == 503 and response.json()["error"]["code"] == "max_ingress_storage_unavailable"
    finally:
        sqlalchemy_event.remove(case.engine.sync_engine, "before_cursor_execute", before_query)
        sqlalchemy_event.remove(case.engine.sync_engine, "commit", before_commit)
    for table in (mi.raw_receipts, mi.incoming_events, m.messages, m.events, m.deliveries, m.usage):
        assert await stored(case, route, table) == []
    assert (await stored(case, route, mi.routes))[0]["admission_count"] == 0


@pytest.mark.parametrize("change", ["revoke", "generation"])
async def test_max_waiting_for_account_mutex_rechecks_route_and_generation(db_case, change):
    case = db_case
    route = await seeded_route(case)
    waiting = asyncio.Event()

    def before_query(conn, cursor, statement, parameters, context, executemany):
        if "FROM messenger_accounts" in statement and "FOR NO KEY UPDATE" in statement:
            waiting.set()

    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=fixture_app(case)), base_url="http://test.local") as client:
        async with tenant_session(case.engine, route["tenant_id"]) as blocker:
            await blocker.execute(select(m.accounts.c.id).where(m.accounts.c.id == route["account_id"])
                .with_for_update(key_share=True))
            sqlalchemy_event.listen(case.engine.sync_engine, "before_cursor_execute", before_query)
            try:
                pending = asyncio.create_task(client.post(route["path"], content=encoded(), headers=headers(route)))
                await asyncio.wait_for(waiting.wait(), timeout=5)
                if change == "revoke":
                    await blocker.execute(update(mi.routes).where(mi.routes.c.id == UUID(route["route_id"]))
                        .values(revoked_at=utcnow()))
                else:
                    await blocker.execute(update(m.accounts).where(m.accounts.c.id == route["account_id"])
                        .values(generation=2))
            finally:
                sqlalchemy_event.remove(case.engine.sync_engine, "before_cursor_execute", before_query)
        result = await asyncio.wait_for(pending, timeout=5)
    assert result.status_code == 409 and result.json()["error"]["code"] == "max_webhook_route_inactive"
    assert await stored(case, route, mi.raw_receipts) == [] and await stored(case, route, m.messages) == []


async def test_max_body_read_holds_no_database_transaction_and_reauthenticates_afterward(db_case, monkeypatch):
    case = db_case
    route = await seeded_route(case)
    entered, release = asyncio.Event(), asyncio.Event()

    async def blocked_body(request):
        entered.set()
        await release.wait()
        return encoded()

    monkeypatch.setattr(raw_ingress, "_read_body", blocked_body)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=fixture_app(case)), base_url="http://test.local") as client:
        pending = asyncio.create_task(client.post(route["path"], content=encoded(), headers=headers(route)))
        try:
            await asyncio.wait_for(entered.wait(), timeout=5)
            assert case.engine.pool.checkedout() == 0
            async with tenant_session(case.engine, route["tenant_id"]) as session:
                await session.execute(update(mi.routes).where(mi.routes.c.id == UUID(route["route_id"]))
                    .values(revoked_at=utcnow()))
        finally:
            release.set()
        response = await asyncio.wait_for(pending, timeout=5)
    assert response.status_code == 409
    assert await stored(case, route, mi.raw_receipts) == []


async def test_max_identity_role_cannot_read_raw_ingress_storage(db_case):
    url = os.getenv("TEST_IDENTITY_DATABASE_URL")
    if not url:
        pytest.skip("Dedicated identity PostgreSQL role required")
    engine = make_engine(url)
    try:
        for table in (mi.routes, mi.raw_receipts, mi.incoming_events):
            with pytest.raises(DBAPIError):
                async with engine.begin() as connection:
                    await connection.execute(select(table))
    finally:
        await engine.dispose()
