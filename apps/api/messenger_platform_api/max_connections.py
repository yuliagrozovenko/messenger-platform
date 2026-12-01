"""Durable MAX identity onboarding with explicit mock-only dependency injection."""
from dataclasses import dataclass
from datetime import timedelta
import json
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends, HTTPException, Request
import httpx
from pydantic import BaseModel, ConfigDict, Field, SecretStr
from sqlalchemy import delete, func, insert, select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert

from messenger_connector_max.bot_api import MaxBotIdentityClient, IdentityVerificationError
from messenger_contracts import ConnectorType, ProviderIdentity
from . import models as m, connection_models as cm
from .db import tenant_session
from .identity import current_user
from .permissions import membership_can
from .security import decrypt_secret, encrypt_secret
from .billing_entitlements import (activate_account_slot, lock_subscription,
    require_subscription, reserve_account_slot)
from . import billing_models as bm

ATTEMPT_TTL_SECONDS = 300
PROBE_LEASE_SECONDS = 30
CONTRACT_VERSION = "max-bot-v1"
VERIFICATION_SOURCE = "mock_max_get_me"


@dataclass(frozen=True)
class ConnectionActor:
    tenant_id: UUID
    user_id: UUID
    session_id: UUID


def validate_test_identity_probe(settings, probe):
    if probe is None:
        return None
    if (settings.environment not in ("test", "development") or type(probe) is not MaxBotIdentityClient
            or type(probe._transport) is not httpx.MockTransport):
        raise ValueError("max_test_probe_invalid")
    return probe


def _valid_token(token):
    if (type(token) is not str or not token or len(token) > 4096
            or any(not 33 <= ord(character) <= 126 for character in token)):
        raise ValueError("max_token_invalid")
    return token


def _secret_context(row, entity):
    result = {"entity": entity, "tenant_id": str(row["tenant_id"]), "account_id": str(row["account_id"]),
        "id": str(row["id"]), "generation": row["generation"], "synthetic": True}
    if entity == "max_bot_connection_v1":
        result.update(provider_bot_id=row["provider_bot_id"], contract_version=row["contract_version"],
            verification_source=row["verification_source"])
    return result


def _encrypt_token(row, token, key, entity):
    return encrypt_secret(json.dumps({"context": _secret_context(row, entity), "token": _valid_token(token)},
        sort_keys=True, separators=(",", ":")), key)


def _decrypt_token(row, key, entity):
    try:
        raw = decrypt_secret(row["token_ciphertext"], key)
        if len(raw.encode()) > 16384:
            raise ValueError
        payload = json.loads(raw)
        if set(payload) != {"context", "token"} or payload["context"] != _secret_context(row, entity):
            raise ValueError
        return SecretStr(_valid_token(payload["token"]))
    except Exception:
        raise ValueError("connection_secret_invalid") from None


def decrypt_connection_token(row, key):
    if (row.get("synthetic") is not True or row.get("verification_source") != VERIFICATION_SOURCE
            or row.get("contract_version") != CONTRACT_VERSION):
        raise ValueError("connection_secret_invalid")
    return _decrypt_token(row, key, "max_bot_connection_v1")


async def connection_ready(session, account, *, allow_synthetic=False):
    if (not allow_synthetic or account["connector_type"] != "max_bot_api" or account["status"] != "test_connected"):
        return None
    return (await session.execute(select(cm.connections).where(
        cm.connections.c.tenant_id == account["tenant_id"], cm.connections.c.account_id == account["id"],
        cm.connections.c.generation == account["generation"], cm.connections.c.state == "ready",
        cm.connections.c.synthetic.is_(True), cm.connections.c.verification_source == VERIFICATION_SOURCE,
        cm.connections.c.contract_version == CONTRACT_VERSION, cm.connections.c.token_ciphertext.is_not(None)))).mappings().first()


def attempt_view(row):
    return {"attempt_id": str(row["id"]), "account_id": str(row["account_id"]), "generation": row["generation"],
        "state": row["state"], "expires_at": row["expires_at"].isoformat(), "error_code": row["error_code"],
        "synthetic": True, "test_only": True}


def connection_view(row):
    return {"connection_id": str(row["id"]), "account_id": str(row["account_id"]), "generation": row["generation"],
        "state": row["state"], "provider_bot_id": row["provider_bot_id"], "synthetic": True, "test_only": True,
        "verification_source": row["verification_source"], "contract_version": row["contract_version"],
        "verified_at": row["verified_at"].isoformat()}


def _terminal(state, now, code=None):
    return {"state": state, "token_ciphertext": None, "claim_id": None, "claim_expires_at": None,
        "finished_at": now, "error_code": code}


class MaxConnectionService:
    def __init__(self, engine, settings, identity_probe=None, *, verified_hook=None):
        self.engine, self.settings = engine, settings
        self.identity_probe = validate_test_identity_probe(settings, identity_probe)
        self.verified_hook = verified_hook

    @property
    def synthetic_enabled(self):
        if self.identity_probe is None:
            return False
        try:
            validate_test_identity_probe(self.settings, self.identity_probe)
        except ValueError:
            return False
        return True

    def require_enabled(self):
        if not self.synthetic_enabled:
            raise HTTPException(409, "connector_disabled")
        validate_test_identity_probe(self.settings, self.identity_probe)
        if not self.settings.encryption_key:
            raise HTTPException(503, "connection_encryption_not_configured")

    async def _authorize(self, session, request, actor, account_id, *, action="accounts:connect"):
        # Same workspace barrier as membership revocation, before account locks.
        await session.execute(select(m.workspaces.c.id).where(m.workspaces.c.id == actor.tenant_id)
            .with_for_update(key_share=True))
        member = (await session.execute(select(m.memberships).where(
            m.memberships.c.tenant_id == actor.tenant_id, m.memberships.c.user_id == actor.user_id))).mappings().first()
        if not membership_can(member, action, account_id):
            raise HTTPException(404, "not_found")
        account = (await session.execute(select(m.accounts).where(
            m.accounts.c.tenant_id == actor.tenant_id, m.accounts.c.id == account_id).with_for_update())).mappings().first()
        if not account:
            raise HTTPException(404, "not_found")
        # Both locks may have waited. The original session must still be valid
        # when the durable mutation is about to run, including after GET/me.
        user = await current_user(request)
        if user["id"] != actor.user_id or user["session_id"] != actor.session_id:
            raise HTTPException(401, "session_invalid")
        if not user["mfa_verified"]:
            raise HTTPException(403, "mfa_required")
        if account["connector_type"] != "max_bot_api":
            raise HTTPException(409, "capability_not_supported")
        if account["status"] in ("deleted", "deleting", "suspended"):
            raise HTTPException(409, "account_state_conflict")
        return account

    async def _audit(self, session, actor, action, object_id):
        await session.execute(insert(m.audit).values(id=uuid4(), tenant_id=actor.tenant_id,
            actor_user_id=actor.user_id, action=action, object_id=object_id))

    async def _inbox_refresh(self, session, request, actor, account_id):
        # Lifecycle holds the exclusive account mutex already; shared-only
        # stream preparation cannot contend with another account's stream.
        from .inbox_realtime import append_refresh, prepare_stream
        realtime = await prepare_stream(session, actor.tenant_id, account_id, synthetic=True)
        await append_refresh(session, realtime, ("list", "thread", "attention", "presence"))
        user = await current_user(request)
        if user["id"] != actor.user_id or user["session_id"] != actor.session_id:
            raise HTTPException(401, "session_invalid")
        if not user["mfa_verified"]:
            raise HTTPException(403, "mfa_required")

    async def _billing(self, session, request, actor):
        subscription, period, _ = await lock_subscription(session, actor.tenant_id)
        # Workspace/account locks were acquired before billing. The original
        # identity must survive the new wait; no cross-role session lock is held.
        user = await current_user(request)
        if user["id"] != actor.user_id or user["session_id"] != actor.session_id:
            raise HTTPException(401, "session_invalid")
        if not user["mfa_verified"]:
            raise HTTPException(403, "mfa_required")
        now = await session.scalar(select(func.clock_timestamp()))
        return subscription, period, now

    async def _release_reserved_slot(self, session, request, actor, account_id):
        subscription, _, now = await self._billing(session, request, actor)
        # An unsuccessful reconnect retains an existing allocation. Only a new
        # unverified connection's reservation can be released by this path.
        await session.execute(update(bm.account_allocations).where(
            bm.account_allocations.c.tenant_id == subscription["tenant_id"],
            bm.account_allocations.c.account_id == account_id,
            bm.account_allocations.c.state == "reserved")
            .values(state="released", reservation_expires_at=None, released_at=now))

    async def _attempt(self, session, actor, account_id, attempt_id):
        row = (await session.execute(select(cm.attempts).where(cm.attempts.c.tenant_id == actor.tenant_id,
            cm.attempts.c.account_id == account_id, cm.attempts.c.id == attempt_id).with_for_update())).mappings().first()
        if not row or row["actor_user_id"] != actor.user_id or row["actor_session_id"] != actor.session_id:
            raise HTTPException(404, "not_found")
        return row

    async def _expire(self, session, request, actor, account, row, now):
        values = _terminal("expired", now, "connection_attempt_expired")
        await session.execute(update(cm.attempts).where(cm.attempts.c.id == row["id"]).values(**values))
        if account["generation"] == row["generation"] and account["status"] == "connecting":
            await session.execute(update(m.accounts).where(m.accounts.c.id == account["id"])
                .values(status="disconnected", generation=account["generation"]+1))
        await self._audit(session, actor, "max.connection_attempt_expired", row["id"])
        await self._release_reserved_slot(session, request, actor, account["id"])
        await self._inbox_refresh(session, request, actor, account["id"])
        return {**row, **values}

    async def start(self, request, actor, account_id, token):
        self.require_enabled()
        try:
            supplied = _valid_token(token.get_secret_value())
        except (ValueError, AttributeError):
            raise HTTPException(422, "invalid_request") from None
        async with tenant_session(self.engine, actor.tenant_id) as session:
            account = await self._authorize(session, request, actor, account_id)
            now = await session.scalar(select(func.clock_timestamp()))
            await session.execute(update(cm.attempts).where(cm.attempts.c.account_id == account_id,
                cm.attempts.c.state.in_(("pending", "verifying"))).values(**_terminal("cancelled", now, "attempt_superseded")))
            await session.execute(update(cm.connections).where(cm.connections.c.account_id == account_id,
                cm.connections.c.state == "ready").values(state="superseded", token_ciphertext=None))
            subscription, period, now = await self._billing(session, request, actor)
            require_subscription(subscription, period, now)
            await reserve_account_slot(session, subscription, account_id, now)
            row = dict(id=uuid4(), tenant_id=actor.tenant_id, account_id=account_id, generation=account["generation"]+1,
                actor_user_id=actor.user_id, actor_session_id=actor.session_id, state="pending", synthetic=True,
                expires_at=now+timedelta(seconds=ATTEMPT_TTL_SECONDS), error_code=None)
            row["token_ciphertext"] = _encrypt_token(row, supplied, self.settings.encryption_key, "max_bot_attempt_v1")
            await session.execute(insert(cm.attempts).values(**row))
            await session.execute(update(m.accounts).where(m.accounts.c.id == account_id)
                .values(status="connecting", generation=row["generation"]))
            await self._audit(session, actor, "max.connection_attempt_started", row["id"])
            await self._inbox_refresh(session, request, actor, account_id)
            _, _, now = await self._billing(session, request, actor)
            require_subscription(subscription, period, now)
        return attempt_view(row)

    async def _stage_probe(self, request, actor, account_id, attempt_id):
        async with tenant_session(self.engine, actor.tenant_id) as session:
            account = await self._authorize(session, request, actor, account_id)
            attempt = await self._attempt(session, actor, account_id, attempt_id)
            now = await session.scalar(select(func.clock_timestamp()))
            if attempt["state"] == "succeeded":
                connection = await connection_ready(session, account, allow_synthetic=True)
                if connection and connection["attempt_id"] == attempt_id:
                    return {"done": connection_view(connection)}
            if attempt["state"] not in ("pending", "verifying"):
                raise HTTPException(409, "connection_attempt_inactive")
            if attempt["expires_at"] <= now:
                await self._expire(session, request, actor, account, attempt, now)
                return {"error": "connection_attempt_expired"}
            if attempt["generation"] != account["generation"] or account["status"] != "connecting":
                await session.execute(update(cm.attempts).where(cm.attempts.c.id == attempt_id)
                    .values(**_terminal("cancelled", now, "connection_generation_stale")))
                return {"error": "connection_generation_stale"}
            if attempt["state"] == "verifying" and attempt["claim_expires_at"] > now:
                raise HTTPException(409, "connection_verification_in_progress")
            subscription, period, now = await self._billing(session, request, actor)
            require_subscription(subscription, period, now)
            await reserve_account_slot(session, subscription, account_id, now)
            if attempt["expires_at"] <= now:
                await self._expire(session, request, actor, account, attempt, now)
                return {"error": "connection_attempt_expired"}
            claim = uuid4()
            claim_deadline = min(attempt["expires_at"], now+timedelta(seconds=PROBE_LEASE_SECONDS))
            await session.execute(update(cm.attempts).where(cm.attempts.c.id == attempt_id).values(
                state="verifying", claim_id=claim, claim_expires_at=claim_deadline))
            await self._audit(session, actor, "max.connection_verification_started", attempt_id)
            _, _, now = await self._billing(session, request, actor)
            require_subscription(subscription, period, now)
            if claim_deadline <= now:
                raise HTTPException(409, "connection_attempt_expired")
            return {"row": dict(attempt), "claim_id": claim}

    async def verify(self, request, actor, account_id, attempt_id):
        self.require_enabled()
        staged = await self._stage_probe(request, actor, account_id, attempt_id)
        if "done" in staged:
            return staged["done"]
        if "error" in staged:
            raise HTTPException(409, staged["error"])
        known_error, identity = None, None
        try:
            token = _decrypt_token(staged["row"], self.settings.encryption_key, "max_bot_attempt_v1")
            # Every tenant/identity SQL transaction has committed before GET/me.
            identity = await self.identity_probe.verify_identity(token)
            if (type(identity) is not ProviderIdentity or identity.connector_type != ConnectorType.MAX_BOT_API
                    or not identity.is_bot or identity.evidence != "max_get_me"):
                known_error = "provider_identity_invalid"
        except IdentityVerificationError as exc:
            allowed = {"provider_authorization_failed", "provider_rate_limited", "provider_identity_check_failed",
                "provider_bot_identity_required", "provider_identity_missing", "provider_unavailable", "provider_response_invalid"}
            known_error = str(exc) if str(exc) in allowed else "provider_identity_check_failed"
        except ValueError:
            known_error = "connection_secret_invalid"
        return await self._finalize(request, actor, account_id, attempt_id, staged["claim_id"], identity, known_error)

    async def _finalize(self, request, actor, account_id, attempt_id, claim, identity, known_error):
        result, failure = None, None
        async with tenant_session(self.engine, actor.tenant_id) as session:
            account = await self._authorize(session, request, actor, account_id)
            attempt = await self._attempt(session, actor, account_id, attempt_id)
            now = await session.scalar(select(func.clock_timestamp()))
            if attempt["state"] != "verifying" or attempt["claim_id"] != claim:
                raise HTTPException(409, "connection_attempt_inactive")
            if attempt["expires_at"] <= now or attempt["claim_expires_at"] <= now:
                failure = "connection_attempt_expired"
                await session.execute(update(cm.attempts).where(cm.attempts.c.id == attempt_id)
                    .values(**_terminal("expired", now, failure)))
            elif attempt["generation"] != account["generation"] or account["status"] != "connecting":
                failure = "connection_generation_stale"
                await session.execute(update(cm.attempts).where(cm.attempts.c.id == attempt_id)
                    .values(**_terminal("cancelled", now, failure)))
            elif known_error:
                failure = known_error
                await session.execute(update(cm.attempts).where(cm.attempts.c.id == attempt_id)
                    .values(**_terminal("failed", now, failure)))
            else:
                bot_id = identity.provider_account_id
                owned = await session.scalar(pg_insert(cm.identity_owners).values(provider_bot_id=bot_id,
                    tenant_id=actor.tenant_id, account_id=account_id).on_conflict_do_nothing()
                    .returning(cm.identity_owners.c.provider_bot_id))
                claimed_identity = owned is not None
                if owned is None:
                    owned = await session.scalar(select(cm.identity_owners.c.provider_bot_id).where(
                        cm.identity_owners.c.tenant_id == actor.tenant_id, cm.identity_owners.c.account_id == account_id,
                        cm.identity_owners.c.provider_bot_id == bot_id))
                if owned is None:
                    failure = "provider_identity_conflict"
                    await session.execute(update(cm.attempts).where(cm.attempts.c.id == attempt_id)
                        .values(**_terminal("failed", now, failure)))
                else:
                    try:
                        # Late billing/identity deadlines must roll back all
                        # readiness/allocation/route evidence. Business denials
                        # still terminate the attempt durably outside this scope.
                        async with session.begin_nested():
                            subscription, period, now = await self._billing(session, request, actor)
                            require_subscription(subscription, period, now)
                            if attempt["expires_at"] <= now or attempt["claim_expires_at"] <= now:
                                raise HTTPException(409, "connection_attempt_expired")
                            await activate_account_slot(session, subscription, account_id, now)
                            token = _decrypt_token(attempt, self.settings.encryption_key, "max_bot_attempt_v1")
                            row = dict(id=uuid4(), tenant_id=actor.tenant_id, account_id=account_id, attempt_id=attempt_id,
                                generation=attempt["generation"], provider_bot_id=bot_id, state="ready", synthetic=True,
                                verification_source=VERIFICATION_SOURCE, contract_version=CONTRACT_VERSION, verified_at=now)
                            row["token_ciphertext"] = _encrypt_token(row, token.get_secret_value(), self.settings.encryption_key,
                                "max_bot_connection_v1")
                            await session.execute(insert(cm.connections).values(**row))
                            await session.execute(update(cm.attempts).where(cm.attempts.c.id == attempt_id)
                                .values(**_terminal("succeeded", now)))
                            await session.execute(update(m.accounts).where(m.accounts.c.id == account_id).values(status="test_connected"))
                            await self._audit(session, actor, "max.fixture_connection_verified", row["id"])
                            result = connection_view(row)
                            if self.verified_hook is not None:
                                hook_result = await self.verified_hook(session, self.settings, row)
                                if hook_result is not None:
                                    result["webhook_route"] = hook_result
                            await self._inbox_refresh(session, request, actor, account_id)
                            _, _, now = await self._billing(session, request, actor)
                            require_subscription(subscription, period, now)
                            if attempt["expires_at"] <= now or attempt["claim_expires_at"] <= now:
                                raise HTTPException(409, "connection_attempt_expired")
                    except HTTPException as exc:
                        if exc.status_code != 409 or exc.detail not in {
                                "subscription_expired", "billing_suspended", "account_slot_limit", "connection_attempt_expired"}:
                            raise
                        failure, result = exc.detail, None
                        if claimed_identity:
                            await session.execute(delete(cm.identity_owners).where(
                                cm.identity_owners.c.provider_bot_id == bot_id,
                                cm.identity_owners.c.tenant_id == actor.tenant_id,
                                cm.identity_owners.c.account_id == account_id))
                        await session.execute(update(cm.attempts).where(cm.attempts.c.id == attempt_id)
                            .values(**_terminal("expired" if failure == "connection_attempt_expired" else "failed", now, failure)))
            if failure:
                await self._audit(session, actor, "max.connection_verification_failed", attempt_id)
                if account["generation"] == attempt["generation"] and account["status"] == "connecting":
                    await session.execute(update(m.accounts).where(m.accounts.c.id == account_id).values(status="disconnected"))
                await self._release_reserved_slot(session, request, actor, account_id)
                await self._inbox_refresh(session, request, actor, account_id)
        if failure:
            raise HTTPException(409, failure)
        return result

    async def get_attempt(self, request, actor, account_id, attempt_id):
        async with tenant_session(self.engine, actor.tenant_id) as session:
            account = await self._authorize(session, request, actor, account_id)
            row = await self._attempt(session, actor, account_id, attempt_id)
            now = await session.scalar(select(func.clock_timestamp()))
            if row["state"] in ("pending", "verifying") and row["expires_at"] <= now:
                row = await self._expire(session, request, actor, account, row, now)
            return attempt_view(row)

    async def latest_attempt(self, request, actor, account_id):
        async with tenant_session(self.engine, actor.tenant_id) as session:
            account = await self._authorize(session, request, actor, account_id)
            row = (await session.execute(select(cm.attempts).where(cm.attempts.c.account_id == account_id,
                cm.attempts.c.actor_user_id == actor.user_id, cm.attempts.c.actor_session_id == actor.session_id)
                .order_by(cm.attempts.c.created_at.desc(), cm.attempts.c.id.desc()).limit(1).with_for_update())).mappings().first()
            if not row:
                raise HTTPException(404, "connection_attempt_not_found")
            now = await session.scalar(select(func.clock_timestamp()))
            if row["state"] in ("pending", "verifying") and row["expires_at"] <= now:
                row = await self._expire(session, request, actor, account, row, now)
            return attempt_view(row)

    async def cancel(self, request, actor, account_id, attempt_id):
        async with tenant_session(self.engine, actor.tenant_id) as session:
            account = await self._authorize(session, request, actor, account_id)
            row = await self._attempt(session, actor, account_id, attempt_id)
            if row["state"] in ("pending", "verifying"):
                now = await session.scalar(select(func.clock_timestamp()))
                await session.execute(update(cm.attempts).where(cm.attempts.c.id == attempt_id)
                    .values(**_terminal("cancelled", now)))
                if account["generation"] == row["generation"]:
                    await session.execute(update(m.accounts).where(m.accounts.c.id == account_id)
                        .values(status="disconnected", generation=account["generation"]+1))
                await self._audit(session, actor, "max.connection_attempt_cancelled", attempt_id)
                await self._release_reserved_slot(session, request, actor, account_id)
                await self._inbox_refresh(session, request, actor, account_id)
            return {"attempt_id": str(attempt_id), "state": "cancelled" if row["state"] in ("pending", "verifying") else row["state"],
                "synthetic": True, "test_only": True}

    async def get_connection(self, request, actor, account_id):
        async with tenant_session(self.engine, actor.tenant_id) as session:
            account = await self._authorize(session, request, actor, account_id, action="accounts:read")
            row = await connection_ready(session, account, allow_synthetic=self.synthetic_enabled)
            if not row:
                raise HTTPException(404, "connection_not_ready")
            return connection_view(row)


class TokenRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    token: SecretStr = Field(min_length=1, max_length=4096)


def router(authenticate):
    routes = APIRouter(prefix="/v1/accounts/{account_id}/max-bot", tags=["MAX fixture connections"])

    async def context(request, auth, account_id, action="accounts:connect"):
        auth.require(action, account_id)
        if auth.key_id is not None or auth.user_id is None or auth.session_id is None:
            raise HTTPException(403, "user_session_required")
        if not auth.mfa_verified:
            raise HTTPException(403, "mfa_required")
        service = getattr(request.app.state, "max_connection_service", None)
        if not isinstance(service, MaxConnectionService):
            raise HTTPException(409, "connector_disabled")
        # Authenticate's yielded session has a read transaction. Explicitly
        # release it before service-scoped SQL commits and provider I/O.
        await auth.session.rollback()
        return service, ConnectionActor(auth.tenant_id, auth.user_id, auth.session_id)

    @routes.post("/attempts", status_code=202)
    async def start(account_id: UUID, body: TokenRequest, request: Request, auth=Depends(authenticate)):
        service, actor = await context(request, auth, account_id)
        return await service.start(request, actor, account_id, body.token)

    @routes.post("/attempts/{attempt_id}/verify")
    async def verify(account_id: UUID, attempt_id: UUID, request: Request, auth=Depends(authenticate)):
        service, actor = await context(request, auth, account_id)
        return await service.verify(request, actor, account_id, attempt_id)

    @routes.get("/attempts")
    async def latest_attempt(account_id: UUID, request: Request, auth=Depends(authenticate)):
        service, actor = await context(request, auth, account_id)
        return await service.latest_attempt(request, actor, account_id)

    @routes.get("/attempts/{attempt_id}")
    async def get_attempt(account_id: UUID, attempt_id: UUID, request: Request, auth=Depends(authenticate)):
        service, actor = await context(request, auth, account_id)
        return await service.get_attempt(request, actor, account_id, attempt_id)

    @routes.post("/attempts/{attempt_id}/cancel")
    async def cancel(account_id: UUID, attempt_id: UUID, request: Request, auth=Depends(authenticate)):
        service, actor = await context(request, auth, account_id)
        return await service.cancel(request, actor, account_id, attempt_id)

    @routes.get("/connection")
    async def get_connection(account_id: UUID, request: Request, auth=Depends(authenticate)):
        service, actor = await context(request, auth, account_id, "accounts:read")
        return await service.get_connection(request, actor, account_id)

    return routes
