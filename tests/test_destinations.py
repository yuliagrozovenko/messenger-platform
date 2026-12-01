import hashlib
import json
from datetime import timedelta
from uuid import UUID, uuid4

import pytest
from pydantic import ValidationError
from sqlalchemy import select, update

from messenger_contracts import SendTextCommand, SendTextCommandV2, TextPayload
from messenger_platform_api import models as m
from messenger_platform_api.db import tenant_session
from messenger_platform_api.destinations import destination_parts, send_request_hash
from messenger_platform_api.main import SendRequest
from messenger_platform_api.security import utcnow
from test_postgres import db_case as db_case


def request(destination):
    return SendRequest(account_id=UUID("11111111-1111-1111-1111-111111111111"),
        destination=destination, content={"type": "text", "text": "Synthetic addressing"})


@pytest.mark.parametrize("identifier", ["9007199254740993", "-9223372036854775808", "business:0001:no-phone"])
def test_destination_strings_preserve_identity(identifier):
    for kind in ("user", "chat"):
        body = request({"kind": kind, "id": identifier})
        assert destination_parts(body.destination) == (kind, identifier)
        assert SendRequest.model_validate_json(body.model_dump_json()) == body


@pytest.mark.parametrize("destination", [
    {"chat_id": 9007199254740993}, {"kind": "user", "id": 9007199254740993},
    {"kind": "chat", "id": 1.0}, {"kind": "user", "id": True},
    {"kind": "user", "id": ""}, {"kind": "chat", "id": "a" * 513},
    {"kind": "group", "id": "1"}, {"kind": "user", "id": "1", "chat_id": "1"},
    {"chat_id": "1", "kind": "chat"}, {"kind": "chat", "id": "nul\0id"},
    {"chat_id": "\ud800"}, {"kind": "user", "id": "\ud800"},
])
def test_public_address_does_not_coerce_or_guess(destination):
    with pytest.raises(ValidationError):
        request(destination)


def test_hash_versions_preserve_frozen_legacy_serialization_and_normalize_chat():
    body = request({"chat_id": "same-provider-chat-id"})
    frozen_legacy_payload = {"account_id": "11111111-1111-1111-1111-111111111111",
        "destination": {"chat_id": "same-provider-chat-id"},
        "content": {"type": "text", "text": "Synthetic addressing"},
        "client_reference": None, "expires_at": None, "not_before": None, "queue_if_offline": False}
    expected = hashlib.sha256(json.dumps(frozen_legacy_payload, ensure_ascii=False, sort_keys=True,
        separators=(",", ":")).encode()).hexdigest()
    typed = request({"kind": "chat", "id": "same-provider-chat-id"})
    user = request({"kind": "user", "id": "same-provider-chat-id"})
    assert send_request_hash(body, 1) == send_request_hash(typed, 1) == expected
    assert send_request_hash(body, 2) == send_request_hash(typed, 2)
    assert send_request_hash(user, 2) != send_request_hash(typed, 2)
    assert send_request_hash(user, 1) is None
    with pytest.raises(ValueError, match="request_hash_version_not_supported"):
        send_request_hash(body, 3)


def test_v2_command_carries_connection_and_user_destination_without_chat_substitution():
    command = SendTextCommandV2(command_id=uuid4(), tenant_id=uuid4(), account_id=uuid4(), connection_id=uuid4(),
        connection_generation=3, destination={"kind": "user", "id": "9007199254740993"},
        payload=TextPayload(text="Synthetic contract"), expires_at=utcnow() + timedelta(minutes=1))
    assert SendTextCommandV2.model_validate_json(command.model_dump_json()) == command
    assert command.destination.id == "9007199254740993"
    assert "provider_chat_id" not in command.model_dump()
    with pytest.raises(ValidationError):
        SendTextCommand.model_validate_json(command.model_dump_json())
    with pytest.raises(ValidationError):
        SendTextCommandV2.model_validate({**command.model_dump(), "schema_version": "v1"})
    with pytest.raises(ValidationError):
        SendTextCommandV2.model_validate({**command.model_dump(), "connection_id": None})


async def test_new_chat_representation_replays_same_durable_command_and_usage(db_case):
    case = db_case
    first = await case.client.post("/v1/messages", headers=case.headers(), json=case.body())
    assert first.status_code == 202
    replay = await case.client.post("/v1/messages", headers=case.headers(), json=case.body(
        destination={"kind": "chat", "id": "same-provider-chat-id"}))
    assert replay.status_code == 202 and replay.json()["message_id"] == first.json()["message_id"]
    user = await case.client.post("/v1/messages", headers=case.headers(), json=case.body(
        destination={"kind": "user", "id": "same-provider-chat-id"}))
    assert user.status_code == 409 and user.json()["error"]["code"] == "idempotency_conflict"
    unsupported = await case.client.post("/v1/messages", headers=case.headers(idem="user-new"), json=case.body(
        destination={"kind": "user", "id": "9007199254740993"}))
    assert unsupported.status_code == 409 and unsupported.json()["error"]["code"] == "capability_not_supported"
    async with tenant_session(case.engine, UUID(case.a["tenant_id"])) as session:
        row = (await session.execute(select(m.messages))).mappings().one()
        assert (row["destination_kind"], row["destination_id"], row["request_hash_version"]) == (
            "chat", "same-provider-chat-id", 2)
        assert (await session.execute(select(m.usage))).mappings().one()["state"] == "reserved"
        quota = (await session.execute(select(m.quotas))).mappings().one()
        assert quota["reserved"] == 1


async def test_frozen_legacy_hash_replays_after_readiness_and_quota_changed(db_case):
    case = db_case
    first = await case.client.post("/v1/messages", headers=case.headers(), json=case.body())
    assert first.status_code == 202
    old_payload = {**case.body(), "client_reference": None, "expires_at": None,
        "not_before": None, "queue_if_offline": False}
    old_hash = hashlib.sha256(json.dumps(old_payload, ensure_ascii=False, sort_keys=True,
        separators=(",", ":")).encode()).hexdigest()
    async with tenant_session(case.engine, UUID(case.a["tenant_id"])) as session:
        await session.execute(update(m.messages).values(request_hash_version=1, request_hash=old_hash))
        await session.execute(update(m.accounts).values(status="disconnected"))
        await session.execute(update(m.quotas).values(send_limit=0))
    for destination in ({"chat_id": "same-provider-chat-id"}, {"kind": "chat", "id": "same-provider-chat-id"}):
        replay = await case.client.post("/v1/messages", headers=case.headers(), json=case.body(destination=destination))
        assert replay.status_code == 202 and replay.json()["message_id"] == first.json()["message_id"]
    conflict = await case.client.post("/v1/messages", headers=case.headers(), json=case.body(
        content={"type": "text", "text": "Different request"}))
    assert conflict.status_code == 409 and conflict.json()["error"]["code"] == "idempotency_conflict"
