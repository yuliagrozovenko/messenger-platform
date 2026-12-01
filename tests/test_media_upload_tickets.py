"""Actual synthetic AEAD ticket checks; no SQL, HTTP or media-readiness claim."""
import base64
from dataclasses import FrozenInstanceError, fields, replace
import json
from uuid import UUID, uuid4

import pytest
from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

from messenger_platform_api.media_blob_crypto import MediaKeyRing
from messenger_platform_api import media_upload_tickets as tickets


KEY_A = b"A"*32  # Deliberately synthetic test-only keys, never environment values.
KEY_B = b"B"*32
KEY_INFO = b"messenger-platform:media-upload-ticket:key:v1"
AAD = b"messenger-platform:media-upload-ticket:v1\0"
CREATED = 1_800_000_000_000_000
TTL = 300_000_000
UUID_FIELDS = ("tenant_id", "account_id", "conversation_id", "upload_id", "blob_id", "ticket_id",
               "user_id", "session_id", "membership_id")


def ring(active="media1", *, old=True):
    keys = {"media2": KEY_B}
    if old:
        keys["media1"] = KEY_A
    return MediaKeyRing(active, keys)


def claims(**changes):
    values = {name: uuid4() for name in UUID_FIELDS}
    values.update(membership_generation=1, mfa_generation=0, recovery_generation=0,
        authenticated_at_us=CREATED-10, cookie_hash="a"*64, byte_length=1, sha256="b"*64,
        media_type="text/plain", created_at_us=CREATED, intent_expires_at_us=CREATED+TTL)
    values.update(changes)
    return tickets.UploadTicketClaims(**values)


def wire_claims(value):
    return {item.name: str(getattr(value, item.name)) if item.name in UUID_FIELDS
        else getattr(value, item.name) for item in fields(value)}


def encoded(payload):
    return json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")


def b64(packet):
    return base64.urlsafe_b64encode(packet).decode("ascii").rstrip("=")


def packet(token):
    section = token.split(".")[2]
    return base64.urlsafe_b64decode(section + "="*(-len(section) % 4))


def derived(key=KEY_A, info=KEY_INFO):
    # This independently spells out the public wire contract, not module helpers.
    return HKDF(algorithm=hashes.SHA256(), length=32, salt=None, info=info).derive(key)


def manual_ticket(plaintext, *, key_id="media1", key=KEY_A, info=KEY_INFO, aad_domain=AAD, raw_key=False):
    nonce = b"test-iv-0001"
    identity = key_id.encode("ascii")
    aad = aad_domain + len(identity).to_bytes(1, "big") + identity
    ciphertext = AESGCM(key if raw_key else derived(key, info)).encrypt(nonce, plaintext, aad)
    return "mu1." + key_id + "." + b64(nonce+ciphertext)


def reject(token, keyring=None, *, now_us=CREATED, expected="media_upload_ticket_invalid"):
    with pytest.raises(tickets.UploadTicketError) as error:
        tickets.read_upload_ticket(token, ring() if keyring is None else keyring, now_us=now_us)
    assert error.value.code == expected and str(error.value) == expected
    assert repr(error.value) == "UploadTicketError(" + repr(expected) + ")"
    assert "PRIVATE" not in str(error.value)
    return error.value


@pytest.mark.parametrize("media_type", ["image/png", "text/plain"])
@pytest.mark.parametrize("byte_length", [1, tickets.MAX_BYTES])
def test_roundtrip_exact_private_claims_and_independent_wire_decrypt(media_type, byte_length):
    original = claims(media_type=media_type, byte_length=byte_length)
    token = tickets.issue_upload_ticket(original, ring())
    assert type(token) is str and len(token) <= 4096 and token.startswith("mu1.media1.")
    assert "=" not in token and original.cookie_hash not in token and str(original.ticket_id) not in token
    assert tickets.read_upload_ticket(token, ring(), now_us=CREATED) == original
    raw = packet(token)
    aad = AAD + b"\x06media1"
    plaintext = AESGCM(derived()).decrypt(raw[:12], raw[12:], aad)
    assert plaintext == encoded(wire_claims(original)) and len(plaintext) <= 2048
    assert set(json.loads(plaintext)) == {item.name for item in fields(original)}


def test_independent_issuer_and_hkdf_purpose_separation():
    original = claims()
    plaintext = encoded(wire_claims(original))
    assert tickets.read_upload_ticket(manual_ticket(plaintext), ring(), now_us=CREATED) == original
    for token in (manual_ticket(plaintext, raw_key=True),
            manual_ticket(plaintext, info=b"messenger-platform:media-blob:dek-wrap:v1"),
            manual_ticket(plaintext, aad_domain=b"messenger-platform:media-download-ticket:v1\0")):
        reject(token)
    issued = tickets.issue_upload_ticket(original, ring())
    raw = packet(issued)
    with pytest.raises(InvalidTag):
        AESGCM(KEY_A).decrypt(raw[:12], raw[12:], AAD+b"\x06media1")


def test_same_registered_ticket_reissue_always_draws_a_fresh_nonce(monkeypatch):
    original, calls = claims(), []

    def nonce(length):
        calls.append(length)
        return len(calls).to_bytes(12, "big")

    monkeypatch.setattr(tickets.os, "urandom", nonce)
    first = tickets.issue_upload_ticket(original, ring())
    second = tickets.issue_upload_ticket(original, ring())
    assert calls == [12, 12] and first != second
    assert packet(first)[:12] == (1).to_bytes(12, "big")
    assert packet(second)[:12] == (2).to_bytes(12, "big")
    assert tickets.read_upload_ticket(first, ring(), now_us=CREATED) == original
    assert tickets.read_upload_ticket(second, ring(), now_us=CREATED) == original


@pytest.mark.parametrize("name", [item.name for item in fields(tickets.UploadTicketClaims)])
def test_each_encrypted_binding_is_authenticated(name):
    original = claims()
    token = tickets.issue_upload_ticket(original, ring())
    plaintext = encoded(wire_claims(original))
    marker = (json.dumps(name)+":").encode()
    offset = plaintext.index(marker)+len(marker)
    if plaintext[offset] == ord('"'):
        offset += 1
    raw = bytearray(packet(token))
    raw[12+offset] ^= 1
    error = reject("mu1.media1."+b64(raw))
    assert error.__suppress_context__


@pytest.mark.parametrize("position", [0, 11, 12, -1, -16])
def test_nonce_ciphertext_and_tag_corruption_fail_closed(position):
    raw = bytearray(packet(tickets.issue_upload_ticket(claims(), ring())))
    raw[position] ^= 1
    reject("mu1.media1."+b64(raw))


def test_key_id_is_authenticated_even_when_alias_contains_identical_key_bytes():
    original = claims()
    keyring = MediaKeyRing("media1", {"media1": KEY_A, "alias": KEY_A})
    token = tickets.issue_upload_ticket(original, keyring)
    reject(token.replace("mu1.media1.", "mu1.alias.", 1), keyring)


def test_old_key_read_new_key_issue_and_explicit_retirement():
    original = claims()
    old = tickets.issue_upload_ticket(original, ring())
    rotated = ring("media2")
    assert tickets.read_upload_ticket(old, rotated, now_us=CREATED) == original
    new = tickets.issue_upload_ticket(original, rotated)
    assert new.startswith("mu1.media2.") and tickets.read_upload_ticket(new, rotated, now_us=CREATED) == original
    retired = ring("media2", old=False)
    reject(old, retired)
    assert tickets.read_upload_ticket(new, retired, now_us=CREATED) == original
    reject(old.replace("mu1.media1.", "mu1.unknown.", 1), rotated)


@pytest.mark.parametrize("name", UUID_FIELDS)
@pytest.mark.parametrize("value", [None, True, "00000000-0000-0000-0000-000000000000", 1])
def test_claim_constructor_requires_exact_uuid_objects(name, value):
    with pytest.raises(ValueError, match="^media_upload_ticket_claims_invalid$"):
        claims(**{name: value})


@pytest.mark.parametrize("name", ["membership_generation", "mfa_generation", "recovery_generation",
    "authenticated_at_us", "created_at_us", "intent_expires_at_us"])
@pytest.mark.parametrize("value", [True, False, None, "1", 1.0, -1, 2**63])
def test_claim_generations_and_times_are_strict_signed64(name, value):
    with pytest.raises(ValueError, match="^media_upload_ticket_claims_invalid$"):
        claims(**{name: value})


@pytest.mark.parametrize("changes", [
    {"membership_generation": 0}, {"byte_length": 0}, {"byte_length": tickets.MAX_BYTES+1},
    {"byte_length": True}, {"byte_length": 1.0}, {"media_type": "image/svg+xml"}, {"media_type": None},
    {"purpose": "download"}, {"purpose": True}, {"version": True}, {"version": 1.0}, {"version": 2},
    {"intent_expires_at_us": CREATED}, {"intent_expires_at_us": CREATED-1},
    {"intent_expires_at_us": CREATED+TTL+1},
])
def test_claim_purpose_versions_content_and_intent_interval_are_fixed(changes):
    with pytest.raises(ValueError, match="^media_upload_ticket_claims_invalid$"):
        claims(**changes)


@pytest.mark.parametrize("name", ["sha256", "cookie_hash"])
@pytest.mark.parametrize("value", [None, b"a"*64, "A"*64, "g"*64, "a"*63, "a"*65, " "*64])
def test_both_digests_require_lowercase_hex(name, value):
    with pytest.raises(ValueError, match="^media_upload_ticket_claims_invalid$"):
        claims(**{name: value})


def test_signed64_boundaries_minimal_ttl_and_private_frozen_repr():
    original = claims(membership_generation=2**63-1, mfa_generation=2**63-1,
        recovery_generation=2**63-1, authenticated_at_us=2**63-1,
        created_at_us=2**63-2, intent_expires_at_us=2**63-1, byte_length=tickets.MAX_BYTES)
    assert repr(original) == "UploadTicketClaims()"
    with pytest.raises(FrozenInstanceError):
        original.cookie_hash = "0"*64
    token = tickets.issue_upload_ticket(original, ring())
    assert tickets.read_upload_ticket(token, ring(), now_us=2**63-2) == original
    reject(token, now_us=2**63-1, expected="media_upload_ticket_expired")
    zero = claims(created_at_us=0, intent_expires_at_us=1, authenticated_at_us=0)
    assert tickets.read_upload_ticket(tickets.issue_upload_ticket(zero, ring()), ring(), now_us=0) == zero


def test_expiry_is_exclusive_future_creation_invalid_and_reissue_never_extends_it():
    original = claims()
    for token in (tickets.issue_upload_ticket(original, ring()), tickets.issue_upload_ticket(original, ring())):
        assert tickets.read_upload_ticket(token, ring(), now_us=CREATED+TTL-1) == original
        reject(token, now_us=CREATED-1)
        reject(token, now_us=CREATED+TTL, expected="media_upload_ticket_expired")
        reject(token, now_us=CREATED+TTL+1, expected="media_upload_ticket_expired")


@pytest.mark.parametrize("now_us", [True, False, -1, 2**63, 0.0, None, "0"])
def test_clock_configuration_invalid_before_token_decode(now_us):
    with pytest.raises(ValueError, match="^media_upload_ticket_clock_invalid$"):
        tickets.read_upload_ticket(None, ring(), now_us=now_us)


@pytest.mark.parametrize("keyring", [None, {}, b"PRIVATE_KEY", "PRIVATE_KEY"])
def test_wrong_keyring_type_has_fixed_configuration_error(keyring):
    with pytest.raises(ValueError, match="^media_keyring_invalid$"):
        tickets.issue_upload_ticket(claims(), keyring)
    with pytest.raises(ValueError, match="^media_keyring_invalid$"):
        tickets.read_upload_ticket("PRIVATE_TOKEN", keyring, now_us=CREATED)


@pytest.mark.parametrize("value", [None, {}, "PRIVATE_CLAIMS", 1])
def test_issue_requires_exact_valid_claims(value):
    with pytest.raises(ValueError, match="^media_upload_ticket_claims_invalid$"):
        tickets.issue_upload_ticket(value, ring())


def test_all_missing_unknown_duplicate_and_wrong_purpose_payloads_rejected():
    values = wire_claims(claims())
    for name in values:
        missing = {key: value for key, value in values.items() if key != name}
        reject(manual_ticket(encoded(missing)))
    reject(manual_ticket(encoded({**values, "unexpected": "PRIVATE"})))
    reject(manual_ticket(encoded({**values, "purpose": "download"})))
    reject(manual_ticket(encoded({**values, "version": 2})))
    plain = encoded(values)
    duplicate = plain[:-1] + b',"version":1}'
    reject(manual_ticket(duplicate))
    nested_duplicate = {**values, "media_type": {"a": 1}}
    nested = encoded(nested_duplicate).replace(b'"media_type":{"a":1}', b'"media_type":{"a":1,"a":1}')
    reject(manual_ticket(nested))


@pytest.mark.parametrize("name", UUID_FIELDS)
def test_uuid_wire_shape_is_canonical(name):
    values = wire_claims(claims())
    canonical = "aaaaaaaa-bbbb-4ccc-8ddd-eeeeeeeeeeee"
    values[name] = canonical
    for invalid in (canonical.upper(), UUID(canonical).hex, "{"+canonical+"}", 1, None):
        reject(manual_ticket(encoded({**values, name: invalid})))


def test_authenticated_but_noncanonical_json_and_wrong_scalar_types_rejected():
    original = claims()
    values = wire_claims(original)
    canonical = encoded(values)
    variations = [
        json.dumps(values, sort_keys=True).encode(),
        json.dumps(dict(reversed(list(values.items()))), separators=(",", ":")).encode(),
        canonical+b" ", b"\xef\xbb\xbf"+canonical,
        canonical.replace(b'"purpose":"upload"', b'"purpose":"uploa\\u0064"'),
        canonical.replace(b'"version":1', b'"version":1.0'),
        canonical.replace(b'"version":1', b'"version":true'),
        canonical.replace(b'"mfa_generation":0', b'"mfa_generation":NaN'),
        canonical.replace(b'"mfa_generation":0', b'"mfa_generation":1e999'),
        b"\xff", b"null", b"[]", b"true", b"{}{}", b"["*1000+b"0"+b"]"*1000,
    ]
    for plaintext in variations:
        assert len(plaintext) <= 2048
        reject(manual_ticket(plaintext))


def test_shape_canonical_base64_and_resource_bounds_precede_key_lookup(monkeypatch):
    sample = b"\0"*29
    canonical = b64(sample)
    alphabet = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-_"
    alternate = canonical[:-1] + alphabet[alphabet.index(canonical[-1]) | 1]
    assert alternate != canonical and base64.urlsafe_b64decode(alternate+"=") == sample
    invalid = [None, True, b"PRIVATE_TOKEN", "", "a"*4097, "mu1.media1."+"a"*4096,
        "mu2.media1."+canonical, "mu1.."+canonical, "mu1.MEDIA1."+canonical,
        "mu1.-media1."+canonical, "mu1."+"a"*33+"."+canonical,
        "mu1.media1."+canonical+"=", "mu1.media1."+alternate, "mu1.media1. ",
        "mu1.media1.a", "mu1.media1."+b64(b"\0"*28),
        "mu1.media1."+b64(b"\0"*(2048+29)), "mu1.media1."+canonical+".extra",
        "mu1.media1."+canonical+"\n", "mu1.media1."+canonical+"é",
        "mu1.media1."+canonical[:-1]+"+", "mu1.media1."+canonical[:-1]+"/",
    ]
    keyring = ring()

    def forbidden_lookup(self, key_id):
        pytest.fail("invalid_shape_reached_key_lookup")

    monkeypatch.setattr(MediaKeyRing, "_key", forbidden_lookup)
    for token in invalid:
        reject(token, keyring)


def test_authenticated_oversize_payload_is_rejected_and_valid_claims_remain_bounded():
    reject(manual_ticket(b" "*2049))
    largest = claims(membership_generation=2**63-1, mfa_generation=2**63-1,
        recovery_generation=2**63-1, authenticated_at_us=2**63-1,
        created_at_us=2**63-1-TTL, intent_expires_at_us=2**63-1, byte_length=tickets.MAX_BYTES,
        media_type="image/png")
    assert len(encoded(wire_claims(largest))) <= 2048
    assert len(tickets.issue_upload_ticket(largest, ring())) <= 4096


def test_invalid_expired_errors_never_reflect_external_values():
    token = tickets.issue_upload_ticket(claims(), ring())
    error = reject(token+"PRIVATE_COOKIE_AND_TOKEN")
    assert error.__cause__ is None and error.__suppress_context__
    with pytest.raises(ValueError, match="^media_upload_ticket_error_code_invalid$"):
        tickets.UploadTicketError("PRIVATE_EXTERNAL_EXCEPTION")
    with pytest.raises(ValueError, match="^media_upload_ticket_claims_invalid$"):
        replace(claims(), cookie_hash="PRIVATE_COOKIE")
