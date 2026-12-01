"""Signed, encrypted commit-before-ACK payment intake under a separate role.

An authenticated receipt can remain pending until its provider-object mapping
arrives. Intake never reads client tenant authority or activates a subscription.
"""
import asyncio
import base64
from datetime import datetime, timedelta
import hashlib
import hmac
import json
import re
from uuid import UUID, uuid4

from fastapi import APIRouter, HTTPException, Request
from sqlalchemy import func, insert, select, text, update
from sqlalchemy.exc import DBAPIError, TimeoutError as DatabasePoolTimeout
from starlette.requests import ClientDisconnect

from . import billing_payment_models as pm
from .billing_fake_provider import (KEY_VERSION_HEADER, SIGNATURE_HEADER, TIMESTAMP_HEADER,
    PaymentProviderError, active_merchant, decrypt_merchant_secret, lock_payment_guard,
    merchant_context, require_fake_enabled, validate_batch, validate_money, validate_provider_key)
from .security import decrypt_secret, encrypt_secret, sign_webhook

MAX_RAW_BYTES = 65536
MAX_CIPHERTEXT_BYTES = 131072
BODY_READ_SECONDS = 5
SIGNATURE_WINDOW_SECONDS = 300
EVENT_FIELDS = {"schema_version", "provider", "synthetic", "event_id", "object_id", "merchant_id",
                "currency", "amount_minor", "status", "occurred_at"}


class PaymentIngressError(ValueError):
    def __init__(self, code, status_code=409):
        super().__init__(code)
        self.code, self.status_code = code, status_code


def _json_pairs(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError
        result[key] = value
    return result


def _reject_json_constant(_value):
    raise ValueError


def parse_payment_event(raw):
    """Strict bounded schema; IDs are provider authority, never tenant authority."""
    if type(raw) is not bytes or not 1 <= len(raw) <= MAX_RAW_BYTES:
        raise PaymentIngressError("invalid_payment_event_body", 400)
    try:
        body = json.loads(raw.decode("utf-8"), object_pairs_hook=_json_pairs,
                          parse_constant=_reject_json_constant)
        if type(body) is not dict or body.get("provider") != "fake" or body.get("synthetic") is not True:
            raise ValueError
        financial = body.get("schema_version") == "fake-financial-v2"
        if financial:
            kind = body.get("kind")
            fields = EVENT_FIELDS | {"kind", "financial_object_id"}
            if kind == "refund":
                fields |= {"provider_key"}
                validate_provider_key(body.get("provider_key"))
                statuses = {"succeeded", "failed"}
            elif kind == "dispute":
                fields |= {"revision"}
                statuses = {"opened", "won", "lost"}
                revision = body.get("revision")
                if type(revision) is not int or revision != (1 if body.get("status") == "opened" else 2):
                    raise ValueError
            else:
                raise ValueError
            if type(body.get("amount_minor")) is not int or body["amount_minor"] <= 0:
                raise ValueError
        else:
            fields, statuses = EVENT_FIELDS, {"succeeded", "failed"}
            if body.get("schema_version") != "fake-payment-v1":
                raise ValueError
        if (set(body) != fields or type(body.get("status")) is not str or body["status"] not in statuses):
            raise ValueError
        validate_money(body["amount_minor"], body["currency"])
        for field in ("event_id", "object_id", "merchant_id") + (("financial_object_id",) if financial else ()):
            value = body[field]
            if type(value) is not str or len(value) != 36:
                raise ValueError
            body[field] = UUID(value)
            if str(body[field]) != value:
                raise ValueError
        timestamp = body["occurred_at"]
        if (type(timestamp) is not str or len(timestamp) > 40
                or re.fullmatch(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d{1,6})?(?:Z|\+00:00)", timestamp) is None):
            raise ValueError
        body["occurred_at"] = datetime.fromisoformat(timestamp.replace("Z", "+00:00"))
        if body["occurred_at"].year < 1970 or body["occurred_at"].utcoffset().total_seconds() != 0:
            raise ValueError
        return body
    except Exception:
        raise PaymentIngressError("invalid_payment_event_body", 400) from None


def _header_value(headers, name):
    if hasattr(headers, "getlist"):
        values = headers.getlist(name)
    else:
        values = [value for key, value in headers.items() if type(key) is str and key.lower() == name.lower()]
    if len(values) != 1 or type(values[0]) is not str or len(values[0]) > 256:
        raise PaymentIngressError("invalid_payment_signature", 401)
    return values[0]


def parse_signature_headers(headers):
    timestamp = _header_value(headers, TIMESTAMP_HEADER)
    signature = _header_value(headers, SIGNATURE_HEADER)
    key_version = _header_value(headers, KEY_VERSION_HEADER)
    if (re.fullmatch(r"[0-9]{1,12}", timestamp) is None
            or re.fullmatch(r"v1=[0-9a-f]{64}", signature) is None
            or re.fullmatch(r"[1-9][0-9]{0,9}", key_version) is None
            or int(key_version) > 2**31 - 1):
        raise PaymentIngressError("invalid_payment_signature", 401)
    return timestamp, signature, int(key_version)


def _raw_context(row):
    return {"merchant_id": str(row["merchant_id"]), "receipt_id": str(row["id"]),
            "event_id": str(row["provider_event_id"]), "object_id": str(row["provider_object_id"]),
            "raw_sha256": row["raw_sha256"], "key_version": row["key_version"], "raw_size": row["raw_size"]}


def encrypt_receipt_raw(raw, row, encryption_key):
    if (type(raw) is not bytes or not 1 <= len(raw) <= MAX_RAW_BYTES or len(raw) != row["raw_size"]
            or not hmac.compare_digest(hashlib.sha256(raw).hexdigest(), row["raw_sha256"])):
        raise PaymentIngressError("invalid_payment_event_body", 400)
    envelope = {"schema_version": "payment-raw-v1", "context": _raw_context(row),
                "raw_b64": base64.b64encode(raw).decode("ascii")}
    ciphertext = encrypt_secret(json.dumps(envelope, sort_keys=True, separators=(",", ":")), encryption_key)
    if len(ciphertext) > MAX_CIPHERTEXT_BYTES:
        raise PaymentIngressError("stored_payment_raw_invalid", 503)
    return ciphertext


def decrypt_receipt_raw(row, encryption_key):
    """Trusted processing helper; there is no customer raw-payload download API."""
    try:
        ciphertext = row["raw_ciphertext"]
        if type(ciphertext) is not str or not 1 <= len(ciphertext) <= MAX_CIPHERTEXT_BYTES:
            raise ValueError
        envelope = json.loads(decrypt_secret(ciphertext, encryption_key), object_pairs_hook=_json_pairs)
        if (set(envelope) != {"schema_version", "context", "raw_b64"}
                or envelope["schema_version"] != "payment-raw-v1"
                or envelope["context"] != _raw_context(row) or type(envelope["raw_b64"]) is not str):
            raise ValueError
        raw = base64.b64decode(envelope["raw_b64"], validate=True)
        if (not 1 <= len(raw) <= MAX_RAW_BYTES or len(raw) != row["raw_size"]
                or not hmac.compare_digest(hashlib.sha256(raw).hexdigest(), row["raw_sha256"])):
            raise ValueError
        return raw
    except Exception:
        raise PaymentIngressError("stored_payment_raw_invalid", 503) from None


async def assert_payment_ingress_role(connection):
    privileged = (await connection.execute(text(
        "SELECT rolsuper,rolcreatedb,rolcreaterole,rolinherit,rolbypassrls "
        "FROM pg_roles WHERE rolname=current_user"))).one()
    expected_role = await connection.scalar(text("SELECT current_user=:role"), {"role": pm.INGRESS_ROLE})
    memberships = await connection.scalar(text("SELECT count(*) FROM pg_auth_members "
        "WHERE member=(SELECT oid FROM pg_roles WHERE rolname=current_user)"))
    owns = await connection.scalar(text("SELECT count(*) FROM pg_tables WHERE schemaname='public' "
        "AND tablename IN ('billing_merchants','billing_fake_objects','billing_fake_events',"
        "'billing_payment_raw_receipts','billing_provider_object_mappings') AND tableowner=current_user"))
    allowed = await connection.scalar(text("SELECT "
        "has_table_privilege(current_user,'public.billing_merchants','SELECT') AND "
        "has_table_privilege(current_user,'public.billing_provider_object_mappings','SELECT') AND "
        "has_table_privilege(current_user,'public.billing_payment_raw_receipts','SELECT') AND "
        "has_table_privilege(current_user,'public.billing_payment_raw_receipts','INSERT') AND "
        "has_table_privilege(current_user,'public.billing_payment_raw_receipts','UPDATE')"))
    forbidden = await connection.scalar(text("SELECT "
        "has_table_privilege(current_user,'public.workspaces','SELECT,INSERT,UPDATE,DELETE') OR "
        "has_table_privilege(current_user,'public.messages','SELECT,INSERT,UPDATE,DELETE') OR "
        "has_table_privilege(current_user,'public.users','SELECT,INSERT,UPDATE,DELETE') OR "
        "has_table_privilege(current_user,'public.user_credentials','SELECT,INSERT,UPDATE,DELETE') OR "
        "has_table_privilege(current_user,'public.billing_subscriptions','SELECT,INSERT,UPDATE,DELETE') OR "
        "has_table_privilege(current_user,'public.billing_invoices','SELECT,INSERT,UPDATE,DELETE') OR "
        "has_table_privilege(current_user,'public.billing_fake_objects','SELECT,INSERT,UPDATE,DELETE') OR "
        "has_table_privilege(current_user,'public.billing_fake_events','SELECT,INSERT,UPDATE,DELETE') OR "
        "has_table_privilege(current_user,'public.billing_fake_refunds','SELECT,INSERT,UPDATE,DELETE') OR "
        "has_table_privilege(current_user,'public.billing_fake_disputes','SELECT,INSERT,UPDATE,DELETE') OR "
        "has_table_privilege(current_user,'public.billing_refund_attempts','SELECT,INSERT,UPDATE,DELETE') OR "
        "has_table_privilege(current_user,'public.billing_refund_facts','SELECT,INSERT,UPDATE,DELETE') OR "
        "has_table_privilege(current_user,'public.billing_dispute_facts','SELECT,INSERT,UPDATE,DELETE') OR "
        "has_table_privilege(current_user,'public.billing_financial_blocks','SELECT,INSERT,UPDATE,DELETE') OR "
        "has_table_privilege(current_user,'public.billing_provider_object_mappings','INSERT,UPDATE,DELETE') OR "
        "has_table_privilege(current_user,'public.billing_merchants','INSERT,UPDATE,DELETE') OR "
        "has_table_privilege(current_user,'public.billing_payment_raw_receipts','DELETE')"))
    forced = await connection.scalar(text("SELECT count(*) FROM pg_class WHERE relnamespace='public'::regnamespace "
        "AND relname IN ('billing_merchants','billing_provider_object_mappings','billing_payment_raw_receipts') "
        "AND relrowsecurity AND relforcerowsecurity"))
    if any(privileged) or not expected_role or memberships or owns or not allowed or forbidden or forced != 3:
        raise PaymentIngressError("unsafe_payment_ingress_database_role", 503)


class PaymentIngress:
    def __init__(self, engine, settings, merchant_id):
        self.engine, self.settings, self.merchant_id = engine, settings, UUID(str(merchant_id))
        self._initialized = False

    async def initialize(self):
        require_fake_enabled(self.settings)
        async with self.engine.connect() as connection:
            await assert_payment_ingress_role(connection)
        self._initialized = True

    async def _ready(self):
        require_fake_enabled(self.settings)
        if not self._initialized:
            await self.initialize()

    async def _authenticate(self, session, raw, parsed_headers):
        merchant = await active_merchant(session, self.merchant_id)
        timestamp, signature, key_version = parsed_headers
        now = await session.scalar(select(func.clock_timestamp()))
        if key_version != merchant["key_version"] or abs(now.timestamp() - int(timestamp)) > SIGNATURE_WINDOW_SECONDS:
            raise PaymentIngressError("invalid_payment_signature", 401)
        secret = decrypt_merchant_secret(merchant, self.settings.encryption_key)
        if not hmac.compare_digest(sign_webhook(secret, timestamp, raw), signature):
            raise PaymentIngressError("invalid_payment_signature", 401)

    async def receive(self, raw, headers, *, merchant_id=None):
        await self._ready()
        if merchant_id is not None and UUID(str(merchant_id)) != self.merchant_id:
            raise PaymentIngressError("invalid_payment_merchant", 401)
        if type(raw) is not bytes or not 1 <= len(raw) <= MAX_RAW_BYTES:
            raise PaymentIngressError("payment_webhook_body_too_large" if type(raw) is bytes and len(raw) > MAX_RAW_BYTES
                                      else "invalid_payment_event_body", 413 if type(raw) is bytes and len(raw) > MAX_RAW_BYTES else 400)
        parsed_headers = parse_signature_headers(headers)
        async with merchant_context(self.engine, self.merchant_id) as session:
            await self._authenticate(session, raw, parsed_headers)
            event = parse_payment_event(raw)
            if event["merchant_id"] != self.merchant_id:
                raise PaymentIngressError("invalid_payment_merchant", 401)
            await lock_payment_guard(session, self.merchant_id, "intake", str(event["event_id"]))
            # Pool/advisory waits cannot extend a stale signature or signing key.
            await self._authenticate(session, raw, parsed_headers)
            raw_hash = hashlib.sha256(raw).hexdigest()
            duplicate = (await session.execute(select(pm.raw_receipts).where(
                pm.raw_receipts.c.provider_event_id == event["event_id"],
                pm.raw_receipts.c.raw_sha256 == raw_hash))).mappings().first()
            if duplicate:
                result = {"receipt_id": duplicate["id"], "duplicate": True}
            else:
                prior = await session.scalar(select(pm.raw_receipts.c.id).where(
                    pm.raw_receipts.c.provider_event_id == event["event_id"]).limit(1))
                receipt = {"id": uuid4(), "merchant_id": self.merchant_id, "key_version": parsed_headers[2],
                           "provider_event_id": event["event_id"], "provider_object_id": event["object_id"],
                           "raw_sha256": raw_hash, "raw_size": len(raw), "synthetic": True}
                await session.execute(insert(pm.raw_receipts).values(**receipt,
                    raw_ciphertext=encrypt_receipt_raw(raw, receipt, self.settings.encryption_key),
                    state="quarantined" if prior else "pending", error_code="payment_event_conflict" if prior else None))
                result = {"receipt_id": receipt["id"], "duplicate": False}
            # The INSERT's merchant FK can wait after the initial signature
            # check. Recheck key, revocation and the DB deadline before commit.
            await self._authenticate(session, raw, parsed_headers)
        # The context has committed before a caller or router can acknowledge.
        return result

    async def fetch_pending(self, limit=100, *, object_id=None, tenant_id=None):
        await self._ready()
        validate_batch(limit)
        async with merchant_context(self.engine, self.merchant_id) as session:
            conditions = [pm.raw_receipts.c.state == "pending"]
            source = pm.raw_receipts
            if tenant_id is not None:
                source = source.join(pm.object_mappings,
                    (pm.object_mappings.c.merchant_id == pm.raw_receipts.c.merchant_id)
                    & (pm.object_mappings.c.provider_object_id == pm.raw_receipts.c.provider_object_id))
                conditions.append(pm.object_mappings.c.tenant_id == UUID(str(tenant_id)))
            if object_id is None:
                conditions.append(pm.raw_receipts.c.next_attempt_at <= func.clock_timestamp())
            else:
                conditions.append(pm.raw_receipts.c.provider_object_id == UUID(str(object_id)))
            return [dict(row) for row in (await session.execute(select(pm.raw_receipts).select_from(source).where(*conditions)
                .order_by(pm.raw_receipts.c.next_attempt_at, pm.raw_receipts.c.created_at,
                          pm.raw_receipts.c.id).limit(limit))).mappings()]

    async def get_receipt(self, receipt_id):
        await self._ready()
        async with merchant_context(self.engine, self.merchant_id) as session:
            row = (await session.execute(select(pm.raw_receipts).where(
                pm.raw_receipts.c.id == UUID(str(receipt_id))))).mappings().first()
            if not row:
                raise PaymentIngressError("payment_receipt_not_found", 404)
            return dict(row)

    async def has_pending_for_object(self, object_id, tenant_id):
        """Protected exact-parent check; no LIMIT can hide another receipt."""
        await self._ready()
        async with merchant_context(self.engine, self.merchant_id) as session:
            return await session.scalar(select(select(pm.raw_receipts.c.id).join(pm.object_mappings,
                (pm.object_mappings.c.merchant_id == pm.raw_receipts.c.merchant_id)
                & (pm.object_mappings.c.provider_object_id == pm.raw_receipts.c.provider_object_id)).where(
                    pm.raw_receipts.c.provider_object_id == UUID(str(object_id)),
                    pm.object_mappings.c.tenant_id == UUID(str(tenant_id)),
                    pm.raw_receipts.c.state == "pending").exists()))

    def decrypt_receipt_raw(self, row):
        if row["merchant_id"] != self.merchant_id:
            raise PaymentIngressError("stored_payment_raw_invalid", 503)
        return decrypt_receipt_raw(row, self.settings.encryption_key)

    async def lookup_mapping(self, object_id):
        await self._ready()
        async with merchant_context(self.engine, self.merchant_id) as session:
            row = (await session.execute(select(pm.object_mappings).where(
                pm.object_mappings.c.provider_object_id == UUID(str(object_id))))).mappings().first()
            return dict(row) if row else None

    async def mark_receipt(self, receipt_id, state, error_code=None):
        await self._ready()
        if (type(state) is not str or state not in {"pending", "processed", "quarantined"}
                or (error_code is not None and (type(error_code) is not str
                    or re.fullmatch(r"[a-z0-9_]{1,80}", error_code) is None))
                or (state == "processed" and error_code is not None)):
            raise PaymentIngressError("invalid_payment_receipt_transition", 400)
        async with merchant_context(self.engine, self.merchant_id) as session:
            row = (await session.execute(select(pm.raw_receipts).where(pm.raw_receipts.c.id == UUID(str(receipt_id)))
                .with_for_update())).mappings().first()
            if not row:
                raise PaymentIngressError("payment_receipt_not_found", 404)
            if row["state"] != "pending":
                # Another controller can commit projection before this worker's
                # stale missing-mapping observation schedules its retry. Retain
                # terminal evidence without regressing state or retry counters.
                if state == "pending":
                    return dict(row)
                if row["state"] != state or row["error_code"] != error_code:
                    raise PaymentIngressError("payment_receipt_terminal_conflict")
                return dict(row)
            if state == "pending":
                now = await session.scalar(select(func.clock_timestamp()))
                values = {"state": state, "error_code": error_code,
                          "processing_attempts": min(row["processing_attempts"] + 1, 1000),
                          "next_attempt_at": now + timedelta(seconds=1)}
            else:
                values = {"state": state, "error_code": error_code, "processed_at": func.clock_timestamp(),
                          "processing_attempts": min(row["processing_attempts"] + 1, 1000)}
            return dict((await session.execute(update(pm.raw_receipts).where(pm.raw_receipts.c.id == row["id"])
                .values(**values)
                .returning(pm.raw_receipts))).mappings().one())


async def _read_body(request):
    raw = bytearray()
    try:
        async with asyncio.timeout(BODY_READ_SECONDS):
            async for chunk in request.stream():
                if len(raw) + len(chunk) > MAX_RAW_BYTES:
                    raise PaymentIngressError("payment_webhook_body_too_large", 413)
                raw.extend(chunk)
    except TimeoutError:
        raise PaymentIngressError("payment_webhook_body_timeout", 408) from None
    except ClientDisconnect:
        raise PaymentIngressError("payment_webhook_body_incomplete", 400) from None
    return bytes(raw)


def router():
    routes = APIRouter(tags=["Local fake payment authenticated raw webhook"])

    @routes.post("/v1/provider-webhooks/payments/fake/{merchant_id}")
    async def receive(merchant_id: UUID, request: Request):
        service = getattr(request.app.state, "billing_payment_ingress", None)
        settings = request.app.state.settings
        try:
            require_fake_enabled(settings)
            if service is None:
                raise PaymentIngressError("fake_payment_disabled", 404)
            if request.headers.get("Content-Encoding", "identity").lower() != "identity":
                raise PaymentIngressError("unsupported_payment_content_encoding", 400)
            parse_signature_headers(request.headers)
            raw = await _read_body(request)
            result = await service.receive(raw, request.headers, merchant_id=merchant_id)
        except (PaymentIngressError, PaymentProviderError) as exc:
            raise HTTPException(exc.status_code, exc.code) from None
        except (DBAPIError, DatabasePoolTimeout):
            raise HTTPException(503, "payment_storage_unavailable") from None
        return {"receipt_id": str(result["receipt_id"]), "duplicate": result["duplicate"]}

    return routes
