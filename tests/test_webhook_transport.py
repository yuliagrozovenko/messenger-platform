"""No external network: synthetic DNS/backends plus a local TLS server."""
import asyncio
import ipaddress
import ssl
from datetime import datetime, timedelta, timezone

import httpcore
import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.x509.oid import NameOID, ExtendedKeyUsageOID

from messenger_platform_jobs.webhook_transport import (
    SafeWebhookTransport, WebhookTransportError, public_ip, validate_https_url, verified_tls_context,
)

PUBLIC = "93.184.216.34"
OTHER_PUBLIC = "93.184.216.35"
HOST = "receiver.example"
URL = "https://receiver.example/hook?synthetic=1"
HEADERS = {"Content-Type": "application/json", "X-MP-Signature": "v1=synthetic"}


class RecordingStream(httpcore.AsyncNetworkStream):
    def __init__(self, response, host=PUBLIC, port=443, *, delay=0):
        self.response, self.host, self.port, self.delay = response, host, port, delay
        self.written, self.sni, self.closed, self.read_bytes = b"", None, False, 0

    async def read(self, max_bytes, timeout=None):
        if self.delay:
            await asyncio.sleep(self.delay)
        result, self.response = self.response[:max_bytes], self.response[max_bytes:]
        self.read_bytes += len(result)
        return result

    async def write(self, buffer, timeout=None):
        self.written += buffer

    async def start_tls(self, ssl_context, server_hostname=None, timeout=None):
        assert ssl_context.check_hostname and ssl_context.verify_mode == ssl.CERT_REQUIRED
        self.sni = server_hostname
        return self

    def get_extra_info(self, info):
        return (self.host, self.port) if info == "server_addr" else None

    async def aclose(self):
        self.closed = True


class RecordingBackend(httpcore.AsyncNetworkBackend):
    def __init__(self, *, response=b"HTTP/1.1 204 No Content\r\n\r\n", peer=None, delay=0):
        self.response, self.peer, self.delay = response, peer, delay
        self.connections, self.streams = [], []

    async def connect_tcp(self, host, port, **kwargs):
        ipaddress.ip_address(host)  # This boundary must receive a literal, never DNS.
        self.connections.append((host, port))
        stream = RecordingStream(self.response, self.peer or host, port, delay=self.delay)
        self.streams.append(stream)
        return stream


async def public_dns(host, port):
    assert host == HOST
    return [PUBLIC]


@pytest.mark.parametrize("address", [
    "0.0.0.0", "10.0.0.1", "100.64.0.1", "127.0.0.1", "169.254.169.254",
    "172.16.0.1", "192.168.0.1", "192.0.0.8", "192.0.2.1", "192.88.99.1",
    "198.18.0.1", "198.51.100.1", "203.0.113.1", "224.0.0.1", "240.0.0.1",
    "::", "::1", "fc00::1", "fe80::1", "fe80::1%1", "ff02::1", "2001:db8::1",
    "::ffff:93.184.216.34", "64:ff9b::7f00:1", "2002:7f00:1::", "2001::1",
])
def test_nonpublic_and_transition_addresses_denied(address):
    with pytest.raises(WebhookTransportError):
        public_ip(address)


@pytest.mark.parametrize("url", [
    "http://receiver.example/", "ftp://receiver.example/", "https://user:pass@receiver.example/",
    "https://@receiver.example/", "https://receiver.example/#fragment", "https://receiver.example/#",
    "https://receiver.example/\r\nHost:evil", "https://receiver.example\\@127.0.0.1/",
    "https://%31%32%37.0.0.1/", "https://127.0.0.1/", "https://[::1]/",
    "https://[fe80::1%25eth0]/", "https://receiver.example:0/", "https://receiver.example:65536/",
    "https://receiver.example:/", "https://localhost/", "https://2130706433/", "https://receiver.example./",
])
def test_ambiguous_or_unsafe_urls_denied(url):
    with pytest.raises(WebhookTransportError):
        validate_https_url(url)


async def test_pin_literal_connect_preserve_sni_host_and_ignore_proxies(monkeypatch):
    monkeypatch.setenv("HTTPS_PROXY", "http://127.0.0.1:1")
    monkeypatch.setenv("ALL_PROXY", "http://127.0.0.1:1")
    backend = RecordingBackend()
    result = await SafeWebhookTransport(resolver=public_dns, network_backend=backend).post(
        URL, content=b'{"synthetic":true}', headers=HEADERS)
    assert result.status_code == 204
    assert backend.connections == [(PUBLIC, 443)]
    stream = backend.streams[0]
    assert stream.sni == HOST and b"Host: receiver.example\r\n" in stream.written
    assert stream.written.startswith(b"POST /hook?synthetic=1 HTTP/1.1\r\n")
    assert stream.closed


@pytest.mark.parametrize("address", [PUBLIC, "2606:4700:4700::1111"])
async def test_public_literal_urls_keep_ip_identity(address):
    async def resolver(host, port):
        assert host == address
        return [address]

    authority = f"[{address}]" if ":" in address else address
    backend = RecordingBackend()
    result = await SafeWebhookTransport(resolver=resolver, network_backend=backend).post(
        f"https://{authority}/", content=b"{}", headers=HEADERS)
    assert result.status_code == 204 and backend.connections == [(address, 443)]
    assert backend.streams[0].sni == address
    assert f"Host: {authority}\r\n".encode() in backend.streams[0].written


@pytest.mark.parametrize("addresses", [[PUBLIC, "127.0.0.1"], ["::1", PUBLIC],
    ["2606:4700:4700::1111", "169.254.169.254"], [], [PUBLIC] * 65])
async def test_all_dns_answers_checked_before_any_connect(addresses):
    async def resolver(host, port):
        return addresses
    backend = RecordingBackend()
    with pytest.raises(WebhookTransportError):
        await SafeWebhookTransport(resolver=resolver, network_backend=backend).post(URL, content=b"{}", headers=HEADERS)
    assert not backend.connections


async def test_dns_rebinding_between_attempts_cannot_reuse_connection():
    answers = [[PUBLIC], ["127.0.0.1"]]

    async def resolver(host, port):
        return answers.pop(0)

    backend = RecordingBackend()
    transport = SafeWebhookTransport(resolver=resolver, network_backend=backend)
    assert (await transport.post(URL, content=b"{}", headers=HEADERS)).status_code == 204
    with pytest.raises(WebhookTransportError, match="address_denied"):
        await transport.post(URL, content=b"{}", headers=HEADERS)
    assert backend.connections == [(PUBLIC, 443)] and not answers


async def test_peer_must_match_pinned_public_address():
    backend = RecordingBackend(peer=OTHER_PUBLIC)
    with pytest.raises(WebhookTransportError, match="peer_mismatch"):
        await SafeWebhookTransport(resolver=public_dns, network_backend=backend).post(URL, content=b"{}", headers=HEADERS)
    assert backend.streams[0].closed and not backend.streams[0].written


@pytest.mark.parametrize("status", [301, 302, 303, 307, 308])
async def test_redirect_is_denied_without_second_connect(status):
    backend = RecordingBackend(response=f"HTTP/1.1 {status} Redirect\r\nLocation: http://169.254.169.254/\r\n\r\n".encode())
    with pytest.raises(WebhookTransportError, match="redirect_denied"):
        await SafeWebhookTransport(resolver=public_dns, network_backend=backend).post(URL, content=b"{}", headers=HEADERS)
    assert len(backend.connections) == 1 and backend.streams[0].closed


async def test_body_not_consumed_or_returned_and_retry_header_is_bounded():
    backend = RecordingBackend(response=b"HTTP/1.1 429 Retry\r\nRetry-After: 60\r\nContent-Length: 999999999\r\n\r\n" + b"x"*10000)
    result = await SafeWebhookTransport(resolver=public_dns, network_backend=backend).post(URL, content=b"{}", headers=HEADERS)
    assert result.status_code == 429 and result.retry_after == "60"
    assert backend.streams[0].read_bytes <= 4096 and backend.streams[0].closed
    assert not hasattr(result, "body")


@pytest.mark.parametrize("proof_headers,expected", [
    (b"X-MP-Verification-Proof: v1=" + b"a"*64 + b"\r\n", "v1=" + "a"*64),
    (b"X-MP-Verification-Proof: " + b"x"*1000 + b"\r\n", None),
    (b"X-MP-Verification-Proof: v1=" + b"a"*64 + b"\r\nX-MP-Verification-Proof: v1=" + b"b"*64 + b"\r\n", None),
    (b"X-MP-Verification-Proof: arbitrary remote response\r\n", None),
])
async def test_proof_header_is_opt_in_bounded_and_unambiguous(proof_headers, expected):
    backend = RecordingBackend(response=b"HTTP/1.1 200 OK\r\n" + proof_headers + b"Content-Length: 1000000\r\n\r\n" + b"x"*10000)
    transport = SafeWebhookTransport(resolver=public_dns, network_backend=backend)
    assert (await transport.post(URL, content=b"{}", headers=HEADERS)).verification_proof is None
    result = await transport.post(URL, content=b"{}", headers=HEADERS, verification=True)
    assert result.verification_proof == expected
    assert backend.streams[-1].read_bytes <= 4096 and backend.streams[-1].closed


async def test_response_headers_and_total_time_are_bounded():
    backend = RecordingBackend(response=b"HTTP/1.1 200 OK\r\nX-Large: " + b"a"*70000)
    with pytest.raises(WebhookTransportError, match="response_too_large"):
        await SafeWebhookTransport(resolver=public_dns, network_backend=backend).post(URL, content=b"{}", headers=HEADERS)
    assert backend.streams[0].read_bytes == 65536 and backend.streams[0].closed
    slow = RecordingBackend(delay=1)
    with pytest.raises(WebhookTransportError, match="webhook_timeout"):
        await SafeWebhookTransport(resolver=public_dns, network_backend=slow, timeout_seconds=0.05).post(
            URL, content=b"{}", headers=HEADERS)
    assert slow.streams[0].closed


async def test_dns_timeout_and_invalid_request_never_connect():
    async def slow_dns(host, port):
        await asyncio.sleep(1)
        return [PUBLIC]
    backend = RecordingBackend()
    with pytest.raises(WebhookTransportError, match="webhook_timeout"):
        await SafeWebhookTransport(resolver=slow_dns, network_backend=backend, timeout_seconds=0.05).post(
            URL, content=b"{}", headers=HEADERS)
    transport = SafeWebhookTransport(resolver=public_dns, network_backend=backend, max_request_bytes=2)
    for headers, content in (({"Host": "evil.example"}, b"{}"), (HEADERS, b"{}x"),
                             ({"X-MP-Signature": "x\r\nInjected: true"}, b"{}")):
        with pytest.raises(WebhookTransportError):
            await transport.post(URL, content=content, headers=headers)
    assert not backend.connections


def test_tls_validation_and_key_logging_cannot_be_disabled(monkeypatch):
    monkeypatch.setenv("SSLKEYLOGFILE", "unused-synthetic-test-keylog")
    context = verified_tls_context()
    assert context.check_hostname and context.verify_mode == ssl.CERT_REQUIRED
    assert context.keylog_filename is None
    context.check_hostname = False
    with pytest.raises(WebhookTransportError, match="tls_configuration_invalid"):
        SafeWebhookTransport(ssl_context=context)


def certificate_pair(directory):
    now = datetime.now(timezone.utc)
    ca_key, key = rsa.generate_private_key(public_exponent=65537, key_size=2048), rsa.generate_private_key(public_exponent=65537, key_size=2048)
    ca_name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "Synthetic local test CA")])
    ca = (x509.CertificateBuilder().subject_name(ca_name).issuer_name(ca_name).public_key(ca_key.public_key())
        .serial_number(x509.random_serial_number()).not_valid_before(now-timedelta(days=1)).not_valid_after(now+timedelta(days=1))
        .add_extension(x509.BasicConstraints(ca=True, path_length=0), critical=True)
        .add_extension(x509.SubjectKeyIdentifier.from_public_key(ca_key.public_key()), critical=False)
        .add_extension(x509.KeyUsage(True, False, False, False, False, True, True, False, False), critical=True)
        .sign(ca_key, hashes.SHA256()))
    leaf = (x509.CertificateBuilder().subject_name(x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, HOST)]))
        .issuer_name(ca_name).public_key(key.public_key()).serial_number(x509.random_serial_number())
        .not_valid_before(now-timedelta(days=1)).not_valid_after(now+timedelta(days=1))
        .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
        .add_extension(x509.SubjectAlternativeName([x509.DNSName(HOST)]), critical=False)
        .add_extension(x509.SubjectKeyIdentifier.from_public_key(key.public_key()), critical=False)
        .add_extension(x509.AuthorityKeyIdentifier.from_issuer_public_key(ca_key.public_key()), critical=False)
        .add_extension(x509.KeyUsage(True, False, True, False, False, False, False, False, False), critical=True)
        .add_extension(x509.ExtendedKeyUsage([ExtendedKeyUsageOID.SERVER_AUTH]), critical=False)
        .sign(ca_key, hashes.SHA256()))
    cert_path, key_path = directory / "leaf.pem", directory / "key.pem"
    cert_path.write_bytes(leaf.public_bytes(serialization.Encoding.PEM))
    key_path.write_bytes(key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()))
    server_context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    server_context.load_cert_chain(cert_path, key_path)
    client_context = verified_tls_context()
    client_context.load_verify_locations(cadata=ca.public_bytes(serialization.Encoding.PEM).decode())
    return server_context, client_context


class LocalTLSStream(httpcore.AsyncNetworkStream):
    """Only this test adapter maps a synthetic public peer to the local TLS fixture."""
    def __init__(self, stream, public_port):
        self.stream, self.public_port = stream, public_port

    async def read(self, max_bytes, timeout=None):
        return await self.stream.read(max_bytes, timeout)

    async def write(self, buffer, timeout=None):
        await self.stream.write(buffer, timeout)

    async def aclose(self):
        await self.stream.aclose()

    async def start_tls(self, ssl_context, server_hostname=None, timeout=None):
        self.stream = await self.stream.start_tls(ssl_context, server_hostname, timeout)
        return self

    def get_extra_info(self, info):
        return (PUBLIC, self.public_port) if info == "server_addr" else self.stream.get_extra_info(info)


async def test_local_tls_verifies_original_hostname_certificate_chain_and_sni(tmp_path):
    server_context, client_context = certificate_pair(tmp_path)
    observed_sni, requests = [], []
    server_context.set_servername_callback(lambda ssl_socket, name, context: observed_sni.append(name))

    async def receive(reader, writer):
        try:
            data = await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), 2)
            requests.append(data)
            writer.write(b"HTTP/1.1 204 No Content\r\nConnection: close\r\n\r\n")
            await writer.drain()
        finally:
            writer.close()
            await writer.wait_closed()

    server = await asyncio.start_server(receive, "127.0.0.1", 0, ssl=server_context)
    local_port = server.sockets[0].getsockname()[1]

    class LocalTLSBackend(httpcore.AsyncNetworkBackend):
        async def connect_tcp(self, host, port, **kwargs):
            assert host == PUBLIC and port == 443
            stream = await httpcore.AnyIOBackend().connect_tcp("127.0.0.1", local_port, **kwargs)
            return LocalTLSStream(stream, port)

    async def resolver(host, port):
        return [PUBLIC]

    try:
        transport = SafeWebhookTransport(resolver=resolver, network_backend=LocalTLSBackend(), ssl_context=client_context)
        assert (await transport.post(URL, content=b"{}", headers=HEADERS)).status_code == 204
        assert observed_sni[-1] == HOST and b"Host: receiver.example\r\n" in requests[0]
        with pytest.raises(WebhookTransportError, match="webhook_transport_error"):
            await transport.post("https://wrong.example/", content=b"{}", headers=HEADERS)
        # A DNS certificate cannot authorize an IP URL: TLS must require an IP SAN.
        with pytest.raises(WebhookTransportError, match="webhook_transport_error"):
            await transport.post(f"https://{PUBLIC}/", content=b"{}", headers=HEADERS)
        untrusted = SafeWebhookTransport(resolver=resolver, network_backend=LocalTLSBackend())
        with pytest.raises(WebhookTransportError, match="webhook_transport_error"):
            await untrusted.post(URL, content=b"{}", headers=HEADERS)
        assert len(requests) == 1  # No payload reached either failed TLS connection.
    finally:
        server.close()
        await server.wait_closed()
