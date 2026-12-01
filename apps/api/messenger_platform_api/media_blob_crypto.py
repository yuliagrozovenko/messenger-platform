"""Bounded private media envelope; callers own admission, authority and SQL.

No environment, disk, network, scanner or database access. Each payload has an
independent random DEK; a separate media KEK wraps it. Keys are supplied only by
the future media-enabled application, never borrowed from generic secret crypto.
These Python objects do not promise zeroization or hard process memory limits.
"""
from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field, replace
import hashlib
import hmac
import os
import re
from types import MappingProxyType
from uuid import UUID

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM


MAX_BYTES = 2*1024*1024
MAX_KEYS = 8
MAX_WRAP_VERSION = 2**63-1
_KEY_ID = re.compile(r"[a-z0-9][a-z0-9_-]{0,31}\Z", re.ASCII)
_MIME_IDS = {"image/png": b"\x01", "text/plain": b"\x02"}
_PAYLOAD_DOMAIN = b"messenger-platform:media-blob:payload:v1\0"
_WRAP_DOMAIN = b"messenger-platform:media-blob:dek-wrap:v1\0"


class BlobCryptoError(Exception):
    """Fixed public code without keys, hashes, ciphertext or decoder text."""

    def __init__(self, code: str):
        if type(code) is not str or code not in {
            "media_blob_invalid", "media_blob_mismatch", "media_key_unavailable",
        }:
            raise ValueError("media_crypto_error_code_invalid")
        self.code = code
        super().__init__(code)


def _valid_key_id(value):
    return type(value) is str and _KEY_ID.fullmatch(value) is not None


@dataclass(frozen=True)
class MediaBlobBinding:
    tenant_id: UUID = field(repr=False)
    account_id: UUID = field(repr=False)
    conversation_id: UUID = field(repr=False)
    upload_id: UUID = field(repr=False)
    blob_id: UUID = field(repr=False)
    sha256: str = field(repr=False)
    byte_length: int = field(repr=False)
    media_type: str = field(repr=False)
    policy_version: int = field(default=1, repr=False)

    def __post_init__(self):
        identifiers = (self.tenant_id, self.account_id, self.conversation_id, self.upload_id, self.blob_id)
        if (any(type(value) is not UUID for value in identifiers)
                or type(self.sha256) is not str or len(self.sha256) != 64
                or any(char not in "0123456789abcdef" for char in self.sha256)
                or type(self.byte_length) is not int or not 1 <= self.byte_length <= MAX_BYTES
                or type(self.media_type) is not str or self.media_type not in _MIME_IDS
                or type(self.policy_version) is not int or self.policy_version != 1):
            raise ValueError("media_blob_binding_invalid")


@dataclass(frozen=True)
class EncryptedMediaBlob:
    key_id: str = field(repr=False)
    payload_nonce: bytes = field(repr=False)
    ciphertext: bytes = field(repr=False)
    wrapped_dek: bytes = field(repr=False)
    wrap_nonce: bytes = field(repr=False)
    aad_version: int = field(default=1, repr=False)
    wrap_version: int = field(default=1, repr=False)
    envelope_version: int = field(default=1, repr=False)

    def __post_init__(self):
        if (not _valid_key_id(self.key_id)
                or type(self.payload_nonce) is not bytes or len(self.payload_nonce) != 12
                or type(self.wrap_nonce) is not bytes or len(self.wrap_nonce) != 12
                or type(self.ciphertext) is not bytes or not 17 <= len(self.ciphertext) <= MAX_BYTES+16
                or type(self.wrapped_dek) is not bytes or len(self.wrapped_dek) != 48
                or type(self.aad_version) is not int or self.aad_version != 1
                or type(self.envelope_version) is not int or self.envelope_version != 1
                or type(self.wrap_version) is not int or not 1 <= self.wrap_version <= MAX_WRAP_VERSION):
            raise ValueError("media_blob_envelope_invalid")


@dataclass(frozen=True, init=False)
class MediaKeyRing:
    """Immutable copy of at most eight purpose-specific media keys."""

    active_key_id: str = field(repr=False)
    _keys: Mapping[str, bytes] = field(repr=False)

    def __init__(self, active_key_id: str, keys: Mapping[str, bytes]):
        if not _valid_key_id(active_key_id) or not isinstance(keys, Mapping) or not 1 <= len(keys) <= MAX_KEYS:
            raise ValueError("media_keyring_invalid")
        copied = {}
        for name, key in keys.items():
            if not _valid_key_id(name) or type(key) is not bytes or len(key) != 32:
                raise ValueError("media_keyring_invalid")
            copied[name] = key
        if active_key_id not in copied or len(copied) != len(keys):
            raise ValueError("media_keyring_invalid")
        object.__setattr__(self, "active_key_id", active_key_id)
        object.__setattr__(self, "_keys", MappingProxyType(copied))

    def _key(self, key_id: str) -> bytes:
        key = self._keys.get(key_id)
        if key is None:
            raise BlobCryptoError("media_key_unavailable")
        return key


def _arguments(binding, keyring, envelope=None):
    if type(binding) is not MediaBlobBinding:
        raise ValueError("media_blob_binding_invalid")
    if type(keyring) is not MediaKeyRing:
        raise ValueError("media_keyring_invalid")
    if envelope is not None and type(envelope) is not EncryptedMediaBlob:
        raise ValueError("media_blob_envelope_invalid")


def _payload_aad(binding: MediaBlobBinding) -> bytes:
    # Fixed-size binary IDs/length/digest plus a one-byte type and uint32 policy.
    # No concatenation ambiguity, filename, display label or mutable state.
    return (_PAYLOAD_DOMAIN
        + b"".join(value.bytes for value in (
            binding.tenant_id, binding.account_id, binding.conversation_id, binding.upload_id, binding.blob_id))
        + binding.byte_length.to_bytes(8, "big") + bytes.fromhex(binding.sha256)
        + _MIME_IDS[binding.media_type] + binding.policy_version.to_bytes(4, "big"))


def _wrap_aad(binding, *, payload_nonce, key_id, wrap_version):
    encoded_id = key_id.encode("ascii")
    return (_WRAP_DOMAIN + _payload_aad(binding) + payload_nonce
        + len(encoded_id).to_bytes(1, "big") + encoded_id + wrap_version.to_bytes(8, "big"))


def _check_plaintext(binding, data):
    if (type(data) is not bytes or len(data) != binding.byte_length
            or not hmac.compare_digest(hashlib.sha256(data).hexdigest(), binding.sha256)):
        raise BlobCryptoError("media_blob_mismatch")


def seal_blob(binding: MediaBlobBinding, data: bytes, keyring: MediaKeyRing) -> EncryptedMediaBlob:
    """Encrypt exact declared original bytes; no caller-supplied nonce or DEK."""
    _arguments(binding, keyring)
    _check_plaintext(binding, data)
    dek = AESGCM.generate_key(bit_length=256)
    payload_nonce, wrap_nonce = os.urandom(12), os.urandom(12)
    ciphertext = AESGCM(dek).encrypt(payload_nonce, data, _payload_aad(binding))
    key_id = keyring.active_key_id
    wrapped_dek = AESGCM(keyring._key(key_id)).encrypt(wrap_nonce, dek,
        _wrap_aad(binding, payload_nonce=payload_nonce, key_id=key_id, wrap_version=1))
    return EncryptedMediaBlob(key_id, payload_nonce, ciphertext, wrapped_dek, wrap_nonce)


def _open_with_dek(binding, envelope, keyring):
    if len(envelope.ciphertext) != binding.byte_length+16:
        raise BlobCryptoError("media_blob_invalid")
    # Missing old keys are reported separately from authentication failure.
    kek = keyring._key(envelope.key_id)
    try:
        dek = AESGCM(kek).decrypt(envelope.wrap_nonce, envelope.wrapped_dek,
            _wrap_aad(binding, payload_nonce=envelope.payload_nonce,
                key_id=envelope.key_id, wrap_version=envelope.wrap_version))
        data = AESGCM(dek).decrypt(envelope.payload_nonce, envelope.ciphertext, _payload_aad(binding))
    except (InvalidTag, ValueError):
        raise BlobCryptoError("media_blob_invalid") from None
    if len(data) != binding.byte_length or not hmac.compare_digest(hashlib.sha256(data).hexdigest(), binding.sha256):
        raise BlobCryptoError("media_blob_invalid")
    return data, dek


def open_blob(binding: MediaBlobBinding, envelope: EncryptedMediaBlob, keyring: MediaKeyRing) -> bytes:
    """Authenticate/decrypt and independently verify original plaintext hash."""
    _arguments(binding, keyring, envelope)
    if type(envelope) is not EncryptedMediaBlob:
        raise ValueError("media_blob_envelope_invalid")
    data, _ = _open_with_dek(binding, envelope, keyring)
    return data


def rewrap_blob(binding: MediaBlobBinding, envelope: EncryptedMediaBlob,
                keyring: MediaKeyRing) -> EncryptedMediaBlob:
    """Validate old bytes before rewrapping the DEK; no SQL/CAS is performed.

    Retain old KEKs until every stored wrapper has been qualified separately.
    An unchanged active key is an authenticated no-op, not a new wrap version.
    """
    _arguments(binding, keyring, envelope)
    if type(envelope) is not EncryptedMediaBlob:
        raise ValueError("media_blob_envelope_invalid")
    data, dek = _open_with_dek(binding, envelope, keyring)
    del data
    if envelope.key_id == keyring.active_key_id:
        return envelope
    if envelope.wrap_version == MAX_WRAP_VERSION:
        raise BlobCryptoError("media_blob_invalid")
    version, key_id, nonce = envelope.wrap_version+1, keyring.active_key_id, os.urandom(12)
    wrapped_dek = AESGCM(keyring._key(key_id)).encrypt(nonce, dek,
        _wrap_aad(binding, payload_nonce=envelope.payload_nonce, key_id=key_id, wrap_version=version))
    return replace(envelope, key_id=key_id, wrap_nonce=nonce, wrapped_dek=wrapped_dek, wrap_version=version)
