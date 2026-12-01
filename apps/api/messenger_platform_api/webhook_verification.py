"""Queue a data-free ownership challenge; the API itself never connects to URLs."""
import secrets
from datetime import timedelta
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends, Header, HTTPException, Query, Request
from sqlalchemy import func, insert, select, update

from . import models as m
from .security import encrypt_secret, utcnow
from .webhook_management import audit, endpoint_for


def verification_view(row):
    return {"id": str(row["id"]), "endpoint_id": str(row["endpoint_id"]), "state": row["state"],
        "secret_version": row["secret_version"], "expires_at": row["expires_at"].isoformat(),
        "last_http_status": row["last_http_status"], "last_error": row["last_error"],
        "created_at": row["created_at"].isoformat(),
        "finished_at": row["finished_at"].isoformat() if row["finished_at"] else None}


def router(authenticate):
    routes = APIRouter(prefix="/v1", tags=["Webhook verification"])

    @routes.post("/webhook-endpoints/{endpoint_id}/verify", status_code=202)
    async def start(endpoint_id: UUID, request: Request,
                    idempotency_key: str = Header(alias="Idempotency-Key", min_length=1, max_length=128),
                    auth=Depends(authenticate)):
        # Serialize the workspace budget before the endpoint lock. The worker
        # does not take a workspace lock; verification never locks a delivery.
        auth.require("webhooks:write")
        await auth.session.execute(select(m.workspaces.c.id).where(m.workspaces.c.id == auth.tenant_id)
            .with_for_update(key_share=True))
        endpoint = await endpoint_for(auth, endpoint_id, action="webhooks:write", lock=True, request=request)
        previous = (await auth.session.execute(select(m.webhook_verifications).where(
            m.webhook_verifications.c.endpoint_id == endpoint_id,
            m.webhook_verifications.c.idempotency_key == idempotency_key))).mappings().first()
        if previous:
            return {**verification_view(previous), "duplicate": True}
        if endpoint["transport_mode"] != "public_https":
            raise HTTPException(409, "development_endpoint_exempt")
        if not endpoint["enabled"]:
            raise HTTPException(409, "endpoint_disabled")
        if endpoint["verification_state"] == "verified":
            raise HTTPException(409, "endpoint_already_verified")
        settings = request.app.state.settings
        if not settings.allow_public_webhooks:
            raise HTTPException(503, "public_webhooks_disabled")
        if not settings.encryption_key:
            raise HTTPException(503, "webhook_encryption_not_configured")
        now = utcnow()
        active = await auth.session.scalar(select(m.webhook_verifications.c.id).where(
            m.webhook_verifications.c.endpoint_id == endpoint_id,
            m.webhook_verifications.c.state.in_(["pending", "verifying"])))
        if active:
            raise HTTPException(409, "verification_in_progress")
        # Fixed small budgets prevent the verification API becoming a public
        # request generator. Each job makes at most one network attempt.
        window = m.webhook_verifications.c.created_at > now - timedelta(hours=1)
        total = await auth.session.scalar(select(func.count()).select_from(m.webhook_verifications).where(window))
        own = await auth.session.scalar(select(func.count()).select_from(m.webhook_verifications).where(
            window, m.webhook_verifications.c.endpoint_id == endpoint_id))
        if total >= 20 or own >= 5:
            raise HTTPException(429, "verification_rate_limited", headers={"Retry-After": "3600"})
        verification_id, generation = uuid4(), endpoint["verification_generation"] + 1
        await auth.session.execute(update(m.webhook_endpoints).where(m.webhook_endpoints.c.id == endpoint_id)
            .values(verification_generation=generation))
        row = (await auth.session.execute(insert(m.webhook_verifications).values(id=verification_id,
            tenant_id=auth.tenant_id, account_id=endpoint["account_id"], endpoint_id=endpoint_id,
            idempotency_key=idempotency_key, generation=generation, secret_version=endpoint["secret_version"],
            challenge_ciphertext=encrypt_secret(secrets.token_urlsafe(32), settings.encryption_key),
            state="pending", expires_at=now + timedelta(minutes=5)).returning(m.webhook_verifications))).mappings().one()
        await audit(auth, "webhook.verification_requested", endpoint_id)
        await auth.session.commit()
        return {**verification_view(row), "duplicate": False}

    @routes.get("/webhook-endpoints/{endpoint_id}/verifications")
    async def list_verifications(endpoint_id: UUID, limit: int = Query(default=10, ge=1, le=20), auth=Depends(authenticate)):
        await endpoint_for(auth, endpoint_id, action="webhooks:read")
        rows = (await auth.session.execute(select(m.webhook_verifications).where(
            m.webhook_verifications.c.endpoint_id == endpoint_id)
            .order_by(m.webhook_verifications.c.created_at.desc(), m.webhook_verifications.c.id.desc())
            .limit(limit))).mappings()
        return {"items": [verification_view(row) for row in rows]}

    @routes.get("/webhook-endpoints/{endpoint_id}/verifications/{verification_id}")
    async def get(endpoint_id: UUID, verification_id: UUID, auth=Depends(authenticate)):
        await endpoint_for(auth, endpoint_id, action="webhooks:read")
        row = (await auth.session.execute(select(m.webhook_verifications).where(
            m.webhook_verifications.c.id == verification_id,
            m.webhook_verifications.c.endpoint_id == endpoint_id))).mappings().first()
        if row is None:
            raise HTTPException(404, "not_found")
        return verification_view(row)

    return routes
