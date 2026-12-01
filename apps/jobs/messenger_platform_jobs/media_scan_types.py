"""Private immutable scanner shapes and bounded versioned metadata codecs.

Standard library only; no database, keys, environment, native decoder or network.
AV is exactly not_run/av_gate_closed. These types confer no scanner authority,
COMMIT acknowledgement, physical cleanup or runtime readiness.
"""
from __future__ import annotations

from dataclasses import dataclass, field
import hashlib
import json
import math
import re
import secrets
from uuid import UUID

MAX_BYTES = 2 * 1024 * 1024
MAX_RECORD_BYTES = 2048
MAX_INT = 2**63 - 1
FORMAT_VERSION = 1
STRUCTURAL_POLICY = "m1-structural-v1"
AV_OUTCOME = "not_run"
AV_CODE = "av_gate_closed"
_HEX = re.compile(r"[0-9a-f]{64}\Z", re.ASCII)
_KEY_ID = re.compile(r"[a-z0-9][a-z0-9_-]{0,31}\Z", re.ASCII)
_MIMES = frozenset({"image/png", "text/plain"})
# Frozen v1 policy codes from the existing child protocol/policy; no prefix match.
_REJECTED = frozenset("""file_size media_type_not_allowed png_decoded_bound
png_zlib_trailing png_scanline_length png_filter png_zlib_truncated png_zlib_invalid
png_signature png_chunk_count png_chunk_truncated png_chunk_name png_crc
png_chunk_not_allowed png_ihdr_order png_ihdr png_dimensions png_color_depth png_methods
png_palette_order png_palette_length png_transparency_order png_transparency png_palette_missing
png_iend png_trailing_bytes png_iend_missing png_decoder_mismatch png_palette_index png_animated
png_pillow_rejected txt_invalid_utf8 txt_bom_not_allowed txt_control txt_bidi_control""".split())
_UNCONFIRMED = frozenset("""inspection_internal decoder_unavailable decoder_version
inspection_platform_unverified inspection_process inspection_pipe inspection_exit
inspection_timeout inspection_cancelled inspection_output""".split())
_FINISH_CODES = frozenset({"attempt_deadline", "attempt_cancelled", "object_superseded", "envelope_unavailable"})
_DISPOSITIONS = frozenset({"retry_wait", "rejected_structure", "failed_unconfirmed", "superseded"})
__all__ = ["ScanTypesError", "ScanClaimRequest", "ScanDescriptor", "ScanClaim",
    "ScanEnvelope", "ScanObservation", "ObservationRef", "CleanupFinish",
    "CaptureReceipt", "ProjectionReceipt", "PendingCapture"]


class ScanTypesError(ValueError):
    """One fixed diagnostic; never interpolate caller data."""

    def __init__(self):
        super().__init__("media_scan_types_invalid")


def _require(value):
    if value is not True:
        raise ScanTypesError() from None


def _uuid(value):
    _require(type(value) is UUID and value.int != 0)


def _integer(value, minimum=1, maximum=MAX_INT):
    _require(type(value) is int and minimum <= value <= maximum)


def _digest(value):
    _require(type(value) is str and _HEX.fullmatch(value) is not None)


def _mime(value):
    _require(type(value) is str and value in _MIMES)


def _canonical(value):
    # Only internal fixed-key records whose fields have already been validated.
    try:
        raw = json.dumps(value, sort_keys=True, ensure_ascii=True,
                         separators=(",", ":"), allow_nan=False).encode("ascii")
    except (TypeError, ValueError, OverflowError, RecursionError):
        raise ScanTypesError() from None
    _require(1 <= len(raw) <= MAX_RECORD_BYTES)
    return raw


class _SerializationGuard:
    __slots__ = ()

    def __deepcopy__(self, memo):
        raise TypeError("media_scan_types_private")


@dataclass(frozen=True, slots=True, repr=False)
class _Private:
    # Also stop dataclasses.asdict/astuple, which otherwise recursively expose a
    # hidden capability despite fixed repr and slots. Canonical methods are the
    # only supported serialization and explicitly omit this internal guard.
    _serialization_guard: _SerializationGuard = field(
        default_factory=_SerializationGuard, init=False, compare=False)

    def __repr__(self):
        return "<" + type(self).__name__ + " private>"

    def __reduce_ex__(self, protocol):
        raise TypeError("media_scan_types_private")

    def __copy__(self):
        raise TypeError("media_scan_types_private")

    def __deepcopy__(self, memo):
        raise TypeError("media_scan_types_private")


@dataclass(frozen=True, slots=True, repr=False)
class ScanClaimRequest(_Private):
    tenant_id: UUID
    account_id: UUID
    job_id: UUID
    worker_id: UUID
    request_id: UUID
    lease_id: UUID
    _lease_secret: bytes = field(init=False)

    def __post_init__(self):
        for value in (self.tenant_id, self.account_id, self.job_id,
                      self.worker_id, self.request_id, self.lease_id):
            _uuid(value)
        secret = secrets.token_bytes(32)
        _require(type(secret) is bytes and len(secret) == 32)
        object.__setattr__(self, "_lease_secret", secret)

    @property
    def lease_secret(self) -> bytes:
        return self._lease_secret

    @property
    def lease_verifier(self) -> str:
        return hashlib.sha256(self._lease_secret).hexdigest()

    def canonical_bytes(self) -> bytes:
        # A pre-claim request record, not a persisted SQL source cell.
        return _canonical({"format_version": FORMAT_VERSION, "kind": "claim_request",
            "tenant_id": str(self.tenant_id), "account_id": str(self.account_id),
            "job_id": str(self.job_id), "worker_id": str(self.worker_id),
            "request_id": str(self.request_id), "lease_id": str(self.lease_id),
            "secret_verifier": self.lease_verifier})


@dataclass(frozen=True, slots=True, repr=False)
class ScanDescriptor(_Private):
    conversation_id: UUID
    upload_id: UUID
    blob_id: UUID
    upload_version: int
    profile: int
    byte_length: int
    sha256: str
    media_type: str

    def __post_init__(self):
        for value in (self.conversation_id, self.upload_id, self.blob_id):
            _uuid(value)
        _integer(self.upload_version, 2, 2)
        _integer(self.profile, 1, 1)
        _integer(self.byte_length, 1, MAX_BYTES)
        _digest(self.sha256)
        _mime(self.media_type)


@dataclass(frozen=True, slots=True, repr=False)
class ScanClaim(_Private):
    request: ScanClaimRequest
    descriptor: ScanDescriptor
    generation: int
    claimed_at_us: int
    deadline_us: int
    server_now_us: int
    quarantine_expires_us: int

    def __post_init__(self):
        _require(type(self.request) is ScanClaimRequest and type(self.descriptor) is ScanDescriptor)
        _integer(self.generation, 1, 3)
        for value in (self.claimed_at_us, self.deadline_us,
                      self.server_now_us, self.quarantine_expires_us):
            _integer(value)
        _require(self.claimed_at_us < self.deadline_us <= self.claimed_at_us + 45_000_000
                 and self.deadline_us <= self.quarantine_expires_us
                 and self.server_now_us >= self.claimed_at_us)
        # Exact claim replay can return history after deadline/quarantine. The
        # worker/SQL must recheck current serving rights; this type grants none.

    def _source_record(self):
        request, descriptor = self.request, self.descriptor
        return {"format_version": FORMAT_VERSION, "kind": "claim",
            "tenant_id": str(request.tenant_id), "account_id": str(request.account_id),
            "conversation_id": str(descriptor.conversation_id), "upload_id": str(descriptor.upload_id),
            "job_id": str(request.job_id), "blob_id": str(descriptor.blob_id),
            "generation": self.generation, "data": {
                "worker_id": str(request.worker_id), "request_id": str(request.request_id),
                "lease_id": str(request.lease_id), "secret_verifier": request.lease_verifier,
                "upload_version": descriptor.upload_version, "required_profile": descriptor.profile,
                "byte_length": descriptor.byte_length, "sha256": descriptor.sha256,
                "media_type": descriptor.media_type, "claimed_at_us": self.claimed_at_us,
                "deadline_us": self.deadline_us, "quarantine_expires_us": self.quarantine_expires_us}}

    def canonical_bytes(self) -> bytes:
        return _canonical(self._source_record())


@dataclass(frozen=True, slots=True, repr=False)
class ScanEnvelope(_Private):
    claim: ScanClaim
    key_id: str
    ciphertext: bytes
    payload_nonce: bytes
    wrapped_dek: bytes
    wrap_nonce: bytes
    aad_version: int = 1
    wrap_version: int = 1

    def __post_init__(self):
        _require(type(self.claim) is ScanClaim)
        _require(type(self.key_id) is str and _KEY_ID.fullmatch(self.key_id) is not None)
        _require(type(self.ciphertext) is bytes
                 and len(self.ciphertext) == self.claim.descriptor.byte_length + 16)
        for value, length in ((self.payload_nonce, 12), (self.wrapped_dek, 48), (self.wrap_nonce, 12)):
            _require(type(value) is bytes and len(value) == length)
        _integer(self.aad_version, 1, 1)
        _integer(self.wrap_version)

    def binding_kwargs(self) -> dict:
        """Explicit private kwargs for existing MediaBlobBinding; no API import."""
        request, descriptor = self.claim.request, self.claim.descriptor
        return {"tenant_id": request.tenant_id, "account_id": request.account_id,
            "conversation_id": descriptor.conversation_id, "upload_id": descriptor.upload_id,
            "blob_id": descriptor.blob_id, "sha256": descriptor.sha256,
            "byte_length": descriptor.byte_length, "media_type": descriptor.media_type,
            "policy_version": descriptor.profile}

    def crypto_kwargs(self) -> dict:
        """Explicit private kwargs for existing EncryptedMediaBlob."""
        return {"key_id": self.key_id, "ciphertext": self.ciphertext,
            "payload_nonce": self.payload_nonce, "wrapped_dek": self.wrapped_dek,
            "wrap_nonce": self.wrap_nonce, "aad_version": self.aad_version,
            "wrap_version": self.wrap_version, "envelope_version": 1}


@dataclass(frozen=True, slots=True, repr=False)
class ScanObservation(_Private):
    claim: ScanClaim
    observation_id: UUID
    outcome: str
    code: str
    policy: str = STRUCTURAL_POLICY

    def __post_init__(self):
        _require(type(self.claim) is ScanClaim)
        _uuid(self.observation_id)
        _require(type(self.policy) is str and self.policy == STRUCTURAL_POLICY)
        _require(type(self.outcome) is str and type(self.code) is str)
        _require((self.outcome == "structural_ok" and self.code == "structural_ok")
                 or (self.outcome == "rejected" and self.code in _REJECTED)
                 or (self.outcome == "unconfirmed" and self.code in _UNCONFIRMED))

    @classmethod
    def from_inspection(cls, claim, observation_id, *, outcome, code,
                        media_type, byte_length, sha256, policy=STRUCTURAL_POLICY):
        """Validate exact inspector binding; no arbitrary detail/AV input."""
        _require(type(claim) is ScanClaim)
        _mime(media_type)
        _integer(byte_length, 1, MAX_BYTES)
        _digest(sha256)
        descriptor = claim.descriptor
        _require((media_type, byte_length, sha256)
                 == (descriptor.media_type, descriptor.byte_length, descriptor.sha256))
        return cls(claim, observation_id, outcome, code, policy)

    def _structural_record(self):
        descriptor = self.claim.descriptor
        return {"policy": self.policy, "outcome": self.outcome, "code": self.code,
            "media_type": descriptor.media_type, "byte_length": descriptor.byte_length,
            "sha256": descriptor.sha256}

    def _antivirus_record(self):
        descriptor = self.claim.descriptor
        return {"outcome": AV_OUTCOME, "code": AV_CODE,
            "byte_length": descriptor.byte_length, "sha256": descriptor.sha256}

    @property
    def av_outcome(self) -> str:
        return AV_OUTCOME

    @property
    def av_code(self) -> str:
        return AV_CODE

    def canonical_bytes(self) -> bytes:
        # Exact pre-ACK request, distinct from server-timestamped source cells.
        claim, request = self.claim, self.claim.request
        return _canonical({"format_version": FORMAT_VERSION, "kind": "capture",
            "claim_request_id": str(request.request_id), "lease_id": str(request.lease_id),
            "secret_verifier": request.lease_verifier, "generation": claim.generation,
            "job_id": str(request.job_id), "observation_id": str(self.observation_id),
            "structural": self._structural_record(), "antivirus": self._antivirus_record()})

    def structural_canonical_bytes(self) -> bytes:
        # RPC body only; source cell also has receipt time, added by SQL.
        return _canonical(self._structural_record())

    def antivirus_canonical_bytes(self) -> bytes:
        return _canonical(self._antivirus_record())

    @property
    def request_digest(self) -> str:
        return hashlib.sha256(self.canonical_bytes()).hexdigest()

    def reference(self):
        request = self.claim.request
        return ObservationRef(request.tenant_id, request.account_id, request.job_id,
                              self.claim.generation, self.observation_id, self.request_digest)


@dataclass(frozen=True, slots=True, repr=False)
class ObservationRef(_Private):
    tenant_id: UUID
    account_id: UUID
    job_id: UUID
    generation: int
    observation_id: UUID
    request_digest: str

    def __post_init__(self):
        for value in (self.tenant_id, self.account_id, self.job_id, self.observation_id):
            _uuid(value)
        _integer(self.generation, 1, 3)
        _digest(self.request_digest)


@dataclass(frozen=True, slots=True, repr=False)
class CleanupFinish(_Private):
    claim: ScanClaim
    finish_id: UUID
    code: str

    def __post_init__(self):
        _require(type(self.claim) is ScanClaim)
        _uuid(self.finish_id)
        _require(type(self.code) is str and self.code in _FINISH_CODES)

    def canonical_bytes(self) -> bytes:
        """Cleanup-only settlement has no structural verdict or AV fields."""
        claim, request = self.claim, self.claim.request
        return _canonical({"format_version": FORMAT_VERSION, "kind": "finish",
            "claim_request_id": str(request.request_id), "lease_id": str(request.lease_id),
            "secret_verifier": request.lease_verifier, "generation": claim.generation,
            "job_id": str(request.job_id), "finish_id": str(self.finish_id), "completion_code": self.code})


@dataclass(frozen=True, slots=True, repr=False)
class CaptureReceipt(_Private):
    reference: ObservationRef
    received_at_us: int
    replay: bool = False

    def __post_init__(self):
        _require(type(self.reference) is ObservationRef)
        _integer(self.received_at_us)
        _require(type(self.replay) is bool)


@dataclass(frozen=True, slots=True, repr=False)
class ProjectionReceipt(_Private):
    reference: ObservationRef
    projection_id: UUID
    disposition: str
    projected_at_us: int
    retry_not_before_us: int | None = None
    replay: bool = False

    def __post_init__(self):
        _require(type(self.reference) is ObservationRef)
        _uuid(self.projection_id)
        _integer(self.projected_at_us)
        _require(type(self.replay) is bool)
        _require(type(self.disposition) is str and self.disposition in _DISPOSITIONS)
        if self.disposition == "retry_wait":
            _require(self.reference.generation < 3)
            _integer(self.retry_not_before_us)
            # A deferred projection may execute after the persisted retry time.
            # No requirement that retry_not_before > projected_at is correct.
        else:
            _require(self.retry_not_before_us is None)


@dataclass(frozen=True, slots=True, repr=False)
class PendingCapture(_Private):
    claim: ScanClaim
    observation: ScanObservation
    original_deadline: float

    def __post_init__(self):
        _require(type(self.claim) is ScanClaim and type(self.observation) is ScanObservation)
        _require(self.observation.claim is self.claim)
        _require(type(self.original_deadline) is float
                 and math.isfinite(self.original_deadline) and self.original_deadline > 0)
