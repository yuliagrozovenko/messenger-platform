"""Pinned HTTPS webhook transport; Worker activation requires an explicit feature flag.

Only httpcore's documented public backend interfaces are used. A fresh pool and
DNS resolution are required for each attempt. Injected network/CA dependencies
are trusted application/test configuration, never values accepted from an API.
"""
from __future__ import annotations

import asyncio
import ipaddress
import re
import socket
import ssl
from dataclasses import dataclass

import httpcore
from messenger_common.webhook_urls import WebhookTransportError, public_ip, validate_https_url


@dataclass(frozen=True)
class WebhookHTTPResult:
    status_code: int
    retry_after: str | None = None
    verification_proof: str | None = None


async def system_resolve(host: str, port: int) -> list[str]:
    try:
        return [str(ipaddress.ip_address(host))]
    except ValueError:
        pass
    results = await asyncio.get_running_loop().getaddrinfo(
        host, port, family=socket.AF_UNSPEC, type=socket.SOCK_STREAM, proto=socket.IPPROTO_TCP)
    return [row[4][0] for row in results if row[0] in (socket.AF_INET, socket.AF_INET6)]


def verified_tls_context() -> ssl.SSLContext:
    # Unlike create_default_context(), this does not enable SSLKEYLOGFILE.
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    context.load_default_certs(ssl.Purpose.SERVER_AUTH)
    context.minimum_version = ssl.TLSVersion.TLSv1_2
    return context


def require_verified_tls(context: ssl.SSLContext):
    if (not context.check_hostname or context.verify_mode != ssl.CERT_REQUIRED or context.keylog_filename
            or context.minimum_version < ssl.TLSVersion.TLSv1_2):
        raise WebhookTransportError("webhook_tls_configuration_invalid")


class _BoundedStream(httpcore.AsyncNetworkStream):
    def __init__(self, stream, *, host, ip, port, read_budget):
        self.stream, self.host, self.ip, self.port = stream, host, ip, port
        self.remaining = read_budget

    def check_peer(self):
        peer = self.stream.get_extra_info("server_addr")
        if (not peer or len(peer) < 2 or str(public_ip(peer[0])) != self.ip or peer[1] != self.port):
            raise WebhookTransportError("webhook_peer_mismatch")

    async def read(self, max_bytes, timeout=None):
        if self.remaining <= 0:
            raise WebhookTransportError("webhook_response_too_large")
        data = await self.stream.read(min(max_bytes, 4096, self.remaining), timeout=timeout)
        self.remaining -= len(data)
        if self.remaining < 0:  # Fail closed even for a misbehaving injected backend.
            raise WebhookTransportError("webhook_response_too_large")
        return data

    async def write(self, buffer, timeout=None):
        await self.stream.write(buffer, timeout=timeout)

    async def aclose(self):
        await self.stream.aclose()

    async def start_tls(self, ssl_context, server_hostname=None, timeout=None):
        try:
            require_verified_tls(ssl_context)
            if server_hostname != self.host:
                raise WebhookTransportError("webhook_tls_hostname_mismatch")
            self.check_peer()
            self.stream = await self.stream.start_tls(
                ssl_context, server_hostname=self.host, timeout=timeout)
            self.check_peer()
            return self
        except BaseException:
            await self.stream.aclose()
            raise

    def get_extra_info(self, info):
        return self.stream.get_extra_info(info)


class _PinnedBackend(httpcore.AsyncNetworkBackend):
    def __init__(self, *, host, port, resolver, backend, read_budget):
        self.host, self.port, self.resolver, self.backend = host, port, resolver, backend
        self.read_budget = read_budget

    async def connect_tcp(self, host, port, timeout=None, local_address=None, socket_options=None):
        if (host != self.host or port != self.port or local_address is not None or socket_options):
            raise WebhookTransportError("webhook_target_mismatch")
        async with asyncio.timeout(timeout):
            answers = await self.resolver(host, port)
            if not answers or len(answers) > 64:
                raise WebhookTransportError("webhook_dns_invalid")
            # Validate every answer before connecting to any, including mixed v4/v6.
            addresses = list(dict.fromkeys(str(public_ip(answer)) for answer in answers))
            pinned = addresses[0]
            stream = await self.backend.connect_tcp(pinned, port, timeout=timeout)
            bounded = _BoundedStream(stream, host=host, ip=pinned, port=port, read_budget=self.read_budget)
            try:
                bounded.check_peer()
            except BaseException:
                await stream.aclose()
                raise
            return bounded

    async def connect_unix_socket(self, *args, **kwargs):
        raise WebhookTransportError("webhook_target_mismatch")

    async def sleep(self, seconds):
        await asyncio.sleep(seconds)


class SafeWebhookTransport:
    """One POST attempt, no redirect/retry, no response body retained or logged."""
    def __init__(self, *, resolver=None, network_backend=None, ssl_context=None,
                 timeout_seconds=5.0, max_request_bytes=1024*1024, max_response_bytes=64*1024):
        if not 0 < timeout_seconds <= 30 or not 1 <= max_request_bytes <= 1024*1024:
            raise ValueError("webhook_limits_invalid")
        if not 1024 <= max_response_bytes <= 64*1024:
            raise ValueError("webhook_limits_invalid")
        self.resolver = resolver or system_resolve
        self.backend = network_backend or httpcore.AnyIOBackend()
        self.ssl_context = ssl_context or verified_tls_context()
        require_verified_tls(self.ssl_context)
        self.timeout_seconds = timeout_seconds
        self.max_request_bytes, self.max_response_bytes = max_request_bytes, max_response_bytes

    async def post(self, url: str, *, content: bytes, headers: dict[str, str],
                   verification: bool = False) -> WebhookHTTPResult:
        host, port = validate_https_url(url)
        if not isinstance(content, bytes) or len(content) > self.max_request_bytes:
            raise WebhookTransportError("webhook_request_too_large")
        # Framing, host, proxy and authentication headers cannot be overridden.
        safe_headers = []
        total = 0
        for name, value in headers.items():
            if (not isinstance(name, str) or not isinstance(value, str) or not name.isascii()
                    or not value.isascii() or not re.fullmatch(r"[A-Za-z0-9-]+", name)
                    or (name.lower() != "content-type" and not name.lower().startswith("x-mp-"))
                    or any(ord(char) < 32 or ord(char) == 127 for char in value)):
                raise WebhookTransportError("webhook_headers_invalid")
            total += len(name) + len(value)
            if total > 8192 or len(safe_headers) >= 32:
                raise WebhookTransportError("webhook_headers_invalid")
            safe_headers.append((name.encode("ascii"), value.encode("ascii")))
        # httpcore 1.0.9's automatic Host omits brackets around IPv6 literals.
        authority = f"[{host}]" if ":" in host else host
        if port != 443:
            authority += f":{port}"
        safe_headers.extend(((b"Host", authority.encode("ascii")), (b"Connection", b"close")))
        require_verified_tls(self.ssl_context)
        backend = _PinnedBackend(host=host, port=port, resolver=self.resolver,
            backend=self.backend, read_budget=self.max_response_bytes)
        timeouts = {phase: self.timeout_seconds for phase in ("connect", "read", "write", "pool")}
        try:
            async with asyncio.timeout(self.timeout_seconds):
                async with httpcore.AsyncConnectionPool(ssl_context=self.ssl_context,
                        network_backend=backend, proxy=None, retries=0, http2=False,
                        max_connections=1, max_keepalive_connections=0) as pool:
                    async with pool.stream("POST", url, content=content, headers=safe_headers,
                                           extensions={"timeout": timeouts}) as response:
                        if 300 <= response.status < 400:
                            raise WebhookTransportError("webhook_redirect_denied")
                        retry = next((value for name, value in response.headers if name.lower() == b"retry-after"), None)
                        retry_after = retry.decode("ascii") if retry and len(retry) <= 128 and retry.isascii() else None
                        proof = None
                        if verification:
                            proofs = [value for name, value in response.headers if name.lower() == b"x-mp-verification-proof"]
                            if len(proofs) == 1 and re.fullmatch(rb"v1=[0-9a-f]{64}", proofs[0]):
                                proof = proofs[0].decode("ascii")
                        return WebhookHTTPResult(response.status, retry_after, proof)
        except WebhookTransportError:
            raise
        except (TimeoutError, httpcore.TimeoutException):
            raise WebhookTransportError("webhook_timeout") from None
        except (httpcore.NetworkError, httpcore.ProtocolError, OSError, ssl.SSLError):
            raise WebhookTransportError("webhook_transport_error") from None
