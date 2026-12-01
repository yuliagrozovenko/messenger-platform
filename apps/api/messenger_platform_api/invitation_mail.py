"""Tenant-scoped durable invitation delivery, with no identity database access.

SMTP may accept a message before its acknowledgement is lost. Retried email is
therefore at-least-once; the underlying invitation token remains one-use.
"""
import hmac
import random
from datetime import timedelta
from uuid import uuid4

from sqlalchemy import and_, or_, select, update, func
from sqlalchemy.exc import DBAPIError

from . import models as m
from .db import tenant_session
from .identity import digest
from .identity_mail import (LocalMailTransport, MailDeliveryError, require_identity_mail,
    encrypt_mail_payload, decrypt_mail_payload)


def mail_values(settings, tenant_id, invitation_id, email, token, expires):
    require_identity_mail(settings)
    payload = {"recipient": email, "purpose": "workspace_invitation", "token": token,
        "expires_at": expires.isoformat()}
    context = {"tenant_id": str(tenant_id), "invitation_id": str(invitation_id)}
    return {"mail_state": "pending", "mail_ciphertext": encrypt_mail_payload(payload, context, settings.encryption_key)}


def terminate_mail(state, error=None):
    return dict(mail_state=state, mail_ciphertext=None, mail_claim_id=None,
        mail_claim_expires_at=None, mail_last_error=error)


async def invalid_reason(session, row, now):
    if row["expires_at"] <= now:
        return "expired", "invitation_expired"
    if row["used_at"] or row["revoked_at"]:
        return "canceled", "invitation_no_longer_active"
    issuer = (await session.execute(select(m.memberships).where(
        m.memberships.c.user_id == row["invited_by_user_id"], m.memberships.c.revoked_at.is_(None))))
    issuer = issuer.mappings().first()
    if (not issuer or not (issuer["role"] == "owner" or (issuer["role"] == "admin" and issuer["all_accounts"]))
            or (row["role"] == "owner" and issuer["role"] != "owner")):
        return "canceled", "invitation_authorization_revoked"
    return None


class InvitationMailDispatcher:
    def __init__(self, engine, settings, transport):
        self.engine, self.settings, self.transport = engine, settings, transport

    async def claim_one(self, tenant_id, invitation_id=None):
        async with tenant_session(self.engine, tenant_id) as session:
            # Due/claim timestamps are generated in PostgreSQL; use its wall
            # clock to avoid a coarser application clock missing a fresh intent.
            now = await session.scalar(select(func.clock_timestamp()))
            query = select(m.invitations).where(or_(
                and_(m.invitations.c.mail_state == "pending", m.invitations.c.mail_next_attempt_at <= now),
                and_(m.invitations.c.mail_state == "dispatching", m.invitations.c.mail_claim_expires_at <= now)))
            if invitation_id is not None:
                query = query.where(m.invitations.c.id == invitation_id)
            row = (await session.execute(query.order_by(m.invitations.c.mail_next_attempt_at,
                m.invitations.c.id).limit(1).with_for_update(skip_locked=True))).mappings().first()
            if row is None:
                return None
            invalid = await invalid_reason(session, row, now)
            if invalid or row["mail_attempts"] >= 12:
                state, error = invalid or ("dead_letter", "retry_budget_exhausted")
                await session.execute(update(m.invitations).where(m.invitations.c.id == row["id"])
                    .values(**terminate_mail(state, error)))
                return {"completed": True}
            claim_id = uuid4()
            await session.execute(update(m.invitations).where(m.invitations.c.id == row["id"]).values(
                mail_state="dispatching", mail_claim_id=claim_id, mail_attempts=row["mail_attempts"] + 1,
                mail_claim_expires_at=now + timedelta(seconds=120)))
            return {"completed": False, "id": row["id"], "claim_id": claim_id}

    async def payload_for_claim(self, tenant_id, claim):
        # Recheck shortly before external I/O; release every DB lock first.
        # Revocation after this check cannot retract an email already in flight.
        async with tenant_session(self.engine, tenant_id) as session:
            row = (await session.execute(select(m.invitations).where(
                m.invitations.c.id == claim["id"], m.invitations.c.mail_state == "dispatching",
                m.invitations.c.mail_claim_id == claim["claim_id"]).with_for_update())).mappings().first()
            if row is None:
                return None
            now = await session.scalar(select(func.clock_timestamp()))  # After any row-lock wait.
            if row["mail_claim_expires_at"] <= now:
                return None
            invalid = await invalid_reason(session, row, now)
            if invalid:
                await session.execute(update(m.invitations).where(m.invitations.c.id == row["id"])
                    .values(**terminate_mail(*invalid)))
                return None
            try:
                payload = decrypt_mail_payload(row["mail_ciphertext"],
                    {"tenant_id": str(tenant_id), "invitation_id": str(row["id"])}, self.settings.encryption_key)
                if (set(payload) != {"recipient", "purpose", "token", "expires_at"}
                        or payload["purpose"] != "workspace_invitation" or payload["recipient"] != row["email"]
                        or payload["expires_at"] != row["expires_at"].isoformat()
                        or not hmac.compare_digest(digest(payload["token"]), row["verifier"])):
                    raise ValueError
            except (MailDeliveryError, ValueError, KeyError, TypeError, AttributeError):
                await session.execute(update(m.invitations).where(m.invitations.c.id == row["id"])
                    .values(**terminate_mail("dead_letter", "stored_mail_invalid")))
                return None
            return payload

    async def finish(self, tenant_id, claim, *, error=None, retryable=True):
        async with tenant_session(self.engine, tenant_id) as session:
            row = (await session.execute(select(m.invitations).where(m.invitations.c.id == claim["id"],
                m.invitations.c.mail_state == "dispatching", m.invitations.c.mail_claim_id == claim["claim_id"])
                .with_for_update())).mappings().first()
            if row is None:
                return
            now = await session.scalar(select(func.clock_timestamp()))
            if row["mail_claim_expires_at"] <= now:
                return  # Expired owners cannot finalize even before the next claim.
            invalid = await invalid_reason(session, row, now)
            if invalid:
                values = terminate_mail(*invalid)
            elif error is None:
                values = {**terminate_mail("delivered"), "mail_delivered_at": now}
            elif not retryable or row["mail_attempts"] >= 12:
                values = terminate_mail("dead_letter", error)
            else:
                values = dict(mail_state="pending", mail_claim_id=None, mail_claim_expires_at=None,
                    mail_last_error=error, mail_next_attempt_at=now + timedelta(
                        seconds=min(3600, 2 ** row["mail_attempts"] + random.uniform(0, 1))))
            await session.execute(update(m.invitations).where(m.invitations.c.id == row["id"]).values(**values))

    async def deliver_one(self, tenant_id, invitation_id=None):
        claim = await self.claim_one(tenant_id, invitation_id)
        if claim is None:
            return False
        if claim["completed"]:
            return True
        payload = await self.payload_for_claim(tenant_id, claim)
        if payload is None:
            return True
        try:
            await self.transport.send(claim["id"], payload)
        except MailDeliveryError as exc:
            # Fixed transport code only; never retain SMTP text or credentials.
            await self.finish(tenant_id, claim,
                error="smtp_outcome_unknown" if exc.uncertain else exc.code, retryable=exc.retryable)
        except Exception:
            await self.finish(tenant_id, claim, error="mail_transport_failed", retryable=False)
        else:
            await self.finish(tenant_id, claim)
        return True


async def flush_local_invitation(request, tenant_id, invitation_id):
    """Fast local compatibility path after commit; SMTP belongs to a worker."""
    settings = request.app.state.settings
    if settings.identity_mail_transport != "local" or settings.environment not in ("development", "test"):
        return
    try:
        transport = LocalMailTransport(settings.development_mail_dir, settings.environment)
        await InvitationMailDispatcher(request.app.state.engine, settings, transport).deliver_one(tenant_id, invitation_id)
    except (DBAPIError, OSError, ValueError, MailDeliveryError):
        # Durable intent remains for the separate invitation mail worker.
        return
