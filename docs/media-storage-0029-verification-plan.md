# Adversarial verification plan for media quarantine0029

Source-only plan,2026-10-18. No case below has been executed by its author.
Root owns the isolated database, processes, credentials, cryptographic samples,
actual results and evidence. This document does not change the four frozen0029
files or qualify quarantine/M1. Use the exact
[RPC contract](media-storage-contract.md), not an inferred generic storage API.

## Isolation and evidence before the first call

Run on root's explicitly marked disposable0028 clone, never on the selected DEV,
TEST or any recruiter database. Check live database identity, loopback endpoint,
schema head and the exact clone marker before mutations. Preserve the encrypted
source checkpoint, all prior table counts/hashes and protection catalogue. Record
the tested source hashes and every failed migration/probe attempt separately.

First apply0029 only after the frozen source review/static gate. Prove old rows,
the twelve old function bodies/identities/ACLs and prior protection definitions
remain identical except the enumerated new policies/grants/triggers and replaced
hard-zero media CHECK. Verify all twelve new relations are empty immediately
after migration; migration itself creates no upload/job/key/ready/scanner proof.
Capture a fresh new-head catalogue before fixtures.

SQL snippets below use asyncpg-style `$n` bind placeholders. Bind UUID objects,
JSON-serialized actor text, bounded scalar values and bytes through the driver;
never interpolate actor/ciphertext/key material into SQL text or tool output.
Record fixed primary messages, SQLSTATE, object IDs, sizes and hashes only. Do
not save cookie/verifier/CSRF/wrapper/plaintext/key values in an evidence report.

Use real restricted-role connections for privilege/visibility probes. Privileged
`SET LOCAL ROLE messenger_media_storage_owner` is permitted only in clearly
labelled rollback-only integrity probes or exact synthetic historical seeding;
it is not evidence that runtime can assume the owner. No production function or
guard is disabled to make an ordinary capability test pass.

## Fixture graph

Create one new marked fixture family. Reuse existing owned identity/control
fixture helpers where possible; `tests/test_identity.py::identity_case`,
`tests/test_inbox_control.py::control_case` and
`tests/test_inbox_stream_identity.py::session_row` document the existing seams.
They are source references, not permission to read unrelated sessions/secrets.

Required fixture identities:

| Symbol | Required state |
|---|---|
|T1,T2|Two newly marked workspaces, initialized trialing/active finite subscriptions; generous initial cap; all existing Inbox/RT state valid|
|A11,A12/C11,C12|Two accounts and conversations in T1, connector_type simulator, account not deleting/deleted|
|A21/C21|Third account/conversation in T2; IDs and scoped FKs independent|
|U/S|One actual user and one actual `user_sessions(user_id,id)` row, reused across memberships in BOTH T1 and T2 for the global-session test|
|M1,M2|Current operator memberships for U in T1/T2, with separately captured current positive access generations and account scopes|
|G1/SG|A distinct current manager in T1, role supervisor/admin/owner; owner fixture has real current MFA when using HTTP authority|
|O1/SO|Another ordinary operator in T1 who can read/write C11 but is not the uploader or a manager|
|D1/SD|Developer or billing-viewer membership, used only for explicit denial|

SQL fixtures need actual user/session/member FKs even though SQL cannot prove
cookie authentication. The complete HTTP authority suite additionally needs
normal owned cookie/CSRF/Origin/MFA setup and `MediaActor` capture. A synthetic
eight-field actor alone proves neither login, MFA nor current cookie possession.

Build `actor1` and `actor2` with exactly these keys:

```
user_id, session_id, membership_id, membership_generation,
mfa_generation, recovery_generation, authenticated_at_us, cookie_hash
```

UUID strings are lowercase canonical; integers are actual captured immutable
generations/time; cookie_hash is the captured original cookie digest, held only
in memory. `actor1` and `actor2` share U/S and the original identity/factor tuple,
but have their respective M1/M2 membership IDs/generations. A current manager's
actor is separate. Do not include action, session expiry, tenant, account,
conversation, token or arbitrary extra fields in this exact SQL actor schema.

Before every runtime transaction:

```sql
BEGIN;
SELECT set_config('app.tenant_id',$1::text,true); -- canonical selected T
```

End success transactions with `SET CONSTRAINTS ALL IMMEDIATE` and COMMIT. Test
failed mutations inside their own transaction/SAVEPOINT; rollback the failed
scope, then compare the complete fixture graph and meters to its pre-probe
snapshot. An error without rollback/hash comparison does not prove atomicity.
Use fresh short connections/transactions around each simulated I/O phase.

Use marked TXT bytes first: choose a small immutable UTF8 payload, compute D and
SHA256 over those exact bytes outside SQL, then generate real per-object encrypted
envelopes with root's media crypto helper. Generate upload/blob/ticket/lease UUIDs
once per attempted command. Preserve bytewise copies in bounded memory only.
No antivirus verdict or actual channel/media capability follows from this sample.

## First full RPC sequence

The scope arguments in calls below are `(T1,A11,C11,actor1)`. Save the JSON
responses privately for exact equality comparison; log only an equality result.

1. Prove `media_intent_replay(scope,'synthetic-i1',request_hash)` is SQL NULL.
   `media_commit_replay` on an unknown upload is P0002/media_not_found; scope
   resolver returns NULL for the same unknown/foreign resource.
2. Create the intent with D/SHA/MIME/filename fixed:

```sql
SELECT public.media_intent_create(
 $1::uuid,$2::uuid,$3::uuid,$4::jsonb,
 $5::uuid,$6::uuid,$7::uuid,$8::text,$9::text,
 $10::bigint,$11::text,$12::text,$13::text);
```

   Bind T1,A11,C11,actor1, upload_id,blob_id,ticket_id, key,request_hash,
   D,SHA,'text/plain','synthetic-quarantine.txt'. After final deferred flush:
   one admission/upload/allocation/measurement/control, no blob/job; slots1/4;
   version1/state reserved; intent expiry exactly creation+5min; payload deadline
   exactly creation+7days; original ticket nonce unchanged. Marked simulator
   fixture must remain synthetic.
3. `media_scope_resolve(T1,actor1,upload_id)` returns only account_id and
   conversation_id. `media_metadata_get(scope,upload_id)` has safe metadata and
   no ticket nonce, actor/cookie, ciphertext, wrapper, lease/token or job ID.
   `media_metadata_list(scope,NULL,NULL,100)` returns `{"items":[...]}`.
4. `media_commit_replay(scope,upload_id,D,SHA)` is NULL before bytes commit.
5. Claim the receive and COMMIT before any byte I/O:

```sql
SELECT public.media_receive_claim(
 $1::uuid,$2::uuid,$3::uuid,$4::jsonb,$5::uuid,$6::uuid,$7::uuid);
```

   Bind scope, upload_id,ticket_id,lease_id. Save returned lease_generation and
   lease_deadline. Generation1 and deadline<=claim time+15s and<=intent expiry;
   same live lease replays exact claim JSON. No metadata slot/job/blob added.
6. Close SQL. Root receives/validates/encrypts exact original bytes outside SQL.
   Blob AAD binds five UUIDs(T,A,C,upload,blob), D,SHA,declared MIME,policy1.
   Use unique valid12-byte payload/wrap nonces, D+16-byte payload ciphertext,
   48-byte wrapped DEK, key_id first character alphanumeric, aad_version1 and
   positive wrap_version.
7. In a NEW short runtime transaction, commit exact original actor/lease:

```sql
SELECT public.media_bytes_commit(
 $1::uuid,$2::uuid,$3::uuid,$4::jsonb,$5::uuid,$6::uuid,$7::bigint,
 $8::bigint,$9::text,$10::bytea,$11::bytea,$12::bytea,$13::bytea,
 $14::text,$15::integer,$16::bigint);
```

   Bind scope,upload_id,lease_id,generation,D,SHA,ciphertext,payload_nonce,
   wrapped_dek,wrap_nonce,key_id,1,wrap_version. After final flush: exactly one
   immutable blob, one pending profile1 job, slots1/2/3/4/5, upload version2/state
   quarantined, control committed, no held receive, and scan deadline exactly
   min(commit time+1h,payload deadline). No ready/payload-read RPC exists.
8. Reopen fresh connection and call commit replay. Its JSON equals the original
   commit response, with exactly the original IDs/deadlines/version. No second
   encryption/job/slot/charge is retained.
9. Delete using original expected_version2 and a new current actor-bound key/hash:

```sql
SELECT public.media_delete(
 $1::uuid,$2::uuid,$3::uuid,$4::jsonb,$5::uuid,$6::bigint,$7::text,$8::text);
```

   Result version3/state deleted; first terminal and first delete slots21/22;
   job canceled with original terminal time; ciphertext and wrapped DEK still
   present and plaintext D still retained/charged. Save the frozen delete JSON.
10. Execute `media_purge_account(T1,A11,100)` as maintenance. It returns one
    bounded upload/conversation/removal fact; ciphertext and wrapped DEK become
    NULL together, slot23 appears once, and payload retained decreases by D.
    Nonces/key ID/original scope/length/digest/job/command receipts remain.
    Repeating purge returns empty items and changes no byte/counter/source hash.
    The first call must have a proven eligible nonempty target: a successful RPC
    returning empty items while ciphertext remains is a failed purge gate. Audit
    PL/pgSQL record/SQL-alias collisions under use_variable if selection silently
    returns no rows; root retained such a failure in its second isolated run.

## Independent arithmetic after EACH successful phase

Let B=65536 and R be the independent sum of EXACT UTF8 canonical slot bytes for
this upload. Build the fixed media envelope independently in Python and compare
every stored envelope, SQL canonical output and byte length, including escaped
filename quotes, combining/non-BMP Unicode and signed64 generation boundaries.
Do not validate source by reading only the same cached canonical_bytes column.

| Phase | Per-upload dimensions `(P_res,P_ret,M_res,M_ret,objects,pending,jobs,receives)` |
|---|---|
|Intent|`(D,0,B-R,R,1,1,0,0)`, R=slots1/4|
|Receive held|Same four byte dimensions; receives1|
|Byte commit|`(0,D,B-R,R,1,0,1,0)`, R=slots1/2/3/4/5|
|Delete after commit|Payload unchanged; R additionally includes21/22|
|Physical purge|`(0,0,B-R,R,1,0,1,0)`, R additionally includes23|
|No-blob first delete/expiry|`(0,0,B-R,R,1,0,0,h)`, h remains1 if a physical receiver is still held|

Independently reconstruct all objects from upload terminal/commit facts, actual
ciphertext presence, exact canonical slots, job rows and held controls. Compare
to allocations AND measurements; then aggregate independently by tenant/account/
original session and compare source_usage, tenant_usage, account_usage,
receive_sessions and the four columns in the old media_resource_usage. Verify
Inbox's eight old cache/shadow dimensions and canonical receipts separately.
Old Inbox shadow is never an extra occupied term.

Never interpret deleted/expired/deadline passage as physical byte removal. No
metadata cell is released in0029: M_res+M_ret remains B even after payload purge.
No fake physical purge slot exists for an intent that never stored a blob.

## Scope, actor and disclosure adversaries

For each public runtime RPC, probe wrong T, A, C and upload independently;
mix a valid T1 upload with T2 account/conversation and vice versa. Test the same
user in both workspaces, an account-scoped member lacking only A12, another
read/write operator, developer/billing_viewer, revoked member, stale access
generation and account deleting/deleted. Resolver returns NULL for inaccessible
objects; normal scoped methods return fixed P0002/media_not_found or42501/media_scope,
never a protected resource/control field or another tenant's existence.

Actor shape: missing/extra/null key, JSON null/scalar/array, uppercase/noncanonical
UUID, negative/zero membership generation, negative factors, fraction/exponent,
boolean-as-integer, signed64 overflow, time beyond the fixed epoch bound,
nonhex/wrong-length cookie hash, nested object in a scalar. Expected fixed
42501/media_actor_invalid before retaining any row. An actor tuple with an
otherwise valid but changed cookie/session/factor/authenticated time must not
reuse the old intent/receive/commit binding.

Distinguish SQL from HTTP authority: SQL's scope helper does not query actual
cookie/MFA state. Actual session logout/expiry/idle/factor/origin/CSRF races are
API `MediaActor` gates, and must run separately through the real API helper.
A successful SQL actor-format test is not successful user authentication.

## Immutable replay and current-generation delete

Verify intent/commit/delete replay on a new connection before stream preparation
and after expiry/delete/purge. Same key/hash/original actor returns byte-equivalent
JSON with original IDs/version/deadlines; new caller-generated IDs on an intent
retry do not replace original IDs. Frozen intent remains reserved/version1 and
frozen commit remains quarantined/version2; fresh metadata reports current state.
No replay increments usage, source rows, audit/reload rows or renews a ticket.

For intent_create, same key/hash but changed D/SHA/MIME/filename also conflicts;
the body hash alone must not let a caller alias changed immutable declarations.
Commit replay uses original actor,D,SHA and does not read ciphertext after purge.
Direct commit replay must not replace ciphertext with a different encryption
envelope. Same first delete key with changed actor/hash/expected version is409;
a different subsequent delete command is also409 and creates no receipt.

Change the uploader's membership access_generation in the legitimate fixture
control path, then construct/capture the CURRENT actor. Old ticket/claim/commit
is rejected; CURRENT same user+membership with inbox:write MAY delete its old
upload. Current manager may delete it too; unrelated ordinary operator may not.
Store the CURRENT delete actor/generation in its first protected command binding;
do not silently substitute the historical upload actor. Exact delete replay must
use the originally accepted delete tuple even if a later generation has changed.

Timezone probe: compare replay JSON from separate sessions with UTC and
Asia/Novosibirsk TimeZone and different DateStyle. Revised source explicitly
serializes response timestamps in UTC with six fractional digits and `+00:00`;
the frozen JSON and live-claim deadline strings must remain identical. Any offset/
format difference contradicts the exact-frozen-JSON claim. Do not weaken equality
to datetime equivalence without changing the public contract. The retained first
scratch42703 generic-record failure remains separate evidence; re-run the intent
and all source_usage/tenant_usage/account_usage trigger paths after its fix.

## Admission, row ceilings and real concurrent waits

New intent accepts only trialing/active and a current finite period; reject
suspended/canceled/past_due/grace_period, period not begun/ended, zero/insufficient
cap, D0 or2097153, unsupported MIME, empty/oversized/control/path filename,
malformed request hash/key and invalid UUID geometry. Boundary D1 and2097152 work
when cap allows. Metadata filename UTF8 length is bytes; escaping is independent.

Probe20 pending/account,100 pending/workspace and10000 lifetime objects with
source-valid fixtures. A terminal object frees pending/payload reserve, but never
its lifetime count or whole64KiB metadata budget. Do not fake a successful
row-ceiling test by editing both counters to10000 without10000 retained sources;
either seed a valid bounded corpus and reconstruct it or record this gate unrun.

Two real connections/processes on A11/A12 race new intents with cap sufficient
for one D+B only; exactly one commits. Race legitimate Inbox growth against a
new upload using the shared current cap and actual old source/charge path. Use
observed backend PIDs and the owned blocking graph, not a sleep as evidence that
both writers waited. Record admission result, final full reconstruction and
absence of leaked failed reservations. Include SAVEPOINT birth followed by
successful parent commit and verify the admission stores the top-level server xid.

After admitting a reserve, reduce cap to0 and suspend subscription via the valid
fixture billing path. Existing byte conversion, first delete/expiry and physical
purge must still commit exact deltas; new intent must fail. Renewal does not
reset occupancy. Hold billing subscription/period locks in another connection:
already-admitted conversion and maintenance cleanup must not wait on those rows.
Hold old usage/media usage rows to test fresh lease/intent clock after actual
usage waits. A lease expiring while blocked cannot commit bytes afterward.

## Strict held receives across workspaces

Using the SAME actual U/S, create at least three intents spread across T1/T2
and distinct accounts. Commit two receive claims; a third is rejected at the
global session counter even though its tenant/account counters have capacity.
Race the second/third claim on separate processes and prove total held<=2,
charged held==measured held, and no failed-generation row remains.

Wait beyond the15s lease deadline using a root-controlled cancellable wait,
keeping actual controller ownership explicitly tracked. Another claim must NOT
reclaim an expired held lease. Repeating the same expired lease does not renew
its deadline. Deleting/expiring that upload fences byte commit and can release
an uncommitted payload reserve, but leaves both object and global receives held.
Maintenance expiry/purge cannot decrement that held count from clock evidence.

Only after root has observed actual receive completion may the exact historical
internal release decrement it once. Verify release after current membership/
session revocation works; wrong historical actor is denied. Repeating release,
or releasing an older lease after a newer generation is held, is a no-op and
cannot release the newer generation. Released upload reserve is unchanged;
receive release writes no metadata/command/feed row. Fresh claim still requires
current membership and original upload binding.

Process crash recovery remains a separate unimplemented gate: demonstrate
verified process ownership and physical reap before a narrowly trusted reaper
can close its exact registrations. SQL clock expiry or a dead-looking lease is
not evidence of OS/process completion. Do not report full global physical
recovery or production readiness from SQL counter tests alone.

## Expiry without bypassing the public clock checks

For lease expiry, use actual bounded15s elapsed time and real waits. Intent5min,
quarantine1h and payload7days require either real elapsed time or an explicitly
labelled source-valid historical synthetic fixture. There is no public clock or
TTL override. Do not edit immutable source times under disabled guards and then
call that an ordinary capability test.

For a historical fixture, root may use an isolated privileged setup transaction:
new fixture graph, account/object/session locks before usage, owner-only direct
source writes following the exact intent/commit graph, matching historical
admission/create time, finite current billing period enclosing that admission,
original session/actor time consistent with birth, current server top-level xid,
matching descriptors/slots/canonical charges/measurements and final immediate
deferred validation. Keep all guards enabled; audit the complete constructed
graph BEFORE testing runtime/maintenance against it. It is privileged fixture
construction, not evidence runtime could forge admissions or bypass expiry.

Cases: uncommitted expired intent releases D/pending once; committed quarantine
expiry retains D and expires the pending job; later explicit delete adds exactly
one slot22 and current actor receipt; physical purge adds exactly one slot23.
No-blob expiry/delete has no blob/job/purge fact. Held historical control remains
held even while terminal and very old. Second expiry/purge is idempotent. Fresh
read can report effective expired before cleanup while materialized charge stays
unchanged; cleanup must not create a ready state or resurrect a ticket.

## Protected writes, source/charge equality and metadata bounds

First prove ordinary runtime and maintenance cannot directly SELECT/INSERT/
UPDATE/DELETE/TRUNCATE any protected table or any column, and cannot SET ROLE
owner. Then use separate rollback-only owner-level probes to exercise consistency
guards behind that ACL; distinguish those privilege levels in the report.

| Probe | Required outcome |
|---|---|
|Allocation payload+1, source unchanged|Deferred media_integrity; whole charge/global-counter update rolls back|
|Only media_resource_usage media column+1|Deferred source/tenant equality failure; old Inbox dimensions unchanged|
|Measurement changed to match an invented charge while original source unchanged|Per-object reconstruction rejects it, even if both aggregates are edited to match|
|Valid terminal state/payload decrease without its required slot21|Deferred exact required-slot set rejects missing receipt after other dimensions are balanced|
|Valid source slot inserted with no allocation M_res→M_ret conversion|Deferred source/charge equality rejects it|
|Canonical_bytes off by1, foreign scope/actor/slot envelope, oversized slot|Immediate media_slot_invalid/metadata bound; no partial charge survives|
|Slot6..20,24 or25..32 in0029; duplicate existing slot|Rejected by current producer CHECK/PK; future budget does not authorize current writers|
|Source upload without same-top-xid immutable admission|Rejected; caller GUC/old receipt/private operation marker is not a new cap admission|
|Old admission reused for a different upload, scope,D or birth xid|Rejected by FK/immutable/birth proof; no double reserve|
|Blob swapped/rebound, ciphertext replaced, wrapper changed, first result forged|Denied/immutable; no ready/scanner result capability exists|
|Ciphertext NULL before terminal, or payload release without actual NULL|Immediate transition or deferred integrity rejection|
|Role/membership/trigger-owner spoof via SET app.*|No authorization; source guard authenticates current_user and exact public TG_RELID|
|TEMP table with a protected basename and misgranted trigger EXECUTE inside rollback|Exact TG_RELID allowlist rejects it; rollback the temporary grant and verify catalogue unchanged|

Capture the actual fixed diagnostic message, SQLSTATE and rollback equality.
Multiple deferred failures may become visible in different trigger order; do not
invent a specific first constraint unless the isolated probe actually proves it.
Full audit must also catch source tenants missing BOTH charge and measurement/
aggregate rows; a LEFT JOIN starting from only one surviving cache is insufficient.

Canonical metadata tests include maximum filename UTF8/escaping, all actor integer
boundaries, exact immutable timestamp/source-version binding and repeated safe
construction after current state changes. Verify `data.actor` omits cookie_hash;
no control nonce, token, ciphertext, wrapper or raw error is copied into metadata.
Inspect structured paths rather than grepping arbitrary private filename text for
the word cookie_hash, which a user could legitimately type as a display name.

## Cipher geometry and actual recovery

On fresh uncommitted intents, probe ciphertext D+15/D+17, nonce11/13, wrapped
DEK47/49, wrap nonce11/13, key IDs empty/33chars/leading underscore/uppercase,
aad_version0/2 and wrap_version0. They fail fixed media_envelope_invalid and
leave one original intent/reserve, no blob/job/commit receipt or held-count leak
after the exact actual controller cleanup. Do not reuse a valid committed upload
for these probes: immutable commit replay intentionally ignores replacement bytes.

Separately prove unique(key_id,wrap_nonce) collision rejects a second blob and
does not partially convert its reserve. Do not infer from geometric SQL checks
that random bytes are authentic AES-GCM. Actual successful fixture must decrypt
with root's real key wrapper and exact stored AAD outside SQL, match original D/
SHA, and fail for each wrong UUID/length/hash/MIME/policy/AAD/key binding. Never
print plaintext, object DEK or KEK.

After physical purge, authorized admin inspection sees ciphertext/wrapper NULL;
the same private key must no longer recover payload from DB columns. Keep original
immutable identifiers/length/hash as source proof; repeated purge never decrements
them or the lifetime job/object/metadata charge. Encrypted backup restore needs
a nonempty pre-purge encrypted object too: retaining only a tombstone does not
prove object-key/AAD recovery. Dump owners/ACLs and actual restricted-role denial
must survive restore, followed by decrypt/hash verification of that live sample.

## Role/ACL/default-ACL and migration adversaries

Inspect exact schema-qualified function IN/OUT/return identities, owners,
SECURITY DEFINER/INVOKER, fixed pg_catalog search_path, raw ACL grantors/grantees/
grant options, table/column/default ACLs and memberships. All twelve new tables
are migration-admin-owned ENABLE/FORCE RLS; function owner owns functions only,
is NOLOGIN/NOINHERIT/NOBYPASSRLS and has no role memberships. Runtime receives
only its documented public entry points; maintenance only expiry/purge. Neither
has raw blob/table access, owner membership, scanner proof or old unrelated
maintenance capability. Trigger/private helpers are not PUBLIC/runtime EXECUTE.

Maintenance is NOLOGIN immediately after initial migration; separately recorded
project-only provisioning may later enable ordinary worker LOGIN without adding
owner/membership/table privileges. Do not weaken runtime catalogue checks to
pretend that provisioning has already happened.

On separately rolled-back or fresh0028 clones, prove migration rejects: modified
old function body/header/type namespace; extra owned function/schema/relation;
old source/meter mismatch; old protected foreign-role policy/grant/column grant;
owner grant option/default ACL/membership; preexisting unsafe maintenance role
(LOGIN at bootstrap, ownership, membership, flags, ACL/default grant); creator
default function/table privileges to an unrelated principal. New default PUBLIC/
runtime privileges are revoked before ownership transfer, and no unintended
grant survives. Compare the entire old source/catalogue after failed upgrade;
no version row or half-created new table may survive a transactional failure.

Run active runtime startup against missing/partial/widened schema after root's
head-aware adapter exists. A fully matching bad source+restore catalogue is not
enough: literal reviewed new-head pins and independent source reconstruction
must reject tampering. Keep the strict historical0028 validator/pins intact.

## Evidence required before calling the vertical qualified

Publish exact executed case counts/results and retained failure logs, full
fixture/source/counter reconstruction, actual race/wait observations, unchanged
prior rows/functions/protections, encrypted live-object restore/decryption and
cleanup/process ownership evidence. Record every unrun row ceiling/time/OS gate
as unrun. Root's HTTP/RT/body/controller/crypto integration tests remain required
in addition to this SQL plan. Verified reaper and maintenance invalidation worker
are explicit remaining gates. Real scanner/approved policy/clean+EICAR proof,
ready/download, console flow and full M1/A–F acceptance remain separate work.
