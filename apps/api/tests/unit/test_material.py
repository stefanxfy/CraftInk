"""Unit tests for Material domain aggregate (state machine).

Covers the 2026-08-04 ARCHIVED-restore + roundtrip semantics:
- ARCHIVED → READY via restore()
- restore() raises IllegalStateTransition from non-ARCHIVED states
- archive() → restore() roundtrip returns to READY with side fields intact
"""
from __future__ import annotations

import pytest

from app.domain.knowledge.material import Material
from app.domain.shared.errors import IllegalStateTransition


def _make_material(status: str = "READY") -> Material:
    return Material(
        name="fixture-material",
        material_type="MARKDOWN",
        status=status,
        tags=["a", "b"],
    )


class TestMaterialRestore:
    """US: 归档素材恢复就绪状态 (2026-08-04)."""

    def test_restore_from_archived_succeeds(self) -> None:
        material = _make_material(status="ARCHIVED")
        assert material.status == "ARCHIVED"

        material.restore()

        assert material.status == "READY"

    def test_restore_preserves_tags(self) -> None:
        material = _make_material(status="ARCHIVED")
        original_tags = list(material.tags)

        material.restore()

        assert material.tags == original_tags

    def test_restore_from_ready_raises_illegal_state_transition(self) -> None:
        material = _make_material(status="READY")

        with pytest.raises(IllegalStateTransition) as exc_info:
            material.restore()

        assert exc_info.value.details["from"] == "READY"
        assert exc_info.value.details["to"] == "READY"
        # Note: "to" appears in the error because restore() calls _transition("READY")
        # while already READY — the transition table permits READY → READY? No:
        # MATERIAL_TRANSITIONS["READY"] = {"FAILED","ARCHIVED","IMPORTING"} — READY not in set.
        assert "READY" not in exc_info.value.details["allowed"]

    def test_restore_from_importing_raises(self) -> None:
        material = _make_material(status="IMPORTING")

        with pytest.raises(IllegalStateTransition):
            material.restore()

    def test_restore_from_failed_raises(self) -> None:
        material = _make_material(status="FAILED")

        with pytest.raises(IllegalStateTransition):
            material.restore()


class TestMaterialArchiveRestoreRoundtrip:
    """Full state machine roundtrip — exercise the allowed forward+back path."""

    def test_archive_then_restore_roundtrip(self) -> None:
        material = _make_material(status="READY")

        material.archive()
        assert material.status == "ARCHIVED"

        material.restore()
        assert material.status == "READY"

    def test_archive_then_restore_preserves_retry_count_and_error(self) -> None:
        # archive() should NOT clear retry_count / import_error; restore() shouldn't either.
        material = _make_material(status="FAILED")
        material.import_error = {"code": "PARSE_FAIL", "message": "bad input"}
        material.retry_count = 2

        material.archive()
        assert material.status == "ARCHIVED"
        assert material.import_error == {"code": "PARSE_FAIL", "message": "bad input"}
        assert material.retry_count == 2

        material.restore()
        assert material.status == "READY"
        # After restore, the operator can decide to retry or not; we don't auto-flip
        # status back to FAILED or clear import_error. Frontend decides next action.
        assert material.import_error == {"code": "PARSE_FAIL", "message": "bad input"}
        assert material.retry_count == 2