# Owned media upload TCP regression gate

This source proposal adds `tests/test_media_upload_tcp.py` and the test-only
`scripts/media_upload_tcp_child.py`. Root alone executes it and records actual
results. Source review does not qualify this gate.

Root executed both frozen cases successfully: **2passed,0skipped,17.78s**,
`work/media-tcp-pg-first.log` and
`work/media-tcp-pg-first-preservation.json`. Both direct children completed the
normal stop/lifespan/cleanup path and were reaped; parent listening handles
closed. Owned clones were removed. DEV83tables/7433rows and TEST83tables/60315rows
remain0028 with exact row hashes and strict catalogues. Log SHA256:
`70778022428c01fe9343f6b6617be246d829c5a2728e3b278498a173dd69dd51`.
Ruff and independent source review passed. This is the two-case local h11
profile below; subsequent EOF/framing results and remaining gates are separated below.
The replay/denial helper hashes all94application tables, excluding the separate
revision relation; the startup runtime guard validates exact0029. The full
restore and SQL adversarial profiles separately include all95tables/revision.

Each test uses the existing `quarantine_scratch` fixture unchanged: a new UUID
database with an ownership comment, migrated from 0028 to 0029. The identity URL
must name the existing exact loopback TEST source, then only its database name is
replaced with the verified owned clone. Parent admin capability stays in the
parent. The child receives only that clone's restricted runtime/identity URLs,
new private synthetic Fernet/media keys, test opt-in and its own temporary local
mail directory. No environment files, SMTP, proxy settings or unrelated TEST
role credentials are inherited.

One direct Python process runs the actual `main.app` with Uvicorn, one worker,
asyncio, explicit h11, actual startup guards and lifespan shutdown. Its listener
is bound once by the parent to literal `127.0.0.1:0`, then inherited with Windows
socket sharing or Unix `pass_fds`; there is no bind/release race. Windows uses the
matching base interpreter and explicit site-packages path, `CREATE_NO_WINDOW`.
Runtime/identity pools are each bounded to 2, overflow 0; the application's
separate realtime pool remains bounded to 4. These are connection budgets, not
memory measurements. HTTPX uses actual TCP with `trust_env=False` and genuine
registration, own local-mail verification, cookie login, TOTP confirmation,
workspace/account creation. Only a conversation is seeded through owned runtime
`tenant_session` after that authentication chain.

The two cases are:

1. Reserve more than 64 KiB, lower the cap to zero after admission, send only PUT
   headers with `Expect: 100-continue`, observe actual 100, then send the body and
   require 202. Decrypt the stored envelope with the private fixture ring. Retry
   the committed PUT with headers only and require the same complete 202 without
   100 or any transmitted body byte. Metadata/listing and all row fingerprints
   must preserve the committed result, ciphertext and accounting.
2. On an actual reserved ticket, withhold every body byte and require complete
   final missing-cookie, invalid-CSRF, invalid-origin and revoked-membership
   responses without 100. All row fingerprints and four media accounting
   dimensions remain unchanged; no blob or scan job appears.

The positive 100 exchange calibrates the wire oracle against installed h11.
No 100 plus a complete final response while zero body bytes were transmitted
proves the decision preceded pending body demand. It does not prove that ASGI
never receives a later disconnect event. The raw client uses h11 framing,
16 KiB header and 64 KiB response limits, 2-second connection and 10-second
overall exchange limits; it cannot silently send a body like a high-level
client. Readiness is an atomic post-startup PID marker, bounded to 20 seconds;
the authentication chain is bounded to 30 seconds.

The parent keeps the child stdin writer open after socket metadata. One daemon
reader interprets `stop` or parent-death EOF on the child's event loop and sets
Uvicorn `should_exit`. The child writes a distinct stopped PID marker only after
actual serve return, no lifespan startup/shutdown failure, healthy application
cleanup and its control thread exit.
Success checks exact owned held controls/counters are zero before shutdown.
Parent cleanup waits 5 seconds, then at most 3 seconds after terminate and 3 after
kill, reaping only its direct child. Forced cleanup fails the graceful gate.
The parent always closes its listener; child reap closes inherited handles.
Immediate port rebind is not a Windows TIME_WAIT oracle.

## Subsequent EOF and framing profiles

`tests/test_media_upload_disconnect.py` passed **1case,0skipped,10.40s**:
`work/media-disconnect-pg-first-preservation.json`, log SHA256
`5e2f69c912782d6a020f20e7971ce59a97a9d9cc7f79b1939fb03b9c4312adcd`.
After actual100 the client sent zero body bytes and kept its socket open until
SQL observed the exact generation1 held lease and counters. Closing that socket
produced the same lease/generation in idle state with all receive counters zero
before its captured DB deadline. Original payload reservation remained. The
original ticket then committed in generation2 with one blob/job and actual AEAD
decrypt. Three fresh read-only stable snapshots run both public source audits
and explicitly hash all95tables including revision. Failed-attempt changes are
limited to three history/meter tables; this is a table-level whitelist plus
source invariants, not a field-only preservation claim.

`tests/test_media_upload_framing.py` passed **3cases,0skipped,25.42s**, covering
12wire variants: `work/media-framing-pg-first-preservation.json`, log SHA256
`4d4bc6c857ec8874d48e6d8f7b857d754ffa6efd3672ac10bb76d862cb940fc3`.
The raw writer sends the original header bytes; response-parser priming bytes
are discarded. Six application denials cover TE, CL+TE, leading-zero/mismatched
CL, duplicate Content-Type and CL above2MiB. Four h11 parser rejections cover
conflicting repeated/comma CL and unsupported/repeated TE. These parser400
plain responses are distinct from application422/413 JSON. Two committed replay
controls accept identical repeated/comma CL: h11 normalizes them before ASGI,
so the API cannot inspect the original copies. All headers-only exchanges
require complete final responses without100/body transmission; all95table
fingerprints/revision, accounting and no-held state remain unchanged. Auth SQL
reads may occur; no claim of zero SQL reads is made.

Both profiles retained exact DEV/TEST0028 data/catalogues, removed their owned
clones and completed the same normal child shutdown/reap checks. Source review
and Ruff passed.

## Normal stop while an upload waits for body

`tests/test_media_upload_shutdown.py` passed **1case,0skipped,13.48s**:
`work/media-shutdown-idle-pg-first-preservation.json`, log SHA256
`4e2900e5396c686395a0cfda3dc0005c78d87eef3be8e75492095e09e5dd119d`.
The client retains its h11 parser and open socket after100; it sends only
headers. After SQL witnesses the exact held lease/gen1, the parent requests host
stop through the separate stdin control pipe. The request receives complete
application408/upload_receive_timeout and server EOF before the client closes
its own socket. After physical child reap, the same lease/gen/deadline is idle,
all receive counters are zero before that deadline, the original D reservation
and metadata budget remain and no blob/job exists. Fresh public old/media
audits cover all95tables/revision and the same three-table history whitelist.
DEV/TEST0028 data/catalogues stayed exact; the clone was removed. Source review
and Ruff passed.

This is the application's body-idle policy during normal host stop: its2s idle
limit precedes the host's3s graceful timeout. A stopped marker/healthy lifespan
does not prove that Uvicorn never called task.cancel. Forced request
cancellation requires separate direct evidence. Killed-process recovery,
other framing/proxies,
RSS/native allocation, scanner, ready/download and production remain open.

## Actual graceful-timeout request cancellation

`tests/test_media_upload_cancel_shutdown.py` and its separate
`scripts/media_upload_cancel_child.py` observe the real main app on the same
pinned Uvicorn/h11/asyncio stack. The server subclass delegates shutdown and
grace waiting unchanged; fixed count/Boolean snapshots add no await, gather or
cleanup after base shutdown. Outer Uvicorn tasks and inner middleware upload
owners are tracked separately without inspecting frames, scopes or headers.

After actual100 and an exact held generation1 lease, the client drips a proper
body prefix at0.20s intervals, each completed-write gap<=0.25s, at most64bytes
and12s. It sends neither EndOfMessage nor EOF. Separate stdin host stop must
expire the real3s grace while the upload remains active; cancellation of the
native grace waiter and a positive net outer task cancelling delta are mandatory.
A complete pinned-host500/Connection-close/EOM/serverEOF cannot replace those
observations. The cancellation counter is net cancel-minus-uncancel, not exact
call history; h11 can catch BaseException without task.cancelled() becomingTrue.

The original product failed **1case plus1teardown error/13.79s**. Its one-time
cleanup snapshot missed the inner handler's late cleanup registration: after
base shutdown returned, active/permit/cleanup remained1 and the durable lease
was still held after physical reap, although health wasTrue. This failure is
retained in `work/media-cancel-pg-first-preservation.json` and the safe observer
report; log SHA256
`c5c6dcc664545baf47f92cb7e1fdec4e32ebe5ffb884006c925f1d14aefd9fbc`.

The owner-future/shutdown-fence/dynamic-drain repair passed the **same unchanged
test and observer:1case,0skipped,13.55s**. Immediately after native shutdown,
outer/inner pending requests, permit/admission/receive and cleanup counters are0,
healthTrue and failures0. Normal child exit is required within8s, with3s+3s
terminate/kill fallback failing the gate. After reap and before client close,
the same lease/gen/deadline is idle, all durable counters0 before its captured
deadline, reservationD/metadata65536 intact and no blob/job. Public stable
read-only old/media audits and explicit95table/revision hashes enforce the
three-table history whitelist. DEV/TEST0028 data/catalogues remain exact; the
marked clone is removed. Evidence:
`work/media-cancel-fixed-pg-first-preservation.json`, safe bounded observer
`work/media-cancel-fixed-pg-first-observation.json`, log SHA256
`044194a8dd639798593ed01b25cb8d37b3cdfb039761fdd707bc57a8215407e7`.

Separate focused component/seam regression passed842cases/8.64s, including17new
lifecycle cases and the explicit fail-closed wiring expectation. No native
scanner, killed-process repair, partial-body client disconnect, proxy behavior,
RSS/backpressure or production readiness is inferred.

The corrected source also passed the prior profiles together:
**12cases,0skipped,90.77s** (5HTTPX/PG,2originalTCP,1EOF/retry,3framing,1idle408).
`work/media-shutdown-regression-pg-first-preservation.json`, log SHA256
`55e5ee1b215fa0c3d20da69f21729fe4d4ee421f019a4255b6265b7657a98b05`.
All owned clones were removed and DEV/TEST0028 hashes/catalogues stayed exact.

## Proper partial-body client EOF and retry

`tests/test_media_upload_partial_disconnect.py` with the separate
`scripts/media_upload_partial_child.py` passed **20pure observer checks/2.55s**
and **1actual TCP case/12.28s**, both0skipped. Product, SQL and the qualified
original child remain unchanged. The transparent ASGI wrapper awaits the original
receive exactly once, returns the identical event and preserves original
exceptions. It observes only the first exact raw PUT; retry is untouched.

After actual100 the client writes only `BODY[:4096]` out of106496 bytes, without
EndOfMessage. A fixed count/Boolean marker requires the actual proper prefix
digest/more_body events to have returned, its completed payload task, and a
different pending task matching the sole permit.pending. A call_soon callback
rechecks that same receive epoch is still pending after yielding to the original
receive. It adds no receive task, sleep, extra await, drain or shutdown hook.
Completed payload-task references are released after the witness; all remaining
task references are released after the final snapshot. No payload/hash/header/
scope/credential appears in either observation file.

The parent requires that marker and exact generation1 held SQL state together
within one1.25s budget from prefix write, then closes only that request socket.
The final independent report requires actual original http.disconnect returned
by that same physical task/epoch, task done/not cancelled/cancelling0 and no
final-body, receive-cancellation or observer errors. Idle timeout, synchronous
disconnect, a successful writer.drain or a pre-return marker cannot qualify.
The unchanged historical lease/gen/deadline must become idle/all counters0 before
its original DB deadline, with reservationD/metadata65536 intact and no blob/job.
The original ticket then commits exactly one generation2/newlease blob/job and
decrypts. Parsed first-attempt observations remain identical through retry.
Fresh public old/media RORR audits explicitly cover95tables/revision;
only the three documented history/meter tables change on failure.

DEV83tables/7433rows and TEST83tables/60315rows stayed strict0028 with exact hashes/
catalogues; the marked clone was removed. The child completed normal lifespan/
cleanup/stopped marker, was physically reaped and its PID independently absent.
No kill fallback qualifies. Evidence:
`work/media-partial-pg-first-preservation.json`, safe copied
`work/media-partial-pg-first-observation.json`, log SHA256
`0b181c751a3d17cdd66896018bd8259b7bb4c24d8df7d5afa31a0761a43b2cbe`.
Observer seam evidence: `work/media-partial-observer-first-preservation.json`,
log SHA256 `a1afbdc6e0d3c2f43a08e227768b12cc0e87515f534900a028967d72bd51a8c3`.

Pure negatives reject wrong prefix, absent permit, final-body event, synchronous
disconnect/cancel and cancellation after a pending witness. Inspection or report
I/O failure preserves the original event/result/exception and invalidates proof.
A source-review P2 in the draft scheduling guard was corrected before either run.
This is one proper-prefix EOF profile. Other transport faults, proxies, native
allocation/RSS, the [unimplemented process reaper](media-process-recovery-plan.md),
scanner, ready/download and production remain open.
