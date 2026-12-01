# Scanner0031 captured catalogue policy

The packaged `_media_scan_0031` policy now checks the complete supplied capture:
31 local, six shared and three supplementary families. It performs no SQL, configuration
read, native work, role provisioning or migration. It is not wired to startup
or Alembic; DEV/TEST remain0028 and the existing migration head is unchanged.

`validate_scanner_local_catalogue(local)` compares all31 local families to one
frozen PostgreSQL18.6/postgres/NOLOGIN installation profile. Counts and SHA256
pins come only from the independently committed metadata capture
`329da06a0a6fc2c0031f308d45eac38d8a103f6b3b41a74131329093b99ac0af`.
The corresponding schema dump and independent origin review are recorded in
`catalog_profile.py`; no expected value is imported from application DDL/models.
Top-level family rows are order independent. Nested argument/configuration
arrays, function bodies and definitions retain their exact order and text.
Unknown/missing families, duplicates, changed types, fields and values fail
closed. Validation bounds nesting, nodes and total string/key bytes before
canonical JSON encoding. A different administrator or catalogue requires a
separately reviewed profile; it does not fall back to an earlier schema.

`validate_scanner_installation_catalogue(local, shared, database_name=...,
database_oid=...)` adds semantic ACL, shared-scope and identity checks. Scanner
has seven direct RPC EXECUTE grants and public-schema USAGE. The effective
function matrix also includes eight existing PUBLIC-executable trigger
functions: these are distinguished from the seven security-definer RPCs by
their exact identities, source hashes, owners and types. Table/column/sequence,
CREATE, default, parameter and extra scanner capabilities are refused. Raw and
effective matrices must agree; object universes are fixed by the local profile.

Shared policy checks the exact ten-role set, NOLOGIN scanner flags, absent
memberships and named-role settings, current database identity/default ACLs,
system-schema ACLs/effective matrix and recorded ownership. Foreign databases'
names/OIDs/counts are not a fixed whitelist. Only the storage owner's function
ownership is allowed, and its current-database count must match the90 local
authority functions. The [identity policy](media-scanner-installation-identity.md)
continues to check local/shared role crosslinks.

The successful result is `None`, not a migration or LOGIN authorization. The
caller still owns complete authentic capture, snapshot continuity, current
database identity, writer/DDL quiescence and the cutover transaction. Coverage
has these explicit limits:

- `global_ownership` covers `pg_shdepend.deptype='o'`, not every shared ACL or
  other dependency kind. Fresh role creation/reuse needs a separate boundary.
- ALL ROLES settings are represented by counts. Their contents require a
  trusted separate check; equal counts do not establish equal settings.
- Captured index definitions do not include live index operational flags.
  PostgreSQL18 NOT NULL names are pinned from metadata; only their column
  requirements were independently reconciled with the schema dump.
- No application rows, physical process ownership, AV or ready/download
  admission is established by this policy.

The tracked test fixture contains only the captured local metadata, compressed
to279831bytes (6772558bytes uncompressed), with pinned hashes and bounded
decompression in tests. It contains neither the shared appendix's foreign
database names nor operational/customer rows. Shared tests use a separate
handwritten portable fixture. Production code reads neither fixture nor work/.

On28October2026 the combined identity/ACL/shared/catalogue suite passed154cases,
0skipped in29.25s; full Ruff passed. It covers each local family, nested argument
order, exact function text, duplicate objects, type and resource bounds, raw/
effective contradictions, permissions and shared identity crosslinks. A separate
inert replay accepted all37 families of the original saved capture. Independent
data review recomputed all31 profile digests and compared every fixture family
to its source. Neither profile is a fresh PostgreSQL or migration test; the
historical full1996 suite was not rerun.

## Supplementary index, dependency and setting evidence

`capture_supplement.capture_scanner_installation_supplement` now reads three
additional metadata families on a caller-owned RO/RR or serializable connection:
index operational states, all shared dependencies referencing scanner, and
safe setting counts/booleans. It checks the actual0031 head and stable backend,
database/role OIDs, snapshot, virtual XID and session settings before/after.
The caller must establish statement/lock limits of at most2/1seconds before
the first query and retain the original task/connection on an unknown result.
Every SQL dispatch/return requires two seconds in the original absolute budget;
the collector performs no connect, transaction control, setting, lock or cleanup.
It does not shield a raw driver operation: cancellation/settlement belongs to
the caller, which must not cancel or abandon its owned driver task.

`validate_scanner_installation_evidence` composes the37-family policy with the
three supplementary families and crosschecks setting counts between them.
All56 index identities must agree with the approved local profile, including
three indexes on `inbox_changes` outside the24 protected tables. Valid/ready/live
flags are required; uniqueness, primary and immediate state must agree with
the captured definitions/constraints. The meanings of these operational flags
are specified in [PostgreSQL pg_index](https://www.postgresql.org/docs/18/catalog-pg-index.html).

Scanner must have exactly eight current-database ACL dependencies, covering
seven known RPCs and public-schema USAGE, with consistent role OID and no
foreign/owner/policy/initial-ACL or unknown dependency. The collector preserves
unknown classes with LEFT JOINs; it cannot silently omit them. Ownership-only
capture does not cover all these types, as described in
[PostgreSQL pg_shdepend](https://www.postgresql.org/docs/18/catalog-pg-shdepend.html).

The controlled setting profile accepts absence, an empty current-database ALL
ROLES row, or exactly `statement_timeout=15000ms` and `lock_timeout=5000ms`.
Comparison uses UTF8 bytes, independent of collation and input ordering.
Global ALL ROLES or scanner-specific rows are refused. The query returns no
setting strings; unknown names/values produce a false safety flag. Different
deployment defaults require an explicit policy change, not a count-only bypass.

The extended six-suite profile passed210cases/0skips in33.25s, including the
earlier154 cases, new capture/policy failures and five composition checks.
The latter combine actual local metadata with handwritten shared metadata and
synthetic operational flags/OIDs; they are not a live0031 observation.
A separate root-owned read-only PostgreSQL probe used only TEST0028: the literal
index query returned eight existing indexes, the absent-role dependency query
returned zero rows, ten synthetic setting projections produced the expected
booleans, and an unknown-class synthetic dependency remained visible. COMMIT
and normal close were acknowledged; the command exited0. No schema, role or
application rows changed. Evidence:
`work/media-scan-0031-supplement-sql-probe-first.json`, SHA256
`b0535419bcc30f43ea35cbc4679a05bed966c25b8c1ea26ea9a2814e158a22d8`.

## Qualified observation and canonical zero proc number

On5November2026 a separate recovery profile performed a fresh combined40-family
RO/RR observation on the previously owned marked0031 clone, preserving97 old
table fingerprints and five empty new tables. The full metadata digests matched
the original observation. Exact NOLOGIN role/database cleanup and the original
sources/shared/scratch baseline were confirmed, followed by external normal
exit0. Evidence and the failed original run are kept separate in
[verification](verification.md#actual40-catalogue-observation-and-exact-recovery).
Root exit receipt SHA256:
`520450056e15842bac1e782eb2b51b12cbecd1800c25a88a7760c2df28274c32`.

Both RO collectors now accept a canonical zero process number in a virtual XID.
PostgreSQL18 identifies it as procNumber/localXID; its
[proc-number definition](https://github.com/postgres/postgres/blob/REL_18_STABLE/src/include/storage/procnumber.h)
starts the process-array index at zero. The live local transaction ID must remain
positive. Exact one-own-backend witness, before/after equality, ASCII syntax and
all remaining scope requirements are unchanged. A valid `0/4` is accepted;
`00/4`, `0/0`, signed/non-ASCII values and a change from `0/4` to `0/5` are refused.
The focused nine-suite profile passed518cases/0skips in33.93s, including twenty
new syntax/restart regressions, and full repository Ruff passed.

The packaged [RW/RC boundary](media-scanner-installation-boundary.md) now has
scripted/inert qualification and an owned PostgreSQL RW/RC rehearsal: a fixed
realhead0030 pre-stamp policy, literal sync queries and an original transaction/
XID owner with per-SQL deadline. Raw restart and extra-ACL negatives, savepoint
positive, full previous-catalogue recheck and four known rollbacks passed; old97
and object/role absence were independently checked. Existing committed0031 entry
points still require0031. A subsequent genuine supplied-connection Alembic run
passed a callback rollback after actual stamping, a separate installation COMMIT
and independent full40/old97/five-empty checks. Its same-checker post-stamp method
keeps the original PRE transaction/XID and actual0031 head; it does not rewrite
observed metadata. Fresh40 reproof, exact8ACL/NOLOGIN cleanup and plain owned DB
DROP completed, followed by full original baseline equality and normal exit0.
Root receipt SHA256:
`22df52f2ea066644633c2e62ee532eb1e98f87760a50457f28d1ec122bf7ff65`.

Next: complete permanent migration integration/schema dispatch/source audit and global role policy, and verify a
nonempty0031 restore before startup/competing workers. The RO collector cannot
be passed off as an Alembic RW/RC transaction guard. Current role ownership,
snapshot provenance and quiescence through cutover still belong to the caller;
no metadata result authorizes role reuse or a LOGIN transition. Full M1,
AV/private download and the complete owner A–F scope remain open.
