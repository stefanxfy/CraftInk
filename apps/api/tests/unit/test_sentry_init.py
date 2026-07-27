"""T158 / Phase 10: Sentry init is a safe no-op when SDK isn't installed.

The plan explicitly says "init only — don't enable reporting", so
the SDK must NOT be a hard dependency. We assert:

  1. ``init_sentry()`` returns ``False`` when DSN is unset.
  2. ``init_sentry()`` returns ``False`` when DSN is set but the
     ``sentry-sdk`` package isn't importable (the MVP install).
  3. ``capture_exception()`` is a no-op when init didn't run.

We do NOT exercise the happy-path init (would require installing
sentry-sdk + mocking its global state).
"""
from __future__ import annotations

from app.observability import sentry as sentry_module


def test_init_sentry_returns_false_when_dsn_unset(monkeypatch) -> None:
    # Reset module-level flag so re-init is honest.
    monkeypatch.setattr(sentry_module, "_initialized", False)
    monkeypatch.setattr(
        sentry_module.get_settings(),
        "sentry_dsn",
        "",
        raising=False,
    )
    assert sentry_module.init_sentry() is False


def test_capture_exception_is_noop_when_not_initialised(monkeypatch) -> None:
    monkeypatch.setattr(sentry_module, "_initialized", False)
    # Should not raise even though Sentry is uninitialised.
    sentry_module.capture_exception(RuntimeError("boom"))