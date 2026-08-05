"""ScopeFilter — value object for hybrid retrieval scope narrowing (Phase C / C1).

Carries the set of filters the retriever applies when selecting chunks
(``material_ids``, ``exclude_material_ids``, ``directory_ids``, ``tags``,
``memory_types``, ``code_symbols``). Built once at the call site and
threaded through the retriever chain — frozen so it can't drift mid-graph.

Why frozen + tuple fields
-------------------------
- **Hashable**: safe in sets / dict keys (test fixtures dedupe scopes;
  future retriever cache keys can hash on a ScopeFilter).
- **Immutable**: a multi-actor LangGraph run sharing one ScopeFilter
  can't mutate it mid-flight (avoids R7-style mid-state surprises —
  per the Phase A/B self-audit checklist, ``跨状态`` defence).
- **Cheap to copy**: pass the same ScopeFilter to dense + BM25 + RRF
  without defensive ``.copy()``.

``None`` vs ``()`` — what actually happens (R2, revised 2026-08-05)
-------------------------------------------------------------------
**Product decision (2026-08-05): an empty scope is treated the same as
no scope — both mean "search the whole corpus".** Concretely:

- ``material_ids=None`` → whole-corpus search (no constraint).
- ``material_ids=()`` (or ``[]``) → **also whole-corpus search** — the
  repo's ``if material_ids:`` short-circuit treats an empty list the
  same as ``None``, so no ``WHERE material_id IN (...)`` is applied.

So the ``None`` vs ``()`` distinction is preserved **only at the
ScopeFilter object level** (``is_empty()`` still distinguishes them);
it does **not** propagate to retrieval results — both return the whole
corpus. Earlier docstrings claimed ``()`` "returns zero rows"
(strict-empty); that was **never true in production** (the repo
short-circuit predates those docstrings) and is corrected here to stop
misleading readers.
"""
from __future__ import annotations

import uuid
from dataclasses import dataclass


@dataclass(frozen=True)
class ScopeFilter:
    """Immutable scope filter for hybrid retrieval.

    All filter fields are ``tuple[...] | None``. ``None`` and ``()``
    (empty) are **both treated as "unset"** at the retriever layer —
    see module docstring (R2, revised 2026-08-05): an empty scope does
    NOT constrain to zero matches; it falls through to whole-corpus
    search just like ``None``. The object-level ``None`` vs ``()``
    distinction (``is_empty()``) is kept for diagnostics only.
    """

    material_ids: tuple[uuid.UUID, ...] | None = None
    exclude_material_ids: tuple[uuid.UUID, ...] | None = None
    directory_ids: tuple[uuid.UUID, ...] | None = None
    tags: tuple[str, ...] | None = None
    memory_types: tuple[str, ...] | None = None
    code_symbols: tuple[str, ...] | None = None

    # ----- factories -----

    @classmethod
    def from_selected_material_ids(
        cls,
        ids: list[uuid.UUID] | tuple[uuid.UUID, ...] | None,
    ) -> "ScopeFilter":
        """Build a ScopeFilter from the ``selected_material_ids`` list
        commonly carried on the task.

        - ``None`` / empty list/tuple → both map to "no constraint"
          (whole-corpus search at the retriever — see module docstring
          R2 revised). ``None`` and ``()`` are kept distinct at the
          object level but retrieve identically.
        - non-empty list/tuple → ``tuple(...)`` for frozen storage.
        """
        if ids is None:
            return cls(material_ids=None)
        return cls(material_ids=tuple(ids))

    # ----- conversions -----

    def to_material_id_list(self) -> list[uuid.UUID] | None:
        """Convert ``material_ids`` to the ``list[UUID] | None`` shape
        the repo signatures expect.

        - ``None`` → ``None``.
        - ``()`` → ``[]`` — **but note**: the repo's ``if material_ids:``
          short-circuit treats ``[]`` the same as ``None`` (no WHERE
          filter → whole-corpus). So ``()`` does NOT yield zero rows;
          it yields the whole corpus (product decision 2026-08-05).
        - non-empty → ``list(...)``.
        """
        if self.material_ids is None:
            return None
        return list(self.material_ids)

    # ----- predicates -----

    def has_excluded_in_scope(self) -> bool:
        """R2 helper: detect if ``exclude_material_ids`` overlaps with
        ``material_ids``.

        If True, the effective scope is empty (every allowed material
        is also excluded). Callers may want to log a warning or treat
        the result as empty without further work.
        """
        if not self.exclude_material_ids or not self.material_ids:
            return False
        return bool(set(self.material_ids) & set(self.exclude_material_ids))

    def is_empty(self) -> bool:
        """True iff the scope is the *explicit-empty* form ``()``.

        ⚠️ Object-level distinction only (2026-08-05): ``is_empty()``
        tells you the caller passed ``()`` rather than ``None``, but
        this does **not** change retrieval results — both retrieve the
        whole corpus (repo short-circuit; see module docstring R2).
        Kept for diagnostics; do NOT use it to decide "return empty".
        """
        return self.material_ids is not None and len(self.material_ids) == 0


__all__ = ["ScopeFilter"]
