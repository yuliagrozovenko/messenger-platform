"""Authenticated MAX raw receipt and text projection; fixture runtime only.

There is no external provider I/O here. A provider acknowledgement is returned
only after the receipt, projection and customer webhook intents commit.
"""

import asyncio
import base64
import hashlib
import hmac
import json
import re
import secrets
from uuid import UUID, uuid4

from fastapi import APIRouter, HTTPException, Request
from sqlalchemy import func, insert, select, text, update
from sqlalchemy.exc import DBAPIError, TimeoutError as DatabasePoolTimeout
from starlette.requests import ClientDisconnect

from messenger_connector_max.incoming import normalize_message_created
from messenger_connector_max.provider_payload import MaxContractError
from messenger_connector_max.text_transport import ChatDestination, UserDestination
from messenger_contracts import ConnectorType, ProviderIdentity

from . import connection_models as cm, max_ingress_models as mi, models as m
from .db import tenant_session
from .security import decrypt_secret, encrypt_secret
from .webhook_policy import eligible_endpoints

SECRET_HEADER = "X-Max-Bot-Api-Secret"
MAX_RAW_BYTES = 65536
MAX_CIPHERTEXT_BYTES = 131072
MAX_REQUESTS_PER_MINUTE = 6000
BODY_READ_SECONDS = 5
MAX_PENDING_PER_ACCOUNT = 1000
MAX_PENDING_PER_WORKSPACE = 10000


class MaxIngressError(ValueError):
    """Only a fixed safe error code; never include raw bytes or credentials."""

    def __init__(self, code, status_code=409, *, retry_after=None):
        super().__init__(code)
        self.code, self.status_code, self.retry_after = code, status_code, retry_after


def secret_verifier(route_id, secret):
    if (type(secret) is not str or re.fullmatch(r"[A-Za-z0-9_-]{5,256}", secret) is None):
        raise MaxIngressError("invalid_max_webhook_secret", 401)
    # This is a stored verifier of MAX's shared header secret, not a signature
    # of the body and not a client or internal connector credential.
    material = b"max-webhook-secret-v1\0" + UUID(str(route_id)).bytes + b"\0" + secret.encode("ascii")
    return hashlib.sha256(material).hexdigest()


def _require_fixture_runtime(settings, service):
    if (settings.environment not in ("development", "test") or service is None
            or service.synthetic_enabled is not True):
        raise MaxIngressError("max_ingress_disabled")


def _raw_context(row):
    return {"tenant_id": str(row["tenant_id"]), "account_id": str(row["account_id"]),
        "connection_id": str(row["connection_id"]), "route_id": str(row["route_id"]),
        "receipt_id": str(row["id"]), "generation": row["generation"],
        "auth_secret_version": row["auth_secret_version"], "raw_sha256": row["raw_sha256"],
        "content_encoding": row["content_encoding"]}


def encrypt_receipt_raw(raw, row, encryption_key):
    if type(raw) is not bytes or len(raw) > MAX_RAW_BYTES:
        raise MaxIngressError("max_webhook_body_too_large", 413)
    envelope = {"schema_version": "max-raw-v2", "context": _raw_context(row),
        "raw_b64": base64.b64encode(raw).decode("ascii")}
    encrypted = encrypt_secret(json.dumps(envelope, sort_keys=True, separators=(",", ":")), encryption_key)
    if len(encrypted) > MAX_CIPHERTEXT_BYTES:
        raise MaxIngressError("stored_max_raw_invalid", 503)
    return encrypted


def decrypt_receipt_raw(row, encryption_key):
    """Trusted diagnostic helper; no customer/raw download API is exposed."""
    try:
        ciphertext = row["raw_ciphertext"]
        if type(ciphertext) is not str or not 1 <= len(ciphertext) <= MAX_CIPHERTEXT_BYTES:
            raise ValueError
        envelope = json.loads(decrypt_secret(ciphertext, encryption_key))
        expected = _raw_context(row)
        if envelope["schema_version"] == "max-raw-v1" and row["content_encoding"] == "legacy":
            expected.pop("content_encoding")
        elif envelope["schema_version"] != "max-raw-v2":
            raise ValueError
        if (envelope["context"] != expected or type(envelope["raw_b64"]) is not str):
            raise ValueError
        raw = base64.b64decode(envelope["raw_b64"], validate=True)
        if (len(raw) > MAX_RAW_BYTES or len(raw) != row["raw_size"]
                or not hmac.compare_digest(hashlib.sha256(raw).hexdigest(), row["raw_sha256"])):
            raise ValueError
        return raw
    except Exception:
        raise MaxIngressError("stored_max_raw_invalid", 503) from None


async def issue_webhook_route(session, settings, connection_row, *, secret=None):
    """Trusted fixture/controller hook only; never a customer mint endpoint.

    Call in the transaction holding the account mutex after provider identity
    verification. A real subscription is not registered or declared ready.
    """
    if settings.environment not in ("development", "test") or not settings.encryption_key:
        raise MaxIngressError("max_ingress_disabled")
    account = (await session.execute(select(m.accounts).where(
        m.accounts.c.id == connection_row["account_id"]).with_for_update(key_share=True))).mappings().first()
    stored = (await session.execute(select(cm.connections).where(
        cm.connections.c.id == connection_row["id"]))).mappings().first()
    if (not account or not stored or account["connector_type"] != "max_bot_api"
            or account["status"] != "test_connected" or stored["state"] != "ready"
            or stored["synthetic"] is not True or stored["verification_source"] != "mock_max_get_me"
            or stored["contract_version"] != "max-bot-v1" or not stored["token_ciphertext"]
            or stored["generation"] != account["generation"]
            or stored["tenant_id"] != account["tenant_id"] or stored["account_id"] != account["id"]):
        raise MaxIngressError("max_webhook_route_inactive")
    identifier = uuid4()
    supplied = secrets.token_urlsafe(32) if secret is None else secret
    verifier = secret_verifier(identifier, supplied)
    await session.execute(insert(mi.routes).values(id=identifier, tenant_id=stored["tenant_id"],
        account_id=stored["account_id"], connection_id=stored["id"], generation=stored["generation"],
        provider_bot_id=stored["provider_bot_id"], secret_verifier=verifier, synthetic=True))
    return {"route_id": str(identifier),
        "path": f"/v1/provider-webhooks/max/{stored['tenant_id']}/{identifier}",
        "secret": supplied, "synthetic": True}


async def _authenticate_route(session, tenant_id, route_id, secret, *, lock=False):
    route = (await session.execute(select(mi.routes).where(mi.routes.c.id == route_id))).mappings().first()
    verifier = secret_verifier(route_id, secret)
    if (route is None or route["tenant_id"] != tenant_id
            or not hmac.compare_digest(verifier, route["secret_verifier"])):
        raise MaxIngressError("invalid_max_webhook_secret", 401)
    query = select(m.accounts).where(m.accounts.c.id == route["account_id"])
    if lock:
        query = query.with_for_update(key_share=True)
    account = (await session.execute(query)).mappings().first()
    # Re-read the route after any account mutex wait, then retain its lock until
    # commit. Route revocation cannot race an accepted receipt.
    if lock:
        route = (await session.execute(select(mi.routes).where(mi.routes.c.id == route_id)
            .with_for_update())).mappings().first()
    if (route is None or route["revoked_at"] or route["synthetic"] is not True
            or not hmac.compare_digest(verifier, route["secret_verifier"])):
        raise MaxIngressError("max_webhook_route_inactive")
    if (not account or account["connector_type"] != "max_bot_api" or account["status"] != "test_connected"
            or account["generation"] != route["generation"]):
        raise MaxIngressError("max_webhook_route_inactive")
    from .max_connections import connection_ready
    connection = await connection_ready(session, account, allow_synthetic=True)
    if (connection is None or connection["id"] != route["connection_id"]
            or connection["generation"] != route["generation"]
            or connection["provider_bot_id"] != route["provider_bot_id"]
            or connection["synthetic"] is not True):
        raise MaxIngressError("max_webhook_route_inactive")
    return route, account, connection


async def _admit_route(session, route, now):
    minute = int(now.timestamp()) // 60
    count = route["admission_count"] if route["admission_minute"] == minute else 0
    if count >= MAX_REQUESTS_PER_MINUTE:
        raise MaxIngressError("max_webhook_rate_limited", 429, retry_after=60 - int(now.timestamp()) % 60)
    await session.execute(update(mi.routes).where(mi.routes.c.id == route["id"])
        .values(admission_minute=minute, admission_count=count + 1))


def _destination(incoming):
    if type(incoming.reply_destination) is UserDestination:
        return "user", incoming.reply_destination.user_id
    if type(incoming.reply_destination) is ChatDestination:
        return "chat", incoming.reply_destination.chat_id
    raise MaxContractError("unsupported_chat_type")


async def _publish_incoming(session, route, message, incoming, receipt_id, now):
    sequence = (await session.execute(update(m.accounts).where(m.accounts.c.id == route["account_id"])
        .values(next_sequence=m.accounts.c.next_sequence + 1).returning(m.accounts.c.next_sequence))).scalar_one()
    destination = ({"kind": "user", "id": message["destination_id"]} if message["destination_kind"] == "user"
        else {"chat_id": message["destination_id"]})
    event_id = uuid4()
    body = {"schema_version": "v1", "event_id": str(event_id), "workspace_id": str(route["tenant_id"]),
        "account_id": str(route["account_id"]), "connection_generation": route["generation"],
        "event_type": "message.received", "account_sequence": sequence,
        "occurred_at": incoming.occurred_at.isoformat(), "received_at": now.isoformat(), "synthetic": True,
        "payload": {"message_id": str(message["id"]), "provider_message_id": incoming.provider_message_id,
            "destination": destination, "observed_provider_chat_id": incoming.provider_chat_id,
            "sender_user_id": incoming.sender_user_id, "provider_sequence": incoming.provider_sequence,
            "content": {"type": "text", "text": incoming.text}, "direction": "inbound", "source": "live",
            "receipt_id": str(receipt_id)}}
    await session.execute(insert(m.events).values(id=event_id, tenant_id=route["tenant_id"],
        account_id=route["account_id"], message_id=message["id"], sequence=sequence,
        event_type="message.received", body=body))
    endpoints = (await session.execute(select(m.webhook_endpoints.c.id).where(
        m.webhook_endpoints.c.account_id == route["account_id"], eligible_endpoints()))).scalars().all()
    for endpoint_id in endpoints:
        await session.execute(insert(m.deliveries).values(id=uuid4(), tenant_id=route["tenant_id"],
            account_id=route["account_id"], endpoint_id=endpoint_id, event_id=event_id, state="pending"))
    return event_id


async def _project_incoming(session, route, incoming, receipt_id, now):
    existing = (await session.execute(select(mi.incoming_events).where(
        mi.incoming_events.c.account_id == route["account_id"],
        mi.incoming_events.c.provider_bot_id == route["provider_bot_id"],
        mi.incoming_events.c.provider_event_id == incoming.provider_event_id))).mappings().first()
    if existing:
        if existing["semantic_hash"] != incoming.content_hash:
            return "quarantined", "max_incoming_identity_conflict", None
        if existing["state"] == "quarantined":
            return "quarantined", "max_incoming_identity_conflict", None
        return "duplicate", None, existing["message_id"]
    kind, destination_id = _destination(incoming)
    message = (await session.execute(select(m.messages).where(m.messages.c.account_id == route["account_id"],
        m.messages.c.direction == "inbound", m.messages.c.destination_kind == kind,
        m.messages.c.destination_id == destination_id,
        m.messages.c.provider_message_id == incoming.provider_message_id))).mappings().first()
    if message:
        state = "duplicate" if message["text"] == incoming.text else "quarantined"
        error = None if state == "duplicate" else "max_incoming_identity_conflict"
        message_id = message["id"] if state == "duplicate" else None
        event_id = None
    else:
        from .inbox import ensure_conversation, allocate_message_link
        from .inbox_realtime import append_refresh, prepare_stream
        conversation = await ensure_conversation(session, tenant_id=route["tenant_id"],
            account_id=route["account_id"], destination_kind=kind, destination_id=destination_id,
            synthetic=True, authenticated_incoming=True)
        realtime = await prepare_stream(session, route["tenant_id"], route["account_id"], synthetic=True)
        linkage = await allocate_message_link(session, conversation, direction="inbound", incoming_text=incoming.text)
        message = (await session.execute(insert(m.messages).values(id=uuid4(), tenant_id=route["tenant_id"],
            account_id=route["account_id"], actor_origin="external_contact", direction="inbound", source="live",
            destination_kind=kind, destination_id=destination_id, chat_id=destination_id if kind == "chat" else None,
            observed_provider_chat_id=incoming.provider_chat_id, text=incoming.text, status="received",
            provider_message_id=incoming.provider_message_id, synthetic=True,
            provider_timestamp=incoming.occurred_at, **linkage).returning(m.messages))).mappings().one()
        event_id = await _publish_incoming(session, route, message, incoming, receipt_id, now)
        state, error, message_id = "processed", None, message["id"]
    await session.execute(insert(mi.incoming_events).values(id=uuid4(), tenant_id=route["tenant_id"],
        account_id=route["account_id"], provider_bot_id=route["provider_bot_id"],
        provider_event_id=incoming.provider_event_id, semantic_hash=incoming.content_hash,
        first_receipt_id=receipt_id, message_id=message_id, event_id=event_id, state=state, synthetic=True))
    if state == "processed":
        await append_refresh(session, realtime, ("list", "thread", "attention"))
    return state, error, message_id


async def ingest_raw(engine, settings, service, *, tenant_id, route_id, secret, raw, content_encoding="identity"):
    """Commit authenticated exact bytes and projection before acknowledging."""
    _require_fixture_runtime(settings, service)
    if type(raw) is not bytes or len(raw) > MAX_RAW_BYTES:
        raise MaxIngressError("max_webhook_body_too_large", 413)
    async with tenant_session(engine, tenant_id) as session:
        route, _account, connection = await _authenticate_route(session, tenant_id, route_id, secret, lock=True)
        now = await session.scalar(select(func.clock_timestamp()))
        await _admit_route(session, route, now)
        raw_hash = hashlib.sha256(raw).hexdigest()
        encoding_class = "identity" if content_encoding.lower() == "identity" else "unsupported"
        existing = (await session.execute(select(mi.raw_receipts).where(
            mi.raw_receipts.c.route_id == route_id, mi.raw_receipts.c.raw_sha256 == raw_hash,
            mi.raw_receipts.c.content_encoding == encoding_class))).mappings().first()
        if existing and existing["state"] != "received":
            return {"receipt_id": existing["id"], "state": existing["state"], "duplicate": True}
        if existing:
            receipt = dict(existing)
            if any(receipt[key] != current for key, current in (
                    ("connection_id", connection["id"]), ("generation", route["generation"]),
                    ("auth_secret_version", route["secret_version"]))):
                raise MaxIngressError("max_received_evidence_scope_conflict", 409)
        else:
            receipt = {"id": uuid4(), "tenant_id": tenant_id, "account_id": route["account_id"],
                "connection_id": connection["id"], "route_id": route_id, "generation": route["generation"],
                "auth_secret_version": route["secret_version"], "raw_sha256": raw_hash, "content_encoding": encoding_class,
                "raw_size": len(raw), "synthetic": True}
            await session.execute(insert(mi.raw_receipts).values(**receipt,
                raw_ciphertext=encrypt_receipt_raw(raw, receipt, settings.encryption_key), state="received"))
        try:
            if encoding_class != "identity":
                raise MaxContractError("unsupported_content_encoding")
            identity = ProviderIdentity(connector_type=ConnectorType.MAX_BOT_API,
                provider_account_id=connection["provider_bot_id"], verified_at=connection["verified_at"],
                is_bot=True, evidence="max_get_me")
            incoming = normalize_message_created(raw, identity=identity)
        except MaxContractError as exc:
            # The normalizer exposes fixed codes, never attacker/provider values.
            state, error, message_id = "quarantined", str(exc), None
            event_id, semantic_hash = None, None
        else:
            try:
                async with session.begin_nested():
                    state, error, message_id = await _project_incoming(session, route, incoming, receipt["id"], now)
            except HTTPException as exc:
                if exc.status_code != 503 or exc.detail != "inbox_stream_unavailable":
                    raise
                # Projection/feed locks were rolled back with the savepoint.
                # Only admissions actually entering durable pending state share
                # this mutex; normal successful ingress stays per-account.
                await session.execute(text("SELECT pg_advisory_xact_lock(hashtextextended(:scope,0))"),
                    {"scope": "max-pending-raw:" + str(tenant_id)})
                pending = mi.raw_receipts.c.tenant_id == tenant_id, mi.raw_receipts.c.state == "received"
                workspace_rows = await session.scalar(select(func.count()).select_from(mi.raw_receipts).where(*pending))
                account_rows = await session.scalar(select(func.count()).select_from(mi.raw_receipts)
                    .where(*pending, mi.raw_receipts.c.account_id == route["account_id"]))
                if workspace_rows > MAX_PENDING_PER_WORKSPACE or account_rows > MAX_PENDING_PER_ACCOUNT:
                    raise MaxIngressError("max_ingress_backpressure", 503, retry_after=5)
                state, error, message_id = "received", "inbox_stream_backpressure", None
            event_id, semantic_hash = incoming.provider_event_id, incoming.content_hash
        await session.execute(update(mi.raw_receipts).where(mi.raw_receipts.c.id == receipt["id"])
            .values(state=state, error_code=error, message_id=message_id, provider_event_id=event_id,
                semantic_hash=semantic_hash, processed_at=None if state == "received" else now))
        result = {"receipt_id": receipt["id"], "state": state, "duplicate": state == "duplicate"}
    return result


async def project_one_pending(engine, settings, tenant_id):
    """Recover one authenticated synthetic raw receipt after feed backpressure.

    Saved evidence never grants a new connector generation. Fresh account/route
    state is checked after the mutex wait; stale evidence is quarantined.
    """
    if settings.environment not in ("development", "test"):
        return False
    from . import inbox_realtime as realtime, inbox_realtime_models as rt
    async with tenant_session(engine, tenant_id) as session:
        pending = select(func.min(mi.raw_receipts.c.created_at)).where(mi.raw_receipts.c.tenant_id == tenant_id,
            mi.raw_receipts.c.account_id == m.accounts.c.id, mi.raw_receipts.c.state == "received").scalar_subquery()
        occupied = select(func.coalesce(func.sum(rt.streams.c.event_rows), 0)).where(rt.streams.c.tenant_id == tenant_id,
            rt.streams.c.account_id == m.accounts.c.id).scalar_subquery()
        account = (await session.execute(select(m.accounts).where(m.accounts.c.tenant_id == tenant_id,
            pending.is_not(None), occupied < realtime.EVENTS_PER_ACCOUNT)
            .order_by(pending, m.accounts.c.id).with_for_update(key_share=True, skip_locked=True).limit(1))).mappings().first()
        if account is None:
            return False
        hint = (await session.execute(select(mi.raw_receipts).where(mi.raw_receipts.c.tenant_id == tenant_id,
            mi.raw_receipts.c.account_id == account["id"], mi.raw_receipts.c.state == "received")
            .order_by(mi.raw_receipts.c.created_at, mi.raw_receipts.c.id).limit(1))).mappings().first()
        route = (await session.execute(select(mi.routes).where(mi.routes.c.tenant_id == tenant_id,
            mi.routes.c.id == hint["route_id"]).with_for_update())).mappings().first()
        receipt = (await session.execute(select(mi.raw_receipts).where(mi.raw_receipts.c.tenant_id == tenant_id,
            mi.raw_receipts.c.id == hint["id"]).with_for_update())).mappings().one()
        now = await session.scalar(select(func.clock_timestamp()))
        from .max_connections import connection_ready
        connection = await connection_ready(session, account, allow_synthetic=True)
        state, error, message_id = "quarantined", "max_webhook_route_inactive", None
        if (route and not route["revoked_at"] and route["synthetic"] and account["status"] == "test_connected"
                and route["generation"] == account["generation"] == receipt["generation"]
                and route["secret_version"] == receipt["auth_secret_version"]
                and connection and connection["id"] == route["connection_id"] == receipt["connection_id"]
                and connection["provider_bot_id"] == route["provider_bot_id"]):
            try:
                if receipt["content_encoding"] != "identity":
                    raise MaxContractError("unsupported_content_encoding")
                identity = ProviderIdentity(connector_type=ConnectorType.MAX_BOT_API,
                    provider_account_id=connection["provider_bot_id"], verified_at=connection["verified_at"],
                    is_bot=True, evidence="max_get_me")
                incoming = normalize_message_created(decrypt_receipt_raw(receipt, settings.encryption_key), identity=identity)
            except (MaxContractError, MaxIngressError):
                error = "stored_max_raw_invalid"
            else:
                state, error, message_id = await _project_incoming(session, route, incoming, receipt["id"], now)
        await session.execute(update(mi.raw_receipts).where(mi.raw_receipts.c.tenant_id == tenant_id,
            mi.raw_receipts.c.id == receipt["id"]).values(state=state, error_code=error,
                message_id=message_id, processed_at=now))
        return True


async def _read_body(request):
    raw = bytearray()
    try:
        async with asyncio.timeout(BODY_READ_SECONDS):
            async for chunk in request.stream():
                if len(raw) + len(chunk) > MAX_RAW_BYTES:
                    raise MaxIngressError("max_webhook_body_too_large", 413)
                raw.extend(chunk)
    except TimeoutError:
        raise MaxIngressError("max_webhook_body_timeout", 408) from None
    except ClientDisconnect:
        raise MaxIngressError("max_webhook_body_incomplete", 400) from None
    return bytes(raw)


def router():
    routes = APIRouter(tags=["MAX authenticated raw webhook"])

    @routes.post("/v1/provider-webhooks/max/{tenant_id}/{route_id}", status_code=200)
    async def receive(tenant_id: UUID, route_id: UUID, request: Request):
        settings = request.app.state.settings
        service = getattr(request.app.state, "max_connection_service", None)
        try:
            _require_fixture_runtime(settings, service)
            values = request.headers.getlist(SECRET_HEADER)
            if len(values) != 1:
                raise MaxIngressError("invalid_max_webhook_secret", 401)
            secret = values[0]
            secret_verifier(route_id, secret)  # Reject malformed/oversized headers before SQL.
            # Preliminary auth uses no locks and its transaction ends before
            # reading a possibly slow body. Final auth is repeated under mutex.
            async with tenant_session(request.app.state.engine, tenant_id) as session:
                await _authenticate_route(session, tenant_id, route_id, secret)
            raw = await _read_body(request)
            result = await ingest_raw(request.app.state.engine, settings, service, tenant_id=tenant_id,
                route_id=route_id, secret=secret, raw=raw,
                content_encoding=request.headers.get("Content-Encoding", "identity"))
            if result["state"] == "received":
                raise MaxIngressError("max_ingress_backpressure", 503, retry_after=5)
        except MaxIngressError as exc:
            headers = {"Retry-After": str(exc.retry_after)} if exc.retry_after is not None else None
            raise HTTPException(exc.status_code, exc.code, headers=headers) from None
        except (DBAPIError, DatabasePoolTimeout):
            raise HTTPException(503, "max_ingress_storage_unavailable", headers={"Retry-After": "5"}) from None
        return {"success": True, "synthetic": True}

    return routes
