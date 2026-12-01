from datetime import datetime, timedelta, timezone
from uuid import uuid4

import pytest
from pydantic import ValidationError

from messenger_contracts import MessageStatus, SendTextCommand, TextPayload
from messenger_contracts.capabilities import capabilities_for
from messenger_contracts.simulator import DeterministicSimulator, StaleGeneration

NOW = datetime(2026, 9, 29, 1, 0, tzinfo=timezone.utc)


def command(**overrides):
    return SendTextCommand(**{
        "command_id": uuid4(), "tenant_id": uuid4(), "account_id": uuid4(),
        "connection_generation": 7, "provider_chat_id": "business:9007199254740993",
        "payload": TextPayload(text="Synthetic fixture"), "expires_at": NOW + timedelta(minutes=5),
        **overrides,
    })


@pytest.mark.parametrize("override", [
    {"schema_version": "v2"}, {"provider_chat_id": 9007199254740993},
    {"connection_generation": "7"}, {"connection_generation": True},
    {"connection_generation": 0}, {"expires_at": NOW.replace(tzinfo=None)},
    {"payload": {"kind": "image", "text": "wrong"}}, {"payload": {"kind": "text", "text": ""}},
    {"payload": {"kind": "text", "text": 12}}, {"unexpected": "reject"},
])
def test_wire_contract_rejects_invalid_input(override):
    with pytest.raises(ValidationError):
        command(**override)


def test_opaque_id_and_json_roundtrip():
    value = command(provider_chat_id="0001:business-scoped:no-phone")
    assert SendTextCommand.model_validate_json(value.model_dump_json()) == value
    assert value.provider_chat_id == "0001:business-scoped:no-phone"


def test_simulator_deterministic_scoped_and_never_delivered():
    simulator = DeterministicSimulator()
    value = command()
    first = simulator.execute(value, active_generation=7, now=NOW)
    assert first == simulator.execute(value, active_generation=7, now=NOW)
    assert first.status == MessageStatus.PROVIDER_ACCEPTED
    assert first.synthetic is True
    second = simulator.execute(value.model_copy(update={"tenant_id": uuid4()}), active_generation=7, now=NOW)
    assert first.event_id != second.event_id
    assert first.provider_message_id != second.provider_message_id


def test_stale_generation_and_expiry_fence_execution():
    simulator = DeterministicSimulator()
    with pytest.raises(StaleGeneration):
        simulator.execute(command(), active_generation=8, now=NOW)
    event = simulator.execute(command(expires_at=NOW), active_generation=7, now=NOW)
    assert event.status == "expired"
    assert event.provider_message_id is None


def test_ambiguous_result_does_not_claim_delivery():
    event = DeterministicSimulator().execute(command(), active_generation=7, now=NOW, outcome="outcome_unknown")
    assert event.status == "outcome_unknown"
    assert event.provider_message_id is None
    assert event.error_code == "simulated_ambiguous_result"


def test_real_connector_capabilities_are_not_live_claims():
    for connector in ("max_web", "max_bot_api", "max_open_client", "whatsapp_web", "whatsapp_cloud"):
        caps = capabilities_for(connector)
        assert caps.synthetic is False
        assert caps.features["send_text"].support == "unverified"
        assert caps.availability != "simulator_only"
