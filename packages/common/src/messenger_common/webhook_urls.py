"""Shared strict HTTPS webhook URL/address validation; never performs network I/O."""
import ipaddress
import re
from urllib.parse import urlsplit


class WebhookTransportError(ValueError):
    """Safe machine code only: do not attach URLs, bodies, or remote exceptions."""


_DNS_LABEL = re.compile(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\Z", re.ASCII)
_EXTRA_V4_DENY = tuple(map(ipaddress.ip_network, (
    "192.0.0.0/24", "192.88.99.0/24", "100.64.0.0/10",
)))
_V6_UNICAST = ipaddress.ip_network("2000::/3")
_V6_PROTOCOL = ipaddress.ip_network("2001::/23")
_V6_6TO4 = ipaddress.ip_network("2002::/16")


def public_ip(value: str):
    if not isinstance(value, str) or "%" in value:
        raise WebhookTransportError("webhook_address_denied")
    try:
        address = ipaddress.ip_address(value)
    except ValueError:
        raise WebhookTransportError("webhook_address_denied") from None
    if (not address.is_global or address.is_multicast or address.is_reserved
            or address.is_loopback or address.is_link_local or address.is_unspecified):
        raise WebhookTransportError("webhook_address_denied")
    if address.version == 4 and any(address in network for network in _EXTRA_V4_DENY):
        raise WebhookTransportError("webhook_address_denied")
    # Reject mapped, NAT64, Teredo, 6to4 and special protocol space, even when a
    # Python release calls a transition address global. Only native public v6.
    if address.version == 6 and (address not in _V6_UNICAST or address in _V6_PROTOCOL
                                or address in _V6_6TO4):
        raise WebhookTransportError("webhook_address_denied")
    return address


def validate_https_url(url: str) -> tuple[str, int]:
    if (not isinstance(url, str) or not 1 <= len(url) <= 2048 or not url.isascii()
            or any(ord(char) <= 32 or ord(char) == 127 for char in url) or "\\" in url):
        raise WebhookTransportError("webhook_url_invalid")
    try:
        parsed = urlsplit(url)
        host, port = parsed.hostname, parsed.port or 443
    except ValueError:
        raise WebhookTransportError("webhook_url_invalid") from None
    if (parsed.scheme != "https" or not host or parsed.username is not None
            or parsed.password is not None or "#" in url or "%" in parsed.netloc
            or not 1 <= port <= 65535 or parsed.port == 0 or parsed.netloc.endswith(":")):
        raise WebhookTransportError("webhook_url_invalid")
    try:
        ipaddress.ip_address(host)
    except ValueError:
        if (len(host) > 253 or "." not in host
                or any(not _DNS_LABEL.fullmatch(label) for label in host.split("."))):
            raise WebhookTransportError("webhook_url_invalid") from None
    else:
        public_ip(host)
    return host, port

