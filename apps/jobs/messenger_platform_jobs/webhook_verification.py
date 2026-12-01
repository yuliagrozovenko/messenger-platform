"""One durable data-free challenge; lost/late attempts never activate endpoints."""
import hmac
import json
import time
from datetime import timedelta
from uuid import uuid4

from sqlalchemy import and_, insert, or_, select, update

from messenger_platform_api import models as m
from messenger_platform_api.db import tenant_session
from messenger_platform_api.security import decrypt_secret, sign_webhook, utcnow
from messenger_platform_api.webhook_policy import verification_proof
from .webhook_transport import WebhookTransportError


async def terminal(session, job, state, error, *, status=None):
    await session.execute(update(m.webhook_verifications).where(m.webhook_verifications.c.id == job["id"])
        .values(state=state, last_error=error, last_http_status=status, finished_at=utcnow(),
            challenge_ciphertext=None, attempt_token=None, claim_expires_at=None))
    await session.execute(insert(m.audit).values(id=uuid4(), tenant_id=job["tenant_id"],
        action="webhook.verification_" + state, object_id=job["endpoint_id"]))


async def verify_one(engine, settings, transport, tenant_id):
    now = utcnow()
    async with tenant_session(engine, tenant_id) as session:
        # Candidate read is unlocked. Every mutation then takes endpoint → job,
        # matching rotate/disable; no verification lock is held waiting on endpoint.
        candidate = (await session.execute(select(m.webhook_verifications.c.id, m.webhook_verifications.c.endpoint_id)
            .where(or_(m.webhook_verifications.c.state == "pending", and_(
                m.webhook_verifications.c.state == "verifying", m.webhook_verifications.c.claim_expires_at <= now)))
            .order_by(m.webhook_verifications.c.created_at).limit(1))).first()
        if not candidate:
            return False
        endpoint = (await session.execute(select(m.webhook_endpoints).where(
            m.webhook_endpoints.c.id == candidate.endpoint_id).with_for_update(skip_locked=True))).mappings().first()
        if not endpoint:
            return False
        job = (await session.execute(select(m.webhook_verifications).where(
            m.webhook_verifications.c.id == candidate.id).with_for_update())).mappings().one()
        if job["state"] not in ("pending", "verifying"):
            return False
        if job["state"] == "verifying":
            if job["claim_expires_at"] and job["claim_expires_at"] > now:
                return False
            await terminal(session, job, "failed", "verification_worker_lost")
            return True
        if job["expires_at"] <= now:
            await terminal(session, job, "expired", "verification_expired")
            return True
        if (not endpoint["enabled"] or endpoint["transport_mode"] != "public_https"
                or endpoint["verification_state"] != "pending"
                or endpoint["verification_generation"] != job["generation"]
                or endpoint["secret_version"] != job["secret_version"]):
            await terminal(session, job, "cancelled", "verification_superseded")
            return True
        if not settings.allow_public_webhooks:
            await terminal(session, job, "failed", "public_webhooks_disabled")
            return True
        attempt_token = uuid4()
        await session.execute(update(m.webhook_verifications).where(m.webhook_verifications.c.id == job["id"])
            .values(state="verifying", attempt_token=attempt_token, claim_expires_at=now + timedelta(seconds=30)))
        endpoint, job = dict(endpoint), dict(job)
    # No transaction or row lock is held during remote I/O. Once a claim commits,
    # disable can fence its result but cannot undo an already-started request.
    status, error = None, None
    try:
        challenge = decrypt_secret(job["challenge_ciphertext"], settings.encryption_key)
        secret = decrypt_secret(endpoint["secret_ciphertext"], settings.encryption_key)
        raw = json.dumps({"schema_version": "v1", "event_type": "webhook.verification", "synthetic": True,
            "endpoint_id": str(endpoint["id"]), "verification_id": str(job["id"]),
            "challenge": challenge, "expires_at": job["expires_at"].isoformat()},
            sort_keys=True, separators=(",", ":")).encode()
        timestamp = int(time.time())
        response = await transport.post(endpoint["url"], content=raw, verification=True,
            headers={"Content-Type": "application/json", "X-MP-Timestamp": str(timestamp),
                "X-MP-Verification-ID": str(job["id"]), "X-MP-Secret-Version": str(job["secret_version"]),
                "X-MP-Signature": sign_webhook(secret, timestamp, raw)})
        status = response.status_code
        proof = response.verification_proof
        expected = verification_proof(secret, endpoint["id"], job["id"], challenge)
        if not 200 <= status < 300:
            error = "verification_http_status"
        elif not isinstance(proof, str) or not proof.isascii() or not hmac.compare_digest(proof, expected):
            error = "verification_proof_invalid"
    except WebhookTransportError:
        error = "verification_transport_error"
    except Exception:
        error = "verification_configuration_error"
    async with tenant_session(engine, tenant_id) as session:
        current = (await session.execute(select(m.webhook_endpoints).where(
            m.webhook_endpoints.c.id == endpoint["id"]).with_for_update())).mappings().one()
        active = (await session.execute(select(m.webhook_verifications).where(
            m.webhook_verifications.c.id == job["id"]).with_for_update())).mappings().one()
        if active["state"] != "verifying" or active["attempt_token"] != attempt_token:
            return True
        now = utcnow()
        if (not current["enabled"] or current["verification_generation"] != job["generation"]
                or current["secret_version"] != job["secret_version"]):
            await terminal(session, job, "cancelled", "verification_superseded", status=status)
        elif active["expires_at"] <= now or not active["claim_expires_at"] or active["claim_expires_at"] <= now:
            await terminal(session, job, "expired", "verification_expired", status=status)
        elif error:
            await terminal(session, job, "failed", error, status=status)
        else:
            await session.execute(update(m.webhook_endpoints).where(m.webhook_endpoints.c.id == endpoint["id"])
                .values(verification_state="verified", verified_at=now))
            await terminal(session, job, "succeeded", None, status=status)
    return True
