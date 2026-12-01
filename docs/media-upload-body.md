# Raw upload body component — not integrated

Status18.10.2026: standalone stdlib component in
`apps/api/messenger_platform_api/media_upload_body.py`. It does not change routes,
middleware, migrations, scanner or media readiness. Existing `BodyLimitMiddleware` still buffers before downstream
authorization and therefore cannot simply be given a larger limit.

## What this helper provides

`media_upload_body.py` is stdlib-only. It accepts an already admitted immutable
intent's exact length and SHA-256, reads one raw ASGI request body, and returns
immutable `bytes` with actual digest and length. The intent must be1..2,097,152
bytes inclusive. Internal copying/hashing uses pieces at most65,536bytes. It
rejects short/extra bodies, mismatched digest, disconnect, malformed ASGI
messages, an excessive event count, idle wait and a fixed overall deadline.
It does not drain or retry on failure.

One `ProcessUploadAdmission` belongs to one API process and one asyncio loop.
Acquisition is synchronous and fail-fast, with no waiter queue. Defaults:
8 active upload permits/process,2/global user,2/global session,
4/workspace/process and32MiB of logical reservation. A workspace's default4
permits leaves4 process slots available to other workspaces; this is local
fairness, not the future cross-process scheduler. All counters remove zero keys.
`AdmissionLimits` may lower bounds; it cannot exceed8 process slots,2/user,
2/session,8/workspace or32MiB. The per-workspace4 default strengthens the prior
partial draft's ineffective16 bound, which exceeded the8 process slots.

Logical accounting reserves twice the declared length for mutable intake and
the immutable result copy. The permit stays active after a successful read.
The route must retain its context through storage and the final SQL commit,
then discard the received value and other plaintext/ciphertext temporaries
before exiting that context. The helper cannot account for a value retained
by a caller after permit exit. It does not claim RAM zeroization.

The admit context and `read_body` must run in the same request task. A permit
is single-use; passing it to a detached child task or reading after closure is
rejected. Its principal is the exact original tenant/user/session tuple,
supplied from the server-captured `MediaActor`, never from request JSON or
uncorroborated ticket fields. `UploadPrincipal` only labels local counters;
constructing one is not authorization, a durable lease or scanner proof.

Each receive runs in one tracked child task so timeout/cancellation never
awaits a cancellation-resistant receive indefinitely. On failure the helper
cancels that one task once and stops issuing receives. If it does not actually
finish, the process permit and its byte reservation remain quarantined until
completion. `AdmissionStats` exposes only counts/bytes, including quarantined
slots. Late task exceptions are consumed without external text. Such slots
must be visible to process health and transport/shutdown supervision. Clearing
a counter on a timer while the task is alive would violate the bound.

## Header policy before the first receive

`parse_framing` runs before any receive and before allocation of the intake
buffer. It validates the entire bounded header list:≤128headers,≤16KiB combined
name/value bytes, token names and no CR/LF/NUL/DEL/other C0 except HTAB in values.
Policy for the future raw endpoint:

| Header | Policy |
|---|---|
| Content-Type | Exactly one `application/octet-stream`, case-insensitive; no parameters |
| Content-Length | Optional; exactly one canonical ASCII decimal when present, no OWS/sign/list/leading zero; must equal the admitted length |
| Transfer-Encoding | Every occurrence rejected, including `chunked`/`identity`; TE+CL is framing-invalid |
| Content-Encoding | Every occurrence rejected, including `identity`; no decompression |
| Range / Content-Range | Every occurrence rejected; no partial upload |
| Trailer | Every occurrence rejected; no trailer-derived length/hash |

This deliberately conservative policy does **not** claim acceptance of an
HTTP/1.1 chunked request whose TE header reaches ASGI. A no-CL request is accepted
only because a separately verified durable intent supplies the exact mandatory
length and digest; actual bytes and final ASGI EOF remain mandatory. HTTP/2 or
a proxy that removes hop-by-hop TE can produce such input. The app cannot infer
the original wire framing after the server/proxy normalized it. Root must fix
and test the supported HTTP/proxy contract before wiring the endpoint.

The helper also cannot stop the ASGI server from allocating a large receive
frame or sending `100 Continue` before application code. An accepted ASGI frame
may contain up to the remaining intent length; the helper copies it in64KiB
pieces and rejects an oversized frame before its own copy. ASGI has no standard
`receive(max_bytes)` parameter. Claims about≤64KiB server receive frames,
transport buffers, decompression, request header/connection limits and RSS
require an actual server/proxy adapter and measured tests. Rejecting every
legitimate frame>64KiB here would make server read granularity part of the
public upload contract without solving already allocated server memory.

The helper's fixed internal error code must be mapped to a reviewed bounded
HTTP error response. No body, SHA-256, ticket, arbitrary header or receive
exception text belongs in logs/metrics/errors. `ReceivedBody` and principal
reprs hide private values. This helper does not send a response or decide
whether/how the server closes an unread transport.

## Required integration sequence — not implemented here

1. Exact raw route dispatch must sit before the current pre-auth body collector
   only for `PUT /v1/media/uploads/{canonical UUID}/content`. Every other route
   keeps its existing64KiB JSON behavior. Do not introduce FastAPI body parsing,
   `request.body()`, multipart parsing or a SQL dependency lasting across I/O.
2. Before any receive, validate header shape, origin/CSRF, current cookie and
   exact route/ticket shape. Capture the original immutable `MediaActor` for
   `inbox:write`. Verify the ticket purpose and entire server-issued binding
   (account/conversation/object/version, original user/member/session and all
   generations), including the immutable expected length/hash. The ticket
   does not replace fresh cookie/member/account authority.
3. In a bounded SQL scope, acquire the existing ordered account/domain/IAM/feed
   preparation and subscription/usage locks, then atomically claim the durable
   upload intent/lease generation under the future combined storage budget and
   cross-process concurrency bound. Reject expired/foreign/conflicting/replayed
   intents appropriately. Re-read original authority and server clock after
   waits, flush deferred guards, commit the claim and close the SQL scope.
   A local process permit cannot replace any of these DB assertions.
4. Acquire the local permit using only `MediaActor.tenant_id/user_id/session_id`.
   Convert the previously validated remaining server duration into a monotonic
   deadline `local_now + min(15s, remaining_duration)`, subtracting time elapsed
   since the server duration was obtained before this conversion. Never restart or
   extend a deadline after any wait, retry, new billing period or cancellation.
   If local admission fails, use a separate bounded SQL phase to settle the
   exact claimed lease or let its finite expiry reconcile; do not read the body.
5. With no SQL scope/connection/locks alive, call `read_body`. This stage proves
   only exact bytes/hash/length and bounded local intake. It performs no auth
   polling during receive, MIME inspection, antivirus scan or clean promotion.
   Revocation during the receive must prevent subsequent acceptance at the
   next fresh original-authority fence. At most the bounded buffer is received.
6. Retain the local permit through bounded encrypted storage I/O and final
   commit. Storage copies require the future combined process memory budget;
   this intake reservation alone is not the plan's128MiB full-process budget.
   Filesystem/native operations need their own physical cancellation/reaping;
   dropping an await or closing this context does not prove those operations
   stopped. The ≤15s deadline must cover all relevant I/O, not a fresh15s per
   stage. A quarantine write outside SQL is still unavailable until committed.
7. In another bounded SQL scope re-lock in the common order and require the
   exact original actor, current cookie/member/account permissions, intent
   version/lease generation/deadline and exact sealed digest/length. Perform
   reserve→retained conversion, exactly one blob/job association and bounded
   metadata/feed mutation atomically. Flush deferred guards, repeat final
   authority/server clock after waits, commit, then release the local permit
   only after no upload work/owned plaintext remains. This helper creates none
   of the DB objects or transitions required for that transaction.
8. On abort, disconnect, timeout or revoke, stop body reads and request exact
   transport shutdown without unbounded drain. Reconcile the specific durable
   lease/orphan in bounded separately owned work. Never produce `ready`, free
   retained physical bytes early or widen the next retry's reserve/deadline.

## Checks and remaining evidence

`tests/test_media_upload_body.py` includes framing-before-read rejection, exact1byte
through2MiB boundaries with/without CL, large ASGI frames, multi-frame/empty
EOF, short/extra/digest/disconnect/malformed inputs, event flood, fixed private
errors, strict hard bounds, each local capacity dimension and workspace scope,
single-task/single-use permit ownership, retention after read, loop binding,
idle/overall timeout and externally canceled/cancellation-resistant receives.
The receive stubs are synthetic and do not prove server/proxy framing, HTTP
flow control or memory/capacity behavior.

Final component execution passed **125 tests,0 skipped,0.58s** in
`work/media-upload-body-focused-first.log`; Ruff and independent source review
passed. Source/test freeze `work/media-upload-body-source-freeze.json` has SHA256
`37243ae11951111b6e9674a2e1fb60eaa65671e614633e757e4b6b6460a3681e`.
The first ignored draft run passed121checks and failed1 in0.68s: Windows could
fire the total timer before the next monotonic tick, misclassifying it as idle
timeout. The component now selects the limiting timer before waiting and fails
closed without another wait. Independent review also found that tenant-scoped
session counters multiplied the per-session allowance across workspaces; global
user/session counters now prevent that. The integration deadline formula above
was corrected to use consistent monotonic units. Final execution results belong
in [verification](verification.md); the full1996 baseline predates this component.
Future
route/SQL integration additionally needs original-authority revocation races,
cross-process lease/cap races, old JSON64KiB regression, actual server framing,
abort/shutdown and RSS measurements. Native inspection/ClamAV readiness, durable
scanner proof and private download remain separate gates.
