"""Pure deterministic test adapter. It never contacts a messenger."""

from datetime import datetime
from typing import Literal
from uuid import NAMESPACE_URL, uuid5

from .models import MessageEvent, MessageStatus, SendTextCommand, require_aware


class StaleGeneration(ValueError):
    def __init__(self) -> None:
        super().__init__("stale_connection_generation")


class DeterministicSimulator:
    def execute(
        self,
        command: SendTextCommand,
        *,
        active_generation: int,
        now: datetime,
        outcome: Literal["accepted", "outcome_unknown", "failed"] = "accepted",
    ) -> MessageEvent:
        require_aware(now)
        if type(active_generation) is not int or active_generation < 1:
            raise ValueError("invalid_active_generation")
        if command.connection_generation != active_generation:
            raise StaleGeneration()
        if outcome not in {"accepted", "outcome_unknown", "failed"}:
            raise ValueError("unknown_simulator_outcome")
        if command.expires_at <= now:
            status, error = MessageStatus.EXPIRED, "command_expired"
        elif outcome == "outcome_unknown":
            status, error = MessageStatus.OUTCOME_UNKNOWN, "simulated_ambiguous_result"
        elif outcome == "failed":
            status, error = MessageStatus.FAILED, "simulated_provider_rejection"
        else:
            status, error = MessageStatus.PROVIDER_ACCEPTED, None
        scope = f"{command.tenant_id}/{command.account_id}/{command.command_id}"
        return MessageEvent(
            event_id=uuid5(NAMESPACE_URL, f"messenger-simulator/v1/{scope}/{status}"),
            command_id=command.command_id,
            tenant_id=command.tenant_id,
            account_id=command.account_id,
            connection_generation=command.connection_generation,
            provider_chat_id=command.provider_chat_id,
            provider_message_id=(f"sim:{uuid5(NAMESPACE_URL, scope)}"
                                 if status == MessageStatus.PROVIDER_ACCEPTED else None),
            status=status,
            error_code=error,
            occurred_at=now,
            synthetic=True,
        )
