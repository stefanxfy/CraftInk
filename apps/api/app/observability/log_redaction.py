"""T154 / Phase 10: API key + secret redaction filter for stdlib logging.

Logs go through a lot of places (uvicorn, sqlalchemy, our own logger,
httpx). Each one can accidentally surface a secret in a traceback or
a request body dump. The :class:`RedactingFilter` walks every record's
formatted message and scrubs known sensitive fields.

We mask values rather than dropping the record — the surrounding
context (URL, status code, latency) is still useful for debugging,
the secret itself just becomes ``***``.

Recognised keys (case-insensitive substring match against the
``key=value`` pattern):

    - ``api_key``, ``api-key``, ``apiKey``
    - ``authorization`` (we keep the scheme: ``Bearer ***``)
    - ``access_token``, ``refresh_token``
    - ``password``, ``secret``
    - ``openai_api_key``, ``anthropic_api_key`` (settings env names)

Usage::

    from app.observability.log_redaction import install_redacting_filter

    install_redacting_filter()  # idempotent; safe to call multiple times
"""
from __future__ import annotations

import logging
import re
from typing import Iterable

# Pattern matches ``"key":"value"`` (JSON-ish) AND ``key=value`` AND
# ``key: value`` (header-style). Group 1 is the key, group 2 the value
# including any trailing quote. We keep the *shape* of the value so
# humans can still see "yes, this field WAS set".
# Deliberately conservative — too greedy a pattern risks eating
# harmless log lines.
_PATTERNS: tuple[re.Pattern[str], ...] = (
    # JSON style: "api_key":"abc"
    re.compile(
        r'(\b(?:api_?key|apiKey|api-key|apiToken|access_?token|refresh_?token|password|secret|openai_?api_?key|anthropic_?api_?key)\b)\s*["\']?\s*[:=]\s*["\']?([^"\',\s}]+)',
        re.IGNORECASE,
    ),
    # Authorization: Bearer abc
    re.compile(
        r'(\bauthorization\b)\s*[:=]\s*["\']?(?:Bearer|Basic|bearer|basic)\s+([A-Za-z0-9._~+/=-]+)',
        re.IGNORECASE,
    ),
)

_REDACTED = "***"


def _redact_message(text: str) -> str:
    out = text
    for pat in _PATTERNS:
        if pat.pattern.startswith("(\\bauthorization"):
            # Special-case: keep the auth scheme so "Bearer ***" survives.
            out = pat.sub(r"\1: Bearer " + _REDACTED, out)
        else:
            out = pat.sub(r"\1=" + _REDACTED, out)
    return out


class RedactingFilter(logging.Filter):
    """Apply :func:`_redact_message` to every record.

    We redact at the ``getMessage`` boundary, AFTER the record has
    collected all its args. That way format-strings like
    ``logger.info("connecting with key=%s", key)`` still get cleaned.
    """

    def filter(self, record: logging.LogRecord) -> bool:  # noqa: A003
        try:
            original = record.getMessage()
            redacted = _redact_message(original)
            if redacted != original:
                # Mutate in place so anything downstream that calls
                # ``record.getMessage()`` again (e.g. Sentry handler,
                # see T158) also sees the redacted form.
                record.msg = redacted
                record.args = ()
        except Exception:  # pragma: no cover — never break logging
            pass
        return True


def install_redacting_filter(
    logger_names: Iterable[str] = ("",),
) -> None:
    """Attach :class:`RedactingFilter` to the named loggers.

    ``""`` means "root logger". Idempotent — re-installation is a no-op
    so we can call this from app startup and tests alike.
    """
    flt = RedactingFilter()
    for name in logger_names:
        lg = logging.getLogger(name) if name else logging.getLogger()
        # Avoid stacking: if our filter is already there, skip.
        if any(isinstance(f, RedactingFilter) for f in lg.filters):
            continue
        lg.addFilter(flt)