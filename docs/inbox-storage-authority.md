# Inbox storage authority (0028)

**Locally qualified TEST/DEV0028, 2026-10-18; M1 and release remain open.**
This page describes the0028 cutover and its owned PostgreSQL checks.
The full backend passed1996 tests,0 skipped,7 warnings in1668.45s against
the unchanged24-file source freeze. Exact evidence and historical failures
are recorded in [verification](verification.md).
The historical codec evidence and remaining rollout gates are retained in
[the storage plan](inbox-storage-authority-next-plan.md).

The fifth owned scratch run passed 2 tests in 9.71s: a static contract and the
nonempty0027→0028 rehearsal with preservation, rejected malformed metadata,
counters/role/codec checks, and physical purge while billing was locked plus
its zero-release repeat. See `work/storage-migration-fifth.log`.
TEST has since upgraded to0028 against encrypted checkpoint
`c1f7f0cd697f4a29a95bd30ba5118dc3`: all79 prior tables and53344 rows were
preserved, except the expected migration-version value. DEV also upgraded from
encrypted checkpoint `1460c29cb13145b0a8cad82b0b7b5053`: all79 prior tables and
7381rows were preserved, including their hashes except the migration version,
and prior payment/financial/realtime protections. A new marked synthetic tenant
then populated all four authority tables without changing any prior row.
Encrypted restore `5f7ed61c33924cd78196e682335f1ced` verified83tables/7433rows/
70FORCE RLS, exact ownership/ACLs, source/cache/shadow and paid cleanup bindings,
negative runtime probes and physical purge exactly once. Source hashes remained
unchanged and the marked restore clone was removed. These are local checks.

Seven additional owned scratch ACL/receipt regressions passed in27.02s. The first
head profile had102passes/1failure in90.26s: the cap race's test incorrectly
required each queued waiter to name the lock holder directly. The repaired
test observes the actual owned blocking chain and passed separately in5.00s.
The strengthened catalog rejection profile passed21checks in5.94s; nine source
audit/legacy-fixture checks passed in41.67s. These overlapping focused profiles
are separate evidence, not an additive full-suite result. The completed full run
is `work/storage-python-full-first.log`; source freeze
`work/storage-full-source-freeze.json` has SHA256
`8382efc90bb8ca5116df255b91da11134d5b73fa9af8560eb7a86658e0b768c9`.

The first attempt lacked synthetic mention authority; the second/third exposed
the same composite coercion42846 defect at preflight/receipt-hook seams; the
fourth exposed PL/pgSQL CASE syntax42601. Root repaired the unapplied SQL and
seed. Those failed attempts remain in `work/storage-migration-first.log` through
`work/storage-migration-fourth.log`; their history is not replaced by the pass.

The source consists of migration `0028_inbox_storage_authority.py`, the fixed
`inbox_storage_0028_sql.py` authority SQL, `inbox_storage_models.py`, and the
immutable `storage_canonical_0028_sql.py` codec snapshot. Caller source switches
existing Inbox writers to prepare/charge capabilities in the same rollout.
Applied migrations0022–0027 and their function definitions are unchanged.

## Eight source dimensions

The policy1 wire meter remains `inbox_resource_usage`. Its eight dimensions have
these exact sources; the new protected shadow is not a second charge.

| Old meter field | Protected shadow field | Exact source |
| --- | --- | --- |
| `retained_content_bytes` | `inbox_measured_bytes` | Retained note revision original bytes + retained saved-reply revision original title/body bytes + immutable canonical change metadata bytes |
| `notes` | `inbox_measured_notes` | All `inbox_notes` rows |
| `revisions` | `inbox_measured_revisions` | All `inbox_note_revisions` + `inbox_saved_reply_revisions` rows |
| `mentions` | `inbox_measured_mentions` | All `inbox_note_mentions` rows |
| `markers` | `inbox_measured_markers` | All `inbox_read_markers` + `inbox_mention_receipts` rows |
| `labels` | `inbox_measured_labels` | All `inbox_labels` rows |
| `saved_replies` | `inbox_measured_saved_replies` | All `inbox_saved_replies` rows |
| `changes` | `inbox_measured_changes` | All `inbox_changes` rows |

Retained revision bytes count only while that revision's `body IS NOT NULL`.
For saved replies, `original_content_bytes` is UTF-8 title bytes plus body bytes.
Parent/current text is not charged again. Redaction, archive and expiry alone
release no bytes; purging a body does not decrement its revision row count.
Archived parents, old versions, mentions, markers and immutable receipts remain
in their respective row counts.

Source hooks add these exact deltas to the shadow. Deferred guards on source,
old cache and shadow changes compare the current eight-dimensional rows at
constraint flush. They do not compare an intermediate trigger `NEW` snapshot.
A positive charge without matching source, or a nonzero source delta without
its matching charge, cannot satisfy the final equality. Normal commands perform
no full-tenant source SUM.
Independent full reconstruction remains an upgrade/restore/audit responsibility.

The logical meter excludes indexes, WAL, encryption, backups, message history,
the fixed authority-proof rows and other operational overhead. It is not a
physical database size or complete workspace storage measurement.

## Four protected tables

All four new tables have FORCE RLS and remain owned by the migration
administrator. Runtime has no table or column privileges on them.

| Table | Retained authority |
| --- | --- |
| `media_resource_usage` | One row per metered tenant: eight measured Inbox dimensions, four hard-zero media fields, policy1 and a server-written `prepared_xid` |
| `inbox_storage_births` | One row per new note/label/saved reply, binding its scoped parent to the top-level transaction that created it |
| `inbox_storage_receipt_charges` | One row per newly inserted change receipt: scoped receipt identity/sequence, insertion transaction, exact canonical bytes and one false→true charge |
| `storage_cleanup_transitions` | One owner-generated first terminal transition per scoped parent, with terminal version/transaction and its single bound receipt |

Birth and terminal rows use family-specific scoped foreign keys. Receipt proofs
bind both the receipt ID and its tenant/account sequence; deferred checks confirm
they name the same receipt. Three unique scoped object/version indexes bound
note, label and saved-reply receipt lookups and prevent duplicate version facts.

Migration preflight verifies every existing canonical receipt length and fully
reconstructs the old eight-dimensional meter. It refuses mismatches instead of
repairing source or cache. Only after preflight does it backfill the shadow from
the proven old meter. It does not mint active birth, charge or cleanup proofs
for historical rows. Historical terminal parents are inert; a historical receipt
cannot later become a current transaction's charge or cleanup proof.

`pg_current_xact_id()` supplies top-level transaction identity, stored exactly as
`numeric(20,0)`. A SAVEPOINT insertion still binds to that top-level identity.
Caller timestamps, row `xmin` and mutable session flags establish no exemption.

## Prepare, charge and transaction order

Runtime receives EXECUTE on exactly two storage entry points:

```sql
public.inbox_storage_prepare(tenant_uuid uuid)
    RETURNS public.inbox_resource_usage

public.inbox_storage_charge(
    tenant_uuid uuid, bytes_delta bigint,
    notes_delta bigint DEFAULT 0, revisions_delta bigint DEFAULT 0,
    mentions_delta bigint DEFAULT 0, markers_delta bigint DEFAULT 0,
    labels_delta bigint DEFAULT 0, saved_replies_delta bigint DEFAULT 0,
    changes_delta bigint DEFAULT 0, receipt_uuid uuid DEFAULT NULL)
    RETURNS public.inbox_resource_usage
```

Prepare requires the canonical tenant argument to match the existing tenant
context, locks the subscription and its current period, initializes/locks the
old usage row, then initializes/locks the shadow. Only then does it write the
current top-level `prepared_xid`. Source hooks reject positive or zero-byte
mutation unless that transaction marker matches; merely finding an existing
usage row is not preparation. Physical revision purge has the separate
authenticated path below.
The tenant GUC supplies scope only; it cannot manufacture storage or cleanup
authority. These SQL capabilities do not replace application actor/MFA checks.

Charge accepts only nonnegative typed deltas. For a receipt charge, all other
row deltas must be zero, `changes_delta` must be1, and `bytes_delta` must equal
both the recomputed canonical bytes and stored receipt length. The receipt must
have been inserted in this top-level transaction and must not already be
charged. Its protected proof changes from false to true exactly once.

Callers preserve account→scoped parents→sorted IAM→prepared realtime streams
→subscription/current period→old usage→shadow→feed budget lock order. In
particular, sorted label locks precede usage preparation. Zero-byte writers,
including existing marker/receipt updates, also prepare before source mutation.
Callers retain existing subscription-expiry behavior, insert the immutable
receipt before charging it, append required feed work, flush deferred constraints,
then recheck original authority and the fresh database clock before commit.

Ordinary positive byte growth is checked against the fresh locked subscription:

```text
old Inbox retained bytes + bytes_delta
+ media payload reserved + media payload retained
+ media metadata reserved + media metadata retained <= storage_bytes_limit
```

There is no universal occupancy≤cap constraint. Downgrade, period rollover,
zero-byte work and physical retention cleanup can proceed while existing
occupancy exceeds the cap. Future reserve→retained conversion needs its own
bounded capability;0028 implements no such media conversion.

Legacy row ceilings remain100000 notes,500000 combined revisions,1000000
mentions,200000 markers and1000000 changes. Existing catalog guards keep1000
labels and1000 saved replies per account. The shadow checks nonnegative finite
values without preempting the charge RPC's legacy row-limit error.

The caller maps the exact `inbox_storage_limit` server error to HTTP409 and
`inbox_resource_limit` to HTTP429. Scope failures use SQLSTATE42501; invalid
charges, unpaid receipts, cleanup bindings and meter mismatches fail closed
with fixed23514 errors. Database details and user payloads are not API messages.

## First terminal cleanup and unchanged purge

Only `note_redact`, `label_archive` and `saved_reply_archive` can receive the
over-cap metadata exemption. The source transition must be the parent's first
terminal change, and its owner-created proof must bind one newly inserted,
exactly charged receipt in the same top-level transaction. Tenant/account,
object family/ID, conversation where applicable, action and terminal version
must all agree. The receipt has empty resource metadata and at most16384
canonical bytes. Note/reply terminal revisions must carry the matching
redact/archive action with zero original bytes and no body/title.

First label archive cannot simultaneously change name, name_key or color.
Same-transaction birth disables the exemption; creating then archiving a new
parent cannot masquerade as cleanup of earlier retained data. Deferred parent
guards also require the charged create/edit/terminal receipt for each affected
version, including exact label name/color metadata on create/edit. An old
receipt naming a future version cannot be reused as its later cleanup receipt.

These binding requirements apply under cap too. Replay/no-op cannot mint another
transition or charge. Exhausted legacy row ceilings still constrain cleanup;
0028 does not retroactively promise spare row headroom.

`public.inbox_purge_expired(uuid,integer)` and its ownership are unchanged. Its
existing BEFORE revision guard authenticates the old purge owner and the exact
expired body→NULL mutation. The new AFTER source hook decrements only the shadow;
the existing purge decrements the old cache once. This path requires no billing
preparation or tenant GUC and introduces no second byte release.

## Canonical compatibility

The immutable0028 codec snapshot contains the four previously qualified pure
SQL function bodies. Migration replay imports that snapshot, not mutable live
codec constants. It reconstructs the exact18-key Python envelope: change_id,
tenant_id, account_id, sequence, command_scope, idempotency_key, request_hash,
action, object_version, actor_user_id, actor_membership_id, actor_session_id,
conversation_id, note_id, label_id, saved_reply_id, response_snapshot and
resource_metadata. Keys sort by UTF-8 bytes; escaping and compact separators
match the current Python canonical encoder.

The domain is string, signed64 integer, boolean, null, object and array. Visible
fractional/exponent numeric forms fail; JSONB may already have erased original
number spelling, which this encoder cannot attest. UTF-8 PostgreSQL text/JSONB
also cannot represent NUL or lone surrogates. Unsupported historical data stops
upgrade instead of being silently normalized or rewritten.

Bounds are depth64 with root0,4096 nodes including keys and values,256 keys per
object,1024 items per array,32768 UTF-8 output bytes and a separate256KiB flat
JSONB input guard before key enumeration. Builder source checks precede envelope
copying, and key byte checks precede sorting. Parameter/de-TOAST allocation is
outside this resource boundary; this SQL is not a hard database memory sandbox.
The application and cleanup admission limit remains16384 bytes even though the
ordinary SQL receipt domain retains the older32768-byte ceiling.

## Role, ACL and relation boundary

`messenger_media_storage_owner` is NOLOGIN, NOINHERIT, NOSUPERUSER, NOCREATEDB,
NOCREATEROLE, NOREPLICATION and NOBYPASSRLS, with no inbound or outbound role
memberships, table/schema ownership or public schema CREATE. It owns only the
12 fixed storage functions, not domain tables. It receives exact SELECT rights,
protected-table SELECT/INSERT/UPDATE, old-meter initialization/positive update
columns, and `UPDATE(id)` on subscription/period tables solely for row locks.
It receives no domain-source INSERT/UPDATE or generic deletion capability.
Its RLS policies are usable only behind the fixed functions, not by runtime
membership in that owner role.

The four pure codec functions and protected-row guard use SECURITY INVOKER;
the other seven authority functions use SECURITY DEFINER. All fix search_path
to pg_catalog and qualify public objects. Runtime retains old-meter SELECT,
loses its table and column mutation rights, and has no outgoing role membership
that could regain those rights through SET ROLE. It cannot directly read/write
the four proof/shadow tables or execute trigger/codec helpers.
Current API/jobs startup rejects absent or incomplete0028 authority schema and
unsafe runtime credentials. Historical migration rehearsals do not start the
current application against their previous schema.

Migration rejects unsafe preexisting owner grants, ownership, column/default
ACLs or memberships. New function grants to PUBLIC/runtime are removed before
ownership transfer; any remaining non-owner grant is rejected before the two
entry points are granted. New protected tables reject unintended principal or
column grants after their narrow owner grants. Old meter mutation grants are
revoked from PUBLIC and runtime at both table and column level, with an effective
privilege postcondition. Unexpected creator defaults therefore cannot silently
widen this boundary. Privileged administrator tampering remains outside it.

All six new trigger helpers validate the exact public relation OID (`TG_RELID`),
not just the basename. A similarly named TEMP table cannot impersonate a public
revision table or the old purge path. No caller-controlled dynamic SQL, GUC
storage bypass, upload ticket, scanner proof or media promotion is added.

## Qualification and remaining M1 work

Static compilation/lint and independent source review passed for the initial
source freeze; those checks did not catch the scratch SQL failures above.
The fifth scratch rehearsal and the subsequent TEST/DEV preservation, focused
adversarial/API checks, full1996 regression and owner-preserving nonempty restore
passed as recorded above. Final Ruff and read-only model/schema drift checks
also passed. Independent source review found no concrete defect. The first DEV
attempt failed before snapshot verification because the owned PostgreSQL server
was stopped after the break; starting that existing cluster allowed the second
attempt to pass. That failure remains in its first log.

Clean163f977/schema0028 owned2API+2jobs smoke then passed30/30 with no losses or
duplicates. All four owned direct process handles were reaped and their PIDs/
listeners independently absent. Exact fixture cleanup preserved all83table
counts/7433rows/hashes and all five protection catalogs against encrypted
artifact5f7ed61c…; independent source meters also passed. This small synthetic
smoke does not establish1000-account capacity, soak or production graceful drain.

All four media fields are constrained to zero in0028:
`media_payload_reserved_bytes`, `media_payload_retained_bytes`,
`media_metadata_reserved_bytes`, `media_metadata_retained_bytes`. There is no
media allocation, upload, quarantine, scan orchestration, durable scanner proof,
ready transition or download route. The separate [media components](media-components.md)
and [M1 plan](inbox-media-next-plan.md) retain their own prerequisites and gates.
