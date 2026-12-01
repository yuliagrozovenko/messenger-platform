# Proposed API process ownership and receive recovery

Status: **SQL, API/startup, retained-parent Windows spare recovery, independent catalogue/source checks and historical encrypted restore qualified locally**.
The candidate0030 migration supplies process binding and narrow SQL reaping;
the separate retained-parent child/death profile is recorded below. Supervisor
restart, full physical-recovery adversaries and operational restore remain unqualified.
Existing0029 behavior and its qualified SQL remain unchanged.
The local upload feature remains default-off; DEV/TEST remain0028.

The next boundary must reconcile a receive only after verified physical death
of its exact owning API process. Lease expiry, heartbeat loss, a missing PID,
an HTTP failure or a replacement API are insufficient evidence by themselves.
The planned work closes a specific receive-recovery boundary, not M1 or the full owner goal.

## Delivery and revision boundary

Implement retained-handle recovery first, with the supervisor alive across an
API child's death/restart. Preserve the restart-capable architecture: supervisor
crash/restart, live orphans and multiple hosts remain explicit acceptance gates.
One Uvicorn worker runs per owned child; supervisors may manage many children
and hosts. The existing durable session limit2 remains global across them.

Candidate0030 covers process ownership, ahead of future0031 scanner/download
work. It is a local work-in-progress and is not ready for head deployment.
Existing scanner0030 references are not yet renumbered; resolve them before
promoting the candidate. Never rewrite0029 or reinterpret its saved backups.

## Durable ownership and capabilities

Propose three admin-owned protected tables, with FORCE RLS and exact grants:

1. Recovery domain: one database activation identity, fenced during restore.
2. Process owners: incarnation UUID, supervisor identity/epoch, trusted host
   label, PID/native birth stamp,256-bit incarnation-secret verifier,
   registration time and irreversible verified-dead state.
3. Current receive ownership: one row per upload binding complete scope,
   session, lease UUID/generation and process incarnation.

The supervisor generates each incarnation and secret before serving. A child
blocks on a private startup handshake until its retained kernel handle/birth
identity and durable registration agree. UUID choice or shared runtime database
credentials alone must not permit claiming another process's incarnation.
Secrets stay out of public metadata, tickets, logs, receipts and SSE.

New bound runtime RPCs authenticate the incarnation and atomically create both
claim and ownership binding in one transaction. Commit and normal cleanup match
the exact binding; readonly committed replay keeps its current-authority rules.
An owner lock must serialize claim commit against the irreversible death fence.

A separate initially NOLOGIN reaper principal receives only narrow registration,
death-attestation, bounded discovery and exact reconciliation capabilities.
It receives no runtime membership, direct table/ciphertext access, identity URL
or expiry/purge authority. Ordinary runtime cannot register or attest death.
SQL validates registration/binding; the trusted supervisor validates OS death.
An untrusted caller's Boolean or proof string is never physical evidence.

A new SECURITY DEFINER wrapper may reuse0029 release internally under its
NOLOGIN storage owner. Its inspected path has no runtime session_user gate;
root must prove the actual restricted-role call path before approval. Derive
historical actor and tenant scope internally; never grant reaper old-release
EXECUTE or runtime membership to make that call work.

## Cutover and exact reconciliation

Stop/reap old API writers and settle their database transactions. Refuse any
legacy0029 held lease without ownership; never invent an owner or adopt it by
deadline. Atomically revoke unbound claim/release/commit access and install
new bound RPCs plus the invariant held generation implies exact ownership.
A queued old call must not create an unowned held lease after cutover.
Observing zero held rows before revocation is insufficient race protection.

After exact physical death/reap, persist the irreversible owner fence first.
Discover at most100 indexed registrations per batch, with bounded work/time.
Recheck owner, full scope, lease UUID and generation under consistent ordered
owner/account/object/session locks before usage locks. Repeated, committed or
newer-generation registrations are no-ops. Wait for prior SQL transactions;
process death does not establish whether an in-flight COMMIT succeeded.

Release only receive occupancy. Preserve original payload/metadata reservation,
intent identity and deadlines; create no blob/job, ticket renewal or ready state.
No TTL, manual counter update or process-name search may substitute for proof.

## Supervisor restart, restore and bounds

Retained handles establish the first supported path. Restart adoption needs an
exclusive supervisor and a qualified native host/boot/birth identity adapter.
A matching live orphan stays held or is explicitly stopped through its matched
handle and reaped. PID reuse, unavailable identity, access denial and uncertain
ownership fail closed; never terminate or reconcile an unrelated process.
Receive work must not escape an owned child's qualified process boundary.

Backups retain ownership and held state. Restoring a copy proves no source
process death. Verify exact saved-revision hashes first; explicit activation of
a new recovery domain requires fencing the old deployment. Copied incarnation
secrets/death receipts cannot silently authorize the new domain. A restore with
unresolved held owners remains unready.

Keep one current binding per upload and a finite total registry ceiling globally
and per host, including dead rows until safe pruning.
Retain dead owners while referenced; remove only dead, unreferenced owners.
Bound empty restart registrations and discovery batches. New control rows need
an explicit infrastructure budget; existing65536 canonical metadata accounting
must stay exact and must not be described as a physical database-size bound.

## Windows foundation: original standalone profile

The private [retained-handle adapter](../packages/common/src/messenger_common/_process_ownership_windows.py)
passed **31checks,0skipped,0.22s** on Windows11/Python3.12.14. Thirty use native
API fault seams; one starts an actual isolated hidden base-Python child controlled
only through stdin. Live poll/timeout returns no exit. Closing one noninheritable
duplicate preserves the original Popen handle, permitting recapture. Kernel
signal, matching native PID/birth/exit code, exact Popen.wait/reap and native
postchecks precede the typed local exit record. The actual child exits259;
the signaled handle distinguishes that legitimate result from a live process.

The caller must exclusively own the Popen handle/lifetime from creation.
Wait/close are serialized; wait-lock acquisition, native wait and reap consume
one finite caller budget. A busy close refuses to close a waited handle.
Closed, failed or timed-out observation never becomes death evidence. This
adapter cannot search, terminate or adopt a PID, and closes only its own known
duplicate. Records are trusted-controller observations, not unforgeable SQL
capabilities or durable death receipts.

[DuplicateHandle](https://learn.microsoft.com/en-us/windows/win32/api/handleapi/nf-handleapi-duplicatehandle)
documents nonzero success, and [CloseHandle](https://learn.microsoft.com/en-us/windows/win32/api/handleapi/nf-handleapi-closehandle)
requires a valid handle. We therefore close a distinct captured output only
after confirmed successful duplication. A failed/raising call's output is not
trusted. Later interruption cleans up a known duplicate; ambiguity around the
Python/FFI return boundary is not a hard no-leak guarantee and never authorizes
closing an unknown handle. Source review corrected that draft cleanup before
execution; all errors expose only fixed diagnostics.

Evidence: `work/process-ownership-windows-first.json`, log SHA256
`5212c4684900db896ea0066a6d11399b856dc4f4b63b5d433b1c9f397d467e8c`.
No local credentials or database operations were used. That standalone adapter
profile did not establish API owner registration, a new migration, lease
reconciliation, Linux, host/boot identity or supervisor restart. Later local
integration is recorded below. Docker was not
found on PATH; the installed wsl.exe stub reports WSL is not installed. No OS
features or distributions were installed. These runtime gates remain open.

## Private incarnation capability: original component profile

The private [capability helper](../apps/api/messenger_platform_api/media_process_owner.py)
passed **35checks,0skipped,0.55s**. It accepts either three absent values or exact
canonical nonnil domain/owner UUIDs and a256-bit secret. Partial, coerced, oversized
or noncanonical inputs fail with fixed diagnostics. The immutable value has a
fixed representation and refuses automatic serialization; only its private SQL
projection carries the secret. Parsing performs no environment, file or socket I/O.

Synthetic session seams verify only fixed verify/lock RPC names, an already active
caller transaction, unchanged timeout/cancellation, and collision-free binding
of the three receive mutators. The proposed lock prelude must run on the same
session before authority/account locks: domain SHARE then owner NO KEY UPDATE.
This is a private client contract, not registration, an executed SQL capability,
physical-death evidence or API/supervisor integration in that component profile.
The separate API qualification below now exercises the private binding.

Evidence: `work/media-process-owner-first.json`, log SHA256
`eaed3939a5657860745bdadb7a8c0a44bb9f620198b385dbe93dd1f1ccb7ebd6`.
All52 previously qualified source hashes and the two new sources stayed exact;
no local credentials were loaded and no database operations ran. Independent
source review and Ruff passed. Durable ownership/reaper qualification stays open.

## Implementation map and required actual evidence

The [SQL candidate contract](media-process-ownership-contract.md) now has separate
actual PostgreSQL evidence: **9checks,0skipped,50.77s** and **5adversaries,0skipped,
25.92s**. Both use newly owned marked scratch databases; DEV/TEST stay0028 with
all83-table hashes/catalogues exact and every scratch clone removed.
The basic profile preserves43 old bodies, validates effective grants and actual
denials, calls the private owner helpers, tests global session2/per-owner8,
exact release/generation/dead-owner SQL reconciliation, real AEAD commit/replay,
old held/connected-writer cutover refusal and READ COMMITTED enforcement.
Three committed catalog defects reject cutover; two privileged old-body
simulations reach both directions of the deferred held⇔binding guard and roll
back all98 table fingerprints. Those simulations are not actual queued races
or runtime permission bypasses. Synthetic supervisor attestations are not OS proof.

Three earlier failing runs and the read-only diagnostics are retained in
`work/media-process-pg-{first,second,third}*`. The fixes normalize the driver's
catalog char[] projection, allow exactly two reviewed complete240-constraint
spellings, and guard sequence privilege calls with CASE. The current successful
logs are `work/media-process-pg-fourth.log` and
`work/media-process-adversaries-pg-first.log`. No full backend rerun follows.
That SQL profile did not exercise API startup. The separate API integration below
does. At that checkpoint production supervision and0030 backup dispatch were
unavailable; the subsequent dispatch and encrypted profile are recorded below.

The initial implementation map called for the supervisor/native adapter and
supervised child around the bound RPC integration and new runtime guard in
[media_uploads](../apps/api/messenger_platform_api/media_uploads.py) and
[main](../apps/api/messenger_platform_api/main.py). Extend exact revision dispatch
in [storage_schema_dispatch](../scripts/storage_schema_dispatch.py), with new
independent catalog/source/restore checkers; preserve0028/0029 helpers.
Reuse ownership principles from the [Windows process helper](../apps/jobs/messenger_platform_jobs/_media_inspection_windows.py),
not its scanner limits. [Existing contract](media-storage-contract.md) records
why0029 has no trusted dead-process capability.

Root must prove two API children/two tenants sharing one session: two held
receives, replacement denied before recovery, exact kill/reap and reconciliation,
then renewed admission still capped at2. Require stale-generation/repeated reap,
wrong secret/incarnation/host/birth, live orphan/supervisor restart, lost ACK,
concurrent commit, revoked actor, terminal upload, DB outage and bounded batches.
Add actual role/catalog/DML adversaries and nonempty encrypted forward-revision
restore with every legacy callback. Preserve source hashes, failures and exact
DEV/TEST data/catalogues; remove owned clones and reap owned children.
Source tests or a stopped marker alone cannot qualify these lifecycle gates.

## Local API integration, separate from physical recovery

The private owner is parsed before engine construction. Explicit capability
selects only the strict0030 guard and verifies the actual owner on the same
startup connection under the existing10s budget. Absent capability selects only
the unchanged strict0029 guard. Same-session owner locks precede identity and
account locks under the original2s request budget. Claim, commit and delayed
release bind all three private prefix arguments; failure never selects an old
unbound receive mutation. Non-API local children strip these settings.

Root profiles passed215synthetic/component checks8.83s,37actual PG guard checks
201.00s,4actual cookie/MFA ASGI+PG cases27.77s, and5legacy0029 ASGI/concurrency
checks29.63s, all without skips. The0030 body witness observes a committed exact
binding before receive; bad digest cleanup retains the reservation and permits
the original ticket with generation2, followed by actual AEAD decrypt. The first
HTTP run failed3passed/1failed on test-loop admission affinity; only the local
test fixture was corrected, and the whole4-case profile was repeated. Original
failure/source evidence remains preserved. DEV/TEST stay0028 with exact hashes
and catalogues, and all marked test clones are removed.

Two further actual ASGI/PG fencing cases passed14.51s. After an explicitly
synthetic admin SET ROLE dead attestation while intake is quiescent/no-held,
the original ticket rejects503 before receive; metadata/new-intent also reject
without an ownerless fallback. All98 row hashes remain unchanged after the
attestation. A separate real lifespan passes the actual0030 guard, then rejects
the dead owner with the fixed private failure; it never serves, falls back or
leaks its independently owned engine pools. This is SQL/API fencing evidence,
not an observation of physical process death.

Those API-profile results alone supplied no OS-death observation, supervised
listener, production credential, independent catalogue/source checker or
encrypted0030 restore. Subsequent profiles below qualify the narrower additions.
Source review confirms that a populated restored registry is deliberately fenced
by the source database OID/name and cannot be activated through the current RPCs.
An explicit restore-domain retirement protocol is still required; never rewrite
that identity or infer source process death from the restored rows.

## Retained-parent Windows recovery: bounded actual vertical

The [controller/child contract](media-process-supervisor-contract.md) now records
329component/seam,13actual compatibility and1actual three-child recovery case,
all passing without skips. It connects real retained-handle death/reap to the
registered0030 identity and exact SQL reconciliation. A ready spare retries the
original ticket/generation2; real SQL global2 remains enforced across tenants.
Source review closed the local-cap masking oracle before execution and added a
known-stop startup gate before Uvicorn creates its listener. No runtime failure
was hidden or repaired by manual SQL release.

This advances the earlier implementation map but does not close every gate in
it. Restart/live-orphan/host boot/Linux, actual SQL ACK faults/concurrent commits,
production controller provisioning and operational restore remain
open. Historical standalone adapter/helper/SQL/API profiles retain their original
scope and exact source snapshots.

## Independent catalogue and source checks

Actual PostgreSQL18.6 schema-only capture and a pg_dump from the same exported
READ ONLY snapshot supply approved literal pins:19tables,59functions,65triggers,
34policies,279constraints,41indexes and217columns across31raw catalogue groups.
The old43 full definitions/headers and retained0029 catalogues are unchanged.
The separate validator passed24pure cases and1actual snapshot with213 named
Python-copy defects. The source auditor passed46pure cases and1actual paid-Inbox,
AEAD-media snapshot with dead/elapsed/revoked held ownership preserved. Its22
copied sanitized media defects reject; no physical death or cleanup is inferred.

Thirteen actual committed own-database catalogue defects also reject without
changing any98data-table hashes. Eight committed ownership-row defects reject,
and the direct read-only restore helper preserves one snapshot across callbacks.
Paid-purge rollback also passes65pure cases and1actual case: first physical purge,
repeat zero, complete98-table rollback and unchanged media/ownership state.
Exact restore dispatch subsequently passes159pure and2actual PostgreSQL cases.
The encrypted0030 roundtrip `bc3de879b44945e4a9f3b323caf500ff` passes75.734s:
98tables/7651rows, all19 protected tables nonempty, all five legacy callbacks,
old/fresh AEAD samples, replay/delete/purge rollback and exact saved0030 replay.
Every source row and five catalogue families are preserved. Its newly owned source
copy is retained in an explicit inventory; the temporary restore copy is removed.
The original retained0029 source is never connected. DEV/TEST remain0028 and media
remains off. Restored database identity and dead/held/revoked/elapsed ownership
remain historical facts, with no activation or inferred death. Operational domain
retirement remains a separate gate. The local archived fingerprint timezone is
Asia/Novosibirsk; cross-timezone portability is not qualified.
See [verification](verification.md) for immutable captures, logs and source freezes.
