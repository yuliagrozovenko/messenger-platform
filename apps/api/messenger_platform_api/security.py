import hashlib
import hmac
import ipaddress
import secrets
from datetime import datetime, timezone
from urllib.parse import urlsplit
from uuid import UUID

from cryptography.fernet import Fernet


def utcnow():
    return datetime.now(timezone.utc)


def create_api_key(tenant_id, key_id):
    token = f"mp_{tenant_id.hex}_{key_id.hex}_{secrets.token_urlsafe(32)}"
    return token, hashlib.sha256(token.encode()).hexdigest()


def parse_api_key(token):
    parts = token.split("_", 3)
    if len(parts) != 4:
        raise ValueError("invalid key")
    prefix, tenant, key, secret = parts
    if prefix != "mp" or len(secret) < 32:
        raise ValueError("invalid key")
    return UUID(hex=tenant), UUID(hex=key)


def verify_key(token, verifier):
    return hmac.compare_digest(hashlib.sha256(token.encode()).hexdigest(), verifier)


def encrypt_secret(secret, encryption_key):
    return Fernet(encryption_key.encode()).encrypt(secret.encode()).decode()


def decrypt_secret(ciphertext, encryption_key):
    return Fernet(encryption_key.encode()).decrypt(ciphertext.encode()).decode()


def validate_webhook_url(url, settings):
    """Validate only the explicit dev/test loopback path.

    Public endpoints use webhook_policy plus the pinned SafeWebhookTransport;
    they never fall back to this validator or a generic HTTP client.
    """
    parsed = urlsplit(url)
    if parsed.username or parsed.password or parsed.fragment or parsed.scheme != "http":
        raise ValueError("development_webhook_url_invalid")
    try:
        address = ipaddress.ip_address(parsed.hostname or "")
        port = parsed.port
    except ValueError:
        raise ValueError("development_webhook_requires_literal_loopback") from None
    if (not address.is_loopback or (address.version == 6 and address.ipv4_mapped is not None)
            or port is None or not 1024 <= port <= 65535):
        raise ValueError("development_webhook_requires_literal_loopback")
    if settings.environment not in ("development", "test") or not settings.allow_loopback_webhooks:
        raise ValueError("development_webhook_disabled")
    return url


def sign_webhook(secret, timestamp, raw_body):
    signed = b"v1." + str(timestamp).encode("ascii") + b"." + raw_body
    return "v1=" + hmac.new(secret.encode(), signed, hashlib.sha256).hexdigest()
