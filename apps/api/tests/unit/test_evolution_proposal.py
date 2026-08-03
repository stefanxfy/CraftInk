"""Unit tests for StyleEvolutionProposal domain entity (self-evolving style).

Pure domain tests — no DB. Covers invariants (design §4.1) + the status
machine (design §7).
"""
from __future__ import annotations

import uuid

import pytest

from app.domain.shared.errors import ValidationError
from app.domain.style.evolution import (
    StyleEvolutionDecidedEvent,
    StyleEvolutionProposal,
)


def _style_id() -> uuid.UUID:
    return uuid.uuid4()


def _make(**overrides) -> StyleEvolutionProposal:
    """Build a PENDING NON_STYLE proposal; override fields per-test."""
    defaults = dict(
        style_id=_style_id(),
        triggered_by_task_id=uuid.uuid4(),
        triggered_by_review_id=uuid.uuid4(),
        triggered_by_version_id=uuid.uuid4(),
        root_cause="NON_STYLE",
        diagnosis_report="事实性问题，与风格无关",
        proposed_version_id=None,
    )
    defaults.update(overrides)
    return StyleEvolutionProposal(**defaults)


def _make_style(**overrides) -> StyleEvolutionProposal:
    return _make(
        root_cause="STYLE",
        diagnosis_report="缺少数值约束维度",
        proposed_version_id=uuid.uuid4(),
        **overrides,
    )


# ----- invariants (§4.1) -----


def test_non_style_must_not_carry_candidate():
    with pytest.raises(ValidationError):
        _make(root_cause="NON_STYLE", proposed_version_id=uuid.uuid4())


def test_style_must_carry_candidate():
    with pytest.raises(ValidationError):
        _make(root_cause="STYLE", proposed_version_id=None)


def test_invalid_root_cause_rejected():
    with pytest.raises(ValidationError):
        _make(root_cause="MAYBE")


def test_invalid_status_rejected():
    with pytest.raises(ValidationError):
        _make(status="WAT")


def test_parse_failed_allowed_without_candidate():
    p = _make(root_cause="PARSE_FAILED", diagnosis_report="解析失败请人工复核")
    assert p.root_cause == "PARSE_FAILED"
    assert p.proposed_version_id is None


def test_default_status_is_pending():
    p = _make()
    assert p.status == "PENDING"
    assert p.is_pending
    assert not p.is_terminal


# ----- status machine (§7) -----


def test_accept_flips_to_accepted_and_emits_event():
    p = _make_style()
    reviewer = uuid.uuid4()
    p.accept(decided_by=reviewer)
    assert p.status == "ACCEPTED"
    assert p.decided_by == reviewer
    assert p.decided_at is not None
    assert p.is_terminal
    events = p.pull_events()
    assert any(
        isinstance(e, StyleEvolutionDecidedEvent) and e.status == "ACCEPTED"
        for e in events
    )


def test_accept_rejects_non_style():
    # NON_STYLE carries no candidate → cannot be "accepted" as an evolution.
    with pytest.raises(ValidationError):
        _make().accept(decided_by=uuid.uuid4())


def test_accept_edited_works_for_style():
    p = _make_style()
    p.accept_edited(decided_by=uuid.uuid4(), decision_note="语气调整后采纳")
    assert p.status == "ACCEPTED_EDITED"


def test_accept_edited_rejects_non_style():
    with pytest.raises(ValidationError):
        _make().accept_edited(decided_by=uuid.uuid4())


def test_reject_requires_note():
    p = _make_style()
    with pytest.raises(ValidationError):
        p.reject(decided_by=uuid.uuid4(), decision_note="")
    with pytest.raises(ValidationError):
        p.reject(decided_by=uuid.uuid4(), decision_note="   ")


def test_reject_records_note_and_event():
    p = _make_style()
    reviewer = uuid.uuid4()
    p.reject(decided_by=reviewer, decision_note="不是风格问题，是素材缺失")
    assert p.status == "REJECTED"
    assert p.decision_note == "不是风格问题，是素材缺失"
    events = p.pull_events()
    assert any(
        isinstance(e, StyleEvolutionDecidedEvent) and e.status == "REJECTED"
        for e in events
    )


def test_terminal_cannot_be_decided_again():
    p = _make_style()
    p.accept(decided_by=uuid.uuid4())
    # Every decision path must refuse once terminal.
    with pytest.raises(ValidationError):
        p.accept(decided_by=uuid.uuid4())
    with pytest.raises(ValidationError):
        p.accept_edited(decided_by=uuid.uuid4())
    with pytest.raises(ValidationError):
        p.reject(decided_by=uuid.uuid4(), decision_note="x")
