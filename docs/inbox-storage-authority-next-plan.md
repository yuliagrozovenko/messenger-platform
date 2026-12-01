# Storage authority 0028 cutover and remaining gates

**TEST/DEV0028 locally qualified; M1 remains open. 2026-10-18.**
Full backend regression passed1996 tests,0 skipped,7warnings in1668.45s.
Migration0028, its fixed SQL/model source and caller cutover are installed.
The fifth owned scratch
rehearsal passed 2 tests in 9.71s (`work/storage-migration-fifth.log`). TEST has
since upgraded with all79 prior tables/53344rows preserved against encrypted
checkpoint `c1f7f0cd697f4a29a95bd30ba5118dc3`. DEV upgraded from encrypted
checkpoint `1460c29cb13145b0a8cad82b0b7b5053`, preserving79tables/7381rows.
New-schema encrypted restore `5f7ed61c33924cd78196e682335f1ced` passed with
83tables/7433rows/70FORCE RLS and all four authority tables nonempty; source
unchanged and marked clone removed. Ruff and model/schema drift checks passed.
The exact implemented boundary and separate focused results are
described in [Inbox storage authority](inbox-storage-authority.md).

The first scratch attempt lacked synthetic mention authority; second/third
exposed the same composite coercion42846 defect, and fourth exposed PL/pgSQL
CASE syntax42601. Root repaired the unapplied source/seed before the fifth pass.
Failed logs are preserved as `work/storage-migration-first.log` through
`work/storage-migration-fourth.log`. The TEST preservation controller report is
`work/storage-test-upgrade.json`; its initial catalog-validation-pending field
records its capture-time state; the later restore and actual catalog validation
are separate evidence in [verification](verification.md).

The [media components](media-components.md) do not reserve or store uploads.
Before [M1](inbox-media-next-plan.md) can admit bytes, existing Inbox and media
growth must compete under one current workspace storage cap.

The implemented0028 source covers storage authority only. Upload/blob allocation,
dedicated scanner proofs and authenticated download follow in separate migrations.
Those later revision numbers are not reserved. Applied migrations0022–0027 remain
unchanged, and every forward upgrade requires a preserved nonempty checkpoint.

## Exact occupancy and compatibility

Keep the current policy1 Inbox meter and its retained-byte meaning. Its exact
source is retained note-revision body bytes, retained saved-reply-revision
title+body bytes, and canonical immutable change metadata. All retained revisions
count until their actual body is NULL; archive/redaction/expiry alone releases
nothing. Parent/current text is not charged twice. Its seven counters remain:
notes; combined note/reply revisions; mentions; read markers+mention receipts;
labels; saved replies; changes.

The source adds an owner-protected, incrementally derived shadow of these eight
dimensions. Deferred guards on source and cache changes compare current rows.
The shadow proves the old meter; it is not a second charge. Independent full
reconstruction remains part of migration/restore/audit, not every HTTP request.

The cap expression includes old Inbox retained bytes plus media payload/metadata
reserved and retained bytes. All four media fields are hard-zero placeholders
in0028; no media allocation or reserve→retained capability exists yet. Positive
growth requires a fresh locked cap check. The source has no universal
occupancy≤cap guard, allowing downgrade, period rollover, zero-byte work and
physical Inbox purge while over cap. Future media conversion must preserve that
property in its own capability. This is still a partial logical meter; indexes,
WAL, encryption, backups, message history, authority-proof rows and other
operational overhead need separate bounds.

Canonical metadata must preserve the existing Python compact, sorted-key UTF-8
JSON envelope exactly. Migration0028 imports an immutable snapshot of the
qualified pure SQL helpers, not the live draft module. Their existence alone
does not seal a meter or prove a row persisted.
The compatibility domain is integer/string/bool/null/object/array, with explicit
depth/node/key/array/byte bounds. JSONB cannot recover original exponent spelling;
unsupported historical representations must stop preflight instead of being
silently normalized or rewritten. The old SQL receipt limit is32768bytes, wider
than the current application's16384-byte admission limit.

Before0028 work, root's read-only Python inventory of DEV passed for61 retained receipts:
max917 canonical bytes,49 nodes,depth3,18 object keys,1 array item; every stored
metadata byte count matched. TEST had0 retained receipts after its owned fixture
cleanup. This is existing-data inventory, not SQL encoder execution, meter
backfill, nonempty new-schema restore or a migration result.

The separate pre0028 SQL codec subsequently passed58 actual PostgreSQL checks in10.35s.
Its four functions were also created inside one owned DEV transaction: all61
existing receipts produced exact Python-equivalent bytes and stored byte counts.
That transaction was rolled back; all four function signatures were absent afterward.
Independent comparison with encrypted checkpoint8e5cc11472954b96bc16034151b7cdd8
then matched every count/hash across79tables/7381rows and the existing payment,
financial, collaboration and realtime protection definitions. This qualifies
the pure codec component. It is historical0027 evidence, not0028 authority,
grant, preservation or restore qualification.

Bounded SQL cannot rely on `LIMIT` alone to bound a key-returning function's
internal work. PostgreSQL18's `jsonb_object_keys` materializes keys on its first
call; empty non-text JSONB extraction returns a flat datum. A separate flat-input
bound must precede key enumeration, with actual compressed/TOAST tests.
[PostgreSQL JSON function source](https://github.com/postgres/postgres/blob/REL_18_STABLE/src/backend/utils/adt/jsonfuncs.c).
Plain `pg_column_size` can observe compressed storage rather than the expanded
value. [PostgreSQL datum-size source](https://github.com/postgres/postgres/blob/REL_18_STABLE/src/backend/utils/adt/varlena.c).
Parameter/de-TOAST allocation remains outside the codec's resource boundary.

## Capability cutover and cleanup

Caller source replaces runtime's direct meter INSERT/UPDATE with sealed
`inbox_storage_prepare` and `inbox_storage_charge` in the same rollout as the new
grants. The NOLOGIN function owner has no inbound/outbound membership or
domain-table ownership. Runtime has no outgoing membership or direct access to
the four new protected tables. Fixed functions receive only their exact grants
and FORCE-RLS owner policies. The migration rejects unexpected owner privileges,
creator default ACL leakage and effective old-meter mutation rights; six trigger
helpers validate exact public relation OIDs to reject TEMP basename spoofing.
No writable GUC establishes a storage exemption or scanner authority.

Preserve lock order: account→scoped parents→sorted IAM→prepared realtime streams
→subscription/current period→old Inbox usage→new usage→feed budget. All existing
Inbox writers must prepare usage before source changes, including zero-byte
commands. Insert the immutable receipt before its exact charge and flush deferred
constraints only after source/charge/feed work, then recheck original authority.

The over-cap redact/archive exemption binds one owner-generated first terminal
transition to its one exact canonical receipt of at most16KiB in the same
server-derived top-level transaction, including SAVEPOINT writes. New birth
proofs disable the exemption for creation+archive in one transaction. New receipt
proofs prevent historical receipt rebinding and enforce one charge; affected
parent guards require every create/edit/terminal receipt. Label archive cannot
also rename or recolor the label. Replay/no-op cannot mint another exemption.
Existing sealed purge retains its decrement authority and updates the shadow
through source hooks without releasing bytes twice. Legacy exhausted row
ceilings still constrain cleanup; no retroactive cleanup headroom is promised.

For future media, reserve one payload plus a64KiB metadata envelope at intent.
The proposed sheet defines24 immutable slots at≤2KiB each plus16KiB fixed spare
headroom, hard maximum32slots. It includes3claims,9bounded results and terminal/
delete/purge/settlement facts. Preserve mandatory cleanup headroom until those
facts commit; no generic append API may consume the spare budget. These are
proposed limits, not implemented allocations or measured capacity.

The initial source freeze passed static compile/lint and independent review;
those checks did not establish SQL execution correctness. The fifth scratch
run then passed nonempty0027→0028 preservation, malformed-metadata rejection,
counter/role/codec checks and physical purge with billing locked plus its
zero-release repeat. Still pending here: encrypted pre-upgrade checkpoints,
TEST application and focused qualification;
new-source/cache/receipt/defaultACL/TEMP forgery and concurrent-cap/cleanup tests;
previous-head DEV preservation; exact installed roles/grants/constraints; full
regression; and nonempty encrypted restore retaining function ownership. Only
root-owned execution reports can close those gates. The existing1000-account
capacity failures and full A–F gates remain separate.
