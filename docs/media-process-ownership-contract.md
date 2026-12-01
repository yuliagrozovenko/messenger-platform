# Forward0030 process ownership candidate

This is a source contract for the candidate0030 migration and sidecars. The
contract alone supplies no execution evidence; separate local SQL results are
recorded in [verification](verification.md). Private API binding and the strict
startup guard now have separate synthetic/ASGI/PostgreSQL evidence there.
Independent catalogue/source checks now have separate local evidence in verification;
13actual catalogue DDL and8committed ownership-row adversaries also passed.
The explicit READ ONLY restore helper accepts savepoints and rejects transaction
replacement. Paid-purge rollback passed65pure and1actual case with unchanged98
table hashes and historical ownership. Exact0028/0029/0030 restore dispatch now
passes159pure and2actual PostgreSQL cases. The encrypted0030 historical roundtrip
passes98tables/7651rows and all five legacy callbacks; operational restore remains
unqualified. These results and preserved failed attempts are in verification.
A separate [retained-parent Windows controller profile](media-process-supervisor-contract.md)
now verifies one bounded spare-recovery scenario; production provisioning,
supervisor restart and the remaining process-death adversaries remain open.
The candidate is not ready
for DEV, TEST, a shared database, or head deployment. The qualified0028/0029
migrations,31 media function bodies, startup guard, checker and saved-backup
contracts remain preserved; the common restore dispatcher now also selects0030.
This contract implements the SQL portion of
[the recovery plan](media-process-recovery-plan.md); native death observation
and trusted deployment fencing remain outside SQL.

## Capability boundary

Three permanent administrator-owned tables have FORCE RLS and one unconditional
policy for the existing NOLOGIN `messenger_media_storage_owner`. The runtime,
maintenance and supervisor receive no table or column capability on them.

| Table | Fields and purpose |
| --- | --- |
| `media_process_domain` | Boolean singleton PK; nullable unique `domain_id`; `active`; `activation_epoch`; `created_at`, `activated_at`; current `database_oid`, `database_name`. Migration inserts the sole inactive row. |
| `media_process_owners` | PK `owner_id`; `domain_id`; immutable `supervisor_id`, `supervisor_epoch`, `host_id`, `driver`, `native_pid`, `native_birth`,32-byte `secret_verifier`, `registered_at`; one-way `state` alive→dead with finite `dead_at` and DWORD `exit_code`. |
| `media_receive_ownership` | PK `upload_id`; exact `tenant_id`, `account_id`, `conversation_id`, `user_id`, `membership_id`, `session_id`, `domain_id`, `owner_id`, `lease_id`, `generation`, `bound_at`. One current held binding; no binding for idle/committed controls. |

Domain, owner, supervisor and host UUID identities are nonnil. The supervisor
chooses a fresh owner UUID and32 cryptographically random secret bytes before
serving. It sends SHA256(secret bytes) to registration and passes canonical64
lowercase hex secret only to the private runtime capability. Only the verifier
is stored. Secret, actor, cookie, payload and ciphertext must not enter public
diagnostics. A new owner UUID must never reuse a retired/pruned identity.

`messenger_media_supervisor` is a separate NOLOGIN, NOINHERIT principal with no
memberships, ownership, table/ciphertext access, old storage RPC execution or
runtime membership. Migration never enables LOGIN or provisions a controller
credential. Its sole application capabilities are schema USAGE and the six
EXECUTE grants below. Ordinary PUBLIC system catalogue visibility is not
application table access. Runtime retains old immutable replay/read commands;
only the three unbound receive mutator grants are revoked.

All functions below live in `public`, return `jsonb`, use fixed
`search_path=pg_catalog`, and run as the storage owner. Internal helpers are
owner-only. The sidecar write-protection trigger is SECURITY INVOKER; the
deferred equality trigger is SECURITY DEFINER and reads final rows.

## Exact runtime interface

The common prefix `P` is `(domain_uuid uuid, owner_uuid uuid, owner_secret text)`.
The common scope `S` is `(tenant_uuid uuid, account_uuid uuid,
conversation_uuid uuid, actor jsonb, upload_uuid uuid)`.

| RPC | Parameters after expansion | Result |
| --- | --- | --- |
| `media_process_owner_verify` | `P` | Exactly `{"verified":true}` or fixed failure. Startup/read-only authentication. |
| `media_process_owner_lock` | `P` | Exactly `{"verified":true}` or fixed failure. Transaction prelude before any account/identity parent locks. |
| `media_process_receive_claim` | `P,S,ticket_uuid uuid,lease_uuid uuid` | Original0029 claim JSON, with unchanged lease ID/generation/deadline semantics. |
| `media_process_receive_release` | `P,S,lease_uuid uuid,lease_generation bigint` | Original `{"released":true|false}`; exact current owner/scope/lease/generation required to mutate. |
| `media_process_bytes_commit` | `P,S,lease_uuid uuid,lease_generation bigint,plaintext_bytes bigint,plaintext_sha256 text,ciphertext bytea,payload_nonce bytea,wrapped_dek bytea,wrap_nonce bytea,key_id text,aad_version integer,wrap_version bigint` | Original0029 commit result and immutable replay semantics. |

Every bound wrapper revalidates domain/secret/alive owner inside its own
transaction. Owner verification takes domain SHARE then owner SHARE. Owner lock
and mutators take domain SHARE then owner NO KEY UPDATE from the start, before
account→object/session→usage locks. Owner exclusivity serializes only short SQL
phases for one process; body intake holds no SQL transaction. Distinct owners
remain concurrent. A mark-dead owner UPDATE waits for preceding bound phases
and fences later claim/commit; SQL does not attest physical process death.

The API integration must call `media_process_owner_lock` in the **same session
and transaction**, after scope configuration but before `stream_cookie_user`
and any account/parent locks. A prelude on a separate connection is insufficient.
Claim and commit scopes must opt in; release wrappers already order their locks.
No0030 owner capability may fall back to0029 on failure. Absent capability can
serve only the explicitly retained0029 development/test path with the strict0029
startup guard; that guard rejects0030. The local API profile verifies this wiring;
it does not supply a supervisor or a trusted physical-death attestation.

Mutating RPCs and owner-lock require PostgreSQL READ COMMITTED, otherwise
`23514/media_process_isolation` occurs before locks or mutation. Verification
and discovery may use REPEATABLE READ. Row locks alone do not refresh a fixed
repeatable-read COUNT snapshot. There is no automatic retry, enlarged SQL
budget or deadline change; existing two-second request SQL and lease15-second
upper bounds remain unchanged.

## Exact supervisor interface

| RPC | Parameters | Result |
| --- | --- | --- |
| `media_process_domain_activate` | `expected_domain_uuid uuid,new_domain_uuid uuid` | `{"activated":bool,"domain_id":uuid}`. Initial expected domain is NULL. Exact already-active current-DB request is a no-op. Rotation requires matching old domain and zero owners, bindings and held controls. |
| `media_process_owner_register` | `domain_uuid uuid,owner_uuid uuid,owner_secret_verifier bytea,supervisor_uuid uuid,supervisor_epoch bigint,host_uuid uuid,driver text,native_pid bigint,native_birth numeric` | `{"registered":bool}`. Exact alive replay is a no-op; dead/conflicting identity cannot resurrect. |
| `media_process_owner_mark_dead` | `domain_uuid uuid,owner_uuid uuid,supervisor_uuid uuid,supervisor_epoch bigint,host_uuid uuid,driver text,native_pid bigint,native_birth numeric,exit_code bigint` | `{"marked":bool}`. All registered identities must match; exact repeated death is a no-op; missing/conflicting identities fail. |
| `media_process_owner_discover` | `domain_uuid uuid,owner_uuid uuid,after_upload_uuid uuid,maximum integer` | `{"items":[{"upload_id":uuid,"lease_id":uuid,"generation":integer}]}` sorted by upload UUID; maximum1..100; cursor exclusive/NULL initially. Alive owner fails. Missing safely pruned owner returns empty. |
| `media_process_receive_reap` | `domain_uuid uuid,owner_uuid uuid,upload_uuid uuid,lease_uuid uuid,lease_generation bigint` | `{"released":bool}`. Dead exact owner binding only; stale/missing binding or safely pruned owner returns false. Historical private actor derived internally; calls original release and removes binding atomically. |
| `media_process_owner_retire` | `domain_uuid uuid,owner_uuid uuid` | `{"retired":bool}`. Deletes only dead, unreferenced owner under domain mutex. Missing/referenced owner returns false; alive owner fails. |

Activation/register/retire use the domain UPDATE mutex. Registration safely
prunes at most100 dead, unreferenced owners before checking caps. Other owner
paths use domain SHARE first; mark-dead uses owner UPDATE and reap owner NO KEY
UPDATE. Discovery is bounded100. The trusted controller must issue **one reap
RPC per transaction**, then commit/rollback before another upload, even for the
same owner. The function releases one upload and has no internal batch loop.
This controller precondition prevents cross-account/global-session lock cycles;
SQL does not enforce arbitrary callers' transaction composition.

The sole driver is `windows-retained-v1`: native PID1..DWORD, native birth
stamp1..UINT64, positive supervisor epoch, nonnil supervisor/host IDs. Host UUID
is a trusted controller label, not a qualified OS boot identity. The controller
must keep the exact retained native handle, observe kernel signal, reap the
owned process and validate its captured identity before mark-dead. Exit code259
is allowed after that proof. PID polling, elapsed time, lease expiry, TTL,
heartbeat absence, reset epoch or a database row cannot replace this proof.

## Bounds and accounting

Registry rows, including dead rows until safe pruning, are bounded4096 globally
and256 per host. An owner has at most8 concurrent held bindings, and an upload
at most one. At most32768 bindings can therefore exist. Normal release/commit
deletes the binding and restores owner capacity; this is not8 lifetime uploads.
Dead referenced owners continue consuming registry capacity until their exact
bindings are released. These are separate infrastructure bounds for fixed-field
operational metadata; they are not canonical retained-byte measurements or a
bound on PostgreSQL physical/WAL/index/tuple size.

The old eight canonical slots remain individually≤2048 bytes and collectively
≤16384. Old `metadata_reserved + metadata_retained = 65536` per admitted object
is unchanged, including failed/released receives. The sidecars are outside that
canonical slot measurement and receive a separate infrastructure budget. All
old source/meter dimensions and counter transitions still come only from the
unchanged0029 claim/release/commit hooks. Reap releases receive capacity only;
it neither frees the original intent reservation nor creates a blob/job.

## Cutover and restore fence

Stop and physically reap all old API writers; externally prevent reconnect;
drain their transactions and database sessions before upgrade. Migration uses
15-second statement and5-second lock limits, checks revision0029, rejects active
runtime/owner/maintenance/supervisor sessions, locks the old writable boundary,
validates frozen43 function bodies/interfaces/ACLs and literal old catalogue
groups, and rejects any held control as `media_process_legacy_held`. Connected
writers fail `media_process_runtime_sessions_active`. There is no legacy held
backfill, manual lease repair, automatic termination or LOGIN mutation.

One transaction installs inactive sidecars, narrow grants, revokes the three old
runtime mutator grants and installs deferred held⇔exact current-binding checks
on both control and binding INSERT/UPDATE/DELETE. Checks re-read final rows with
plain reads and take no late domain/owner locks. Idle/committed controls must
have no binding. Already-entered old mutating branches cannot commit an
ownership gap; revocation alone does not interrupt an already-entered old
no-op/replay branch with no DML. Session inspection cannot prevent a reconnect
race or prove OS death. The external drained-writer precondition is mandatory.

Domain activation requires an explicit trusted old-deployment fence. Every
runtime authentication and supervisor recovery lookup checks active domain and
current database OID/name. This is clone defense in depth, not a restore,
restart, host-boot or physical-death proof: a restore can retain the same OID
and name. A restored active domain must remain externally fenced/unready until
a separately qualified trusted restore procedure proves all old owners unable
to run. Restores containing historical owners/bindings cannot use this initial
retained-handle path on a differently identified database; activation refuses
to rotate around those rows. No copy-fence bypass or TTL recovery is supplied.

The migration's literal old catalogue preflight accepts exactly three approved
full240-row constraint digests. The original capture and fresh0028→0029 form
differ in two Inbox CHECK spellings. A separately captured pg_restore form flattens
AND grouping in seven media CHECKs. Root's Boolean-tree comparison and independent
manual review confirm equivalent predicates; all240 keys and other fields and the
four other catalogue groups remain exact. Only the three complete digests are
accepted, with no per-row alternatives or runtime normalization. The additional
form passes18pure cases and4actual fresh-preservation/catalogue-drift cases.
The old0028/0029 saved-backup checkers and all runtime function/interface/ACL pins
remain unchanged. Production controller provisioning, operational domain
retirement and the remaining recovery gates are required before enabling this candidate.
