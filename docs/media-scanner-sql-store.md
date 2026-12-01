# Scanner SQL store: isolated implementation

`apps/jobs/messenger_platform_jobs/media_scan_store.py` implements the existing
seven-method `ScannerStore` protocol. It receives a trusted connection opener
and a fixed tenant, account, worker and database. Construction and import perform
no I/O. `INTEGRATION_APPROVED=False`; application startup does not use the store.

On28October the real store was composed with `ScannerWorker`, authenticated
AEAD and the Windows structural inspector in a separate marked synthetic clone.
One actual case passed in20.82s with normal root exit0. Six store operations
produced committed1/1/1/1/1; independent RO proofs reconstructed the canonical
facts and confirmed all six completed scanner backends absent. Structural
inspection returned `structural_ok`, AV remained `not_run/av_gate_closed`, and
projection returned `retry_wait`; uploads stayed quarantined.

A separate7.875s exact cleanup revalidated the original97 fingerprints,
catalogue/private baseline, both upload descriptors and exact eight role grants.
Role COMMIT and plain database DROP were acknowledged; three cleanup and eight
read-only connections closed normally, and the original DEV/TEST/shared/scratch
baseline was restored. Both commands have external normal-exit attestations.
Full inspector runtime dependency closure, permanent0031/bootstrap, competing
workers, recovery and ready/download remain unqualified. See the
[composition evidence](verification.md#actual-sql-store-worker-and-windows-inspector-composition)
for the immutable reports, cleanup and scope limits.

Every call opens a fresh exclusive connection, starts READ COMMITTED/READ WRITE,
sets local limits and verifies the actual restricted login identity. Both
`current_user` and `session_user` must be `messenger_media_scanner`, with LOGIN,
NOINHERIT, no privileged flags or memberships. There is no administrator or
`SET ROLE` fallback. The current prospective authority still creates NOLOGIN;
the permanent authentication/bootstrap policy remains an integration decision.

The seven business statements have literal SQL, native placeholders and explicit
casts. Scalar JSON crosses the qualified strict receipt decoder as SQL `::text`;
the binary envelope has `LIMIT 2`. An explicitly named prepared statement is
retained through transaction acknowledgement and connection close. A receipt
becomes visible to the caller only after an exact COMMIT acknowledgement and
normal close. No connection is pooled or reused.

The original absolute operation deadline has at most30seconds remaining.
Less than1millisecond is refused before creating an operation. Server statement
timeout is at most2seconds, lock timeout at most1second, both further limited by
remaining time. These match the frozen [authority contract](media-scanner-authority-contract.md).
A stop check between explicit preparation and execution prevents a later RPC
bind after cancellation or deadline. Already entered driver operations may finish
after the client deadline; this is not a wire scheduling guarantee.

Caller cancellation does not cancel a driver task. One fixed4second cleanup
deadline covers draining the current await, any justified ROLLBACK and close.
Repeated cancellation creates no new budget. No client query/close timeout,
`Task.cancel`, CancelRequest, retry, reconnect or local terminate is used by the
store. The installed asyncpg0.31.0 private cache/hook fields form an explicitly
version-bound fresh-connection contract. They are not portable driver APIs.

Every COMMIT exception, wrong command tag, unknown transport or unfinished
cleanup permanently poisons the instance and retains its operation, connection,
prepared reference, tasks and admission lock. A later ROLLBACK or local socket
close cannot erase an earlier unknown COMMIT. The worker recognizes the existing
`ScanStoreUnsettled` class and keeps its process permit. A known COMMIT followed
by a lost caller result can use the worker's existing exact-input recovery path.

Only fixed error codes and private repr are exposed. The store does not read
credentials/configuration, log SQL or parameters, install authority, alter a role,
mint replacement requests, perform inspection/AV or promote an upload.

The focused scripted profile passed **186cases,0skipped,5.72seconds**. It covers
the store and the root qualification fixture's failure retention: seven RPC
bindings, COMMIT/close publication gates, direct identity/fresh-session refusals,
cancellation phases, one real4second cleanup budget, late private errors,
permanent unknown-COMMIT poison, exact transaction tags, statement lifetime,
one admission, constructor reentry and marker/OID/role/backend checks before
fixture DROP. No database, configuration credentials, native child or network
was used by those tests. The preceding failed attempt is retained separately:
183passed before a cancellation assertion accidentally observed shield's own
CancelledError. The corrected test observes the original task result and keeps
the original-message assertion. Source was unchanged during both runs.

A fresh marked direct-LOGIN PostgreSQL base profile passed on24October +07:00:
**1case,0skipped,0warnings,14.37seconds**. The root controller completed in19.078s.
Nineteen separate committed store calls cover all seven RPC kinds, historical
claim lookup, busy-account refusal and capture/project/finish replay. Two real
AEAD objects pass envelope authentication. Independent read-only observations
confirm committed visibility and absence of each original PID/backend-start pair.
The final scanner tables contain2controls/2claims/2structural/1AV/1projection;
the AV fact remains not_run/av_gate_closed. All97 old non-revision fingerprints
remain equal, jobs pending and uploads quarantined.

The temporary role authenticates directly with a synthetic SCRAM password:
wrong-password authentication returns28P01, while the first store discovery
proves the restricted positive LOGIN. An independent privilege audit confirms
seven direct grants and15 actual42501 probes reject raw data, helper execution,
owner/supervisor SET ROLE, public CREATE and representative DML/TRUNCATE.
This is15 selected probes plus the broader ACL audit, not an exhaustive DML matrix.
The plaintext password stays in client memory. The temporary role's SCRAM
verifier intentionally reaches PostgreSQL's catalogue/WAL; removal is not a
forensic erasure claim. Permanent ROLE_SQL still creates NOLOGIN.

The immutable ownership ledger binds34 connection intents to34 native backend
witnesses, with19store and15denial purposes. The unnamed Windows Job created
four client processes; all exited normally, active count0, exact handles reaped.
The pipe reader reached EOF without warnings or hidden async diagnostics.
The marked role was removed before its marked database. Root independently
confirmed their absence and zero related backends, then compared DEV/TEST
catalogues/counts/hashes, shared metadata, scratch inventory and all130 guarded
source/helper/executable inputs with the baseline. All comparisons passed.
DEV/TEST remain0028 with83tables/7433rows and83tables/60315rows.
No PostgreSQL backend signal, service operation or emergency cleanup DDL ran.

Before that actual run, independent handcrafted launcher checks passed83cases
in10.90s and read-task ownership checks11cases in0.31s; the temporary LOGIN
helper's separate scripted profile passed24cases in0.78s. These are separate
profiles and are not added to the historical full-backend count. First/second
unapproved launcher drafts and their review findings remain preserved. Only a
distinct root-reviewed execution copy of the corrected third launcher ran.

Actual artifacts are under
`work/media-scan-store-actual-b179bbd5294f4ea8b19f0ad35c52321c/`.
The strict child receipt SHA256 is
`2c829149bd497c40bbad98a7514f72f63728bc334f12e1fa73af52bd751af72a`.
The root review receipt SHA256 is
`8e5e2b5c9f26f5c3605a8c87f6d4f6966f3b68ed5b7c6486f337c05ffd88ced6`.

The separate real deferred-COMMIT refusal profile then qualified the expected
server failure, not a pytest pass. PostgreSQL raised actual23503 for the exact
clone-only initially-deferred FK during the original claim's COMMIT. No receipt
was published; the store retained permanent poison, operation/statement/task/
connection/admission ownership and refused a later valid discovery before a
second connector call. Independent read-only verification found all five new
scanner tables empty and all97 old fingerprints unchanged. The original
PID/backend-start pair was absent after exact client Job containment:4total,
0active, handles reaped, reader EOF with0bytes/warnings/async diagnostics.
The root controller took13.188s. This is one real negative component run;
its child deliberately PARKed and never claimed successful pytest completion.

That run initially retained its marked database and temporary LOGIN role.
A separate exact cleanup completed on27October +07:00 after103pure tests,
0skip/0warnings/1.69s, and independent source/wrapper reviews. The cleanup
rechecked the original identities,103-table set,97 fingerprints, five empty
scanner tables, the extra deferred FK and exactly seven function EXECUTE plus
one public-schema USAGE dependency. It admitted only the fixture's sealed two
database limits, then revoked those eight capabilities and received the role
COMMIT ACK. A fresh postgres control connection received the plain database
DROP ACK. Both connections normally closed, all owned tasks settled and the
whole original DEV/TEST/shared/scratch/code baseline matched. Neither FORCE,
CASCADE, DROP OWNED nor backend signals were used. An exclusive fsynced start
receipt prevents a crash or report failure from authorizing an automatic retry.
Known ACKs survive local postcheck errors; unexpected task errors permanently
retain unknown ownership instead of authorizing another phase.

The own portable PostgreSQL process had stopped between sessions and was started
from its existing project data directory before this cleanup; there was no
reinitialization or migration. No service action ran inside the cleanup itself.
The temporary objects are now removed; product poison was never cleared.
DEV/TEST remain0028 with the same83tables/7433rows and83tables/60315rows.
Separate refusal-control/launcher pure profiles passed12/0.33s and115/3.83s;
these and the103 cleanup checks are not added to historical full-backend totals.

Negative root report SHA256:
`72b0eada38d705586dfdfcd9d9159e68694aee2d2cf86a1771df230567d59ada`.
Retained-stage capsule:
`201b81ec7bfa93449c4c32d72e575cb3924962217c84df704474dc4b488089da`.
Separate completed-cleanup report:
`139d40dcb78fcb3d9b0ea31ff2530799a92ce4c91c156d4eae6aae28d917a582`.
The retained-stage record remains immutable and does not itself claim removal.

A separate actual Windows Proactor forwarding component passed on27October:
**1case/0skip/0warnings/1.07s**, root9.563s. It used only the existing TEST0028
database with postgres and default read-only sessions, through three owned
ephemeral loopback gates to127.0.0.1:55432. The scopes observed pending accept
before stop, forwarded SELECT1/BEGIN READ ONLY/ROLLBACK before normal driver
close, and stopped both pumps while their real socket receives were pending.
All gate tasks and sockets settled; both driver close acknowledgements arrived
within their original gate cleanup budgets. No scanner LOGIN, DDL, resource
creation or selected COMMIT was exercised.

The new13-record ledger contains two distinct native PostgreSQL PID/birth
witnesses and an exact duplicate child receipt. Four client Job processes
exited normally, active count0, exact retained handles reaped; reader EOF with
no warnings or async diagnostics. Seven retained root read operations completed,
including independent absence of both witnessed backends and zero component
application backends. This absence check does not claim re-observing their live
application name/client port. Entire DEV/TEST data/catalogue, scratch and shared
inventories, guarded inputs and the pinned Proactor runtime source matched the
original baseline. No PG signal or service action ran in this component.

Its separate pure gate, child-owner and root protocol/deadline profiles passed
111/1.10s,23/0.73s and96/5.33s, all0skip/0warnings. Earlier failed/unapproved
drafts and the approval-builder count refusal remain preserved; that refusal
occurred before copying/admission or socket I/O. Root report SHA256:
`f892e4a06b3edb61788920215b91bb2fe05d9e1a7d17fea09e4340b60d87219b`.
Artifacts: `work/media-scan-store-wire-component-b9e2696873214091b4886caa0a5e080c/`.
This establishes the physical forwarding prerequisite only.

## Actual selected COMMIT ACK loss and separate cleanup — 28October

Distinct run `98942bd8d7854f01b2e4d8ec8331c171` qualified the controlled plaintext
PostgreSQL original-claim selected COMMIT-reply loss, root17.609s/normal exit0.
The gate held actual C(COMMIT)/Z(idle), forwarded0selected ACK frames and kept
the original product/public claim pending. Root independently verified committed
1/1/0/0/0 and the exact live routed backend before authorizing the own-socket cut.
The authorization sample was1.453s after original_start, inside the same30s
operation interval. Actual ConnectionDoesNotExistError became ScanStoreUnsettled;
no DTO appeared. Commit_unknown, permanent poison and retained operation/lock
survived; a later valid discovery refused before a second connector entry.
The expected negative child PARK/exit1 is not ordinary pytest success.

All22records and the byte-equal terminal duplicate are preserved. Client Job
4total/0active was reaped, exact handles closed and reader EOF was quiet.
All9root RO reads and3Oracle owners settled with normal transaction/close ACKs.
After containment, both exact recorded backend witnesses were absent, scanner/
wire backends0; committed shape,97old fingerprints/private preclaim baseline
and all original source/preexisting shared/scratch rows remained equal.

Earlier attempts25f3 and952 remain unqualified. The owning fixture control is
a postgres administrative session; the former TEST-database assumption was
corrected in child/Protocol. A separate post-containment DQL diagnosis found
inet::text returning127.0.0.1/32; pg_catalog.host(client_addr) matches the strict
bare IPv4 consumer, preserving port/PID/birth/OID/state/count checks. Separate
diagnosis/cleanup did not rewrite either failed report or its historical unknown.

A separate reviewed exact cleanup then removed only databaseOID1368276 and
scanner-roleOID1372186. Fresh RO proof checked global client absence, both
witnesses absent,103tables/97fingerprints, private preclaim digest322a1850,
all8canonical claim BooleansTrue, two quarantined uploads/no extra FK and exact
8ACL edges. Role COMMIT and plain database DROP ACKs,3normal closes,1done helper
Task and6root RO reads preceded full ORIGINAL DEV/TEST/source/shared/scratch
restoration. The accepted report-fsync/hash/source publication sample was7.032s
inside the original45s; matching publication and externally observed root exit0
complete this cleanup evidence. No FORCE/CASCADE/DROP OWNED/PG signal/service
action or product-poison reset occurred. DEV/TEST remain0028/83tables with the
same7433/60315rows.

Separate focused pure profiles passed31launcher/68child/452root-helper cases
(551 within that source chain),124host-projection cases and375cleanup controls.
They are separate profiles, not additions to full1996 or actual-fault counts.
Source chain: `work/run_media_scan_store_actual_wire_ack_loss_fifth_draft.py`,
FOURTH child/Protocol and THIRD root observer; cleanup source:
`work/media_scan_store_wire_qualified_ack_loss_exact_cleanup_draft.py` plus
`work/run_media_scan_store_wire_qualified_ack_loss_cleanup_draft.py`.
Exact paths, hashes and limits are in [verification](verification.md#actual-selected-commit-ack-loss-and-exact-cleanup).

Competing workers, product recovery/integration, permanent0031
migration/catalogue/bootstrap policy, nonempty encrypted0031 restore and startup
remain separate gates. INTEGRATION_APPROVED stays false; AV/ready/download stay
closed. The full1996 backend suite was not rerun, and the owner goal stays active.
