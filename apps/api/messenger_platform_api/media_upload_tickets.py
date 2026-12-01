"""Bounded stateless upload-ticket encoding; SQL and original authority remain required.

This module reads no environment, files, database or network. A registered ticket
ID is a claim, never an AEAD IV. Reissuing its immutable claims uses a fresh IV.
The dedicated HKDF purpose key is separate from the raw media DEK-wrapping KEK.
"""
from __future__ import annotations

import base64
import binascii
from dataclasses import dataclass, field
import json
import os
from uuid import UUID

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

from .media_blob_crypto import BlobCryptoError, MediaKeyRing, _valid_key_id


MAX_TOKEN_BYTES = 4096
MAX_PAYLOAD_BYTES = 2048
MAX_BYTES = 2*1024*1024
MAX_INTEGER = 2**63-1
MAX_INTENT_MICROSECONDS = 300_000_000
_KEY_INFO = b"messenger-platform:media-upload-ticket:key:v1"
_AAD_DOMAIN = b"messenger-platform:media-upload-ticket:v1\0"
_UUID_FIELDS = ("tenant_id", "account_id", "conversation_id", "upload_id", "blob_id", "ticket_id",
                "user_id", "session_id", "membership_id")
_NONNEGATIVE_FIELDS = ("mfa_generation", "recovery_generation", "authenticated_at_us",
                       "created_at_us", "intent_expires_at_us")
_CLAIM_FIELDS = (*_UUID_FIELDS, "membership_generation", "mfa_generation", "recovery_generation",
    "authenticated_at_us", "cookie_hash", "byte_length", "sha256", "media_type", "created_at_us",
    "intent_expires_at_us", "purpose", "version")
_PAYLOAD_KEYS = frozenset(_CLAIM_FIELDS)
_BASE64URL = frozenset("ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-_")


class UploadTicketError(Exception):
    """Only fixed internal codes; never reflect a ticket, decoder or key error."""

    def __init__(self, code: str):
        if type(code) is not str or code not in {
            "media_upload_ticket_invalid", "media_upload_ticket_expired",
        }:
            raise ValueError("media_upload_ticket_error_code_invalid")
        self.code = code
        super().__init__(code)


def _integer(value, minimum=0):
    return type(value) is int and minimum <= value <= MAX_INTEGER


def _digest(value):
    return (type(value) is str and len(value) == 64
        and all(char in "0123456789abcdef" for char in value))


@dataclass(frozen=True)
class UploadTicketClaims:
    tenant_id: UUID = field(repr=False)
    account_id: UUID = field(repr=False)
    conversation_id: UUID = field(repr=False)
    upload_id: UUID = field(repr=False)
    blob_id: UUID = field(repr=False)
    ticket_id: UUID = field(repr=False)
    user_id: UUID = field(repr=False)
    session_id: UUID = field(repr=False)
    membership_id: UUID = field(repr=False)
    membership_generation: int = field(repr=False)
    mfa_generation: int = field(repr=False)
    recovery_generation: int = field(repr=False)
    authenticated_at_us: int = field(repr=False)
    cookie_hash: str = field(repr=False)
    byte_length: int = field(repr=False)
    sha256: str = field(repr=False)
    media_type: str = field(repr=False)
    created_at_us: int = field(repr=False)
    intent_expires_at_us: int = field(repr=False)
    purpose: str = field(default="upload", repr=False)
    version: int = field(default=1, repr=False)

    def __post_init__(self):
        if (any(type(getattr(self, name)) is not UUID for name in _UUID_FIELDS)
                or not _integer(self.membership_generation, 1)
                or any(not _integer(getattr(self, name)) for name in _NONNEGATIVE_FIELDS)
                or not _digest(self.cookie_hash) or not _digest(self.sha256)
                or type(self.byte_length) is not int or not 1 <= self.byte_length <= MAX_BYTES
                or type(self.media_type) is not str or self.media_type not in {"image/png", "text/plain"}
                or self.intent_expires_at_us <= self.created_at_us
                or self.intent_expires_at_us-self.created_at_us > MAX_INTENT_MICROSECONDS
                or type(self.purpose) is not str or self.purpose != "upload"
                or type(self.version) is not int or self.version != 1):
            raise ValueError("media_upload_ticket_claims_invalid")


def _require_keyring(keyring):
    if type(keyring) is not MediaKeyRing:
        raise ValueError("media_keyring_invalid")


def _purpose_key(keyring, key_id):
    return HKDF(algorithm=hashes.SHA256(), length=32, salt=None, info=_KEY_INFO).derive(keyring._key(key_id))


def _aad(key_id):
    encoded = key_id.encode("ascii")
    return _AAD_DOMAIN + len(encoded).to_bytes(1, "big") + encoded


def _payload(claims):
    values = {name: getattr(claims, name) for name in _CLAIM_FIELDS}
    for name in _UUID_FIELDS:
        values[name] = str(values[name])
    return json.dumps(values, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")


def _encoded(packet):
    return base64.urlsafe_b64encode(packet).decode("ascii").rstrip("=")


def _unique_object(pairs):
    result = {}
    if len(pairs) > len(_PAYLOAD_KEYS):
        raise ValueError("invalid_ticket_object")
    for key, value in pairs:
        if key in result:
            raise ValueError("invalid_ticket_object")
        result[key] = value
    return result


def _reject_constant(_value):
    raise ValueError("invalid_ticket_number")


def issue_upload_ticket(claims: UploadTicketClaims, keyring: MediaKeyRing) -> str:
    """Encode the same registered claims with a fresh cryptographic nonce each time."""
    _require_keyring(keyring)
    if type(claims) is not UploadTicketClaims:
        raise ValueError("media_upload_ticket_claims_invalid")
    claims.__post_init__()
    plaintext = _payload(claims)
    if len(plaintext) > MAX_PAYLOAD_BYTES:
        raise ValueError("media_upload_ticket_claims_invalid")
    key_id, nonce = keyring.active_key_id, os.urandom(12)
    ciphertext = AESGCM(_purpose_key(keyring, key_id)).encrypt(nonce, plaintext, _aad(key_id))
    token = "mu1." + key_id + "." + _encoded(nonce+ciphertext)
    if len(token) > MAX_TOKEN_BYTES:
        raise ValueError("media_upload_ticket_claims_invalid")
    return token


def read_upload_ticket(token: str, keyring: MediaKeyRing, *, now_us: int) -> UploadTicketClaims:
    """Authenticate exact typed claims and their finite time; does not authorize HTTP/SQL."""
    _require_keyring(keyring)
    if not _integer(now_us):
        raise ValueError("media_upload_ticket_clock_invalid")
    try:
        if type(token) is not str or not 1 <= len(token) <= MAX_TOKEN_BYTES or not token.isascii():
            raise ValueError("invalid_ticket_shape")
        segments = token.split(".")
        if len(segments) != 3 or segments[0] != "mu1" or not _valid_key_id(segments[1]):
            raise ValueError("invalid_ticket_shape")
        key_id, encoded = segments[1:]
        if not encoded or any(char not in _BASE64URL for char in encoded):
            raise ValueError("invalid_ticket_shape")
        packet = base64.b64decode(encoded + "="*(-len(encoded) % 4), altchars=b"-_", validate=True)
        if not 29 <= len(packet) <= MAX_PAYLOAD_BYTES+28 or _encoded(packet) != encoded:
            raise ValueError("invalid_ticket_shape")
        plaintext = AESGCM(_purpose_key(keyring, key_id)).decrypt(packet[:12], packet[12:], _aad(key_id))
        if not 1 <= len(plaintext) <= MAX_PAYLOAD_BYTES:
            raise ValueError("invalid_ticket_shape")
        values = json.loads(plaintext.decode("utf-8"), object_pairs_hook=_unique_object,
            parse_constant=_reject_constant)
        if type(values) is not dict or set(values) != _PAYLOAD_KEYS:
            raise ValueError("invalid_ticket_shape")
        for name in _UUID_FIELDS:
            raw = values[name]
            if type(raw) is not str or len(raw) != 36:
                raise ValueError("invalid_ticket_uuid")
            value = UUID(raw)
            if str(value) != raw:
                raise ValueError("invalid_ticket_uuid")
            values[name] = value
        claims = UploadTicketClaims(**values)
        if _payload(claims) != plaintext:
            raise ValueError("invalid_ticket_shape")
    except (InvalidTag, BlobCryptoError, ValueError, TypeError, RecursionError, binascii.Error):
        raise UploadTicketError("media_upload_ticket_invalid") from None
    if now_us >= claims.intent_expires_at_us:
        raise UploadTicketError("media_upload_ticket_expired")
    if now_us < claims.created_at_us:
        raise UploadTicketError("media_upload_ticket_invalid")
    return claims
