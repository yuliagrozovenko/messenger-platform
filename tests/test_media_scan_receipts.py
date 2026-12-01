"""Strict scanner receipt transport boundary cases; root qualifies them.

Handcrafted transports follow the public SQL receipt contract. No SQL builder,
database, environment, fixture artifact, payload file, native process or daemon
is imported/read. Synthetic ciphertext below tests shape only, never AEAD.
"""
from __future__ import annotations

import copy
from dataclasses import FrozenInstanceError, asdict, astuple
import hashlib
import importlib
import importlib.util
import json
from pathlib import Path
import pickle
import sys
from uuid import UUID, uuid4

import pytest


ROOT = Path(__file__).resolve().parents[1]
CODEC_SOURCE_SHA = "b5b4e2271b45b72a6dade3deee52f12c2b77f48cf9c04cced1e9dd5bb26a3ad3"
TYPES_SOURCE_SHA = "826f554b096c69224d33e5039f55beefb6a8ec49ee8620600457659b57b8cb49"
NOW = 1_800_000_000_000_000
DIGEST = hashlib.sha256(b"hello").hexdigest()
FIXED_ERROR = "media_scan_receipt_invalid"


def uid(value):
    # Alphabetic digits ensure upper-case UUID negatives actually differ.
    return UUID("aaaaaaaa-aaaa-4aaa-8aaa-" + format(value, "012x"))


def text(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), allow_nan=False)


@pytest.fixture(scope="module")
def modules():
    path = ROOT / "apps/jobs/messenger_platform_jobs/media_scan_receipts.py"
    assert hashlib.sha256(path.read_bytes()).hexdigest() == CODEC_SOURCE_SHA
    types_path = ROOT / "apps/jobs/messenger_platform_jobs/media_scan_types.py"
    assert hashlib.sha256(types_path.read_bytes().replace(b"\r\n", b"\n")).hexdigest() == TYPES_SOURCE_SHA
    shapes = importlib.import_module("messenger_platform_jobs.media_scan_types")
    name = "messenger_platform_jobs._independent_scan_receipt_boundary_" + uuid4().hex
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    try:
        spec.loader.exec_module(module)
        yield module, shapes
    finally:
        sys.modules.pop(name, None)


@pytest.fixture
def context(modules):
    module, shapes = modules
    request = shapes.ScanClaimRequest(uid(1), uid(2), uid(3), uid(4), uid(5), uid(6))
    descriptor = shapes.ScanDescriptor(uid(7), uid(8), uid(9), 2, 1, 5, DIGEST, "text/plain")
    claim = shapes.ScanClaim(request, descriptor, 1, NOW, NOW + 45_000_000,
        NOW + 1, NOW + 3_600_000_000)
    observed = shapes.ScanObservation(claim, uid(10), "structural_ok", "structural_ok")
    finish = shapes.CleanupFinish(claim, uid(11), "attempt_cancelled")
    codec = module.ScanReceiptCodec(uid(1), uid(2), uid(4))
    return module, shapes, codec, request, claim, observed, finish


def claim_body(**changes):
    body = {"tenant_id": str(uid(1)), "account_id": str(uid(2)), "conversation_id": str(uid(7)),
        "upload_id": str(uid(8)), "job_id": str(uid(3)), "blob_id": str(uid(9)), "generation": 1,
        "worker_id": str(uid(4)), "request_id": str(uid(5)), "lease_id": str(uid(6)),
        "upload_version": 2, "required_profile": 1, "byte_length": 5, "sha256": DIGEST,
        "media_type": "text/plain", "claimed_at_us": NOW, "deadline_us": NOW + 45_000_000,
        "quarantine_expires_us": NOW + 3_600_000_000, "server_now_us": NOW + 1, "admissible": True}
    body.update(changes)
    return body


def reference_body(reference):
    return {"tenant_id": str(reference.tenant_id), "account_id": str(reference.account_id),
        "job_id": str(reference.job_id), "generation": reference.generation,
        "observation_id": str(reference.observation_id), "request_digest": reference.request_digest}


def capture_body(reference, **changes):
    body = {"reference": reference_body(reference), "received_at_us": NOW + 2_000_000, "replay": False}
    body.update(changes)
    return body


def project_body(reference, **changes):
    body = {"reference": reference_body(reference), "projection_id": str(uid(12)), "disposition": "retry_wait",
        "projected_at_us": NOW + 90_000_000, "retry_not_before_us": NOW + 32_000_000, "replay": True}
    body.update(changes)
    return body


def envelope_row(**changes):
    row = {"tenant_id": uid(1), "account_id": uid(2), "conversation_id": uid(7), "upload_id": uid(8),
        "job_id": uid(3), "blob_id": uid(9), "upload_version": 2, "required_profile": 1,
        "byte_length": 5, "sha256": DIGEST, "media_type": "text/plain", "ciphertext": b"c" * 21,
        "payload_nonce": b"n" * 12, "wrapped_dek": b"d" * 48, "wrap_nonce": b"w" * 12,
        "key_id": "unit_key-1", "aad_version": 1, "wrap_version": 1,
        "deadline_us": NOW + 45_000_000, "server_now_us": NOW + 2}
    row.update(changes)
    return row


def rejected(module, action):
    with pytest.raises(module.ScanReceiptError) as caught:
        action()
    error = caught.value
    assert error.args == (FIXED_ERROR,)
    assert str(error) == error.code == FIXED_ERROR
    return error


def scalar_call(context, name, raw):
    _, _, codec, request, _, observed, finish = context
    reference = observed.reference()
    if name == "discover":
        return codec.decode_discover(raw, purpose="claim")
    if name == "claim":
        return codec.decode_claim(raw, request)
    if name == "capture":
        return codec.decode_capture(raw, reference)
    if name == "find":
        return codec.decode_find(raw, reference)
    if name == "project":
        return codec.decode_project(raw, reference)
    if name == "finish":
        return codec.decode_finish(raw, finish)
    raise AssertionError("test_case_name_invalid")


def test_claim_publication_retains_the_original_request_and_private_secret(context):
    module, shapes, codec, request, claim, _, _ = context
    assert module.INTEGRATION_APPROVED is False
    decoded = codec.decode_claim(text(claim_body()), request)
    assert type(decoded) is shapes.ScanClaim and decoded.request is request
    assert decoded.request.lease_secret is request.lease_secret
    assert decoded.canonical_bytes() == claim.canonical_bytes()
    assert decoded.server_now_us == NOW + 1


def test_historical_inadmissible_claim_is_not_absence_or_a_fresh_request(context):
    _, shapes, codec, request, claim, _, _ = context
    historical_now = NOW + 4_000_000_000
    decoded = codec.decode_claim(text(claim_body(admissible=False, server_now_us=historical_now)), request)
    assert type(decoded) is shapes.ScanClaim and decoded.request is request
    assert decoded.server_now_us > decoded.quarantine_expires_us > decoded.deadline_us
    assert decoded.canonical_bytes() == claim.canonical_bytes()


@pytest.mark.parametrize("name", ["discover", "claim", "find"])
def test_only_declared_scalar_absence_accepts_actual_sql_none(context, name):
    assert scalar_call(context, name, None) is None


@pytest.mark.parametrize("name", ["capture", "project", "finish"])
def test_required_receipts_reject_sql_none(context, name):
    rejected(context[0], lambda: scalar_call(context, name, None))


@pytest.mark.parametrize("name", ["discover", "claim", "capture", "find", "project", "finish"])
@pytest.mark.parametrize("raw", ["null", "true", "false", "0", "1", '"receipt"', "[]", "{}", "", " ",
    "NaN", "Infinity", "-Infinity", '{"x":NaN}', '{"x":Infinity}', '{"x":-Infinity}',
    '{"x":1,"x":1}', '{"unfinished":', '{}{}', '[] trailing'])
def test_scalar_wrong_shapes_constants_duplicates_and_trailing_data_are_fixed(context, name, raw):
    rejected(context[0], lambda: scalar_call(context, name, raw))


@pytest.mark.parametrize("raw", [b"{}", bytearray(b"{}"), memoryview(b"{}"), {}, [], 1, True])
def test_json_transport_does_not_accept_driver_json_mapping_or_byte_coercion(context, raw):
    rejected(context[0], lambda: scalar_call(context, "claim", raw))


def test_exact_utf8_transport_cap_accepts_a_valid_8192_byte_record_and_refuses_8193(context):
    _, _, codec, request, _, _, _ = context
    raw = text(claim_body())
    at_limit = " " * (8192 - len(raw.encode("utf-8"))) + raw
    assert len(at_limit.encode("utf-8")) == 8192
    assert codec.decode_claim(at_limit, request).request is request
    rejected(context[0], lambda: codec.decode_claim(" " + at_limit, request))
    rejected(context[0], lambda: codec.decode_claim("\ud800", request))


@pytest.mark.parametrize("name", ["claim", "capture", "find", "project", "finish"])
def test_duplicate_equal_known_keys_cannot_be_hidden_by_last_key_wins(context, name):
    _, _, _, _, _, observed, finish = context
    reference = observed.reference()
    bodies = {"claim": claim_body(), "capture": capture_body(reference),
        "find": capture_body(reference, projection=None), "project": project_body(reference),
        "finish": {"finished": True, "finish_id": str(finish.finish_id), "received_at_us": NOW + 2, "replay": False}}
    key, value = next(iter(bodies[name].items()))
    raw = text(bodies[name])[:-1] + "," + text(key) + ":" + text(value) + "}"
    rejected(context[0], lambda: scalar_call(context, name, raw))


@pytest.mark.parametrize("field", ["tenant_id", "account_id", "job_id", "worker_id", "request_id", "lease_id"])
def test_claim_receipt_binds_every_request_identity(context, field):
    rejected(context[0], lambda: context[2].decode_claim(text(claim_body(**{field: str(uid(99))})), context[3]))


@pytest.mark.parametrize("field", ["tenant_id", "account_id", "conversation_id", "upload_id", "job_id", "blob_id",
    "worker_id", "request_id", "lease_id"])
@pytest.mark.parametrize("variant", ["upper", "hex", "braces", "urn", "nil", "space", "null", "integer"])
def test_claim_json_uuids_require_exact_nonnil_lower_hyphenated_strings(context, field, variant):
    original = claim_body()[field]
    values = {"upper": original.upper(), "hex": original.replace("-", ""), "braces": "{" + original + "}",
        "urn": "urn:uuid:" + original, "nil": str(UUID(int=0)), "space": " " + original, "null": None, "integer": 1}
    rejected(context[0], lambda: context[2].decode_claim(text(claim_body(**{field: values[variant]})), context[3]))


@pytest.mark.parametrize("field,value", [
    ("generation", True), ("generation", 0), ("generation", 4), ("generation", 1.0),
    ("upload_version", True), ("upload_version", 1), ("upload_version", 3),
    ("required_profile", True), ("required_profile", 0), ("required_profile", 2),
    ("byte_length", True), ("byte_length", 0), ("byte_length", 2 * 1024 * 1024 + 1),
    ("sha256", "A" * 64), ("sha256", "b" * 63), ("sha256", None),
    ("media_type", "image/jpeg"), ("media_type", "text/plain\n"),
    ("claimed_at_us", True), ("claimed_at_us", 0), ("claimed_at_us", NOW + 46_000_000),
    ("deadline_us", NOW), ("deadline_us", NOW + 45_000_001),
    ("server_now_us", NOW - 1), ("server_now_us", 2**63),
    ("quarantine_expires_us", NOW + 44_999_999), ("admissible", 0), ("admissible", 1), ("admissible", None),
])
def test_claim_typed_descriptor_time_generation_and_boolean_boundaries(context, field, value):
    rejected(context[0], lambda: context[2].decode_claim(text(claim_body(**{field: value})), context[3]))


def test_claim_missing_and_unknown_keys_are_not_ignored(context):
    module, _, codec, request, _, _, _ = context
    for key in claim_body():
        broken = claim_body()
        del broken[key]
        rejected(module, lambda: codec.decode_claim(text(broken), request))
    rejected(module, lambda: codec.decode_claim(text(claim_body(secret_verifier="private-value-must-not-appear")), request))


def test_codec_scope_constructor_is_private_and_all_ids_are_exact(context):
    module = context[0]
    class OtherUUID(UUID):
        pass
    for position in range(3):
        for bad in (None, True, str(uid(1)), UUID(int=0), OtherUUID(str(uid(1)))):
            values = [uid(1), uid(2), uid(4)]
            values[position] = bad
            rejected(module, lambda: module.ScanReceiptCodec(*values))


@pytest.mark.parametrize("values", [(uid(99), uid(98), uid(97)), (uid(1), uid(2), uid(4)),
    (uid(99), uid(98), None), (None, uid(98), uid(97))])
def test_constructor_reentry_never_rebinds_an_existing_codec(context, values):
    module, _, codec, request, _, _, _ = context
    rejected(module, lambda: codec.__init__(*values))
    assert codec.decode_claim(text(claim_body()), request).request is request


def test_failed_first_initialization_does_not_publish_partial_scope(context):
    module, _, _, request, _, _, _ = context
    uninitialized = object.__new__(module.ScanReceiptCodec)
    rejected(module, lambda: uninitialized.__init__(uid(1), uid(2), None))
    assert all(not hasattr(uninitialized, name) for name in ("_tenant", "_account", "_worker"))
    uninitialized.__init__(uid(1), uid(2), uid(4))
    assert uninitialized.decode_claim(text(claim_body()), request).request is request


def test_codec_and_returned_capabilities_refuse_automatic_exposure(context):
    _, _, codec, request, _, _, _ = context
    value = codec.decode_claim(text(claim_body()), request)
    assert repr(codec) == "<ScanReceiptCodec private>"
    assert repr(value) == "<ScanClaim private>" and repr(value.request) == "<ScanClaimRequest private>"
    for target in (codec, value):
        with pytest.raises(TypeError):
            vars(target)
    for operation in (copy.copy, copy.deepcopy, pickle.dumps, lambda target: target.__getstate__()):
        with pytest.raises(TypeError, match=r"^media_scan_receipt_private$"):
            operation(codec)
    for operation in (copy.copy, copy.deepcopy, pickle.dumps, asdict, astuple):
        with pytest.raises(TypeError, match=r"^media_scan_types_private$"):
            operation(value)
    with pytest.raises((FrozenInstanceError, AttributeError, TypeError)):
        value.generation = 3


def test_unknown_objects_are_not_stringified_even_on_error_paths(context, capsys, caplog):
    calls = []
    class Poison:
        def __str__(self):
            calls.append("str")
            raise AssertionError("private-transport-sentinel")
        def __repr__(self):
            calls.append("repr")
            raise AssertionError("private-transport-sentinel")
    module, _, codec, request, claim, _, _ = context
    rejected(module, lambda: codec.decode_claim(Poison(), request))
    rejected(module, lambda: codec.decode_envelope([envelope_row(job_id=Poison())], claim))
    assert calls == []
    captured = capsys.readouterr()
    assert captured.out == captured.err == ""
    assert not caplog.records


def test_envelope_normalizes_exact_supported_driver_uuids_and_retains_canonical_claim(context):
    _, shapes, codec, request, claim, _, _ = context
    from asyncpg.pgproto.pgproto import UUID as DriverUUID
    row = envelope_row(wrap_version=2)
    for key in ("tenant_id", "account_id", "conversation_id", "upload_id", "job_id", "blob_id"):
        row[key] = DriverUUID(str(row[key]))
    decoded = codec.decode_envelope([row], claim)
    assert type(decoded) is shapes.ScanEnvelope and type(decoded.claim) is shapes.ScanClaim
    assert decoded.claim is not claim and decoded.claim.request is request
    assert decoded.claim.descriptor is claim.descriptor
    assert decoded.claim.canonical_bytes() == claim.canonical_bytes()
    assert decoded.claim.server_now_us == NOW + 2 and decoded.wrap_version == 2
    assert all(type(item) is UUID for item in (decoded.claim.request.tenant_id,
        decoded.claim.descriptor.conversation_id, decoded.claim.descriptor.upload_id, decoded.claim.descriptor.blob_id))
    assert decoded.ciphertext == b"c" * 21 and decoded.payload_nonce == b"n" * 12


@pytest.mark.parametrize("rows", [None, [], [envelope_row(), envelope_row()], {}, iter(()), (None,), [[]]])
def test_envelope_has_exactly_one_explicit_dictionary_transport_row(context, rows):
    rejected(context[0], lambda: context[2].decode_envelope(rows, context[4]))


@pytest.mark.parametrize("field", ["tenant_id", "account_id", "conversation_id", "upload_id", "job_id", "blob_id"])
@pytest.mark.parametrize("variant", ["foreign", "string", "nil", "subclass"])
def test_envelope_row_uuid_whitelist_and_full_scope_binding(context, field, variant):
    class OtherUUID(UUID):
        pass
    original = envelope_row()[field]
    values = {"foreign": uid(99), "string": str(original), "nil": UUID(int=0), "subclass": OtherUUID(str(original))}
    rejected(context[0], lambda: context[2].decode_envelope([envelope_row(**{field: values[variant]})], context[4]))


@pytest.mark.parametrize("field,value", [
    ("upload_version", True), ("upload_version", 3), ("required_profile", 2), ("byte_length", 6),
    ("sha256", "b" * 64), ("media_type", "image/png"), ("deadline_us", NOW + 44_999_999),
    ("server_now_us", NOW - 1), ("server_now_us", True),
    ("ciphertext", b"c" * 20), ("ciphertext", b"c" * 22), ("ciphertext", bytearray(b"c" * 21)),
    ("payload_nonce", b"n" * 11), ("payload_nonce", b"n" * 13), ("payload_nonce", memoryview(b"n" * 12)),
    ("wrapped_dek", b"d" * 47), ("wrapped_dek", b"d" * 49), ("wrap_nonce", b"w" * 11),
    ("key_id", "_bad"), ("key_id", "X"), ("key_id", "x" * 33),
    ("aad_version", 2), ("aad_version", True), ("wrap_version", 0), ("wrap_version", True),
])
def test_envelope_metadata_crypto_length_and_version_are_validated(context, field, value):
    rejected(context[0], lambda: context[2].decode_envelope([envelope_row(**{field: value})], context[4]))


def test_envelope_complete_keys_and_row_container_are_strict(context):
    module, _, codec, _, claim, _, _ = context
    for key in envelope_row():
        row = envelope_row()
        del row[key]
        rejected(module, lambda: codec.decode_envelope([row], claim))
    rejected(module, lambda: codec.decode_envelope([envelope_row(extra="private-row")], claim))
    class DictSubclass(dict):
        pass
    rejected(module, lambda: codec.decode_envelope([DictSubclass(envelope_row())], claim))
    assert codec.decode_envelope((envelope_row(),), claim).claim.request is claim.request


def test_capture_find_and_projection_return_only_existing_private_dtos(context):
    _, shapes, codec, _, _, observed, _ = context
    reference = observed.reference()
    captured = codec.decode_capture(text(capture_body(reference)), reference)
    assert type(captured) is shapes.CaptureReceipt and captured.reference == reference
    assert captured.received_at_us == NOW + 2_000_000 and captured.replay is False
    for nested in (None, project_body(reference)):
        found = codec.decode_find(text(capture_body(reference, replay=True, projection=nested)), reference)
        assert type(found) is shapes.CaptureReceipt and found.reference == reference and found.replay is True
        assert not hasattr(found, "projection")
    projected = codec.decode_project(text(project_body(reference)), reference)
    assert type(projected) is shapes.ProjectionReceipt and projected.reference == reference
    assert projected.projection_id == uid(12) and projected.disposition == "retry_wait"
    assert projected.retry_not_before_us < projected.projected_at_us


@pytest.mark.parametrize("method", ["capture", "find", "project"])
def test_complete_receipt_field_sets_refuse_each_missing_or_unknown_key(context, method):
    reference = context[5].reference()
    original = project_body(reference) if method == "project" else capture_body(reference)
    if method == "find":
        original["projection"] = None
    for key in original:
        broken = copy.deepcopy(original)
        del broken[key]
        rejected(context[0], lambda: scalar_call(context, method, text(broken)))
    rejected(context[0], lambda: scalar_call(context, method, text(original | {"detail": "private-value"})))


@pytest.mark.parametrize("method", ["capture", "find", "project"])
@pytest.mark.parametrize("field,value", [("tenant_id", str(uid(99))), ("account_id", str(uid(99))),
    ("job_id", str(uid(99))), ("generation", 2), ("observation_id", str(uid(99))), ("request_digest", "b" * 64)])
def test_receipts_bind_the_entire_original_observation_reference(context, method, field, value):
    _, _, _, _, _, observed, _ = context
    reference = observed.reference()
    body = project_body(reference) if method == "project" else capture_body(reference)
    if method == "find":
        body["projection"] = None
    body["reference"][field] = value
    rejected(context[0], lambda: scalar_call(context, method, text(body)))


@pytest.mark.parametrize("field,value", [("received_at_us", 0), ("received_at_us", True),
    ("received_at_us", 2**63), ("replay", 0), ("replay", 1), ("replay", None)])
def test_capture_receipt_positive_exact_integer_and_bool(context, field, value):
    reference = context[5].reference()
    rejected(context[0], lambda: context[2].decode_capture(text(capture_body(reference, **{field: value})), reference))


@pytest.mark.parametrize("nested", [{}, [], True, 0, "projection", {"disposition": "retry_wait"}])
def test_find_never_discards_malformed_nested_projection(context, nested):
    reference = context[5].reference()
    rejected(context[0], lambda: context[2].decode_find(text(capture_body(reference, projection=nested)), reference))


@pytest.mark.parametrize("defect", ["foreign_reference", "bad_projection_id", "bool_time", "invalid_retry",
    "new_ready_disposition", "extra", "missing", "duplicate_nested"])
def test_find_validates_complete_nested_projection_and_duplicates(context, defect):
    reference = context[5].reference()
    nested = project_body(reference)
    if defect == "foreign_reference":
        nested["reference"]["job_id"] = str(uid(99))
    elif defect == "bad_projection_id":
        nested["projection_id"] = str(UUID(int=0))
    elif defect == "bool_time":
        nested["projected_at_us"] = True
    elif defect == "invalid_retry":
        nested["retry_not_before_us"] = None
    elif defect == "new_ready_disposition":
        nested["disposition"] = "ready"
    elif defect == "extra":
        nested["detail"] = "private-projection-detail"
    elif defect == "missing":
        del nested["replay"]
    raw = text(capture_body(reference, projection=nested))
    if defect == "duplicate_nested":
        changed = raw.replace('"projection_id":' + text(str(uid(12))),
            '"projection_id":' + text(str(uid(12))) + ',"projection_id":' + text(str(uid(12))), 1)
        assert changed != raw
        raw = changed
    rejected(context[0], lambda: context[2].decode_find(raw, reference))


@pytest.mark.parametrize("disposition", ["rejected_structure", "failed_unconfirmed", "superseded"])
def test_projection_terminal_variants_require_json_null_retry(context, disposition):
    reference = context[5].reference()
    decoded = context[2].decode_project(text(project_body(reference, disposition=disposition,
        retry_not_before_us=None)), reference)
    assert decoded.disposition == disposition and decoded.retry_not_before_us is None
    rejected(context[0], lambda: context[2].decode_project(text(project_body(reference,
        disposition=disposition)), reference))


@pytest.mark.parametrize("field,value", [("projection_id", str(UUID(int=0))), ("projection_id", str(uid(12)).upper()),
    ("disposition", "ready"), ("disposition", "clean"), ("projected_at_us", 0), ("projected_at_us", True),
    ("retry_not_before_us", None), ("retry_not_before_us", True), ("retry_not_before_us", 0), ("replay", 1)])
def test_projection_outcomes_typed_time_and_retry_boundaries(context, field, value):
    reference = context[5].reference()
    rejected(context[0], lambda: context[2].decode_project(text(project_body(reference, **{field: value})), reference))


def test_generation_three_cannot_receive_retry_wait(context):
    module, shapes, codec, _, _, observed, _ = context
    old = observed.reference()
    reference = shapes.ObservationRef(old.tenant_id, old.account_id, old.job_id, 3, old.observation_id, old.request_digest)
    rejected(module, lambda: codec.decode_project(text(project_body(reference)), reference))


def test_finish_has_two_closed_branches_and_binds_the_original_finish_id(context):
    _, _, codec, _, _, _, finish = context
    assert codec.decode_finish('{"already_settled":true}', finish) == "already_settled"
    for replay in (False, True):
        assert codec.decode_finish(text({"finished": True, "finish_id": str(finish.finish_id),
            "received_at_us": NOW + 1, "replay": replay}), finish) == "settled"


@pytest.mark.parametrize("body", [
    {"already_settled": False}, {"already_settled": 1}, {"already_settled": True, "extra": None},
    {"already_settled": True, "finished": True}, {"finished": False, "finish_id": str(uid(11)), "received_at_us": NOW, "replay": False},
    {"finished": True, "finish_id": str(uid(99)), "received_at_us": NOW, "replay": False},
    {"finished": True, "finish_id": str(uid(11)).upper(), "received_at_us": NOW, "replay": False},
    {"finished": True, "finish_id": str(uid(11)), "received_at_us": True, "replay": False},
    {"finished": True, "finish_id": str(uid(11)), "received_at_us": NOW, "replay": 0},
    {"finished": True, "finish_id": str(uid(11)), "received_at_us": NOW},
])
def test_finish_rejects_mixed_wrong_or_coerced_receipts(context, body):
    rejected(context[0], lambda: context[2].decode_finish(text(body), context[6]))


@pytest.mark.parametrize("created_at", ["2026-10-24T03:04:05Z", "2026-10-24T10:04:05.123456+07:00"])
def test_discover_returns_only_bound_job_or_reference_after_validating_time(context, created_at):
    _, shapes, codec, _, _, observed, _ = context
    assert codec.decode_discover(text({"job_id": str(uid(3)), "created_at": created_at}), purpose="claim") == uid(3)
    reference = observed.reference()
    decoded = codec.decode_discover(text({"created_at": created_at, "reference": reference_body(reference)}), purpose="project")
    assert type(decoded) is shapes.ObservationRef and decoded == reference


@pytest.mark.parametrize("created_at", [None, 1, True, "infinity", "-infinity", "2026-10-24T03:04:05",
    "2026-10-24", "bad-time", "2026-13-24T03:04:05Z", "x" * 97,
    "2026-10-24T03:04:05+00:60", "2026-10-24T03:04:05+01:99",
    "2026-10-24T03:04:05-00:60", "2026-10-24T03:04:05+24:00"])
def test_discover_never_ignores_invalid_created_at(context, created_at):
    rejected(context[0], lambda: context[2].decode_discover(text({"job_id": str(uid(3)),
        "created_at": created_at}), purpose="claim"))


@pytest.mark.parametrize("purpose", [None, True, "", "ready", "CLAIM", b"claim"])
def test_discover_purpose_is_a_closed_selector_even_for_absence(context, purpose):
    rejected(context[0], lambda: context[2].decode_discover(None, purpose=purpose))


def test_discover_project_ref_scope_and_exact_branch_keys(context):
    module, _, codec, _, _, observed, _ = context
    body = {"created_at": "2026-10-24T10:04:05+07:00", "reference": reference_body(observed.reference())}
    for field in ("tenant_id", "account_id"):
        broken = copy.deepcopy(body)
        broken["reference"][field] = str(uid(99))
        rejected(module, lambda: codec.decode_discover(text(broken), purpose="project"))
    rejected(module, lambda: codec.decode_discover(text(body), purpose="claim"))
    rejected(module, lambda: codec.decode_discover(text(body | {"job_id": str(uid(3))}), purpose="project"))


def test_expected_request_claim_reference_and_finish_must_match_bound_codec_scope(context):
    module, shapes, codec, request, claim, observed, finish = context
    foreign_request = shapes.ScanClaimRequest(uid(99), request.account_id, request.job_id,
        request.worker_id, request.request_id, request.lease_id)
    foreign_descriptor = claim.descriptor
    foreign_claim = shapes.ScanClaim(foreign_request, foreign_descriptor, claim.generation,
        claim.claimed_at_us, claim.deadline_us, claim.server_now_us, claim.quarantine_expires_us)
    old = observed.reference()
    foreign_ref = shapes.ObservationRef(uid(99), old.account_id, old.job_id, old.generation,
        old.observation_id, old.request_digest)
    foreign_finish = shapes.CleanupFinish(foreign_claim, finish.finish_id, finish.code)
    rejected(module, lambda: codec.decode_claim(None, foreign_request))
    rejected(module, lambda: codec.decode_envelope([envelope_row()], foreign_claim))
    rejected(module, lambda: codec.decode_find(None, foreign_ref))
    rejected(module, lambda: codec.decode_finish('{"already_settled":true}', foreign_finish))


def test_expected_context_types_are_validated_before_absence_or_transport(context):
    module, _, codec, request, claim, observed, finish = context
    for value in (None, {}, str(uid(1)), claim):
        rejected(module, lambda: codec.decode_claim(None, value))
    for value in (None, {}, request, observed.reference()):
        rejected(module, lambda: codec.decode_envelope([envelope_row()], value))
    for value in (None, {}, claim, finish):
        rejected(module, lambda: codec.decode_find(None, value))
    for value in (None, {}, request, observed.reference()):
        rejected(module, lambda: codec.decode_finish('{"already_settled":true}', value))
