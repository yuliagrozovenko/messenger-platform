"""Shared delivery eligibility; verification and enabled are independent controls."""
import hashlib
import hmac
from sqlalchemy import and_, or_, update

from messenger_common.webhook_urls import validate_https_url
from . import models as m
from .security import utcnow, validate_webhook_url


def classify_endpoint(url, settings):
    if url.startswith("https:"):
        validate_https_url(url)
        return "public_https", "pending"
    validate_webhook_url(url, settings)
    return "development_loopback", "development_exempt"


def eligible_endpoints():
    """Persisted gate for fanout; actual dispatch additionally checks deployment policy."""
    endpoint = m.webhook_endpoints.c
    return and_(endpoint.enabled, or_(
        and_(endpoint.transport_mode == "public_https", endpoint.verification_state == "verified"),
        and_(endpoint.transport_mode == "development_loopback", endpoint.verification_state == "development_exempt")))


def require_delivery(endpoint, settings):
    if not endpoint["enabled"]:
        raise ValueError("endpoint_disabled")
    if endpoint["transport_mode"] == "public_https":
        if endpoint["verification_state"] != "verified":
            raise ValueError("endpoint_not_verified")
        if not settings.allow_public_webhooks:
            raise ValueError("public_webhooks_disabled")
        validate_https_url(endpoint["url"])
    elif endpoint["transport_mode"] == "development_loopback" and endpoint["verification_state"] == "development_exempt":
        validate_webhook_url(endpoint["url"], settings)
    else:
        raise ValueError("endpoint_not_verified")


def verification_proof(secret, endpoint_id, verification_id, challenge):
    data = f"mp-webhook-verification-v1\n{endpoint_id}\n{verification_id}\n{challenge}".encode("ascii")
    return "v1=" + hmac.new(secret.encode(), data, hashlib.sha256).hexdigest()


async def cancel_verifications(session, endpoint_id, reason):
    """Caller holds endpoint lock; endpoint → verification is the global order."""
    await session.execute(update(m.webhook_verifications).where(
        m.webhook_verifications.c.endpoint_id == endpoint_id,
        m.webhook_verifications.c.state.in_(["pending", "verifying"])).values(
            state="cancelled", challenge_ciphertext=None, attempt_token=None, claim_expires_at=None,
            finished_at=utcnow(), last_error=reason))
