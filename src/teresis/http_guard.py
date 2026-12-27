"""HTTP limits and loopback protections shared by the API and Studio."""

import ipaddress
from urllib.parse import urlsplit

_MAX_BODY = 1 << 20


def _is_loopback(host: str) -> bool:
    host = (host or "").strip().strip("[]")
    if host.lower() == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def _hostname(value: str) -> str:
    try:
        return (urlsplit("//" + (value or "").strip()).hostname or "").strip("[]")
    except ValueError:
        return ""


def browser_allowed(headers) -> bool:
    """Loopback browser guard: DNS-rebinding Hosts and cross-site Origins are not local clients."""
    if not _is_loopback(_hostname(headers.get("Host", ""))):
        return False
    origin = headers.get("Origin")
    if not origin:
        return True
    try:
        return _is_loopback(urlsplit(origin).hostname or "")
    except ValueError:
        return False


def json_content_type(headers) -> bool:
    return (headers.get("Content-Type") or "").split(";", 1)[0].strip().lower() == "application/json"
