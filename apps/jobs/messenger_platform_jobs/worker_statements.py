"""Reusable Core statements for hot polling paths; values are bound per call.

Only immutable SQL expressions live here. Tenant context remains transaction-local
in tenant_session; no tenant, credentials or row results are cached in this module.
"""
from sqlalchemy import and_, bindparam, or_, select, update

from messenger_platform_api import models as m
from messenger_platform_api.email_test import EMAIL
from messenger_platform_api.telegram_test import TELEGRAM_BOT
from messenger_platform_api.webhook_policy import eligible_endpoints

KEY = select(m.api_keys).where(m.api_keys.c.id == bindparam("key_id"))
MEMBER = select(m.memberships).where(m.memberships.c.user_id == bindparam("user_id"),
    m.memberships.c.tenant_id == bindparam("tenant_id"))
ACCOUNT_LOCK = select(m.accounts).where(m.accounts.c.id == bindparam("account_id")).with_for_update(key_share=True)
OUTBOX_LOCK = select(m.outbox).where(m.outbox.c.message_id == bindparam("message_id")).with_for_update()
MESSAGE = select(m.messages).where(m.messages.c.id == bindparam("message_id"))
MESSAGE_LOCK = MESSAGE.with_for_update()

RECOVER_ACCOUNT = (select(m.accounts).join(m.outbox, m.outbox.c.account_id == m.accounts.c.id)
    .where(m.accounts.c.connector_type == "simulator", m.outbox.c.state == "dispatching",
        m.outbox.c.claim_expires_at <= bindparam("now"))
    .order_by(m.outbox.c.created_at)
    .with_for_update(of=m.accounts, key_share=True, skip_locked=True).limit(1))
RECOVER_JOB = (select(m.outbox).where(m.outbox.c.account_id == bindparam("account_id"),
    m.outbox.c.state == "dispatching", m.outbox.c.claim_expires_at <= bindparam("now"))
    .order_by(m.outbox.c.created_at).with_for_update(skip_locked=True).limit(1))

_head_job = (select(m.outbox.c.id).where(m.outbox.c.account_id == m.accounts.c.id,
    m.outbox.c.state == "pending").order_by(m.outbox.c.created_at, m.outbox.c.id)
    .limit(1).correlate(m.accounts).scalar_subquery())
_busy_accounts = select(m.outbox.c.account_id).where(m.outbox.c.state == "dispatching")
CLAIM_ACCOUNT = (select(m.accounts).join(m.outbox, m.outbox.c.id == _head_job)
    .join(m.messages, m.messages.c.id == m.outbox.c.message_id)
    .where(m.accounts.c.connector_type.in_(("simulator", "web_chat", TELEGRAM_BOT, EMAIL)), m.accounts.c.id.not_in(_busy_accounts),
        or_(m.messages.c.expires_at <= bindparam("now"),
        and_(or_(m.accounts.c.status == "connected", m.accounts.c.connector_type.in_(("web_chat", TELEGRAM_BOT, EMAIL))),
            m.messages.c.not_before <= bindparam("now"))))
    .order_by(m.accounts.c.next_sequence, m.accounts.c.id)
    .with_for_update(of=m.accounts, key_share=True, skip_locked=True).limit(1))
ACTIVE_JOB = select(m.outbox.c.id).where(m.outbox.c.account_id == bindparam("account_id"),
    m.outbox.c.state == "dispatching").limit(1)
PENDING_JOB = (select(m.outbox).where(m.outbox.c.account_id == bindparam("account_id"),
    m.outbox.c.state == "pending").order_by(m.outbox.c.created_at, m.outbox.c.id)
    .with_for_update(skip_locked=True).limit(1))

ELIGIBLE_ENDPOINTS = select(m.webhook_endpoints.c.id).where(
    m.webhook_endpoints.c.account_id == bindparam("account_id"), eligible_endpoints())
PRUNE_SECRETS = update(m.webhook_endpoints).where(
    m.webhook_endpoints.c.previous_secret_expires_at <= bindparam("now")).values(
        previous_secret_ciphertext=None, previous_secret_version=None, previous_secret_expires_at=None)
DELIVERY = (select(m.deliveries).where(or_(
    and_(m.deliveries.c.state == "pending", m.deliveries.c.next_attempt_at <= bindparam("now")),
    and_(m.deliveries.c.state == "delivering", m.deliveries.c.claim_expires_at <= bindparam("now"))))
    .order_by(m.deliveries.c.created_at).with_for_update(skip_locked=True).limit(1))
ENDPOINT_LOCK = select(m.webhook_endpoints).where(
    m.webhook_endpoints.c.id == bindparam("endpoint_id")).with_for_update(read=True)
EVENT_BODY = select(m.events.c.body).where(m.events.c.id == bindparam("event_id"))
