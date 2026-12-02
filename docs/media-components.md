# M1 media: structural inspection and antivirus protocol components

Component implementation, status2026-10-18. The application has no media upload,
quarantine, scan job, proof capture, promotion or private download route yet.
TEST and DEV now use the locally qualified0028
[Inbox storage authority](inbox-storage-authority.md), with1996 full backend
tests and nonempty encrypted restore passed. Its four media occupancy
fields are constrained to zero and allocate no upload bytes. These components
do not enable connector media or make M1 ready. The next integration is described in
[the M1 plan](inbox-media-next-plan.md).

## Authenticated raw-body intake component

The unwired [raw-body helper](media-upload-body.md) accepts only a separately
authorized/admitted intent's exact1..2MiB length and SHA256. It checks bounded
raw headers before receive, rejects ambiguous framing/compression/ranges, requires
exact EOF/length/hash and bounds idle/total time, events and process reservations.
The overall monotonic budget is at most15s; local limits are8active/process,
2/global user,2/global session,4/workspace/process and32MiB logical copy budget.
The caller retains the permit through final storage/commit/cleanup. A receive
that suppresses cancellation keeps its process slot until actual completion.

Final125component tests passed0.58s; Ruff and independent source review passed.
The first ignored draft run121PASS/1FAIL exposed Windows early-timer error
classification; source review also found workspace-multiplied session limits.
Both are repaired with regressions. This result is separate from full1996 and
optional299. There is no raw route/middleware exemption, durable intent/lease,
encrypted blob write or scanner integration. ASGI server frame allocation and
full-process RSS are outside this helper's logical copy bound.

## Structural inspection

`messenger_platform_jobs.media_inspection.MediaInspector.inspect(data, media_type)`
accepts immutable bytes, 1..2097152 bytes, and only `image/png` or `text/plain`.
Its result binds the original SHA-256 and byte length to a versioned structural
policy. `structural_ok` is a structural observation; every result explicitly
contains `antivirus="not_run"` and `production_ready=false`.

The parent imports no Pillow decoder. A fresh isolated Python child receives one
bounded stdin record and returns one strictly validated JSON record, at most 4 KiB.
No user-provided body, filename, storage path, tenant identifier or secret is
placed in its arguments or environment. The environment contains only required OS paths and an owned
temporary directory. Original bytes are neither normalized nor re-encoded.

Windows 10+ uses creation-time `PROC_THREAD_ATTRIBUTE_JOB_LIST`, suspended
membership verification, a non-inherited Job handle, and an explicit stdio
handle allowlist. The Job limits process and aggregate committed memory to 256 MiB,
per-process CPU to 3 seconds, and active processes to 8. The controller enforces a
maximum 5 second inspection deadline, followed by bounded termination/reaping and
pipe drain. Only the controller performs nonblocking parent pipe I/O; native
decoding runs in the child. Cancellation waits for physical cleanup. A cleanup
failure poisons process-wide admission. At most two inspections run per parent,
and a single inspector rejects overlapping calls without queuing their bytes.

This is process lifetime and resource containment, not a restricted-token,
filesystem or network sandbox. It is not sufficient for production isolation of
a compromised decoder. The Linux selector is deliberately disabled with
`inspection_platform_unverified`; a private draft adapter and pinned Linux wheels
are not Linux runtime evidence. Only actual Windows/Python3.12 execution is
recorded in [verification](verification.md).

The PNG policy accepts a deliberately narrow subset: bounded dimensions/pixels,
allowed color/depth combinations, checked chunk CRC/order/count, only
IHDR/PLTE/tRNS/IDAT/IEND, complete bounded zlib scanlines, valid filters and
palette indices, then Pillow 12.3.0 `verify` and a separate reopen/`load`.
APNG, ancillary chunks and trailing data are rejected. A structurally valid PNG
outside this subset can therefore be rejected by policy.

TXT means strict UTF-8 without BOM, prohibited control characters or the full
Unicode Bidi_Control set; tab, CR and LF are allowed. This is not a semantic
detector for markup or PDF-looking ASCII. Future downloads must use a canonical
`.txt`/`.png` filename, the verified MIME, attachment disposition and nosniff.

## ClamAV INSTREAM

`messenger_platform_jobs.media_antivirus.ClamAVInstreamClient.scan(data)` sends
the same immutable bounded bytes to one application-configured numeric loopback
endpoint. Hostnames, scoped and IPv4-mapped IPv6 addresses, paths, URLs and remote
addresses are rejected. The client sends fixed INSTREAM and VERSION commands
over separate connections. Each invocation owns and synchronously closes its socket.

Chunks are at most 64 KiB, the reply at most 4096 bytes, and connection/write/read
operations have deadlines within a maximum 15 second total deadline. Cancellation
propagates after socket close. There is no connection pool, blocking executor or
unbounded `wait_closed`. The caller must separately bound concurrent scans.

Only exact `stream: OK` followed by NUL and normal EOF returns
`clean_observation`. A complete bounded FOUND response returns `infected`, except
scan-limit heuristics, which remain `unconfirmed`. Errors, truncation, additional
records/bytes, resets, unavailable peers and timeouts also remain `unconfirmed`.
Every result includes the caller-computed SHA-256 and length; raw signature names
and native diagnostics never enter its fixed failure codes.

The VERSION probe waits for one NUL-terminated record and normal EOF. It parses
the engine version, daily database number and build timestamp. A comparison
uses metadata from the verified deployment and expects clamd to report time in
UTC. The comparison rejects an unexpected version or build timestamp, a future
build, and a daily database older than 48 hours.

On the Linux cloud stand, the Debian 13 packages for ClamAV 1.4.6 were checked
against the archive-signed package index and extracted into the workspace.
The daemon bound to loopback with an upstream unit-test CVD and a synthetic
marker signature. Actual INSTREAM returned clean observations for the demo TXT
and PNG, and FOUND for the marker. VERSION matched the fixture version and
timestamp, the CLI rejected its age, and the probe returned unavailable after
the daemon stopped. The environment network proxy returned 403 for the official
signature CDN.

These results cover the native protocol and version check. Media promotion
still requires the qualified daemon and production database provenance, plus
durable scan evidence. The [prerequisite record](media-scanner-prerequisites.md)
covers the separate Windows setup and updater history.

## Original authority between SQL and file I/O

`messenger_platform_api.media_auth` adds a separate immutable `MediaActor` for an
existing scoped conversation. It captures the original cookie/session/user,
membership and factor generations, with the cookie digest excluded from repr.
It holds no SQL session. `media_scope` creates a bounded SQL phase and preserves
the captured read/write/manage action; final checks repeat that action instead
of falling back to read permission.

Capture and final gates use non-touch identity checks, current parent/account and
membership scope, owner MFA, deferred constraints and a fresh database clock
after waits. Read-authorized POST still requires normal mutating CSRF/Origin
checks. Relevant credential/origin headers, including Referer fallback, must be
unique, bounded ASCII without NUL/CR/LF. No helper reads the body or performs
file/native/network I/O; callers must exit the SQL scope before that work.

The component passed57 focused checks, including actual PostgreSQL account/IAM/
identity-lock revocation and expiry races, rollback/commit, cancellation and pool
release. It is not wired into a route and does not authenticate an upload ticket,
reserve storage or make a file available. That integration remains M1 work.

## Storage authority source and pending cutover

The0028 source seals the existing policy1 Inbox meter behind prepare/positive
charge functions, an incrementally derived eight-dimensional shadow and
transaction-bound receipt/birth/first-cleanup proofs. Its cap expression includes
future media payload and metadata reserved/retained fields, all hard-zero in
this revision. Existing sealed Inbox purge retains its original byte-release
authority; no media deletion or reservation capability is added.

The [authority boundary](inbox-storage-authority.md) documents exact sources,
lock order, roles, ACL/default-ACL checks, public-relation trigger scope and
cleanup limits. [The cutover plan](inbox-storage-authority-next-plan.md) preserves
the earlier codec-only evidence and outstanding0028 qualification gates. This
source preparation is not a DEV preservation/restore or an M1 upload result.
After four retained failed scratch attempts
and root-owned SQL/seed repairs, the fifth owned nonempty0027→0028 rehearsal
passed 2 tests in 9.71s. TEST subsequently upgraded to0028 with all79 prior
tables/53344rows preserved. DEV remains0027 under a fresh79-table/7381-row
encrypted checkpoint. Separate focused checks are recorded on the authority
page; full-suite, DEV preservation and new-schema encrypted restore gates remain
pending. No upload reservation, scanner proof or authenticated download is wired.

## Dependency and test profiles

Pillow 12.3.0 is pinned only in the optional `media` extra and `uv.lock`.
The base API environment does not need Pillow. Existing package versions were
unchanged when the optional extra was locked. Native installation uses wheels,
not an implicit source build.

Base contracts live in `tests/test_media_inspection_contract.py`,
`tests/test_media_import_boundary.py` and `tests/test_media_antivirus_protocol.py`.
The explicit `tests_media/` profile runs the real decoder and OS containment
checks. It has no conditional native-test skips; unsupported platforms fail
instead of producing a green native gate. Default `pytest` selects `tests`, so a
release claiming media inspection must explicitly include `tests_media` with
the optional extra installed.

For an already prepared optional environment, a focused root invocation is:

```powershell
$env:UV_PROJECT_ENVIRONMENT = "$PWD/work/media-test-env"
.venv/Scripts/python.exe -m uv run --frozen --no-sync --no-config --no-python-downloads python -m pytest tests/test_media_import_boundary.py tests/test_media_inspection_contract.py tests/test_media_antivirus_protocol.py tests_media -q --tb=short
```

The full PostgreSQL suite additionally needs this repository's guarded local
test launcher and its separately provisioned test database. Component results do
not extend the earlier 1621-test realtime baseline to unrun integration code.
