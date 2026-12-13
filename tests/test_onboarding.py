import asyncio
from datetime import datetime, timezone
from uuid import uuid4

import httpx
import pytest
from pydantic import SecretStr

from messenger_connector_max.app import app as max_app
from messenger_connector_max.bot_api import IdentityVerificationError, MaxBotIdentityClient
from messenger_connector_max.factory import ConnectorUnavailable, identity_client_for
from messenger_connector_whatsapp.app import app as whatsapp_app
from messenger_contracts import ConnectorType
from messenger_contracts.onboarding import AuthAttemptRegistry, AuthAttemptUnavailable

NOW = datetime(2026, 9, 29, tzinfo=timezone.utc)


def attempt():
    registry = AuthAttemptRegistry()
    context = {"tenant_id": uuid4(), "account_id": uuid4(), "user_id": uuid4(),
               "connection_generation": 3, "can_connect": True, "now": NOW}
    view = registry.create(**context, connector_type=ConnectorType.WHATSAPP_WEB)
    return registry, {**context, "attempt_id": view.attempt_id}, view


def test_qr_is_unavailable_until_provider_returns_it():
    registry, context, view = attempt()
    assert view.status == "awaiting_provider"
    assert "qr" not in view.model_dump()
    with pytest.raises(AuthAttemptUnavailable, match="qr_unavailable"):
        registry.reveal_qr(**context)


@pytest.mark.parametrize("override", [
    {"tenant_id": uuid4()}, {"account_id": uuid4()}, {"user_id": uuid4()},
    {"connection_generation": 4}, {"attempt_id": uuid4()}, {"can_connect": False},
])
def test_qr_is_scoped_and_permission_protected(override):
    registry, context, _ = attempt()
    registry.publish_provider_qr(SecretStr("provider-fixture-not-a-live-qr"), **context)
    with pytest.raises(AuthAttemptUnavailable):
        registry.reveal_qr(**{**context, **override})


def test_qr_expires_at_boundary_without_payload_in_view():
    registry, context, view = attempt()
    registry.publish_provider_qr(SecretStr("provider-fixture-not-a-live-qr"), **context)
    assert registry.reveal_qr(**context).get_secret_value() == "provider-fixture-not-a-live-qr"
    expired_context = {**context, "now": view.expires_at}
    assert registry.get(**expired_context).status == "expired"
    with pytest.raises(AuthAttemptUnavailable):
        registry.reveal_qr(**expired_context)
    assert "provider-fixture" not in registry.get(**expired_context).model_dump_json()


def test_cancel_and_replacement_invalidate_old_qr():
    registry, context, _ = attempt()
    registry.publish_provider_qr(SecretStr("provider-fixture-not-a-live-qr"), **context)
    assert registry.cancel(**context).status == "canceled"
    with pytest.raises(AuthAttemptUnavailable):
        registry.reveal_qr(**context)
    next_context = {key: value for key, value in context.items() if key != "attempt_id"}
    replacement = registry.create(**next_context, connector_type=ConnectorType.WHATSAPP_WEB)
    assert replacement.attempt_id != context["attempt_id"]
    with pytest.raises(AuthAttemptUnavailable):
        registry.get(**context)


def test_qr_ttl_and_generation_cannot_go_backwards():
    registry, context, _ = attempt()
    values = {key: value for key, value in context.items() if key != "attempt_id"}
    with pytest.raises(ValueError, match="invalid_auth_attempt_ttl"):
        registry.create(**values, connector_type=ConnectorType.WHATSAPP_WEB, ttl_seconds=301)
    with pytest.raises(AuthAttemptUnavailable, match="stale_connection_generation"):
        registry.create(**{**values, "connection_generation": 2}, connector_type=ConnectorType.WHATSAPP_WEB)


def test_official_identity_uses_documented_origin_header_and_preserves_int64():
    def handler(request):
        assert str(request.url) == "https://platform-api2.max.ru/me"
        assert request.headers["Authorization"] == "test-fixture-secret"
        assert request.method == "GET"
        return httpx.Response(200, json={"user_id": 9007199254740993, "is_bot": True})
    client = MaxBotIdentityClient(transport=httpx.MockTransport(handler))
    identity = asyncio.run(client.verify_identity(SecretStr("test-fixture-secret")))
    assert identity.provider_account_id == "9007199254740993"
    assert identity.evidence == "max_get_me"
    assert "test-fixture-secret" not in identity.model_dump_json()


@pytest.mark.parametrize("token", ["", "secret\nheader", "секрет", "secret\x00value"])
def test_invalid_secret_never_reaches_http_headers(token):
    def handler(request):
        pytest.fail("invalid token must not reach transport")
    client = MaxBotIdentityClient(transport=httpx.MockTransport(handler))
    with pytest.raises(IdentityVerificationError, match="^invalid_token_format$"):
        asyncio.run(client.verify_identity(SecretStr(token)))


@pytest.mark.parametrize("status,payload,error", [
    (401, {"token": "never-log-me"}, "provider_authorization_failed"),
    (429, {}, "provider_rate_limited"), (302, {}, "provider_identity_check_failed"),
    (200, {"user_id": 1, "is_bot": False}, "provider_bot_identity_required"),
    (200, {"user_id": True, "is_bot": True}, "provider_identity_missing"),
    (200, {"user_id": "1", "is_bot": True}, "provider_identity_missing"),
    (200, {"is_bot": True}, "provider_identity_missing"),
])
def test_official_identity_failures_are_redacted(status, payload, error):
    client = MaxBotIdentityClient(transport=httpx.MockTransport(lambda request: httpx.Response(status, json=payload)))
    with pytest.raises(IdentityVerificationError, match=f"^{error}$"):
        asyncio.run(client.verify_identity(SecretStr("test-fixture-secret")))


async def test_unavailable_connectors_do_not_report_login_success():
    with pytest.raises(ConnectorUnavailable):
        identity_client_for("max_web")
    with pytest.raises(ConnectorUnavailable, match="requires_provider_access"):
        identity_client_for("max_open_client")
    for app in (max_app, whatsapp_app):
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test.local") as client:
            assert (await client.get("/health/live")).status_code == 200
            assert (await client.get("/health/ready")).json()["messaging"] == "disabled"
            assert (await client.post("/v1/auth-attempts")).status_code == 404
