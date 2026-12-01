# Scanner authority0031: first contract

Source-only v3,2026-10-23. V2 adds mandatory claim lookup_only to close the
postdeadline lost-ACK acquisition hole; v3 fixes the domain lock prefix with
NOWAIT while retaining account-first serialization. This specifies the next implementation; it does not
qualify SQL, native execution, antivirus, restore or production. Media remains
default-off. DEV/TEST remain0028. Frozen0029/0030 SQL, migrations, catalogues and
checkers remain unchanged. The updater preflight stopped before starting a child
because available RAM was below6GiB; the AV gate remains closed.

## Scope and fixed limits

One worker holds one payload and runs one attempt at a time. The original turn
budget is30s, the database claim lease is45s, and cleanup has at most5s of separate
cleanup-only time. Cleanup cannot renew proof, capture or native work. Inspection
retains its existing≤5s limit; plaintext is immutable1..2097152bytes, MIME is
`image/png` or `text/plain`. No transaction spans decrypt, inspection, socket I/O
or waiting for a worker. Batch size is exactly1. Lifetime attempts per job are3.

This slice persists structural observations and AV **only**
`not_run/av_gate_closed`. It never calls AV, accepts a clean/infected assertion,
creates readiness provenance, makes an upload ready, increments its version,
publishes a feed event, enables download, or sends provider media. Those are
separate changes. `media_scan_jobs.state` stays `pending` while private scanner
states advance. Existing delete/expiry may change that old job to canceled/expired
and purge may remove its ciphertext. New sidecars tolerate that history.

## Prepaid canonical subledger

The exact old slots are1 `upload_descriptor`,2 `blob_descriptor`,3
`scan_job_descriptor`,4 `intent_receipt`,5 `byte_commit_receipt`,21
`terminal_fact`,22 `delete_receipt`,23 `physical_purge`. The old slot CHECK,
envelope producer, guard, verifier and dimensions are unchanged. Each old slot
has at most2048 canonical bytes. Old retained metadata M remains precisely the
sum of those old canonical envelopes; old reserved metadata remains65536−M.

0031 explicitly interprets that reserved value as **prepaid capacity**, including
new materialized scanner data C. It does not claim that reserved means unwritten
bytes or that the old retained dimension already includes C. New data is neither
free nor charged twice. No scanner transition reclassifies or releases escrow.
All65536bytes remain charged after retry, failure, delete, expiry and purge.

Assign twelve new virtual cells, outside `media_metadata_slots`: claims6..8,
structural9..11, AV12..14, projection15..17, in generation order. Each has a2048-byte maximum, hence
C≤24576. All eight old cells, including future terminal/delete/purge cells, need
at most16384. The complete reachable obligation is40960≤65536; the remaining
24576 stays unavailable: cells18..20,24 are future typed cells8192 and cells25..32
are disabled safety cells16384. No current RPC writes those future/safety cells or generic append
records. A cleanup-only structural record occupies its attempt's structural cell
and permanently prevents its normal observation pair. There is no result log,
attempt reset, compaction or deletion in this slice.

The new independent source audit reconstructs every old M and every new C
envelope, canonical length, scope, assigned cell, pair, projection and derived
control. It proves the full reachable bound, not merely M+C today. Controls are
wholly derived indexes/caches, contain no opaque user data and are not additional
canonical facts. Index/row/WAL overhead is a separately measured infrastructure
budget; this logical bound is not a PostgreSQL disk-size claim.

## Five tables and exact source shapes

All five tables are permanent, admin-owned, FORCE RLS, no direct scanner/runtime
access. All source rows are immutable and nondeletable. Only controls may update,
under a protected owner-only guard with deferred exact reconstruction. Source
tables have `envelope jsonb NOT NULL` and `canonical_bytes bigint NOT NULL`
with1..2048 and exact recomputation; no arbitrary JSON fields are accepted.

Common scope S means non-null UUID columns `tenant_id,account_id,conversation_id,
upload_id,job_id,blob_id`. Each table has the existing scoped upload FK and scoped
blob FK; `job_id` references old `media_scan_jobs(id)` and a deferred new guard
proves the exact job/upload/full scope. Old jobs have no suitable composite UNIQUE;
do not add one or invent an invalid composite FK. All UUIDs are nonnil.

| Table | Additional non-null columns and keys |
| --- | --- |
| `media_scan_controls` | S; PK(job_id), UNIQUE(upload_id); `last_generation smallint`0..3, `unsettled boolean`, `projection_pending boolean`, `terminal boolean`; nullable `retry_not_before_us bigint`. No envelope/byte columns: every value derives from retained facts. A control first appears atomically with claim1, hence committed generation≥1. |
| `media_scan_claims` | S; PK(job_id,generation); `generation smallint`1..3; `worker_id,request_id,lease_id uuid`; each request_id and lease_id globally UNIQUE; `secret_verifier bytea` exactly32bytes; `upload_version bigint`=2, `required_profile integer`=1, `byte_length bigint`1..2097152, `sha256 text` lowercase64hex, `media_type text` PNG/TXT; `claimed_at_us,deadline_us,quarantine_expires_us bigint`. deadline>claimed, deadline≤claimed+45000000 and≤quarantine expiry. |
| `media_scan_structural_results` | S; PK(job_id,generation) FK claim; `fact_id uuid` globally UNIQUE; `kind text` observation/cleanup_only; `code text`, `received_at_us bigint`, `request_sha256 text` lowercase64hex; nullable `policy,outcome text`. Normal: policy=m1-structural-v1, outcome structural_ok/rejected/unconfirmed and fixed compatible code. Cleanup: policy/outcome NULL, fixed cleanup code only. `fact_id` is observation_id for normal capture, finish_id for cleanup. UNIQUE(job_id,generation,fact_id). |
| `media_scan_antivirus_results` | S; PK(job_id,generation) FK claim; `observation_id uuid` globally UNIQUE and deferred composite FK(job_id,generation,observation_id)→structural(job_id,generation,fact_id); UNIQUE(job_id,generation,observation_id); `outcome text`=not_run, `code text`=av_gate_closed, `received_at_us bigint`, `request_sha256 text`. Exactly matches the normal structural pair's scope/time/digest; absent for cleanup_only. |
| `media_scan_projections` | S; PK(job_id,generation); composite FK(job_id,generation,observation_id) references exact AV pair; `projection_id uuid` globally UNIQUE; `disposition text` retry_wait/rejected_structure/failed_unconfirmed/superseded; `projected_at_us bigint`; nullable `retry_not_before_us bigint` present iff retry_wait. Immutable and one per pair. |

Generation is contiguous1..n with n≤3, with one claim per generation. A fresh
claim requires the previous claim settled, its pair projected or cleanup-only
retry derived, no terminal disposition, and its retry time reached. No next
attempt may overlap an unresolved claim or unprojected observation. Every result
is bound to its claim's immutable descriptor; it cannot describe another blob,
profile, version, length, hash, MIME, generation or scope. All epoch microseconds
are positive exact bigint, never float/bool/caller clocks. Result receipt times
are set by fresh server `clock_timestamp()` after lock waits, not supplied by SQL
caller. No original uploader session/member liveness is required: their retained
historical rows are valid after revocation.

## Canonical encoding and private Python types

All new envelopes use the existing `public.storage_canonical_json_v1`, version1,
with UUIDs in lowercase canonical hyphenated form, integer epoch microseconds,
lowercase64hex digests and closed field sets. No truncation/coercion occurs. Each
envelope has exactly `format_version,kind,tenant_id,account_id,conversation_id,
upload_id,job_id,blob_id,generation,data`; data is the row's typed source fields
excluding repeated scope/generation/envelope/canonical_bytes. Encode claim
`secret_verifier` as lowercase64hex, never the secret. Structural/AV data carry
the exact claim descriptor through the immutable claim reference and audit.

Python names: `ScanClaimRequest`, `ScanClaim`, `ScanEnvelope`, `ScanObservation`,
`ObservationRef`, `CaptureReceipt`, `ProjectionReceipt`, `PendingCapture`.
ClaimRequest contains tenant/account/job/worker/request/lease UUIDs and a private
random32-byte lease_secret generated internally before the first await. The SQL
verifier is SHA256(secret). UUID worker identity is correlation, not OS identity.
Claim contains S, those request fields, generation, descriptor, claimed/deadline/
quarantine/server_now epoch-us and the private secret; no capability is published
until claim COMMIT ACK. Exact UUID/int/bytes types are required. Private contexts
have fixed repr, no automatic JSON/vars/pickle/copy; never log a secret or SQL
parameters. No constructor from caller JSON/DB rows can mint a physical claim.

ScanEnvelope contains the exact claim identity and existing bounded validated
`MediaBlobBinding`/`EncryptedMediaBlob`; ciphertext length=D+16, payload nonce12,
wrapped DEK48, wrap nonce12, AAD version1. It closes SQL before returning. Native
children receive only exact bytes/MIME and no DB credential/claim secret/keyring.

ScanObservation contains observation_id UUID, exact immutable claim identity and:

```text
structural = {policy:'m1-structural-v1',
              outcome:'structural_ok'|'rejected'|'unconfirmed',
              code:closed_existing_inspector_code,
              media_type:'image/png'|'text/plain',byte_length:D,sha256:H}
antivirus  = {outcome:'not_run',code:'av_gate_closed',byte_length:D,sha256:H}
```

Do not persist the inspector's detail map, image/text content, filenames, paths,
stderr, AV replies, signature names or arbitrary diagnostics. `structural_ok`
requires code structural_ok; rejected codes are the existing policy rejection
codes; unconfirmed codes are existing decoder/process/timeout/platform failures.
Keep their explicit frozen allowlist in the new authority implementation; do not
accept arbitrary strings or prefix matching. Descriptor fields must match claim.

Exact rejected codes: file_size, media_type_not_allowed, png_decoded_bound,
png_zlib_trailing, png_scanline_length, png_filter, png_zlib_truncated,
png_zlib_invalid, png_signature, png_chunk_count, png_chunk_truncated,
png_chunk_name, png_crc, png_chunk_not_allowed, png_ihdr_order, png_ihdr,
png_dimensions, png_color_depth, png_methods, png_palette_order,
png_palette_length, png_transparency_order, png_transparency, png_palette_missing,
png_iend, png_trailing_bytes, png_iend_missing, png_decoder_mismatch,
png_palette_index, png_animated, png_pillow_rejected, txt_invalid_utf8,
txt_bom_not_allowed, txt_control, txt_bidi_control. Exact unconfirmed codes:
inspection_internal, decoder_unavailable, decoder_version, inspection_cancelled,
inspection_timeout, inspection_pipe, inspection_exit, inspection_platform_unverified,
inspection_process, inspection_output. Containment failure is not a result code.

`request_sha256` hashes canonical version1 `{kind:'capture',claim_request_id,
lease_id,secret_verifier,generation,job_id,observation_id,structural,antivirus}`.
SQL recomputes it; capture receipt's server time is not in this pre-ACK request
digest. A normal pair shares observation_id/time/request digest. PendingCapture
keeps only claim identity, immutable observation/digest and original monotonic
deadline, maximum one/process; no payload/envelope/key material.

Cleanup request digest is computed by SQL from canonical version1
`{kind:'finish',claim_request_id,lease_id,secret_verifier,generation,job_id,
finish_id,completion_code}`. It is not caller-supplied or renewed on replay.

## Seven RPCs and store methods

The separate NOLOGIN/NOINHERIT `messenger_media_scanner` principal gets EXECUTE on
exactly these seven functions, no table/column/sequence/default/foreign/parameter
capabilities, CREATE, role membership, upload, purge, death/reap or provider send.
It is a trusted cross-tenant service principal; assignments limit scheduler work,
not independent tenant authentication. Exact private lease capability additionally
protects envelope/capture/finish. SQL functions are storage-owner SECURITY DEFINER,
fixed `pg_catalog` search_path and fully qualified objects; helpers owner-only.
Old four restricted restore roles stay four; scanner is separately audited.

All IDs below are uuid; generation bigint; cursor time timestamptz; maximum integer;
secret bytea; codes/purpose/digest text; result bodies jsonb. All return jsonb except
the one-row bounded binary envelope. Fixed errors disclose no params or SQL text.

| RPC / corresponding store method | Arguments and contract |
| --- | --- |
| `media_scan_discover` / discover | tenant_uuid,account_uuid,purpose,after_created_at,after_job_uuid,maximum. purpose claim/project, maximum=1; cursor both NULL or both present. Ordered(created_at,id), explicit account scope. Returns one metadata candidate, never token/bytes; project discovery takes priority. |
| `media_scan_claim` / claim | tenant_uuid,account_uuid,job_uuid,worker_uuid,request_uuid,lease_uuid,lease_secret,lookup_only boolean. lookup_only is mandatory/non-NULL; true returns exact matching historical claim or absent and never creates/increments, including recovery after original deadline. False allows acquisition/replay. Exact request+worker+lease+secret replay returns original claim, including expired/nonadmissible historical receipt; changed bindings conflict. Fresh claim requires private authority predicate and enough≥35000000us remaining quarantine, fixes≤45s deadline, and consumes exactly one generation. No native work before COMMIT ACK. |
| `media_scan_read_envelope` / read_envelope | tenant_uuid,account_uuid,job_uuid,worker_uuid,lease_uuid,lease_secret,lease_generation. One row: S,upload_version,required_profile,byte_length,sha256,media_type,ciphertext,payload_nonce,wrapped_dek,wrap_nonce,key_id,aad_version,wrap_version,deadline_us,server_now_us. Strong current predicate, exact private capability, original deadline. |
| `media_scan_find_observation` / find_observation | tenant_uuid,account_uuid,job_uuid,lease_generation,observation_uuid,request_sha256. Returns exact persisted normal pair/reference plus optional projection, or absent. Metadata only, no capability; valid for historical/cold recovery. Digest mismatch is conflict. Never creates/rescans/settles absent work. |
| `media_scan_capture` / capture | tenant_uuid,account_uuid,job_uuid,worker_uuid,lease_uuid,lease_secret,lease_generation,observation_uuid,request_sha256,structural_result,antivirus_result. Exact same pair replay precedes live predicate and returns original receipt. Absent pair requires unsettled exact current claim/private cap, fresh deadline and current immutable live object. Inserts pair atomically and settles the logical permit only after all worker-owned native I/O finished. |
| `media_scan_finish` / finish_cleanup | tenant_uuid,account_uuid,job_uuid,worker_uuid,lease_uuid,lease_secret,lease_generation,finish_uuid,completion_code. Historical exact cleanup_only settlement, no verdict/AV/project. Codes attempt_deadline/attempt_cancelled/object_superseded/envelope_unavailable. Exact replay allowed after deadline/revoke/delete/purge. A normal pair already present returns already_settled, never overwrites it. Unknown physical cleanup cannot call successful finish. |
| `media_scan_project` / project | tenant_uuid,account_uuid,job_uuid,lease_generation,observation_uuid,request_sha256. Only exact sealed normal pair. No claim secret/native permission returned. Separate short transaction, immutable receipt; replay returns same receipt without new time/deadline/work. |

Fresh authority means exact31 guard/current operational database identity;
account still present and not deleting/deleted; exact job scope and profile1;
old job pending; upload quarantined/version2, no terminal/delete; payload and scan
deadlines still future; ciphertext/wrapper present and bound to the claim. It
does not require a currently paid subscription or original user's active session
for already-funded cleanup/inspection. Claim cannot infer eligibility from old
pending alone. A restored snapshot is historical and not operational scanner
readiness: startup must explicitly establish the current0030 domain gate.

Lock order for every RPC: existing account `FOR NO KEY UPDATE`, then the single
scanner permit advisory-xact mutex `(1836280113,31)`, then the0030 domain singleton
`FOR SHARE NOWAIT`, retained until transaction end, then existing
upload→blob→job→receive-control/original-session order where those rows are needed,
then new control→claim→structural→AV→projection. Never lock another account while
holding the global mutex, nor acquire account after it. Old commands never take
this new mutex. Frozen0030 paths take domain before account, so waiting behind a
queued domain writer under the account lock could deadlock an existing reader
that needs that account. NOWAIT returns fixed retryable `media_scan_domain_busy`
with SQLSTATE55P03; it never waits for domain under account. Operational identity
is checked later from the retained row without another lock wait. Historical
replay/finish/project retain the row but do not require active/current identity.
No scanner command touches old usage, allocation, slots or ledger.

The common mutex serializes **global logical unsettled permits≤2**, additionally
≤1 per account. Count the indexed derived `unsettled` controls under this mutex;
all mutating paths update/reconstruct them in the same transaction. No per-worker
UUID count or unsynchronized per-account COUNT is a global bound. These are SQL
logical permits, not a physical clamd/CPU/RAM bound. An expiry alone never frees
one. Current inspector limit2 is per process, not deployment-global. CVD closed
means no clamd work here; later AV needs its own owned-daemon admission contract.

## Projection, retry and settlement

Project derives `superseded` if the old object/job is terminal, purged, expired or
no longer matches. Otherwise structural rejected gives `rejected_structure`.
All other closed-AV observations give retry_wait only when generation<3 and a
retry fits before quarantine expiry; otherwise failed_unconfirmed. Retry time is
capture received_at+30s for generation1 or+60s for generation2, never projection
retry time. No clean disposition exists. Each disposition is private bookkeeping,
not an old job terminal transition or upload/public state. Projection failure or
503 leaves the pair intact; recovery projects that pair without decrypt/rescan.

Cleanup-only settlement derives retry from its original received_at+30/60s when
generation<3, code is not object_superseded and that time precedes the claim's
immutable quarantine_expires_us; otherwise it derives terminal private failure/
supersession. This cache uses retained facts, never current wall clock or changing
old parent state. It has no projection row and no observation verdict. Fresh
claim always rechecks current old eligibility and original persisted retry time.
An unknown native child cleanup leaves the permit unsettled and worker poisoned.
A crash before settlement remains stuck fail-closed; automatic cold death proof
or takeover is not included. Observed absence, TTL, socket close and worker UUID
are not process-exit proof. Normal capture requires child settled/socket closed;
it does not assert that a remote daemon finished native work.

Claim/capture/project lost ACK retains the original exact nonce/body/capability;
no new attempt is minted to resolve uncertainty. In the original30s budget exact
lookup/replay is allowed. After that deadline pending capture recovery is lookup
only: persisted pair may project, absent pair may not be recaptured with a new
turn deadline. The physically settled owner may finish_cleanup, then a later due
generation≤3 may run; cold absence alone cannot settle it. Exact claim replay
after deadline returns history with no serving/admission right. Lost claim ACK
recovery after the original deadline calls claim with lookup_only=true; an absent
nonce is not permission to create work or spend a new generation in recovery.

Adapters use one short READ COMMITTED transaction per RPC, SQL statement≤2s and
lock≤1s bounded also by remaining original time. Capability/receipt publication
occurs only after context exit COMMIT ACK. Cancellation/rollback tasks settle
before returning or pool reuse; failure discards the connection. Cleanup is
shielded/settled under its original cleanup budget and never grants proof time.

## Required qualification before integration

New0031 needs its own migration, independent literal catalogue/source audit,
explicit startup branch and restore dispatch. Old exact28/29/30 paths remain
unchanged and reject incompatible heads. Catalogue checks include the fifth
principal separately, all raw/effective ACLs, immutable/deferred guards and
original full canonical/source checks. Snapshot restore keeps historical expired,
revoked and unsettled facts without asserting liveness/readiness.

Acceptance must cover real encrypted upload→claim ACK→closed SQL→actual retained
Windows inspector→not_run capture→projection; two workers racing, both logical
caps, max3, lost ACK at every commit, stale/privatecap mismatch, postwait expiry,
delete/purge/revocation races, immutable exact replay, cleanup-only, crash-stuck,
503 without rescan and all future prepaid obligations. Genuine AV, native daemon
resources, ready/download and production remain unqualified by this contract.
