"""Read-only official identity handshake; not a live-tested messaging adapter."""

import asyncio
import ssl
from datetime import datetime, timezone
from pathlib import Path

import httpx
from pydantic import SecretStr

from messenger_contracts import ConnectorType, ProviderIdentity

from .provider_payload import INT64_MAX, MaxContractError, read_payload

TOTAL_TIMEOUT_SECONDS = 20.0


class IdentityVerificationError(ValueError):
    """Stable redacted errors; response bodies and tokens are never included."""


class MaxBotIdentityClient:
    API_ORIGIN = "https://platform-api2.max.ru"

    def __init__(
        self, *, ca_bundle: Path | None = None,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        # Extra CA must be explicitly provisioned by the operator. TLS is mandatory.
        self._tls = ssl.create_default_context()
        if ca_bundle is not None:
            self._tls.load_verify_locations(cafile=str(ca_bundle))
        self._transport = transport

    async def verify_identity(self, token: SecretStr) -> ProviderIdentity:
        if not isinstance(token, SecretStr):
            raise IdentityVerificationError("secret_token_required")
        raw_token = token.get_secret_value()
        if (type(raw_token) is not str or not raw_token or len(raw_token) > 4096
                or any(not 33 <= ord(character) <= 126 for character in raw_token)):
            raise IdentityVerificationError("invalid_token_format")
        verified_identity = None
        known_error = None
        try:
            async with asyncio.timeout(TOTAL_TIMEOUT_SECONDS), httpx.AsyncClient(
                base_url=self.API_ORIGIN, verify=self._tls, timeout=15.0,
                follow_redirects=False, trust_env=False, transport=self._transport,
            ) as client:
                async with client.stream("GET", "/me", headers={
                        "Authorization": raw_token, "Accept-Encoding": "identity"}) as response:
                    if response.status_code != 200:
                        # Never read irrelevant or potentially sensitive error bodies.
                        known_error = (
                            "provider_authorization_failed" if response.status_code in {401, 403}
                            else "provider_rate_limited" if response.status_code == 429
                            else "provider_identity_check_failed"
                        )
                        raise IdentityVerificationError(known_error)
                    data = await read_payload(response)
                    if data.get("is_bot") is not True:
                        known_error = "provider_bot_identity_required"
                        raise IdentityVerificationError(known_error)
                    provider_id = data.get("user_id")
                    # Python preserves the published int64 precision; platform IDs
                    # remain opaque strings, including values beyond JS safe integers.
                    if type(provider_id) is not int or not 0 < provider_id <= INT64_MAX:
                        known_error = "provider_identity_missing"
                        raise IdentityVerificationError(known_error)
                    verified_identity = ProviderIdentity(
                        connector_type=ConnectorType.MAX_BOT_API,
                        provider_account_id=str(provider_id),
                        verified_at=datetime.now(timezone.utc), is_bot=True, evidence="max_get_me",
                    )
                    return verified_identity
        except (TimeoutError, httpx.RequestError, httpx.StreamError):
            # A later client cleanup failure cannot erase a fully checked identity.
            # Cancellation propagates to the caller and never reports a connection.
            if verified_identity is not None:
                return verified_identity
            raise IdentityVerificationError(known_error or "provider_unavailable") from None
        except MaxContractError:
            raise IdentityVerificationError("provider_response_invalid") from None
