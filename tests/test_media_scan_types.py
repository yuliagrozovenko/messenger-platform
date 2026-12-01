"""Pure immutable scanner shapes and canonical request invariants.

No SQL, keys from environment, native child, daemon or network is used by this
test design. A synthetic envelope here checks shape only, never AEAD or scanning.
"""
from __future__ import annotations

import ast
import copy
from dataclasses import FrozenInstanceError, asdict, astuple, fields, replace
import hashlib
import importlib.util
import json
from pathlib import Path
import pickle
import sys
from uuid import UUID, uuid4

import pytest


@pytest.fixture(scope="module")
def types_module():
    path = (Path(__file__).resolve().parents[1] / "apps/jobs/messenger_platform_jobs/media_scan_types.py")
    name = "_media_scan_types_test_" + uuid4().hex
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    try:
        spec.loader.exec_module(module)
        yield module
    finally:
        sys.modules.pop(name, None)


def request(module, **changes):
    values = dict(zip(("tenant_id", "account_id", "job_id", "worker_id", "request_id", "lease_id"),
                      (UUID(int=value) for value in range(1, 7)), strict=True))
    values.update(changes)
    return module.ScanClaimRequest(**values)


def descriptor(module, **changes):
    values = {"conversation_id": UUID(int=7), "upload_id": UUID(int=8), "blob_id": UUID(int=9),
        "upload_version": 2, "profile": 1, "byte_length": 5,
        "sha256": hashlib.sha256(b"hello").hexdigest(), "media_type": "text/plain"}
    values.update(changes)
    return module.ScanDescriptor(**values)


def claim(module, **changes):
    values = {"request": request(module), "descriptor": descriptor(module), "generation": 1,
        "claimed_at_us": 1_800_000_000_000_000, "deadline_us": 1_800_000_045_000_000,
        "server_now_us": 1_800_000_000_000_001, "quarantine_expires_us": 1_800_003_600_000_000}
    values.update(changes)
    return module.ScanClaim(**values)


def envelope(module, source=None, **changes):
    source = claim(module) if source is None else source
    values = {"claim": source, "key_id": "test_key-1", "ciphertext": b"x" * (source.descriptor.byte_length + 16),
        "payload_nonce": b"n" * 12, "wrapped_dek": b"w" * 48, "wrap_nonce": b"r" * 12,
        "aad_version": 1, "wrap_version": 1}
    values.update(changes)
    return module.ScanEnvelope(**values)


def observation(module, source=None, **changes):
    source = claim(module) if source is None else source
    values = {"claim": source, "observation_id": UUID(int=10),
        "outcome": "structural_ok", "code": "structural_ok"}
    values.update(changes)
    return module.ScanObservation(**values)


def invalid(module):
    return pytest.raises(module.ScanTypesError, match=r"^media_scan_types_invalid$")


def test_module_has_only_the_reviewed_standard_library_imports():
    source = (Path(__file__).resolve().parents[1] / "apps/jobs/messenger_platform_jobs/media_scan_types.py").read_text(encoding="utf-8")
    tree = ast.parse(source)
    names = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            names.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            names.add(node.module)
    assert names == {"__future__", "dataclasses", "hashlib", "json", "math", "re", "secrets", "uuid"}


@pytest.mark.parametrize("field", ["tenant_id", "account_id", "job_id", "worker_id", "request_id", "lease_id"])
@pytest.mark.parametrize("value", [None, "", str(UUID(int=1)), UUID(int=0), b"uuid", 1, True])
def test_request_uuid_is_exact_nonnil_without_coercion(types_module, field, value):
    with invalid(types_module):
        request(types_module, **{field: value})


def test_capability_is_fresh_internal_and_never_canonical_raw(types_module, monkeypatch):
    first_bytes, second_bytes = b"A" * 32, b"B" * 32
    values = iter((first_bytes, second_bytes))
    monkeypatch.setattr(types_module.secrets, "token_bytes", lambda size: next(values))
    first, second = request(types_module), request(types_module)
    assert first.lease_secret == first_bytes and second.lease_secret == second_bytes
    assert first != second
    assert first.lease_verifier == hashlib.sha256(first_bytes).hexdigest()
    body = json.loads(first.canonical_bytes())
    assert body["secret_verifier"] == first.lease_verifier
    assert "lease_secret" not in body and "_lease_secret" not in body
    assert first_bytes.hex().encode() not in first.canonical_bytes()
    assert first.canonical_bytes() != second.canonical_bytes()
    with pytest.raises(TypeError):
        types_module.ScanClaimRequest(UUID(int=1), UUID(int=2), UUID(int=3), UUID(int=4),
                                     UUID(int=5), UUID(int=6), _lease_secret=first_bytes)


@pytest.mark.parametrize("value", [None, bytearray(32), b"x" * 31, b"x" * 33])
def test_invalid_entropy_output_fails_fixed(types_module, monkeypatch, value):
    monkeypatch.setattr(types_module.secrets, "token_bytes", lambda size: value)
    with invalid(types_module):
        request(types_module)


@pytest.mark.parametrize("field,value", [
    ("conversation_id", UUID(int=0)), ("upload_id", str(UUID(int=8))), ("blob_id", None),
    ("upload_version", True), ("upload_version", 1), ("upload_version", 3), ("upload_version", 2.0),
    ("profile", True), ("profile", 0), ("profile", 2), ("profile", 1.0),
    ("byte_length", True), ("byte_length", 0), ("byte_length", -1),
    ("byte_length", 2 * 1024 * 1024 + 1), ("byte_length", 5.0),
    ("sha256", "A" * 64), ("sha256", "a" * 63), ("sha256", "g" * 64), ("sha256", None),
    ("media_type", "image/jpeg"), ("media_type", "text/plain\n"), ("media_type", b"text/plain"),
])
def test_descriptor_rejects_changed_unsupported_or_coerced_fields(types_module, field, value):
    with invalid(types_module):
        descriptor(types_module, **{field: value})


@pytest.mark.parametrize("length", [1, 2 * 1024 * 1024])
@pytest.mark.parametrize("mime", ["image/png", "text/plain"])
def test_descriptor_supports_exact_boundary_lengths_and_mimes(types_module, length, mime):
    assert descriptor(types_module, byte_length=length, media_type=mime).byte_length == length


@pytest.mark.parametrize("generation", [True, 0, 4, 1.0, None])
def test_generation_is_one_of_three_attempts(types_module, generation):
    with invalid(types_module):
        claim(types_module, generation=generation)


@pytest.mark.parametrize("field", ["claimed_at_us", "deadline_us", "server_now_us", "quarantine_expires_us"])
@pytest.mark.parametrize("value", [True, 0, -1, 1.5, 2**63, None])
def test_epoch_fields_are_positive_exact_bigint(types_module, field, value):
    with invalid(types_module):
        claim(types_module, **{field: value})


@pytest.mark.parametrize("changes", [
    {"deadline_us": 1_800_000_000_000_000},
    {"deadline_us": 1_800_000_045_000_001},
    {"quarantine_expires_us": 1_800_000_044_999_999},
    {"server_now_us": 1_799_999_999_999_999},
])
def test_claim_deadlines_have_original_45second_and_quarantine_fences(types_module, changes):
    with invalid(types_module):
        claim(types_module, **changes)


def test_historical_replay_clock_does_not_change_canonical_identity(types_module):
    current = claim(types_module)
    history = replace(current, server_now_us=current.quarantine_expires_us + 1)
    assert history.server_now_us > history.deadline_us
    assert current.canonical_bytes() == history.canonical_bytes()
    assert observation(types_module, current).request_digest == observation(types_module, history).request_digest
    body = json.loads(current.canonical_bytes())
    assert set(body) == {"format_version", "kind", "tenant_id", "account_id", "conversation_id",
                         "upload_id", "job_id", "blob_id", "generation", "data"}
    assert body["kind"] == "claim" and body["format_version"] == 1
    assert set(body["data"]) == {"worker_id", "request_id", "lease_id", "secret_verifier", "upload_version",
        "required_profile", "byte_length", "sha256", "media_type", "claimed_at_us", "deadline_us", "quarantine_expires_us"}
    assert "server_now_us" not in body["data"]


@pytest.mark.parametrize("field,value", [
    ("claim", object()), ("key_id", "KEY"), ("key_id", "../key"), ("key_id", "a" * 33),
    ("ciphertext", b"x" * 20), ("ciphertext", b"x" * 22), ("ciphertext", bytearray(21)),
    ("payload_nonce", b"x" * 11), ("payload_nonce", b"x" * 13), ("payload_nonce", memoryview(b"x" * 12)),
    ("wrapped_dek", b"x" * 47), ("wrapped_dek", b"x" * 49), ("wrap_nonce", b"x" * 11),
    ("aad_version", True), ("aad_version", 2), ("wrap_version", 0), ("wrap_version", True), ("wrap_version", 2**63),
])
def test_envelope_exact_lengths_key_id_and_versions(types_module, field, value):
    with invalid(types_module):
        envelope(types_module, **{field: value})


def test_envelope_explicit_crypto_kwargs_preserve_exact_identity(types_module):
    source = claim(types_module)
    wrapped = envelope(types_module, source)
    binding, crypto = wrapped.binding_kwargs(), wrapped.crypto_kwargs()
    assert binding == {"tenant_id": source.request.tenant_id, "account_id": source.request.account_id,
        "conversation_id": source.descriptor.conversation_id, "upload_id": source.descriptor.upload_id,
        "blob_id": source.descriptor.blob_id, "sha256": source.descriptor.sha256,
        "byte_length": 5, "media_type": "text/plain", "policy_version": 1}
    assert crypto["ciphertext"] is wrapped.ciphertext and crypto["payload_nonce"] is wrapped.payload_nonce
    assert set(crypto) == {"key_id", "ciphertext", "payload_nonce", "wrapped_dek", "wrap_nonce",
                           "aad_version", "wrap_version", "envelope_version"}
    binding["upload_id"] = UUID(int=999)
    assert wrapped.binding_kwargs()["upload_id"] == source.descriptor.upload_id


@pytest.mark.parametrize("outcome,code", [
    ("structural_ok", "structural_ok"), ("rejected", "png_crc"), ("rejected", "txt_invalid_utf8"),
    ("unconfirmed", "decoder_unavailable"), ("unconfirmed", "inspection_timeout"),
])
def test_closed_compatible_structural_results(types_module, outcome, code):
    result = observation(types_module, outcome=outcome, code=code)
    assert result.av_outcome == "not_run" and result.av_code == "av_gate_closed"
    assert json.loads(result.antivirus_canonical_bytes())["outcome"] == "not_run"


@pytest.mark.parametrize("outcome,code", [
    ("clean", "av_clean_observed"), ("infected", "av_infected"), ("ready", "structural_ok"),
    ("structural_ok", "inspection_timeout"), ("rejected", "structural_ok"),
    ("rejected", "inspection_internal"), ("unconfirmed", "png_crc"),
    ("unconfirmed", "inspection_cleanup_unconfirmed"), ("unconfirmed", "output_pending"),
    ("unconfirmed", "inspection_timeout_private_detail"), (True, "structural_ok"),
])
def test_no_clean_readiness_arbitrary_detail_or_invalid_pair(types_module, outcome, code):
    with invalid(types_module):
        observation(types_module, outcome=outcome, code=code)


@pytest.mark.parametrize("changes", [
    {"media_type": "image/png"}, {"byte_length": 6}, {"byte_length": True},
    {"sha256": "0" * 64}, {"policy": "m1-structural-v2"},
])
def test_factory_checks_original_inspector_binding(types_module, changes):
    source = claim(types_module)
    values = {"outcome": "structural_ok", "code": "structural_ok", "media_type": "text/plain",
        "byte_length": 5, "sha256": source.descriptor.sha256}
    values.update(changes)
    with invalid(types_module):
        types_module.ScanObservation.from_inspection(source, UUID(int=10), **values)


def test_factory_canonical_capture_exact_keys_digest_and_no_detail(types_module, monkeypatch):
    monkeypatch.setattr(types_module.secrets, "token_bytes", lambda size: b"S" * 32)
    source = claim(types_module)
    result = types_module.ScanObservation.from_inspection(source, UUID(int=10), outcome="structural_ok",
        code="structural_ok", media_type="text/plain", byte_length=5, sha256=source.descriptor.sha256)
    expected = {"format_version": 1, "kind": "capture", "claim_request_id": str(UUID(int=5)),
        "lease_id": str(UUID(int=6)), "secret_verifier": hashlib.sha256(b"S" * 32).hexdigest(),
        "generation": 1, "job_id": str(UUID(int=3)), "observation_id": str(UUID(int=10)),
        "structural": {"policy": "m1-structural-v1", "outcome": "structural_ok", "code": "structural_ok",
            "media_type": "text/plain", "byte_length": 5, "sha256": hashlib.sha256(b"hello").hexdigest()},
        "antivirus": {"outcome": "not_run", "code": "av_gate_closed", "byte_length": 5,
            "sha256": hashlib.sha256(b"hello").hexdigest()}}
    expected_raw = json.dumps(expected, sort_keys=True, ensure_ascii=True, separators=(",", ":")).encode("ascii")
    assert result.canonical_bytes() == expected_raw
    assert result.request_digest == hashlib.sha256(expected_raw).hexdigest()
    assert 0 < len(expected_raw) <= 2048
    assert json.loads(result.structural_canonical_bytes()) == expected["structural"]
    assert json.loads(result.antivirus_canonical_bytes()) == expected["antivirus"]
    assert b"detail" not in expected_raw and b"received_at" not in expected_raw
    with pytest.raises(TypeError):
        types_module.ScanObservation(source, UUID(int=10), "structural_ok", "structural_ok", detail={})


def test_cold_reference_has_metadata_only_and_no_claim_capability(types_module):
    original = observation(types_module)
    reference = original.reference()
    cold = types_module.ObservationRef(reference.tenant_id, reference.account_id, reference.job_id,
        reference.generation, reference.observation_id, reference.request_digest)
    assert cold == reference
    assert not hasattr(cold, "claim") and not hasattr(cold, "lease_secret")
    assert {field.name for field in fields(cold) if not field.name.startswith("_")} == {
        "tenant_id", "account_id", "job_id", "generation", "observation_id", "request_digest"}


@pytest.mark.parametrize("code", ["attempt_deadline", "attempt_cancelled", "object_superseded", "envelope_unavailable"])
def test_cleanup_finish_has_exact_distinct_request_without_verdict(types_module, code):
    finish = types_module.CleanupFinish(claim(types_module), UUID(int=11), code)
    body = json.loads(finish.canonical_bytes())
    assert set(body) == {"format_version", "kind", "claim_request_id", "lease_id", "secret_verifier",
                         "generation", "job_id", "finish_id", "completion_code"}
    assert body["kind"] == "finish" and body["completion_code"] == code
    assert not {"policy", "outcome", "structural", "antivirus", "received_at_us"} & set(body)
    with invalid(types_module):
        types_module.CleanupFinish(finish.claim, UUID(int=11), "structural_ok")


def test_late_projection_retry_time_is_original_not_renewed(types_module):
    reference = observation(types_module).reference()
    receipt = types_module.ProjectionReceipt(reference, UUID(int=12), "retry_wait", 200_000_000, 100_000_000)
    assert receipt.retry_not_before_us < receipt.projected_at_us
    with invalid(types_module):
        types_module.ProjectionReceipt(replace(reference, generation=3), UUID(int=12), "retry_wait", 200, 100)
    with invalid(types_module):
        types_module.ProjectionReceipt(reference, UUID(int=12), "ready", 200)
    with invalid(types_module):
        types_module.ProjectionReceipt(reference, UUID(int=12), "superseded", 200, 100)
    with invalid(types_module):
        types_module.CaptureReceipt(reference, 100, replay=1)


@pytest.mark.parametrize("deadline", [True, 0, 1, -1.0, float("nan"), float("inf"), None])
def test_pending_capture_cannot_mint_or_accept_bad_original_deadline(types_module, deadline):
    source = claim(types_module)
    with invalid(types_module):
        types_module.PendingCapture(source, observation(types_module, source), deadline)


def test_pending_capture_requires_the_exact_original_context(types_module):
    source = claim(types_module)
    result = observation(types_module, source)
    assert types_module.PendingCapture(source, result, 100.0).original_deadline == 100.0
    with invalid(types_module):
        types_module.PendingCapture(replace(source), result, 100.0)


def test_private_contexts_refuse_automatic_serialization_copy_and_mutation(types_module):
    source = claim(types_module)
    result = observation(types_module, source)
    reference = result.reference()
    contexts = (source.request, source.descriptor, source, envelope(types_module, source), result, reference,
        types_module.CleanupFinish(source, UUID(int=11), "attempt_cancelled"),
        types_module.CaptureReceipt(reference, 100),
        types_module.ProjectionReceipt(reference, UUID(int=12), "superseded", 100),
        types_module.PendingCapture(source, result, 100.0))
    for context in contexts:
        assert repr(context) == "<" + type(context).__name__ + " private>"
        for convert in (vars, json.dumps, copy.copy, copy.deepcopy, pickle.dumps, asdict, astuple):
            with pytest.raises(TypeError):
                convert(context)
        first = next(field.name for field in fields(context) if not field.name.startswith("_"))
        with pytest.raises(FrozenInstanceError):
            setattr(context, first, getattr(context, first))
