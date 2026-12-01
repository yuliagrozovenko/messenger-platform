# Strict scanner RPC receipt decoding

`apps/jobs/messenger_platform_jobs/media_scan_receipts.py` adds an independent
transport boundary for the seven prospective scanner RPCs. It opens no SQL
connection, reads no configuration, creates no process and imports no SQL
builder, models, worker or migration. `INTEGRATION_APPROVED` remains false.
The caller must commit and settle its own transaction/connection before
publishing a decoded DTO. Shape validation does not prove durable COMMIT,
physical settlement, current serving rights or antivirus readiness.

`ScanReceiptCodec` is bound to exact tenant/account/worker UUIDs. Its immutable
scope cannot be reassigned or reinitialized, and repr/copy/pickle/state exposure
is blocked. It retains the original claim request and private secret rather
than generating a replacement while reading historical receipts.

Scalar JSON must be an exact string within8192UTF8 bytes. Duplicate keys,
NaN/Infinity, floating-point numbers, malformed JSON, unexpected/missing fields,
bool-as-int, noncanonical UUID strings and wrong scope/reference values are
rejected with one fixed error. SQL NULL alone means declared absence; JSON null
is invalid. Discovery validates its finite offset-bearing timestamp, including
offset-hour/minute bounds. Python's parser alone normalizes invalid offsets
such as +00:60, so the explicit syntax check is necessary.

The envelope boundary requires one plain row with all20 fields. Only the exact
standard UUID class and concrete asyncpg UUID transport class are normalized;
arbitrary objects/subclasses are never stringified. Descriptor/scope/deadline
values must match the original claim, and existing DTO rules check bytea lengths,
nonces, key identifier and cryptographic versions. The returned envelope keeps
the same request/descriptor and a validated server timestamp. AEAD remains in
the existing cryptographic boundary.

Capture/project/find bind the full observation reference. Find validates a
nested projection even though its public result exposes only CaptureReceipt.
Finish accepts only the two exact settled/already-settled forms. Historical
`admissible=false` is a valid claim context; it is not silently converted to
absence or treated as new serving permission. No AV-clean or ready disposition
is introduced.

## Focused checks,24October2026 +07:00

- **407 handcrafted transport cases /0skipped /0.87s** cover the seven decoders,
  malformed/duplicate JSON, bounds, exact identity and types, private exposure,
  known asyncpg UUID normalization, historical claim/retry, nested projection,
  both finish branches, invalid timezone offsets and constructor reentry.
- **1 actual PostgreSQL profile /0skipped /10.85s** runs all seven decoders on a
  fresh marker-owned0030 clone with a rollback-only0031 prototype. The six
  scalar RPC responses are actual PostgreSQL `::text` results, not reserialized
  Python fixtures. The real row contains the asyncpg UUID subtype; decoding it
  produces the exact DTO types. The decoded encrypted object authenticates and
  decrypts to the original synthetic bytes.

The actual profile covers both discovery purposes, lookup-only absence,
historical false admissibility with the same original request, capture/project/
cleanup replays, absent and nested find results, and both finish branches.
Every old97 nonrevision fingerprint stays equal during the prototype. Its one
outer rollback removes scanner role/DDL/facts and restores all98 prior row
fingerprints and31 catalogue families. This is not per-RPC committed adapter,
lost-COMMIT-acknowledgement, race or nonempty encrypted0031-restore proof.

DEV and TEST remain0028 with exact catalogues/counts/hashes:83tables/7433rows
and83tables/60315rows. Scratch and global metadata inventories are identical:
26roles/3memberships/0role-settings/901shared-dependencies/0parameter-ACLs/
7databases. All117 prior source hashes and both new files are unchanged by the
profiles. Ruff passed. The historical1996 backend suite was not rerun, and these
focused counts must not be added to it.

The unit source guard normalizes line endings for the existing types file,
matching its Git-stored LF hash; its qualified CRLF working bytes and Python AST
remain unchanged. Product codec bytes match the source-reviewed second draft,
SHA256 `b5b4e2271b45b72a6dade3deee52f12c2b77f48cf9c04cced1e9dd5bb26a3ad3`.

Private ignored evidence includes `work/media-scan-receipts-pure-first.{json,log}`,
`work/media-scan-receipts-actual-pg-first.{json,log}`, the rollback diagnostic and
`work/media_scan_receipts_actual_review_first.md`. Actual profile report SHA256
is `bdb5417cba1307502c65f21375148ab10deba40cfdc2513f724a6fb79ab0f7c2`;
its diagnostic is `b26277c83c70ebedd56f88f1f6988a5d67b9d4d6b6c9757c0e19a548f83fa09f`.
Both original codec drafts and prelaunch test/controller drafts are retained.
One source-builder assertion failed before creating a test file or any DB action;
the corrected test executed once and passed.

The durable connection/transaction adapter, restricted login policy, permanent
migration, scheduler/startup, ACK/races and restore remain separate integration
work. Actual clamd load/VERSION/INSTREAM is still unqualified after its prelaunch
RAM refusal. No media/AV feature flag, upload version or ready/download permission
changed in this component.
