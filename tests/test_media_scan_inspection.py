"""Synthetic claims, real AEAD and injected inspection; no SQL/native/network."""
import asyncio
from dataclasses import replace
import hashlib
from uuid import uuid4

import pytest

from messenger_platform_api.media_blob_crypto import (
    BlobCryptoError, MediaBlobBinding, MediaKeyRing, seal_blob,
)
from messenger_platform_jobs.media_inspection import (
    InspectionContainmentError, InspectionResult, MediaInspector,
)
from messenger_platform_jobs.media_scan_inspection import inspect_claimed_blob
from messenger_platform_jobs.media_scan_types import ScanClaimRequest, ScanClaim, ScanDescriptor, ScanEnvelope


def synthetic_envelope(data=b"exact synthetic text", media_type="text/plain"):
    request = ScanClaimRequest(*(uuid4() for _ in range(6)))
    descriptor = ScanDescriptor(uuid4(), uuid4(), uuid4(), 2, 1, len(data),
                                hashlib.sha256(data).hexdigest(), media_type)
    claim = ScanClaim(request, descriptor, 1, 1_000_000_000, 1_045_000_000,
                      1_001_000_000, 2_000_000_000)
    ring = MediaKeyRing("scan-test", {"scan-test": bytes(range(32))})
    binding = MediaBlobBinding(request.tenant_id, request.account_id, descriptor.conversation_id,
        descriptor.upload_id, descriptor.blob_id, descriptor.sha256, descriptor.byte_length, descriptor.media_type)
    encrypted = seal_blob(binding, data, ring)
    return ScanEnvelope(claim, encrypted.key_id, encrypted.ciphertext, encrypted.payload_nonce,
                        encrypted.wrapped_dek, encrypted.wrap_nonce), ring


def observed(data, media_type, outcome="structural_ok", code="structural_ok", **kwargs):
    return InspectionResult(outcome, code, media_type, len(data), hashlib.sha256(data).hexdigest(), **kwargs)


async def run(envelope, ring, **kwargs):
    return await inspect_claimed_blob(envelope, ring, MediaInspector(), observation_id=uuid4(),
        deadline=asyncio.get_running_loop().time() + 5, **kwargs)


async def test_exact_decrypted_bytes_and_bounded_metadata_only(monkeypatch):
    data = b"unchanged\r\nUTF-8: \xd0\x90\t"
    envelope, ring = synthetic_envelope(data)
    calls = []

    async def inspect(self, received, media_type):
        calls.append((received, media_type))
        return observed(received, media_type, detail=(("private-native-detail", "must-not-persist"),))

    monkeypatch.setattr(MediaInspector, "inspect", inspect)
    observation = await run(envelope, ring)
    assert calls == [(data, "text/plain")]
    assert observation.claim is envelope.claim
    assert observation.av_outcome == "not_run" and observation.av_code == "av_gate_closed"
    assert len(observation.canonical_bytes()) <= 2048
    assert b"must-not-persist" not in observation.canonical_bytes()
    assert b"private-native-detail" not in observation.canonical_bytes()
    assert not hasattr(observation, "data") and not hasattr(observation, "ciphertext")


@pytest.mark.parametrize("field", ["ciphertext", "wrapped_dek", "payload_nonce", "wrap_nonce"])
async def test_aead_tamper_never_reaches_inspector(monkeypatch, field):
    envelope, ring = synthetic_envelope()
    value = getattr(envelope, field)
    envelope = replace(envelope, **{field: bytes([value[0] ^ 1]) + value[1:]})

    async def forbidden(*args):
        pytest.fail("unauthenticated bytes reached inspection")

    monkeypatch.setattr(MediaInspector, "inspect", forbidden)
    with pytest.raises(BlobCryptoError):
        await run(envelope, ring)


async def test_foreign_scope_fails_aead_before_inspection(monkeypatch):
    envelope, ring = synthetic_envelope()
    descriptor = replace(envelope.claim.descriptor, conversation_id=uuid4())
    envelope = replace(envelope, claim=replace(envelope.claim, descriptor=descriptor))

    async def forbidden(*args):
        pytest.fail("foreign scope reached inspection")

    monkeypatch.setattr(MediaInspector, "inspect", forbidden)
    with pytest.raises(BlobCryptoError):
        await run(envelope, ring)


@pytest.mark.parametrize("outcome,code", [("rejected", "txt_bidi_control"),
    ("rejected", "png_crc"), ("unconfirmed", "inspection_timeout"),
    ("unconfirmed", "inspection_platform_unverified")])
async def test_closed_av_preserves_only_structural_observation(monkeypatch, outcome, code):
    envelope, ring = synthetic_envelope()

    async def inspect(self, data, mime):
        return observed(data, mime, outcome, code)

    monkeypatch.setattr(MediaInspector, "inspect", inspect)
    result = await run(envelope, ring)
    assert (result.outcome, result.code, result.av_outcome) == (outcome, code, "not_run")


@pytest.mark.parametrize("field,value", [("sha256", "0" * 64), ("byte_length", 1),
    ("media_type", "image/png"), ("policy", "unreviewed-policy"),
    ("antivirus", "clean"), ("production_ready", True)])
async def test_mismatched_or_attesting_decoder_result_is_rejected(monkeypatch, field, value):
    envelope, ring = synthetic_envelope()

    async def inspect(self, data, mime):
        return replace(observed(data, mime), **{field: value})

    monkeypatch.setattr(MediaInspector, "inspect", inspect)
    with pytest.raises(ValueError):
        await run(envelope, ring)


@pytest.mark.parametrize("remaining_us", [-1, 0, 100_000])
async def test_expired_or_too_short_claim_never_decrypts_or_inspects(monkeypatch, remaining_us):
    envelope, ring = synthetic_envelope()
    claim = replace(envelope.claim, server_now_us=envelope.claim.deadline_us - remaining_us)
    envelope = replace(envelope, claim=claim)

    async def forbidden(*args):
        pytest.fail("expired claim reached inspection")

    monkeypatch.setattr(MediaInspector, "inspect", forbidden)
    with pytest.raises(TimeoutError):
        await run(envelope, ring)


@pytest.mark.parametrize("deadline", [True, float("nan"), float("inf"), -1, 10**1000])
async def test_invalid_deadline_has_fixed_error(deadline):
    envelope, ring = synthetic_envelope()
    with pytest.raises(ValueError, match="^media_scan_inspection_invalid$"):
        await inspect_claimed_blob(envelope, ring, MediaInspector(), observation_id=uuid4(), deadline=deadline)


async def test_cancellation_waits_for_inspector_settlement(monkeypatch):
    envelope, ring = synthetic_envelope()
    entered, settle, completed = asyncio.Event(), asyncio.Event(), asyncio.Event()

    async def inspect(self, data, mime):
        entered.set()
        try:
            await asyncio.Event().wait()
        finally:
            await settle.wait()
            completed.set()

    monkeypatch.setattr(MediaInspector, "inspect", inspect)
    task = asyncio.create_task(run(envelope, ring))
    await entered.wait()
    task.cancel()
    await asyncio.sleep(0)
    assert not task.done() and not completed.is_set()
    settle.set()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert completed.is_set()


async def test_late_result_cannot_turn_timeout_into_observation(monkeypatch):
    envelope, ring = synthetic_envelope()

    async def inspect(self, data, mime):
        try:
            await asyncio.sleep(1)
        except asyncio.CancelledError:
            return observed(data, mime)

    monkeypatch.setattr(MediaInspector, "inspect", inspect)
    with pytest.raises(TimeoutError):
        await inspect_claimed_blob(envelope, ring, MediaInspector(), observation_id=uuid4(),
                                  deadline=asyncio.get_running_loop().time() + 0.03)


async def test_containment_failure_remains_fatal_without_observation(monkeypatch):
    envelope, ring = synthetic_envelope()

    async def inspect(*args):
        raise InspectionContainmentError("inspection_cleanup_unconfirmed")

    monkeypatch.setattr(MediaInspector, "inspect", inspect)
    with pytest.raises(InspectionContainmentError, match="inspection_cleanup_unconfirmed"):
        await run(envelope, ring)
