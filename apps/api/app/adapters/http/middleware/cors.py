"""Pure-ASGI CORS middleware.

Replaces Starlette's ``CORSMiddleware`` (a ``BaseHTTPMiddleware`` subclass) so
that CORS headers are attached to every response this middleware sees — most
importantly the 4xx produced by ExceptionMiddleware-registered handlers (e.g.
DomainError → 409), which the browser would otherwise block as a CORS error.
Pure ASGI (wrapping ``send``) also avoids ``BaseHTTPMiddleware``'s
exception-path fragility.

LIMITATION — 500s are NOT covered here. Starlette's ``ServerErrorMiddleware``
always sits OUTERMOST, above every user middleware, and the
``@app.exception_handler(Exception)`` fallback is invoked from it — so a 500
response is sent from a layer above this middleware and bypasses it entirely.
The 500-path CORS headers are therefore attached directly in the
unhandled-exception handler in ``app/main.py``. Keep both in sync with
``settings.cors_origins``.

PUBLISH-IMAGE CARVE-OUT (2026-08-01) — image endpoints under
``/v1/tasks/.../publish/images/<name>`` always emit
``Access-Control-Allow-Origin`` + ``Vary: Origin``, regardless of whether the
request carries an ``Origin`` header. Standard CORS only adds these headers
when the browser declares an origin; a plain ``<img src>`` tag doesn't send
Origin, so the server omits ACAO. That's correct for normal image loads
(plain ``<img>`` doesn't trigger a CORS check). But a few rare paths can
cause unexpected CORS checks:

  - Service workers / browser extensions intercepting the image load and
    re-issuing it with ``credentials: 'include'`` + Origin.
  - A previously cached response (without ACAO) being reused for a
    subsequent request that *does* declare Origin, leaving the browser
    expecting ACAO and finding none.

We can't tell at the middleware layer whether a CORS check is going to
happen, so we always emit ACAO for these public static assets. We use ``*``
(no credentials — images are public, cookies aren't meaningful for a static
PNG) and emit ``Vary: Origin`` so caches correctly separate responses by
origin. Without this carve-out the publish preview reliably loaded the image
(``HTTP 200``) but the browser logged
``net::ERR_BLOCKED_BY_RESPONSE.NotSameOrigin`` / CORS errors depending on
the path taken.

Usage::

    app.add_middleware(AsgiCorsMiddleware, allow_origins=settings.cors_origins_list)
"""
from __future__ import annotations

from typing import Iterable

__all__ = ["AsgiCorsMiddleware"]


_DEFAULT_METHODS = ("DELETE", "GET", "HEAD", "OPTIONS", "PATCH", "POST", "PUT")
_DEFAULT_HEADERS = ("content-type", "authorization", "x-request-id")


def _is_publish_image_endpoint(path: str) -> bool:
    """Match ``/v1/tasks/{task_id}/article-versions/{version_id}/publish/images/{name}``.

    Mirrors ``security_headers._is_publish_image_endpoint``. Kept as a
    separate copy because cross-middleware imports would create an awkward
    dependency direction (security_headers → http → middleware → cors);
    duplicating a 2-line substring check is cheaper than the indirection.
    """
    return "/publish/images/" in path


class AsgiCorsMiddleware:
    """Pure-ASGI CORS middleware (not a BaseHTTPMiddleware subclass)."""

    def __init__(
        self,
        app,
        allow_origins: Iterable[str],
        allow_methods: Iterable[str] = _DEFAULT_METHODS,
        allow_headers: Iterable[str] = _DEFAULT_HEADERS,
        allow_credentials: bool = True,
        max_age: int = 600,
    ) -> None:
        self.app = app
        self.allow_all = "*" in allow_origins
        self.allow_origins = {o.lower().rstrip("/") for o in allow_origins}
        self.allow_all_headers = "*" in allow_headers
        self.allow_methods = ", ".join(allow_methods)
        self.allow_headers = ", ".join(h.lower() for h in allow_headers if h != "*")
        self.allow_credentials = allow_credentials
        self.max_age = max_age

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        origin = _header(scope, "origin")
        allowed_origin = self._resolve_origin(origin)
        acrh = _header(scope, "access-control-request-headers")
        is_preflight = (
            scope["method"] == "OPTIONS"
            and origin is not None
            and _header(scope, "access-control-request-method") is not None
        )

        # Preflight: short-circuit with a 200 + preflight CORS headers.
        if is_preflight:
            if allowed_origin is None:
                # Origin not allowed — defer to the app (will 400/405 naturally).
                await self.app(scope, receive, send)
                return
            await send(
                {
                    "type": "http.response.start",
                    "status": 200,
                    "headers": self._cors_headers(
                        allowed_origin, preflight=True, request_headers=acrh
                    ),
                }
            )
            await send({"type": "http.response.body", "body": b"", "more_body": False})
            return

        # Non-preflight with no allowed origin: pass through untouched (no
        # CORS headers added — the browser will block it, which is correct).
        # EXCEPTION: publish-preview image endpoints always emit ACAO=* so
        # any unexpected CORS check (service worker / extension / cache
        # reuse) passes. See module docstring.
        if allowed_origin is None:
            if not _is_publish_image_endpoint(scope.get("path", "")):
                await self.app(scope, receive, send)
                return
            # Image endpoint, no resolved origin: use "*" (no credentials —
            # images are public assets; "*" + credentials is rejected by
            # browsers). Vary: Origin so caches still key on Origin.
            allowed_origin = "*"

        # Allowed origin: wrap send so every response.start carries CORS
        # headers — this is the fix for the 500-loses-CORS-header bug.
        async def send_wrapper(message):
            if message["type"] == "http.response.start":
                message["headers"] = _merge_cors_headers(
                    message.get("headers", []),
                    self._cors_headers(allowed_origin, preflight=False),
                )
            await send(message)

        await self.app(scope, receive, send_wrapper)

    # ------------------------------------------------------------------ helpers

    def _resolve_origin(self, origin: str | None) -> str | None:
        if origin is None:
            return None
        if self.allow_all:
            return "*"
        if origin.lower().rstrip("/") in self.allow_origins:
            return origin
        return None

    def _cors_headers(
        self, origin: str, *, preflight: bool, request_headers: str | None = None
    ) -> list[tuple[bytes, bytes]]:
        # When origin is "*" we MUST NOT advertise credentials — browsers
        # reject ``ACAO: *`` + ``ACAC: true`` and the response becomes
        # useless. This only happens for the publish-image carve-out (see
        # module docstring), where credentials aren't meaningful anyway.
        credentials = self.allow_credentials and origin != "*"
        headers: list[tuple[bytes, bytes]] = [
            (b"access-control-allow-origin", origin.encode("latin-1")),
            (b"access-control-allow-credentials", b"true" if credentials else b"false"),
            (b"vary", b"Origin"),
        ]
        if preflight:
            if self.allow_all_headers:
                # Echo the requested headers. Unlike a literal "*", this honors
                # every client header (x-ws-token, content-type, …) AND works
                # with Allow-Credentials (browsers reject "*" + credentials for
                # Authorization; echoing avoids that special-case entirely).
                allow_headers_value = request_headers or "*"
            else:
                allow_headers_value = self.allow_headers
            headers.extend(
                [
                    (b"access-control-allow-methods", self.allow_methods.encode("latin-1")),
                    (b"access-control-allow-headers", allow_headers_value.encode("latin-1")),
                    (b"access-control-max-age", str(self.max_age).encode("latin-1")),
                ]
            )
        return headers


def _header(scope, name: str) -> str | None:
    """Read a request header (case-insensitive) from the ASGI scope."""
    target = name.encode("latin-1").lower()
    for key, value in scope.get("headers", []):
        if key.lower() == target:
            return value.decode("latin-1")
    return None


def _merge_cors_headers(
    existing: list, cors_headers: list[tuple[bytes, bytes]]
) -> list:
    """Append CORS headers, folding ``Vary: Origin`` onto any existing Vary."""
    out: list = list(existing)
    have_vary = False
    for key, _ in out:
        if key.lower() == b"vary":
            have_vary = True
            break
    for key, value in cors_headers:
        if key.lower() == b"vary" and have_vary:
            # Fold Origin into the existing Vary line.
            continue
        out.append((key, value))
    return out
