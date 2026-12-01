# Scanner SQL: locked preflight and rollback prototype

2026-10-24 Asia/Novosibirsk. This is an additive local implementation towards
the [scanner authority contract](media-scanner-authority-contract.md). Schema31
has no Alembic migration, adapter or startup consumer yet. Media remains
default-off; antivirus remains `not_run/av_gate_closed`. No ready/download,
provider send, feed event or new billing charge is produced by this slice.

## Packaged previous-schema policy

`messenger_platform_api._media_scan_previous.assert_previous_catalog` verifies
the actual0030 schema before prospective new DDL. It runs on the caller's
SQLAlchemy synchronous connection inside `AsyncConnection.run_sync`, with the
real postgresql+asyncpg numeric-dollar driver. It neither opens a connection nor
changes settings, acquires locks, repairs a domain or controls the transaction.

Admission requires an active READ WRITE READ COMMITTED transaction, the exact
administrator/database, `pg_catalog,public` search path, bounded statement/lock
timeouts, and AccessExclusive locks on the account table and all19 protected
old media/ownership/storage tables. The caller must also establish writer and
privileged DDL quiescence, any additional parent locks and the original command
budget. The twenty verified relation locks alone do not establish those facts.

All31 genuine schema-only groups retain actual head0030. The collector checks
the same backend, database OID, settings, SQLAlchemy RootTransaction, locks and
actual `pg_current_xact_id()` before/after collection and after the validator,
including validator failure. A raw COMMIT/BEGIN can leave the Python transaction
object unchanged; the server xid8 detects this discontinuity. A nested savepoint
does not change the top-level xid8 and remains valid.

The public assertion uses a fixed packaged policy. Its17 synchronous validator
functions, constants and error class come from the frozen0030 independent
checker; only three catalogue imports become relative. Approved0028/0029/0030
literal catalogues are copied, and the two bounded Boolean-parser functions are
preserved. No expected pin comes from current authority SQL or models. This
closure is included by the existing Docker `COPY apps/api` and needs neither
scripts/ nor work/ at runtime. Docker images themselves were not built here.

The lower-level collector/explicit trusted-callback API supports qualification.
It is not a substitute for selecting a trusted validator. Existing public
0028/0029/0030 collectors and exact-head guards are unchanged; the old RO/RR
collector is not proxied as RW/RC. `INTEGRATION_APPROVED=False` retains the gate
against installing or activating the prospective0031 migration.

The0029 working catalogue has6794 CRLF line endings. Its raw reviewed/copy hash
is `8ea563fcadd247bfb503bc1e641aade7678a63ecfb411d036cdda969fcc70877`;
canonical LF is `d71fd8f03d9623f386f75cc73ec917fd69aed34d46fba2a6177882426a1d6401`.
Packaging tests pin LF source bytes to match `.gitattributes` and preserve AST,
literal contents and all other bytes. Neither historical catalogue nor runtime
policy was edited for this portability check.

## Prospective SQL and actual scope

`media_scan_0031_sql.py` builds finite statements for five tables,31 functions
and ten triggers. It is not imported by a migration or service entry point.
The seven scanner RPCs cover discovery, exact claim/lookup, authenticated
envelope read, observation lookup, capture, no-verdict finish and projection.
Immutable facts, derived controls and prepaid virtual cells follow the contract;
the old upload stays quarantined and its old job stays pending.

The first real prototype exposed a declared-return-type defect: the request
digest helper inherited JSONB while returning a text SHA-256. PostgreSQL tried
to parse the bare hexadecimal digest as JSON (`22P02`). Its result is now
explicitly TEXT. The original unintegrated draft, failed attempts and sanitized
diagnostics are retained; the old authority SQL was not changed.

The final tests use fresh UUID-named, comment-marked disposable databases made
by the existing0030 fixture. Two true encrypted synthetic uploads are committed
through the old process-bound RPCs before a prototype transaction begins. In
that transaction the test verifies the real0030 catalogue, creates the new
NOLOGIN scanner role/DDL/grants and advances the actual uncommitted head to0031.
It checks narrow-role denials, absent lookup without acquisition, exact claim,
per-account unsettled limit, AEAD decryption, synthetic capture/replay, separate
projection/replay, cold metadata lookup and cleanup-only/replay.

No native inspection occurs inside this SQL transaction. The scripted structural
input is a rejected observation, not evidence that the encrypted TXT was
physically inspected. Native worker/inspection qualification remains separate.
All calls use one account, and deferred constraints are drained then reset
between mutations. There is no concurrency or committed ACK evidence here.

All97 old nonrevision table fingerprints remain exact during the prototype.
Rollback restores all98 old table fingerprints and all31 old catalogue groups;
the new global role, DDL, grants, revision change and scanner rows disappear.
The fixture then removes only its own marker-verified database.

## Verification and remaining gates

- **125 pure checks,0 skipped,0.67s**: scope/driver boundaries, fixed errors,
  callback fencing, closed results, source packaging and Boolean precedence.
  The earlier draft117 and first packaged125 are separate historical runs.
- **4 PostgreSQL checks,0 skipped,29.15s**: packaged rollback prototype, two
  actual COMMIT/BEGIN/relock negatives (validator success/failure), and a missing
  domain cutover-lock negative. Real savepoint continuity is checked positively.
- DEV remains0028/83tables/7433rows; TEST remains0028/83tables/60315rows. Complete
  pre/post catalogues, counts and fingerprints match; scratch inventory returns
  to baseline even for all failed prototype attempts. Retained qualified media
  source/restore databases were not used for mutation or new rehearsal.

Local evidence: `work/media-scan-previous-packaged-pure-second.json`,
`work/media-scan-previous-packaged-pg-first.json`, their logs and four diagnostics;
source review `work/media-scan-previous-packaged-review-first.md`; earlier
unintegrated prototype pass `work/media-scanner-0031-prototype-seventh.json`.
The full1996 backend suite was not rerun. These focused counts must not be added
to it as a new full-suite result.

Before installing0031, capture and independently approve its full real catalogue
and matching schema dump on an owned clone. Implement explicit installation-
phase and public31 guards, scanner-role pristine preflight, old-history/source
audits, migration, bounded SQL adapter, startup admission, races/lost ACKs and
nonempty encrypted0031 restore. Historical/foreign process domains must retain
their old identities and fail fresh operational admission. Full M1, AV readiness,
physical ownership recovery, download/UI/reply-to and the full A–F owner scope
remain open.
