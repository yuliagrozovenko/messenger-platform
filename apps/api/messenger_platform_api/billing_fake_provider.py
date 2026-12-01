"""Independent durable payment truth for the explicitly enabled local fake mode.

This role cannot see invoices, subscriptions, tenant data or raw intake. Provider
requests commit before returning; a lost caller response does not erase payment
truth. Nothing in this module sends a network request or performs a real charge.
"""
from contextlib import asynccontextmanager
import hashlib
import hmac
import json
import re
from uuid import UUID, uuid4

from sqlalchemy import func, insert, select, text, update
from sqlalchemy.ext.asyncio import AsyncSession

from . import billing_payment_models as pm
from .security import decrypt_secret, encrypt_secret, sign_webhook

MAX_AMOUNT_MINOR = 10**12
MAX_BATCH = 100
TIMESTAMP_HEADER = "X-MP-Payment-Timestamp"
SIGNATURE_HEADER = "X-MP-Payment-Signature"
KEY_VERSION_HEADER = "X-MP-Payment-Key-Version"


class PaymentProviderError(ValueError):
    """Fixed safe codes only; no raw payload, signing secret or database URL."""

    def __init__(self, code, status_code=409):
        super().__init__(code)
        self.code, self.status_code = code, status_code


def require_fake_enabled(settings):
    if (settings.environment not in ("development", "test")
            or getattr(settings, "billing_fake_enabled", False) is not True):
        raise PaymentProviderError("fake_payment_disabled", 404)
    if not settings.encryption_key:
        raise PaymentProviderError("payment_encryption_not_configured", 503)


def validate_provider_key(value):
    if type(value) is not str or re.fullmatch(r"[!-~]{1,128}", value) is None:
        raise PaymentProviderError("invalid_payment_provider_key", 400)
    return value


def validate_money(amount_minor, currency):
    if type(amount_minor) is not int or not 0 <= amount_minor <= MAX_AMOUNT_MINOR:
        raise PaymentProviderError("invalid_payment_amount", 400)
    if type(currency) is not str or currency not in {"RUB", "USD"}:
        raise PaymentProviderError("invalid_payment_currency", 400)


def validate_batch(limit):
    if type(limit) is not int or not 1 <= limit <= MAX_BATCH:
        raise PaymentProviderError("invalid_payment_batch", 400)
    return limit


def payment_request_hash(amount_minor, currency):
    validate_money(amount_minor, currency)
    value = {"schema_version": "fake-payment-request-v1", "amount_minor": amount_minor,
             "currency": currency, "synthetic": True}
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def encrypt_merchant_secret(secret, merchant_id, key_version, encryption_key):
    if (type(secret) is not str or re.fullmatch(r"[!-~]{32,256}", secret) is None
            or type(key_version) is not int or not 1 <= key_version <= 2**31 - 1):
        raise PaymentProviderError("invalid_payment_merchant_secret", 400)
    envelope = {"schema_version": "payment-merchant-secret-v1",
                "context": {"merchant_id": str(UUID(str(merchant_id))), "key_version": key_version},
                "secret": secret}
    return encrypt_secret(json.dumps(envelope, sort_keys=True, separators=(",", ":")), encryption_key)


def decrypt_merchant_secret(row, encryption_key):
    try:
        ciphertext = row["secret_ciphertext"]
        if type(ciphertext) is not str or not 1 <= len(ciphertext) <= 4096:
            raise ValueError
        envelope = json.loads(decrypt_secret(ciphertext, encryption_key))
        if (set(envelope) != {"schema_version", "context", "secret"}
                or envelope["schema_version"] != "payment-merchant-secret-v1"
                or envelope["context"] != {"merchant_id": str(row["id"]), "key_version": row["key_version"]}
                or type(envelope["secret"]) is not str
                or re.fullmatch(r"[!-~]{32,256}", envelope["secret"]) is None):
            raise ValueError
        return envelope["secret"]
    except Exception:
        raise PaymentProviderError("stored_payment_merchant_secret_invalid", 503) from None


@asynccontextmanager
async def merchant_context(engine, merchant_id):
    """A transaction-local scope, reset by commit/rollback before pool reuse."""
    async with AsyncSession(engine, expire_on_commit=False) as session:
        async with session.begin():
            await session.execute(text("SELECT set_config('app.billing_merchant_id', :merchant, true)"),
                                  {"merchant": str(UUID(str(merchant_id)))})
            yield session


def advisory_key(merchant_id, namespace, value):
    material = b"payment-guard-v1\0" + UUID(str(merchant_id)).bytes + b"\0" + namespace.encode("ascii") + b"\0" + value.encode("ascii")
    return int.from_bytes(hashlib.sha256(material).digest()[:8], "big", signed=True)


async def lock_payment_guard(session, merchant_id, namespace, value):
    await session.execute(text("SELECT pg_advisory_xact_lock(:guard)"),
                          {"guard": advisory_key(merchant_id, namespace, value)})


async def assert_fake_provider_role(connection):
    privileged = (await connection.execute(text(
        "SELECT rolsuper,rolcreatedb,rolcreaterole,rolinherit,rolbypassrls "
        "FROM pg_roles WHERE rolname=current_user"))).one()
    expected_role = await connection.scalar(text("SELECT current_user=:role"), {"role": pm.FAKE_ROLE})
    memberships = await connection.scalar(text("SELECT count(*) FROM pg_auth_members "
        "WHERE member=(SELECT oid FROM pg_roles WHERE rolname=current_user)"))
    owns = await connection.scalar(text("SELECT count(*) FROM pg_tables WHERE schemaname='public' "
        "AND tablename IN ('billing_merchants','billing_fake_objects','billing_fake_events',"
        "'billing_payment_raw_receipts','billing_provider_object_mappings','billing_fake_refunds',"
        "'billing_fake_disputes','billing_refund_attempts','billing_refund_facts',"
        "'billing_dispute_facts','billing_financial_blocks') AND tableowner=current_user"))
    allowed = await connection.scalar(text("SELECT "
        "has_table_privilege(current_user,'public.billing_merchants','SELECT') AND "
        "has_table_privilege(current_user,'public.billing_fake_objects','SELECT') AND "
        "has_table_privilege(current_user,'public.billing_fake_objects','INSERT') AND "
        "has_table_privilege(current_user,'public.billing_fake_objects','UPDATE') AND "
        "has_table_privilege(current_user,'public.billing_fake_events','SELECT') AND "
        "has_table_privilege(current_user,'public.billing_fake_events','INSERT') AND "
        "has_table_privilege(current_user,'public.billing_fake_events','UPDATE') AND "
        "has_table_privilege(current_user,'public.billing_fake_refunds','SELECT') AND "
        "has_table_privilege(current_user,'public.billing_fake_refunds','INSERT') AND "
        "has_table_privilege(current_user,'public.billing_fake_refunds','UPDATE') AND "
        "has_table_privilege(current_user,'public.billing_fake_disputes','SELECT') AND "
        "has_table_privilege(current_user,'public.billing_fake_disputes','INSERT') AND "
        "has_table_privilege(current_user,'public.billing_fake_disputes','UPDATE')"))
    forbidden = await connection.scalar(text("SELECT "
        "has_table_privilege(current_user,'public.workspaces','SELECT,INSERT,UPDATE,DELETE') OR "
        "has_table_privilege(current_user,'public.messages','SELECT,INSERT,UPDATE,DELETE') OR "
        "has_table_privilege(current_user,'public.users','SELECT,INSERT,UPDATE,DELETE') OR "
        "has_table_privilege(current_user,'public.user_credentials','SELECT,INSERT,UPDATE,DELETE') OR "
        "has_table_privilege(current_user,'public.billing_subscriptions','SELECT,INSERT,UPDATE,DELETE') OR "
        "has_table_privilege(current_user,'public.billing_invoices','SELECT,INSERT,UPDATE,DELETE') OR "
        "has_table_privilege(current_user,'public.billing_refund_attempts','SELECT,INSERT,UPDATE,DELETE') OR "
        "has_table_privilege(current_user,'public.billing_refund_facts','SELECT,INSERT,UPDATE,DELETE') OR "
        "has_table_privilege(current_user,'public.billing_dispute_facts','SELECT,INSERT,UPDATE,DELETE') OR "
        "has_table_privilege(current_user,'public.billing_financial_blocks','SELECT,INSERT,UPDATE,DELETE') OR "
        "has_table_privilege(current_user,'public.billing_payment_raw_receipts','SELECT,INSERT,UPDATE,DELETE') OR "
        "has_table_privilege(current_user,'public.billing_provider_object_mappings','SELECT,INSERT,UPDATE,DELETE') OR "
        "has_table_privilege(current_user,'public.billing_merchants','INSERT,UPDATE,DELETE') OR "
        "has_table_privilege(current_user,'public.billing_fake_objects','DELETE') OR "
        "has_table_privilege(current_user,'public.billing_fake_events','DELETE') OR "
        "has_table_privilege(current_user,'public.billing_fake_refunds','DELETE,TRUNCATE,REFERENCES,TRIGGER') OR "
        "has_table_privilege(current_user,'public.billing_fake_disputes','DELETE,TRUNCATE,REFERENCES,TRIGGER')"))
    forced = await connection.scalar(text("SELECT count(*) FROM pg_class WHERE relnamespace='public'::regnamespace "
        "AND relname IN ('billing_merchants','billing_fake_objects','billing_fake_events',"
        "'billing_fake_refunds','billing_fake_disputes') "
        "AND relrowsecurity AND relforcerowsecurity"))
    if any(privileged) or not expected_role or memberships or owns or not allowed or forbidden or forced != 5:
        raise PaymentProviderError("unsafe_fake_payment_database_role", 503)


async def active_merchant(session, merchant_id):
    row = (await session.execute(select(pm.merchants).where(pm.merchants.c.id == merchant_id))).mappings().first()
    if not row or row["provider"] != "fake" or row["revoked_at"] is not None or row["synthetic"] is not True:
        raise PaymentProviderError("invalid_payment_merchant", 401)
    return row


class FakePaymentProvider:
    def __init__(self, engine, settings, merchant_id):
        self.engine, self.settings, self.merchant_id = engine, settings, UUID(str(merchant_id))
        self._initialized = False

    async def initialize(self):
        require_fake_enabled(self.settings)
        async with self.engine.connect() as connection:
            await assert_fake_provider_role(connection)
        self._initialized = True

    async def _ready(self):
        require_fake_enabled(self.settings)
        if not self._initialized:
            await self.initialize()

    async def create_payment(self, provider_key, amount_minor, currency):
        await self._ready()
        validate_provider_key(provider_key)
        request_hash = payment_request_hash(amount_minor, currency)
        async with merchant_context(self.engine, self.merchant_id) as session:
            await lock_payment_guard(session, self.merchant_id, "create", provider_key)
            await active_merchant(session, self.merchant_id)
            row = (await session.execute(select(pm.fake_objects).where(
                pm.fake_objects.c.provider_key == provider_key))).mappings().first()
            if row:
                if not hmac.compare_digest(row["request_hash"], request_hash):
                    raise PaymentProviderError("payment_provider_idempotency_conflict")
                result = dict(row)
            else:
                result = dict((await session.execute(insert(pm.fake_objects).values(
                    id=uuid4(), merchant_id=self.merchant_id, provider_key=provider_key,
                    request_hash=request_hash, amount_minor=amount_minor, currency=currency,
                    state="pending", synthetic=True).returning(pm.fake_objects))).mappings().one())
            await active_merchant(session, self.merchant_id)
        return result

    async def get_payment(self, provider_key=None, *, object_id=None):
        await self._ready()
        if (provider_key is None) == (object_id is None):
            raise PaymentProviderError("invalid_payment_object_lookup", 400)
        predicate = (pm.fake_objects.c.provider_key == validate_provider_key(provider_key)
                     if provider_key is not None else pm.fake_objects.c.id == UUID(str(object_id)))
        async with merchant_context(self.engine, self.merchant_id) as session:
            await active_merchant(session, self.merchant_id)
            row = (await session.execute(select(pm.fake_objects).where(predicate))).mappings().first()
            if not row:
                raise PaymentProviderError("payment_provider_object_not_found", 404)
            return dict(row)

    async def confirm(self, object_id, outcome="succeeded"):
        await self._ready()
        if type(outcome) is not str or outcome not in {"succeeded", "failed"}:
            raise PaymentProviderError("invalid_payment_provider_outcome", 400)
        async with merchant_context(self.engine, self.merchant_id) as session:
            row = (await session.execute(select(pm.fake_objects).where(pm.fake_objects.c.id == UUID(str(object_id)))
                .with_for_update())).mappings().first()
            await active_merchant(session, self.merchant_id)
            if not row:
                raise PaymentProviderError("payment_provider_object_not_found", 404)
            if row["state"] != "pending":
                if row["state"] != outcome:
                    raise PaymentProviderError("payment_provider_terminal_conflict")
                result = dict(row)
            else:
                now = await session.scalar(select(func.clock_timestamp()))
                event_id = uuid4()
                body = {"schema_version": "fake-payment-v1", "provider": "fake", "synthetic": True,
                        "event_id": str(event_id), "object_id": str(row["id"]),
                        "merchant_id": str(self.merchant_id), "currency": row["currency"],
                        "amount_minor": row["amount_minor"], "status": outcome,
                        "occurred_at": now.isoformat().replace("+00:00", "Z")}
                result = dict((await session.execute(update(pm.fake_objects).where(pm.fake_objects.c.id == row["id"])
                    .values(state=outcome, confirmed_at=now).returning(pm.fake_objects))).mappings().one())
                await session.execute(insert(pm.fake_events).values(id=event_id, merchant_id=self.merchant_id,
                    object_id=row["id"], type="payment." + outcome, occurred_at=now, body=body,
                    delivery_state="pending", delivery_attempts=0, synthetic=True))
            await active_merchant(session, self.merchant_id)
        return result

    async def pending_events(self, limit=100):
        await self._ready()
        validate_batch(limit)
        async with merchant_context(self.engine, self.merchant_id) as session:
            await active_merchant(session, self.merchant_id)
            return [dict(row) for row in (await session.execute(select(pm.fake_events).where(
                pm.fake_events.c.delivery_state == "pending").order_by(pm.fake_events.c.occurred_at,
                pm.fake_events.c.id).limit(limit))).mappings()]

    async def signed_event(self, event):
        """Sign only immutable stored provider truth, never a caller-supplied body."""
        from .billing_payment_ingress import parse_payment_event
        await self._ready()
        async with merchant_context(self.engine, self.merchant_id) as session:
            row = (await session.execute(select(pm.fake_events).where(pm.fake_events.c.id == UUID(str(event["id"])))
                .with_for_update())).mappings().first()
            merchant = await active_merchant(session, self.merchant_id)
            if not row:
                raise PaymentProviderError("payment_provider_event_not_found", 404)
            raw = json.dumps(row["body"], sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()
            parsed = parse_payment_event(raw)
            if (parsed["event_id"] != row["id"] or parsed["object_id"] != row["object_id"]
                    or parsed["merchant_id"] != self.merchant_id
                    or parsed.get("kind", "payment") + "." + parsed["status"] != row["type"]
                    or parsed["occurred_at"] != row["occurred_at"]):
                raise PaymentProviderError("stored_payment_provider_event_invalid", 503)
            timestamp = str(int((await session.scalar(select(func.clock_timestamp()))).timestamp()))
            secret = decrypt_merchant_secret(merchant, self.settings.encryption_key)
            headers = {TIMESTAMP_HEADER: timestamp, KEY_VERSION_HEADER: str(merchant["key_version"]),
                       SIGNATURE_HEADER: sign_webhook(secret, timestamp, raw), "Content-Type": "application/json"}
            await session.execute(update(pm.fake_events).where(pm.fake_events.c.id == row["id"])
                .values(delivery_attempts=min(row["delivery_attempts"] + 1, 1000)))
        return raw, headers

    async def create_refund(self, provider_key, payment_object_id, amount_minor, currency):
        from .billing_fake_financial import create_refund
        return await create_refund(self, provider_key, payment_object_id, amount_minor, currency)

    async def get_refund(self, provider_key=None, *, refund_id=None):
        from .billing_fake_financial import get_refund
        return await get_refund(self, provider_key, refund_id=refund_id)

    async def confirm_refund(self, refund_id, *, outcome="succeeded"):
        from .billing_fake_financial import confirm_refund
        return await confirm_refund(self, refund_id, outcome=outcome)

    async def open_dispute(self, payment_object_id, *, amount_minor=None):
        from .billing_fake_financial import open_dispute
        return await open_dispute(self, payment_object_id, amount_minor=amount_minor)

    async def get_dispute(self, dispute_id):
        from .billing_fake_financial import get_dispute
        return await get_dispute(self, dispute_id)

    async def resolve_dispute(self, dispute_id, *, outcome):
        from .billing_fake_financial import resolve_dispute
        return await resolve_dispute(self, dispute_id, outcome=outcome)

    async def get_financial_event(self, event_id):
        from .billing_fake_financial import get_financial_event
        return await get_financial_event(self, event_id)

    async def mark_event_delivered(self, event_id):
        await self._ready()
        async with merchant_context(self.engine, self.merchant_id) as session:
            await active_merchant(session, self.merchant_id)
            row = (await session.execute(update(pm.fake_events).where(pm.fake_events.c.id == UUID(str(event_id)))
                .values(delivery_state="delivered").returning(pm.fake_events))).mappings().first()
            if not row:
                raise PaymentProviderError("payment_provider_event_not_found", 404)
            return dict(row)
