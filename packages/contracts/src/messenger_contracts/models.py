"""Versioned wire contracts; no browser or provider SDK dependencies."""

from datetime import datetime
from enum import StrEnum
from typing import Annotated, Literal
from uuid import UUID

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, StrictBool, StrictInt, StrictStr, field_validator

OpaqueId = Annotated[StrictStr, Field(min_length=1, max_length=512)]
Generation = Annotated[StrictInt, Field(ge=1)]


class WireModel(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class ConnectorType(StrEnum):
    SIMULATOR = "simulator"
    WEB_CHAT = "web_chat"
    TELEGRAM_BOT_API = "telegram_bot_api"
    EMAIL = "email"
    MAX_WEB = "max_web"
    MAX_BOT_API = "max_bot_api"
    MAX_OPEN_CLIENT = "max_open_client"
    WHATSAPP_WEB = "whatsapp_web"
    WHATSAPP_CLOUD = "whatsapp_cloud"


class CapabilitySupport(StrEnum):
    SUPPORTED = "supported"
    PARTIAL = "partial"
    UNSUPPORTED = "unsupported"
    UNVERIFIED = "unverified"


class Capability(WireModel):
    support: CapabilitySupport
    evidence: StrictStr
    checked_on: Literal["2026-09-29", "2026-12-01", "2026-12-02", "2026-12-03"] = "2026-09-29"


class ConnectorCapabilities(WireModel):
    schema_version: Literal["v1"] = "v1"
    connector_type: ConnectorType
    connector_version: Literal["0.1.0"] = "0.1.0"
    availability: Literal["simulator_only", "hosted", "prototype", "disabled", "requires_access"]
    synthetic: StrictBool
    features: dict[str, Capability]


class TextPayload(WireModel):
    kind: Literal["text"] = "text"
    text: Annotated[StrictStr, Field(min_length=1, max_length=4000)]


class SendTextCommand(WireModel):
    schema_version: Literal["v1"] = "v1"
    command_type: Literal["send_text"] = "send_text"
    command_id: UUID
    tenant_id: UUID
    account_id: UUID
    connection_generation: Generation
    provider_chat_id: OpaqueId
    payload: TextPayload
    expires_at: AwareDatetime


class _Destination(WireModel):
    id: OpaqueId

    @field_validator("id")
    @classmethod
    def valid_id(cls, value):
        if "\0" in value:
            raise ValueError("invalid_destination_identifier")
        try:
            value.encode("utf-8")
        except UnicodeError:
            raise ValueError("invalid_destination_identifier") from None
        return value


class ChatDestination(_Destination):
    kind: Literal["chat"]


class UserDestination(_Destination):
    kind: Literal["user"]


WireDestination = Annotated[ChatDestination | UserDestination, Field(discriminator="kind")]


class SendTextCommandV2(WireModel):
    schema_version: Literal["v2"] = "v2"
    command_type: Literal["send_text"] = "send_text"
    command_id: UUID
    tenant_id: UUID
    account_id: UUID
    connection_id: UUID
    connection_generation: Generation
    destination: WireDestination
    payload: TextPayload
    expires_at: AwareDatetime


class MessageStatus(StrEnum):
    ACCEPTED = "accepted"
    QUEUED = "queued"
    SENDING = "sending"
    PROVIDER_ACCEPTED = "provider_accepted"
    DELIVERED = "delivered"
    READ = "read"
    FAILED = "failed"
    CANCELED = "canceled"
    OUTCOME_UNKNOWN = "outcome_unknown"
    EXPIRED = "expired"


class MessageEvent(WireModel):
    schema_version: Literal["v1"] = "v1"
    event_type: Literal["message.status_changed"] = "message.status_changed"
    event_id: UUID
    command_id: UUID
    tenant_id: UUID
    account_id: UUID
    connection_generation: Generation
    provider_chat_id: OpaqueId
    provider_message_id: OpaqueId | None = None
    status: MessageStatus
    error_code: Annotated[StrictStr, Field(pattern=r"^[a-z_]{1,64}$")] | None = None
    occurred_at: AwareDatetime
    synthetic: StrictBool


class MessageEventV2(WireModel):
    schema_version: Literal["v2"] = "v2"
    event_type: Literal["message.status_changed"] = "message.status_changed"
    event_id: UUID
    command_id: UUID
    tenant_id: UUID
    account_id: UUID
    connection_id: UUID
    connection_generation: Generation
    destination: WireDestination
    observed_provider_chat_id: OpaqueId | None = None
    provider_message_id: OpaqueId | None = None
    status: MessageStatus
    error_code: Annotated[StrictStr, Field(pattern=r"^[a-z_]{1,64}$")] | None = None
    occurred_at: AwareDatetime
    synthetic: StrictBool


class ProviderIdentity(WireModel):
    connector_type: ConnectorType
    provider_account_id: OpaqueId
    verified_at: AwareDatetime
    is_bot: StrictBool
    # Identity verification is not equivalent to a ready messaging connection.
    evidence: Literal["max_get_me"]


def require_aware(now: datetime) -> None:
    if now.tzinfo is None or now.utcoffset() is None:
        raise ValueError("timezone_required")
