"""Exact AEAD-to-structural-observation bridge, with AV deliberately closed.

The caller must have committed the claim and released its SQL scope before
calling. Types and this local deadline grant no database or physical authority.
This module performs no SQL, environment reads, file storage or AV connection.
"""
from __future__ import annotations

import asyncio
import math
from uuid import UUID

from messenger_platform_api.media_blob_crypto import (
    EncryptedMediaBlob, MediaBlobBinding, MediaKeyRing, open_blob,
)

from .media_inspection import InspectionResult, MediaInspector
from .media_scan_types import ScanEnvelope, ScanObservation


async def inspect_claimed_blob(envelope: ScanEnvelope, keyring: MediaKeyRing,
                               inspector: MediaInspector, *, observation_id: UUID,
                               deadline: float) -> ScanObservation:
    """Return metadata only after exact bytes and owned inspection have settled.

    ``deadline`` is the caller's original absolute monotonic turn deadline,
    shortened for claim/SQL waits. It is never renewed here. MediaInspector owns
    cancellation and actual child settlement, including its containment failure;
    no executor or detached inspection task is introduced around it.
    """
    loop = asyncio.get_running_loop()
    if (type(envelope) is not ScanEnvelope or type(keyring) is not MediaKeyRing
            or type(inspector) is not MediaInspector or type(observation_id) is not UUID
            or observation_id.int == 0 or type(deadline) not in (int, float)
            or not 0 < deadline <= loop.time() + 30 or not math.isfinite(deadline)):
        raise ValueError("media_scan_inspection_invalid")
    claim = envelope.claim
    if (deadline <= loop.time() or claim.server_now_us >= claim.deadline_us
            or claim.server_now_us >= claim.quarantine_expires_us):
        raise TimeoutError("media_scan_inspection_expired")
    # This can only shorten the original turn budget. The store/caller must
    # additionally subtract time spent obtaining the server observation.
    deadline = min(deadline, loop.time() + (claim.deadline_us - claim.server_now_us) / 1_000_000 - 0.25)
    if deadline <= loop.time():
        raise TimeoutError("media_scan_inspection_expired")
    descriptor = claim.descriptor
    binding = MediaBlobBinding(**envelope.binding_kwargs())
    encrypted = EncryptedMediaBlob(**envelope.crypto_kwargs())
    data = b""
    result = None
    try:
        # Decryption/authentication precedes every native decoder call. The
        # existing crypto checks the exact declared length/hash and scope AAD.
        data = open_blob(binding, encrypted, keyring)
        del envelope, encrypted
        if loop.time() >= deadline:
            raise TimeoutError("media_scan_inspection_expired")
        async with asyncio.timeout_at(deadline):
            result = await inspector.inspect(data, descriptor.media_type)
        if loop.time() >= deadline:
            raise TimeoutError("media_scan_inspection_expired")
        if (type(result) is not InspectionResult or result.antivirus != "not_run"
                or result.production_ready is not False):
            raise ValueError("media_scan_inspection_result_invalid")
        return ScanObservation.from_inspection(claim, observation_id,
            outcome=result.outcome, code=result.code, policy=result.policy,
            media_type=result.media_type, byte_length=result.byte_length, sha256=result.sha256)
    finally:
        # Python does not promise zeroization. Retain no payload or decoder
        # detail in the returned observation or a pending metadata context.
        data = b""
        result = None
