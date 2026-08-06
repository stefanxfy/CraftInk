"""Unit tests for ``ScopeFilter`` (Phase C / C1).

Covers the R2 strict-scope semantics (``None`` vs ``()`` vs non-empty),
frozen + hashable invariants, exclude/include intersection, and the
factory + list-conversion helpers that retriever code will rely on.

The dataclass is small but its semantics are load-bearing: a single
silent whole-corpus fallback (R2) would surface unrelated corpus
chunks to a task that explicitly meant "no materials". These tests
are the regression net for that contract.
"""
from __future__ import annotations

import dataclasses
import uuid

import pytest

from app.adapters.retrieval.scope_filter import ScopeFilter


# -------- factories --------


def test_from_selected_material_ids_none_is_strict_empty():
    """``None`` list → ScopeFilter(material_ids=None) — strict scope,
    NOT a tuple of zero (R2: do NOT fall back to whole-corpus)."""
    s = ScopeFilter.from_selected_material_ids(None)
    assert s.material_ids is None
    assert s.to_material_id_list() is None


def test_from_selected_material_ids_empty_list_is_explicit_empty():
    """Empty list → ScopeFilter(material_ids=()) — distinct from None.
    Caller explicitly picked zero materials; intent is different from
    "scope unspecified"."""
    s = ScopeFilter.from_selected_material_ids([])
    assert s.material_ids == ()
    assert s.to_material_id_list() == []


def test_from_selected_material_ids_non_empty_is_tuple():
    """Non-empty list → frozen tuple of UUIDs (not a list, not a set)."""
    ids = [uuid.uuid4(), uuid.uuid4()]
    s = ScopeFilter.from_selected_material_ids(ids)
    assert s.material_ids == tuple(ids)
    assert isinstance(s.material_ids, tuple)
    assert s.to_material_id_list() == ids


def test_from_selected_material_ids_accepts_tuple():
    """Tuple input is passed through unchanged (avoid a needless
    list → tuple → list round-trip when callers already have a tuple)."""
    ids = (uuid.uuid4(), uuid.uuid4())
    s = ScopeFilter.from_selected_material_ids(ids)
    assert s.material_ids is ids  # same tuple object preserved


# -------- None vs () distinction (R2) --------


def test_none_vs_empty_tuple_are_distinct():
    """ScopeFilter(material_ids=None) ≠ ScopeFilter(material_ids=()).
    The distinction is load-bearing: None means strict-empty scope,
    () means caller-explicit-empty scope. They are different intents
    and must compare unequal so a retriever can dispatch on the
    difference."""
    strict = ScopeFilter(material_ids=None)
    explicit = ScopeFilter(material_ids=())
    assert strict != explicit
    assert strict.material_ids != explicit.material_ids
    # to_material_id_list must preserve the distinction.
    assert strict.to_material_id_list() is None
    assert explicit.to_material_id_list() == []


def test_is_empty_distinguishes_none_from_empty_tuple():
    """is_empty() returns True only for the explicit-empty case, not the
    strict-empty (None) case. Use is_empty() to detect "scope resolved
    to zero", not to detect "scope unspecified"."""
    assert ScopeFilter(material_ids=None).is_empty() is False
    assert ScopeFilter(material_ids=()).is_empty() is True
    assert ScopeFilter(material_ids=(uuid.uuid4(),)).is_empty() is False


# -------- frozen + hashable invariants --------


def test_frozen_cannot_mutate():
    """frozen=True — setattr raises FrozenInstanceError. A multi-actor
    LangGraph run sharing one ScopeFilter must not be able to mutate
    it mid-flight (R7 defence per the Phase A/B self-audit 5-问
    checklist: ``跨状态``)."""
    s = ScopeFilter(material_ids=(uuid.uuid4(),))
    with pytest.raises(dataclasses.FrozenInstanceError):
        s.material_ids = ()  # type: ignore[misc]


def test_frozen_cannot_add_field():
    """Frozen dataclass also rejects adding new attributes (``__slots__``-
    like behaviour is opt-in; the default is to forbid attribute set
    but allow __delattr__ / etc). Set new attribute → also raises."""
    s = ScopeFilter(material_ids=(uuid.uuid4(),))
    with pytest.raises(dataclasses.FrozenInstanceError):
        s.new_field = "x"  # type: ignore[attr-defined]


def test_hashable_for_set_and_dict_key():
    """Frozen dataclass is hashable by default — two equal ScopeFilters
    hash equal, and ScopeFilters can live in sets / dict keys for
    dedupe / future memoisation in the retriever chain."""
    a = ScopeFilter(material_ids=(uuid.uuid4(),), tags=("python",))
    b = ScopeFilter(material_ids=(uuid.uuid4(),), tags=("python",))
    # different UUIDs → not equal, but both hashable and set-safe
    assert {a, b} == {a, b}
    assert len({a, b}) == 2
    # same construction → equal and same hash
    c = ScopeFilter(material_ids=a.material_ids, tags=a.tags)
    assert a == c
    assert hash(a) == hash(c)


def test_equality_on_all_fields():
    """Two ScopeFilters with the same field values compare equal — the
    frozen dataclass __eq__ covers all fields. Important for the
    retriever's de-dupe / cache-key use cases."""
    mid = uuid.uuid4()
    a = ScopeFilter(material_ids=(mid,), tags=("py",), code_symbols=("Foo",))
    b = ScopeFilter(material_ids=(mid,), tags=("py",), code_symbols=("Foo",))
    assert a == b
    # differ in one field
    assert a != ScopeFilter(material_ids=(mid,), tags=("py",), code_symbols=("Bar",))
    assert a != ScopeFilter(material_ids=(mid,), tags=("py",), exclude_material_ids=(mid,))


# -------- exclude ∩ include (R2 helper) --------


def test_has_excluded_in_scope_true_when_overlap():
    """If a material is both in scope and excluded, the effective scope
    is empty. The retriever should treat this as empty + log a warning."""
    m1, m2 = uuid.uuid4(), uuid.uuid4()
    s = ScopeFilter(material_ids=(m1, m2), exclude_material_ids=(m1,))
    assert s.has_excluded_in_scope() is True


def test_has_excluded_in_scope_false_when_disjoint():
    """Exclude set is outside scope → no overlap, retriever proceeds."""
    m1, m2, m3 = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    s = ScopeFilter(material_ids=(m1, m2), exclude_material_ids=(m3,))
    assert s.has_excluded_in_scope() is False


def test_has_excluded_in_scope_false_when_either_empty():
    """Either set is None/empty → no overlap possible, helper returns
    False (not error)."""
    assert ScopeFilter(material_ids=(uuid.uuid4(),)).has_excluded_in_scope() is False
    assert (
        ScopeFilter(
            material_ids=(uuid.uuid4(),), exclude_material_ids=()
        ).has_excluded_in_scope()
        is False
    )
    assert (
        ScopeFilter(
            material_ids=None, exclude_material_ids=(uuid.uuid4(),)
        ).has_excluded_in_scope()
        is False
    )


# -------- default scope --------


def test_default_construction_is_strict_empty():
    """A ScopeFilter with no fields set has material_ids=None — strict
    empty scope (R2). A retriever receiving this default must return
    empty, not whole-corpus."""
    s = ScopeFilter()
    assert s.material_ids is None
    assert s.to_material_id_list() is None
    assert s.is_empty() is False  # None ≠ explicit-empty


# -------- field types --------


def test_tags_memory_types_code_symbols_are_tuples():
    """String-valued filter fields default to None and accept tuples
    (not lists / sets) so the scope is hashable + ordered."""
    s = ScopeFilter(
        tags=("python", "ml"),
        memory_types=("episodic",),
        code_symbols=("Foo",),
    )
    assert isinstance(s.tags, tuple)
    assert isinstance(s.memory_types, tuple)
    assert isinstance(s.code_symbols, tuple)
    assert s.tags == ("python", "ml")


# -------- to_material_id_list round-trip --------


def test_to_material_id_list_preserves_none_through_roundtrip():
    """to_material_id_list is the bridge to the repo. None must stay
    None through a round-trip so the repo's ``WHERE material_id = ANY(...)``
    is never constructed from a None ScopeFilter (which would be a
    whole-corpus query, violating R2)."""
    s = ScopeFilter(material_ids=None)
    assert s.to_material_id_list() is None
    # Round-trip via from_selected_material_ids would lose the None
    # intent (it would become ()) — that's the factory's job, not the
    # round-trip's. We assert the conversion is one-way-safe for None.


def test_to_material_id_list_returns_independent_list():
    """to_material_id_list returns a fresh list (not a view of the
    internal tuple) so a caller mutating the result cannot corrupt
    the frozen ScopeFilter's tuple."""
    s = ScopeFilter(material_ids=(uuid.uuid4(), uuid.uuid4()))
    out = s.to_material_id_list()
    out.clear()
    # ScopeFilter's tuple is untouched.
    assert len(s.material_ids) == 2
