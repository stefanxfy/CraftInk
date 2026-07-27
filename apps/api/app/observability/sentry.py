"""T158 / Phase 10: Sentry SDK init for the backend.

Spec says "init only — don't enable reporting". So we:

  1. Wire ``init_sentry()`` so the call site is one-liner
  2. Read ``SENTRY_DSN`` from settings; if unset, ``init_sentry`` is
     a no-op (returns ``False``)
  3. Add a graceful fallback if ``sentry-sdk`` isn't installed —
     useful for dev environments where adding a dep is overkill

PII redaction is delegated to the project's
:mod:`app.observability.log_redaction` filter, which scrubs API
keys before they reach Sentry's transport (avoids needing the
``send_default_pii=False`` knob to do the right thing).

Usage in ``app/main.py``::

    from app.observability.sentry import init_sentry
    init_sentry()  # MUST run before FastAPI app creation
"""
from __future__ import annotations

import logging
from typing import Any

from app.core.settings import get_settings

logger = logging.getLogger(__name__)

_initialized = False


def init_sentry() -> bool:
    """Initialise the Sentry SDK if a DSN is configured.

    Returns ``True`` when initialisation ran successfully, ``False``
    when the SDK was skipped (no DSN or package missing). The flag is
    useful for /healthz to surface observability status without
    making the SDK a hard dependency.
    """
    global _initialized
    if _initialized:
        return True

    settings = get_settings()
    dsn = getattr(settings, "sentry_dsn", "") or ""
    if not dsn:
        logger.info("Sentry init skipped: SENTRY_DSN not set")
        return False

    try:
        import sentry_sdk  # type: ignore[import-not-found]
        from sentry_sdk.integrations.fastapi import (  # type: ignore[import-not-found]
            FastApiIntegration,
        )
        from sentry_sdk.integrations.logging import (  # type: ignore[import-not-found]
            LoggingIntegration,
        )
        from sentry_sdk.integrations.sqlalchemy import (  # type: ignore[import-not-found]
            SqlalchemyIntegration,
        )
    except ImportError:
        logger.warning(
            "Sentry DSN set but sentry-sdk is not installed. "
            "Add `sentry-sdk[fastapi]` to pyproject.toml to enable.",
        )
        return False

    sentry_sdk.init(
        dsn=dsn,
        environment=settings.env,
        release=f"craftink-api@{getattr(settings, 'app_version', '0.1.0')}",
        # Don't auto-send PII — the request_id middleware already
        # attaches user_id / role tags where appropriate.
        send_default_pii=False,
        traces_sample_rate=float(getattr(settings, "sentry_traces_sample_rate", 0.0) or 0.0),
        profiles_sample_rate=float(getattr(settings, "sentry_profiles_sample_rate", 0.0) or 0.0),
        integrations=[
            FastApiIntegration(transaction_style="url"),
            SqlalchemyIntegration(),
            LoggingIntegration(level=logging.WARNING, event_level=logging.ERROR),
        ],
        before_send=_before_send,
    )
    _initialized = True
    logger.info("Sentry initialised env=%s", settings.env)
    return True


def _before_send(event: Any, hint: Any) -> Any:
    """Drop noisy / unsafe events at the SDK boundary.

    Currently strips ``Authorization`` headers and the ``Cookie``
    header from the request interface — defence in depth even though
    ``send_default_pii=False`` is set.
    """
    try:
        req = (event.get("request") or {})
        headers = dict(req.get("headers") or {})
        for k in list(headers.keys()):
            lk = k.lower()
            if lk in {"authorization", "cookie", "x-api-key", "x-csrf-token"}:
                headers[k] = "[Redacted]"
        if headers:
            req["headers"] = headers
            event["request"] = req
    except Exception:  # pragma: no cover
        pass
    return event


def capture_exception(exc: BaseException, **extra: Any) -> None:
    """Convenience wrapper — only fires when Sentry is active."""
    if not _initialized:
        return
    try:
        import sentry_sdk  # type: ignore[import-not-found]
        with sentry_sdk.push_scope() as scope:
            for k, v in extra.items():
                scope.set_extra(k, v)
            sentry_sdk.capture_exception(exc)
    except Exception:  # pragma: no cover
        # Never let Sentry break the calling code path.
        logger.exception("sentry.capture_exception failed")