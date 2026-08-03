"""T154 / Phase 10: security headers + CSP middleware.

Adds a baseline of headers that we expect from any production API:

    - ``Content-Security-Policy: default-src 'none'`` (API serves no
      user-content; this is the strictest reasonable value).
    - ``Strict-Transport-Security`` — only emitted when env is
      ``production``, so dev over http://localhost isn't broken.
    - ``X-Content-Type-Options: nosniff`` — already in next.config.mjs
      but we re-emit on the API side so a misconfigured proxy can't
      strip it.
    - ``X-Frame-Options: DENY`` — defends against clickjacking of
      error pages that might leak stack data.
    - ``Referrer-Policy: no-referrer`` — APIs shouldn't leak URLs.
    - ``Permissions-Policy: ...`` — kill features the API has no
      business enabling.

CSP for an API is intentionally tight: no inline, no eval, no
cross-origin anything. If we ever serve Swagger UI / docs from the
same origin we'll need to relax ``style-src`` and ``script-src`` —
see the dev-only carve-out guarded by ``settings.env != "production"``.
"""
from __future__ import annotations

from starlette.types import ASGIApp, Receive, Scope, Send

from app.core.settings import get_settings


# A conservative Permissions-Policy: every "interesting" feature off,
# with the explicit allowlist ``()`` so future browser-side additions
# stay off by default.
_PERMISSIONS_POLICY = (
    "accelerometer=(), ambient-light-sensor=(), autoplay=(), "
    "battery=(), camera=(), display-capture=(), document-domain=(), "
    "encrypted-media=(), execution-while-not-rendered=(), "
    "execution-while-out-of-viewport=(), fullscreen=(), "
    "geolocation=(), gyroscope=(), magnetometer=(), microphone=(), "
    "midi=(), navigation-override=(), payment=(), picture-in-picture=(), "
    "publickey-credentials-get=(), screen-wake-lock=(), "
    "sync-xhr=(), usb=(), web-share=(), xr-spatial-tracking=()"
)


def _is_publish_image_endpoint(path: str) -> bool:
    """Match ``/v1/tasks/{task_id}/article-versions/{version_id}/publish/images/{name}``.

    These are static PNGs (mermaid renders) served by ``serve_publish_image``
    in ``routes/publish.py``. They must be loadable cross-origin so a page on
    a different origin (dev: frontend :3000 → API :8000) can render them in
    an ``<img>``. Without the carve-out the browser blocks the load with
    ``net::ERR_BLOCKED_BY_RESPONSE.NotSameOrigin`` because CORP defaults to
    ``same-origin``. 2026-08-01 fix for publish-preview broken images.

    We match on the ``/publish/images/`` suffix rather than parsing the UUIDs
    so the matcher stays decoupled from route shape — the prefix ``/v1/tasks/``
    is already implied because this middleware is mounted under the API app
    and prefix. ``scope["path"]`` is URL-decoded by Starlette, so the literal
    segment is reliable.
    """
    return "/publish/images/" in path


def _build_csp(is_production: bool) -> str:
    """Return the Content-Security-Policy value.

    Production policy is locked-down; non-production permits inline
    styles so Swagger's UI still renders correctly.
    """
    if is_production:
        return (
            "default-src 'none'; "
            "frame-ancestors 'none'; "
            "base-uri 'none'; "
            "form-action 'none'"
        )
    # Dev / staging — same baseline but allow inline styles for docs UI.
    return (
        "default-src 'self'; "
        "style-src 'self' 'unsafe-inline'; "
        "img-src 'self' data:; "
        "frame-ancestors 'none'; "
        "base-uri 'self'; "
        "form-action 'self'"
    )


class SecurityHeadersMiddleware:
    """Pure-ASGI middleware. Adds security headers to every response.

    We don't rely on Starlette's BaseHTTPMiddleware because (a) it
    can double-send on streaming responses, and (b) it costs an extra
    task spawn per request. ASGI form is one-liner-cheap.
    """

    def __init__(self, app: ASGIApp) -> None:
        self.app = app
        self._settings = get_settings()
        self._csp = _build_csp(self._settings.env == "production")
        self._hsts_enabled = self._settings.env == "production"

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        is_image_endpoint = _is_publish_image_endpoint(scope.get("path", ""))

        async def send_wrapper(message):
            if message["type"] == "http.response.start":
                headers = list(message.get("headers") or [])
                headers.extend(self._static_headers(is_image_endpoint))
                message["headers"] = headers
            await send(message)

        await self.app(scope, receive, send_wrapper)

    def _static_headers(self, is_image_endpoint: bool = False) -> list[tuple[bytes, bytes]]:
        # CORP ``same-origin`` blocks cross-origin <img>/<script>/<link>
        # embedding. API JSON endpoints don't need CORP at all — they're loaded
        # via XHR/fetch which uses CORS, not CORP. Static assets served from
        # the API (publish preview PNGs only — see _is_publish_image_endpoint)
        # must be loadable from another origin, so we relax CORP to
        # ``cross-origin`` for those paths. Other endpoints keep the strict
        # ``same-origin`` default. 2026-08-01 fix for publish-preview images
        # blocked by net::ERR_BLOCKED_BY_RESPONSE.NotSameOrigin.
        corp_value = b"cross-origin" if is_image_endpoint else b"same-origin"

        headers: list[tuple[bytes, bytes]] = [
            (b"content-security-policy", self._csp.encode("ascii")),
            (b"x-content-type-options", b"nosniff"),
            (b"x-frame-options", b"DENY"),
            (b"referrer-policy", b"no-referrer"),
            (b"permissions-policy", _PERMISSIONS_POLICY.encode("ascii")),
            (b"cross-origin-opener-policy", b"same-origin"),
            (b"cross-origin-resource-policy", corp_value),
        ]
        if self._hsts_enabled:
            # 1 year + subdomains — adjust if we ever split the API
            # off the main app subdomain.
            headers.append(
                (
                    b"strict-transport-security",
                    b"max-age=31536000; includeSubDomains",
                )
            )
        return headers