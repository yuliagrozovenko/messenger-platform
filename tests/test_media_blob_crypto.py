"""Independent synthetic envelope tests; no DB, scanner, disk or live keys.

The AES-GCM fixture/oracle builds the documented wire AAD without importing
implementation-private helpers. All key material below is synthetic test data.
"""
from __future__ import annotations

import ast
from collections import UserDict
from collections.abc import MutableMapping
import hashlib
import inspect
import os
import socket
import struct
import sys
from types import MappingProxyType
from uuid import UUID, uuid4

from cryptography.hazmat.primitives.ciphers.aead import AESGCM
import pytest

from messenger_platform_api import media_blob_crypto as crypto


MAX_BYTES = 2*1024*1024
MAX_WRAP_VERSION = 2**63-1
OLD_ID, NEW_ID, THIRD_ID = "synthetic_old", "synthetic_new", "synthetic_third"
OLD_KEY = bytes(range(32))
NEW_KEY = bytes(reversed(range(32)))
THIRD_KEY = b"S"*32
DATA = "SYNTHETIC_PRIVATE_BODY_тест\n".encode()
SCOPE = {
    "tenant_id": UUID("00112233-4455-6677-8899-aabbccddeeff"),
    "account_id": UUID("10213243-5465-7687-98a9-bacbdcedfe0f"),
    "conversation_id": UUID("20314253-6475-8697-a8b9-cadbecfd0e1f"),
    "upload_id": UUID("30415263-7485-96a7-b8c9-daebfc0d1e2f"),
    "blob_id": UUID("40516273-8495-a6b7-c8d9-eafb0c1d2e3f"),
}


def binding(data=DATA, **changes):
    values = {**SCOPE, "sha256": hashlib.sha256(data).hexdigest(),
        "byte_length": len(data), "media_type": "text/plain", "policy_version": 1}
    values.update(changes)
    return crypto.MediaBlobBinding(**values)


def keyring(active=OLD_ID, keys=None):
    return crypto.MediaKeyRing(active, {OLD_ID: OLD_KEY, NEW_ID: NEW_KEY} if keys is None else keys)


def copy_envelope(envelope, **changes):
    fields = ("key_id", "payload_nonce", "ciphertext", "wrapped_dek", "wrap_nonce",
        "aad_version", "wrap_version", "envelope_version")
    values = {name: getattr(envelope, name) for name in fields}
    values.update(changes)
    return crypto.EncryptedMediaBlob(**values)


def dummy_envelope(**changes):
    values = {"key_id": OLD_ID, "payload_nonce": b"P"*12, "ciphertext": b"C"*17,
        "wrapped_dek": b"D"*48, "wrap_nonce": b"W"*12,
        "aad_version": 1, "wrap_version": 1, "envelope_version": 1}
    values.update(changes)
    return crypto.EncryptedMediaBlob(**values)


def payload_aad(bound):
    """Independent public-format oracle: UUID order and network-byte integers."""
    identifiers = (bound.tenant_id, bound.account_id, bound.conversation_id, bound.upload_id, bound.blob_id)
    return (b"messenger-platform:media-blob:payload:v1\0"
        + b"".join(identifier.bytes for identifier in identifiers)
        + struct.pack(">Q", bound.byte_length) + bytes.fromhex(bound.sha256)
        + {"image/png": b"\x01", "text/plain": b"\x02"}[bound.media_type]
        + struct.pack(">I", bound.policy_version))


def wrap_aad(bound, payload_nonce, key_id, version):
    encoded = key_id.encode("ascii")
    return (b"messenger-platform:media-blob:dek-wrap:v1\0" + payload_aad(bound)
        + payload_nonce + struct.pack(">B", len(encoded)) + encoded + struct.pack(">Q", version))


def independent_dek(bound, envelope, kek):
    return AESGCM(kek).decrypt(envelope.wrap_nonce, envelope.wrapped_dek,
        wrap_aad(bound, envelope.payload_nonce, envelope.key_id, envelope.wrap_version))


def independent_plaintext(bound, envelope, kek):
    dek = independent_dek(bound, envelope, kek)
    assert type(dek) is bytes and len(dek) == 32
    return AESGCM(dek).decrypt(envelope.payload_nonce, envelope.ciphertext, payload_aad(bound))


def independent_envelope(bound, plaintext, *, key_id=OLD_ID, kek=OLD_KEY, version=1,
        dek=b"D"*32, payload_nonce=b"P"*12, wrap_nonce=b"W"*12):
    # Fixed IVs/DEK exist only in a controlled stored-record test fixture.
    encrypted = AESGCM(dek).encrypt(payload_nonce, plaintext, payload_aad(bound))
    wrapped = AESGCM(kek).encrypt(wrap_nonce, dek,
        wrap_aad(bound, payload_nonce, key_id, version))
    return crypto.EncryptedMediaBlob(key_id, payload_nonce, encrypted, wrapped, wrap_nonce,
        wrap_version=version)


def flip(value, at=0):
    return value[:at]+bytes([value[at] ^ 1])+value[at+1:]


def assert_error(exc, code):
    assert type(exc.value) is crypto.BlobCryptoError
    assert exc.value.code == code and str(exc.value) == code


def test_payload_aad_binary_golden_vector_and_real_aes256_gcm():
    bound = binding(b"A")
    golden = (b"messenger-platform:media-blob:payload:v1\0" + bytes.fromhex(
        "00112233445566778899aabbccddeeff"
        "102132435465768798a9bacbdcedfe0f"
        "2031425364758697a8b9cadbecfd0e1f"
        "30415263748596a7b8c9daebfc0d1e2f"
        "405162738495a6b7c8d9eafb0c1d2e3f"
        "0000000000000001"
        "559aead08264d5795d3909718cdd05abd49572e84fe55590eef31a88a08fdffd"
        "02"
        "00000001"))
    assert payload_aad(bound) == golden
    assert wrap_aad(bound, b"P"*12, OLD_ID, 1) == (
        b"messenger-platform:media-blob:dek-wrap:v1\0" + golden + b"P"*12
        + b"\x0dsynthetic_old\x00\x00\x00\x00\x00\x00\x00\x01")
    envelope = crypto.seal_blob(bound, b"A", keyring())
    assert independent_plaintext(bound, envelope, OLD_KEY) == b"A"
    assert crypto.open_blob(bound, envelope, keyring()) == b"A"


@pytest.mark.parametrize("media_type", ["text/plain", "image/png"])
@pytest.mark.parametrize("length", [1, 65535, 65536, 65537, MAX_BYTES])
def test_exact_bounded_plaintext_roundtrip_and_external_decryption(media_type, length):
    pattern = b"SYNTHETIC\0binary\xff"
    data = (pattern*((length+len(pattern)-1)//len(pattern)))[:length]
    # Byte construction is intentionally binary; this component is not a MIME inspector.
    bound = binding(data, media_type=media_type)
    envelope = crypto.seal_blob(bound, data, keyring())
    assert envelope.key_id == OLD_ID
    assert len(envelope.ciphertext) == length+16
    assert len(envelope.wrapped_dek) == 48
    assert len(envelope.payload_nonce) == len(envelope.wrap_nonce) == 12
    assert envelope.aad_version == envelope.envelope_version == envelope.wrap_version == 1
    assert envelope.ciphertext != data
    assert type(crypto.open_blob(bound, envelope, keyring())) is bytes
    assert crypto.open_blob(bound, envelope, keyring()) == data
    assert independent_plaintext(bound, envelope, OLD_KEY) == data


def test_independently_written_stored_record_is_accepted_and_can_be_rewrapped():
    bound = binding()
    envelope = independent_envelope(bound, DATA)
    assert crypto.open_blob(bound, envelope, keyring()) == DATA
    updated = crypto.rewrap_blob(bound, envelope, keyring(NEW_ID))
    assert independent_plaintext(bound, updated, NEW_KEY) == DATA
    assert independent_dek(bound, updated, NEW_KEY) == b"D"*32


def test_repeat_seals_use_independent_random_deks_and_nonces():
    bound = binding()
    envelopes = [crypto.seal_blob(bound, DATA, keyring()) for _ in range(12)]
    assert len({envelope.payload_nonce for envelope in envelopes}) == len(envelopes)
    assert len({envelope.wrap_nonce for envelope in envelopes}) == len(envelopes)
    assert len({envelope.ciphertext for envelope in envelopes}) == len(envelopes)
    deks = {independent_dek(bound, envelope, OLD_KEY) for envelope in envelopes}
    assert len(deks) == len(envelopes) and all(len(dek) == 32 for dek in deks)


@pytest.mark.parametrize("field", list(SCOPE))
@pytest.mark.parametrize("operation", ["open", "rewrap"])
def test_every_scope_identifier_is_cryptographically_bound(field, operation):
    original = binding()
    envelope = crypto.seal_blob(original, DATA, keyring())
    foreign = binding(**{field: uuid4()})
    call = crypto.open_blob if operation == "open" else crypto.rewrap_blob
    with pytest.raises(crypto.BlobCryptoError) as exc:
        call(foreign, envelope, keyring(NEW_ID))
    assert_error(exc, "media_blob_invalid")


@pytest.mark.parametrize("changes", [
    {"sha256": "0"*64}, {"byte_length": len(DATA)-1}, {"byte_length": len(DATA)+1},
    {"media_type": "image/png"},
])
@pytest.mark.parametrize("operation", ["open", "rewrap"])
def test_digest_length_and_mime_are_bound(changes, operation):
    envelope = crypto.seal_blob(binding(), DATA, keyring())
    call = crypto.open_blob if operation == "open" else crypto.rewrap_blob
    with pytest.raises(crypto.BlobCryptoError) as exc:
        call(binding(**changes), envelope, keyring(NEW_ID))
    assert_error(exc, "media_blob_invalid")


@pytest.mark.parametrize("field", ["payload_nonce", "wrap_nonce", "wrapped_dek", "ciphertext"])
@pytest.mark.parametrize("at", [0, -1])
@pytest.mark.parametrize("operation", ["open", "rewrap"])
def test_nonce_wrapper_ciphertext_and_authentication_tag_tamper(field, at, operation):
    bound = binding()
    envelope = crypto.seal_blob(bound, DATA, keyring())
    value = getattr(envelope, field)
    position = len(value)-1 if at == -1 else at
    corrupted = copy_envelope(envelope, **{field: flip(value, position)})
    call = crypto.open_blob if operation == "open" else crypto.rewrap_blob
    with pytest.raises(crypto.BlobCryptoError) as exc:
        call(bound, corrupted, keyring(NEW_ID))
    assert_error(exc, "media_blob_invalid")


@pytest.mark.parametrize("transform", [lambda value: value[:-1], lambda value: value+b"x"])
def test_ciphertext_must_match_binding_length_even_with_valid_envelope_bounds(transform):
    bound = binding()
    envelope = crypto.seal_blob(bound, DATA, keyring())
    corrupted = copy_envelope(envelope, ciphertext=transform(envelope.ciphertext))
    with pytest.raises(crypto.BlobCryptoError) as exc:
        crypto.open_blob(bound, corrupted, keyring())
    assert_error(exc, "media_blob_invalid")


def test_key_id_is_authenticated_even_when_alias_has_identical_key_material():
    ring = keyring(keys={OLD_ID: OLD_KEY, "same_bytes_alias": OLD_KEY})
    bound = binding()
    envelope = crypto.seal_blob(bound, DATA, ring)
    aliased = copy_envelope(envelope, key_id="same_bytes_alias")
    with pytest.raises(crypto.BlobCryptoError) as exc:
        crypto.open_blob(bound, aliased, ring)
    assert_error(exc, "media_blob_invalid")


@pytest.mark.parametrize("version", [2, 17, MAX_WRAP_VERSION])
def test_wrap_version_cannot_be_edited_or_replayed_independently(version):
    bound = binding()
    envelope = crypto.seal_blob(bound, DATA, keyring())
    corrupted = copy_envelope(envelope, wrap_version=version)
    with pytest.raises(crypto.BlobCryptoError) as exc:
        crypto.open_blob(bound, corrupted, keyring())
    assert_error(exc, "media_blob_invalid")


@pytest.mark.parametrize("fields", [
    ("ciphertext",), ("wrapped_dek", "wrap_nonce"),
    ("payload_nonce", "ciphertext"), ("payload_nonce", "wrapped_dek", "wrap_nonce"),
])
def test_parts_of_two_valid_seals_cannot_be_spliced(fields):
    bound = binding()
    first = crypto.seal_blob(bound, DATA, keyring())
    second = crypto.seal_blob(bound, DATA, keyring())
    spliced = copy_envelope(first, **{name: getattr(second, name) for name in fields})
    with pytest.raises(crypto.BlobCryptoError) as exc:
        crypto.open_blob(bound, spliced, keyring())
    assert_error(exc, "media_blob_invalid")


def test_valid_wrapper_with_other_dek_does_not_authenticate_payload():
    bound = binding()
    envelope = independent_envelope(bound, DATA)
    other_wrapped = AESGCM(OLD_KEY).encrypt(envelope.wrap_nonce, b"E"*32,
        wrap_aad(bound, envelope.payload_nonce, OLD_ID, 1))
    corrupted = copy_envelope(envelope, wrapped_dek=other_wrapped)
    with pytest.raises(crypto.BlobCryptoError) as exc:
        crypto.open_blob(bound, corrupted, keyring())
    assert_error(exc, "media_blob_invalid")


def test_valid_wrapper_for_changed_payload_nonce_still_requires_payload_authentication():
    bound = binding()
    envelope = independent_envelope(bound, DATA)
    nonce = flip(envelope.payload_nonce)
    wrapped = AESGCM(OLD_KEY).encrypt(envelope.wrap_nonce, b"D"*32,
        wrap_aad(bound, nonce, OLD_ID, 1))
    corrupted = copy_envelope(envelope, payload_nonce=nonce, wrapped_dek=wrapped)
    with pytest.raises(crypto.BlobCryptoError) as exc:
        crypto.open_blob(bound, corrupted, keyring())
    assert_error(exc, "media_blob_invalid")


@pytest.mark.parametrize("active", [OLD_ID, NEW_ID])
@pytest.mark.parametrize("operation", ["open", "rewrap"])
def test_valid_aead_wrong_plaintext_digest_is_rejected_before_return_or_rewrap(active, operation):
    bound = binding()
    wrong = flip(DATA)
    assert len(wrong) == len(DATA) and hashlib.sha256(wrong).hexdigest() != bound.sha256
    envelope = independent_envelope(bound, wrong)
    # An independent cryptographic check accepts its tag; only the digest gate rejects it.
    assert independent_plaintext(bound, envelope, OLD_KEY) == wrong
    call = crypto.open_blob if operation == "open" else crypto.rewrap_blob
    with pytest.raises(crypto.BlobCryptoError) as exc:
        call(bound, envelope, keyring(active))
    assert_error(exc, "media_blob_invalid")


def test_rewrap_preserves_payload_and_dek_then_allows_old_key_retirement():
    bound = binding()
    old_ring = keyring(keys={OLD_ID: OLD_KEY})
    new_only = keyring(NEW_ID, {NEW_ID: NEW_KEY})
    envelope = crypto.seal_blob(bound, DATA, old_ring)
    with pytest.raises(crypto.BlobCryptoError) as exc:
        crypto.open_blob(bound, envelope, new_only)
    assert_error(exc, "media_key_unavailable")
    with pytest.raises(crypto.BlobCryptoError) as exc:
        crypto.rewrap_blob(bound, envelope, new_only)
    assert_error(exc, "media_key_unavailable")
    updated = crypto.rewrap_blob(bound, envelope, keyring(NEW_ID))
    assert updated.key_id == NEW_ID and updated.wrap_version == envelope.wrap_version+1
    assert updated.payload_nonce == envelope.payload_nonce
    assert updated.ciphertext == envelope.ciphertext
    assert updated.wrap_nonce != envelope.wrap_nonce and updated.wrapped_dek != envelope.wrapped_dek
    assert updated.aad_version == envelope.aad_version == 1
    assert updated.envelope_version == envelope.envelope_version == 1
    assert independent_dek(bound, updated, NEW_KEY) == independent_dek(bound, envelope, OLD_KEY)
    assert crypto.open_blob(bound, updated, new_only) == DATA
    with pytest.raises(crypto.BlobCryptoError) as exc:
        crypto.open_blob(bound, updated, old_ring)
    assert_error(exc, "media_key_unavailable")
    # A complete old record remains cryptographically valid until old-key retirement.
    # DB version/CAS fencing, not encryption alone, must prevent storage rollback.
    assert crypto.open_blob(bound, envelope, old_ring) == DATA


def test_authenticated_same_active_key_rewrap_is_identical_noop():
    bound = binding()
    envelope = crypto.seal_blob(bound, DATA, keyring())
    updated = crypto.rewrap_blob(bound, envelope, keyring())
    assert updated == envelope and updated.wrap_version == 1
    assert updated.payload_nonce == envelope.payload_nonce
    assert updated.wrap_nonce == envelope.wrap_nonce
    assert updated.wrapped_dek == envelope.wrapped_dek
    assert updated.ciphertext == envelope.ciphertext


@pytest.mark.parametrize("field", ["ciphertext", "wrapped_dek"])
def test_same_active_key_is_not_a_shortcut_around_authentication(field):
    bound = binding()
    envelope = crypto.seal_blob(bound, DATA, keyring())
    corrupted = copy_envelope(envelope, **{field: flip(getattr(envelope, field))})
    with pytest.raises(crypto.BlobCryptoError) as exc:
        crypto.rewrap_blob(bound, corrupted, keyring())
    assert_error(exc, "media_blob_invalid")


def test_second_rotation_versions_are_monotonic_and_old_parts_cannot_be_restored():
    bound = binding()
    ring = keyring(NEW_ID, {OLD_ID: OLD_KEY, NEW_ID: NEW_KEY, THIRD_ID: THIRD_KEY})
    original = crypto.seal_blob(bound, DATA, keyring())
    second = crypto.rewrap_blob(bound, original, ring)
    third = crypto.rewrap_blob(bound, second,
        keyring(THIRD_ID, {OLD_ID: OLD_KEY, NEW_ID: NEW_KEY, THIRD_ID: THIRD_KEY}))
    assert (original.wrap_version, second.wrap_version, third.wrap_version) == (1, 2, 3)
    assert third.ciphertext == second.ciphertext == original.ciphertext
    assert crypto.open_blob(bound, third, keyring(THIRD_ID, {THIRD_ID: THIRD_KEY})) == DATA
    for corrupted in (copy_envelope(third, wrap_version=2),
            copy_envelope(third, wrapped_dek=second.wrapped_dek, wrap_nonce=second.wrap_nonce)):
        with pytest.raises(crypto.BlobCryptoError) as exc:
            crypto.open_blob(bound, corrupted,
                keyring(THIRD_ID, {OLD_ID: OLD_KEY, NEW_ID: NEW_KEY, THIRD_ID: THIRD_KEY}))
        assert_error(exc, "media_blob_invalid")


def test_exhausted_bigint_wrap_version_cannot_roll_over():
    bound = binding()
    envelope = independent_envelope(bound, DATA, version=MAX_WRAP_VERSION)
    assert crypto.open_blob(bound, envelope, keyring()) == DATA
    assert crypto.rewrap_blob(bound, envelope, keyring()) == envelope
    with pytest.raises(crypto.BlobCryptoError) as exc:
        crypto.rewrap_blob(bound, envelope, keyring(NEW_ID))
    assert_error(exc, "media_blob_invalid")


@pytest.mark.parametrize("operation", ["open", "rewrap"])
def test_wrong_bytes_under_existing_key_id_is_corruption_not_missing_key(operation):
    bound = binding()
    envelope = crypto.seal_blob(bound, DATA, keyring())
    wrong_key = keyring(keys={OLD_ID: NEW_KEY})
    call = crypto.open_blob if operation == "open" else crypto.rewrap_blob
    with pytest.raises(crypto.BlobCryptoError) as exc:
        call(bound, envelope, wrong_key)
    assert_error(exc, "media_blob_invalid")


@pytest.mark.parametrize("data", [b"", DATA[:-1], DATA+b"x", b"x"*len(DATA), b"x"*(MAX_BYTES+1),
    bytearray(DATA), memoryview(DATA), "PRIVATE_INVALID_TYPE", None, True, [1, 2]],
    ids=lambda value: type(value).__name__+"-"+str(len(value) if hasattr(value, "__len__") else "scalar"))
def test_plaintext_input_must_be_exact_immutable_declared_bytes(data):
    with pytest.raises(crypto.BlobCryptoError) as exc:
        crypto.seal_blob(binding(), data, keyring())
    assert_error(exc, "media_blob_mismatch")


@pytest.mark.parametrize("field", list(SCOPE))
@pytest.mark.parametrize("value", [None, 1, "00112233-4455-6677-8899-aabbccddeeff", b"x"*16])
def test_binding_identifiers_require_exact_uuid_objects(field, value):
    with pytest.raises(ValueError, match="^media_blob_binding_invalid$"):
        binding(**{field: value})


@pytest.mark.parametrize("field,value", [
    ("sha256", "a"*63), ("sha256", "a"*65), ("sha256", "A"*64), ("sha256", "g"*64),
    ("sha256", b"a"*64), ("sha256", None),
    ("byte_length", True), ("byte_length", 1.0), ("byte_length", 0),
    ("byte_length", -1), ("byte_length", MAX_BYTES+1), ("byte_length", "1"),
    ("media_type", "IMAGE/PNG"), ("media_type", "image/svg+xml"),
    ("media_type", "text/plain; charset=utf-8"), ("media_type", b"text/plain"),
    ("policy_version", True), ("policy_version", 1.0), ("policy_version", "1"),
    ("policy_version", 0), ("policy_version", 2), ("policy_version", None),
])
def test_binding_hash_length_mime_and_policy_configuration_is_strict(field, value):
    with pytest.raises(ValueError, match="^media_blob_binding_invalid$"):
        binding(**{field: value})


@pytest.mark.parametrize("field,value", [
    ("payload_nonce", b"n"*11), ("payload_nonce", b"n"*13), ("payload_nonce", bytearray(b"n"*12)),
    ("wrap_nonce", b"n"*11), ("wrap_nonce", b"n"*13), ("wrap_nonce", memoryview(b"n"*12)),
    ("ciphertext", b"x"*16), ("ciphertext", b"x"*(MAX_BYTES+17)),
    ("ciphertext", bytearray(b"x"*17)), ("wrapped_dek", b"x"*47), ("wrapped_dek", b"x"*49),
    ("wrapped_dek", bytearray(b"x"*48)),
    ("wrap_version", True), ("wrap_version", 1.0), ("wrap_version", "1"),
    ("wrap_version", 0), ("wrap_version", -1), ("wrap_version", MAX_WRAP_VERSION+1),
    ("aad_version", True), ("aad_version", 1.0), ("aad_version", 0), ("aad_version", 2),
    ("envelope_version", True), ("envelope_version", 1.0),
    ("envelope_version", 0), ("envelope_version", 2),
], ids=lambda value: type(value).__name__+"-"+str(len(value) if hasattr(value, "__len__") else value))
def test_envelope_bounds_and_versions_are_strict(field, value):
    with pytest.raises(ValueError, match="^media_blob_envelope_invalid$"):
        dummy_envelope(**{field: value})


@pytest.mark.parametrize("key_id", ["", "a"*33, "A", "_start", "-start", "white space", "a/b",
    "a\\b", "a\0", "a\n", "ключ", b"ascii", None, 7])
def test_key_ids_reject_ambiguous_or_noncanonical_names_everywhere(key_id):
    with pytest.raises(ValueError, match="^media_blob_envelope_invalid$"):
        dummy_envelope(key_id=key_id)
    with pytest.raises(ValueError, match="^media_keyring_invalid$"):
        keyring(key_id, {OLD_ID: OLD_KEY})
    with pytest.raises(ValueError, match="^media_keyring_invalid$"):
        keyring(OLD_ID, {OLD_ID: OLD_KEY, key_id: NEW_KEY})


@pytest.mark.parametrize("key_id", ["a", "0", "a"*32, "a_0-test"])
def test_canonical_key_id_boundaries_are_accepted(key_id):
    bound = binding()
    ring = keyring(key_id, {key_id: OLD_KEY})
    envelope = crypto.seal_blob(bound, DATA, ring)
    assert envelope.key_id == key_id and crypto.open_blob(bound, envelope, ring) == DATA


@pytest.mark.parametrize("keys", [None, {}, [], [(OLD_ID, OLD_KEY)],
    {OLD_ID: b"x"*31}, {OLD_ID: b"x"*33}, {OLD_ID: bytearray(b"x"*32)},
    {OLD_ID: memoryview(b"x"*32)}, {OLD_ID: "x"*32}, {OLD_ID: None},
    {OLD_ID: OLD_KEY, **{f"synthetic_{number}": OLD_KEY for number in range(8)}},
    {NEW_ID: NEW_KEY}])
def test_keyring_requires_one_to_eight_exact_32byte_keys_and_present_active_id(keys):
    with pytest.raises(ValueError, match="^media_keyring_invalid$"):
        crypto.MediaKeyRing(OLD_ID, keys)


@pytest.mark.parametrize("factory", [dict, UserDict, MappingProxyType])
def test_keyring_copies_mapping_and_survives_source_mutation(factory):
    supplied = {OLD_ID: OLD_KEY, NEW_ID: NEW_KEY}
    source = factory(supplied)
    ring = keyring(OLD_ID, source)
    bound = binding()
    envelope = crypto.seal_blob(bound, DATA, ring)
    supplied[OLD_ID] = THIRD_KEY
    supplied.clear()
    if isinstance(source, MutableMapping):
        source[OLD_ID] = THIRD_KEY
        source.clear()
    assert crypto.open_blob(bound, envelope, ring) == DATA
    assert crypto.open_blob(bound, crypto.rewrap_blob(bound, envelope,
        keyring(NEW_ID, {OLD_ID: OLD_KEY, NEW_ID: NEW_KEY})),
        keyring(NEW_ID, {NEW_ID: NEW_KEY})) == DATA


def test_eight_retained_keys_are_accepted_and_active_key_is_used():
    keys = {f"synthetic_{number}": bytes([number])*32 for number in range(8)}
    ring = keyring("synthetic_7", keys)
    bound = binding()
    envelope = crypto.seal_blob(bound, DATA, ring)
    assert envelope.key_id == "synthetic_7"
    assert independent_plaintext(bound, envelope, keys["synthetic_7"]) == DATA


@pytest.mark.parametrize("operation,argument", [
    ("seal", "binding"), ("seal", "keyring"),
    ("open", "binding"), ("open", "keyring"), ("open", "envelope"),
    ("rewrap", "binding"), ("rewrap", "keyring"), ("rewrap", "envelope"),
])
def test_public_functions_reject_wrong_argument_types_with_fixed_config_errors(operation, argument):
    bound, ring = binding(), keyring()
    envelope = crypto.seal_blob(bound, DATA, ring)
    invalid = object()
    values = {"binding": bound, "keyring": ring, "envelope": envelope}
    values[argument] = invalid
    expected = {"binding": "media_blob_binding_invalid", "keyring": "media_keyring_invalid",
        "envelope": "media_blob_envelope_invalid"}[argument]
    with pytest.raises(ValueError, match=f"^{expected}$"):
        if operation == "seal":
            crypto.seal_blob(values["binding"], DATA, values["keyring"])
        else:
            call = crypto.open_blob if operation == "open" else crypto.rewrap_blob
            call(values["binding"], values["envelope"], values["keyring"])


def test_public_seal_and_rewrap_do_not_offer_caller_controlled_randomness():
    bound, ring = binding(), keyring()
    envelope = crypto.seal_blob(bound, DATA, ring)
    for supplied in ({"nonce": b"n"*12}, {"dek": b"d"*32}, {"random": lambda _: b"x"}):
        with pytest.raises(TypeError):
            crypto.seal_blob(bound, DATA, ring, **supplied)
        with pytest.raises(TypeError):
            crypto.rewrap_blob(bound, envelope, ring, **supplied)


def test_objects_are_immutable_and_private_repr_hides_scope_hash_keys_and_ciphertext():
    bound, ring = binding(), keyring()
    envelope = crypto.seal_blob(bound, DATA, ring)
    for instance, attribute, value in ((bound, "tenant_id", uuid4()),
            (envelope, "ciphertext", b"replacement"), (ring, "active_key_id", NEW_ID)):
        with pytest.raises((AttributeError, TypeError)):
            setattr(instance, attribute, value)
    shown = " ".join(map(repr, (bound, ring, envelope)))
    for hidden in [*map(str, SCOPE.values()), bound.sha256, repr(DATA), repr(OLD_KEY),
            OLD_KEY.hex(), OLD_ID, NEW_ID, repr(envelope.ciphertext), repr(envelope.wrapped_dek),
            envelope.ciphertext.hex(), envelope.wrapped_dek.hex()]:
        assert hidden not in shown


def test_crypto_has_no_app_runtime_dependencies_or_implicit_environment_file_network_access(monkeypatch):
    tree = ast.parse(inspect.getsource(crypto))
    imports = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imports.update(alias.name.split(".")[0] for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            assert node.level == 0
            imports.add((node.module or "").split(".")[0])
    assert imports <= sys.stdlib_module_names | {"__future__", "cryptography"}

    def forbidden(*args, **kwargs):
        raise AssertionError("implicit_external_access")

    class NoEnvironment(dict):
        __getitem__ = get = __iter__ = items = keys = values = forbidden

    bound = binding()
    with monkeypatch.context() as isolated:
        isolated.setattr(os, "getenv", forbidden)
        isolated.setattr(os, "environ", NoEnvironment())
        isolated.setattr("builtins.open", forbidden)
        isolated.setattr(socket, "socket", forbidden)
        envelope = crypto.seal_blob(bound, DATA, keyring())
        updated = crypto.rewrap_blob(bound, envelope, keyring(NEW_ID))
        assert crypto.open_blob(bound, updated, keyring(NEW_ID)) == DATA


def test_success_and_fixed_failures_emit_no_private_logs_or_output(caplog, capsys):
    bound = binding()
    envelope = crypto.seal_blob(bound, DATA, keyring())
    assert crypto.open_blob(bound, envelope, keyring()) == DATA
    for bad in (copy_envelope(envelope, ciphertext=flip(envelope.ciphertext)),
            copy_envelope(envelope, key_id="missing_read_key")):
        with pytest.raises(crypto.BlobCryptoError) as exc:
            crypto.open_blob(bound, bad, keyring())
        assert exc.value.code in {"media_blob_invalid", "media_key_unavailable"}
        assert bound.sha256 not in repr(exc.value) and repr(DATA) not in repr(exc.value)
    assert caplog.text == ""
    captured = capsys.readouterr()
    assert captured.out == captured.err == ""


def test_error_type_cannot_be_used_as_an_arbitrary_exception_text_container():
    with pytest.raises(ValueError, match="^media_crypto_error_code_invalid$"):
        crypto.BlobCryptoError("PRIVATE_KEY_OR_EXTERNAL_EXCEPTION")
