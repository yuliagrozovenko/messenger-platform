"""Durable MAX text dispatch for an explicitly injected, synthetic HTTP adapter.

The normal worker has no MAX adapter. A database lease fences state changes; it
does not prove a paused process stopped. Unknown effects therefore block automatic
owner takeover. Provider I/O happens only after the started transaction commits.
"""
import asyncio
from dataclasses import dataclass
from datetime import datetime, timedelta
from uuid import UUID, uuid4

import httpx
from fastapi import HTTPException
from pydantic import ValidationError
from sqlalchemy import and_, func, insert, or_, select, text, update
from sqlalchemy.dialects.postgresql import insert as pg_insert

from messenger_connector_max.text_transport import (
    ChatDestination, MaxBotTextTransport, MaxContractError, SendResult, UserDestination,
    message_id, opaque_int64, text_value, verified_bot_id,
)
from messenger_contracts import ConnectorType, ProviderIdentity, SendTextCommandV2, TextPayload
from messenger_platform_api import connection_models as cm, dispatch_models as dm, models as m
from messenger_platform_api.db import tenant_session
from messenger_platform_api.max_connections import connection_ready, decrypt_connection_token
from messenger_platform_api.inbox import lock_message_conversation, dispatch_policy_error
from messenger_platform_api.billing_entitlements import (lock_subscription,
    dispatch_error as billing_dispatch_error, subscription_error, financial_period_error)

LEASE_SECONDS = 60
DESTINATION_INTERVAL = timedelta(milliseconds=500)
MAX_PREPARATION_ATTEMPTS = 8
RESULT_FIELDS = ("synthetic", "status", "provider_message_id", "observed_provider_chat_id",
    "occurred_at", "http_status", "error_code")
# Match the bounded recovery partial index with a fixed trusted predicate. A
# parameterized JSON value can hide implication from PostgreSQL's generic plan.
PENDING_RESULT = text("message_attempts.result_evidence @> "
    "'{\"proof_version\": 1,\"projection_pending\": true}'::jsonb")



def pending_result_for_job(tenant_id):
    """An observed first proof must win over generic expired-claim recovery."""
    return select(m.attempts.c.id).where(
        m.attempts.c.tenant_id == tenant_id,
        m.attempts.c.account_id == m.outbox.c.account_id,
        m.attempts.c.message_id == m.outbox.c.message_id,
        PENDING_RESULT).correlate(m.outbox).exists()


async def has_pending_result(session, tenant_id, job):
    # Caller already holds account -> conversation -> outbox/message locks.
    # The result capture follows that order and locks its exact attempt last.
    proof = await session.scalar(select(m.attempts.c.id).where(
        m.attempts.c.tenant_id == tenant_id,
        m.attempts.c.account_id == job["account_id"],
        m.attempts.c.message_id == job["message_id"], PENDING_RESULT)
        .order_by(m.attempts.c.created_at, m.attempts.c.id)
        .with_for_update().limit(1))
    return proof is not None


@dataclass(frozen=True)
class SendClaim:
    tenant_id: UUID
    account_id: UUID
    message_id: UUID
    claim_id: UUID
    attempt_id: UUID
    connection_id: UUID
    generation: int
    lease_token: UUID


@dataclass(frozen=True)
class PreparedSend:
    command: SendTextCommandV2
    token: object
    identity: ProviderIdentity
    destination: ChatDestination | UserDestination


def require_synthetic_adapter(adapter, settings):
    # An environment flag can never turn on real MAX HTTP. Only the exact bounded
    # adapter with an exact in-process MockTransport is admitted by this fixture.
    if (settings.environment not in ("test", "development")
            or type(adapter) is not MaxBotTextTransport
            or type(adapter._transport) is not httpx.MockTransport):
        raise ValueError("synthetic_max_adapter_required")


def build_command(message, connection):
    command = SendTextCommandV2(command_id=message["operation_id"], tenant_id=message["tenant_id"],
        account_id=message["account_id"], connection_id=connection["id"],
        connection_generation=connection["generation"],
        destination={"kind": message["destination_kind"], "id": message["destination_id"]},
        payload=TextPayload(text=text_value(message["text"])), expires_at=message["expires_at"])
    destination = (ChatDestination(command.destination.id) if command.destination.kind == "chat"
        else UserDestination(command.destination.id))
    identity = ProviderIdentity(connector_type=ConnectorType.MAX_BOT_API,
        provider_account_id=connection["provider_bot_id"], verified_at=connection["verified_at"],
        is_bot=True, evidence="max_get_me")
    verified_bot_id(identity)
    return command, identity, destination


def result_evidence(result):
    """Only validated bounded receipt metadata, never request text, token or errors."""
    codes = {None, "provider_request_rejected", "provider_authorization_failed", "provider_forbidden",
        "provider_rate_limited", "provider_response_uncertain", "provider_transport_uncertain",
        "provider_response_invalid", "send_canceled_after_dispatch", "adapter_result_uncertain"}
    if (type(result) is not SendResult or result.status not in {"provider_accepted", "failed", "outcome_unknown"}
            or result.error_code not in codes):
        result = SendResult("outcome_unknown", error_code="adapter_result_uncertain")
    try:
        if result.provider_message_id is not None:
            message_id(result.provider_message_id)
        if result.provider_chat_id is not None:
            opaque_int64(result.provider_chat_id)
        if result.occurred_at is not None and (type(result.occurred_at) is not datetime
                or result.occurred_at.tzinfo is None or result.occurred_at.utcoffset() is None):
            raise ValueError
        if result.status == "provider_accepted" and (not result.provider_message_id or result.occurred_at is None):
            raise ValueError
    except (ValueError, AttributeError):
        result = SendResult("outcome_unknown", error_code="adapter_result_uncertain")
    evidence = {"synthetic": True, "status": result.status, "provider_message_id": result.provider_message_id,
        "observed_provider_chat_id": result.provider_chat_id,
        "occurred_at": result.occurred_at.isoformat() if result.occurred_at else None,
        "http_status": result.http_status if type(result.http_status) is int and 100 <= result.http_status <= 599 else None,
        "error_code": result.error_code}
    return result, evidence


class ObservedMaxResultProjector:
    """Apply durable receipt facts without any provider transport or credential.

    A captured fence belongs to the original observation, not the new process's
    lease. Projection is a separate atomic transaction so feed pressure cannot
    erase a POST result. It never replays a request or promotes a late conflict.
    """

    def __init__(self, engine, *, finalize):
        self.engine, self.finalize = engine, finalize

    async def _now(self, session):
        # Pacing and ownership use one authoritative clock rather than process clocks.
        return await session.scalar(select(func.clock_timestamp()))

    async def _rows(self, session, claim):
        account = (await session.execute(select(m.accounts).where(m.accounts.c.id == claim.account_id)
            .with_for_update(key_share=True))).mappings().first()
        if not account:
            return None
        message_hint = (await session.execute(select(m.messages).where(m.messages.c.id == claim.message_id,
            m.messages.c.account_id == claim.account_id))).mappings().first()
        if message_hint is None:
            return None
        await lock_message_conversation(session, message_hint)
        connection = (await session.execute(select(cm.connections).where(cm.connections.c.id == claim.connection_id,
            cm.connections.c.account_id == claim.account_id).with_for_update())).mappings().first()
        owner = (await session.execute(select(dm.owners).where(dm.owners.c.account_id == claim.account_id)
            .with_for_update())).mappings().first()
        job = (await session.execute(select(m.outbox).where(m.outbox.c.message_id == claim.message_id)
            .with_for_update())).mappings().first()
        message = (await session.execute(select(m.messages).where(m.messages.c.id == claim.message_id)
            .with_for_update())).mappings().first()
        if not job or not message:
            return None
        return account, connection, owner, job, message

    def _matches(self, job, claim):
        return (job["state"] == "dispatching" and job["claim_id"] == claim.claim_id
            and job["generation"] == claim.generation and job["connection_id"] == claim.connection_id
            and job["owner_lease_token"] == claim.lease_token)

    async def _attempt(self, session, claim):
        return (await session.execute(select(m.attempts).where(m.attempts.c.id == claim.attempt_id,
            m.attempts.c.account_id == claim.account_id, m.attempts.c.message_id == claim.message_id,
            m.attempts.c.claim_id == claim.claim_id, m.attempts.c.generation == claim.generation,
            m.attempts.c.connection_id == claim.connection_id,
            m.attempts.c.owner_lease_token == claim.lease_token).with_for_update())).mappings().first()

    async def _uncertain_owner(self, session, claim, now):
        await session.execute(update(dm.owners).where(dm.owners.c.account_id == claim.account_id,
            dm.owners.c.lease_token == claim.lease_token).values(state="uncertain", updated_at=now))

    async def _project_locked(self, session, claim, rows):
        attempt = await self._attempt(session, claim)
        if attempt is None:
            return False
        evidence = attempt["result_evidence"]
        if not evidence or evidence.get("proof_version") != 1 or evidence.get("projection_pending") is not True:
            return False
        evidence = dict(evidence)
        job, message = rows[3], rows[4]
        current_claim = (self._matches(job, claim) and job["dispatch_phase"] == "started"
            and attempt["dispatch_phase"] == "started" and message["status"] == "sending")
        if not current_claim:
            # Another terminal outcome won. Preserve the original fact without
            # changing its status, usage or provider ID, and stop retrying it.
            evidence.update(projection_pending=False, applied=False, fence_error="stale_dispatch_result")
            await session.execute(update(m.attempts).where(m.attempts.c.id == claim.attempt_id)
                .values(result_evidence=evidence))
            return False
        try:
            occurred_at = datetime.fromisoformat(evidence["occurred_at"]) if evidence["occurred_at"] else None
            result, normalized = result_evidence(SendResult(evidence["status"],
                provider_message_id=evidence["provider_message_id"],
                provider_chat_id=evidence["observed_provider_chat_id"], occurred_at=occurred_at,
                http_status=evidence["http_status"], error_code=evidence["error_code"]))
            valid_proof = all(evidence[key] == normalized[key] for key in RESULT_FIELDS)
        except (KeyError, ValueError, TypeError):
            result, valid_proof = SendResult("outcome_unknown", error_code="adapter_result_uncertain"), False
        captured_valid = evidence.get("captured_fence_valid") is True and valid_proof
        now = await self._now(session)
        await session.execute(update(dm.rates).where(dm.rates.c.account_id == claim.account_id,
            dm.rates.c.destination_kind == message["destination_kind"],
            dm.rates.c.destination_id == message["destination_id"])
            .values(last_started_at=func.greatest(dm.rates.c.last_started_at, now)))
        if not captured_valid or result.status == "outcome_unknown":
            await self._uncertain_owner(session, claim, now)
        if not captured_valid:
            projected = await self.finalize(session, message, "outcome_unknown", error_code="stale_dispatch_result",
                attempt_id=claim.attempt_id)
        else:
            projected = await self.finalize(session, message, result.status, provider_message_id=result.provider_message_id,
                observed_provider_chat_id=result.provider_chat_id, error_code=result.error_code, attempt_id=claim.attempt_id)
        evidence.update(projection_pending=False, applied=bool(projected and captured_valid),
            fence_error=None if captured_valid else "stale_dispatch_result")
        await session.execute(update(m.attempts).where(m.attempts.c.id == claim.attempt_id).values(result_evidence=evidence))
        return projected

    async def project_result(self, claim):
        async with tenant_session(self.engine, claim.tenant_id) as session:
            rows = await self._rows(session, claim)
            return await self._project_locked(session, claim, rows) if rows else False

    async def reproject_one(self, tenant_id):
        """Project one eligible first proof, without letting a full account win LIMIT1."""
        from messenger_platform_api import inbox_realtime as realtime, inbox_realtime_models as rt
        occupied = select(func.coalesce(func.sum(rt.streams.c.event_rows), 0)).where(
            rt.streams.c.tenant_id == tenant_id,
            rt.streams.c.account_id == m.accounts.c.id).correlate(m.accounts).scalar_subquery()
        try:
            async with tenant_session(self.engine, tenant_id) as session:
                pending = PENDING_RESULT
                account = (await session.execute(select(m.accounts).join(m.attempts,
                    m.attempts.c.account_id == m.accounts.c.id).where(
                        m.accounts.c.tenant_id == tenant_id, m.attempts.c.tenant_id == tenant_id,
                        pending, occupied < realtime.EVENTS_PER_ACCOUNT)
                    .order_by(m.attempts.c.created_at, m.attempts.c.id)
                    .with_for_update(of=m.accounts, key_share=True, skip_locked=True).limit(1))).mappings().first()
                if account is None:
                    return False
                attempt = (await session.execute(select(m.attempts).where(
                    m.attempts.c.tenant_id == tenant_id, m.attempts.c.account_id == account["id"], pending)
                    .order_by(m.attempts.c.created_at, m.attempts.c.id).limit(1))).mappings().first()
                if attempt is None:
                    # The first statement's snapshot can predate a competing
                    # projection that committed before its account lock.
                    return False
                claim = SendClaim(tenant_id, account["id"], attempt["message_id"], attempt["claim_id"], attempt["id"],
                    attempt["connection_id"], attempt["generation"], attempt["owner_lease_token"])
                rows = await self._rows(session, claim)
                return await self._project_locked(session, claim, rows) if rows else False
        except HTTPException as exc:
            if exc.status_code != 503 or exc.detail != "inbox_stream_unavailable":
                raise
            # The transaction has rolled back. Preserve the original proof,
            # reservation and ownership, while other ready accounts can proceed.
            return False


class SyntheticMaxDispatcher(ObservedMaxResultProjector):
    def __init__(self, engine, settings, adapter, *, finalize, authorized):
        require_synthetic_adapter(adapter, settings)
        super().__init__(engine, finalize=finalize)
        self.settings, self.adapter, self.authorized = settings, adapter, authorized
        self.owner_id = uuid4()

    async def _finish_pending(self, session, job, status, code):
        message_hint = (await session.execute(select(m.messages).where(m.messages.c.id == job["message_id"]
            ))).mappings().one()
        await lock_message_conversation(session, message_hint)
        await session.execute(select(m.outbox).where(m.outbox.c.id == job["id"]).with_for_update())
        message = (await session.execute(select(m.messages).where(m.messages.c.id == job["message_id"])
            .with_for_update())).mappings().one()
        await self.finalize(session, message, status, error_code=code)

    async def _owner(self, session, account, connection, now):
        owner = (await session.execute(select(dm.owners).where(dm.owners.c.account_id == account["id"])
            .with_for_update())).mappings().first()
        if owner and (owner["state"] != "active" or (owner["owner_id"] != self.owner_id and owner["expires_at"] > now)):
            return None
        # An uncertain earlier dispatch is not proof that its external process stopped.
        uncertain = await session.scalar(select(m.messages.c.id).where(m.messages.c.account_id == account["id"],
            m.messages.c.direction == "outbound", m.messages.c.status == "outcome_unknown").limit(1))
        if uncertain:
            return None
        keep_token = (owner and owner["owner_id"] == self.owner_id and owner["generation"] == account["generation"]
            and owner["connection_id"] == connection["id"] and owner["expires_at"] > now)
        token = owner["lease_token"] if keep_token else uuid4()
        values = dict(connection_id=connection["id"], generation=account["generation"], owner_id=self.owner_id,
            lease_token=token, state="active", expires_at=now + timedelta(seconds=LEASE_SECONDS), updated_at=now)
        if owner:
            await session.execute(update(dm.owners).where(dm.owners.c.id == owner["id"]).values(**values))
        else:
            await session.execute(insert(dm.owners).values(id=uuid4(), tenant_id=account["tenant_id"],
                account_id=account["id"], synthetic=True, **values))
        return token

    async def claim_one(self, tenant_id):
        async with tenant_session(self.engine, tenant_id) as session:
            now = await self._now(session)
            head = (select(m.outbox.c.id).where(m.outbox.c.account_id == m.accounts.c.id,
                m.outbox.c.state == "pending").order_by(m.outbox.c.created_at, m.outbox.c.id)
                .limit(1).correlate(m.accounts).scalar_subquery())
            active = select(m.outbox.c.account_id).where(m.outbox.c.state == "dispatching")
            uncertain = select(m.messages.c.account_id).where(m.messages.c.direction == "outbound",
                m.messages.c.status == "outcome_unknown")
            ready_connection = select(cm.connections.c.id).where(cm.connections.c.account_id == m.accounts.c.id,
                cm.connections.c.generation == m.accounts.c.generation, cm.connections.c.state == "ready",
                cm.connections.c.synthetic.is_(True), cm.connections.c.verification_source == "mock_max_get_me",
                cm.connections.c.contract_version == "max-bot-v1", cm.connections.c.token_ciphertext.is_not(None))
            account = (await session.execute(select(m.accounts, m.outbox.c.id.label("candidate_job_id"))
                .select_from(m.accounts).join(m.outbox, m.outbox.c.id == head)
                .join(m.messages, m.messages.c.id == m.outbox.c.message_id)
                .outerjoin(dm.owners, dm.owners.c.account_id == m.accounts.c.id)
                .outerjoin(dm.rates, and_(dm.rates.c.account_id == m.accounts.c.id,
                    dm.rates.c.destination_kind == m.messages.c.destination_kind,
                    dm.rates.c.destination_id == m.messages.c.destination_id))
                .where(m.accounts.c.connector_type == "max_bot_api", m.accounts.c.id.not_in(active),
                    or_(m.messages.c.expires_at <= now,
                        and_(m.outbox.c.generation.is_not(None), m.outbox.c.generation != m.accounts.c.generation),
                        and_(m.accounts.c.status == "test_connected",
                        m.messages.c.not_before <= now, m.accounts.c.id.not_in(uncertain),
                        ready_connection.exists(), or_(dm.owners.c.id.is_(None), and_(dm.owners.c.state == "active",
                            or_(dm.owners.c.owner_id == self.owner_id, dm.owners.c.expires_at <= now))),
                        or_(dm.rates.c.last_started_at.is_(None),
                            dm.rates.c.last_started_at <= now - DESTINATION_INTERVAL))))
                .order_by(m.accounts.c.next_sequence, m.accounts.c.id)
                .with_for_update(of=m.accounts, key_share=True, skip_locked=True).limit(1))).mappings().first()
            if not account:
                return None
            # Another claimant can commit after the candidate snapshot but
            # before our account lock. Never substitute the next pending job.
            job = (await session.execute(select(m.outbox).where(m.outbox.c.account_id == account["id"],
                m.outbox.c.state == "pending").order_by(m.outbox.c.created_at, m.outbox.c.id).limit(1))).mappings().first()
            if job is None or job["id"] != account["candidate_job_id"]:
                return None
            message = (await session.execute(select(m.messages).where(m.messages.c.id == job["message_id"]))).mappings().one()
            conversation = await lock_message_conversation(session, message)
            if message["expires_at"] <= now:
                await self._finish_pending(session, job, "expired", "message_expired")
                return True
            if not message["synthetic"] or job["connection_id"] is None or job["generation"] is None:
                await self._finish_pending(session, job, "failed", "invalid_stored_command")
                return True
            if job["generation"] != account["generation"]:
                await self._finish_pending(session, job, "failed", "stale_generation")
                return True
            connection = await connection_ready(session, account, allow_synthetic=True)
            if not connection:
                return None
            connection = (await session.execute(select(cm.connections).where(cm.connections.c.id == connection["id"])
                .with_for_update())).mappings().one()
            if connection["id"] != job["connection_id"]:
                await self._finish_pending(session, job, "failed", "stale_connection")
                return True
            try:
                build_command(message, connection)
            except (ValidationError, MaxContractError, ValueError, TypeError):
                await self._finish_pending(session, job, "failed", "invalid_stored_command")
                return True
            attempts = await session.scalar(select(func.count()).select_from(m.attempts)
                .where(m.attempts.c.message_id == message["id"]))
            if attempts >= MAX_PREPARATION_ATTEMPTS:
                await self._finish_pending(session, job, "failed", "pre_dispatch_attempt_budget_exhausted")
                return True
            token = await self._owner(session, account, connection, now)
            if token is None:
                return None
            await session.execute(select(m.outbox).where(m.outbox.c.id == job["id"]).with_for_update())
            message = (await session.execute(select(m.messages).where(m.messages.c.id == job["message_id"])
                .with_for_update())).mappings().one()
            if not await self.authorized(session, message, now, lock=True):
                await self.finalize(session, message, "failed", error_code="authorization_revoked")
                return True
            policy_error = await dispatch_policy_error(session, message, conversation)
            if policy_error:
                await self.finalize(session, message, "failed", error_code=policy_error)
                return True
            subscription, period, now = await lock_subscription(session, tenant_id)
            if message["expires_at"] <= now:
                await self.finalize(session, message, "expired", error_code="message_expired")
                return True
            if not await self.authorized(session, message, now):
                await self.finalize(session, message, "failed", error_code="authorization_revoked")
                return True
            reserved_period = await session.scalar(select(m.usage.c.billing_period_id).where(
                m.usage.c.tenant_id == tenant_id, m.usage.c.message_id == message["id"]))
            billing_error = await financial_period_error(session, tenant_id, reserved_period)
            billing_error = billing_error or await billing_dispatch_error(session, subscription, period, account["id"], now)
            if billing_error:
                await self.finalize(session, message, "failed", error_code=billing_error)
                return True
            # Ownership was acquired before the billing wait. Refresh our own
            # locked lease so a new claim is not born with an expired deadline.
            await session.execute(update(dm.owners).where(dm.owners.c.account_id == account["id"],
                dm.owners.c.owner_id == self.owner_id, dm.owners.c.lease_token == token)
                .values(expires_at=now + timedelta(seconds=LEASE_SECONDS), updated_at=now))
            claim_id, attempt_id = uuid4(), uuid4()
            await session.execute(update(m.outbox).where(m.outbox.c.id == job["id"]).values(state="dispatching",
                claim_id=claim_id, owner_lease_token=token, dispatch_phase="prepared", dispatch_started_at=None,
                claim_expires_at=now + timedelta(seconds=LEASE_SECONDS)))
            await session.execute(update(m.messages).where(m.messages.c.id == message["id"])
                .values(status="sending", updated_at=now))
            await session.execute(insert(m.attempts).values(id=attempt_id, tenant_id=tenant_id, account_id=account["id"],
                message_id=message["id"], generation=account["generation"], status="prepared", claim_id=claim_id,
                connection_id=connection["id"], owner_lease_token=token, dispatch_phase="prepared"))
            return SendClaim(tenant_id, account["id"], message["id"], claim_id, attempt_id,
                connection["id"], account["generation"], token)

    async def _release_prepared(self, session, claim, message, now):
        await session.execute(update(m.outbox).where(m.outbox.c.message_id == claim.message_id).values(
            state="pending", claim_id=None, owner_lease_token=None, dispatch_phase=None,
            dispatch_started_at=None, claim_expires_at=None))
        await session.execute(update(m.messages).where(m.messages.c.id == claim.message_id)
            .values(status="queued", updated_at=now))
        await session.execute(update(m.attempts).where(m.attempts.c.id == claim.attempt_id)
            .values(status="abandoned_before_dispatch", finished_at=now))

    def _owner_valid(self, owner, claim, now):
        return (owner is not None and owner["synthetic"] and owner["state"] == "active"
            and owner["owner_id"] == self.owner_id and owner["lease_token"] == claim.lease_token
            and owner["connection_id"] == claim.connection_id and owner["generation"] == claim.generation
            and owner["expires_at"] > now)

    def _connection_valid(self, account, connection, claim):
        return (account["connector_type"] == "max_bot_api" and account["status"] == "test_connected"
            and account["generation"] == claim.generation and connection is not None
            and connection["id"] == claim.connection_id and connection["generation"] == claim.generation
            and connection["state"] == "ready" and connection["synthetic"]
            and connection["verification_source"] == "mock_max_get_me"
            and connection["contract_version"] == "max-bot-v1" and connection["token_ciphertext"])

    async def _prepared(self, session, claim):
        rows = await self._rows(session, claim)
        if rows is None:
            return None
        account, connection, owner, job, message = rows
        if not self._matches(job, claim) or job["dispatch_phase"] != "prepared" or message["status"] != "sending":
            return None
        now = await self._now(session)
        code = None
        if message["expires_at"] <= now:
            code = "message_expired"
        elif not self._connection_valid(account, connection, claim):
            code = "stale_connection"
        elif not message["synthetic"]:
            code = "invalid_stored_command"
        elif not await self.authorized(session, message, now, lock=True):
            code = "authorization_revoked"
        if code is None:
            conversation = await lock_message_conversation(session, message)
            code = await dispatch_policy_error(session, message, conversation)
        if code is None:
            subscription, period, now = await lock_subscription(session, claim.tenant_id)
            if message["expires_at"] <= now:
                code = "message_expired"
            elif not await self.authorized(session, message, now):
                code = "authorization_revoked"
            else:
                reserved_period = await session.scalar(select(m.usage.c.billing_period_id).where(
                    m.usage.c.tenant_id == claim.tenant_id, m.usage.c.message_id == message["id"]))
                code = await financial_period_error(session, claim.tenant_id, reserved_period)
                code = code or await billing_dispatch_error(session, subscription, period, account["id"], now)
            if code is None and not await self.authorized(session, message, now):
                code = "authorization_revoked"
            now = await self._now(session)
            if code is None:
                code = await financial_period_error(session, claim.tenant_id, reserved_period)
                code = code or ("message_expired" if message["expires_at"] <= now else subscription_error(subscription, period, now))
        if code:
            await self.finalize(session, message, "expired" if code == "message_expired" else "failed",
                error_code=code, attempt_id=claim.attempt_id)
            return None
        if not self._owner_valid(owner, claim, now) or job["claim_expires_at"] is None or job["claim_expires_at"] <= now:
            await self._release_prepared(session, claim, message, now)
            return None
        try:
            command, identity, destination = build_command(message, connection)
        except (ValidationError, MaxContractError, ValueError, TypeError):
            await self.finalize(session, message, "failed", error_code="invalid_stored_command",
                attempt_id=claim.attempt_id)
            return None
        try:
            token = decrypt_connection_token(connection, self.settings.encryption_key)
        except Exception:
            # Ciphertext/exception text cannot cross into the result journal.
            await self.finalize(session, message, "failed", error_code="connection_credential_invalid",
                attempt_id=claim.attempt_id)
            return None
        return message, PreparedSend(command, token, identity, destination)

    async def prepare_dispatch(self, claim):
        async with tenant_session(self.engine, claim.tenant_id) as session:
            prepared = await self._prepared(session, claim)
            return prepared[1] if prepared else None

    async def start_dispatch(self, claim):
        async with tenant_session(self.engine, claim.tenant_id) as session:
            prepared = await self._prepared(session, claim)
            if prepared is None:
                return None
            message, send = prepared
            now = await self._now(session)
            scope = dict(tenant_id=claim.tenant_id, account_id=claim.account_id,
                destination_kind=send.command.destination.kind, destination_id=send.command.destination.id)
            await session.execute(pg_insert(dm.rates).values(**scope, synthetic=True)
                .on_conflict_do_nothing(index_elements=[dm.rates.c.tenant_id, dm.rates.c.account_id,
                    dm.rates.c.destination_kind, dm.rates.c.destination_id]))
            rate = (await session.execute(select(dm.rates).where(dm.rates.c.account_id == claim.account_id,
                dm.rates.c.destination_kind == scope["destination_kind"], dm.rates.c.destination_id == scope["destination_id"])
                .with_for_update())).mappings().one()
            # A wait on the rate row must not extend authorization, TTL or a
            # claim/owner lease. Recheck under all locks with the database clock.
            prepared = await self._prepared(session, claim)
            if prepared is None:
                return None
            message, send = prepared
            now = await self._now(session)
            if rate["last_started_at"] and rate["last_started_at"] + DESTINATION_INTERVAL > now:
                await self._release_prepared(session, claim, message, now)
                return None
            await session.execute(update(dm.rates).where(dm.rates.c.account_id == claim.account_id,
                dm.rates.c.destination_kind == scope["destination_kind"], dm.rates.c.destination_id == scope["destination_id"])
                .values(last_started_at=now))
            await session.execute(update(m.outbox).where(m.outbox.c.message_id == claim.message_id).values(
                dispatch_phase="started", dispatch_started_at=now, claim_expires_at=now + timedelta(seconds=LEASE_SECONDS)))
            await session.execute(update(m.attempts).where(m.attempts.c.id == claim.attempt_id)
                .values(status="sending", dispatch_phase="started", dispatch_started_at=now))
            await session.execute(update(dm.owners).where(dm.owners.c.account_id == claim.account_id)
                .values(expires_at=now + timedelta(seconds=LEASE_SECONDS), updated_at=now))
            return send

    async def record_result(self, claim, result):
        _, evidence = result_evidence(result)
        async with tenant_session(self.engine, claim.tenant_id) as session:
            rows = await self._rows(session, claim)
            if rows is None:
                return False
            account, connection, owner, job, message = rows
            attempt = await self._attempt(session, claim)
            if attempt is None:
                return False
            current_claim = (self._matches(job, claim) and job["dispatch_phase"] == "started"
                and attempt["dispatch_phase"] == "started" and message["status"] == "sending")
            if current_claim:
                await session.execute(select(dm.rates).where(dm.rates.c.account_id == claim.account_id,
                    dm.rates.c.destination_kind == message["destination_kind"],
                    dm.rates.c.destination_id == message["destination_id"]).with_for_update())
            # This clock follows every capture lock, including attempt and rate.
            now = await self._now(session)
            fence_valid = (current_claim and self._connection_valid(account, connection, claim)
                and self._owner_valid(owner, claim, now) and job["claim_expires_at"] is not None and job["claim_expires_at"] > now)
            evidence["applied"] = False
            evidence["fence_error"] = None if fence_valid else "stale_dispatch_result"
            # Retain a late proof even when recovery or connection rotation won.
            previous = attempt["result_evidence"]
            if previous:
                previous = dict(previous)
                if any(evidence[key] != previous.get(key) for key in RESULT_FIELDS):
                    late = previous.get("late_results", [])
                    if not any(all(item.get(key) == evidence[key] for key in RESULT_FIELDS) for item in late) and len(late) < 2:
                        previous["late_results"] = [*late, evidence]
                evidence = previous
            else:
                evidence.update(proof_version=1, captured_at=now.isoformat(), captured_fence_valid=bool(fence_valid),
                    projection_pending=bool(current_claim))
            await session.execute(update(m.attempts).where(m.attempts.c.id == claim.attempt_id,
                m.attempts.c.claim_id == claim.claim_id).values(result_evidence=evidence))
            # A process may pause after committing started and before POST.
            # Keep a cooldown after the observed result too, so that a later
            # send cannot burst immediately after such a delayed actual POST.
            if current_claim:
                await session.execute(update(dm.rates).where(dm.rates.c.account_id == claim.account_id,
                    dm.rates.c.destination_kind == message["destination_kind"],
                    dm.rates.c.destination_id == message["destination_id"])
                    .values(last_started_at=func.greatest(dm.rates.c.last_started_at, now)))
        # The first observation is committed before feed/domain work can fail.
        return await self.project_result(claim)

    async def recover_one(self, tenant_id):
        if await self.reproject_one(tenant_id):
            return True
        async with tenant_session(self.engine, tenant_id) as session:
            now = await self._now(session)
            account = (await session.execute(select(m.accounts).join(m.outbox, m.outbox.c.account_id == m.accounts.c.id)
                .where(m.accounts.c.connector_type == "max_bot_api", m.outbox.c.state == "dispatching",
                    m.outbox.c.claim_expires_at <= now, ~pending_result_for_job(tenant_id))
                .order_by(m.outbox.c.created_at)
                .with_for_update(of=m.accounts, key_share=True, skip_locked=True).limit(1))).mappings().first()
            if not account:
                return False
            job = (await session.execute(select(m.outbox).where(m.outbox.c.account_id == account["id"],
                m.outbox.c.state == "dispatching", m.outbox.c.claim_expires_at <= now,
                ~pending_result_for_job(tenant_id))
                .order_by(m.outbox.c.created_at).limit(1))).mappings().first()
            if job is None:
                # A first result may have committed after the candidate query
                # took its snapshot but before it acquired the account mutex.
                return False
            attempt = (await session.execute(select(m.attempts).where(m.attempts.c.claim_id == job["claim_id"]))
                ).mappings().first()
            if job["claim_id"] is None or attempt is None:
                # Recheck after the same domain locks before generic recovery.
                hint = (await session.execute(select(m.messages).where(
                    m.messages.c.id == job["message_id"]))).mappings().one()
                await lock_message_conversation(session, hint)
                checked_job = (await session.execute(select(m.outbox).where(
                    m.outbox.c.id == job["id"]).with_for_update())).mappings().one()
                await session.execute(select(m.messages).where(
                    m.messages.c.id == job["message_id"]).with_for_update())
                if await has_pending_result(session, tenant_id, checked_job):
                    return False
                # A malformed persisted MAX claim cannot establish no external effect.
                await self._finish_pending(session, job, "outcome_unknown", "invalid_dispatch_claim")
                return True
            claim = SendClaim(tenant_id, account["id"], job["message_id"], job["claim_id"], attempt["id"],
                job["connection_id"], job["generation"], job["owner_lease_token"])
            rows = await self._rows(session, claim)
            if rows is None or not self._matches(rows[3], claim):
                return False
            if await has_pending_result(session, tenant_id, rows[3]):
                return False
            message = rows[4]
            if job["dispatch_phase"] == "prepared":
                await self._release_prepared(session, claim, message, now)
            else:
                await self._uncertain_owner(session, claim, now)
                await self.finalize(session, message, "outcome_unknown", error_code="worker_lost_after_dispatch",
                    attempt_id=claim.attempt_id)
            return True

    async def process_one(self, tenant_id):
        if await self.recover_one(tenant_id):
            return True
        claim = await self.claim_one(tenant_id)
        if claim is None:
            return False
        if claim is True:
            return True
        if await self.prepare_dispatch(claim) is None:
            return True
        send = await self.start_dispatch(claim)
        if send is None:
            return True
        # Both started and ownership transactions have ended before provider I/O.
        try:
            require_synthetic_adapter(self.adapter, self.settings)
            result = await self.adapter.send_text(token=send.token, identity=send.identity,
                destination=send.destination, text=send.command.payload.text)
        except asyncio.CancelledError:
            await self.record_result(claim, SendResult("outcome_unknown", error_code="send_canceled_after_dispatch"))
            raise
        except Exception:
            result = SendResult("outcome_unknown", error_code="adapter_result_uncertain")
        await self.record_result(claim, result)
        return True
