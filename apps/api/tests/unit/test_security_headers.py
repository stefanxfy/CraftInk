"""SecurityHeadersMiddleware — CORP carve-out for publish preview images.

The middleware adds ``cross-origin-resource-policy: same-origin`` to every
response, which the browser enforces for embedded resources (img/script/link).
That broke publish-preview rendering: the frontend at :3000 loads
``/v1/tasks/{tid}/article-versions/{vid}/publish/images/<name>`` from the API
at :8000 in an ``<img>``, and CORP=same-origin rejected the load with
``net::ERR_BLOCKED_BY_RESPONSE.NotSameOrigin``. The fix is to relax CORP to
``cross-origin`` for ``/publish/images/`` paths only; JSON API endpoints keep
the strict default (they go through XHR which uses CORS, not CORP).

2026-08-01: regression test for the publish-preview broken-image bug.
"""
from __future__ import annotations

import pytest

from app.adapters.http.middleware.security_headers import (
    SecurityHeadersMiddleware,
    _is_publish_image_endpoint,
)


@pytest.mark.parametrize(
    "path",
    [
        "/v1/tasks/abc-123/article-versions/def-456/publish/images/mermaid_01.png",
        "/v1/tasks/t1/article-versions/v2/publish/images/foo/bar.png",
        "/v1/tasks/x/publish/images/a.png",  # shape check; loose substring is intentional
    ],
)
def test_is_publish_image_endpoint_matches(path: str) -> None:
    assert _is_publish_image_endpoint(path) is True


@pytest.mark.parametrize(
    "path",
    [
        "/v1/tasks/abc/runs",
        "/v1/article-versions/abc/publish",
        "/v1/publish/jobs/abc",
        "/v1/tasks",
        "/health",
        "",
    ],
)
def test_is_publish_image_endpoint_rejects_other_paths(path: str) -> None:
    assert _is_publish_image_endpoint(path) is False


async def _drive(scope_path: str, captured: dict) -> None:
    """Drive one request through the middleware, capture headers from the
    inner ``send`` so we can assert on the final http.response.start frame."""

    async def app(scope, receive, send):  # pragma: no cover — never invoked, send is intercepted
        await send({"type": "http.response.start", "status": 200, "headers": []})
        await send({"type": "http.response.body", "body": b""})

    async def receive():
        return {"type": "http.request", "body": b""}

    async def send(message):
        if message["type"] == "http.response.start":
            captured["headers"] = list(message["headers"])

    mw = SecurityHeadersMiddleware(app)
    await mw({"type": "http", "path": scope_path, "method": "GET"}, receive, send)


def _header(captured: dict, name: bytes) -> bytes | None:
    for k, v in captured["headers"]:
        if k.lower() == name:
            return v
    return None


@pytest.mark.parametrize(
    "path",
    [
        "/v1/tasks/abc/runs",
        "/v1/article-versions/abc/publish",
        "/v1/publish/jobs/abc",
        "/health",
    ],
)
async def test_corp_same_origin_for_non_image_endpoints(path: str) -> None:
    captured: dict = {}
    await _drive(path, captured)
    assert _header(captured, b"cross-origin-resource-policy") == b"same-origin"


async def test_corp_cross_origin_for_publish_image_endpoint() -> None:
    captured: dict = {}
    await _drive(
        "/v1/tasks/abc/article-versions/def/publish/images/mermaid_01.png", captured
    )
    assert _header(captured, b"cross-origin-resource-policy") == b"cross-origin"


async def test_baseline_headers_unchanged_on_image_endpoint() -> None:
    """The carve-out must ONLY flip CORP — every other security header keeps
    its value. A regression here would mean we accidentally disabled a
    different protection (X-Frame-Options / nosniff / etc.) for image paths."""
    captured: dict = {}
    await _drive(
        "/v1/tasks/abc/article-versions/def/publish/images/mermaid_01.png", captured
    )
    assert _header(captured, b"x-content-type-options") == b"nosniff"
    assert _header(captured, b"x-frame-options") == b"DENY"
    assert _header(captured, b"referrer-policy") == b"no-referrer"
    assert _header(captured, b"cross-origin-opener-policy") == b"same-origin"
    # CSP still present (same for all endpoints today)
    assert _header(captured, b"content-security-policy") is not None