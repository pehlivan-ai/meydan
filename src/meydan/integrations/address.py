"""Where a Meydan App is reached, and whether what is said there can be read on the way."""

import ipaddress
from urllib.parse import urlsplit

WHY = (
    "use https. A signature proves who wrote; it does not hide the words. http is for a name "
    "without a dot (`http://app:8000`, a neighbour on the same private network) or for this machine"
)


def safe(url: str) -> bool:
    """https anywhere. http only where it can't leave by mistake: this machine, or a name without
    a dot, which the public internet doesn't have. An IP address is not a name, however it is
    written (`2130706433` and `0x7f000001` are 127.0.0.1 too)."""
    try:
        parts = urlsplit(url)
        host = parts.hostname or ""
        parts.port  # noqa: B018  # raises on one that is no number
    except ValueError:
        return False
    if parts.username is not None or parts.query or parts.fragment or not host:
        return False
    if parts.scheme != "http":
        return parts.scheme == "https"
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return host[0].isalpha() and "." not in host


def check(url: str) -> str:
    if not safe(url):
        raise ValueError(f"{url}: {WHY}")
    return url


__all__ = ["check", "safe"]
