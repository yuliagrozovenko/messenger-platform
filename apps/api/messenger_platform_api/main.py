import asyncio
import secrets
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import timedelta
from threading import Lock
from typing import Literal
from uuid import UUID, uuid4

from fastapi import Depends, FastAPI, Header, HTTPException, Query, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field, AwareDatetime, field_validator
from sqlalchemy import insert, select, update, text, func
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncSession

from .config import Settings
from .db import make_engine, set_tenant
from . import models as m
from .security import parse_api_key, verify_key, utcnow, encrypt_secret
from .identity import current_user, router as identity_router, assert_identity_role
from .permissions import ROLE_ACTIONS, membership_can
from .destinations import PublicDestination, destination_parts, message_destination_view, send_request_hash
from messenger_common.http import BodyLimitMiddleware


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


class TextContent(StrictModel):
    type: Literal["text"]
    text: str = Field(min_length=1, max_length=4000)

    @field_validator("text")
    @classmethod
    def valid_text(cls, value):
        if "\0" in value:
            raise ValueError("invalid_text")
        try:
            value.encode("utf-8")
        except UnicodeError:
            raise ValueError("invalid_text") from None
        return value


class SendRequest(StrictModel):
    account_id: UUID
    destination: PublicDestination
    content: TextContent
    client_reference: str | None = Field(default=None, max_length=256)
    expires_at: AwareDatetime | None = None
    not_before: AwareDatetime | None = None
    queue_if_offline: bool = False


class EndpointRequest(StrictModel):
    account_id: UUID
    url: str = Field(min_length=1, max_length=2048)


@dataclass
class Auth:
    session: AsyncSession
    tenant_id: UUID
    key_id: UUID | None
    account_ids: list[UUID]
    actions: list[str]
    user_id: UUID | None = None
    role: str | None = None
    all_accounts: bool = False
    mfa_verified: bool = False
    session_id: UUID | None = None
    membership_id: UUID | None = None
    membership_generation: int = 1

    def require(self, action, account_id=None):
        if action not in self.actions:
            raise HTTPException(403, "action_not_allowed")
        if account_id is not None and account_id not in self.account_ids:
            raise HTTPException(404, "not_found")


def message_view(row):
    return {"message_id": str(row["id"]), "operation_id": str(row["operation_id"]) if row["operation_id"] else None,
            "account_id": str(row["account_id"]), "destination": message_destination_view(row),
            "observed_provider_chat_id": row["observed_provider_chat_id"],
            "content": {"type": "text", "text": row["text"]}, "client_reference": row["client_reference"],
            "status": row["status"], "provider_message_id": row["provider_message_id"],
            "error_code": row["error_code"], "expires_at": row["expires_at"].isoformat() if row["expires_at"] else None,
            "created_at": row["created_at"].isoformat(), "direction": row["direction"],
            "source": row["source"], "synthetic": row["synthetic"],
            "conversation_id": str(row["conversation_id"]), "conversation_sequence": row["conversation_sequence"],
            "actor_origin": row["actor_origin"],
            "actor_user_id": str(row["actor_user_id"]) if row["actor_user_id"] else None,
            "actor_membership_id": str(row["actor_membership_id"]) if row["actor_membership_id"] else None,
            "provider_timestamp": row["provider_timestamp"].isoformat() if row["provider_timestamp"] else None}


async def assert_runtime_role(connection):
    row = (await connection.execute(text("SELECT rolsuper, rolbypassrls FROM pg_roles WHERE rolname = current_user"))).one()
    owns = await connection.scalar(text("SELECT count(*) FROM pg_tables WHERE schemaname='public' AND tablename='messages' AND tableowner=current_user"))
    if row.rolsuper or row.rolbypassrls or owns:
        raise RuntimeError("Unsafe database runtime role; migrations and API credentials must be separate")
    from .inbox_storage_runtime import assert_inbox_storage_runtime_role
    await assert_inbox_storage_runtime_role(connection)


async def revalidate_send_access(auth, request, account_id, *, update_key=False):
    """Check current authority after admission/replay lock waits.

    New admission holds account -> key -> membership -> quota. It takes an
    exclusive key lock because updating last_used_at later must not upgrade two
    concurrent shared locks. Replay only reads and holds shared IAM locks.
    Identity has its own role: re-read the original cookie session after the
    tenant-side waits rather than attempting a cross-role session lock.
    """
    auth.require("messages:send", account_id)
    key, membership, user_id = None, None, auth.user_id
    if auth.key_id is not None:
        key = (await auth.session.execute(select(m.api_keys).where(m.api_keys.c.id == auth.key_id)
            .with_for_update(read=not update_key))).mappings().first()
        if not key:
            raise HTTPException(401, "invalid_api_key")
        user_id = key["created_by_user_id"]
    if user_id is not None:
        membership = (await auth.session.execute(select(m.memberships).where(
            m.memberships.c.tenant_id == auth.tenant_id, m.memberships.c.user_id == user_id)
            .with_for_update(read=True))).mappings().first()
        if key is not None and (not membership or membership["revoked_at"]):
            raise HTTPException(401, "invalid_api_key")
        if membership and not membership["all_accounts"] and account_id not in membership["account_ids"]:
            raise HTTPException(404, "not_found")
        if not membership_can(membership, "messages:send", account_id):
            raise HTTPException(403, "action_not_allowed")
    if key is not None:
        if "messages:send" not in key["actions"]:
            raise HTTPException(403, "action_not_allowed")
        if account_id not in key["account_ids"]:
            raise HTTPException(404, "not_found")
    await revalidate_send_deadlines(auth, request, key, membership)
    return key, membership


async def revalidate_send_deadlines(auth, request, key, membership):
    """Final check after each admission barrier, including the quota wait.

    Key/member rows stay locked by revalidate_send_access. Expiry and identity
    can change independently, so use a fresh DB clock and original cookie.
    """
    now = await auth.session.scalar(select(func.clock_timestamp()))
    if key is not None:
        if key["revoked_at"] or key["expires_at"] <= now:
            raise HTTPException(401, "invalid_api_key")
    else:
        user = await current_user(request)
        if user["id"] != auth.user_id or user["session_id"] != auth.session_id:
            raise HTTPException(401, "session_invalid")
        if membership is None:
            raise HTTPException(403, "action_not_allowed")
        if membership["role"] == "owner" and not user["mfa_verified"]:
            raise HTTPException(403, "mfa_required")
        now = await auth.session.scalar(select(func.clock_timestamp()))
    return now


async def synthetic_max_accounts(session, accounts):
    """Stored mock provenance survives an application restart without test DI."""
    from . import connection_models as cm
    identifiers = [row["id"] for row in accounts if row["connector_type"] == "max_bot_api"]
    if not identifiers:
        return set()
    # No synthetic connection/attempt can be mistaken for live support. Keep
    # historical test provenance visible even after cancel/disconnect.
    connected = (await session.execute(select(cm.connections.c.account_id).where(
        cm.connections.c.account_id.in_(identifiers), cm.connections.c.synthetic.is_(True)))).scalars().all()
    attempted = (await session.execute(select(cm.attempts.c.account_id).where(
        cm.attempts.c.account_id.in_(identifiers), cm.attempts.c.synthetic.is_(True)))).scalars().all()
    return set(connected) | set(attempted)


def create_app(settings=None, engine=None, identity_engine=None, *, max_identity_probe=None):
    from .email_test import EMAIL, email_reply_ready, email_test_available, email_test_mailbox
    from .telegram_test import TELEGRAM_BOT, telegram_reply_ready, telegram_test_available
    settings = settings or Settings.from_env()
    media_service = None
    media_process_owner = None
    if settings.media_uploads_enabled:
        if settings.environment not in {"development", "test"}:
            raise ValueError("media_uploads_unqualified_environment")
        if identity_engine is None and not settings.identity_database_url:
            raise ValueError("media_uploads_identity_required")
        from .media_upload_configuration import parse_media_keyring
        from .media_process_owner import parse_media_process_owner
        from .media_uploads import MediaUploadService
        media_process_owner = parse_media_process_owner(settings.media_recovery_domain_id,
            settings.media_process_owner_id, settings.media_process_owner_secret)
        media_service = MediaUploadService(parse_media_keyring(settings.media_key_ring_json),
            process_owner=media_process_owner)
    injected_engine = engine is not None
    engine = engine or make_engine(settings.database_url)
    realtime_engine = engine if injected_engine else make_engine(settings.database_url, pool_size=4, max_overflow=0)
    identity_engine = identity_engine or (make_engine(settings.identity_database_url) if settings.identity_database_url else None)
    from .billing_payment_apply import build_payment_service
    payment_service = build_payment_service(engine, settings)

    @asynccontextmanager
    async def lifespan(app):
        startup_ready = False
        app.state.media_cleanup_healthy = False
        try:
            async with engine.connect() as connection:
                await assert_runtime_role(connection)
                if media_service is not None:
                    try:
                        async with asyncio.timeout(10):
                            if media_process_owner is None:
                                from .media_storage_runtime import assert_media_storage_runtime_role
                                await assert_media_storage_runtime_role(connection)
                            else:
                                from .media_process_runtime import assert_media_process_runtime_role
                                from .media_process_owner import verify_media_process_owner
                                await assert_media_process_runtime_role(connection)
                                await verify_media_process_owner(connection, media_process_owner)
                    except TimeoutError:
                        raise RuntimeError("media_storage_runtime_unsafe" if media_process_owner is None
                            else "media_process_runtime_unsafe") from None
            if identity_engine:
                async with identity_engine.connect() as connection:
                    await assert_identity_role(connection)
            if payment_service:
                await payment_service.initialize()
            startup_ready = True
            app.state.media_cleanup_healthy = True
            yield
        finally:
            # Fence new content attempts before the first shutdown await. An
            # already-running inner middleware handler owns a completion token
            # until it has transferred its permit to exact-lease cleanup.
            if media_service is not None:
                media_service.begin_shutdown()
            app.state.media_cleanup_healthy = False
            drained = media_service is None
            try:
                if media_service is not None:
                    drained = await media_service.drain_cleanup()
            finally:
                quiescent = media_service is None or media_service.cleanup_quiescent
                resources = [engine, realtime_engine, identity_engine]
                if payment_service:
                    # BillingPaymentService.close only disposes these separate
                    # provider/ingress engines. Keep alias checks here so an
                    # injected resource cannot close an engine still in use.
                    resources.extend((payment_service.provider.engine, payment_service.ingress.engine))
                protected = () if quiescent else (engine, identity_engine)
                disposed, disposal_failure = [], None
                for resource in resources:
                    if (resource is None or any(resource is prior for prior in disposed)
                            or any(resource is active for active in protected)):
                        continue
                    disposed.append(resource)
                    try:
                        if quiescent:
                            await resource.dispose()
                        else:
                            # On a failed drain only distinct independent
                            # resources close, each with a finite budget. No
                            # receive/owner/cleanup task is cancelled here.
                            await asyncio.wait_for(resource.dispose(), timeout=1)
                    except Exception as error:
                        disposal_failure = error
                app.state.media_cleanup_healthy = startup_ready and drained and quiescent and disposal_failure is None
                if media_service is not None and (not drained or not quiescent or disposal_failure is not None):
                    # A live owner can still be in identity capture. Preserve
                    # both runtime and identity engines on timeout; process
                    # supervision must treat the failed lifespan as unhealthy.
                    # Historical cleanup failure with true quiescence permits
                    # disposal, but must still fail the shutdown health gate.
                    raise RuntimeError("media_upload_shutdown_incomplete") from None
                if disposal_failure is not None:
                    raise disposal_failure

    app = FastAPI(title="Messenger Platform — synthetic local vertical", version="0.1.0", lifespan=lifespan,
                  description="Local simulator only. HTTP 202 means durably accepted; it never means delivered.")
    app.state.engine, app.state.settings = engine, settings
    app.state.identity_engine = identity_engine
    app.state.inbox_realtime_engine = realtime_engine
    app.state.billing_payment_service = payment_service
    app.state.billing_fake_provider = payment_service.provider if payment_service else None
    app.state.billing_payment_ingress = payment_service.ingress if payment_service else None
    app.state.media_upload_service = media_service
    app.state.media_cleanup_healthy = False
    from .max_connections import MaxConnectionService
    app.state.max_connection_service = MaxConnectionService(engine, settings, identity_probe=max_identity_probe)
    if media_service is None:
        app.add_middleware(BodyLimitMiddleware,max_bytes=65536)
    else:
        from .media_uploads import is_raw_media_upload, router as media_upload_router
        app.add_middleware(BodyLimitMiddleware,max_bytes=65536,unbuffered_request=is_raw_media_upload)
        app.include_router(media_upload_router())
    app.include_router(identity_router())

    @app.middleware("http")
    async def request_metadata(request: Request, call_next):
        request.state.request_id = str(uuid4())
        response = await call_next(request)
        response.headers["X-Request-ID"] = request.state.request_id
        response.headers["Cache-Control"] = "no-store"
        response.headers["X-Content-Type-Options"] = "nosniff"
        return response

    def error(request, status, code, headers=None):
        return JSONResponse(status_code=status, content={"error": {"code": code,
                            "request_id": getattr(request.state, "request_id", "")}}, headers=headers)

    @app.exception_handler(HTTPException)
    async def http_error(request, exc):
        return error(request, exc.status_code, exc.detail, exc.headers)

    @app.exception_handler(RequestValidationError)
    async def validation_error(request, exc):
        unsupported = any(e["loc"] == ("body", "content", "type") and e["type"] == "literal_error" for e in exc.errors())
        return error(request, 422, "capability_not_supported" if unsupported else "invalid_request")

    @app.exception_handler(DBAPIError)
    async def storage_error(request, exc):
        return error(request, 503, "storage_unavailable", {"Retry-After": "5"})

    async def authenticate(request: Request, authorization: str | None = Header(default=None)):
        if authorization is None:
            user = await current_user(request)
            try:
                tenant_id = UUID(request.headers.get("x-workspace-id", ""))
            except ValueError:
                raise HTTPException(400, "workspace_required") from None
            async with AsyncSession(engine) as session:
                await set_tenant(session, tenant_id)
                member = (await session.execute(select(m.memberships).where(m.memberships.c.tenant_id==tenant_id,
                    m.memberships.c.user_id==user["id"],
                    m.memberships.c.revoked_at.is_(None)))).mappings().first()
                if not member:
                    raise HTTPException(404,"not_found")
                if member["role"]=="owner" and not user["mfa_verified"]:
                    raise HTTPException(403,"mfa_required")
                account_ids = list((await session.execute(select(m.accounts.c.id))).scalars()) if member["all_accounts"] else member["account_ids"]
                yield Auth(session,tenant_id,None,account_ids,list(ROLE_ACTIONS.get(member["role"],set())),user["id"],member["role"],member["all_accounts"],user["mfa_verified"],session_id=user["session_id"],membership_id=member["id"],membership_generation=member["access_generation"])
            return
        if not authorization or not authorization.startswith("Bearer ") or len(authorization) > 256:
            raise HTTPException(401, "invalid_api_key")
        token = authorization[7:]
        try:
            tenant_id, key_id = parse_api_key(token)
        except ValueError:
            raise HTTPException(401, "invalid_api_key") from None
        async with AsyncSession(engine) as session:
            await set_tenant(session, tenant_id)
            key = (await session.execute(select(m.api_keys).where(m.api_keys.c.id == key_id))).mappings().first()
            if key is None or not verify_key(token, key["verifier"]) or key["revoked_at"] or key["expires_at"] <= utcnow():
                raise HTTPException(401, "invalid_api_key")
            member = None
            if key["created_by_user_id"]:
                member=(await session.execute(select(m.memberships).where(m.memberships.c.tenant_id==tenant_id,
                    m.memberships.c.user_id==key["created_by_user_id"]))).mappings().first()
                if not member or member["revoked_at"]:
                    raise HTTPException(401,"invalid_api_key")
                actions=list(set(key["actions"]) & ROLE_ACTIONS.get(member["role"],set()))
                account_ids=key["account_ids"] if member["all_accounts"] else list(set(key["account_ids"]) & set(member["account_ids"]))
            else:
                actions,account_ids=key["actions"],key["account_ids"]
            yield Auth(session, tenant_id, key_id, account_ids, actions, key["created_by_user_id"],
                role=member["role"] if member else None, membership_id=member["id"] if member else None)
            # Read-only handlers roll back as the session closes. Mutations explicitly
            # commit before returning, so an accepted response cannot precede commit.

    @app.get("/health/live")
    async def live():
        return {"status": "alive", "mode": "simulator"}

    @app.get("/health/ready")
    async def ready():
        try:
            async with engine.connect() as connection:
                await assert_runtime_role(connection)
                await connection.execute(select(func.count()).select_from(m.messages))
            if identity_engine:
                async with identity_engine.connect() as connection:
                    await assert_identity_role(connection)
        except Exception:
            raise HTTPException(503, "not_ready") from None
        return {"status": "ready", "mode": "simulator"}

    @app.get("/v1/accounts")
    async def list_accounts(auth: Auth = Depends(authenticate)):
        auth.require("accounts:read")
        rows = (await auth.session.execute(select(m.accounts).where(m.accounts.c.id.in_(auth.account_ids)))).mappings().all()
        synthetic_max = await synthetic_max_accounts(auth.session, rows)
        from .web_chat import web_chat_synthetic
        return {"items": [{"id": str(r["id"]), "name": r["name"], "connector_type": r["connector_type"],
                           "status": r["status"], "synthetic": r["connector_type"] in {"simulator", TELEGRAM_BOT, EMAIL} or r["id"] in synthetic_max
                           or (r["connector_type"] == "web_chat" and web_chat_synthetic(settings)),
                           **({"test_mailbox": email_test_mailbox(r["id"])} if r["connector_type"] == EMAIL else {})} for r in rows],
                **({"telegram_test_available": True} if telegram_test_available(settings) else {}),
                **({"email_test_available": True} if email_test_available(settings) else {})}

    @app.get("/v1/accounts/{account_id}/capabilities")
    async def capabilities(account_id: UUID, auth: Auth = Depends(authenticate)):
        auth.require("accounts:read", account_id)
        account = (await auth.session.execute(select(m.accounts).where(m.accounts.c.id == account_id))).mappings().first()
        if not account:
            raise HTTPException(404, "not_found")
        if account["connector_type"]!="simulator":
            from messenger_contracts.capabilities import capabilities_for
            from messenger_contracts.models import ConnectorType
            result = {"account_id": str(account_id), **capabilities_for(ConnectorType(account["connector_type"]),
                telegram_test=telegram_test_available(settings), email_test=email_test_available(settings)).model_dump(mode="json")}
            if account["connector_type"] in {TELEGRAM_BOT, EMAIL}:
                result["test_only"] = True
            if account["connector_type"] == EMAIL:
                result["test_mailbox"] = email_test_mailbox(account_id)
            if account["connector_type"] == "web_chat":
                from .web_chat import web_chat_synthetic
                result["synthetic"] = web_chat_synthetic(settings)
            if account_id in await synthetic_max_accounts(auth.session, [account]):
                result.update(synthetic=True, test_only=True)
            return result
        return {"account_id": str(account_id), "connector_type": "simulator", "synthetic": True,
                "send_text": "supported", "receive_text": "unsupported", "media": "unsupported",
                "delivery_receipts": "unsupported", "read_receipts": "unsupported"}

    async def send(body, request, idempotency_key, auth, *, expected_control_version=None, conversation_id=None):
        from .inbox import ensure_conversation, send_policy_error
        from .billing_entitlements import lock_subscription, require_account_allocation, require_subscription_policy
        from .billing_usage import reserve_send
        from .outbound_queue import enqueue_outbound
        auth.require("messages:send", body.account_id)
        account = (await auth.session.execute(select(m.accounts).where(m.accounts.c.id == body.account_id))).mappings().first()
        if account is None:
            raise HTTPException(404, "not_found")
        request_hash = send_request_hash(body, 2)
        await auth.session.execute(text("SELECT pg_advisory_xact_lock(hashtextextended(:scope, 0))"),
            {"scope": f"{auth.tenant_id}:{body.account_id}:send:{idempotency_key}"})
        existing = (await auth.session.execute(select(m.messages).where(m.messages.c.account_id == body.account_id,
            m.messages.c.idempotency_key == idempotency_key))).mappings().first()
        if existing:
            await revalidate_send_access(auth, request, body.account_id)
            if existing["request_hash"] != send_request_hash(body, existing["request_hash_version"]):
                raise HTTPException(409, "idempotency_conflict")
            if existing["idempotency_expires_at"] <= utcnow():
                raise HTTPException(409, "idempotency_key_expired")
            if conversation_id is not None and (existing["conversation_id"] != conversation_id or
                    existing["conversation_control_version"] != expected_control_version):
                raise HTTPException(409, "idempotency_conflict")
            return message_view(existing)
        # Lock the account before quota, matching worker/receipt finalization.
        # SQLAlchemy key_share=True without read=True emits FOR NO KEY UPDATE:
        # an exclusive account mutex compatible with FK KEY SHARE checks.
        # Admission creates new child rows; it never locks existing outbox/message
        # rows after quota. Preserve replay-before-readiness semantics above.
        account = (await auth.session.execute(select(m.accounts).where(m.accounts.c.id == body.account_id)
            .with_for_update(key_share=True))).mappings().first()
        if account is None:
            raise HTTPException(404, "not_found")
        now = utcnow()
        expires_at = body.expires_at or now + timedelta(seconds=settings.default_ttl_seconds)
        not_before = body.not_before or now
        if expires_at <= now or expires_at > now + timedelta(seconds=settings.max_ttl_seconds) or not_before >= expires_at:
            raise HTTPException(422, "invalid_message_lifetime")
        destination_kind, destination_id = destination_parts(body.destination)
        synthetic = True
        if account["connector_type"] == "web_chat":
            from .web_chat import web_chat_synthetic, web_chat_target_available
            if not await web_chat_target_available(auth.session, account, destination_kind, destination_id):
                raise HTTPException(409, "web_chat_visitor_unavailable")
            synthetic = web_chat_synthetic(settings)
        conversation = await ensure_conversation(auth.session, tenant_id=auth.tenant_id,
            account_id=body.account_id, destination_kind=destination_kind,
            destination_id=destination_id, synthetic=synthetic)
        if conversation_id is not None and conversation["id"] != conversation_id:
            raise HTTPException(404, "not_found")
        connection = None
        if account["connector_type"] == "simulator":
            if destination_kind != "chat":
                raise HTTPException(409, "capability_not_supported")
            if account["status"] != "connected" and not body.queue_if_offline:
                raise HTTPException(409, "account_not_ready")
        elif account["connector_type"] == TELEGRAM_BOT:
            from messenger_contracts.telegram import TelegramContractError, send_message_body
            if not telegram_test_available(settings):
                raise HTTPException(409, "capability_not_supported")
            if account["status"] != "connected":
                raise HTTPException(409, "account_not_ready")
            if not telegram_reply_ready(account["status"], conversation, settings):
                raise HTTPException(409, "telegram_chat_unavailable")
            try:
                send_message_body(destination_id, body.content.text)
            except TelegramContractError as error:
                raise HTTPException(422, str(error)) from None
        elif account["connector_type"] == EMAIL:
            from messenger_contracts.email_text import EmailContractError, plain_text
            if not email_test_available(settings):
                raise HTTPException(409, "capability_not_supported")
            if account["status"] != "connected":
                raise HTTPException(409, "account_not_ready")
            if not email_reply_ready(account["status"], conversation, settings):
                raise HTTPException(409, "email_thread_unavailable")
            try:
                plain_text(body.content.text)
            except EmailContractError as error:
                raise HTTPException(422, str(error)) from None
        elif account["connector_type"] == "max_bot_api" and app.state.max_connection_service.synthetic_enabled:
            from messenger_connector_max.text_transport import UserDestination, ChatDestination
            from messenger_connector_max.provider_payload import MaxContractError
            from .max_connections import connection_ready
            try:
                (UserDestination if destination_kind == "user" else ChatDestination)(destination_id)
            except MaxContractError:
                raise HTTPException(422, "invalid_destination_identifier") from None
            connection = await connection_ready(auth.session, account, allow_synthetic=True)
            if connection is None:
                raise HTTPException(409, "account_not_ready")
        elif account["connector_type"] != "web_chat":
            raise HTTPException(409, "capability_not_supported")
        key, membership = await revalidate_send_access(auth, request, body.account_id, update_key=True)
        policy_error = send_policy_error(conversation,
            actor_origin="operator" if auth.key_id is None else "integration",
            membership_id=membership["id"] if membership else None,
            expected_version=expected_control_version,
            role=membership["role"] if membership else None)
        if policy_error:
            raise HTTPException(409, policy_error)
        from .inbox_realtime import append_refresh, prepare_stream
        realtime = await prepare_stream(auth.session, auth.tenant_id, body.account_id, synthetic=synthetic)
        subscription, period, _ = await lock_subscription(auth.session, auth.tenant_id)
        # Subscription/period locks can wait after IAM; recheck the original
        # cookie/key deadline before a new entitlement or quota reservation.
        now = await revalidate_send_deadlines(auth, request, key, membership)
        await require_account_allocation(auth.session, subscription, body.account_id, now, period=period)
        # PostgreSQL rechecks the condition after a concurrent row update. Keep
        # quota admission and reservation atomic, in the same transaction as the
        # command/outbox/ledger; any later failure rolls the reservation back.
        reservation = await reserve_send(auth.session, subscription, period)
        # Quota is shared across accounts and can block after IAM locks. Revoked
        # cookies and expired keys must fail even if the updated quota is full.
        # Raising here rolls back any reservation made by the UPDATE.
        now = await revalidate_send_deadlines(auth, request, key, membership)
        expires_at = body.expires_at or now + timedelta(seconds=settings.default_ttl_seconds)
        not_before = body.not_before or now
        if expires_at <= now or expires_at > now + timedelta(seconds=settings.max_ttl_seconds) or not_before >= expires_at:
            raise HTTPException(422, "invalid_message_lifetime")
        billing_error = require_subscription_policy(subscription, period, now)
        if billing_error:
            raise HTTPException(409, billing_error)
        if not reservation:
            raise HTTPException(429, "send_quota_exceeded", headers={"Retry-After": "60"})
        message_id, operation_id = uuid4(), uuid4()
        values = dict(id=message_id, tenant_id=auth.tenant_id, account_id=body.account_id, api_key_id=auth.key_id,
            actor_user_id=auth.user_id, actor_origin="operator" if auth.key_id is None else "integration",
            actor_membership_id=membership["id"] if auth.key_id is None and membership else None,
            conversation_control_version=conversation["control_version"] if auth.key_id is None else None,
            operation_id=operation_id, idempotency_key=idempotency_key, request_hash=request_hash,
            request_hash_version=2, idempotency_expires_at=now + timedelta(days=7),
            chat_id=destination_id if destination_kind == "chat" else None,
            destination_kind=destination_kind, destination_id=destination_id, synthetic=synthetic,
            text=body.content.text, client_reference=body.client_reference, status="queued",
            expires_at=expires_at, not_before=not_before)
        row = await enqueue_outbound(auth.session, conversation, values, period["id"],
            connection_id=connection["id"] if connection is not None else None,
            generation=account["generation"] if connection is not None or account["connector_type"] in {TELEGRAM_BOT, EMAIL} else None)
        if auth.key_id:
            await auth.session.execute(update(m.api_keys).where(m.api_keys.c.id==auth.key_id).values(last_used_at=now))
        await append_refresh(auth.session, realtime, ("list", "thread", "attention"))
        now = await revalidate_send_deadlines(auth, request, key, membership)
        if expires_at <= now:
            raise HTTPException(422, "invalid_message_lifetime")
        billing_error = require_subscription_policy(subscription, period, now)
        if billing_error:
            raise HTTPException(409, billing_error)
        await auth.session.commit()
        return message_view(row)

    @app.post("/v1/messages", status_code=202)
    async def send_route(body: SendRequest, request: Request,
                   idempotency_key: str = Header(alias="Idempotency-Key", min_length=1, max_length=128),
                   auth: Auth = Depends(authenticate)):
        return await send(body, request, idempotency_key, auth)

    @app.get("/v1/messages")
    async def list_messages(account_id: UUID, request: Request, before: AwareDatetime | None = None,
                            limit: int = Query(default=50, ge=1, le=100), auth: Auth = Depends(authenticate)):
        from .inbox import revalidate_read, read_deadlines
        key, member = await revalidate_read(auth, request, account_id)
        query = select(m.messages).where(m.messages.c.account_id == account_id)
        if before:
            query = query.where(m.messages.c.created_at < before)
        rows = list((await auth.session.execute(query.order_by(m.messages.c.created_at.desc()).limit(limit))).mappings())
        await read_deadlines(auth, request, key, member)
        return {"items": [message_view(r) for r in rows], "next_before": rows[-1]["created_at"].isoformat() if len(rows) == limit else None}

    @app.get("/v1/messages/{message_id}")
    async def get_message(message_id: UUID, request: Request, auth: Auth = Depends(authenticate)):
        from .inbox import revalidate_read, read_deadlines
        key, member = await revalidate_read(auth, request)
        row = (await auth.session.execute(select(m.messages).where(m.messages.c.id == message_id,
                           m.messages.c.account_id.in_(auth.account_ids)))).mappings().first()
        if row is None:
            raise HTTPException(404, "not_found")
        await read_deadlines(auth, request, key, member)
        return message_view(row)

    @app.get("/v1/events")
    async def list_events(account_id: UUID, request: Request, after: int = Query(default=0, ge=0, le=2**63-1),
                          limit: int = Query(default=50, ge=1, le=100), auth: Auth = Depends(authenticate)):
        from .inbox import revalidate_read, read_deadlines
        key, member = await revalidate_read(auth, request, account_id, action="events:read")
        rows = list((await auth.session.execute(select(m.events).where(m.events.c.account_id == account_id,
            m.events.c.sequence > after).order_by(m.events.c.sequence).limit(limit))).mappings())
        await read_deadlines(auth, request, key, member)
        return {"items": [r["body"] for r in rows], "next_after": rows[-1]["sequence"] if rows else after}

    @app.get("/v1/usage")
    async def get_usage(request: Request, auth: Auth = Depends(authenticate)):
        from .billing_usage import current_usage
        from .inbox import revalidate_read, read_deadlines
        key, member = await revalidate_read(auth, request, action="usage:read")
        result = await current_usage(auth.session, auth.tenant_id)
        await read_deadlines(auth, request, key, member)
        return {**result, "billing_mode": "synthetic_non_monetary"}

    @app.post("/v1/webhook-endpoints", status_code=201)
    async def add_webhook(body: EndpointRequest, auth: Auth = Depends(authenticate)):
        auth.require("webhooks:write", body.account_id)
        if not await auth.session.scalar(select(m.accounts.c.id).where(m.accounts.c.id == body.account_id)):
            raise HTTPException(404, "not_found")
        try:
            from .webhook_policy import classify_endpoint
            transport_mode, verification_state = classify_endpoint(body.url, settings)
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from None
        if not settings.encryption_key:
            raise HTTPException(503, "webhook_encryption_not_configured")
        endpoint_id, secret = uuid4(), secrets.token_urlsafe(32)
        await auth.session.execute(insert(m.webhook_endpoints).values(id=endpoint_id, tenant_id=auth.tenant_id,
            account_id=body.account_id, url=body.url, secret_ciphertext=encrypt_secret(secret, settings.encryption_key),
            transport_mode=transport_mode, verification_state=verification_state))
        await auth.session.execute(insert(m.audit).values(id=uuid4(), tenant_id=auth.tenant_id,
            actor_key_id=auth.key_id, actor_user_id=auth.user_id, action="webhook.created", object_id=endpoint_id))
        await auth.session.commit()
        return {"id": str(endpoint_id), "secret": secret, "secret_version": 1,
                "mode": "development_loopback_only" if transport_mode == "development_loopback" else "public_https",
                "transport_mode": transport_mode, "verification_state": verification_state, "schema_version": "v1"}

    @app.get("/v1/webhook-deliveries")
    async def list_deliveries(account_id: UUID, auth: Auth = Depends(authenticate)):
        auth.require("webhooks:read", account_id)
        rows = (await auth.session.execute(select(m.deliveries).where(m.deliveries.c.account_id == account_id)
            .order_by(m.deliveries.c.created_at.desc()).limit(100))).mappings()
        from .webhook_management import delivery_view
        return {"items": [delivery_view(r) for r in rows]}

    @app.delete("/v1/api-keys/current", status_code=204)
    async def revoke_self(auth: Auth = Depends(authenticate)):
        if auth.key_id is None:
            raise HTTPException(400,"api_key_required")
        await auth.session.execute(update(m.api_keys).where(m.api_keys.c.id == auth.key_id).values(revoked_at=utcnow()))
        await auth.session.execute(insert(m.audit).values(id=uuid4(), tenant_id=auth.tenant_id,
            actor_key_id=auth.key_id, actor_user_id=auth.user_id, action="api_key.revoked", object_id=auth.key_id))
        await auth.session.commit()

    from .management import router as management_router
    from .invitations import router as invitation_router
    from .webhook_management import router as webhook_router
    from .webhook_verification import router as webhook_verification_router
    from .max_connections import router as max_connection_router
    from .max_raw_ingress import router as max_ingress_router
    from .inbox import router as inbox_router
    from .inbox_control import router as inbox_control_router
    from .billing import router as billing_router
    from .billing_checkout import router as checkout_router
    from .billing_refunds import router as refunds_router
    from .billing_payment_ingress import router as payment_ingress_router
    app.include_router(invitation_router(authenticate))
    app.include_router(webhook_router(authenticate))
    app.include_router(webhook_verification_router(authenticate))
    app.include_router(max_connection_router(authenticate))
    app.include_router(max_ingress_router())
    app.include_router(inbox_router(authenticate, send))
    app.include_router(inbox_control_router(authenticate))
    from .inbox_notes import router as inbox_notes_router
    from .inbox_catalog import router as inbox_catalog_router
    from .inbox_search import router as inbox_search_router
    from .inbox_collaboration_core import router as inbox_resources_router
    from .inbox_attention import router as inbox_attention_router
    from .inbox_views import router as inbox_views_router
    from .inbox_follow_mail import router as inbox_follow_mail_router
    from .inbox_contact_profiles import router as inbox_contact_profiles_router
    from .inbox_contact_segments import router as inbox_contact_segments_router
    from .inbox_contact_consent import router as inbox_contact_consent_router
    from .inbox_campaigns import router as inbox_campaigns_router
    from .inbox_contact_history import router as inbox_contact_history_router
    from .inbox_merges import router as inbox_merges_router
    from .inbox_transfers import router as inbox_transfers_router
    from .inbox_teams import router as inbox_teams_router
    from .inbox_auto_routing import router as inbox_auto_routing_router
    from .inbox_calendar import router as inbox_calendar_router
    from .inbox_sla import router as inbox_sla_router
    from .inbox_escalations import router as inbox_escalations_router
    from .inbox_rules import router as inbox_rules_router
    from .inbox_reports import router as inbox_reports_router
    from .inbox_reply_suggestions import router as inbox_reply_suggestions_router
    from .inbox_auto_reply import router as inbox_auto_reply_router
    from .web_chat import router as web_chat_router
    from .web_chat_feedback import router as web_chat_feedback_router
    from .help_articles import router as help_articles_router
    from .inbox_priorities import router as inbox_priorities_router
    from .inbox_snoozes import router as inbox_snoozes_router
    app.include_router(inbox_notes_router(authenticate))
    app.include_router(inbox_catalog_router(authenticate))
    app.include_router(inbox_search_router(authenticate))
    app.include_router(inbox_resources_router(authenticate))
    app.include_router(inbox_attention_router(authenticate))
    app.include_router(inbox_views_router(authenticate))
    app.include_router(inbox_follow_mail_router(authenticate))
    app.include_router(inbox_contact_profiles_router(authenticate))
    app.include_router(inbox_contact_segments_router(authenticate))
    app.include_router(inbox_contact_consent_router(authenticate))
    app.include_router(inbox_campaigns_router(authenticate))
    app.include_router(inbox_contact_history_router(authenticate))
    app.include_router(inbox_merges_router(authenticate))
    app.include_router(inbox_transfers_router(authenticate))
    app.include_router(inbox_teams_router(authenticate))
    app.include_router(inbox_auto_routing_router(authenticate))
    app.include_router(inbox_calendar_router(authenticate))
    app.include_router(inbox_sla_router(authenticate))
    app.include_router(inbox_escalations_router(authenticate))
    app.include_router(inbox_rules_router(authenticate))
    app.include_router(inbox_reports_router(authenticate))
    app.include_router(inbox_reply_suggestions_router(authenticate))
    app.include_router(inbox_auto_reply_router(authenticate))
    app.include_router(web_chat_router(authenticate))
    app.include_router(web_chat_feedback_router(authenticate))
    app.include_router(help_articles_router(authenticate))
    app.include_router(inbox_priorities_router(authenticate))
    app.include_router(inbox_snoozes_router(authenticate))
    from .inbox_realtime import router as inbox_realtime_router
    app.include_router(inbox_realtime_router())
    # Fixed private account subroutes precede the management operation wildcard.
    app.include_router(management_router(authenticate))
    app.include_router(billing_router(authenticate))
    app.include_router(checkout_router(authenticate, fake_enabled=payment_service is not None))
    app.include_router(refunds_router(authenticate, fake_enabled=payment_service is not None))
    if payment_service is not None:
        app.include_router(payment_ingress_router())
    return app


_default_app_lock = Lock()
_default_app_missing = object()


def __getattr__(name):
    # Preserve main:app while allowing a supervised child to import the factory
    # and supply its private, committed incarnation before allocating any app.
    if name != "app":
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    with _default_app_lock:
        application = globals().get("app", _default_app_missing)
        if application is _default_app_missing:
            application = create_app()
            globals()["app"] = application
        return application
