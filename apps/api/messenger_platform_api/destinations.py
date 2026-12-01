"""Public addressing and versioned admission hashes; IDs remain opaque strings."""
import hashlib
import json
from typing import TypeAlias

from pydantic import Field, StrictStr, field_validator

from messenger_contracts.models import ChatDestination, UserDestination, WireModel


class LegacyChatDestination(WireModel):
    chat_id: StrictStr = Field(min_length=1, max_length=512)

    @field_validator("chat_id")
    @classmethod
    def valid_id(cls, value):
        if "\0" in value:
            raise ValueError("invalid_destination_identifier")
        try:
            value.encode("utf-8")
        except UnicodeError:
            raise ValueError("invalid_destination_identifier") from None
        return value


PublicDestination: TypeAlias = LegacyChatDestination | ChatDestination | UserDestination


def destination_parts(destination):
    if isinstance(destination, LegacyChatDestination):
        return "chat", destination.chat_id
    return destination.kind, destination.id


def message_destination_view(row):
    if row["destination_kind"] == "chat":
        return {"chat_id": row["destination_id"]}
    return {"kind": "user", "id": row["destination_id"]}


def send_request_hash(body, version):
    payload = body.model_dump(mode="json")
    kind, identifier = destination_parts(body.destination)
    if version == 1:
        # The pre-expand model serialized exactly this legacy object including
        # optional defaults. Typed chat requests may replay those old commands.
        if kind != "chat":
            return None
        payload["destination"] = {"chat_id": identifier}
    elif version == 2:
        payload["destination"] = {"kind": kind, "id": identifier}
    else:
        raise ValueError("request_hash_version_not_supported")
    canonical = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode()).hexdigest()
