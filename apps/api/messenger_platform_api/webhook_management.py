"""Account-scoped webhook management; all mutations commit before acknowledgement."""
import secrets
from datetime import timedelta
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends, Header, HTTPException, Query, Request
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import insert, select, update

from . import models as m
from .security import encrypt_secret, utcnow
from .permissions import membership_can
from .webhook_policy import cancel_verifications, require_delivery
from .identity import current_user


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class EndpointUpdate(Strict):
    enabled: bool


class SecretRotation(Strict):
    overlap_seconds: int = Field(default=300, ge=0, le=3600)


def endpoint_view(row):
    return {"id": str(row["id"]), "account_id": str(row["account_id"]), "url": row["url"],
            "enabled": row["enabled"], "secret_version": row["secret_version"],
            "transport_mode": row["transport_mode"], "verification_state": row["verification_state"],
            "verified_at": row["verified_at"].isoformat() if row["verified_at"] else None,
            "schema_version": row["schema_version"],
            "previous_secret_version": row["previous_secret_version"] if row["previous_secret_expires_at"] and row["previous_secret_expires_at"] > utcnow() else None,
            "previous_secret_expires_at": row["previous_secret_expires_at"].isoformat() if row["previous_secret_expires_at"] else None,
            "created_at": row["created_at"].isoformat()}


def delivery_view(row):
    return {"id": str(row["id"]), "account_id": str(row["account_id"]), "endpoint_id": str(row["endpoint_id"]),
            "event_id": str(row["event_id"]), "state": row["state"], "attempts": row["attempts"],
            "replay_count": row["replay_count"], "cycle_started_at": row["cycle_started_at"].isoformat(),
            "last_http_status": row["last_http_status"], "last_error": row["last_error"]}


async def audit(auth, action, object_id):
    await auth.session.execute(insert(m.audit).values(id=uuid4(), tenant_id=auth.tenant_id,
        actor_key_id=auth.key_id, actor_user_id=auth.user_id, action=action, object_id=object_id))


async def current_access(auth, action, account_id, request):
    """Recheck revocation/scopes after potentially waiting for a mutation lock."""
    auth.require(action, account_id)
    user_id = auth.user_id
    user = None
    if auth.key_id is None:
        user = await current_user(request)
        if user["id"] != user_id:
            raise HTTPException(401, "session_invalid")
    if auth.key_id:
        key = (await auth.session.execute(select(m.api_keys).where(m.api_keys.c.id == auth.key_id))).mappings().first()
        if not key or key["revoked_at"] or key["expires_at"] <= utcnow():
            raise HTTPException(401, "invalid_api_key")
        if action not in key["actions"]:
            raise HTTPException(403, "action_not_allowed")
        if account_id not in key["account_ids"]:
            raise HTTPException(404, "not_found")
        user_id = key["created_by_user_id"]
    if user_id:
        membership = (await auth.session.execute(select(m.memberships).where(m.memberships.c.user_id == user_id,
            m.memberships.c.tenant_id == auth.tenant_id))).mappings().first()
        if not membership_can(membership, action, account_id):
            raise HTTPException(403, "action_not_allowed")
        if user and membership["role"] == "owner" and not user["mfa_verified"]:
            raise HTTPException(403, "mfa_required")


async def endpoint_for(auth, endpoint_id, *, action, lock=False, request=None):
    auth.require(action)
    query = select(m.webhook_endpoints).where(m.webhook_endpoints.c.id == endpoint_id,
        m.webhook_endpoints.c.account_id.in_(auth.account_ids))
    if lock:
        query = query.with_for_update()
    row = (await auth.session.execute(query)).mappings().first()
    if row is None:
        raise HTTPException(404, "not_found")
    if lock:
        await current_access(auth, action, row["account_id"], request)
    return row


def router(authenticate):
    routes = APIRouter(prefix="/v1", tags=["Webhook management"])

    @routes.get("/webhook-endpoints")
    async def list_endpoints(account_id: UUID | None = None, limit: int = Query(default=100, ge=1, le=100), auth=Depends(authenticate)):
        auth.require("webhooks:read", account_id)
        query = select(m.webhook_endpoints).where(m.webhook_endpoints.c.account_id.in_(auth.account_ids))
        if account_id:
            query = query.where(m.webhook_endpoints.c.account_id == account_id)
        rows = (await auth.session.execute(query.order_by(m.webhook_endpoints.c.created_at.desc()).limit(limit))).mappings()
        return {"items": [endpoint_view(row) for row in rows]}

    @routes.patch("/webhook-endpoints/{endpoint_id}")
    async def set_enabled(endpoint_id: UUID, body: EndpointUpdate, request: Request, auth=Depends(authenticate)):
        await endpoint_for(auth, endpoint_id, action="webhooks:write", lock=True, request=request)
        if not body.enabled:
            await cancel_verifications(auth.session, endpoint_id, "endpoint_disabled")
        row = (await auth.session.execute(update(m.webhook_endpoints).where(m.webhook_endpoints.c.id == endpoint_id)
            .values(enabled=body.enabled).returning(m.webhook_endpoints))).mappings().one()
        await audit(auth, "webhook.enabled" if body.enabled else "webhook.disabled", endpoint_id)
        await auth.session.commit()
        return endpoint_view(row)

    @routes.post("/webhook-endpoints/{endpoint_id}/rotate-secret")
    async def rotate_secret(endpoint_id: UUID, body: SecretRotation, request: Request, auth=Depends(authenticate)):
        row = await endpoint_for(auth, endpoint_id, action="webhooks:write", lock=True, request=request)
        now = utcnow()
        if row["previous_secret_expires_at"] and row["previous_secret_expires_at"] > now:
            raise HTTPException(409, "secret_rotation_overlap_active")
        settings = request.app.state.settings
        if not settings.encryption_key:
            raise HTTPException(503, "webhook_encryption_not_configured")
        secret = secrets.token_urlsafe(32)
        previous_expiry = now + timedelta(seconds=body.overlap_seconds) if body.overlap_seconds else None
        version = row["secret_version"] + 1
        await cancel_verifications(auth.session, endpoint_id, "secret_rotated")
        await auth.session.execute(update(m.webhook_endpoints).where(m.webhook_endpoints.c.id == endpoint_id).values(
            secret_ciphertext=encrypt_secret(secret, settings.encryption_key), secret_version=version, rotated_at=now,
            verification_generation=row["verification_generation"] + 1,
            previous_secret_ciphertext=row["secret_ciphertext"] if body.overlap_seconds else None,
            previous_secret_version=row["secret_version"] if body.overlap_seconds else None,
            previous_secret_expires_at=previous_expiry))
        await audit(auth, "webhook.secret_rotated", endpoint_id)
        await auth.session.commit()
        return {"id": str(endpoint_id), "secret": secret, "secret_version": version,
                "previous_secret_expires_at": previous_expiry.isoformat() if previous_expiry else None}

    @routes.get("/webhook-deliveries/{delivery_id}")
    async def get_delivery(delivery_id: UUID, auth=Depends(authenticate)):
        auth.require("webhooks:read")
        row = (await auth.session.execute(select(m.deliveries).where(m.deliveries.c.id == delivery_id,
            m.deliveries.c.account_id.in_(auth.account_ids)))).mappings().first()
        if row is None:
            raise HTTPException(404, "not_found")
        return delivery_view(row)

    @routes.post("/webhook-deliveries/{delivery_id}/replay", status_code=202)
    async def replay(delivery_id: UUID, request: Request, idempotency_key: str = Header(alias="Idempotency-Key", min_length=1, max_length=128),
                     auth=Depends(authenticate)):
        auth.require("webhooks:write")
        # Same lock order as delivery claim: delivery first, then endpoint.
        row = (await auth.session.execute(select(m.deliveries).where(m.deliveries.c.id == delivery_id,
            m.deliveries.c.account_id.in_(auth.account_ids)).with_for_update())).mappings().first()
        if row is None:
            raise HTTPException(404, "not_found")
        await current_access(auth, "webhooks:write", row["account_id"], request)
        previous = (await auth.session.execute(select(m.webhook_replay_requests).where(
            m.webhook_replay_requests.c.delivery_id == delivery_id,
            m.webhook_replay_requests.c.idempotency_key == idempotency_key))).mappings().first()
        if previous:
            return {**delivery_view(row), "replay_number": previous["replay_number"], "duplicate": True}
        if row["state"] not in ("delivered", "dead_letter"):
            raise HTTPException(409, "delivery_in_progress")
        if row["replay_count"] >= 10:
            raise HTTPException(409, "webhook_replay_limit")
        endpoint = await endpoint_for(auth, row["endpoint_id"], action="webhooks:write", lock=True, request=request)
        try:
            require_delivery(endpoint, request.app.state.settings)
        except ValueError as exc:
            raise HTTPException(409, str(exc)) from None
        now = utcnow()
        replay_number = row["replay_count"] + 1
        await auth.session.execute(insert(m.webhook_replay_requests).values(id=uuid4(), tenant_id=auth.tenant_id,
            account_id=row["account_id"], delivery_id=delivery_id, idempotency_key=idempotency_key, replay_number=replay_number))
        updated = (await auth.session.execute(update(m.deliveries).where(m.deliveries.c.id == delivery_id).values(
            state="pending", attempts=0, replay_count=replay_number, cycle_started_at=now, next_attempt_at=now,
            attempt_token=None, claim_expires_at=None, last_http_status=None, last_error=None).returning(m.deliveries))).mappings().one()
        await audit(auth, "webhook.delivery_replayed", delivery_id)
        await auth.session.commit()
        return {**delivery_view(updated), "replay_number": replay_number, "duplicate": False}

    return routes
