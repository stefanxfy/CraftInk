"""Unit tests for review scoring (D-08 / T032).

Boundary semantics — closed-right intervals per the decide_review helper:
    [90, 100] → APPROVE
    [0,  89]  → REQUEST_REWORK  (a 0..59 score is still REQUEST_REWORK; the
                                 caller is responsible for retrying because the
                                 fan-out helper doesn't differentiate MUST_REWORK).
"""
from __future__ import annotations

import uuid

import pytest

from app.domain.shared.errors import ScoreOutOfRange
from app.domain.task.review import Review, decide_review, is_pass_threshold


def test_decide_review_pass_at_90_and_above():
    for s in (90, 91, 95, 99, 100):
        assert decide_review(s) == 'APPROVE'


def test_decide_review_rework_below_89():
    for s in (0, 1, 30, 60, 80, 89):
        assert decide_review(s) == 'REQUEST_REWORK'


def test_score_out_of_range_raises():
    with pytest.raises(ScoreOutOfRange):
        decide_review(-1)
    with pytest.raises(ScoreOutOfRange):
        decide_review(101)


def test_is_pass_threshold_uses_config():
    assert is_pass_threshold(100, threshold=90)
    assert is_pass_threshold(89, threshold=90) is False
    assert is_pass_threshold(75, threshold=70)


def test_review_decision_property_matches_decide_review():
    review = Review(
        id=uuid.uuid4(),
        article_version_id=uuid.uuid4(),
        reviewer_id=uuid.uuid4(),
        score=85,
        comment='narrative drift in section 2',
        rating_detail={'factuality': 80, 'style_match': 70, 'readability': 90},
    )
    assert review.decision == 'REQUEST_REWORK'
    assert review.is_pass is False


def test_review_score_validation():
    with pytest.raises(ScoreOutOfRange):
        Review(
            id=uuid.uuid4(),
            article_version_id=uuid.uuid4(),
            reviewer_id=uuid.uuid4(),
            score=200,
        )
