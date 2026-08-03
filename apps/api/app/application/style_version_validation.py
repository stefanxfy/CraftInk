"""Resolve the WritingStyleVersion used as a diagnosis baseline.

Two call sites share this resolution logic but differ in how they react to
a missing / cross-style version:

  * ``RequestReworkHandler`` RAISES (404 missing, 422 cross-style) BEFORE
    the rework commits — the pre-flight validation mirrors the existing
    ``llm_provider_config_id`` check, so a broken diagnosis never
    half-commits a rework.
  * ``diagnose_style_run`` worker DEGRADES (never raises out of the task —
    its docstring invariant) by recording a ``PARSE_FAILED`` proposal.

``resolve_diagnose_base_style_version`` is the shared core: it loads the
task's PINNED version (to establish the style + as the default baseline),
picks the effective version (explicit override or the pin), validates it
belongs to the same style, and returns ``(version, reason)`` where exactly
one of the two is set. Callers translate ``reason`` into their preferred
failure mode. Splitting raise-vs-degrade at the call site keeps the
worker's 「never raises」invariant structural rather than relying on a
swallowed exception.

The task's style is NOT stored on ``ArticleTask`` (only ``style_version_id``
is), so it is derived from the pinned version's ``writing_style_id`` —
which is also why the pin must load first.
"""
from __future__ import annotations

import uuid

from app.domain.style.style import StyleVersion


async def resolve_diagnose_base_style_version(
    style_repo,
    *,
    pinned_version_id: uuid.UUID,
    requested_version_id: uuid.UUID | None,
) -> tuple[StyleVersion | None, str | None]:
    """Return ``(version, None)`` on success or ``(None, reason)`` on failure.

    ``reason`` is one of:
      * ``"pin_not_found"`` — the task's pinned version itself is gone
        (cannot establish the style or a default baseline).
      * ``"not_found"``     — the explicitly requested version is gone.
      * ``"cross_style"``   — the requested version belongs to a different
        style than the task's pinned style.

    Loads the pinned version once (always needed for style + default); loads
    the override version only when one is requested AND differs from the pin
    (no double-load on the common no-override path). The caller decides
    whether to raise (handler) or degrade (worker). Never returns the
    version ``description`` — callers that need it read ``version.description``
    directly off the returned entity.
    """
    pinned = await style_repo.get_version(pinned_version_id)
    if pinned is None:
        return None, "pin_not_found"
    task_style_id = pinned.writing_style_id

    if requested_version_id is not None and requested_version_id != pinned_version_id:
        version = await style_repo.get_version(requested_version_id)
        if version is None:
            return None, "not_found"
        if version.writing_style_id != task_style_id:
            return None, "cross_style"
        return version, None

    # No override (or override == pin): the pin IS the baseline.
    return pinned, None
