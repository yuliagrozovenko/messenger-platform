"""Opt-in summaries of new, still-unseen messages in followed Inbox threads."""
from contextlib import asynccontextmanager
from datetime import datetime
from urllib.parse import urlencode, urlsplit
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field, StrictBool, StrictInt
from sqlalchemy import func, select, text

from . import models as m
from .db import tenant_session
from .identity import current_user
from .identity_mail import (
    CLAIM_SECONDS, MAX_ATTEMPTS, MailDeliveryError, decrypt_mail_payload, encrypt_mail_payload, require_identity_mail,
)
from .inbox import read_deadlines
from .inbox_views import bind_inbox_account_storage, inbox_account_storage_scope
from .inbox_views_schema import FOLLOW_MAIL, FOLLOWS
from .permissions import membership_can

_SCOPE = "tenant_id=:tenant AND account_id=:account AND membership_id=:member AND membership_generation=:generation"
_CLEAR = "mail_id=NULL, target_sequence=NULL, attempts=0, claim_id=NULL, claim_expires_at=NULL"
_POLL_SECONDS = 60
_DELIVERY_SECONDS = 3600


class FollowMailState(BaseModel):
    enabled: bool
    version: int
    last_delivered_at: datetime | None


class FollowMailUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    enabled: StrictBool
    expected_version: StrictInt = Field(ge=0, lt=9007199254740991)


def follow_mail_configured(settings):
    if not settings.inbox_follow_mail_enabled:
        return False
    try:
        require_identity_mail(settings)
        origin = urlsplit(settings.public_origin)
        schemes = {"http", "https"} if settings.environment in {"development", "test"} else {"https"}
        return (origin.scheme in schemes and bool(origin.hostname) and origin.username is None and origin.password is None
                and (origin.port is None or 1 <= origin.port <= 65535) and not (origin.path or origin.query or origin.fragment)
                and len(settings.public_origin) <= 512 and all(33 <= ord(char) <= 126 for char in settings.public_origin))
    except (MailDeliveryError, ValueError):
        return False


async def follow_mail_installed(session):
    return await session.scalar(text(f"SELECT to_regclass('{FOLLOW_MAIL}') IS NOT NULL"))


def _state(row):
    return FollowMailState.model_validate(dict(row)) if row else FollowMailState(enabled=False, version=0, last_delivered_at=None)


def _params(tenant, account, member):
    return {"tenant": tenant, "account": account, "member": member["id"], "generation": member["access_generation"]}


def _recipient_context(scope, user_id, version):
    return {"purpose": "inbox_follow_mail", **{key: str(scope[key]) for key in ("tenant", "account", "member", "generation")},
            "user": str(user_id), "version": version}


def router(authenticate):
    routes = APIRouter(prefix="/v1/accounts/{account_id}/inbox-follow-mail", tags=["Inbox email notifications"])

    @routes.get("", response_model=FollowMailState)
    async def get_preference(account_id: UUID, request: Request, auth=Depends(authenticate)):
        key, member, _ = await inbox_account_storage_scope(auth, request, account_id, resource=FOLLOW_MAIL)
        row = (await auth.session.execute(text(f"""
            SELECT enabled, version, last_delivered_at FROM {FOLLOW_MAIL} WHERE {_SCOPE}
        """), _params(auth.tenant_id, account_id, member))).mappings().first()
        await read_deadlines(auth, request, key, member)
        return _state(row)

    @routes.put("", response_model=FollowMailState)
    async def save_preference(account_id: UUID, body: FollowMailUpdate, request: Request, auth=Depends(authenticate)):
        settings = request.app.state.settings
        key, member, _ = await inbox_account_storage_scope(auth, request, account_id, resource=FOLLOW_MAIL)
        if body.enabled and not follow_mail_configured(settings):
            raise HTTPException(503, "follow_mail_not_configured")
        scope = _params(auth.tenant_id, account_id, member)
        await auth.session.execute(text("SELECT pg_advisory_xact_lock(hashtextextended(:resource, 181))"),
                                   {"resource": f"follow-mail:{auth.tenant_id}:{account_id}:{member['id']}"})
        current = _state((await auth.session.execute(text(f"""
            SELECT enabled, version, last_delivered_at FROM {FOLLOW_MAIL} WHERE {_SCOPE} FOR UPDATE
        """), scope)).mappings().first())
        if current.version != body.expected_version:
            raise HTTPException(409, "follow_mail_version_conflict")
        if current.enabled == body.enabled:
            await read_deadlines(auth, request, key, member)
            return current
        account_sequence = await auth.session.scalar(select(m.accounts.c.next_sequence).where(
            m.accounts.c.id == account_id, m.accounts.c.tenant_id == auth.tenant_id))
        user = await current_user(request)
        version = current.version + 1
        ciphertext = encrypt_mail_payload({"recipient": user["email"]}, _recipient_context(scope, user["id"], version),
                                          settings.encryption_key) if body.enabled else None
        row = (await auth.session.execute(text(f"""
            INSERT INTO {FOLLOW_MAIL} AS preference (tenant_id, account_id, membership_id, membership_generation,
                enabled, version, recipient_ciphertext, locale, last_sequence, due_at)
            VALUES (:tenant, :account, :member, :generation, :enabled, :version, :recipient, :locale, :sequence, clock_timestamp())
            ON CONFLICT (tenant_id, account_id, membership_id, membership_generation) DO UPDATE SET
                enabled=excluded.enabled, version=excluded.version, recipient_ciphertext=excluded.recipient_ciphertext,
                locale=excluded.locale, last_sequence=excluded.last_sequence,
                due_at=greatest(excluded.due_at, preference.last_delivered_at+make_interval(secs=>:interval)), {_CLEAR}
            RETURNING enabled, version, last_delivered_at
        """), {**scope, "enabled": body.enabled, "version": version, "recipient": ciphertext,
               "locale": "ru" if user["locale"].lower().startswith("ru") else "en", "sequence": account_sequence,
               "interval": _DELIVERY_SECONDS})).mappings().one()
        await read_deadlines(auth, request, key, member)
        await auth.session.commit()
        return _state(row)

    return routes


async def _unseen_sequence(session, scope, member, previous, ceiling):
    if ceiling <= previous:
        return None
    await bind_inbox_account_storage(session, scope["account"], member, resource=FOLLOWS)
    return await session.scalar(text(f"""
        SELECT e.sequence
        FROM {FOLLOWS} f JOIN public.conversations c
            ON (c.tenant_id, c.account_id, c.id)=(f.tenant_id, f.account_id, f.conversation_id)
        LEFT JOIN public.inbox_read_markers r
            ON (r.tenant_id, r.account_id, r.conversation_id, r.membership_id, r.membership_generation)
               =(f.tenant_id, f.account_id, f.conversation_id, f.membership_id, f.membership_generation)
        JOIN public.messages inbound
            ON (inbound.tenant_id, inbound.account_id, inbound.conversation_id)=(c.tenant_id, c.account_id, c.id)
            AND inbound.direction='inbound' AND inbound.source='live'
            AND inbound.conversation_sequence>greatest(f.after_inbound_sequence, coalesce(r.seen_inbound_sequence, 0))
        JOIN public.event_log e
            ON (e.tenant_id, e.account_id, e.message_id)=(inbound.tenant_id, inbound.account_id, inbound.id)
        WHERE f.tenant_id=:tenant AND f.account_id=:account AND f.membership_id=:member AND f.membership_generation=:generation
            AND e.event_type='message.received' AND e.sequence>:previous AND e.sequence<=:ceiling
        ORDER BY e.sequence DESC LIMIT 1
    """), {**scope, "previous": previous, "ceiling": ceiling})


async def _parents(session, scope):
    # Keep the same account -> membership -> preference lock order as the API.
    account = (await session.execute(select(m.accounts.c.status, m.accounts.c.next_sequence).where(
        m.accounts.c.tenant_id == scope["tenant"], m.accounts.c.id == scope["account"])
        .with_for_update(read=True))).mappings().first()
    member = (await session.execute(select(m.memberships).where(m.memberships.c.tenant_id == scope["tenant"],
        m.memberships.c.id == scope["member"]).with_for_update(read=True))).mappings().first()
    allowed = (account is not None and account["status"] not in {"deleted", "deleting"}
               and membership_can(member, "inbox:read", scope["account"]) and member["access_generation"] == scope["generation"])
    return (account, member) if allowed else (None, None)


async def _settle(session, scope, sequence, delay, *, delivered=False):
    await session.execute(text(f"""
        UPDATE {FOLLOW_MAIL} SET {_CLEAR}, last_sequence=:sequence,
            due_at=clock_timestamp()+make_interval(secs=>:delay),
            last_delivered_at=CASE WHEN :delivered THEN clock_timestamp() ELSE last_delivered_at END
        WHERE {_SCOPE}
    """), {**scope, "sequence": sequence, "delay": delay, "delivered": delivered})


async def _disable(session, scope):
    await session.execute(text(f"""
        UPDATE {FOLLOW_MAIL} SET enabled=false, recipient_ciphertext=NULL, {_CLEAR},
            version=least(version+1, 9007199254740991) WHERE {_SCOPE}
    """), scope)


class FollowMailDispatcher:
    def __init__(self, engine, settings, transport):
        self.engine, self.settings, self.transport = engine, settings, transport

    @asynccontextmanager
    async def _session(self, tenant):
        async with tenant_session(self.engine, tenant) as session:
            await session.execute(text("SELECT set_config('app.follow_mail_worker', 'true', true)"))
            await session.execute(text("SET LOCAL statement_timeout = '2s'"))
            yield session

    async def claim_one(self, tenant):
        async with self._session(tenant) as session:
            if not await follow_mail_installed(session):
                return False, None
            selected = (await session.execute(text(f"""
                SELECT account_id AS account, membership_id AS member, membership_generation AS generation
                FROM {FOLLOW_MAIL} WHERE tenant_id=:tenant AND enabled AND due_at<=clock_timestamp()
                ORDER BY due_at, account_id, membership_id, membership_generation LIMIT 1
            """), {"tenant": tenant})).mappings().first()
            if selected is None:
                return False, None
            scope = {"tenant": tenant, **selected}
            account, member = await _parents(session, scope)
            row = (await session.execute(text(f"""
                SELECT mail_id, target_sequence, last_sequence, attempts FROM {FOLLOW_MAIL}
                WHERE {_SCOPE} AND enabled AND due_at<=clock_timestamp() FOR UPDATE SKIP LOCKED
            """), scope)).mappings().first()
            if row is None:
                return False, None
            if account is None:
                await _disable(session, scope)
                return True, None
            target = row["target_sequence"]
            if row["attempts"] >= MAX_ATTEMPTS:
                await _settle(session, scope, target, _POLL_SECONDS)
                return True, None
            if target is None:
                target = await _unseen_sequence(session, scope, member, row["last_sequence"], account["next_sequence"])
                if target is None:
                    await _settle(session, scope, account["next_sequence"], _POLL_SECONDS)
                    return True, None
            claim = {**scope, "mail_id": row["mail_id"] or uuid4(), "claim_id": uuid4()}
            await session.execute(text(f"""
                UPDATE {FOLLOW_MAIL} SET mail_id=:mail_id, target_sequence=:target, claim_id=:claim_id,
                    attempts=attempts+1, due_at=statement_timestamp()+make_interval(secs=>:lease),
                    claim_expires_at=statement_timestamp()+make_interval(secs=>:lease) WHERE {_SCOPE}
            """), {**claim, "target": target, "lease": CLAIM_SECONDS})
            return True, claim

    async def payload_for_claim(self, claim):
        async with self._session(claim["tenant"]) as session:
            account, member = await _parents(session, claim)
            row = (await session.execute(text(f"""
                SELECT * FROM {FOLLOW_MAIL} WHERE {_SCOPE} AND enabled AND claim_id=:claim_id FOR UPDATE
            """), claim)).mappings().first()
            if row is None or row["claim_expires_at"] <= await session.scalar(select(func.clock_timestamp())):
                return None
            if account is None:
                await _disable(session, claim)
                return None
            if await _unseen_sequence(session, claim, member, row["last_sequence"], row["target_sequence"]) is None:
                await _settle(session, claim, row["target_sequence"], _POLL_SECONDS)
                return None
            try:
                payload = decrypt_mail_payload(row["recipient_ciphertext"],
                    _recipient_context(claim, member["user_id"], row["version"]), self.settings.encryption_key)
                recipient = payload.get("recipient")
                if not isinstance(recipient, str) or not 1 <= len(recipient) <= 320 or "\r" in recipient or "\n" in recipient:
                    raise ValueError
            except (MailDeliveryError, ValueError):
                await _disable(session, claim)
                return None
            query = urlencode({"workspace": str(claim["tenant"]), "account": str(claim["account"]), "view": "inbox"})
            return {"recipient": recipient, "purpose": "inbox_follow_mail", "locale": row["locale"],
                    "inbox_url": self.settings.public_origin + "/?" + query}

    async def finish(self, claim, *, delivered=False, retryable=False):
        async with self._session(claim["tenant"]) as session:
            row = (await session.execute(text(f"""
                SELECT target_sequence, attempts, claim_expires_at FROM {FOLLOW_MAIL}
                WHERE {_SCOPE} AND enabled AND claim_id=:claim_id FOR UPDATE
            """), claim)).mappings().first()
            if row is None or row["claim_expires_at"] <= await session.scalar(select(func.clock_timestamp())):
                return
            if retryable and row["attempts"] < MAX_ATTEMPTS:
                await session.execute(text(f"""
                    UPDATE {FOLLOW_MAIL} SET claim_id=NULL, claim_expires_at=NULL,
                        due_at=clock_timestamp()+make_interval(secs=>:delay) WHERE {_SCOPE}
                """), {**claim, "delay": 2 ** row["attempts"]})
            else:
                await _settle(session, claim, row["target_sequence"], _DELIVERY_SECONDS, delivered=delivered)

    async def deliver_one(self, tenant):
        if not follow_mail_configured(self.settings):
            return False
        worked, claim = await self.claim_one(tenant)
        if claim is None:
            return worked
        payload = await self.payload_for_claim(claim)
        if payload is not None:
            try:
                await self.transport.send(claim["mail_id"], payload)
            except MailDeliveryError as error:
                await self.finish(claim, retryable=error.retryable)
            except Exception:
                await self.finish(claim)
            else:
                await self.finish(claim, delivered=True)
        return True
