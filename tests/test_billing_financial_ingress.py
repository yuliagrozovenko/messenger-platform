"""Discriminated signed-event schema retains the existing payment wire contract."""
import json
from uuid import uuid4

import pytest

from messenger_platform_api.billing_payment_ingress import PaymentIngressError, parse_payment_event


def financial_body(kind="refund"):
    body = {"schema_version": "fake-financial-v2", "provider": "fake", "synthetic": True,
        "event_id": str(uuid4()), "object_id": str(uuid4()), "merchant_id": str(uuid4()),
        "currency": "USD", "amount_minor": 100, "status": "succeeded" if kind == "refund" else "opened",
        "occurred_at": "2026-10-11T12:00:00Z", "kind": kind, "financial_object_id": str(uuid4())}
    body.update({"provider_key": "refund-stable-key"} if kind == "refund" else {"revision": 1})
    return body


@pytest.mark.parametrize("field,value", [("amount_minor", 0), ("amount_minor", True), ("amount_minor", 1.1),
    ("amount_minor", "100"), ("amount_minor", 10**12+1), ("currency", "EUR"), ("kind", "payment"),
    ("status", "pending"), ("financial_object_id", uuid4().hex), ("financial_object_id", None),
    ("provider_key", ""), ("provider_key", "a b"), ("provider_key", "x" * 129), ("provider_key", None),
    ("tenant_id", str(uuid4())), ("revision", 1), ("synthetic", False), ("schema_version", "fake-payment-v1")])
def test_refund_intake_rejects_coercions_extra_authority_and_invalid_money(field, value):
    body = financial_body()
    body[field] = value
    with pytest.raises(PaymentIngressError, match="invalid_payment_event_body"):
        parse_payment_event(json.dumps(body).encode())


@pytest.mark.parametrize("status,revision", [("opened", 2), ("won", 1), ("lost", 1), ("opened", True),
    ("opened", "1"), ("opened", 1.0), ("succeeded", 1), ("failed", 2), ("lost", 3)])
def test_dispute_status_and_strict_revision_must_agree(status, revision):
    body = financial_body("dispute")
    body.update(status=status, revision=revision)
    with pytest.raises(PaymentIngressError, match="invalid_payment_event_body"):
        parse_payment_event(json.dumps(body).encode())


def test_duplicate_financial_authority_field_is_rejected():
    raw = json.dumps(financial_body()).encode()
    raw = raw[:-1] + b', "provider_key":"another-key"}'
    with pytest.raises(PaymentIngressError, match="invalid_payment_event_body"):
        parse_payment_event(raw)


def test_zero_payment_v1_remains_valid_and_has_no_financial_fields():
    body = financial_body()
    for field in ("kind", "financial_object_id", "provider_key"):
        del body[field]
    body.update(schema_version="fake-payment-v1", amount_minor=0)
    event = parse_payment_event(json.dumps(body).encode())
    assert event["amount_minor"] == 0 and "kind" not in event
