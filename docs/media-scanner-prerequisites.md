# Public prerequisites for the future M1 media scanner

**Local dependency preparation, updated2026-10-24 +07:00. Package signature
verified against the pinned Talos key. Three database files are now present;
scanner and application M1: NOT READY.**

## 24 October: owned clamd prelaunch resource refusal

The separately reviewed foreground component controller rechecked117 qualified
sources,34 pinned runtime EXE/DLL/certificate files, the readonly five-file
database snapshot and configuration template. Its unchanged6GiB free-RAM gate
refused startup:6377914368bytes available,6442450944 required. The profile ended
in1.109s with0total/0active processes, no child, no scan and no cleanup errors.
The empty Job handle closed, and all guarded input bytes/attributes were exact
afterwards. This is not an engine-load, VERSION, EICAR or INSTREAM result.
There was no retry, reduced resource limit, updater or application flag change.

Ignored evidence is `work/media-clamd-root-review-first.json` and
`work/scanner/clamd-actual-fcf940083cdc4d4bba0d21c0d246ee0a/component-report.json`.
The latter SHA256 is
`a3c71522026535da76535175d588ce0df1678efeb89d842574ef683c48e0efbd`.
The frozen controller draft and its separate execution copy remain retained;
AV readiness is false. Independent SQL/receipt work continues while the actual
loaded-engine component gate remains open.

## 24 October: complete files and post-update verification

A new root review retained the official configuration and all resource/cooldown
limits. All115 qualified source files,75 prior static evidence files and198
package files were checked. Available RAM passed the unchanged6GiB startup
gate, and the third actual FreshClam run completed in44.110s, native exit0.
FreshClam tested the updated daily.cld and downloaded main.cvd successfully.
Its two processes ended with0active, the direct child was reaped and cleanup
errors were empty. Start free RAM was6554546176bytes, minimum5791387648bytes;
peak native job committed memory690466816bytes, CPU7.671875user/1.890625kernel
seconds. These are updater measurements, not scan capacity.

Five subsequent owned Sigtool probes passed with `--fips-limits` and the pinned
packaged certificate: info for all three databases, and detached verification
for main and bytecode, both signed by `ClamAV_datafiles_release`. All five jobs
ended empty without cleanup errors. Source files and database bytes were exact
before/after these probes; no updater, daemon, scan or external network ran in
the verification probes themselves.

| Current local database | Version/signatures | Bytes | SHA-256 |
|---|---|---:|---|
| main.cvd |63/3287027|89072577|`0b2182d229f46981ec8f535382222f7c9dfdd656b250ad47988b910a8d302365`|
| daily.cld |28162/355787|86301184|`3be4068db3b1cce2d617b227b417f9fadb5b56fc0089961f6b28b79c76394b10`|
| bytecode.cvd |339/80|281702|`6d4aa01f219e988060fc419f495d07f27e0cdf1a2cccc065971da922c76f7ffb`|

Daily was built2026-10-23T06:24:08Z and was within48hours at verification.
It is a local CLD derivative, with no standalone signature claim. FreshClam
creates CLD when applying CDIFF patches to CVD/CLD; this is the documented
[format relationship](https://docs.clamav.net/appendix/Terminology.html) and
[incremental updater path](https://docs.clamav.net/appendix/CvdPrivateMirror.html).
Its recorded chain begins with the previously independently verified daily.cvd
v28154/hash af003f6e… and the reviewed official updater run. Main and bytecode
received the direct detached-signature checks; these distinct origins are not
collapsed into a claim of three independently signed CVD files.

New ignored evidence under the original owned bootstrap directory:
`freshclam-root-review-20261024-first.json`,
`freshclam-root-reviewed-20261024.process.json`,
`resulting-database-verification-20261024.json`, plus five process reports/logs.
No further updater retry was made. Actual whole-engine loading/version and
database identity, scan/resource/INSTREAM failure gates, AV promotion authority
and full M1 remain unqualified; the application AV gate remains closed.

## 23 October: startup resource refusal

On 2026-10-23 root reviewed one further official FreshClam run after the native
cooldown had expired. All 198 extracted package files / 939657665 bytes were
compared with the pinned signed ZIP, and prior evidence plus the native updater
state were checked before execution. The owned controller refused to launch:
available physical memory was 5586698240 bytes, below its unchanged 6 GiB startup
threshold. The job had zero processes, no child or network operation started,
and the new updater reservation was not consumed. Previous evidence, package
files and databases remained unchanged. This is a resource refusal, not a third
native update or a new database verification. The required database set remains
incomplete and the AV gate remains closed.

The ignored review and controller report are
`freshclam-root-review-20261023-first.json` and
`freshclam-root-reviewed-20261023.process.json` under the original owned scanner
bootstrap directory. Their SHA-256 values are recorded in `docs/verification.md`.

The following15October history records public upstream metadata and preparation for the
future [M1 media vertical](inbox-media-next-plan.md). Official portable packages
were downloaded, checked, and unpacked under ignored owned workspace directories.
An extractor, isolated public-key GPG verification, ClamAV version/help probes,
two foreground FreshClam attempts, and verification of two resulting signed CVDs
ran. That database set was incomplete because the official CDN returned
HTTP 429 for `main.cvd`. No daemon/service, antivirus scan, EICAR sample,
application media route, or runtime readiness gate has been verified. No global
installation, PATH/config change, or user keyring was used. This preparation does
not add a user approval requirement for ordinary authorized local dependency work.

## Actual local checks on 2026-10-15

- Official PortableGit 2.56.0.2 x64 matched **60027568 bytes** and SHA-256
  `075e158ef8e1f0ab80b347e245405d3eca735c2dc88fd8e032e137d0ca61f61b`.
  Windows Authenticode returned **Valid**, signer Johannes Schindelin, issuer
  Microsoft ID Verified CS EOC CA 04, with a Microsoft timestamp certificate.
  The signer certificate was valid 2026-10-03 through 2026-10-06; the release was
  published 2026-10-05 and Windows accepted its timestamped signature. The
  [official governance page](https://gitforwindows.org/governance-model.html)
  identifies Schindelin as project lead. Root accepted this bootstrap provenance.
  [PortableGit release and checksum](https://github.com/git-for-windows/git/releases/tag/v2.56.0.windows.2).
- Existing Windows tar 3.8.9 listed the signed PortableGit SFX, but failed to
  extract its LZMA options. Earlier listing probes also exposed an intentionally
  closed preview pipe and localized date text requiring raw-header parsing.
  The final validator accepted **9624 entries**, no links, unsafe paths, case
  collisions, or special entries, and **406709418 uncompressed bytes**.
- The [official 7-Zip download page](https://www.7-zip.org/download.html) directly
  links the [7zr 26.04 asset](https://github.com/ip7z/7zip/releases/download/26.04/7zr.exe).
  It matched **602624 bytes** and SHA-256
  `256feca8e274e5da655e2a284fabafd9f554365eb164862089dacd4e8276d282`.
  Windows reported **NotSigned**; no Authenticode verification is claimed for
  7zr. Root accepted the explicit publisher HTTPS link and pinned official
  release hash/length for bounded extraction. 7zr extracted PortableGit into a
  new owned directory; **9611 regular files**, lengths, implied directories,
  and the aggregate byte count matched. SFX, Git, Bash, and post-install did not run.
- The extracted package records `gnupg 2.4.9-3`; absolute GPG reported **2.4.9**.
  An initial version-only Windows-path probe reported a malformed relative home;
  it performed no import. An explicit MSYS `/d/...` home fixed that path, but
  its long socket name made the first public import return nonzero. A new short
  owned home, `/d/Developer/messenger-platform/work/gpg-c9b84b`, then passed
  ordinary import, `--check-sigs`, and detached verification with exit 0.
  Every GPG invocation used `--no-options`, explicit `--homedir`, `--batch`,
  `--no-autostart`, disabled automatic key retrieval, and an isolated child
  environment. No agent was started or external certification fetched.
- GPG confirmed the full primary/subkey fingerprints below, a valid primary
  self-certification and subkey binding, and a primary validity period ending
  **2027-03-13T14:51:54Z**, with no expired/revoked result. The exact ClamAV ZIP
  and detached signature matched the pinned SHA-256 values below. Verification
  returned **VALIDSIG for the pinned primary**; signature time was
  **2026-08-07T14:42:21Z**. Its upstream OpenPGP data digest is legacy **SHA-1
  (algorithm 2)**, separately recorded from the pinned package SHA-256. GPG
  reported undefined web-of-trust; this is not independent initial-key
  authentication. One non-self certification by `CCE0DFD21EC1A9BF` was unchecked
  because that third-party key was absent; it was not fetched or used as proof.
- The ClamAV ZIP was validated before inert unpacking. The first 256 MiB entry
  limit rejected the official 305767286-byte `clamav_rust.lib`; bounded streaming
  policy became 512 MiB per entry and 2 GiB aggregate, retaining path/link/ratio
  checks. Final unpacking produced **198 regular files / 939657665 bytes**, with
  matching lengths and completed ZIP CRC checks. The actual CVD trust file is
  `certs/clamav.crt`, PEM SHA-256
  `60200e4b4b1b1b7257bb4550487aeb142034341f3300a8526e77a3134a940e9d`.
- Clamd/FreshClam first rejected `--version` because default configs were absent;
  their help probes and Sigtool version/help succeeded. Explicit owned proposed
  configs then made both version probes return **ClamAV 1.5.4**, exit 0. All
  owned probe/extractor handles completed. This proves package loading and
  config parsing, not database loading, scan success, or native resource limits.
- The first foreground FreshClam attempt started **2026-10-15T14:08:25Z** and
  stopped after **2.03 seconds** because the controller misread carriage-return
  progress output as an overlong incomplete line. This was a controller failure,
  not a verified updater/database result. The owned job ended with **0 active
  processes** and no cleanup errors. Native cooldown/state and temporary files
  were preserved; no signed database was verified.
- The reader now handles carriage-return progress records before applying the
  incomplete-line limit. Separate owned synthetic normal-exit, timeout,
  enrollment-failure, 4000-record progress, and error-flood checks passed, each
  with an empty final job and no cleanup errors. The flood retained fewer than
  4 MiB and omitted URL query text.
- The second single authorized foreground FreshClam attempt ran from
  **2026-10-15T14:13:07Z to 14:15:55Z**, returning native **exit 0 in 167.891
  seconds**. This was a **partial update**: daily and bytecode passed native
  database tests, but `main.cvd` failed with **HTTP 429**. FreshClam preserved a
  cooldown until **2026-10-15T20:15:53Z** (2026-10-16 03:15:53 +07:00). Its
  `freshclam.dat`, signed files, and prior temporary state remain untouched. No
  third attempt, alternate fetch, clamd start, or scan on this partial set ran.
- The updater's queried Windows Job limits were **4 GiB** per-process/aggregate
  committed memory, **300 seconds** per-process user CPU, and **8** active
  processes. The controller additionally monitored total CPU/RSS, a **1200-second**
  outer deadline, and a **1.5 GiB** free-RAM abort threshold. Initial free physical
  RAM was **8315539456 bytes**, the observed minimum **7631671296 bytes**, peak
  aggregate RSS **661082112 bytes**, and native peak job committed memory
  **689545216 bytes**. Total job CPU was **4.625 user / 0.6875 kernel seconds**.
  The final owned job had **0 active processes**, its direct child was reaped,
  and cleanup errors were empty. These are updater measurements, not scan capacity.
- Absolute Sigtool 1.5.4 independently passed `--info` and `--verify` for each
  resulting owned CVD using **`--fips-limits`** and the exact packaged certificate
  directory. Both detached signatures verified as `ClamAV_datafiles_release`;
  all four verification jobs ended with **0 active processes** and no cleanup
  errors. At **2026-10-15T14:17:27Z**, daily **28154**, built
  **2026-10-15T06:24:22Z**, was about 7.9 hours old and within the proposed 48-hour
  daily threshold. Bytecode **339** was built **2025-09-11T12:29:19Z**. No daily
  freshness threshold is inferred for bytecode. **Main is absent; the full
  database, loaded engine, INSTREAM and M1 readiness gates remain closed.**

| Verified local CVD | Bytes | SHA-256 |
|---|---:|---|
| `daily.cvd`, v28154 | 23442598 | `af003f6eb87905bc3044e90e489d5f79e4897f57c1930b8854672e649e72f3c3` |
| `bytecode.cvd`, v339 | 281702 | `6d4aa01f219e988060fc419f495d07f27e0cdf1a2cccc065971da922c76f7ffb` |

The small local provenance/process reports remain ignored under the owned
`work/scanner` preparation directory. The proposed scanner/updater configs use
explicit DB/certificate/temp/log paths, loopback `127.0.0.1:33110`, two scan
threads, queue four, finite stream/scan/time limits, official-only databases,
and `FIPSCryptoHashLimits yes`. FreshClam has only the official mirror/version
query, database testing, bounded attempts/timeouts, and no custom URL, proxy,
command hook, or daemon setup. Their database directory contains verified daily
and bytecode CVDs/signatures, updater state and prior temporary data; main is
missing. A complete signed database set, loaded-version checks, actual scan
resource checks, INSTREAM positive/negative/failure checks, and all M1 application
gates remain open. No further updater attempt may run before the native cooldown
expires and the root reviews a new bounded single attempt.

## Release and reproducible package metadata

The [official download page](https://www.clamav.net/downloads) listed **1.5.4 latest**
and **1.4.6 LTS** on 2026-10-15. The selected future local package is the official
Windows x64 portable ZIP. The [Windows installation instructions](https://docs.clamav.net/manual/Installing.html#windows)
permit extracting a portable ZIP into a chosen directory; a system installation
or Windows service is not a prerequisite of that distribution.

The official [Cisco-Talos release](https://github.com/Cisco-Talos/clamav/releases/tag/clamav-1.5.4)
has `published_at = 2026-08-07T15:40:34Z`. Exact sizes and SHA-256 values below are
the `size` and `digest` fields returned by the public
[release API](https://api.github.com/repos/Cisco-Talos/clamav/releases/tags/clamav-1.5.4),
observed on 2026-10-15 around 13:17-13:18 UTC. They are publisher-hosted asset
metadata. The later local ZIP and ZIP-signature downloads independently matched
these exact lengths and SHA-256 values; MSI and its signature remain metadata-only.

| Asset | Exact bytes | Published SHA-256 |
|---|---:|---|
| `clamav-1.5.4.win.x64.zip` | 225774978 | `0d9e0228b2674137ea1a2853566c98a0278ad52ab2582c3d6dbd75373848c395` |
| `clamav-1.5.4.win.x64.zip.sig` | 801 | `42189dd43040cd5fe4ba71a963f8d7a402b6cd2284099b653f42ca73f4055f50` |
| `clamav-1.5.4.win.x64.msi` | 224457050 | `a025fa23a4b9d64fce448d5a211afcf30dc26ba6528186e6223d1b945f9d95d6` |
| `clamav-1.5.4.win.x64.msi.sig` | 801 | `e1ec3db8156142bc6cd931f12454b5cfc4c0726ebf1c5a6e87e44d01e3860181` |

Stable official download entry points:

- [Portable ZIP](https://www.clamav.net/downloads/production/clamav-1.5.4.win.x64.zip)
- [ZIP detached signature](https://www.clamav.net/downloads/production/clamav-1.5.4.win.x64.zip.sig)
- [MSI](https://www.clamav.net/downloads/production/clamav-1.5.4.win.x64.msi)
- [MSI detached signature](https://www.clamav.net/downloads/production/clamav-1.5.4.win.x64.msi.sig)
- [GitHub ZIP asset](https://github.com/Cisco-Talos/clamav/releases/download/clamav-1.5.4/clamav-1.5.4.win.x64.zip)
- [GitHub ZIP detached signature](https://github.com/Cisco-Talos/clamav/releases/download/clamav-1.5.4/clamav-1.5.4.win.x64.zip.sig)

HTTP HEAD through the official `clamav.net` entry points independently returned
the same ZIP, ZIP signature, and MSI byte lengths. The publisher redirected these
requests to `clamav-site.s3.amazonaws.com`. Temporary signed redirect URLs are
intentionally not a reproducible source URL. HEAD supplied no SHA-256 header;
its ETag is not used as a SHA-256 or a publisher signature. MSI is recorded as an
alternative distribution only; portable ZIP is the proposed local choice.

## Publisher key, initial trust, and rotation

Stable official key entry point:
[Talos PGP public key](https://www.clamav.net/downloads/gpg_public_key), also linked
and displayed on the [official download page](https://www.clamav.net/downloads).
Reading its public ASCII-armored text in memory on 2026-10-15 yielded these
OpenPGP v4 packet fingerprints:

- Primary key: `5BADCA2665EF59DCF8A23D8B707F0DB480836771`.
- Subkey: `69853AB2972F0C9970A842FBF567B6B2D1F17126`.
- SHA-256 of that response's UTF-8 public text:
  `5bfca75f112f04b89cd992f5f925018e8dfc28e0e7f6e33f6a4c33ed9e29d911`.

The initial fingerprints were computed from public key packets; the subsequent
isolated GPG checks above confirmed them and checked self-signatures, key
validity, and the exact package signature.
Whitespace or armor formatting may change the text hash without changing a key
fingerprint. No public key material or local keyring is embedded in this document.

The [upstream verification instructions](https://docs.clamav.net/manual/Installing.html#verifying-clamavnet-downloads-with-gpg)
say that signature details change because **"we rotate the GPG key every couple
of years"**. This is a stated practice, not an exact published rotation calendar
or a guarantee that this fingerprint remains current. The example signer in that
manual is historical; it is not the expected fingerprint for this release.

The project must record the first trust decision for the publisher key. Fetching
an archive, its checksum, its signature, and a key from the same publisher/TLS
channel does not independently authenticate the initial key. An observed
fingerprint is a reproducible pin after that initial trust decision; it does not
turn same-channel metadata into an independent cryptographic proof. A key change
requires review of current official release/key information and explicit update
of recorded provenance, rather than silently accepting any new key by name or
short key ID.

**The local package-verification gate above passed against the explicitly pinned
publisher key; the scanner-readiness and M1 gates remain closed.** Root accepted
the official publisher HTTPS key source and full fingerprint as initial trust,
alongside the exact package SHA-256. No independent web-of-trust or modern
OpenPGP digest strength is implied by that result. Future re-downloads/rotations
must repeat provenance, fingerprint/validity, digest, and exact detached-signature
checks using an isolated owned homedir, without a global keyring or user profiles.

## Official database bootstrap and network policy

[FreshClam](https://docs.clamav.net/manual/Usage/SignatureManagement.html#freshclam)
downloads and updates the official signature databases. A new database directory
requires the requested initial CVD snapshots; later updates may use cdiff. A
future portable setup must supply explicit absolute config/database/certificate
paths rather than rely on system services or a working directory.

The pinned [1.5.4 Windows FreshClam sample](https://raw.githubusercontent.com/Cisco-Talos/clamav/clamav-1.5.4/win32/conf_examples/freshclam.conf.sample)
defines the public network names and trust-path controls:

| Purpose | Public upstream setting/name |
|---|---|
| Version query | DNS TXT `current.cvd.clamav.net` through the configured DNS resolver |
| Signature distribution | HTTPS `database.clamav.net`, backed by the publisher's CDN |
| Database destination | Explicit `DatabaseDirectory`, shared with clamd |
| CVD trust certificates | Explicit `CVDCertsDirectory`, shared with clamd/sigtool |

FreshClam 1.5 supports external CVD `.sign` files and CVD certificate directories;
the verified portable archive contains `certs/clamav.crt`, as inspected above.
The owned configs and Sigtool checks use its explicit absolute directory; a
relative default `certs` path is not relied upon. `TestDatabases` defaults to
enabled and loads databases into memory during updates; bootstrap before starting clamd and later reload need
measured resource headroom, not an assumed RSS figure.

The [FreshClam CDN policy](https://docs.clamav.net/faq/faq-freshclam.html#http-error-codes)
identifies FreshClam and cvdupdate as the supported database-download methods and
explicitly disallows scripted wget/curl database downloading. The future setup
must preserve updater cooldown/backoff for 403/429 or other failures, use bounded
attempts/timeouts, and avoid an alternate downloader or user-agent bypass. The
package HTTP HEAD research above did not fetch database endpoints.

Database readiness is separate from package provenance. A successful future
bootstrap must record verified database snapshots and engine/loaded daily
versions. [CVD inspection](https://docs.clamav.net/manual/Signatures.html#inspecting-signatures-inside-a-cvd-file)
documents `sigtool --info` and its verification result. A PING response alone does
not prove usable signatures. The proposed daily freshness threshold of 48 hours
belongs to [our M1 engineering policy](inbox-media-next-plan.md), not an upstream
guarantee; the main database may have a much older build date.

## Remaining runtime gates

The eventual running portable scanner must bind clamd only to loopback, keep its
config/database/temp/log ACLs separate, run outside API SQL locks, and scan exact
bounded bytes via INSTREAM. Actual clean PNG/TXT, positive detection, limits,
missing/stale database, unavailable daemon, error/truncated reply, timeout,
scan resource measurements, and exact scan-process cleanup remain unperformed
gates here. Updater and CVD-verifier measurements above do not establish them.
No parser-only or fake scanner result may establish runtime `ready`.

ClamAV's [official documentation](https://docs.clamav.net/) identifies GPLv2 and
recommends Windows RAM of 3 GiB+ and 5 GiB available disk space, with additional
resources for other applications. These are upstream recommendations, not measured
capacity of this application. No legal conclusion about application packaging or
distribution is implied. This preparation does not install Pillow or select its
runtime dependency lock; that remains part of the subsequent implementation.
