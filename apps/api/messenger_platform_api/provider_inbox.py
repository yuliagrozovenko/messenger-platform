"""Authenticated internal ingestion. All real connector types remain disabled.

The simulator-only evidence path exists for local contract/integration tests. It
does not make synthetic delivered/read statuses available through the send worker.
"""
import hashlib
import json
import secrets
from dataclasses import dataclass
from datetime import timedelta
from typing import Annotated, Literal
from uuid import UUID, uuid4

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field
from sqlalchemy import func, insert, select, text, update

from . import models as m
from .db import tenant_session
from .inbox_models import connector_credentials, provider_inbox, delivery_evidence
from .security import utcnow, verify_key
from .webhook_policy import eligible_endpoints
from .inbox import ensure_conversation, allocate_message_link
from .email_test import EMAIL, EMAIL_DOMAIN, IncomingEmail, email_test_available, incoming_email_destination, email_test_mailbox
from .telegram_test import TELEGRAM_BOT, telegram_test_available


class IngressError(Exception):
    def __init__(self, code, status_code=409):
        self.code, self.status_code = code, status_code


class StrictEvent(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    provider_event_id: str = Field(min_length=1, max_length=512)
    provider_message_id: str = Field(min_length=1, max_length=512)
    provider_chat_id: str = Field(min_length=1, max_length=512)
    occurred_at: AwareDatetime


class IncomingText(StrictEvent):
    kind: Literal["incoming_text"] = "incoming_text"
    text: str = Field(min_length=1, max_length=4000)
    source: Literal["live", "history_import"] = "live"


class ReceiptProof(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    kind: Literal["simulator_fixture", "authenticated_provider_receipt"]
    provider_status: str = Field(min_length=1, max_length=128)
    reference: str = Field(min_length=1, max_length=512)


class StatusReceipt(StrictEvent):
    kind: Literal["message_status"] = "message_status"
    status: Literal["provider_accepted", "delivered", "read", "failed"]
    command_id: UUID | None = None
    evidence: ReceiptProof


ProviderEvent = Annotated[IncomingText | StatusReceipt, Field(discriminator="kind")]


@dataclass(frozen=True)
class ConnectorGrant:
    credential_id: UUID
    tenant_id: UUID
    account_id: UUID
    generation: int
    connector_type: str
    grant_proof: UUID


def parse_connector_token(token):
    parts = token.split("_", 3)
    if len(parts) != 4 or parts[0] != "ci" or len(parts[3]) < 32:
        raise IngressError("invalid_connector_credential", 401)
    try:
        return UUID(hex=parts[1]), UUID(hex=parts[2])
    except ValueError:
        raise IngressError("invalid_connector_credential", 401) from None


def require_enabled(connector_type, settings):
    if connector_type == TELEGRAM_BOT and telegram_test_available(settings):
        return
    if connector_type == EMAIL and email_test_available(settings):
        return
    if connector_type != "simulator" or settings.environment not in ("development", "test"):
        raise IngressError("connector_ingress_disabled")


async def issue_connector_credential(engine, settings, *, tenant_id, account_id, generation,
                                     actor_user_id=None, lifetime_seconds=3600):
    """Trusted controller/CLI call only. Never expose this as a customer mint route."""
    if not 60 <= lifetime_seconds <= 3600:
        raise ValueError("Connector grant TTL must be between 60 and 3600 seconds")
    credential_id, proof = uuid4(), uuid4()
    token = f"ci_{tenant_id.hex}_{credential_id.hex}_{secrets.token_urlsafe(32)}"
    async with tenant_session(engine, tenant_id) as session:
        account = (await session.execute(select(m.accounts).where(m.accounts.c.id == account_id)
            .with_for_update(key_share=True))).mappings().first()
        if account is None:
            raise IngressError("account_not_found", 404)
        require_enabled(account["connector_type"], settings)
        if account["status"] in ("deleting", "deleted", "suspended"):
            raise IngressError("account_ingress_disabled")
        if account["generation"] != generation:
            raise IngressError("stale_generation")
        expires_at = utcnow() + timedelta(seconds=lifetime_seconds)
        await session.execute(insert(connector_credentials).values(id=credential_id, tenant_id=tenant_id,
            account_id=account_id, generation=generation, connector_type=account["connector_type"],
            verifier=hashlib.sha256(token.encode()).hexdigest(), grant_proof=proof, expires_at=expires_at))
        await session.execute(insert(m.audit).values(id=uuid4(), tenant_id=tenant_id, actor_user_id=actor_user_id,
            action="connector.credential.issued", object_id=credential_id))
    return {"token": token, "credential_id": str(credential_id), "grant_proof": str(proof),
            "tenant_id": str(tenant_id), "account_id": str(account_id), "generation": generation,
            "expires_at": expires_at.isoformat(), "synthetic": True}


async def authenticate_connector(session, token, settings, *, lock=False):
    tenant_id, credential_id = parse_connector_token(token)
    query = select(connector_credentials).where(connector_credentials.c.id == credential_id)
    if lock:
        query = query.with_for_update(read=True)
    row = (await session.execute(query)).mappings().first()
    checked_at = await session.scalar(select(func.clock_timestamp()))
    if row is None or not verify_key(token, row["verifier"]) or row["revoked_at"] or row["expires_at"] <= checked_at:
        raise IngressError("invalid_connector_credential", 401)
    require_enabled(row["connector_type"], settings)
    return ConnectorGrant(credential_id, tenant_id, row["account_id"], row["generation"], row["connector_type"], row["grant_proof"])


async def publish_event(session, message, *, generation, event_type, occurred_at, payload):
    tenant_id, account_id = message["tenant_id"], message["account_id"]
    sequence = (await session.execute(update(m.accounts).where(m.accounts.c.id == account_id)
        .values(next_sequence=m.accounts.c.next_sequence + 1).returning(m.accounts.c.next_sequence))).scalar_one()
    event_id = uuid4()
    body = {"schema_version": "v1", "event_id": str(event_id), "workspace_id": str(tenant_id),
        "account_id": str(account_id), "connection_generation": generation,
        "event_type": event_type, "account_sequence": sequence, "occurred_at": occurred_at.isoformat(),
        "received_at": utcnow().isoformat(), "synthetic": message["synthetic"], "payload": payload}
    await session.execute(insert(m.events).values(id=event_id, tenant_id=tenant_id, account_id=account_id,
        message_id=message["id"], sequence=sequence, event_type=event_type, body=body))
    endpoints = (await session.execute(select(m.webhook_endpoints.c.id).where(
        m.webhook_endpoints.c.account_id == account_id, eligible_endpoints()))).scalars()
    for endpoint_id in endpoints:
        await session.execute(insert(m.deliveries).values(id=uuid4(), tenant_id=tenant_id,
            account_id=account_id, endpoint_id=endpoint_id, event_id=event_id, state="pending"))


async def apply_incoming(session, grant, event, receipt_id, account, settings):
    existing = (await session.execute(select(m.messages).where(m.messages.c.account_id == grant.account_id,
        m.messages.c.direction == "inbound", m.messages.c.chat_id == event.provider_chat_id,
        m.messages.c.provider_message_id == event.provider_message_id))).mappings().first()
    if existing:
        if existing["text"] != event.text:
            return "quarantined", "incoming_identity_conflict", existing["id"]
        return "duplicate_message", None, existing["id"]
    message_id = uuid4()
    conversation = await ensure_conversation(session, tenant_id=grant.tenant_id, account_id=grant.account_id,
        destination_kind="chat", destination_id=event.provider_chat_id, synthetic=True,
        authenticated_incoming=True)
    from .inbox_realtime import append_refresh, prepare_stream
    realtime = await prepare_stream(session, grant.tenant_id, grant.account_id, synthetic=True)
    linkage = await allocate_message_link(session, conversation, source=event.source, direction="inbound",
                                          incoming_text=event.text)
    message = (await session.execute(insert(m.messages).values(id=message_id, tenant_id=grant.tenant_id,
        account_id=grant.account_id, actor_origin="external_contact", direction="inbound", source=event.source,
        chat_id=event.provider_chat_id, destination_kind="chat", destination_id=event.provider_chat_id,
        synthetic=True, text=event.text, status="received", provider_message_id=event.provider_message_id,
        provider_timestamp=event.occurred_at, **linkage)
        .returning(m.messages))).mappings().one()
    # History is persisted for explicit viewing. It triggers no live callbacks,
    # automatic responses, quota reservation, usage event, or event-log notification.
    if event.source == "live":
        if conversation["last_inbound_live_sequence"] == 0:
            from .inbox_auto_reply import queue_first_auto_reply
            await queue_first_auto_reply(session, account, message, settings)
        await publish_event(session, message, generation=grant.generation, event_type="message.received", occurred_at=event.occurred_at,
            payload={"message_id": str(message_id), "provider_message_id": event.provider_message_id,
                     "destination": {"chat_id": event.provider_chat_id}, "content": {"type": "text", "text": event.text},
                     "direction": "inbound", "source": "live", "receipt_id": str(receipt_id)})
    await append_refresh(session, realtime, ("list", "thread", "attention"))
    return "processed", None, message_id


STATUS_RANK = {"queued": 0, "sending": 0, "outcome_unknown": 0, "provider_accepted": 1, "delivered": 2, "read": 3}


async def apply_status(session, grant, event, receipt_id, settings):
    # Only explicit simulator fixtures are supported today. A real connector must
    # verify its provider's receipt protocol before its feature gate is enabled.
    if grant.connector_type == "simulator" and event.evidence.kind != "simulator_fixture":
        return "quarantined", "evidence_kind_not_supported", None
    if grant.connector_type == "simulator" and event.evidence.provider_status != event.status:
        return "quarantined", "evidence_status_mismatch", None
    if event.status in ("delivered", "read") and settings.environment != "test":
        return "quarantined", "synthetic_receipts_test_only", None
    query = select(m.messages).where(m.messages.c.account_id == grant.account_id,
        m.messages.c.direction == "outbound", m.messages.c.chat_id == event.provider_chat_id)
    query = query.where(m.messages.c.operation_id == event.command_id) if event.command_id else query.where(
        m.messages.c.provider_message_id == event.provider_message_id)
    rows = (await session.execute(query.limit(2))).mappings().all()
    if len(rows) != 1:
        return "quarantined", "provider_message_mapping_unknown" if not rows else "provider_message_mapping_ambiguous", None
    # Match send/worker ordering even when late evidence settles an old period.
    from .inbox import lock_message_conversation
    await lock_message_conversation(session, rows[0])
    queued_operation = await session.scalar(select(m.outbox.c.id).where(m.outbox.c.message_id == rows[0]["id"])
        .with_for_update())
    if queued_operation is None:
        return "quarantined", "send_operation_missing", rows[0]["id"]
    message = (await session.execute(select(m.messages).where(m.messages.c.id == rows[0]["id"])
        .with_for_update())).mappings().one()
    if message["provider_message_id"] and message["provider_message_id"] != event.provider_message_id:
        return "quarantined", "provider_message_identity_conflict", message["id"]
    current = message["status"]
    if event.status == "failed":
        applied = current in ("queued", "sending", "outcome_unknown", "provider_accepted")
    else:
        applied = current in STATUS_RANK and STATUS_RANK[event.status] > STATUS_RANK[current]
    await session.execute(insert(delivery_evidence).values(id=uuid4(), tenant_id=grant.tenant_id,
        account_id=grant.account_id, message_id=message["id"], receipt_id=receipt_id, status=event.status,
        proof={**event.evidence.model_dump(), "grant_proof": str(grant.grant_proof),
               "synthetic": grant.connector_type == "simulator"}, occurred_at=event.occurred_at, applied=applied))
    if not applied:
        return "evidence_recorded", None, message["id"]
    from .inbox_realtime import append_refresh, prepare_stream
    realtime = await prepare_stream(session, grant.tenant_id, grant.account_id, synthetic=message["synthetic"])
    await session.execute(update(m.messages).where(m.messages.c.id == message["id"]).values(status=event.status,
        provider_message_id=event.provider_message_id, error_code="provider_failed" if event.status == "failed" else None,
        reply_confirmed_at=func.coalesce(m.messages.c.reply_confirmed_at,
            func.clock_timestamp()) if event.status != "failed" else m.messages.c.reply_confirmed_at,
        updated_at=utcnow()))
    from .inbox import advance_answered_attention
    await advance_answered_attention(session, message, event.status)
    # Evidence may reconcile outcome_unknown. It does not create another send attempt.
    await session.execute(update(m.outbox).where(m.outbox.c.message_id == message["id"]).values(state="done", claim_expires_at=None))
    await session.execute(update(m.attempts).where(m.attempts.c.message_id == message["id"]).values(status=event.status, finished_at=utcnow()))
    from .billing_usage import settle_send
    await settle_send(session, grant.tenant_id, message["id"], committed=event.status != "failed")
    await publish_event(session, message, generation=grant.generation, event_type="message.status_changed", occurred_at=event.occurred_at,
        payload={"message_id": str(message["id"]), "status": event.status,
                 "provider_message_id": event.provider_message_id, "evidence_receipt_id": str(receipt_id), "source": "live"})
    await append_refresh(session, realtime, ("list", "thread", "attention"))
    return "processed", None, message["id"]


async def ingest_event(engine, settings, token, event: IncomingText | StatusReceipt | IncomingEmail, *, connector_type="simulator"):
    tenant_id, _ = parse_connector_token(token)
    payload = event.model_dump(mode="json")
    payload_hash = hashlib.sha256(json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
    async with tenant_session(engine, tenant_id) as session:
        grant = await authenticate_connector(session, token, settings)
        if grant.connector_type != connector_type:
            raise IngressError("invalid_connector_credential", 401)
        if connector_type == TELEGRAM_BOT and (not isinstance(event, IncomingText) or event.source != "live"):
            raise IngressError("invalid_provider_event", 422)
        if isinstance(event, IncomingEmail) != (connector_type == EMAIL):
            raise IngressError("invalid_provider_event", 422)
        # Same lock order as the worker: account before message. A generation
        # change and receipt processing cannot silently race under this boundary.
        account = (await session.execute(select(m.accounts).where(m.accounts.c.id == grant.account_id)
            .with_for_update(key_share=True))).mappings().first()
        if account is None:
            raise IngressError("account_not_found", 404)
        # The account lock can wait behind another transaction. Re-read the
        # credential after that wait so an intervening revocation takes effect.
        grant = await authenticate_connector(session, token, settings)
        if account["generation"] != grant.generation:
            raise IngressError("stale_generation")
        if account["connector_type"] != grant.connector_type:
            raise IngressError("connector_identity_mismatch")
        if account["status"] in ("deleting", "deleted", "suspended"):
            raise IngressError("account_ingress_disabled")
        if connector_type in {TELEGRAM_BOT, EMAIL} and account["status"] != "connected":
            raise IngressError("account_ingress_disabled")
        if isinstance(event, IncomingEmail) and event.mailbox != email_test_mailbox(account["id"]):
            raise IngressError("email_mailbox_mismatch")
        receipts = select(provider_inbox).where(provider_inbox.c.account_id == grant.account_id,
            provider_inbox.c.connector_type == grant.connector_type,
            provider_inbox.c.event_kind == event.kind, provider_inbox.c.provider_event_id == event.provider_event_id)
        if connector_type != EMAIL:
            receipts = receipts.where(provider_inbox.c.generation == grant.generation)
        existing = (await session.execute(receipts)).mappings().first()
        if existing:
            if existing["payload_hash"] != payload_hash:
                raise IngressError("provider_event_conflict")
            await authenticate_connector(session, token, settings, lock=True)
            return {"receipt_id": str(existing["id"]), "state": existing["state"], "duplicate": True,
                    "message_id": str(existing["message_id"]) if existing["message_id"] else None,
                    "error_code": existing["error_code"], "synthetic": True}
        projection = event
        if isinstance(event, IncomingEmail):
            destination = await incoming_email_destination(session, account["id"], event)
            if destination is None:
                raise IngressError("email_thread_unavailable")
            projection = IncomingText(provider_event_id=event.message_id, provider_message_id=event.message_id,
                provider_chat_id=destination, occurred_at=event.occurred_at, text=event.text)
        receipt_id = uuid4()
        await session.execute(insert(provider_inbox).values(id=receipt_id, tenant_id=grant.tenant_id,
            account_id=grant.account_id, generation=grant.generation, connector_type=grant.connector_type,
            credential_id=grant.credential_id, provider_event_id=event.provider_event_id, event_kind=event.kind,
            payload_hash=payload_hash, payload=payload, state="received"))
        if isinstance(projection, IncomingText):
            state, code, message_id = await apply_incoming(session, grant, projection, receipt_id, account, settings)
        else:
            state, code, message_id = await apply_status(session, grant, projection, receipt_id, settings)
        await session.execute(update(provider_inbox).where(provider_inbox.c.id == receipt_id).values(
            state=state, error_code=code, message_id=message_id, processed_at=utcnow()))
        result = {"receipt_id": str(receipt_id), "state": state, "duplicate": state == "duplicate_message",
                  "message_id": str(message_id) if message_id else None, "error_code": code, "synthetic": True}
        await session.execute(text("SET CONSTRAINTS ALL IMMEDIATE"))
        await authenticate_connector(session, token, settings, lock=True)
    # Acknowledgement happens only after receipt + projection + events commit.
    return result


async def ingest_telegram_update(engine, settings, token, body):
    from messenger_contracts.telegram import TelegramContractError, read_update
    try:
        incoming = read_update(body)
    except TelegramContractError as error:
        raise IngressError(str(error), 422) from None
    event = IncomingText(provider_event_id=str(incoming.update_id), provider_message_id=str(incoming.message_id),
        provider_chat_id=str(incoming.chat_id), occurred_at=incoming.occurred_at, text=incoming.text)
    return await ingest_event(engine, settings, token, event, connector_type=TELEGRAM_BOT)


async def ingest_email_message(engine, settings, token, body):
    from messenger_contracts.email_text import EmailContractError, read_email
    try:
        email = read_email(body)
    except EmailContractError as error:
        raise IngressError(str(error), 422) from None
    if email.sender == email.mailbox or email.message_id.endswith(f"@{EMAIL_DOMAIN}>"):
        raise IngressError("invalid_email_sender_identity", 422)
    event = IncomingEmail.model_validate(email, from_attributes=True)
    return await ingest_event(engine, settings, token, event, connector_type=EMAIL)
