"""Unit tests for UrlSafetyGuard (T070 / US3 / FR-008 / D-09).

Covers loopback / private / link-local / multicast / reserved / unspecified /
non-http(s) / non-IP host + the `allow_private_network=True` bypass.

Pure stdlib — does not perform network I/O.
"""
from __future__ import annotations

import pytest

from app.domain.shared.errors import SecurityError
from app.infrastructure.security.url_guard import UrlSafetyGuard


@pytest.fixture
def guard() -> UrlSafetyGuard:
    return UrlSafetyGuard()


@pytest.mark.parametrize(
    "url",
    [
        "http://127.0.0.1/",
        "http://127.0.0.1:8080/admin",
        "http://10.0.0.1/",
        "http://10.255.255.255/",
        "http://192.168.1.1/",
        "http://169.254.169.254/latest/meta-data/",  # AWS metadata
        "http://172.16.0.1/",
        "http://localhost/",
        "http://localhost:8080/api",
        "http://0.0.0.0/",
        "http://[::1]/",
        "http://224.0.0.1/",  # multicast
        "http://240.0.0.1/",  # reserved
    ],
)
def test_disallows_private_loopback_link_local_multicast_reserved(guard, url):
    with pytest.raises(SecurityError):
        guard.validate(url, allow_private_network=False)


@pytest.mark.parametrize(
    "url",
    [
        "ftp://example.com/",
        "javascript:alert(1)",
        "file:///etc/passwd",
        "data:text/plain,hello",
        "ws://example.com/",
    ],
)
def test_disallows_non_http_schemes(guard, url):
    with pytest.raises(SecurityError):
        guard.validate(url)


def test_disallows_empty_url(guard):
    with pytest.raises(SecurityError):
        guard.validate("")


def test_disallows_malformed_url(guard):
    with pytest.raises(SecurityError):
        # No scheme + host → invalid urlparse result
        guard.validate("not a url")


@pytest.mark.parametrize(
    "url",
    [
        "https://example.com/",
        "https://www.example.com/path?q=1",
        "http://8.8.8.8/",
    ],
)
def test_allows_public_http_https(guard, url):
    assert guard.validate(url) == url


def test_allow_private_network_bypasses_private_check(guard):
    # Private network access is opt-in: with the flag, the guard does not raise.
    assert guard.validate("http://10.0.0.1/", allow_private_network=True) == "http://10.0.0.1/"
    assert guard.validate("http://127.0.0.1/", allow_private_network=True) == "http://127.0.0.1/"


def test_accepts_whitespace_padded_url(guard):
    # Guard is tolerant of leading/trailing whitespace; the value it returns
    # is whatever was passed in (caller's responsibility to canonicalise).
    guard.validate("  https://example.com/  ")


def test_ip_v6_loopback_rejected(guard):
    with pytest.raises(SecurityError):
        guard.validate("http://[::1]/")


def test_ip_v6_unspecified_rejected(guard):
    with pytest.raises(SecurityError):
        guard.validate("http://[::]/")


def test_ip_v4_unspecified_rejected(guard):
    with pytest.raises(SecurityError):
        guard.validate("http://0.0.0.0/")


def test_ip_v6_unique_local_rejected(guard):
    # fc00::/7 — unique local addresses (private v6)
    with pytest.raises(SecurityError):
        guard.validate("http://[fc00::1]/")


def test_metadata_endpoint_rejected(guard):
    with pytest.raises(SecurityError):
        guard.validate("http://169.254.169.254/computeMetadata/v1/")


def test_localhost_by_name_rejected(guard):
    with pytest.raises(SecurityError):
        guard.validate("http://localhost/")


def test_ip6_localhost_by_name_rejected(guard):
    with pytest.raises(SecurityError):
        guard.validate("http://ip6-localhost/")


def test_ip6_loopback_by_name_rejected(guard):
    with pytest.raises(SecurityError):
        guard.validate("http://ip6-loopback/")