# Scanner0031 installation boundary

The prospective installation now has a packaged synchronous query layer, a
separate pure policy for POST_DDL_PRE_STAMP, and an original-transaction owner
check. They are library components; no0031 Alembic revision, startup or LOGIN
transition is registered. DEV/TEST remain0028. The RW/RC pre-stamp boundary and
known rollback have passed the owned PostgreSQL rehearsal below. A subsequent
supplied-connection Alembic rehearsal also passed a real0031 stamp, callback
rollback, installation COMMIT and independent committed40-family observation.
Permanent migration registration, restore and startup remain open.

## Fixed phases and real revision

| Phase | Real Alembic head | Required observation |
|---|---|---|
| PRE |0030|Genuine previous0030 catalogue, scanner absent, original transaction and parent/head locks|
| Bind created scanner |0030|Caller has acknowledged fresh CREATE ROLE NOLOGIN; the observed OID/flags match the retained OID|
| POST_DDL_PRE_STAMP |0030|Target0031 structure, complete31local+6shared+3supplement evidence, original transaction and all required locks|
| POST_STAMP |0031|The same checker, original connection/RootTransaction/top-level XID,26locks and bound NOLOGIN role; complete committed40-family policy|
| Committed observation |0031|Independent public RO/RR collector after acknowledged installation COMMIT; observed in the owned rehearsal below|

`phase_policy.validate_post_ddl_pre_stamp_evidence` requires real0030 and all
thirty non-head local pins from the independent0031 profile. It applies the
same semantic ACL, role/shared identity, operational index, exact eight scanner
dependencies and controlled-setting crosslinks. It neither copies nor rewrites
the input head. Its public signature has no expected-head override. Existing
public committed policies continue to require actual0031.

`catalog_queries.collect_local` and `collect_shared` contain the independent
literal SELECT bodies, with synchronous reader calls. AST parity compares all
four data functions, SQL strings, binds, casts, role/object scopes and constants
against the reviewed RO source. Exactly four opening RO/head0031 statements
are removed from the data layer. The later actual head SELECT remains. The raw
query functions do not establish a transaction, deadline, phase or policy pass.
Supplement SELECTs retain their existing independent literal definitions.

## Caller protocol

`installation_boundary.ScannerInstallationCheck` is constructed on an already
active SQLAlchemy postgresql+asyncpg sync connection inside Alembic or
AsyncConnection.run_sync. Construction performs no SQL; the caller retains the
object before invoking its first method. The same object spans the complete
PRE, fresh role creation, additive DDL and POST sequence.

The caller establishes LOCAL statement/lock timeouts of at most2s/1s and holds
AccessExclusive locks on the existing twenty cutover relations plus
alembic_version. It then calls `check_previous()`, performs and acknowledges
fresh CREATE ROLE NOLOGIN in that transaction, obtains its OID, and calls
`bind_created_scanner(role_oid=...)`. After additive DDL and SET CONSTRAINTS ALL
IMMEDIATE, it calls `check_post_ddl_pre_stamp()`. That method also requires the
five new tables' AccessExclusive locks:26 required relations in total. Extra
normal locks are allowed. The checker never obtains these locks itself.

After the caller/framework actually changes the version to0031 in that original
transaction, `check_post_stamp()` is admitted once from `postchecked`. It reads
the actual head and applies the committed40-family policy, with the original
transaction/XID,26locks and bound role. It never substitutes an expected head,
stamps a version or commits. Its final witness follows all head/lock/role reads;
ordinary validation failures retain that final check, while stopped/cancelled
readers issue no follow-up SQL.

The fixed four restricted roles are internal to this checker. Every scope
read verifies postgres current/session users, exact database/OID, backend,
UTF8, search-path schemas, TimeZone, RW/READ COMMITTED, bounded settings and
the original top-level xid8. The active Python RootTransaction object must
also remain identical. A raw COMMIT/BEGIN can preserve that Python object;
the server XID prevents it from substituting for the original transaction.
The final XID read follows all head/lock/role boundary queries. A legitimate
savepoint preserves the top-level XID. RC snapshots may change between reads;
the checker makes no stable-snapshot claim for this phase.

PRE uses the packaged previous0030 literal data functions and frozen pure
validator through the new bounded reader. It does not enter an unbounded
legacy collector transport. POST uses the packaged31+6 queries and three
supplement queries, then the fixed pre-stamp policy. A finally check verifies
the original witness after pure validation returns or raises, unless the
reader has already stopped on an unknown or expired operation.

Global writer/DDL/role quiescence remains a caller obligation throughout the
cutover. Relation locks do not freeze global catalogues or all public
functions/indexes. A supplied role OID does not prove CREATE provenance: the
calling installation owner must retain the CREATE acknowledgement and forbid
implicit reuse of an existing cluster role. This component grants no role
reuse, LOGIN, COMMIT or later-transaction admission.

## Deadline and retained ownership

The original absolute monotonic deadline is immutable through the public API.
The reader checks the connection/transaction and at least two seconds remaining
before and after each SQL dispatch. Numeric-dollar binds go directly to the
actual asyncpg dialect. Raw results and materialized rows are retained before
late postchecks. Known returned results receive explicit local Result.close;
unknown/late results remain retained. No connection close, cancellation,
retry, transaction control or rollback is performed by the checker.

Wrong-phase/reentrant refusal stops the original reader too, so a pending
driver return cannot revive it. Every failed check is terminal. Driver/query
diagnostics become fixed errors without SQL, row values or credentials;
caller cancellation propagates. The caller retains the original task and
connection and decides containment or known rollback after physical settlement.

## Current evidence

The independent query/phase profile passed113 scripted/inert cases. The
transaction/ownership profile passed78 scripted cases, covering top-XID
restart across PRE/POST and during the final role query, validator return and
raise, savepoint, phase/role/lock/scope drift, deadline/raw-return retention,
bad result close acknowledgements, reentrant refusal and cancellation from the
driver or either validator without follow-up SQL. The boundary profile
stubs collectors and pure policies with deliberately incomplete metadata; it
does not qualify SQL, CREATE, a transaction, global quiescence or real40-family
installation. The pure phase profile separately uses the captured local
fixture plus synthetic shared/operational fixtures.

Independent source review:
`work/media_scan_0031_installation_boundary_review_first.md`, SHA256
`dd8bbc3b92e927a3c074d56f834afba474d8a200b4a3f3c7af07018c67c32bb5`.
Four review findings were fixed before boundary qualification: sticky close
failure, terminal phase admission, final XID ordering, and reentrant stop.
The combined twelve-suite profile passed706cases/0skips in87.36s. After adding
the cancellation guard, the complete boundary profile passed78cases/0skips in
0.70s, including the ordinary validator-exception/finally regressions. These
are separate runs. Full repository Ruff passed on the final source.
The cancellation delta has separate independent source review:
`work/media_scan_0031_installation_boundary_review_second.md`, SHA256
`c42d99bae372073203a50c55b2d89b1c8a3fbcf2fa1138993dae292063d39c2d`.

## Owned PostgreSQL RW/RC rehearsal

The separate run `34cdd3071d1048ee8c2a6de48790086e` completed with external normal
exit0 on parent1334233. A fresh marked0030 clone contained two synthetic AEAD
quarantined uploads before its original97-table baseline was recorded. All
four cases used the actual SQLAlchemy+asyncpg connection, packaged queries and
pure policies, within one original120-second profile deadline.

| Case | Observed result before explicit known rollback |
|---|---|
| raw_restart |PRE reads completed; raw COMMIT/BEGIN preserved the Python transaction objects, settings and21 locks were restored, and only the top-level XID changed. The guard rejected before role creation.|
| policy_rollback |A fresh marked NOLOGIN role and full target DDL were installed with real head0030. An added table SELECT grant produced the exact pre-stamp policy error, with original scope unchanged and all result buffers closed.|
| savepoint_rollback |SAVEPOINT/ROLLBACK TO/RELEASE preserved the original XID; full target31+6+3 evidence passed with real head0030.|
| previous_recheck |After all DDL rollbacks, the complete frozen previous0030 catalogue passed again.|

Each case obtained normal rollback, connection-close and pool-disposal returns.
Four independent RO/RR audits then confirmed head0030, the same97 row hashes,
absence of all five scanner objects and scanner absence by name and every
created OID. The two role creations were rolled back. One plain owned database
DROP was acknowledged; initial and final full sources/scratch/shared baselines
matched. Six raw normal closes, eight baseline RO COMMIT/closes and six completed
RootReads were confirmed. No resources from this run remain.

The raw-restart control committed only its pre-DDL reads/XID allocation. No0031
version stamp or installation commit occurred. Legacy fixture setup and upload
helpers remained retained aggregates; their internal SQL is not individually
bounded by the wrapper. External global quiescence remained a caller condition.

Root rehashed599 guarded inputs and four current external runtime files, all
artifact links and full baseline equality after actual normal exit. Evidence:
`work/media-scan-rw-rehearsal-root-exit-first.json`, SHA256
`55498db7b4cda1a38aa88de5078a61404251ad1ff819334fab803588fe5b9e87`.

## Genuine Alembic rollback and installation COMMIT

On6November2026 run `0a2b89accab5408fa61918d3e4c18507` on clean3563516 used a
separate three-source qualification graph and the public `alembic.command.upgrade`
with its explicitly supplied SQLAlchemy connection. The graph's0030 anchor was
never invoked. This graph is not registered in the application's migration tree.
Both declared cases used an original120-second deadline and a fresh marked clone
with two synthetic encrypted quarantined uploads and an independent97-table
baseline.

PRE was established before Alembic's first head read. Its real revision body
created a fresh marked NOLOGIN role, executed target DDL and passed full40 with
actual head0030. Alembic then issued its own Core version UPDATE. Its
`on_version_apply` callback checked the genuine0030-to0031 migration metadata,
one upgrade/callback, actual resulting head0031 and the original transaction,
then passed `check_post_stamp()`. A physical head/XID check followed command
return or unwind before finalization.

The first callback deliberately raised one retained exception instance only
after the post-stamp check. The known unwind obtained explicit outer rollback,
normal connection close and pool disposal. A separate RO/RR audit confirmed
head0030, the same97 hashes, no five scanner relations and no created role by
name/OID. The positive case repeated PRE with a different fresh role, obtained
normal command return and explicit outer COMMIT/close/disposal. Its durable
positive-commit journal preceded independent RO/RR full40, unchanged97 hashes
and five empty scanner tables.

`cursor_boundary.CursorDispatchBoundary` observed before/after cursor events on
the exact original connection and filtered its Engine error hook. Each case
recorded290 normal dispatch/returns:2Core SELECTs,1Core UPDATE and287driver
statements, with no pending/unknown/stopped state; listeners were detached before
outer rollback/commit. These are cursor-return observations, not acknowledgements
for inaccessible framework-private Result.close calls or native transaction
control. The latter has separate explicit owner acknowledgements.

A fresh second RO/RR40 digest check preceded exact cleanup: only7RPC EXECUTE
grants and schema USAGE were revoked, the NOLOGIN role was dropped and committed,
then one plain owned database DROP was acknowledged. All5raw closes,8baseline RO
COMMIT/closes,6RootReads and2SQLAlchemy close/dispose pairs completed. The initial
and final full sources/scratch/shared sections match; no resources remain.
Original role OIDs1401041 and1401330 are absent. The actual original process
exited normally with code0; no failure, PARK or retry occurred.

The final component profile passed168cases/0skips in0.93s:78previous boundary,
55post-stamp and35cursor-observer cases. Separate fake helper/controller controls
passed42/0.60s and78/0.63s; these do not qualify PostgreSQL/framework behavior.
Ruff and cold imports with zero database attempts passed. Independent static
review covers the frozen helper, graph and controller. Root rehashed647 guarded
inputs,4current external runtime files and all artifact links, compared complete
baseline sections and independently reapplied the committed40-family policy to
saved raw metadata after normal exit. Selected pins do not establish a complete
interpreter dependency closure.

Root exit receipt: `work/media-scan-alembic-root-exit-first.json`, SHA256
`22df52f2ea066644633c2e62ee532eb1e98f87760a50457f28d1ec122bf7ff65`.
Candidate SHA256:
`4e26b08ece44482bea1878380689f50fc3846d48d47da95903a17f1dce474354`.
Legacy fixture setup/upload helpers remain retained aggregates; external global
quiescence remains a caller condition. No ACK-loss fault injection is claimed.

Permanent registration still waits for compatible schema dispatch/source audit,
complete migration integration, global role policy and nonempty0031 restore/
startup support. AV, ready and private download remain separate open gates.

The separate [read-only metadata comparison](media-schema-comparison.md) now
has an actual PostgreSQL result for both exact heads: zero differences on0030
and0031 and one deliberately introduced column difference. It does not register
the permanent graph or change the installation guard's phases.
