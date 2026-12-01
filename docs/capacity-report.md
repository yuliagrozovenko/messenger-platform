# Capacity report — reproducible local simulator harness

Status: **all three 1000-account target runs failed performance checks**.
The latest run processed all 24,000 messages and signed webhooks without errors
or loss, and met API/webhook latency checks, but its burst reached206.123/sec
instead of300/sec. It needed202.886s to drain after the load. The previous shared
listener run had one request error and excessive API latency; the first target
did not drain within its budget. Five bounded smoke runs were performed; the second exposed a
PostgreSQL deadlock and correctly failed its measured checks. The third passed
after the account-first lock-order fix. Logical simulator accounts do not represent browser sessions, real MAX or
WhatsApp connections, or a production capacity guarantee.

## Observed smoke evidence, 2026-09-29

The first run, `c753b5dc8170408b91e6f13aab6157b8`, accepted/stored/delivered
30/30 synthetic messages through four logical accounts. API p95 was 32ms and
the webhook dispatch upper-bound p95 was 77.889ms. Its jobs resource measurement
sampled the Windows venv redirector rather than the actual Python process and
must not be used as a worker RSS/CPU result. No orphan process was found afterward.

The harness now launches the matching base interpreter directly with the project
venv's `Lib/site-packages` prepended to its child PYTHONPATH. Its PID is the worker
being measured and stopped. The second run, `fa9fedd17b1349e295aa91b3ef7eac59`,
accepted/stored 30/30 but finished with **29 provider_accepted and 1 outcome_unknown**;
one usage reservation remained. All 30 terminal events reached the signed sink.
The server recorded an actual deadlock at 10:45:32 +07 between a worker's quota
update and the API's message insert. This is a failure to resolve before the
larger target run, not a passed performance result. Measured jobs peak RSS was
92,303,360 bytes and CPU delta 2.65625 seconds for this failed run.

Both runs cleaned up only their fixture IDs, removed the encrypted checkpoints
and stopped the owned worker. Detailed JSON evidence remains under `work/load/`.
Their API duration/scheduling clock was Windows `GetTickCount64` with 15.625ms
resolution; retain the raw values as coarse observations. The harness now uses
`perf_counter` (`QueryPerformanceCounter`, reported resolution 100ns on this
machine) for durations and records the selected clock in each new result.
Clock resolution is not a claim that measured system latency is accurate to 100ns.

## Smoke after lock-order fix, 2026-10-07

Run `0d1a36bf72c446b3b79850d0db715d9c` used four logical accounts and 30 sends
at 10/sec. All 30 received HTTP202, persisted, reached provider_accepted, committed
usage and reached the HMAC-verified sink. There were no errors, losses, duplicate
events or outstanding usage reservations. API p50/p95/p99 were
16.884/32.069/77.530ms; webhook dispatch upper-bound p50/p95/p99 were
63.728/83.404/163.756ms. The pending-send/webhook sampled peaks were 8/2,
oldest send 0.914345s, and drain time 1.527s. Own fixtures/checkpoint were removed
and the owned worker stopped. Resource sampling used the actual worker PID.
This passing small run validates the repaired path, not the 1000-account target.

## First 1000-account target, 2026-10-07

Run `53d0866addc64382a43b58798c4819a0` used commit
`2b1537421814e8754da4012afe7eab7896ac4921`, a clean checkout at run start,
and an API restarted from that checkout. Later source edits were not loaded by
these processes. One API and one harness jobs process ran on the shared local
Windows machine (12 logical CPUs, 16,505,966,592 bytes physical RAM).
The CPU model was read on 2026-10-08: AMD Ryzen 5 4600H with Radeon Graphics,
6 physical cores / 12 logical processors. Each new report probes available RAM
again; the host is not reserved exclusively for the benchmark.

| Measurement | Baseline | Burst |
|---|---|---|
| Requested rate and nominal duration | 100/sec for60s | 300/sec for60s |
| Accepted / scheduled | 6000/6000 | 18000/18000 |
| Actual acceptance rate | 98.535/sec | 99.607/sec |
| Actual phase completion duration | 60.892s | 180.711s |
| API acceptance p50/p95/p99 | 1449.223/2994.701/5007.938ms | 1462.945/2955.608/5020.254ms |
| Scheduling lag p95 | 268.067ms | 113323.894ms |

All 24,000 acknowledged IDs were present, without duplicate acknowledgements,
unacknowledged persisted messages or HTTP errors. After an additional300.285s
drain budget, the last sampled durable state still contained12,636 pending or
dispatching sends and11,364 provider_accepted messages. Reserved/committed usage
matched that sampled state. Pending-send peak was19,202 and oldest pending age
was about429s. The run is **failed**, not a successful1000-account capacity claim.

For the11,359 signed events received at measurement time, webhook dispatch
upper-bound p50/p95/p99 was668.495/858.653/994.906ms. No bad signatures or duplicate
events were observed. Jobs sampled peak RSS was152,276,992 bytes and CPU delta
536.359375s; API peak RSS118,321,152 bytes and CPU delta237.046875s. These are
single-process measurements, not per-account browser costs.

In this first run the worker was still processing during final counting, so
the final queue sample and subsequent exact event queries represent slightly
different instants (11,364 versus11,369 stored events). They must not be combined
as a consistent snapshot. The revised harness uses repeatable-read queue samples
and stops its owned worker before final reconciliation; it explicitly preserves
unfinished claims and does not call a timed-out drain successful. Both versions
remove only their own synthetic fixtures and encrypted checkpoint. Cleanup passed.

Source inspection found a fixed scheduler tick limiting ready work and a new
TLS CA context built on every HTTP webhook. Optimizations and repeat measurement
are in progress; their benefit is not inferred from source inspection alone.

## Owned-process smoke and second target, 2026-10-08

Both runs began at clean commit `8542f803b495e21bdb6043f5504decefdd7ce25d`,
schema revision0009, PostgreSQL18.6, Python3.12.14, on the same shared Ryzen5 4600H
machine described above. No shared local API/console/jobs stack ran during them;
the existing project PostgreSQL remained running. Other desktop workloads were
not excluded. Each API/jobs process had a4-connection pool without overflow.

Smoke `1e4bc2e0d11f4774bff2a00e234c10f2` used two API and two jobs processes,
four logical accounts, and30 sends at10/sec. All30 were accepted, stored,
provider_accepted, charged once as synthetic committed usage, and delivered to
the signed sink. No errors, loss, duplicate events or remaining reserves were
observed. API p50/p95/p99 was14.474/28.349/86.085ms; webhook upper-bound
p50/p95/p99 was18.367/72.595/74.524ms. Sampled aggregate peak RSS was166,588,416
bytes for API and179,380,224 bytes for jobs. Fixtures and owned processes were
cleaned up. This small smoke passed; it does not establish target capacity.

Target `3d36f63cb02d49dc8c02e6be13772b46` used four API and four jobs processes,
100 tenants with10 accounts each, and24,000 scheduled requests. All processes
were owned by the harness; maximum owned database connections were34.

| Measurement | Baseline | Burst |
|---|---|---|
| Requested rate and nominal duration | 100/sec for60s | 300/sec for60s |
| Accepted / scheduled | 6000/6000 | 17999/18000 |
| Actual acceptance rate | 62.726/sec | 59.768/sec |
| Actual phase completion duration | 95.654s | 301.147s |
| API acceptance p50/p95/p99 | 2455.859/4422.392/5225.571ms | 909.521/3349.462/5023.604ms |
| Scheduling lag p95 | 31450.511ms | 227585.113ms |

The single failed request is classified as `transport_or_invalid_response` by
this harness version; it cannot be narrowed further from that report. Exactly
23,999 acknowledged IDs were persisted and reached provider_accepted, each with
one committed usage entry, event and acknowledged signed webhook. No acknowledged
message was lost and no unacknowledged message was persisted. There were no
duplicate or invalid signed events. The queue drained in2.226s after the load;
the final snapshot was taken after all owned children stopped. Pending-send and
webhook sampled peaks were146/29; oldest pending send reached7.516462s.

Webhook dispatch upper-bound p50/p95/p99 was317.845/462.608/570.724ms. Sampled
aggregate peak RSS and CPU delta were357,048,320 bytes/362.15625 CPU-s for API,
369,979,392 bytes/1515.625 CPU-s for jobs, and127,737,856 bytes/338.015625 CPU-s
for the harness. Own fixtures/checkpoint were removed and all eight children
were reaped. Windows termination exit codes1 here reflect harness cleanup, not
evidence of a spontaneous crash. No production or graceful-shutdown claim follows.

A separate five-second sample during this run found one API process consuming
4.66 CPU-s while the other three consumed0/0.03/0; all four jobs consumed about
4.9 CPU-s each. Thus a shared Windows listening socket did not distribute this
workload across four active API processes. A PostgreSQL activity snapshot had
22/23 runtime connections waiting for client input, with no observed lock wait;
a single snapshot does not rule out transient database contention. These findings
justify measuring explicit request distribution and profiler overhead before
attributing the result to database pool size or claiming multi-process scaling.
The error, API latency and requested-rate checks failed; the capacity gate stays open.

## Dedicated-listener smoke and third target, 2026-10-08

Both runs began at clean commit `021cec31aa98362e9eae09e27ad38d0882fcefbb`,
schema0010, PostgreSQL18.6 and Python3.12.14, on the same shared Windows Ryzen5
4600H machine. The local API/console/jobs stack was stopped. Each owned API
process had its own loopback listener, with request-index round-robin routing
by the harness. A production load balancer was not measured.

Smoke `9b6181fccfe1485cb510938b36ddb729` used2 API +2 jobs and30 requests at10/sec.
Each API accepted15 requests. All30 completed the durable message/usage/event/
signed webhook path without errors or loss. API p50/p95/p99 was
14.869/58.984/64.523ms; webhook upper-bound p50/p95/p99 was18.700/55.796/60.255ms.
All checks passed; own fixtures, checkpoint and processes were cleaned up.

Target `46ee4f0120c04b719ce051ba829ce640` used4 API +2 jobs,100 tenants with10
accounts each, and26 maximum owned database connections. It ran from12:27:25.923
to12:33:24.971 UTC, including warm-up, load, drain and cleanup.

| Measurement | Baseline | Burst |
|---|---|---|
| Requested rate / nominal duration |100/sec for60s|300/sec for60s|
| Accepted / scheduled |6000/6000|18000/18000|
| Actual acceptance rate |99.998/sec|206.123/sec|
| Actual phase completion duration |60.001s|87.327s|
| API acceptance p50/p95/p99 |21.781/35.008/73.279ms|74.754/125.316/157.171ms|
| Scheduling lag p95 |6.151ms|25945.095ms|
| Maximum observed in-flight requests |33|35|

Each of the four API targets accepted exactly1500 baseline and4500 burst requests,
without transport/status/response errors. All24,000 accepted IDs persisted, became
synthetic provider_accepted, committed usage exactly once, and produced24,000
unique signed webhook acknowledgements. There were no lost/unacknowledged persisted
IDs, invalid HMAC/scope, duplicate events, failed/unknown messages or remaining
reservations. The final snapshot was taken after all owned API/jobs children
were stopped/reaped and sink handlers settled.

Pending sends peaked at16,075, pending webhooks at43, oldest send at203.819047s;
the additional drain took202.886s. Webhook dispatch upper-bound p50/p95/p99 was
295.718/530.613/679.547ms, max1321.948ms. This measures event creation to sink
receipt, not queue admission to provider acceptance: a low webhook latency does
not erase the send backlog. Sampled aggregate peak RSS / CPU delta were
350,928,896 bytes /342.03125 CPU-s for API,198,766,592 bytes /686.1875 CPU-s
for jobs, and129,544,192 bytes /127.40625 CPU-s for the harness.

Only the requested-rate check failed. The achieved206/sec with35 peak in flight
does not prove an API saturation limit: harness scheduling and shared-host CPU
contention need separate measurement. Across the nearest saved burst sample
boundaries59.994→147.490s (87.496s), the harness used86.062 CPU-s (~0.984 core),
each jobs process ~86.1 CPU-s (~0.985 core), and each API process64.56–65.72 CPU-s
(~0.738–0.751 core). CPU saturation in the generator process is evidence for a
generator-side limit in this layout; it does not identify which Python/HTTP
component consumes that CPU. The150-request in-flight bound was never reached.
Two jobs also built a substantial backlog;
this is not sustainable100/sec end-to-end evidence. Source, API routing and jobs
count all differ from the previous run, so their individual causal contributions
cannot be isolated from these observations. No thresholds were relaxed.
All six owned children and exact fixture IDs were cleaned up; the encrypted
checkpoint was removed. Windows cleanup termination exit codes1 are not evidence
of spontaneous process crashes or graceful-shutdown correctness.

## Run commands

Run from the repository root using the project virtual environment.
The repository's local PostgreSQL must already be running with current migrations
and development configuration. With `--api-workers 0` (the default), the shared
API must also be running on `http://127.0.0.1:8000`; the harness never restarts it.
With `--api-workers 1..4`, the harness starts and later reaps its own API processes
on one newly allocated loopback port; an existing API is not needed or changed.

```powershell
# No credentials read, sockets opened, fixtures created, or load issued:
.venv/Scripts/python.exe scripts/load_simulator.py --profile target

# Plan only: four owned API processes and four disjoint jobs shards.
.venv/Scripts/python.exe scripts/load_simulator.py --profile target --api-workers 4 --jobs-workers 4

# Four logical accounts, 30 requests at 10/sec; real HTTP + jobs + PostgreSQL + HMAC:
.venv/Scripts/python.exe scripts/load_simulator.py --run --profile smoke

# Validate owned process lifecycle and the complete synthetic path first.
.venv/Scripts/python.exe scripts/load_simulator.py --run --profile smoke --api-workers 2 --jobs-workers 2

# Latest reproducible 24,000-request target; still fails the requested burst rate.
.venv/Scripts/python.exe scripts/load_simulator.py --run --profile target --api-workers 4 --jobs-workers 2 --api-routing round-robin

# Discover the current API process for optional CPU/RSS measurement:
Get-NetTCPConnection -LocalAddress 127.0.0.1 -LocalPort 8000 -State Listen |
  Select-Object -ExpandProperty OwningProcess

# 100 tenants × 10 accounts; 100/sec for 60sec, then 300/sec for 60sec.
# Replace 12345 with the observed current API PID, or omit --api-pid.
.venv/Scripts/python.exe scripts/load_simulator.py --run --profile target --api-pid 12345
```

The target plan schedules 24,000 distinct sends, with at most 150 in flight. The
baseline/burst rate and duration, fixture dimensions and drain timeout have
explicit CLI overrides. No persistent environment or scheduler constants change.
Default invocation prints a plan; `--run` is always required for execution.

## Isolation and workload

Only this repository's `scripts.local.environment()` is used. Both database URLs
must target `127.0.0.1:55432/messenger_platform`, `APP_ENV=development`, and local
webhooks must be explicitly enabled. Other projects and their secrets are never
read. API URLs must be literal loopback HTTP URLs.

Fixture setup inserts separate users, workspaces, simulator accounts, scoped
keys, quotas and endpoints in one guarded admin transaction. It is not an IAM
signup benchmark. Every timed send uses the real running HTTP API. The sink
listens on an ephemeral literal `127.0.0.1` port and verifies HMAC over exact raw
bytes, timestamp freshness, synthetic flag, account/workspace/event scope.

The harness starts 1..4 direct jobs processes, each with its own exclusive
assignment group. Fixture tenants are divided round-robin into disjoint shards;
each tenant belongs to exactly one group. `WORKER_TENANT_IDS` is cleared.
A whitelist passes runtime configuration and required OS variables;
admin/identity and unrelated shell credentials are excluded from both jobs and
owned API children. Every owned process has a bounded runtime pool of 4
connections with zero overflow. The harness admin pool is 2 with zero overflow,
so four API plus four jobs processes permit at most 34 connections in this run.
Existing app processes are outside that budget. The API benchmark uses integration
keys, so owned API children do not open an identity database pool.

Owned API processes share one inherited listening socket. Windows transfers its
descriptor with `socket.share/fromshare` over child stdin; POSIX uses `pass_fds`.
Each process runs Uvicorn directly, without a process manager or venv redirector.
Readiness markers are created only after application startup. The harness waits
for every marker and checks every owned process throughout the run. A startup
failure or unexpected child exit fails the run and triggers all-child cleanup.

For comparison with the shared Windows listener, `--api-routing round-robin`
creates one dedicated loopback listener per owned API process. The harness routes
request indices evenly across those listeners with one global in-flight limit;
each phase records attempts, acknowledgements, statuses, safe error types and
acceptance latency per target. The report maps each target to its owned PID.
This measures API processes directly; a production reverse proxy/load balancer
is explicitly unmeasured. The default shared-socket mode remains available.

The revised implementation uses 32 scheduler slots per jobs process and immediate
fair requeue after work completes; empty tenants back off from 250ms to 1s.
The first target above used the previous global 250ms tick. Two seconds of process
warm-up precede the load. Existing local API,
PostgreSQL, console, jobs and unrelated applications still cause resource
contention. This is a shared development-machine measurement.

Every planned request is eventually issued: the in-flight limit delays the
original schedule when overloaded. Requests are never silently dropped and never
automatically retried. Schedule lag, offered rate, achieved issue rate and achieved
acceptance rate expose this backpressure. Transport errors may leave a durable
message without a client acknowledgement; exact ID set reconciliation reports
that separately from missing acknowledged messages.

Results are written to `work/load/<run-id>.json`. Only aggregate synthetic
metrics, software/hardware details, owned PIDs and a run identifier are included. Tokens,
messages, email addresses, hostnames, usernames and connection URLs with passwords
are excluded. Each child's safe operational log is under the same work folder.
An encrypted fixture-ID checkpoint is written before setup commit, using this
project's development encryption key. API and HMAC secrets stay in process memory.
Each report captures the local Git commit and whether the checkout is dirty;
Git failures produce explicit unknown values. This identifies source on disk at
run start, not an independently verified revision of an already-running API.
Owned API/jobs import that checkout without reload during the run. Resource
samples retain each PID's reading and sum all PIDs for each role. An absent,
unreadable or exited PID makes that sample's role aggregate null and adds an
explicit unmeasured note; null CPU/RSS must never be interpreted as zero usage.
`resource_summary.<role>.peak_rss_bytes` is the maximum sampled aggregate role RSS
(`rss_bytes` summed within each sampling interval). The sample field
`sum_process_lifetime_peak_rss_bytes` instead sums OS-reported individual process
lifetime peaks, which can occur at different instants; it is an upper bound, not
a measured simultaneous aggregate peak.

After the load and drain budget, final reconciliation first stops and reaps every
owned API/jobs process, then lets active sink handlers settle. With owned API
children, no owned request handler survives to change the final counts. In existing
API mode, that server remains running: settled client request coroutines do not
prove server-side completion after a timeout or transport error. The report marks
that completion unknown/unmeasured, and final counters may still change while a
server handler finishes. On every exit path cleanup
attempts to stop all owned children, closes the parent socket and removes readiness
markers. It then disables this run's assignments and revokes its keys. If any child
cannot be reaped, fixtures/checkpoint are retained instead of being deleted under
a running worker. Otherwise cleanup deletes only exact IDs created
by the run, following current reflected FK order, including newly migrated tenant
tables. It never truncates tables or stops existing API/jobs/PostgreSQL processes.
The checkpoint is removed after successful cleanup; if cleanup fails, it remains
encrypted for explicit recovery. An unreadable or partially written checkpoint
records only its decoding error type, skips fixture database mutations, and still
closes the sink/engine and saves the final report. No fixture IDs are guessed.
A hard process/host kill cannot execute Python
cleanup; retain the checkpoint and use only its recorded IDs for recovery.

## Measurement definitions and result template

| Field | Result / interpretation |
|---|---|
| Run ID, start/end, schema revision, versions | Captured in each JSON; first target at revision0007 |
| OS, CPU count, physical RAM | Captured locally at run start; no machine identity |
| Logical accounts / real browser sessions | Target 1000 / always 0 |
| Baseline offered / achieved rate | Target 100/sec; measured issue and acceptance rates separately |
| Burst offered / achieved rate | Target300/sec for60s; first run achieved99.607/sec, target not met |
| API acceptance p50/p95/p99 | HTTP send start to completed 202 response; target p95 <500ms |
| Schedule lag p50/p95/p99 | Actual issue time minus original scheduled time |
| Webhook latency p50/p95/p99 | Conservative upper bound described below; target p95 <2s |
| Queue peak / oldest send / drain time | Sampled every 500ms; peaks between samples may be missed |
| HTTP statuses / transport errors | All scheduled attempts accounted; no silent dropping |
| Failed / expired / outcome_unknown | Explicit final message status counts |
| Accepted / persisted / usage / received events | Exact ID set and count reconciliation |
| Duplicate webhook events / bad HMAC or scope | Counted; duplicate delivery does not imply duplicate message |
| Idle/peak jobs RSS and jobs CPU delta | Warm-up baseline and sampled aggregate of every owned jobs PID, plus per-PID values |
| API RSS / CPU | Aggregate of every owned API PID, or the supplied existing `--api-pid`; missing probes are unmeasured |
| Cleanup | Own fixture IDs removed, or encrypted checkpoint retained |

`event_log.created_at` is a PostgreSQL transaction-start timestamp set before the
event commit. The sink records wall-clock time after receiving the complete signed
body. Their difference includes pre-commit time and delivery/body-transfer time;
on the same host clock it is a **conservative upper bound for commit → webhook
dispatch start**, not an exact measurement of that interval. The report labels it
`webhook_dispatch_upper_bound_ms`. It must not be relabeled as exact commit timing.
There are no fabricated timestamps or claimed sub-millisecond clock guarantees.

Quantiles use nearest rank. A run exits nonzero when measured checks fail,
including error/loss/accounting discrepancies, undrained queues, latency targets,
or achieved issue/acceptance rate below 95% of the requested rate. Passing the
small smoke does not establish the 1000-account target. Run-level results are
local evidence; no SLA is inferred.

## Capacity planning and remaining measurements

For a **measured stable** per-process throughput `R` at acceptable latency and
memory, a provisional worker count is `ceil(peak_required_rate / (R × U))`, where
`U` is an explicit utilization/headroom choice, for example 0.7. Do not extrapolate
linearly past tested PostgreSQL/queue contention or use burst throughput as a
sustainable rate. Node count is the maximum of CPU-, memory-, disk- and connection-
limited counts after reserving capacity for API/database/OS and failure recovery.

Browser and official API connectors require their own measured idle/active RSS,
CPU, profile disk, reconnect cost and inbound event rate. Dividing this simulator
worker's memory by 1000 logical accounts does not yield browser cost per account.
Storage estimates need measured bytes per retained message/event/media/profile
and backup amplification; egress needs measured payload/delivery/retry bytes.
No prices, operating margin or real connector density are asserted here.

Still required: long soak; worker stop/restart and storage fault/recovery scenarios;
one slow integration beside healthy tenants; real browser fixtures; representative
connector sessions; bounded-queue admission under sustained overload; production
hardware/economics. This harness records queue growth but does not itself enforce
a new production queue limit.

Verification of the harness on 2026-10-08: all 25 tests in
`tests/test_load_harness.py` passed in 6.60s. They cover both API routing modes,
per-target accounting, a shared in-flight bound, safe error-type counters,
target-plan arithmetic and bounds,
disjoint fixture shards, connection limits, secret-free child environment,
bounded scheduling without dropped attempts, invalid-response accounting,
cancellation, local HMAC/scope validation and aggregate process resource probes.
Real local Uvicorn child tests cover startup success/failure and early child exit,
assert every child is reaped, and prove the exact listener port can be bound again
with Windows `SO_EXCLUSIVEADDRUSE` (without `SO_REUSEADDR`). These lifecycle tests
use a synthetic ASGI app and no database credentials; they do not establish
multi-process application throughput. The subsequent actual smoke passed and
target failed as recorded above; further optimization and repeat measurement are required.

## Worker CPU diagnostic after the second target

A bounded local diagnostic used four synthetic tenants, 16 accounts, real project
test PostgreSQL and a MockTransport returning HTTP204. It excludes real HTTP
webhook transport, the load generator, provider I/O and continuous scheduler
polling, so it cannot replace the target benchmark. Each run reconciled and
removed its own216 messages, committed usage and delivered webhook rows.

Control `5756366d144942ca9b391b76327f572e` measured100 busy turns at1.978s wall /
1.984375 CPU-s and100 empty turns at0.538s wall /0.53125 CPU-s. A separate profiled
phase showed repeated SQLAlchemy expression/cache-key construction among CPU
costs. The profiler itself more than doubled execution time; asynchronous
cumulative times overlap and must not be added as CPU fractions.

The worker now reuses immutable bound Core statements without caching tenant
context or row results. Finalization reuses the account→outbox→message locks
already held by the send transaction; other callers still acquire them in that
order. All47 focused worker/inbox/webhook/lock-race tests passed in29.66s.
The subsequent control `61e555b0b38e4ac5b957e4dc9955746e` observed100 busy turns at
1.503s wall /1.484375 CPU-s and100 empty turns at0.454s wall /0.453125 CPU-s.
These are single bounded observations on shared hardware, not a sustained
throughput guarantee. The subsequent third target is recorded above and still
fails the requested burst-rate check.

## Regression smoke after durable MAX integration — 2026-10-11

Run `e28dcda660674617b5ede1dd50b9f161` used clean commit `d945f74`, schema0017,
two owned API processes on separate listeners and two owned jobs processes.
Round-robin sent15 requests to each API. All30 synthetic sends were accepted,
stored, provider_accepted, usage committed and acknowledged by signed customer
webhooks, with no errors/loss/duplicates/residual reservations. Observed rate10.0/s,
API acceptance p95 67.954ms, webhook creation-to-sink upper-bound p95 62.560ms,
drain0.516s. All four processes were reaped and only owned fixtures were removed.
MAX was disabled in this runtime; this regression exercises the common queue/API.

This is a small30-message/four-logical-account smoke. It does not supersede any
failed target above or establish1000-account capacity, provider throughput, browser
density or a production SLA. Admission now holds the authorizing key/membership
through commit; requests sharing one key can serialize while quota is acquired.
Further target profiling must include that contention and the new authorization
checks, rather than attributing smoke differences to a single cause.

## Shared Inbox changes and measurement boundary — 2026-10-11

Schema0018 adds durable conversations/contacts/control journal. All message writers
now serialize account → conversation before connection/outbox/message, and operator
commands and dispatch recheck assignment/control version. Scoped Inbox reads hold
current membership/key permissions through their queries. These changes need a new
representative target measurement, including shared-key and same-thread contention.
The three failed1000-account targets above remain open; mock UI, PostgreSQL race
tests and a two-operator browser scenario cannot establish capacity or browser density.

Post-commit smoke `8d951f367ba94a3d94cbb77b694d2ff6` used clean `e82a771`,
schema0018, two owned API listeners and two owned jobs processes. It accepted and
processed30/30 sends at10.0/s,15 perAPI, with one committed usage and signed webhook
permessage, no errors/loss/duplicates/residual reservations. API p95 121.017ms,
webhook creation-to-sink upper-bound p95 111.685ms, drain0.511s. All four processes
were stopped/reaped and the reflected FK-order cleanup removed only owned fixtures,
including their conversations. This30-message regression leaves the target gate open.

## Billing foundation contention boundary — 2026-10-11

Schema0019 adds finite billing periods and account/seat allocations. Admission,
settlement and management serialize on one subscription guard per workspace;
period counters are durable and late usage stays in its original period. These
changes need a new representative target measurement covering many accounts in
one workspace, shared keys, queued sends and concurrent management/cancellation.
The three failed1000-account targets remain open. Small fixture, UI and race
checks do not establish throughput or a production SLA.

The harness provisions finite synthetic subscriptions/periods, allocated accounts
and owner seats. Its drain check now compares current period and quota projection
aggregates. Fixture cleanup disables the immutable billing journal trigger only
inside an exact owned-tenant administrative transaction, restoring it before
commit; normal runtime cannot modify/delete that journal.

Post-commit smoke `710ed6870c584f3da6eccf3fd679a1c8` used clean `42bfafd`,
schema0019, two owned API listeners and two owned jobs processes. It accepted and
processed30/30 sends at10.0/s,15 perAPI, with30 committed usage rows and signed
webhooks, no errors/loss/duplicates/residual reservations. Period and quota
aggregates both show committed30/reserved0. API acceptance p95 118.450ms, webhook
creation-to-sink upper-bound p95 111.348ms, drain0.533s. All four owned PIDs were
absent after stop/reap; exact fixtures removed and encrypted checkpoint absent.

The preceding run `31dc183a1b2f4620a5ac66b5ad6bcde9` accepted30/30 but failed
to serialize the final report because PostgreSQL SUM(BIGINT) returns Decimal.
It is not a passing measurement; its last checkpoint was preserved and annotated,
without inferring final results. Its four processes and workspace/user fixtures
were separately verified absent before retry. `42bfafd` converts counters to exact
JSON integers;26 harness checks including actual aggregate serialization passed.
These smoke results do not close any of the three failed1000-account targets.

## Payment0020 regression boundary — 2026-10-11

Clean `0ec0a67`/schema0020 smoke `988a14561fae4f4d85a841b8e937b58b` used two
owned API listeners and two jobs, with fake payment effects absent from the child
environment whitelist. It accepted/processed30/30 at10.0/s,15 perAPI, with no
errors/loss/duplicates and one committed usage/signed webhook permessage.
Period/quota both committed30/reserved0. API acceptance p95121.477ms, webhook
creation-to-sink upper-bound p9588.795ms, drain0.541s. Four own PIDs absent;
exact fixture workspace/user rows0 and encrypted checkpoint absent.

After cleanup, read-only counts and canonical fingerprints of all57source tables
matched the saved pre-smoke encrypted snapshot `e0f312b560f542eb80cc6c7d73d6d87c`;
the nonempty actual-browser payment fixtures were preserved. Cleanup now restores
period/intent cycle hints and payment immutable guards in its exact-tenant transaction.
The earlier full-suite cleanup failure is documented in verification and is not
a passing result. This small smoke measures messaging regression with payment
effects off. Payment-provider contention/load, representative management overlap,
live connectors and all three failed1000-account targets remain open.

## Локальная regression после refund0021 — 13.10.2026

Clean `e02afa6`, schema0021, run`6f58e869e1a84d848fb22bb97c6e42ac`:
2API+2jobs, explicit round-robin,15requests perAPI. Smoke30/30 at10.0/s,
0errors/loss/duplicates, allprovider_accepted/committed usage/signedwebhooks;
quota/period30committed/0reserved. APIp95107.812ms, webhook creation-to-sink
upper-boundp95113.229ms, drain0.520s. Four owned PID1908/13380/14972/16508
absent; own workspace/user rows0, encrypted fixture checkpoint absent.
All63source table counts/canonical fingerprints match pre-smoke encrypted
backup`a8186e909c0c437daaf3fe5771281b5e`: unrelated billing/refund/Inbox/browser
evidence retained. Fake payment effects/role URLs are excluded from load children.

Это small messaging regression, не target throughput, real browser capacity,
live connector или payment-load proof. Три прежних1000-account FAILED targets
сохранены выше; capacity gate остаётся открытым.

## Realtime0026–0027 regression smoke — 2026-10-15

Run `3cda710c58c14d5392764f4694f25b2d` began at clean `31ff0e9`, schema0027,
with two owned API listeners, two jobs processes and four logical accounts.
Round-robin baseline accepted and processed **30/30 at10.0/s for3s**,15 perAPI:
zero errors/lost accepted IDs/duplicates/HMAC failures,30 unique signed webhook
events,30done outbox rows/provider_accepted messages/committed usage rows.
Period and quota both committed30/reserved0. API acceptance p95/p99 was
**154.706/158.222ms**; webhook conservative upper-bound p95/p99 was
**122.282/127.551ms**. Sampled queue peaks were4sends/1webhook, oldest pending
send0.469539s; drain0.504s.

The webhook metric is sink complete-body receipt minus `event_log.created_at`
(transaction-start timestamp before commit): a conservative upper bound for
commit-to-dispatch-start on same-host clocks, not an exact commit timestamp or
worker send-start timer. The host was shared; scanner dependency downloads ran
in parallel. These30samples do not establish isolated capacity or a latency SLA.

The four direct owned processes were reaped; an independent check found none of
PID3052/17052/9188/3116 and no listeners on59164/59165. Termination exit codes1
reflect harness cleanup and do not demonstrate graceful application drain.
After exact fixture cleanup, all79table counts/canonical hashes7381rows and
payment/financial/collaboration/realtime protection definitions matched encrypted
backup `8e5cc11472954b96bc16034151b7cdd8`.
Evidence: `work/load/3cda710c58c14d5392764f4694f25b2d.json`,
`work/realtime-post-smoke-preservation.json`.

This closes the local small messaging regression for this realtime source/schema
slice. The three historical1000-account FAILED targets above remain FAILED/open;
reconnect storms, slow readers/noisy tenants, real browser/provider capacity and
the remaining A–F requirements need separate evidence.
