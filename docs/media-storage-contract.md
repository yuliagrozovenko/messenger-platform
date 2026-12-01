# Media quarantine0029: source contract

Implementation candidate; not yet migrated or runtime-qualified. This is the
durable quarantine portion of M1. There is no ready, scanner-claim/proof,
payload-read or download capability. Existing0028 functions remain unchanged.

All RPCs return JSONB and use named parameters. UUID scope arguments always
precede the actor. Actor is an exact JSON object with keys `user_id`,
`session_id`, `membership_id`, `membership_generation`, `mfa_generation`,
`recovery_generation`, `authenticated_at_us`, `cookie_hash`. IDs use canonical
UUID strings; generations are signed64 integers (membership positive, others
nonnegative), authenticated time is a nonnegative epoch-microsecond integer,
cookie_hash is64 lowercase hex. Cookie hash is protected control information;
it never enters retained canonical metadata, logs or an HTTP response.
SQL checks current membership/scope; the API must additionally authenticate the
actual cookie/CSRF/origin and repeat its original MediaActor checks after waits.
Passing an actor object is not proof of cookie authentication.
Every non-NULL response timestamp is serialized explicitly in UTC as ISO8601
with six fractional digits and `+00:00`, including frozen command and live lease
responses. Session TimeZone/DateStyle cannot alter replay JSON timestamp strings.

## Runtime RPCs

* `media_intent_create(tenant_uuid uuid, account_uuid uuid, conversation_uuid uuid,
  actor jsonb, upload_uuid uuid, blob_uuid uuid, ticket_uuid uuid,
  idempotency_key text, request_hash text, declared_bytes bigint,
  plaintext_sha256 text, declared_mime text, display_filename text)`.
  API generates the three UUIDs once. Returns the immutable original IDs,
  ticket_id, scope, declared identity, intent/payload deadlines, state/version and
  frozen command response. Same actor/key/hash replays original IDs without extending time.
  `ticket_id` is a registered nonce for the API's purpose-bound AEAD ticket,
  not a standalone bearer token or an AEAD cryptographic IV. Lost intent replay
  can reissue the same claims using a fresh AEAD IV.
* `media_receive_claim(tenant_uuid uuid, account_uuid uuid, conversation_uuid uuid,
  actor jsonb, upload_uuid uuid, ticket_uuid uuid, lease_uuid uuid)`.
  Returns lease_id/generation/deadline plus immutable upload/blob identity.
  The same live lease UUID replays; another active lease conflicts. At most two
  held receive leases per original session globally across workspaces. Held
  expired leases consume this control bound until exact controller release after
  actual receive completion. Clock expiry never proves physical cleanup.
* `media_receive_release(tenant_uuid uuid, account_uuid uuid,
  conversation_uuid uuid, actor jsonb, upload_uuid uuid, lease_uuid uuid,
  lease_generation bigint)` closes only that exact receive generation; replay
  is free. This is internal cleanup with the exact persisted historical actor,
  allowed after session/member revocation. It has no public HTTP route, grants
  no fresh authority and writes no command metadata. API invokes it only after
  actual physical receive completion in a bounded SQL phase. It neither deletes
  payload nor frees the upload reservation.
* `media_bytes_commit(tenant_uuid uuid, account_uuid uuid, conversation_uuid uuid,
  actor jsonb, upload_uuid uuid, lease_uuid uuid, lease_generation bigint,
  plaintext_bytes bigint, plaintext_sha256 text, ciphertext bytea,
  payload_nonce bytea, wrapped_dek bytea, wrap_nonce bytea, key_id text,
  aad_version integer, wrap_version bigint)` atomically stores one encrypted
  blob, one required-profile1 scan job, commit metadata and exact conversion.
  Ciphertext is D+16, nonces12 bytes, wrapped DEK48 bytes; key_id matches
  `[a-z0-9][a-z0-9_-]{0,31}`, aad_version1, wrap_version positive signed64. No SQL phase
  spans receive/encryption/native I/O. Exact replay returns existing IDs and
  ignores replacement encryption only after immutable length/hash/actor binding
  agrees; no committed blob can be overwritten.
* `media_metadata_get(tenant_uuid uuid, account_uuid uuid,
  conversation_uuid uuid, actor jsonb, upload_uuid uuid)` returns safe metadata,
  state/version/deadlines and original-uploader flag. No cookie hash, registered
  ticket nonce, ciphertext, wrapper, lease token or private scanner output.
* `media_metadata_list(tenant_uuid uuid, account_uuid uuid,
  conversation_uuid uuid, actor jsonb, before_created_at timestamptz,
  before_upload_uuid uuid, maximum integer)` returns at most100 safe items in
  descending `(created_at,id)` order. Both cursor fields are NULL together or
  both supplied; API encrypts/binds its public cursor to original scope.
* `media_delete(tenant_uuid uuid, account_uuid uuid, conversation_uuid uuid,
  actor jsonb, upload_uuid uuid, expected_version bigint,
  idempotency_key text, request_hash text)` permits current original uploader
  (same user/member ID and current inbox:write) or current inbox manager. Regained
  current access may delete an old upload; it cannot reuse that upload's old
  ticket. First explicit
  delete has one immutable actor-bound command receipt even after expiry; exact
  replay consumes no slot. It hides content and fences receive/job state, but
  stored bytes remain charged until physical purge.

Readonly replay RPCs, called under current account/conversation/IAM authority
BEFORE stream/usage preparation: `media_intent_replay(scope3,actor,key,hash)`,
`media_commit_replay(scope3,actor,upload,D,sha)` and
`media_delete_replay(scope3,actor,upload,expected_version,key,hash)`. They return
SQL NULL before the corresponding command exists and its exact immutable response
afterward; conflicting original bindings return409. Commit replay after expiry,
delete or purge reads no ciphertext and cannot resurrect the object. A different
command after the first delete conflicts and writes no additional receipt.

`media_scope_resolve(tenant_uuid,actor,upload_uuid)` returns only account_id and
conversation_id, or NULL for a foreign/unknown/currently inaccessible object.
It checks current member/user/generation/role/account scope and account status
before disclosure. API first authenticates cookie, then captures original actor
for the resolved conversation afresh and rejects changed identity. Resolver is
not cookie authentication and returns no filename/ticket/ciphertext/control.

The API owns current authority, RT stream preparation/reload/audit and final
deferred-flush authority checks around these calls. All SQL mutations take the
account mutex themselves as a final scope/serialization boundary. API must
acquire account/conversation/IAM/stream locks before any late usage lock.

## Maintenance-only RPCs

`media_expire_account(tenant_uuid uuid, account_uuid uuid, maximum integer)` and
`media_purge_account(tenant_uuid uuid, account_uuid uuid, maximum integer)` select
at most100 scoped uploads and return bounded IDs/counts. They require the separate
initially NOLOGIN `messenger_media_maintenance` principal's EXECUTE capability,
never runtime membership. Separate explicit project provisioning may enable its
LOGIN afterward; the function owner always stays NOLOGIN. Expiry releases
uncommitted declared payload exactly once; committed
payload expiry only hides/fences it. Purge physically NULLs ciphertext and wrapper
in the same transaction as its one retained-byte release. Repeated purge is zero.
Neither RPC depends on active billing or requires a tenant GUC supplied by jobs.
Expiry/delete/purge never close a held receive merely because its lease expired
or the upload became terminal. Its counter remains until actual controller
completion and exact historical release. Verified dead-process ownership/reap
and a narrow trusted reaper capability are a required remaining lifecycle gate;
there is no clock-based substitute or such reaper capability in0029.

Account cleanup locks the account, all selected upload/blob/job/control rows and
all distinct original session counters in UUID order BEFORE old Inbox/media
usage locks. No later session/account/IAM/stream discovery is allowed. Root's
future maintenance worker must prepare bounded RT invalidation for the exact
selected conversation set before invoking visible cleanup; SQL returns bounded
changed upload/conversation IDs and never writes feeds itself. Worker scheduling,
RT orchestration and verified process reaping are not established by this DDL.

Maintenance candidate queries use SQL aliases distinct from PL/pgSQL local
records under `#variable_conflict use_variable`. Qualification must prove a
nonempty eligible blob is selected and physically purged, not just that calling
the maintenance RPC returns successfully with an empty result.

## Models, budgets and invariants

`media_uploads`, `media_blobs`, `media_scan_jobs`, `media_metadata_slots`,
`media_storage_admissions`, `media_storage_allocations`,
`media_storage_measurements`, `media_source_usage`, `media_tenant_usage`, `media_account_usage`,
`media_receive_controls`, `media_receive_sessions` are admin-owned FORCE-RLS
relations. Runtime has zero table/column rights, including no ciphertext SELECT.
The existing storage NOLOGIN owner receives exact fixed grants and owns the new
sealed functions; no caller inherits it. Session receive control is global,
owner-only and tied to an immutable user/session tuple.

New intent: PNG/TXT1..2097152 bytes, active/trialing current finite billing period,
locked combined cap `old Inbox retained + four media dimensions + D+65536`.
Lifetime upload/job ceiling10000/workspace; uncommitted intent ceiling100/workspace
and20/account. Intent expiry5min, receive<=15s, payload deadline7days after intent
creation, quarantine scan deadline<=1h after byte commit, replay at least7days.
Conversion and cleanup remain possible suspended/over-cap. Clock passage itself
does not silently rewrite meters or release materialized counters.

Metadata:32 reserved2048-byte cells=65536; only slots1..24 have typed producers.
0029 writes slots1/2/3/4/5/21/22/23 only; scanner0030 owns the later finite slots.
Slots25..32 are disabled safety capacity. Canonical bytes use a media-specific
typed envelope and exact SQL encoder; cookie hashes/tokens/ciphertext are absent.
Each source row independently reconstructs per-upload dimensions. Source shadows
and charged allocations have separate mutation paths and deferred CURRENT equality
at object/tenant/session/account boundaries; no corpus SUM on an HTTP command.

No metadata compaction in this first vertical: tombstones/receipts remain under
the lifetime10000 bound. First delete after expiry is allowed once, so its future
headroom and disabled safety reserve can remain charged indefinitely. This is an
explicit initial limitation, not an expiry release or production capacity claim.
0029 conservatively leaves every metadata byte reserved or retained: the two
dimensions sum to65536 per object. It has no closure/settlement producer; future
scanner/settlement implementation must prove reachability before releasing unused
cells and can never grow an old admission beyond its original budget.

SQL proves ciphertext length/identity, not successful decryption or native scan.
Root must qualify authentic encrypted sample recovery, key/AAD binding, concurrent
Inbox-vs-upload cap, cross-tenant same-session receive limit, stale lease/actor,
direct SQL/ACL/default-role adversaries, repeated physical purge and nonempty
encrypted restore before applying/enabling this revision. All such evidence is
pending until separately recorded.

The SQL functions cannot attest that an API caller actually awaited physical
cleanup: this is a trusted-controller lifecycle boundary, independently tested
by root. The fail-closed counters prevent automatic clock-based over-admission,
but complete cross-process physical recovery is unqualified until the explicit
reaper gate above passes. No quarantine/M1 production readiness is claimed.
