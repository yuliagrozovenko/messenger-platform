# Retained Windows API recovery — local qualification, 2026-10-23

The new private controller supports one continuously running trusted parent with
the exact Popen handles it created. It is not a production host or restart/restore
service. The media feature stays default-off and DEV/TEST remain at0028.

## Ownership and startup

[`capture_owned_media_process`](../apps/api/messenger_platform_api/media_process_supervisor.py)
accepts an exact caller-owned Popen, generates a fresh owner UUID/32-byte secret,
and captures native PID/birth through the qualified retained-handle adapter.
Caller-supplied PID/birth and JSON death records cannot establish that authority.
The controller owns its observation duplicate; the parent keeps exclusive
ownership of the original process handle, pipes and lifetime.

The caller supplies a trusted transaction factory yielding an active READ
COMMITTED connection/session as `messenger_media_supervisor`, with bounded SQL
limits and COMMIT/rollback. It must preserve exceptions/cancellation. Each
controller transaction contains one fixed supervisor RPC. Registration returns
the private capability only after transaction exit confirms COMMIT. SQL receives
the SHA256 verifier, never the runtime secret.

The [private child](../scripts/media_process_api_child.py) initially waits on its
sole stdin pipe. Its parser accepts one exact, duplicate-free ASCII/LF JSON
frame up to4096bytes, version1, canonical domain/owner UUIDs, secret and bounded
canonical base64 socket-share bytes. This is private startup data, not a public
API. No owner value enters argv, environment, markers or ordinary diagnostics.
The frame's byte bound is not a read deadline; the parent owns startup timeout,
process cleanup and its bounded status reader.

The parent binds an exclusive literal loopback socket without listening. Only
after registration COMMIT acknowledgment does it transfer the capability/socket.
The child verifies a non-listening, unconnected AF_INET/SOCK_STREAM loopback
socket, constructs explicit Settings and imports the application factory.
`main:app` remains available through a locked lazy default factory; importing
`create_app` alone allocates no default application/engine.

Real Uvicorn lifespan startup runs the strict0030 catalogue and owner guards
before creating the listener. A delivered parent stop during the full lifespan
await aborts before Uvicorn's listener branch and shuts down a successful
lifespan. This does not claim atomic knowledge of an arbitrary parent death.
Only successful startup emits fixed private `READY`. Normal stop/EOF can emit
`STOPPED` only after actual drain/healthy lifespan shutdown. Neither frame is
native death evidence. Ordinary dependency stdout/stderr go to a null sink;
separate private descriptors carry only fixed status/error frames.

## Death and recovery

`request_termination()` permanently fences public registration/capability before
attempting termination, including an ambiguous error. It supplies no death
authority. Native observation uses the exact retained handle, matching PID/birth/
exit code, kernel signal and exact Popen reap. All native lifetime operations
serialize; lock/wait/reap consume one original0..60-second budget.

Recovery accepts no external observation. It uses only the exact record cached
internally from that retained handle. One10-second async budget includes control
lock waits and every COMMIT acknowledgment. Public registration is permanently
disabled as recovery starts. Any in-flight registration settles first. Unknown
initial registration can be replayed with the exact original identity/verifier
only before the first mark-dead attempt; no registration can revive a retired
identity afterward. Missing mark-dead owner remains a failure.

An acknowledged mark-dead fence precedes discovery. At most8 exact bindings are
discovered from the beginning; every reap gets a separate transaction. A fresh
empty discovery is required before retirement. Unknown SQL outcomes retain the
cached native fact and pending state for an explicit exact retry. Repeated
completed recovery returns0 without SQL. The returned count includes only new
acknowledged releases in that call. No lease TTL or PID absence authorizes reap.

The parent must settle a physical native-wait worker before closing its handle
or mutating Popen. The actual harness also settles status/drip tasks before
closing their descriptors/writers. If capture/native control fails, emergency
cleanup may terminate/reap only the exact known Popen after observation workers
settle. That path always fails qualification and never produces SQL death proof.

## Separate evidence and remaining limits

Root qualified **329 component/seam cases,0skipped,8.89s**, including50 controller,
57 bootstrap and7 lazy-factory cases plus previous API regressions. **13 actual
ASGI/PG/TCP compatibility cases,0skipped,81.82s** preserve the0029 and0030 entry
paths after lazy factory introduction.

The actual Windows/PostgreSQL/TCP case passed **1case,0skipped,17.16s**. Three
direct hidden API children are READY before body intake. A/B hold proper-prefix
uploads in two tenants with one genuine cookie/MFA session. C has local occupancy
zero/one, so its three headers-only429 probes reach the SQL global limit2 rather
than the earlier local process limit. A is forcibly terminated and exactly
observed/reaped. Before SQL recovery its owner remains alive, the original lease
remains held and C still rejects admission. After exact reconciliation, the
original A ticket succeeds through ready spare C with generation2/new lease,
while B's generation1 remains held; the SQL limit remains2. Stale/repeated/wrong-
owner reaps do not remove the replacement. Both exact bodies commit202, decrypt
through AEAD, and have one blob/job each. B/C emit STOPPED, exit0 and are natively
reaped/reconciled; owner registry/bindings empty and receive counters0. Payload,
metadata and job accounting remain retained/reserved as appropriate. The spare was prepared
before the fault; this does not qualify spawning a fresh replacement during it.

All marked clones were removed; DEV83tables/7433rows and TEST83tables/60315rows,
strict0028 catalogues and every row hash were unchanged across each actual run.
Evidence: `work/media-supervised-api-{pure,compat,recovery}-first.json` and logs.
The recovery controller's broad qualification flags remain conservatively false;
the bounded case above supplies only retained-parent Windows spare recovery.

Production supervisor credentials remain unprovisioned: the strict guard requires
the supervisor role to remain NOLOGIN with no memberships. The harness uses an
explicit trusted admin SET LOCAL ROLE factory. Supervisor restart, live orphans,
host/boot identity, Linux, lost SQL acknowledgments during actual native failure,
concurrent commit/revocation/terminal races and full registry-cap races remain
unqualified. Independent0030 catalogue/source checks now have separate evidence
in [verification](verification.md), together with13actual own-database DDL cases;
8committed ownership-row cases and the read-only restore helper also pass.
Paid-purge rollback also passes65pure/1actual with historical ownership unchanged.
Exact restore dispatch passes159pure and2actual PostgreSQL cases. Encrypted0030
historical restoration passes98tables/7651rows, all19 protected tables nonempty,
all five legacy callbacks, AEAD/replay/delete/purge rollback and exact saved0030
migration replay. Historical foreign domain and dead/held ownership are preserved;
the restored registry is not activated. Operational restore-domain retirement
remains required. Local archived row fingerprints use Asia/Novosibirsk; a portable
cross-timezone manifest has not been qualified.
No production, scanner/ready/download,
full M1 or new full-backend qualification follows.
