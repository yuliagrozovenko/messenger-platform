"""Private strict scanner RPC receipt transport decoding, without I/O.

Unintegrated source draft. No SQL, connections, settings, environment, worker,
keys or processes. A decoded DTO proves shape/binding only, not COMMIT, physical
settlement, serving permission, AV admission or readiness. The caller publishes
it only after its own transaction and connection have settled.
"""
from __future__ import annotations

from datetime import datetime, timezone
import json
import re
from uuid import UUID

from asyncpg.pgproto.pgproto import UUID as _AsyncpgUUID

from .media_scan_types import (
    CaptureReceipt, CleanupFinish, ObservationRef, ProjectionReceipt,
    ScanClaim, ScanClaimRequest, ScanDescriptor, ScanEnvelope,
)


__all__ = ["ScanReceiptError", "ScanReceiptCodec"]
INTEGRATION_APPROVED = False
MAX_RECEIPT_BYTES = 8192
_ERROR = "media_scan_receipt_invalid"
_PRIVATE = "media_scan_receipt_private"
_MAX_INT = 2**63 - 1
_UUID_TEXT = re.compile(
    r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\Z", re.ASCII)
_TIMESTAMP = re.compile(
    r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}"
    r"(?:\.[0-9]{1,6})?(?:Z|[+-](?:[01][0-9]|2[0-3]):[0-5][0-9])\Z", re.ASCII)
_MALFORMED = (AttributeError, KeyError, TypeError, ValueError, OverflowError, RecursionError)
_REFERENCE_FIELDS = frozenset((
    "tenant_id", "account_id", "job_id", "generation", "observation_id", "request_digest"))
_CAPTURE_FIELDS = frozenset(("reference", "received_at_us", "replay"))
_FIND_FIELDS = _CAPTURE_FIELDS | {"projection"}
_PROJECTION_FIELDS = frozenset((
    "reference", "projection_id", "disposition", "projected_at_us", "retry_not_before_us", "replay"))
_CLAIM_FIELDS = frozenset((
    "tenant_id", "account_id", "conversation_id", "upload_id", "job_id", "blob_id",
    "generation", "worker_id", "request_id", "lease_id", "upload_version", "required_profile",
    "byte_length", "sha256", "media_type", "claimed_at_us", "deadline_us",
    "quarantine_expires_us", "server_now_us", "admissible"))
_ENVELOPE_FIELDS = frozenset((
    "tenant_id", "account_id", "conversation_id", "upload_id", "job_id", "blob_id",
    "upload_version", "required_profile", "byte_length", "sha256", "media_type",
    "ciphertext", "payload_nonce", "wrapped_dek", "wrap_nonce", "key_id",
    "aad_version", "wrap_version", "deadline_us", "server_now_us"))


class ScanReceiptError(ValueError):
    """One fixed diagnostic; never retain receipt values or underlying errors."""

    def __init__(self):
        super().__init__(_ERROR)

    @property
    def code(self):
        return _ERROR


def _require(condition):
    if condition is not True:
        raise ScanReceiptError() from None


def _keys(value, expected):
    _require(type(value) is dict and len(value) == len(expected)
             and all(type(key) is str for key in value) and set(value) == expected)


def _uuid(value):
    _require(type(value) is UUID and value.int != 0)
    return value


def _json_uuid(value):
    _require(type(value) is str and _UUID_TEXT.fullmatch(value) is not None)
    result = UUID(value)
    _require(result.int != 0 and str(result) == value)
    return result


def _transport_uuid(value):
    # Import the actual concrete driver class. A forged module/qualified name,
    # arbitrary UUID subclass, string, or arbitrary object's str is not trusted.
    _require(type(value) in (UUID, _AsyncpgUUID))
    return _uuid(UUID(str(value)))


def _positive_integer(value):
    _require(type(value) is int and 1 <= value <= _MAX_INT)
    return value


def _pairs(pairs):
    result = {}
    for key, value in pairs:
        _require(type(key) is str and key not in result)
        result[key] = value
    return result


def _reject_number(_value):
    # No valid receipt field is a floating-point number or a JSON constant.
    raise ScanReceiptError() from None


def _receipt(raw):
    _require(type(raw) is str and 1 <= len(raw) <= MAX_RECEIPT_BYTES)
    _require(len(raw.encode("utf-8", errors="strict")) <= MAX_RECEIPT_BYTES)
    value = json.loads(raw, object_pairs_hook=_pairs,
                       parse_constant=_reject_number, parse_float=_reject_number)
    _require(type(value) is dict)
    return value


def _timestamp(value):
    _require(type(value) is str and 1 <= len(value) <= 64
             and _TIMESTAMP.fullmatch(value) is not None)
    parsed = datetime.fromisoformat(value)
    _require(parsed.tzinfo is not None and parsed.utcoffset() is not None)
    # Reject values that cannot represent a finite ordinary UTC instant, too.
    parsed.astimezone(timezone.utc)


class ScanReceiptCodec:
    """One immutable account/worker scope; only existing private DTOs escape."""

    __slots__ = ("_tenant", "_account", "_worker")

    def __init__(self, tenant_id: UUID, account_id: UUID, worker_id: UUID):
        try:
            _require(not any(hasattr(self, name) for name in ("_tenant", "_account", "_worker")))
            tenant, account, worker = _uuid(tenant_id), _uuid(account_id), _uuid(worker_id)
            object.__setattr__(self, "_tenant", tenant)
            object.__setattr__(self, "_account", account)
            object.__setattr__(self, "_worker", worker)
        except _MALFORMED:
            raise ScanReceiptError() from None

    def __repr__(self):
        return "<ScanReceiptCodec private>"

    def __setattr__(self, _name, _value):
        raise TypeError(_PRIVATE)

    def __delattr__(self, _name):
        raise TypeError(_PRIVATE)

    def __copy__(self):
        raise TypeError(_PRIVATE)

    def __deepcopy__(self, _memo):
        raise TypeError(_PRIVATE)

    def __reduce__(self):
        raise TypeError(_PRIVATE)

    def __reduce_ex__(self, _protocol):
        raise TypeError(_PRIVATE)

    def __getstate__(self):
        raise TypeError(_PRIVATE)

    def _request(self, request):
        _require(type(request) is ScanClaimRequest)
        for value in (request.tenant_id, request.account_id, request.job_id,
                      request.worker_id, request.request_id, request.lease_id):
            _uuid(value)
        _require(request.tenant_id == self._tenant and request.account_id == self._account
                 and request.worker_id == self._worker
                 and type(request.lease_secret) is bytes and len(request.lease_secret) == 32)

    def _claim(self, claim):
        _require(type(claim) is ScanClaim)
        self._request(claim.request)
        descriptor = claim.descriptor
        _require(type(descriptor) is ScanDescriptor)
        # Revalidate existing fields without creating a new secret/request.
        ScanDescriptor(descriptor.conversation_id, descriptor.upload_id, descriptor.blob_id,
                       descriptor.upload_version, descriptor.profile, descriptor.byte_length,
                       descriptor.sha256, descriptor.media_type)
        ScanClaim(claim.request, descriptor, claim.generation, claim.claimed_at_us,
                  claim.deadline_us, claim.server_now_us, claim.quarantine_expires_us)

    def _reference(self, reference):
        _require(type(reference) is ObservationRef)
        ObservationRef(reference.tenant_id, reference.account_id, reference.job_id,
                       reference.generation, reference.observation_id, reference.request_digest)
        _require(reference.tenant_id == self._tenant and reference.account_id == self._account)

    def _reference_record(self, value):
        _keys(value, _REFERENCE_FIELDS)
        reference = ObservationRef(
            _json_uuid(value["tenant_id"]), _json_uuid(value["account_id"]),
            _json_uuid(value["job_id"]), value["generation"],
            _json_uuid(value["observation_id"]), value["request_digest"])
        self._reference(reference)
        return reference

    def _matched_reference(self, value, reference):
        _require(self._reference_record(value) == reference)
        return reference

    def _capture_record(self, value, reference):
        return CaptureReceipt(self._matched_reference(value["reference"], reference),
                              value["received_at_us"], value["replay"])

    def _projection_record(self, value, reference):
        _keys(value, _PROJECTION_FIELDS)
        return ProjectionReceipt(
            self._matched_reference(value["reference"], reference),
            _json_uuid(value["projection_id"]), value["disposition"],
            value["projected_at_us"], value["retry_not_before_us"], value["replay"])

    def decode_discover(self, raw: str | None, *, purpose: str) -> UUID | ObservationRef | None:
        try:
            _require(type(purpose) is str and purpose in {"claim", "project"})
            if raw is None:
                return None
            value = _receipt(raw)
            if purpose == "claim":
                _keys(value, frozenset(("job_id", "created_at")))
                _timestamp(value["created_at"])
                return _json_uuid(value["job_id"])
            _keys(value, frozenset(("reference", "created_at")))
            _timestamp(value["created_at"])
            return self._reference_record(value["reference"])
        except _MALFORMED:
            raise ScanReceiptError() from None

    def decode_claim(self, raw: str | None, request: ScanClaimRequest) -> ScanClaim | None:
        try:
            self._request(request)
            if raw is None:
                return None
            value = _receipt(raw)
            _keys(value, _CLAIM_FIELDS)
            _require(type(value["admissible"]) is bool)
            _require((_json_uuid(value["tenant_id"]), _json_uuid(value["account_id"]),
                      _json_uuid(value["job_id"]), _json_uuid(value["worker_id"]),
                      _json_uuid(value["request_id"]), _json_uuid(value["lease_id"]))
                     == (request.tenant_id, request.account_id, request.job_id,
                         request.worker_id, request.request_id, request.lease_id))
            descriptor = ScanDescriptor(
                _json_uuid(value["conversation_id"]), _json_uuid(value["upload_id"]),
                _json_uuid(value["blob_id"]), value["upload_version"], value["required_profile"],
                value["byte_length"], value["sha256"], value["media_type"])
            # False admissibility is valid history, including lookup_only replay.
            # Only SQL NULL is absence. Fresh serving permission belongs to SQL.
            return ScanClaim(request, descriptor, value["generation"], value["claimed_at_us"],
                             value["deadline_us"], value["server_now_us"], value["quarantine_expires_us"])
        except _MALFORMED:
            raise ScanReceiptError() from None

    def decode_envelope(self, rows, claim: ScanClaim) -> ScanEnvelope:
        try:
            self._claim(claim)
            _require(type(rows) in (list, tuple) and len(rows) == 1)
            row = rows[0]
            # The trusted adapter converts its driver Record to a plain dict.
            _keys(row, _ENVELOPE_FIELDS)
            request = claim.request
            _require((_transport_uuid(row["tenant_id"]), _transport_uuid(row["account_id"]),
                      _transport_uuid(row["job_id"]))
                     == (request.tenant_id, request.account_id, request.job_id))
            descriptor = ScanDescriptor(
                _transport_uuid(row["conversation_id"]), _transport_uuid(row["upload_id"]),
                _transport_uuid(row["blob_id"]), row["upload_version"], row["required_profile"],
                row["byte_length"], row["sha256"], row["media_type"])
            _require(descriptor == claim.descriptor)
            _positive_integer(row["deadline_us"])
            _require(row["deadline_us"] == claim.deadline_us)
            fresh_claim = ScanClaim(request, claim.descriptor, claim.generation, claim.claimed_at_us,
                                    row["deadline_us"], row["server_now_us"], claim.quarantine_expires_us)
            return ScanEnvelope(fresh_claim, row["key_id"], row["ciphertext"], row["payload_nonce"],
                                row["wrapped_dek"], row["wrap_nonce"], row["aad_version"], row["wrap_version"])
        except _MALFORMED:
            raise ScanReceiptError() from None

    def decode_capture(self, raw: str, reference: ObservationRef) -> CaptureReceipt:
        try:
            self._reference(reference)
            value = _receipt(raw)
            _keys(value, _CAPTURE_FIELDS)
            return self._capture_record(value, reference)
        except _MALFORMED:
            raise ScanReceiptError() from None

    def decode_find(self, raw: str | None, reference: ObservationRef) -> CaptureReceipt | None:
        try:
            self._reference(reference)
            if raw is None:
                return None
            value = _receipt(raw)
            _keys(value, _FIND_FIELDS)
            receipt = self._capture_record(value, reference)
            if value["projection"] is not None:
                # Its nested shape/binding is mandatory even though the current
                # Store Protocol returns CaptureReceipt only. Project is replayed.
                self._projection_record(value["projection"], reference)
            return receipt
        except _MALFORMED:
            raise ScanReceiptError() from None

    def decode_project(self, raw: str, reference: ObservationRef) -> ProjectionReceipt:
        try:
            self._reference(reference)
            return self._projection_record(_receipt(raw), reference)
        except _MALFORMED:
            raise ScanReceiptError() from None

    def decode_finish(self, raw: str, finish: CleanupFinish) -> str:
        try:
            _require(type(finish) is CleanupFinish)
            self._claim(finish.claim)
            CleanupFinish(finish.claim, finish.finish_id, finish.code)
            value = _receipt(raw)
            if set(value) == {"already_settled"}:
                _keys(value, frozenset(("already_settled",)))
                _require(type(value["already_settled"]) is bool and value["already_settled"] is True)
                return "already_settled"
            _keys(value, frozenset(("finished", "finish_id", "received_at_us", "replay")))
            _require(type(value["finished"]) is bool and value["finished"] is True
                     and type(value["replay"]) is bool)
            _require(_json_uuid(value["finish_id"]) == finish.finish_id)
            _positive_integer(value["received_at_us"])
            return "settled"
        except _MALFORMED:
            raise ScanReceiptError() from None
