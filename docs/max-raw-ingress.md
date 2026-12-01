# MAX authenticated raw ingress — local synthetic implementation

Migration 0016 creates three tenant-scoped FORCE RLS tables: immutable webhook
route identities, encrypted raw receipts and provider event deduplication. The
runtime role receives scoped SELECT/INSERT/UPDATE; identity email roles receive
no grants. Composite references bind route, connection, account, message and
event to their workspace. No public endpoint can mint an ingress route.

POST /v1/provider-webhooks/max/{tenant_id}/{route_id} uses only the immutable path
and a separately verified X-Max-Bot-Api-Secret. The JSON tenant/account fields
have no routing authority. A domain-separated SHA256 verifier is compared in
constant time; the secret value's case/content is not normalized, duplicate headers fail,
and a client key, ci credential or query secret cannot authenticate this route.
This shared header secret is not a body HMAC. The route stores its immutable
secret version and generation. A replacement connection needs a new route;
old generations, revoked routes and inactive connections cannot persist events.

The route is available only through an explicitly injected MAX MockTransport
identity service in development/test. A ready synthetic connection and matching
verified bot identity are required. An environment flag or body synthetic field
cannot enable it. Normal application startup leaves it disabled; all new receipts,
messages and customer events in this implementation are explicitly synthetic.
The trusted issue_webhook_route SQL helper supports controlled fixtures or a
controller hook after mock identity verification. It performs no subscription
registration and does not assert that a real channel is connected.

The raw body is capped at 64 KiB, including requests without Content-Length. Route
admission is bounded to 6000 authenticated requests/minute; exhaustion returns 429
with a fixed Retry-After and no receipt. Preliminary authentication finishes its
SQL transaction before reading the body, and final authentication repeats after
the account mutex wait. A second route lock fences revocation through commit.
The route reader has a 5 s budget; the surrounding general ASGI body middleware
also bounds bytes but currently has no receive deadline. This is not a claim
that the full network operation is bounded to 5 s or meets the live provider SLA.

Exact bytes are encrypted with authenticated workspace/account/connection/route,
receipt, generation, secret version, raw hash and content-encoding classification
context. Migration 0017 keeps pre-migration ciphertext under explicit legacy
classification; its v1 context remains readable without guessing its old header.
New v2 ciphertext binds identity/unsupported classification. Raw bytes, tokens and
provider bodies do not appear in HTTP diagnostics or operational logs. The
strict existing MAX JSON parser rejects duplicate keys, nonfinite numbers,
out-of-int64 integers, invalid UTF-8, lone surrogates and excessive depth.
Authenticated malformed/unsupported payloads are retained in quarantine before
HTTP 200. Oversized bodies and authentication/storage failures receive no success
acknowledgement. This implementation commits receipt, text projection, event and
customer webhook intents together before returning 200; failures roll back all.
SQL/commit failures and SQLAlchemy connection-pool exhaustion return retryable 503.

Exact transport retries with the same content-encoding classification reuse one
raw receipt. An unsupported encoding cannot quarantine a later valid identical
body, and legacy receipts cannot block that new delivery. Equivalent JSON encodings
create separate retained raw receipts but one semantic event. Stable event dedup excludes
connection generation and includes workspace/account/provider bot/event identity.
A conflicting semantic hash is quarantined without changing the original message,
issuing another customer event or charging usage. Incoming messages use stable
user/chat destinations; a dialog's user ID never fills chat_id, and any observed
provider chat ID remains separate. Text creates message.received and eligible
customer webhook intents. Unsupported media/status events do not fabricate
messages or delivered/read states. Inbound projection creates no send outbox,
quota reservation or usage charge.

The MAX subscription contract was checked 11.10.2026: production delivery requires
HTTPS 443 with a trusted certificate and HTTP 200 within 30 s. MAX forwards the
configured secret header; failed delivery retries are limited, and prolonged
failure can remove the subscription. Registration, reconciliation and a live
authorized bot/recipient test remain launch gates. See the
[official subscription contract](https://dev.max.ru/docs-api/methods/POST/subscriptions).
No actual provider request, external message or live subscription was performed.

Focused tests use injected HTTP mocks and real PostgreSQL fixtures with exact
fixture cleanup. They cover commit-before-ACK, two tenants, opaque IDs above 2^53,
negative chats, raw/context integrity, concurrent/semantic/cross-generation
duplicates, conflicting quarantine, unauthorized headers, malformed/oversized
bodies, storage/commit rollback, route/generation revocation during lock waits,
body reading without a checked-out SQL connection and identity-role denial.
Verification results belong in the main verification/progress records after the
tests run. Raw retention/export, live TLS ingress, subscription health and media
processing are not implemented by this slice.
