# Private media encryption and upload tickets

Standalone implementation candidate,2026-10-18. The modules do not load a key
from the environment or disk and do not authenticate a request, reserve storage,
write a blob, attest a scan or enable a download. The durable quarantine0029
candidate and API orchestration require their own qualification.

`media_blob_crypto.py` uses the installed cryptography50.0.1 AESGCM interface,
also checked against its installed typed API and the
[official AEAD documentation](https://cryptography.io/en/latest/hazmat/primitives/aead/#cryptography.hazmat.primitives.ciphers.aead.AESGCM).
Each1..2097152-byte original gets an independent random256-bit DEK and random
12-byte payload nonce. A separate32-byte media KEK wraps the DEK with another
random12-byte nonce. Ciphertext includes the16-byte tag; the wrapped DEK is48
bytes. Clients cannot supply a nonce or DEK to the public encryption API.

The fixed payload AAD encoding is:

```
b"messenger-platform:media-blob:payload:v1\0"
+ tenant UUID bytes16 + account bytes16 + conversation bytes16
+ upload bytes16 + blob bytes16
+ original length uint64BE + original SHA256 bytes32
+ MIME byte (PNG01 / TXT02) + policy uint32BE1
```

The wrapping AAD is its separate `media-blob:dek-wrap:v1` domain, then the
entire payload AAD, payload nonce12, key-ID byte length uint8, ASCII key ID and
wrap version uint64BE. The supported envelope/AAD/policy version is1. Key IDs
match `[a-z0-9][a-z0-9_-]{0,31}`; wrap versions are positive signed64 values.
Unknown formats are rejected. Display filenames and mutable workflow states
never determine paths or enter this binary payload AAD.

`open_blob` verifies the wrapper and payload authentication, expected ciphertext
length and independently recomputed plaintext length/hash. `rewrap_blob` first
performs that full verification, then changes only the wrapped DEK, its nonce,
key ID and monotonic wrap version. Payload ciphertext and nonce stay unchanged.
Same-active-key rewrap is an authenticated no-op. Retain old KEKs until every
stored wrapper has actually been migrated and recovery-tested. Keeping a key
allows an old complete envelope to decrypt; database version/CAS must reject a
rollback to it. This module alone does not implement rotation operations or
prove that any stored object was rewrapped. Python bytes do not provide secure
zeroization or a hard process memory boundary.

`media_upload_tickets.py` derives a distinct AES256 key with HKDF-SHA256,
salt=None, info=`messenger-platform:media-upload-ticket:key:v1`. The token wire
format is `mu1.<key-id>.<canonical-unpadded-base64url(nonce12+ciphertext+tag)>`.
Its AAD is `messenger-platform:media-upload-ticket:v1\0`, key-ID byte length
uint8 and ASCII key ID. Exact21 canonical JSON fields bind all scope/object IDs,
original user/member/session/generations/authentication time/cookie hash,
registered ticket ID, declared identity and original five-minute intent expiry.
The registered ticket ID stays stable on replay; each encoding has a fresh AEAD
nonce. Payload<=2048bytes and token<=4096bytes, exact schema/canonical encoding
and finite server-supplied time are checked before claims escape. The API must
still validate original cookie authority, registered SQL nonce and current
scope; decrypting a ticket is not permission to read or write a blob.

`parse_media_keyring` accepts at most2048UTF8 bytes of explicit JSON:
`{"active_key_id":"media1","keys":{"media1":"<base64url32-byte-key>"}}`.
The placeholder is not a usable key. Each configured value must be a canonical
44-character padded base64url encoding of32bytes. Root fields/key names are
exact, duplicate names at any depth are rejected, and at most8 keys are copied
into an immutable ring. No default/generation/fallback or implicit I/O occurs.
Application wiring must load this configuration only for enabled media and must
exclude it from mail, generic jobs, child decoders, browser data and diagnostics.

## Evidence

| Profile | Actual result | Boundary |
|---|---|---|
| Blob crypto | `work/media-blob-crypto-focused-second.log`:197passed,0.44s | Real AESGCM independent binary-AAD/golden/decryption oracle; all scope and envelope tampering; valid-AEAD/wrong-plaintext digest;2MiB boundaries; rewrap/retirement/rollback semantics; private output and no implicit I/O |
| Upload tickets | `work/media-upload-tickets-focused-first.log`:172passed,0.44s | Independent wire/HKDF/AAD oracle, claims/purpose/canonical/nonce/expiry/key retirement and malformed bounds; no HTTP/SQL authority claim |
| Key configuration | `work/media-upload-configuration-focused-first.log`:92passed,0.24s | Strict early bounds, duplicate/schema/key-ID/base64/pad-bit handling, immutable/private ring and no implicit I/O |

The first blob profile completed195 cases but had4 setup/teardown errors for two
oversized parameter IDs: pytest's Windows environment value exceeded32767
characters. Root shortened those test IDs; crypto source was unchanged. The
failed log is retained. These focused results are separate from full1996 and
the raw-body125 profile, and do not prove durable blob recovery or scanner
readiness. Source/codec hashes and further integration gates are recorded in
[verification](verification.md).
