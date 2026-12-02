"""One bounded turn per tenant, with explicitly injected synthetic MAX dispatch."""
import json
import random
import time
from datetime import timedelta
from uuid import uuid4

import httpx
from pydantic import ValidationError
from sqlalchemy import and_, func, insert, or_, select, update
from sqlalchemy.exc import (DBAPIError, DataError, IntegrityError, InternalError,
    NotSupportedError, ProgrammingError, TimeoutError as DatabasePoolTimeout)

from messenger_contracts import SendTextCommand, TextPayload
from messenger_contracts.email_text import EmailContractError
from messenger_contracts.simulator import DeterministicSimulator, StaleGeneration
from messenger_contracts.telegram import TelegramContractError
from messenger_platform_api import models as m
from messenger_platform_api import billing_models as bm
from messenger_platform_api import billing_payment_models as pm, billing_refund_models as rm
from messenger_platform_api.db import tenant_session
from messenger_platform_api.security import utcnow, decrypt_secret, sign_webhook
from messenger_platform_api.email_test import EMAIL, email_reply_ready, synthetic_email_acceptance
from messenger_platform_api.telegram_test import TELEGRAM_BOT, synthetic_telegram_acceptance, telegram_reply_ready
from messenger_platform_api.permissions import membership_can
from messenger_platform_api.webhook_policy import require_delivery
from messenger_platform_api.destinations import message_destination_view
from messenger_platform_api.inbox import (
    AUTO_REPLY_ORIGIN, CAMPAIGN_ORIGIN, advance_answered_attention, dispatch_policy_error, lock_message_conversation,
)
from messenger_platform_api.billing_entitlements import (lock_subscription,
    dispatch_error as billing_dispatch_error, subscription_error,
    EXPIRABLE_STATES, subscription_deadline, financial_period_error)
from messenger_platform_api.billing_usage import settle_send
from messenger_platform_api.billing_fake_provider import PaymentProviderError
from messenger_platform_api.billing_payment_ingress import PaymentIngressError
from . import worker_statements as sql
from .webhook_transport import SafeWebhookTransport, WebhookTransportError, verified_tls_context
from .webhook_verification import verify_one


async def authorized(session, message, now, *, lock=False):
    if message.get("actor_origin") == AUTO_REPLY_ORIGIN:
        from messenger_platform_api.inbox_auto_reply import auto_reply_authorized
        return await auto_reply_authorized(session, message, lock=lock)
    if message.get("actor_origin") == CAMPAIGN_ORIGIN:
        from messenger_platform_api.inbox_campaigns import campaign_authorized
        return await campaign_authorized(session, message, lock=lock)
    key = None
    user_id=message.get("actor_user_id")
    if message["api_key_id"]:
        query = sql.KEY.with_for_update(read=True) if lock else sql.KEY
        key=(await session.execute(query, {"key_id": message["api_key_id"]})).mappings().first()
        if (not key or key["revoked_at"] or key["expires_at"]<=now
                or message["account_id"] not in key["account_ids"] or "messages:send" not in key["actions"]):
            return False
        user_id=key["created_by_user_id"]
        if user_id is None:
            # Reading a locked relation/IAM row can itself wait. A timestamp
            # supplied before that read is not an expiry decision.
            return key["expires_at"] > await session.scalar(select(func.clock_timestamp()))
    if user_id is None:
        return False
    query = sql.MEMBER.with_for_update(read=True) if lock else sql.MEMBER
    member=(await session.execute(query, {"user_id": user_id, "tenant_id": message["tenant_id"]})).mappings().first()
    checked_at = await session.scalar(select(func.clock_timestamp()))
    return membership_can(member,"messages:send",message["account_id"]) and (
        key is None or key["expires_at"] > checked_at)


def retry_after_seconds(value):
    """Bounded ASCII-only parsing; arbitrary remote headers never reach int()."""
    if value and len(value) <= 6 and value.isascii() and value.isdecimal():
        return min(3600, int(value))
    return None


def webhook_signature_headers(endpoint, settings, timestamp, raw):
    current = decrypt_secret(endpoint["secret_ciphertext"], settings.encryption_key)
    headers = {"X-MP-Signature": sign_webhook(current, timestamp, raw),
               "X-MP-Secret-Version": str(endpoint["secret_version"])}
    if (endpoint["previous_secret_ciphertext"] and endpoint["previous_secret_expires_at"]
            and endpoint["previous_secret_expires_at"] > utcnow()):
        previous = decrypt_secret(endpoint["previous_secret_ciphertext"], settings.encryption_key)
        headers["X-MP-Previous-Signature"] = sign_webhook(previous, timestamp, raw)
        headers["X-MP-Previous-Secret-Version"] = str(endpoint["previous_secret_version"])
    return headers


class Worker:
    def __init__(self, engine, settings, *, simulator=None, http_transport=None, https_transport=None, max_adapter=None):
        self.engine, self.settings = engine, settings
        self.simulator = simulator or DeterministicSimulator()
        self.http_transport = http_transport
        # Trust configuration is reusable; clients/cookie jars and connections
        # remain per-attempt. Even loopback HTTP must not use verify=False.
        self.ssl_context = verified_tls_context()
        self.https_transport = https_transport or SafeWebhookTransport(ssl_context=self.ssl_context,
            timeout_seconds=settings.webhook_timeout_seconds)
        self.max_dispatcher = None
        self._billing_maintenance_due = {}
        self._payment_maintenance_due = {}
        self._sla_check_due = {}
        from .inbox_retention import InboxRetention
        self.inbox_retention = InboxRetention(settings.inbox_maintenance_database_url) \
            if settings.inbox_maintenance_database_url else None
        from .inbox_realtime_retention import InboxRealtimeRetention
        self.inbox_realtime_retention = InboxRealtimeRetention(settings.inbox_realtime_maintenance_database_url) \
            if settings.inbox_realtime_maintenance_database_url else None
        from .max_dispatch import ObservedMaxResultProjector
        self.observed_max_results = ObservedMaxResultProjector(engine, finalize=self._finish_locked)
        from messenger_platform_api.billing_payment_apply import build_payment_service
        self.billing_payment_service = build_payment_service(engine, settings)
        if max_adapter is not None:
            from .max_dispatch import SyntheticMaxDispatcher
            self.max_dispatcher = SyntheticMaxDispatcher(engine, settings, max_adapter,
                finalize=self._finish_locked, authorized=authorized)

    async def verify_one(self, tenant_id):
        if not self.settings.allow_public_webhooks:
            return False
        return await verify_one(self.engine, self.settings, self.https_transport, tenant_id)

    async def maintain_first_reply(self, tenant_id):
        if self._sla_check_due.get(tenant_id, 0) > time.monotonic():
            return False
        from messenger_platform_api.inbox_escalations import escalate_one
        async with tenant_session(self.engine, tenant_id) as session:
            escalated = await escalate_one(session, tenant_id)
        if not escalated:
            self._sla_check_due[tenant_id] = time.monotonic() + 5
        return escalated

    async def maintain_payments(self, tenant_id, *, force=False, raise_on_failure=False):
        if self.billing_payment_service is None:
            return False
        tick = time.monotonic()
        if not force and self._payment_maintenance_due.get(tenant_id, 0) > tick:
            return False
        try:
            return await self.billing_payment_service.reconcile_tenant(tenant_id)
        except (DataError, IntegrityError, InternalError, NotSupportedError, ProgrammingError):
            # Do not turn broken SQL/schema or financial invariants into an
            # endless storage retry. Avoid leaking SQL/parameters in traceback.
            raise RuntimeError("jobs payment_invariant_failure") from None
        except (PaymentProviderError, PaymentIngressError, DBAPIError, DatabasePoolTimeout, TimeoutError, OSError):
            # An unavailable payment boundary must not stop unrelated durable
            # messaging. Configuration/startup and programming errors stay fatal.
            print("jobs payment_unavailable; bounded retry")
            if raise_on_failure:
                raise RuntimeError("jobs payment_unavailable") from None
            return False
        finally:
            self._payment_maintenance_due[tenant_id] = time.monotonic() + 5

    async def maintain_billing(self, tenant_id, *, force=False):
        """Materialize finite expiry without taking account/IAM locks.

        The local timer only bounds wake-up queries. Policy at admission and
        dispatch always uses PostgreSQL state and time, even without this job.
        """
        tick = time.monotonic()
        if not force and self._billing_maintenance_due.get(tenant_id, 0) > tick:
            return False
        async with tenant_session(self.engine, tenant_id) as session:
            now = await session.scalar(select(func.clock_timestamp()))
            sub = (await session.execute(select(bm.subscriptions, bm.periods.c.ends_at)
                .join(bm.periods, bm.periods.c.id == bm.subscriptions.c.current_period_id)
                .where(bm.subscriptions.c.tenant_id == tenant_id))).mappings().first()
            if sub is None:
                self._billing_maintenance_due[tenant_id] = tick + 5
                return False
            deadline = subscription_deadline(sub, {"ends_at": sub["ends_at"]})
            needs_expiry = sub["state"] in EXPIRABLE_STATES and (
                deadline is None or deadline <= now)
            expired_reservation = False
            if not needs_expiry:
                for table in (bm.account_allocations, bm.seat_allocations):
                    if await session.scalar(select(table.c.id).where(table.c.tenant_id == tenant_id,
                            table.c.state == "reserved", table.c.reservation_expires_at <= now).limit(1)):
                        expired_reservation = True
                        break
            if needs_expiry or expired_reservation:
                await lock_subscription(session, tenant_id)
                if needs_expiry:
                    from messenger_platform_api.inbox_realtime import append_workspace_policy
                    await append_workspace_policy(session, tenant_id)
        self._billing_maintenance_due[tenant_id] = tick + 5
        return needs_expiry or expired_reservation

    async def finish(self, session, message, status, *, provider_message_id=None, error_code=None):
        """Idempotent finalization. An older result cannot roll back a terminal state."""
        # Every path, including invalid persisted commands and lost-claim recovery,
        # takes the same order before touching usage:
        # account -> conversation -> outbox -> message.
        await session.execute(sql.ACCOUNT_LOCK, {"account_id": message["account_id"]})
        await lock_message_conversation(session, message)
        await session.execute(sql.OUTBOX_LOCK, {"message_id": message["id"]})
        current = (await session.execute(sql.MESSAGE_LOCK, {"message_id": message["id"]})).mappings().one()
        return await self._finish_locked(session, current, status,
            provider_message_id=provider_message_id, error_code=error_code)

    async def _finish_locked(self, session, message, status, *, provider_message_id=None, error_code=None,
                             observed_provider_chat_id=None, attempt_id=None):
        """Caller holds account → outbox → message locks and passes the locked row."""
        now = utcnow()
        if message["status"] not in ("queued", "sending"):
            return False
        from messenger_platform_api.inbox_realtime import append_refresh, prepare_stream
        realtime = await prepare_stream(session, message["tenant_id"], message["account_id"],
            synthetic=message["synthetic"])
        await session.execute(update(m.messages).where(m.messages.c.id == message["id"]).values(
            status=status, provider_message_id=provider_message_id, error_code=error_code, updated_at=now,
            reply_confirmed_at=func.coalesce(m.messages.c.reply_confirmed_at, func.clock_timestamp())
                if status == "provider_accepted" else m.messages.c.reply_confirmed_at,
            observed_provider_chat_id=observed_provider_chat_id))
        await advance_answered_attention(session, message, status)
        await session.execute(update(m.outbox).where(m.outbox.c.message_id == message["id"]).values(
            state="quarantined" if status == "outcome_unknown" else "done", claim_expires_at=None))
        attempt_query = update(m.attempts).where(m.attempts.c.message_id == message["id"])
        if attempt_id is not None:
            attempt_query = attempt_query.where(m.attempts.c.id == attempt_id)
        else:
            # Never rewrite historical synthetic MAX preparation/result evidence.
            attempt_query = attempt_query.where(m.attempts.c.claim_id.is_(None))
        await session.execute(attempt_query.values(status=status, finished_at=now))
        # Unknown effects keep the existing reserve for a future explicit reconciliation.
        if status != "outcome_unknown":
            await settle_send(session, message["tenant_id"], message["id"],
                committed=status == "provider_accepted")
        sequence = (await session.execute(update(m.accounts).where(m.accounts.c.id == message["account_id"])
            .values(next_sequence=m.accounts.c.next_sequence + 1).returning(m.accounts.c.next_sequence))).scalar_one()
        event_id = uuid4()
        body = {"schema_version": "v1", "event_id": str(event_id), "event_type": "message.status_changed",
            "workspace_id": str(message["tenant_id"]), "account_id": str(message["account_id"]),
            "account_sequence": sequence, "occurred_at": now.isoformat(), "received_at": now.isoformat(),
            "synthetic": message["synthetic"], "payload": {"message_id": str(message["id"]), "status": status,
            "provider_message_id": provider_message_id, "error_code": error_code,
            "destination": message_destination_view(message)}}
        if observed_provider_chat_id is not None:
            body["payload"]["observed_provider_chat_id"] = observed_provider_chat_id
        await session.execute(insert(m.events).values(id=event_id, tenant_id=message["tenant_id"],
            account_id=message["account_id"], message_id=message["id"], sequence=sequence,
            event_type="message.status_changed", body=body))
        endpoints = (await session.execute(sql.ELIGIBLE_ENDPOINTS, {"account_id": message["account_id"]})).scalars()
        for endpoint_id in endpoints:
            await session.execute(insert(m.deliveries).values(id=uuid4(), tenant_id=message["tenant_id"],
                account_id=message["account_id"], endpoint_id=endpoint_id, event_id=event_id, state="pending"))
        await append_refresh(session, realtime, ("list", "thread", "attention"))
        return True

    async def recover_one(self, tenant_id):
        """A claimed send whose worker vanished is never blindly dispatched again."""
        from .max_dispatch import has_pending_result, pending_result_for_job
        if await self.observed_max_results.reproject_one(tenant_id):
            return True
        async with tenant_session(self.engine, tenant_id) as session:
            now = utcnow()
            recover_account = sql.RECOVER_ACCOUNT.where(~pending_result_for_job(tenant_id))
            account = (await session.execute(recover_account, {"now": now})).mappings().first()
            if account is None:
                return False
            recover_job = sql.RECOVER_JOB.where(~pending_result_for_job(tenant_id))
            job = (await session.execute(recover_job, {"account_id": account["id"], "now": now})).mappings().first()
            if not job:
                return False
            hint = (await session.execute(sql.MESSAGE, {"message_id": job["message_id"]})).mappings().one()
            await lock_message_conversation(session, hint)
            checked_job = (await session.execute(sql.OUTBOX_LOCK, {"message_id": job["message_id"]})).mappings().one()
            message = (await session.execute(sql.MESSAGE_LOCK, {"message_id": job["message_id"]})).mappings().one()
            if await has_pending_result(session, tenant_id, checked_job):
                return False
            await self._finish_locked(session, message, "outcome_unknown", error_code="worker_lost_after_claim")
            return True

    async def cancel_financially_blocked(self, tenant_id, *, limit=10):
        """Bounded connector-independent cancellation, including offline queues.

        This runs after financial application has committed, in separate turns.
        The guard is last in the normal send lock order; financial application
        never takes account locks. Started/unknown and ambiguous simulator claims
        retain their original reservation and reconciliation path.
        """
        if type(limit) is not int or not 1 <= limit <= 100:
            raise ValueError("Invalid financial cancellation batch")
        canceled = 0
        prepared_attempt = select(m.attempts.c.id).where(
            m.attempts.c.tenant_id == tenant_id,
            m.attempts.c.message_id == m.outbox.c.message_id,
            m.attempts.c.account_id == m.outbox.c.account_id,
            m.attempts.c.claim_id == m.outbox.c.claim_id,
            m.attempts.c.dispatch_phase == "prepared",
            m.attempts.c.dispatch_started_at.is_(None)).exists()
        cancellable = or_(and_(m.outbox.c.state == "pending",
                m.outbox.c.dispatch_phase.is_(None), m.messages.c.status == "queued"),
            and_(m.outbox.c.state == "dispatching", m.outbox.c.dispatch_phase == "prepared",
                m.outbox.c.dispatch_started_at.is_(None), m.messages.c.status == "sending",
                prepared_attempt))
        block = select(rm.financial_blocks.c.id).join(pm.invoices,
            and_(pm.invoices.c.tenant_id == rm.financial_blocks.c.tenant_id,
                pm.invoices.c.id == rm.financial_blocks.c.invoice_id)).where(
            rm.financial_blocks.c.tenant_id == tenant_id,
            pm.invoices.c.target_period_id == m.usage.c.billing_period_id).exists()
        for _ in range(limit):
            async with tenant_session(self.engine, tenant_id) as session:
                candidate = (await session.execute(select(m.accounts, m.outbox.c.message_id)
                    .join(m.outbox, m.outbox.c.account_id == m.accounts.c.id)
                    .join(m.messages, m.messages.c.id == m.outbox.c.message_id)
                    .join(m.usage, m.usage.c.message_id == m.messages.c.id)
                    .where(m.accounts.c.tenant_id == tenant_id, m.usage.c.state == "reserved",
                        cancellable, block).order_by(m.outbox.c.created_at, m.outbox.c.id)
                    .with_for_update(of=m.accounts, key_share=True, skip_locked=True).limit(1))).mappings().first()
                if candidate is None:
                    break
                message_id = candidate["message_id"]
                hint = (await session.execute(sql.MESSAGE, {"message_id": message_id})).mappings().one()
                await lock_message_conversation(session, hint)
                job = (await session.execute(sql.OUTBOX_LOCK, {"message_id": message_id})).mappings().one()
                message = (await session.execute(sql.MESSAGE_LOCK, {"message_id": message_id})).mappings().one()
                attempt_id = None
                if (job["state"] == "pending" and job["dispatch_phase"] is None
                        and message["status"] == "queued"):
                    pass
                elif (job["state"] == "dispatching" and job["dispatch_phase"] == "prepared"
                        and job["dispatch_started_at"] is None and message["status"] == "sending"):
                    attempt_id = await session.scalar(select(m.attempts.c.id).where(
                        m.attempts.c.tenant_id == tenant_id, m.attempts.c.account_id == candidate["id"],
                        m.attempts.c.message_id == message_id, m.attempts.c.claim_id == job["claim_id"],
                        m.attempts.c.dispatch_phase == "prepared", m.attempts.c.dispatch_started_at.is_(None)))
                    if attempt_id is None:
                        continue  # No exact proof that this preparation has not started.
                else:
                    continue
                await lock_subscription(session, tenant_id)
                # These rows stay locked across the guard wait. Re-read the
                # durable phase before finalization rather than relying on the
                # unlocked candidate or treating a started claim as prepared.
                checked_job = (await session.execute(sql.OUTBOX_LOCK, {"message_id": message_id})).mappings().one()
                message = (await session.execute(sql.MESSAGE_LOCK, {"message_id": message_id})).mappings().one()
                if attempt_id is None:
                    if (checked_job["state"] != "pending" or checked_job["dispatch_phase"] is not None
                            or message["status"] != "queued"):
                        continue
                elif (checked_job["state"] != "dispatching" or checked_job["dispatch_phase"] != "prepared"
                        or checked_job["dispatch_started_at"] is not None
                        or checked_job["claim_id"] != job["claim_id"] or message["status"] != "sending"):
                    continue
                elif await session.scalar(select(m.attempts.c.id).where(
                        m.attempts.c.id == attempt_id, m.attempts.c.claim_id == checked_job["claim_id"],
                        m.attempts.c.dispatch_phase == "prepared", m.attempts.c.dispatch_started_at.is_(None))) is None:
                    continue
                reserved_period = await session.scalar(select(m.usage.c.billing_period_id).where(
                    m.usage.c.tenant_id == tenant_id, m.usage.c.message_id == message_id,
                    m.usage.c.state == "reserved"))
                if reserved_period is None or not await financial_period_error(session, tenant_id, reserved_period):
                    continue
                canceled += int(await self._finish_locked(session, message, "failed",
                    error_code="billing_financial_block", attempt_id=attempt_id))
        return canceled

    async def claim_one(self, tenant_id):
        now = utcnow()
        async with tenant_session(self.engine, tenant_id) as session:
            # The account row lock serializes claims for each account. SKIP LOCKED
            # keeps other accounts available while one is being claimed.
            account = (await session.execute(sql.CLAIM_ACCOUNT, {"now": now})).mappings().first()
            if not account:
                return None
            active = await session.scalar(sql.ACTIVE_JOB, {"account_id": account["id"]})
            if active:
                return None
            job = (await session.execute(select(m.outbox).where(m.outbox.c.account_id == account["id"],
                m.outbox.c.state == "pending").order_by(m.outbox.c.created_at, m.outbox.c.id).limit(1))).mappings().first()
            if job is None:
                return None
            message = (await session.execute(sql.MESSAGE, {"message_id": job["message_id"]})).mappings().one()
            conversation = await lock_message_conversation(session, message)
            job = (await session.execute(sql.OUTBOX_LOCK, {"message_id": message["id"]})).mappings().one()
            message = (await session.execute(sql.MESSAGE_LOCK, {"message_id": message["id"]})).mappings().one()
            if job["state"] != "pending" or message["status"] != "queued":
                return None
            if message["expires_at"] <= now:
                await self._finish_locked(session, message, "expired", error_code="message_expired")
                return {"completed": True}
            if message["not_before"] > now or (account["connector_type"] == "simulator" and account["status"] != "connected"):
                return None
            if not await authorized(session,message,now,lock=True):
                await self._finish_locked(session, message, "failed", error_code="authorization_revoked")
                return {"completed": True}
            policy_error = await dispatch_policy_error(session, message, conversation)
            if policy_error:
                await self._finish_locked(session, message, "failed", error_code=policy_error)
                return {"completed": True}
            subscription, period, now = await lock_subscription(session, tenant_id)
            if message["expires_at"] <= now:
                await self._finish_locked(session, message, "expired", error_code="message_expired")
                return {"completed": True}
            if not await authorized(session, message, now):
                await self._finish_locked(session, message, "failed", error_code="authorization_revoked")
                return {"completed": True}
            reserved_period = await session.scalar(select(m.usage.c.billing_period_id).where(
                m.usage.c.tenant_id == tenant_id, m.usage.c.message_id == message["id"]))
            billing_error = await financial_period_error(session, tenant_id, reserved_period)
            billing_error = billing_error or await billing_dispatch_error(session, subscription, period, account["id"], now)
            if billing_error:
                await self._finish_locked(session, message, "failed", error_code=billing_error)
                return {"completed": True}
            if account["connector_type"] == "web_chat":
                from messenger_platform_api.web_chat import web_chat_target_available
                available = await web_chat_target_available(session, account, message["destination_kind"], message["destination_id"])
                if available:
                    # The committed message is the delivery surface. No external
                    # side effect or second dispatch transaction is required.
                    await self._finish_locked(session, message, "provider_accepted", provider_message_id=f"web:{message['id']}")
                else:
                    await self._finish_locked(session, message, "failed", error_code="web_chat_visitor_unavailable")
                return {"completed": True}
            if account["connector_type"] == EMAIL:
                if job["generation"] != account["generation"]:
                    await self._finish_locked(session, message, "failed", error_code="stale_generation")
                elif not message["synthetic"] or not email_reply_ready(account["status"], conversation, self.settings):
                    await self._finish_locked(session, message, "failed", error_code="email_thread_unavailable")
                else:
                    try:
                        provider_id = await synthetic_email_acceptance(session, message)
                    except EmailContractError as exc:
                        await self._finish_locked(session, message, "failed", error_code=str(exc))
                    else:
                        await self._finish_locked(session, message, "provider_accepted", provider_message_id=provider_id)
                return {"completed": True}
            if account["connector_type"] == TELEGRAM_BOT:
                if job["generation"] != account["generation"]:
                    await self._finish_locked(session, message, "failed", error_code="stale_generation")
                elif (not message["synthetic"]
                      or not telegram_reply_ready(account["status"], conversation, self.settings)):
                    await self._finish_locked(session, message, "failed", error_code="telegram_chat_unavailable")
                else:
                    try:
                        provider_id = synthetic_telegram_acceptance(message)
                    except TelegramContractError as exc:
                        await self._finish_locked(session, message, "failed", error_code=str(exc))
                    else:
                        await self._finish_locked(session, message, "provider_accepted", provider_message_id=provider_id,
                                                  observed_provider_chat_id=message["destination_id"])
                return {"completed": True}
            if account["connector_type"] != "simulator":
                await self._finish_locked(session, message, "failed", error_code="capability_not_supported")
                return {"completed": True}
            await session.execute(update(m.outbox).where(m.outbox.c.id == job["id"]).values(
                state="dispatching", generation=account["generation"], claim_expires_at=now + timedelta(seconds=30)))
            await session.execute(update(m.messages).where(m.messages.c.id == message["id"]).values(status="sending", updated_at=now))
            await session.execute(insert(m.attempts).values(id=uuid4(), tenant_id=tenant_id, account_id=account["id"],
                message_id=message["id"], generation=account["generation"], status="sending"))
            return {"completed": False, "message": dict(message), "generation": account["generation"]}

    async def process_one(self, tenant_id):
        if await self.observed_max_results.reproject_one(tenant_id):
            return True
        from messenger_platform_api.max_raw_ingress import project_one_pending
        from fastapi import HTTPException
        try:
            projected = await project_one_pending(self.engine, self.settings, tenant_id)
        except HTTPException as exc:
            if exc.status_code != 503 or exc.detail != "inbox_stream_unavailable":
                raise
            # A pressured raw account must not monopolize unrelated accepted
            # sends. The retained receipt remains durable for the next turn.
            projected = False
        if await self.cancel_financially_blocked(tenant_id):
            return True
        if self.max_dispatcher is not None and await self.max_dispatcher.process_one(tenant_id):
            return True
        if await self.recover_one(tenant_id):
            return True
        claimed = await self.claim_one(tenant_id)
        if not claimed:
            return projected
        if claimed["completed"]:
            return True
        message = claimed["message"]
        try:
            command = SendTextCommand(command_id=message["operation_id"], tenant_id=tenant_id,
                account_id=message["account_id"], connection_generation=claimed["generation"],
                provider_chat_id=message["chat_id"], payload=TextPayload(text=message["text"]), expires_at=message["expires_at"])
        except ValidationError:
            async with tenant_session(self.engine, tenant_id) as session:
                await self.finish(session, message, "failed", error_code="invalid_stored_command")
            return True
        # Only a deterministic, synchronous simulator runs inside this transaction.
        # Real I/O must use a separate connector owner/lease protocol, not this path.
        async with tenant_session(self.engine, tenant_id) as session:
            account = (await session.execute(sql.ACCOUNT_LOCK, {"account_id": message["account_id"]})).mappings().one()
            conversation = await lock_message_conversation(session, message)
            job = (await session.execute(sql.OUTBOX_LOCK, {"message_id": message["id"]})).mappings().one()
            if job["state"] != "dispatching" or job["generation"] != claimed["generation"]:
                # A receipt/recovery may have completed this claim while we waited.
                # Do not simulate or dispatch an operation already resolved elsewhere.
                return True
            now = utcnow()
            if job["claim_expires_at"] is None or job["claim_expires_at"] <= now:
                await self.finish(session, message, "outcome_unknown", error_code="send_claim_expired")
                return True
            current = (await session.execute(sql.MESSAGE_LOCK, {"message_id": message["id"]})).mappings().one()
            if current["status"] != "sending":
                return True
            if not await authorized(session,message,now,lock=True):
                await self._finish_locked(session, current, "failed", error_code="authorization_revoked")
                return True
            if account["status"] != "connected":
                await self._finish_locked(session, current, "failed", error_code="account_not_ready")
                return True
            policy_error = await dispatch_policy_error(session, current, conversation)
            if policy_error:
                await self._finish_locked(session, current, "failed", error_code=policy_error)
                return True
            subscription, period, now = await lock_subscription(session, tenant_id)
            # IAM locks predate the guard. A wait must not extend key expiry,
            # message TTL, or the durable claim; no new IAM lock is taken here.
            if job["claim_expires_at"] <= now:
                await self._finish_locked(session, current, "outcome_unknown", error_code="send_claim_expired")
                return True
            reserved_period = await session.scalar(select(m.usage.c.billing_period_id).where(
                m.usage.c.tenant_id == tenant_id, m.usage.c.message_id == current["id"]))
            billing_error = await financial_period_error(session, tenant_id, reserved_period)
            billing_error = billing_error or await billing_dispatch_error(session, subscription, period, account["id"], now)
            if billing_error:
                await self._finish_locked(session, current, "failed", error_code=billing_error)
                return True
            if not await authorized(session, current, now):
                await self._finish_locked(session, current, "failed", error_code="authorization_revoked")
                return True
            now = await session.scalar(select(func.clock_timestamp()))
            if job["claim_expires_at"] <= now:
                await self._finish_locked(session, current, "outcome_unknown", error_code="send_claim_expired")
                return True
            if current["expires_at"] <= now:
                await self._finish_locked(session, current, "expired", error_code="message_expired")
                return True
            billing_error = await financial_period_error(session, tenant_id, reserved_period)
            billing_error = billing_error or subscription_error(subscription, period, now)
            if billing_error:
                await self._finish_locked(session, current, "failed", error_code=billing_error)
                return True
            try:
                event = self.simulator.execute(command, active_generation=account["generation"], now=now)
            except StaleGeneration:
                await self._finish_locked(session, current, "failed", error_code="stale_generation")
                return True
            await self._finish_locked(session, current, str(event.status.value), provider_message_id=event.provider_message_id,
                              error_code=event.error_code)
        return True

    async def prune_expired_webhook_secrets(self, tenant_id):
        # Independent transaction avoids endpoint->delivery lock inversion with
        # replay, which takes delivery->endpoint. Runs even without pending jobs.
        async with tenant_session(self.engine, tenant_id) as session:
            await session.execute(sql.PRUNE_SECRETS, {"now": utcnow()})

    async def deliver_one(self, tenant_id):
        await self.prune_expired_webhook_secrets(tenant_id)
        now = utcnow()
        async with tenant_session(self.engine, tenant_id) as session:
            delivery = (await session.execute(sql.DELIVERY, {"now": now})).mappings().first()
            if not delivery:
                return False
            if delivery["attempts"] >= 12 or delivery["cycle_started_at"] + timedelta(hours=24) <= now:
                await session.execute(update(m.deliveries).where(m.deliveries.c.id == delivery["id"])
                    .values(state="dead_letter", last_error="retry_budget_exhausted", attempt_token=None, claim_expires_at=None))
                return True
            endpoint = (await session.execute(sql.ENDPOINT_LOCK, {"endpoint_id": delivery["endpoint_id"]})).mappings().one()
            try:
                require_delivery(endpoint, self.settings)
            except ValueError as exc:
                await session.execute(update(m.deliveries).where(m.deliveries.c.id == delivery["id"])
                    .values(state="dead_letter", last_error=str(exc), attempt_token=None, claim_expires_at=None))
                return True
            event = (await session.execute(sql.EVENT_BODY, {"event_id": delivery["event_id"]})).scalar_one()
            attempt = delivery["attempts"] + 1
            attempt_token = uuid4()
            await session.execute(update(m.deliveries).where(m.deliveries.c.id == delivery["id"])
                .values(state="delivering", attempts=attempt, attempt_token=attempt_token, claim_expires_at=now + timedelta(seconds=30)))
        status, error_code, retry_after = None, None, None
        redirect_denied = False
        try:
            require_delivery(endpoint, self.settings)  # Revalidate at every actual attempt.
            raw = json.dumps(event, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()
            timestamp = int(time.time())
            headers = {"Content-Type": "application/json", "X-MP-Timestamp": str(timestamp),
                "X-MP-Delivery-ID": str(delivery["id"]), "X-MP-Event-ID": str(delivery["event_id"]),
                **webhook_signature_headers(endpoint, self.settings, timestamp, raw)}
            if endpoint["transport_mode"] == "public_https":
                response = await self.https_transport.post(endpoint["url"], content=raw, headers=headers)
                status, retry_after = response.status_code, response.retry_after
            else:
                async with httpx.AsyncClient(timeout=self.settings.webhook_timeout_seconds, follow_redirects=False,
                        trust_env=False, transport=self.http_transport, verify=self.ssl_context) as client:
                    # Fresh client prevents a hostile Set-Cookie crossing endpoints.
                    async with client.stream("POST", endpoint["url"], content=raw, headers=headers) as response:
                        status = response.status_code
                        retry_after = response.headers.get("Retry-After")
        except WebhookTransportError as exc:
            redirect_denied = str(exc) == "webhook_redirect_denied"
            error_code = "webhook_redirect_denied" if redirect_denied else "delivery_transport_error"
        except (ValueError, httpx.HTTPError):
            error_code = "delivery_transport_error"
        except Exception:
            # Do not log exception bodies, URLs, payloads, or encryption material.
            error_code = "delivery_configuration_error"
        if redirect_denied:
            state = "dead_letter"
        elif status is not None and 200 <= status < 300:
            state = "delivered"
        elif status is not None and 300 <= status < 500 and status not in (408, 429):
            state, error_code = "dead_letter", "permanent_http_status"
        elif attempt >= 12 or delivery["cycle_started_at"] + timedelta(hours=24) <= utcnow():
            state, error_code = "dead_letter", "retry_budget_exhausted"
        else:
            state = "pending"
            error_code = error_code or "retryable_http_status"
        delay = min(3600, 2 ** attempt + random.uniform(0, 1))
        provider_delay = retry_after_seconds(retry_after)
        if provider_delay is not None:
            delay = max(delay, provider_delay)
        async with tenant_session(self.engine, tenant_id) as session:
            await session.execute(update(m.deliveries).where(m.deliveries.c.id == delivery["id"],
                m.deliveries.c.state == "delivering", m.deliveries.c.attempt_token == attempt_token).values(state=state,
                last_http_status=status, last_error=error_code, claim_expires_at=None, attempt_token=None,
                next_attempt_at=utcnow() + timedelta(seconds=delay)))
        return True
