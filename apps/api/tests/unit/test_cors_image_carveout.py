"""AsgiCorsMiddleware — publish-image carve-out for CORS.

Image endpoints (``/v1/tasks/.../publish/images/<name>``) must always emit
``Access-Control-Allow-Origin`` + ``Vary: Origin`` even when the request has
no ``Origin`` header. Standard CORS omits these headers for same-protocol
requests (a plain ``<img src>`` doesn't declare Origin), but a few rare paths
— service workers, browser extensions re-issuing the request with
``credentials: 'include'``, or cached responses being reused for a
follow-up Origin-bearing request — can trigger an unexpected CORS check on
the image. The carve-out makes all of these pass by emitting ACAO=*
(no credentials) and Vary: Origin so caches still key on Origin.

Non-image endpoints keep the strict existing behavior (no CORS headers when
no Origin).

2026-08-01: regression test for the publish-preview CORS error after the
CORP carve-out in security_headers.py wasn't sufficient on its own.
"""
from __future__ import annotations

import pytest

from app.adapters.http.middleware.cors import AsgiCorsMiddleware

# Mirror apps/api/app/core/settings.py default allowlist
ALLOWED_ORIGIN = "http://localhost:3000"


def _make_scope(path: str, origin: str | None = None) -> dict:
    headers = []
    if origin is not None:
        headers.append((b"origin", origin.encode("latin-1")))
    return {
        "type": "http",
        "method": "GET",
        "path": path,
        "headers": headers,
    }


async def _drive(
    scope: dict, allow_origins: tuple[str, ...] = (ALLOWED_ORIGIN,)
) -> list:
    """Drive a request through the middleware with a stub inner app that
    returns one ``http.response.start`` + empty body. Capture the headers
    of the start frame so the test can assert on the final response."""
    captured: list = []

    async def app(scope, receive, send):
        await send(
            {
                "type": "http.response.start",
                "status": 200,
                "headers": [(b"content-type", b"image/png")],
            }
        )
        await send({"type": "http.response.body", "body": b"", "more_body": False})

    async def receive():
        return {"type": "http.request", "body": b""}

    async def send(message):
        if message["type"] == "http.response.start":
            captured.append(message)

    mw = AsgiCorsMiddleware(app, allow_origins=allow_origins)
    await mw(scope, receive, send)
    return captured[0]["headers"]


def _get(headers: list, name: bytes) -> bytes | None:
    n = name.lower()
    for k, v in headers:
        if k.lower() == n:
            return v
    return None


# ---------------- image-endpoint carve-out ----------------


@pytest.mark.parametrize(
    "path",
    [
        "/v1/tasks/abc/article-versions/def/publish/images/mermaid_01.png",
        "/v1/tasks/x/y/article-versions/z/publish/images/foo.png",
    ],
)
async def test_image_endpoint_without_origin_still_emits_acao_star(path: str) -> None:
    """No Origin header (plain ``<img>``) on an image endpoint → ACAO=*
    defensively, ACAC=false (``*`` + true is rejected by browsers),
    Vary: Origin for cache separation."""
    headers = await _drive(_make_scope(path, origin=None))
    assert _get(headers, b"access-control-allow-origin") == b"*"
    assert _get(headers, b"access-control-allow-credentials") == b"false"
    assert _get(headers, b"vary") == b"Origin"


async def test_image_endpoint_with_allowed_origin_emits_specific_acao() -> None:
    """Origin sent + in allowlist → ACAO echoes origin, ACAC=true (cookies
    allowed because origin is specific, not ``*``). Same as non-image."""
    headers = await _drive(
        _make_scope(
            "/v1/tasks/abc/article-versions/def/publish/images/mermaid_05.png",
            origin=ALLOWED_ORIGIN,
        )
    )
    assert _get(headers, b"access-control-allow-origin") == ALLOWED_ORIGIN.encode("latin-1")
    assert _get(headers, b"access-control-allow-credentials") == b"true"
    assert _get(headers, b"vary") == b"Origin"


async def test_image_endpoint_with_unallowed_origin_still_emits_acao_star() -> None:
    """Origin sent but NOT in allowlist → still ACAO=* on image endpoints
    (defensive; for non-images we'd pass through untouched and let the
    browser block)."""
    headers = await _drive(
        _make_scope(
            "/v1/tasks/abc/article-versions/def/publish/images/mermaid.png",
            origin="http://evil.example.com",
        )
    )
    assert _get(headers, b"access-control-allow-origin") == b"*"
    assert _get(headers, b"access-control-allow-credentials") == b"false"


# ---------------- non-image endpoints: behavior unchanged ----------------


@pytest.mark.parametrize(
    "path",
    [
        "/v1/tasks/abc",
        "/v1/publish/themes",
        "/v1/publish/jobs/abc",
        "/v1/article-versions/abc/paragraphs",
        "/health",
    ],
)
async def test_non_image_endpoint_without_origin_passes_through(path: str) -> None:
    """Non-image endpoint + no Origin → no ACAO/ACAC/Vary headers. This is
    the unchanged strict behaviour: same-origin requests don't need CORS."""
    headers = await _drive(_make_scope(path, origin=None))
    assert _get(headers, b"access-control-allow-origin") is None
    assert _get(headers, b"access-control-allow-credentials") is None


async def test_non_image_endpoint_with_allowed_origin_emits_acao() -> None:
    """Sanity: non-image endpoint + allowed Origin still gets the standard
    ACAO treatment (we haven't regressed the original path)."""
    headers = await _drive(_make_scope("/v1/publish/themes", origin=ALLOWED_ORIGIN))
    assert _get(headers, b"access-control-allow-origin") == ALLOWED_ORIGIN.encode("latin-1")
    assert _get(headers, b"access-control-allow-credentials") == b"true"
    assert _get(headers, b"vary") == b"Origin"