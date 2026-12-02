# Private quarantine upload API candidate

Inbox exposes **Quarantined files** on a conversation when the API advertises
`media_uploads_available`. The panel reserves an upload, streams the original
PNG or TXT bytes, lists scoped metadata and confirms removal. It keeps the file,
idempotency key and accepted upload ticket in memory for a retry. The ordinary
startup still defaults to quarantine uploads disabled.

Source implementation with **default-off local wiring and partial qualification**. This document records the
candidate `media_uploads.py` orchestration around0029 sealed storage RPCs. It
does not claim an enabled development route, scanner execution,
ready object, native antivirus evidence or download support. Root owns actual
PostgreSQL, preservation, recovery and runtime checks. `MEDIA_UPLOADS_ENABLED=1`
registers routes and the exact binary bypass together, only in development/test.
The default is off. Enabled startup requires
a separate identity connection, a valid dedicated media keyring and strict
schema0029/runtime-role checks before serving. Other child processes do not
receive this keyring or flag. Successful cleanup drains before engines are disposed;
unfinished owned work fails lifespan shutdown and protects the engines it may use.

The combined wiring/orchestration/middleware profile passed169 checks in3.97s,
including a complete ASGI2.3 application denial before any body receive or SQL.
The real limited PostgreSQL login separately passed the old and new startup
guards on the owned0029 clone. Fresh migration/runtime regressions passed26
checks in131.34s. Genuine cookie/MFA HTTPX/full ASGI2.3 requests against
restricted PostgreSQL passed:
3upload cases in18.81s, then5upload/concurrency cases in28.63s after the parent
lock repair described below. These are in-process app requests. A subsequent
real Uvicorn/h11/TCP profile passed2cases in17.78s: actual100before >64KiB body,
stored AEAD decrypt, committed replay and authority denials with complete final
responses before any body was sent, plus normal graceful child shutdown/reap.
See `media-upload-tcp-plan.md`; extended transport qualification remains open.

Subsequent separate real TCP profiles passed1EOF/retry case in10.40s and
3framing cases/12wire variants in25.42s. An observed generation1 held lease
released after client EOF before its DB deadline; the original ticket committed
once in generation2. The framing profile sends original headers directly and
distinguishes API422/413 from parser400, plus identical-CL normalization before
bodyless202 replay. These newer profiles explicitly include revision in all95
table fingerprints. They do not qualify partial-body disconnect, in-flight
shutdown, proxies, RSS or dead-process recovery.

A further normal host-stop case with a held zero-body upload passed1case in
13.48s. The client stayed open through complete application408 and server EOF;
after child reap, exact lease/gen1 was idle before its DB deadline, counters0,
original reservation intact and no blob/job. Public audits include all95tables.
The2s application idle policy precedes Uvicorn's3s grace. This does not qualify
forced request cancellation or prove that task.cancel was never invoked.

Later profiles directly qualified actual Uvicorn grace cancellation
(1case/13.55s after the lifecycle repair) and proper-prefix client EOF
(1case/12.28s). The latter transparently witnessed4096 actual bytes returned
through ASGI and the next pending intake task before client close, then actual
http.disconnect from that same task/epoch without cancellation. Exact lease
released before its original deadline, reservation remained intact, and the
original ticket produced one generation2 blob/job with actual decrypt. Fresh
public audits include95tables/revision. Twenty pure observer checks passed2.55s;
instrumentation failures preserve original events and exceptions. These narrow
profiles leave other wire/proxy faults, RSS and dead-process recovery open.

Actual SQLAlchemy native UUID values are normalized by `MediaActor` to exact
standard-library UUIDs before crossing I/O. Their integer identities are
preserved; strict ticket/blob constructors remain unchanged. The resulting
64UUID and169API/wiring/raw checks passed233 cases in4.10s. This fixes a real
driver boundary that the original standard-UUID seams did not exercise.

Metadata and listing retain `inbox:read` permission, but request the parent
write mutex before taking IAM locks. Their sealed RPCs already require that
mutex. Two concurrent SHARE holders previously upgraded inside SQL and
deadlocked; an actual PostgreSQL overlap regression first reproduced two503s,
then passed with both200 and all94application-table hashes unchanged; schema0029
was validated separately at startup. The explicit
`parent_write` option is strict Boolean and defaults to the previous behavior;
other capture/resolver phases and all frozen SQL functions remain unchanged.

`MediaUploadService(MediaKeyRing(...))` receives an explicitly supplied dedicated
media keyring. It reads no environment or credentials itself. `router()` checks
`request.app.state.media_upload_service`; absent/invalid service returns404
before body parsing. No `Depends(authenticate)`/long-lived `Auth` spans upload
I/O. Existing shared `media_auth` provides short cookie/MFA/current membership
and account authority scopes and final deferred-flush checks.

| Candidate route | Request and result |
|---|---|
| `POST /v1/media/uploads` | JSON `conversation_id`, `byte_length`, `sha256`, `media_type`, `display_filename`; required `Idempotency-Key`;201 safe immutable intent metadata plus encrypted `upload_ticket` |
| `PUT /v1/media/uploads/{id}/content` | Exact canonical raw route, cookie/origin/CSRF and `X-Media-Upload-Ticket`, raw octet stream;202 safe quarantined commit metadata |
| `GET /v1/media/{id}` | Current cookie and workspace, protected scope discovery then fresh original actor; safe metadata, unknown/foreign/deleted404 |
| `GET /v1/conversations/{id}/media` | Current read scope, `limit` default50/max100 and optional encrypted `cursor`; safe items and finite `next_cursor` |
| `DELETE /v1/media/{id}` | JSON `expected_version`, required `Idempotency-Key`; current original uploader/current manager policy is checked in SQL; CAS deletion receipt, no physical byte release |

All successful responses are `Cache-Control: no-store`. There is no upload URL,
blob URL, ciphertext, registered ticket nonce, wrapper, key identifier, receive
lease, scanner result or download endpoint in the public projection. Authorized
private filename/hash remain safe metadata. Deletion hides/fences the object;
encrypted physical bytes remain occupied until separate sealed maintenance.

The reserve schema allows only exact canonical conversation UUID, strict integer
length1..2,097,152,64 lowercase SHA-256 hex, `image/png`/`text/plain`, and a
nonempty display filename≤256UTF-8bytes. Cc/Cf Unicode characters, NUL and both
path separators are rejected. The filename is private display metadata, never
a filesystem path or served download filename. This API does not inspect MIME
or prove that encrypted bytes match the claimed PNG/TXT structure.

JSON has exact keys; duplicate object members, nonfinite constants, unknown
properties and type coercion are rejected with a fixed error. The existing
global64KiB JSON body collector remains enabled for these JSON routes.
Idempotency headers are unique,1..64 visible ASCII
characters. Request hashes bind action, workspace/account/conversation/object,
current original user/member/generation and exact body. No ticket/cookie or raw
payload enters a command receipt, audit metadata or SSE event.

## Original authority and protected discovery

Each operation captures a server `MediaActor`; storage RPC actor JSON uses only
the exact eight documented control fields. SQL actor parameters are not cookie
authentication. Before metadata/delete scope discovery, a≤2s phase validates
cookie/origin/workspace and current membership, then calls narrow readonly
`media_scope_resolve(tenant_uuid, actor, upload_uuid)`. This returns only scoped
account/conversation IDs after current membership/generation/account filters.
The phase closes before `capture_media_actor` acquires ordered parent/IAM locks.
The freshly captured actor must match the initial exact identity tuple, so a
session/member switch between discovery and capture cannot reauthorize an old
operation. Runtime never SELECTs protected media tables directly.

Reserve and delete call their readonly replay RPC before `prepare_stream`.
Exact replay has no stream creation, audit row, metadata admission or refresh.
For a new visible transition, account/conversation/IAM locks already exist;
shared stream preparation precedes any SQL storage/usage lock. The sealed RPC,
one audit action and existing fixed `list/thread` reload share one transaction.
Final cookie/member/account authority and fresh DB clock run after deferred
guards and waits, immediately before commit. SSE contains only the existing
fixed reload mask and has no media identity, filename, digest or ticket.

Intent and byte-commit responses are frozen SQL command snapshots. Lost intent
replay returns the original IDs/deadlines and may reissue the same registered
ticket claims using a fresh AEAD nonce. Once its original deadline has passed,
`upload_ticket` is null; replay does not renew an intent, lease or reservation.
Current state is obtained separately through metadata/listing. A frozen
reserved snapshot is not evidence that the current object is still uploadable.

## PUT receive, encryption and cancellation ownership

The binary bypass predicate is deliberately exact: HTTP `PUT`, lowercase
canonical UUID, ASCII `raw_path` equal to decoded `path`, empty query and no
root-path prefix, matching `/v1/media/uploads/{id}/content` exactly. Percent
encoding, uppercase UUID, trailing suffix/slash, query and alternate methods
must not bypass the existing JSON64KiB collector. The predicate is connected
only with the explicit local feature flag; actual server transport qualification
remains separate from the complete ASGI stack tests.

1. Decode the bounded upload AEAD ticket, capture current cookie `inbox:write`
   authority, and compare the entire original tenant/account/conversation/user/
   session/member/generation/factor/authentication-time/cookie tuple. Ticket
   object identity, length/hash/type and original finite deadline remain fixed.
2. Validate octet-stream framing before any receive. Readonly commit replay in
   a short SQL scope permits a lost-ACK retry without reading or re-encrypting.
3. Acquire a local fail-fast process permit before durable receive claim. This
   prevents pool-full concurrent requests from creating an unbounded cleanup
   queue. One shared pool bounds8 uploads/process,2/global user,2/global session,
   4/workspace and32MiB logical two-copy intake reservation. This is not a full
   RSS limit or the future128MiB combined scanner/storage process budget.
4. Under another short original-authority scope, recheck commit replay, claim a
   new server lease UUID/generation and commit after fresh deadline/authority.
   The local monotonic≤15s deadline includes this claim wait and is reduced
   against the returned SQL lease deadline; it is never restarted afterward.
5. Close all SQL scopes, then read exactly the declared body and digest using
   the bounded raw helper. Encrypt the exact immutable result with a random
   object DEK/AES-256-GCM outside SQL. No scanner or clean promotion occurs.
6. Re-enter current ordered authority, check replay before stream preparation,
   atomically commit blob/job/receipt/meter conversion through
   `media_bytes_commit`, append the one audit/reload, flush deferred checks and
   repeat original identity/deadline before commit. Retain the process permit
   through this transaction. The entire claim and final SQL scopes, including
   pool/parent locks, deferred/identity waits and the COMMIT await, are wrapped
   by the remaining **original monotonic deadline**, outside the ordinary2s
   authority-scope timer. After the latest domain/feed wait, sample fresh DB
   `clock_timestamp()` and floor the remaining monotonic time to microseconds;
   the final gate receives `min(SQL lease, fresh DB time + remaining budget)`.
   Its later authority/deferred waits must pass that fixed deadline. No wait
   starts a fresh15s interval. Expiry of this outer budget returns fixed408;
   the separate shorter authority timeout remains503. Exact immutable replay
   cannot overwrite ciphertext.
7. Failure/cancellation transfers ownership of that permit to one controller.
   It waits for actual outstanding receive completion without re-cancel/retry
   or a new body task. Only then does a separate≤2s SQL cleanup phase release
   the exact historical actor/scope/lease UUID/generation and close the local
   context. This narrow release requires no current membership, changes no
   payload/reservation and exposes no public endpoint. It can run after revoke.

If a receive suppresses cancellation indefinitely, its local slot, controller
and durable held receive lease remain occupied. The controller count is bounded
by local permits, has no waiter queue and logs no exception text. SQL cleanup
failure increments `cleanup_failures`; process health/supervision must surface
this. Clock passage, a new claim, deletion, expiry and purge must not release a
held receive counter. A separate trusted dead-process reap/recovery lifecycle
must prove physical completion before reconciling a stranded durable lease; that
gate is not implemented/qualified by this API source. The
bounded `drain_cleanup()` observes shutdown progress and does not cancel a
physical receive. Each content attempt owns a distinct completion future before
its first await, including identity capture. Its synchronous final handoff
registers cleanup or closes its permit before resolving/removing that future.
Shutdown first calls service-local `begin_shutdown()`, fencing new attempts and
rechecking after authority waits before admission/claim/body. Other app instances
sharing process admission remain independent. A fresh union of owner futures
and cleanup tasks is observed after every completion under one2.1s deadline;
normal test-only drain observation does not itself stop admission.

Startup health remains False until all guards succeed. Failed or nonquiescent
drain leaves health False and raises `media_upload_shutdown_incomplete`; it
cannot produce a successful stopped marker. Runtime/identity engines and their
aliases remain undisposed while an owned operation might still use them.
Distinct independent resources close with1s cooperative disposal timeouts on
that failure path; this is not a hard bound for an arbitrary injected disposer
that suppresses cancellation. A historical SQL cleanup failure with empty
registries allows safe disposal but still fails shutdown health. No timeout
authorizes manual or TTL lease/counter release.

Other wire/proxy faults, dead-process recovery and RSS remain runtime gates;
normal child shutdown, zero-body-after100 EOF/retry, idle408 during host stop
and actual Uvicorn grace cancellation passed separately. The latter required a
real partial-body drip and direct read-only cancellation/task observations,
immediate post-shutdown quiescence and exact durable release after child reap.
The later proper4096-byte-prefix EOF case additionally witnessed actual ASGI
delivery and subsequent pending intake before client close, then same-task
http.disconnect, exact release and generation2 retry/decrypt. The observer adds
no receive task, sleep, drain or shutdown hook and emits only bounded integers
and booleans. See [TCP evidence](media-upload-tcp-plan.md). A
[process ownership plan](media-process-recovery-plan.md) defines the separate
unimplemented dead-process trust boundary; lease expiry never supplies it.
This implementation cannot erase already received immutable
Python bytes or claim that a canceled await stopped server/native I/O.

A timeout/cancellation before the SQL transaction commits causes rollback on
scope exit. Cancellation of the COMMIT await can instead have an ambiguous
outcome if PostgreSQL already committed before its ACK was received. Neither
the HTTP timeout nor a rollback attempt proves that such a commit was undone.
The exact immutable commit replay recovers the existing result; historical
lease cleanup is a no-op for committed state and cannot replace ciphertext,
decrement retained bytes or create a second job/audit/refresh. Qualification
must exercise both pre-commit rollback and commit-before-lost-ACK recovery.

The helper rejects every exposed Transfer-Encoding (including chunked), any
Content-Encoding, Range/Content-Range and Trailer; Content-Length is optional
only because the separately admitted exact intent supplies length/hash. It
rejects duplicate/ambiguous/noncanonical CL before reading. ASGI already owns
its receive frame; own copies are processed in≤64KiB pieces, while actual
server/proxy frame allocation and extended HTTP/1.1 chunked/CL normalization need
separate qualification. Basic `100 Continue`, bodyless final-decision ordering
and the12framing variants above passed real h11 profiles. Identical repeated/
comma CL is normalized before ASGI; only exposed header copies can be rejected
by this helper. This is a conservative HTTP policy, not a claim of
wire-level framing/transport memory enforcement.

## Listing cursor boundary

The opaque cursor is independent of upload tickets and raw media KEKs. It uses
HKDF-SHA256 info `messenger-platform:media-list-cursor:key:v1` and AES-GCM AAD
`messenger-platform:media-list-cursor:v1\0` plus length-prefixed key ID. Encoding
is canonical unpadded base64url `mc1.<key-id>.<nonce+ciphertext>`, bounded4096.
Canonical encrypted JSON≤2048bytes has exact keys: original scope/actor tuple,
version1/purpose `media-list`, descending `(before_created_at_us,before_upload_id)`
and server issue/expiry timestamps, with TTL≤120s. Duplicate keys, noncanonical
encoding/JSON, invalid UUIDs/types, foreign scope, identity changes, unknown
key/purpose, future issue time and expiry produce only `invalid_media_cursor`.

Current authority is recaptured for each page; cursors grant no permission and
do not touch idle session deadlines. SQL filters scope/order before LIMIT and
returns≤100 items. With requested limit100 and100 returned rows, a next cursor
may lead to one final empty page because the SQL contract does not permit101
rows for lookahead. No body/ticket/old private context is restored from cursors.

## Evidence still required

`tests/test_media_upload_orchestration.py` is a synthetic seam suite:
real raw-body/AEAD execution against mocked SQL/authority boundaries, replay
ordering, strict input/projection, cursor isolation and actual async cancellation
ownership. Root's final profile passed **119 tests,2.21s**
(`work/media-upload-orchestration-second.log`) after the original110-test pass.
It includes final claim/commit monotonic budgets and lost-ACK replay seams;
it cannot prove SQL authorization, transactional correctness, migration
preservation or server behavior. Independent source review found no retained
issue after the final deadline repair.

The optional application-owned `BodyLimitMiddleware.unbuffered_request`
predicate now preserves the original receive callable only for an exact `True`
result. Its default remains the existing64KiB collector. Separate actual ASGI
component tests passed **24 tests,1.32s** (`work/media-raw-middleware-second.log`):
denial before first receive, a real65537-byte bounded intake stream, aliases and
truthy non-Boolean results under the old limit, and small JSON coalescing.
The initial23PASS/1FAIL omitted the required octet-stream header in the test
fixture; only that fixture was repaired. `main.py` now registers the predicate
and routes together only under the default-off local opt-in. The component
profile alone makes no cookie/MFA or server transport claim.

The qualified local slices now include restricted-role migrations, global
held/session and revocation checks, genuine cookie/MFA ASGI upload with shared
cap admission and lost-ACK replay, and full nonempty encrypted0029 restore
including the five legacy restore callbacks. See `verification.md` for exact
evidence and retained failures. The narrow real h11 positive/headers-only and
normal shutdown profile passed separately, followed by zero-body EOF/retry and
12framing variants and the later proper-prefix EOF case. Other wire/proxy behavior,
backpressure/RSS, verified dead-process recovery
and current scope browser flows remain required. Scanner proof/promotion and ready-only private
download remain a later0030 vertical. No native antivirus or commercial M1
readiness gate is closed by this API candidate.
