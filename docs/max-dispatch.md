# Synthetic MAX durable dispatch

This slice connects the bounded MAX Bot text adapter to PostgreSQL messages,
outbox, attempts, usage, events and outgoing platform webhooks. MAX remains a
prototype with unverified public capabilities. Normal API/jobs startup has no
MAX adapter. No real provider request, credential or recipient has been used.

`Worker(..., max_adapter=...)` only accepts the exact `MaxBotTextTransport` with
an exact `httpx.MockTransport`, and only in test/development. This dependency is
supplied by local tests; no environment switch enables provider HTTP. Connections
must retain the explicit synthetic `mock_max_get_me` provenance and `test_connected`
account state. The existing simulator polling and lost-claim recovery filter their
connector type so they cannot fail or quarantine pending MAX work.

## Durable boundaries

API admission snapshots immutable connection ID and generation in the outbox.
The dispatcher preserves that snapshot; it never substitutes a newer connection.
It constructs a `SendTextCommandV2` with an explicit destination kind/ID, validates
canonical signed int64 MAX IDs as strings, and decrypts only the selected
connection's context-bound encrypted token. Provider user destination IDs have no
inferred positive-only restriction; bot identity verification separately requires
a positive ID. A user ID is never stored in `messages.chat_id`.

Each preparation has a fresh claim ID and an independent retained attempt. Account,
connection, owner, outbox and message locks are acquired in that order. Preparation
and start both recheck connection generation/state/provenance, current API key or
membership authorization, message TTL, claim deadline and owner fencing token.
Authorization rows remain locked through the start commit. A wait for the rate row
causes those checks to run again with the database clock.

The `prepared` phase proves this implementation has not dispatched provider I/O.
A lost or expired prepared claim returns to pending with its reserve intact; the
old attempt is marked abandoned and the next claim receives a new UUID. At most
eight preparations are admitted per message. A proven pre-dispatch failure releases
the reserve without a provider call.

`started` is committed before calling the adapter. No SQL transaction, lock or
database session surrounds `await send_text`. A per-account synthetic owner lease
and a per-destination PostgreSQL timestamp enforce ownership and minimum 500ms
spacing between committed send starts. The observed result also advances that
timestamp, retaining a 500ms cooldown when a process paused between committing
start and making its actual POST. This conservative pacing permits at most two
POST starts per second for a destination.
The adapter itself sends one POST without automatic retry.

Results are checked against claim ID, connection, generation, owner token and
deadlines. A complete validated receipt commits usage exactly once and emits one
synthetic status event. A known provider rejection releases the reserve. Observed
provider chat IDs remain distinct from requested user/chat destinations.

After start, a lost response, cancellation or lost worker produces
`outcome_unknown`: the outbox is quarantined and the reserve remains held. Its
owner becomes uncertain and automatic takeover/new MAX sends are blocked. Lease
expiry cannot prove a paused process has stopped. A late or stale receipt is retained
as bounded attempt evidence; it cannot rewrite the quarantined/terminal state or
charge usage again. Reconciliation and safe owner recovery require a separate
explicit implementation before live operation.

## Verification and remaining gates

Focused tests in `tests/test_max_dispatch.py` use only injected MAX HTTP fixtures.
On 2026-10-11, 35 focused checks passed (13 pure and 22 on real PostgreSQL), together
with 16 existing worker/lock regressions: 51 passed in 24.27s. They cover durable success, HTTP without SQL locks,
prepared recovery, started uncertainty, stale result evidence, authorization/TTL/
generation/token checks, rate pacing, competing owners and tenant isolation.

```powershell
& .\.venv\Scripts\python.exe scripts/local.py test tests/test_max_dispatch.py tests/test_worker.py tests/test_message_lock_order.py -q
```

The candidate selection excludes uncertain, unavailable and other-owner accounts
so one blocked MAX account cannot starve a healthy MAX account in the same tenant.
Stale admission generations are still selected for a safe pre-dispatch rejection.
Scoped Ruff checks passed. The preceding MAX transport/identity/contracts/onboarding
mock regression run plus the 13 pure dispatch checks passed 260 cases.

Protected onboarding, API admission and authenticated raw provider ingress are
separate modules in this vertical. These local fixtures do not prove a working live
channel. Before any live request: implement explicit reconciliation/owner fencing,
provider subscription lifecycle and readiness, obtain the owner's test bot and
recipient authorization, and verify real provider behavior. Public capabilities
must remain disabled/unverified until that evidence exists.
