# HTTPS delivery transport — isolated implementation

`apps/jobs/messenger_platform_jobs/webhook_transport.py` provides
`SafeWebhookTransport.post(url, content=raw_bytes, headers=signature_headers)`.
It is wired into Worker for verified public endpoints and ownership challenges,
behind `ALLOW_PUBLIC_WEBHOOKS=1` (default off). The explicit development-only
loopback path remains available. See [verification protocol](webhook-verification.md).
No external customer endpoint was contacted for implementation verification.

## Connection and trust boundary

- Accept ASCII HTTPS URLs, including public IPv4/IPv6 literals. Unicode must be
  converted to an ASCII IDNA/percent-encoded URL before submission. Credentials,
  fragments, whitespace/control characters, ambiguous authority syntax, scoped
  IPv6, single-label names and trailing-dot names are rejected.
- A new pool is created for each attempt. Its network backend resolves the host,
  validates **every** returned IPv4/IPv6 address, then calls the TCP backend with
  one numeric IP. Mixed public/private results fail before any connection. There
  is no second hostname resolution on the connect path and no connection reuse
  across attempts. DNS is queried again on the next delivery attempt.
- Loopback, private, link-local, multicast, reserved, unspecified, documentation,
  shared-address and known transition/protocol ranges are rejected. IPv6 is
  conservatively limited to native public unicast in `2000::/3`; NAT64, mapped,
  Teredo and 6to4 addresses are not supported. Some special globally reachable
  protocol allocations are deliberately excluded.
- The actual peer address and port must equal the pinned public address before
  TLS and after TLS. The URL host is preserved for HTTP Host and TLS certificate
  verification/SNI. IP URLs require the corresponding IP SAN in the certificate.
- System trust anchors, `CERT_REQUIRED`, hostname checking and TLS 1.2 minimum
  are mandatory. There is no insecure mode. `SSLKEYLOGFILE` is not enabled.
  Test-injected CAs/backends are trusted construction dependencies, never API
  parameters or tenant configuration. Production always uses the real socket
  peer information from `httpcore.AnyIOBackend`.

## Limits and integration contract

There are no environment proxies, redirects, HTTP/2 negotiation, automatic
connection retries or destination fallback within an attempt. Every 3xx response
raises `WebhookTransportError("webhook_redirect_denied")`; it never causes another
request. A fresh explicit delivery attempt may resolve a different address.

The default total deadline is 5 seconds, including DNS, TCP, TLS, request and
response headers; phase deadlines also apply. Total deadline has a 30-second
configuration ceiling. Outbound bytes are limited to 1 MiB and request headers
to 8 KiB/32 entries. Only Content-Type and platform X-MP-* headers are accepted;
Host, framing and proxy headers are supplied by the transport.

Incoming reads before the final status/header result are capped at 64 KiB in
chunks of at most 4 KiB. Response bodies are not consumed or retained; a final
header read may contain a bounded body prefix in the HTTP parser. The result
contains only status and at most 128 ASCII bytes of Retry-After. Verification calls
opt into one `X-MP-Verification-Proof` header, accepted only as `v1=` plus 64 lowercase
hex characters; duplicates/malformed values produce no proof. Errors expose
fixed machine codes, without remote exception messages, URL or response content.
The caller still decides retry/dead-letter policy and signs the exact raw bytes.

Endpoint ownership verification, HMAC rotation, replay authorization, persistence
and delivery scheduling are separate responsibilities. This module performs one
bounded attempt only. Ordinary DNS queries disclose the supplied hostname to the
configured system resolver; it makes no claim to hide DNS queries.

## Evidence and upstream interfaces

The implementation uses HTTPCore's documented exported network backend and stream
interfaces, rather than private HTTPX adapters. `httpcore[asyncio]==1.0.9` is pinned
directly; the installed source was inspected for numeric connect delegation and
preserved TLS host. References: [network backends](https://www.encode.io/httpcore/network-backends/),
[async streaming/pool API](https://www.encode.io/httpcore/async/),
[timeout extension](https://www.encode.io/httpcore/extensions/#timeout).

Python's [IP address classification](https://docs.python.org/3/library/ipaddress.html)
is supplemented by explicit special-range exclusions. TLS setup follows the
[verified client context API](https://docs.python.org/3/library/ssl.html#ssl.SSLContext).

`tests/test_webhook_transport.py` exercises synthetic DNS and bounded fake sockets:
nonpublic/transition addresses, ambiguous URL forms, mixed answers, DNS rebinding,
peer mismatch, public literals, original Host/SNI, proxy environment variables,
redirects, excessive headers, body avoidance and deadlines. A locally generated
CA and loopback TLS server verify success for the original DNS hostname and
failure for a mismatched hostname, an IP URL without IP SAN and an untrusted CA.
Only the test's injected backend maps the synthetic public IP to this local server.
No public-network delivery or production egress deployment has been tested.
