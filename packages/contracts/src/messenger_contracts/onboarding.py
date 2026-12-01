"""In-process QR lifecycle prototype, not a durable production session store.

Only a real adapter may supply a QR payload. This module never creates QR codes
and never claims login success. No authentication artifacts enter event contracts.
"""

from dataclasses import dataclass, field
from datetime import datetime, timedelta
from enum import StrEnum
from threading import RLock
from uuid import UUID, uuid4

from pydantic import AwareDatetime, SecretStr

from .models import ConnectorType, Generation, WireModel, require_aware


class AuthAttemptStatus(StrEnum):
    AWAITING_PROVIDER = "awaiting_provider"
    AWAITING_QR = "awaiting_qr"
    CANCELED = "canceled"
    EXPIRED = "expired"


class AuthAttemptView(WireModel):
    attempt_id: UUID
    tenant_id: UUID
    account_id: UUID
    user_id: UUID
    connection_generation: Generation
    connector_type: ConnectorType
    status: AuthAttemptStatus
    expires_at: AwareDatetime


class AuthAttemptUnavailable(ValueError):
    pass


@dataclass
class _StoredAttempt:
    view: AuthAttemptView
    qr: SecretStr | None = field(default=None, repr=False)


class AuthAttemptRegistry:
    """Ownership, permission, generation and TTL checks for the Stage A prototype.

    The caller must derive user/tenant IDs and permission from authenticated
    membership, never request JSON. Use persistent storage before multiple workers.
    """

    def __init__(self) -> None:
        self._attempts: dict[UUID, _StoredAttempt] = {}
        self._current: dict[tuple[UUID, UUID], UUID] = {}
        self._lock = RLock()

    def create(
        self, *, tenant_id: UUID, account_id: UUID, user_id: UUID,
        connection_generation: int, connector_type: ConnectorType,
        can_connect: bool, now: datetime, ttl_seconds: int = 120,
    ) -> AuthAttemptView:
        require_aware(now)
        self._permission(can_connect)
        if type(ttl_seconds) is not int or not 1 <= ttl_seconds <= 300:
            raise ValueError("invalid_auth_attempt_ttl")
        if connector_type not in {ConnectorType.MAX_WEB, ConnectorType.WHATSAPP_WEB}:
            raise ValueError("qr_flow_not_supported")
        view = AuthAttemptView(
            attempt_id=uuid4(), tenant_id=tenant_id, account_id=account_id, user_id=user_id,
            connection_generation=connection_generation, connector_type=connector_type,
            status=AuthAttemptStatus.AWAITING_PROVIDER,
            expires_at=now + timedelta(seconds=ttl_seconds),
        )
        with self._lock:
            previous = self._current.get((tenant_id, account_id))
            if previous is not None:
                old = self._attempts[previous]
                if old.view.connection_generation > connection_generation:
                    raise AuthAttemptUnavailable("stale_connection_generation")
                old.view = old.view.model_copy(update={"status": AuthAttemptStatus.CANCELED})
                old.qr = None
            self._attempts[view.attempt_id] = _StoredAttempt(view)
            self._current[(tenant_id, account_id)] = view.attempt_id
        return view

    @staticmethod
    def _permission(can_connect: bool) -> None:
        if can_connect is not True:
            raise AuthAttemptUnavailable("connect_permission_required")

    def _get(
        self, *, attempt_id: UUID, tenant_id: UUID, account_id: UUID, user_id: UUID,
        connection_generation: int, can_connect: bool, now: datetime,
    ) -> _StoredAttempt:
        require_aware(now)
        self._permission(can_connect)
        stored = self._attempts.get(attempt_id)
        if stored is None or (
            stored.view.tenant_id, stored.view.account_id, stored.view.user_id,
            stored.view.connection_generation,
        ) != (tenant_id, account_id, user_id, connection_generation):
            raise AuthAttemptUnavailable("auth_attempt_not_found")
        if self._current.get((tenant_id, account_id)) != attempt_id:
            raise AuthAttemptUnavailable("auth_attempt_not_found")
        if stored.view.expires_at <= now and stored.view.status != AuthAttemptStatus.CANCELED:
            stored.view = stored.view.model_copy(update={"status": AuthAttemptStatus.EXPIRED})
            stored.qr = None
        return stored

    def get(self, **context: object) -> AuthAttemptView:
        with self._lock:
            return self._get(**context).view

    def publish_provider_qr(self, provider_payload: SecretStr, **context: object) -> AuthAttemptView:
        """Adapter-only call after obtaining a QR from the provider, never from UI input."""
        if not isinstance(provider_payload, SecretStr) or not provider_payload.get_secret_value():
            raise ValueError("provider_qr_required")
        with self._lock:
            stored = self._get(**context)
            if stored.view.status != AuthAttemptStatus.AWAITING_PROVIDER:
                raise AuthAttemptUnavailable("auth_attempt_not_awaiting_provider")
            stored.qr = provider_payload
            stored.view = stored.view.model_copy(update={"status": AuthAttemptStatus.AWAITING_QR})
            return stored.view

    def reveal_qr(self, **context: object) -> SecretStr:
        """Serve only via authorized private UI with Cache-Control: no-store."""
        with self._lock:
            stored = self._get(**context)
            if stored.view.status != AuthAttemptStatus.AWAITING_QR or stored.qr is None:
                raise AuthAttemptUnavailable("qr_unavailable")
            return stored.qr

    def cancel(self, **context: object) -> AuthAttemptView:
        with self._lock:
            stored = self._get(**context)
            stored.qr = None
            if stored.view.status != AuthAttemptStatus.EXPIRED:
                stored.view = stored.view.model_copy(update={"status": AuthAttemptStatus.CANCELED})
            return stored.view
