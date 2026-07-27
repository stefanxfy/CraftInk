"""URL safety guard (T076 / D-09 / FR-022b / FR-008).

Blocks SSRF: loopback, link-local, private networks, multicast, 0.0.0.0/8,
reserved and unspecified ranges. Calls may be opted-in to private networks
via the explicit `allow_private_network=True` flag.
"""
from __future__ import annotations

import ipaddress
from urllib.parse import urlparse

from app.core.settings import get_settings
from app.domain.shared.errors import SecurityError


class UrlSafetyGuard:
    FORBIDDEN_HOSTS = {
        "localhost",
        "ip6-localhost",
        "ip6-loopback",
    }

    def __init__(self) -> None:
        settings = get_settings()
        self._max_len = settings.web_fetch_max_bytes
        self._fetch_timeout = settings.web_fetch_timeout_seconds

    def validate(self, url: str, *, allow_private_network: bool = False) -> str:
        if not isinstance(url, str) or not url:
            raise SecurityError("URL_NOT_ALLOWED: empty url")
        try:
            parsed = urlparse(url.strip())
        except ValueError as exc:
            raise SecurityError(f"URL_NOT_ALLOWED: malformed url") from exc
        if parsed.scheme not in {"http", "https"}:
            raise SecurityError(f"URL_NOT_ALLOWED: scheme must be http/https; got {parsed.scheme!r}")
        if not parsed.netloc:
            raise SecurityError("URL_NOT_ALLOWED: missing host")
        host = (parsed.hostname or "").lower()
        if host in self.FORBIDDEN_HOSTS:
            raise SecurityError(f"URL_NOT_ALLOWED: host {host}")
        if allow_private_network:
            return url
        try:
            ip = ipaddress.ip_address(host)
        except ValueError:
            return url  # non-IP host allowed; DNS lookup happens in fetch
        if (
            ip.is_loopback
            or ip.is_link_local
            or ip.is_private
            or ip.is_multicast
            or ip.is_reserved
            or ip.is_unspecified
        ):
            raise SecurityError(f"URL_NOT_ALLOWED: ip {ip} is loopback/link-local/private")
        return url
