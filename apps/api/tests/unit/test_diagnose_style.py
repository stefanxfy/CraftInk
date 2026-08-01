"""Unit tests for the DiagnoseStyle kernel (self-evolving style, P2).

Covers:
  * handler STYLE path (deterministic provider returns STYLE → candidate)
  * handler NON_STYLE path (root cause not a style defect → no candidate)
  * handler input validation (empty style_name / current_description → 422)
  * ``_render_evolution_history`` partitioning + truncation + empty input
  * ``thinking_override_payload`` tri-state contract (US5 per-call override)

Uses ``DeterministicChatModel`` so ``invoke_structured`` runs end-to-end
without a real LLM key (same stand-in the reflection graph tests use).
"""
from __future__ import annotations

import uuid

import pytest

from app.adapters.llm.deterministic import DeterministicChatModel
from app.adapters.llm.presets import thinking_override_payload
from app.application.commands.diagnose_style import (
    DiagnoseStyleCommand,
    DiagnoseStyleHandler,
    _render_evolution_history,
)
from app.domain.shared.errors import ValidationError
from app.domain.style.evolution import StyleEvolutionProposal


def _cmd(**overrides) -> DiagnoseStyleCommand:
    defaults = dict(
        style_name="科技评论",
        current_description="语气活泼，多用短句，少用术语。",
        rework_suggestion="正文语气太随意，缺乏专业感",
        rejected_paragraphs=[
            {"paragraph_id": "p2", "content_md": "## 主体\n这玩意儿挺牛的。"}
        ],
    )
    defaults.update(overrides)
    return DiagnoseStyleCommand(**defaults)


# ----- handler: STYLE / NON_STYLE paths -----


@pytest.mark.asyncio
async def test_handler_returns_style_with_candidate():
    handler = DiagnoseStyleHandler(DeterministicChatModel())
    result = await handler.handle(_cmd())
    assert result.root_cause == "STYLE"
    assert result.proposed_description  # non-empty candidate
    assert result.diagnosis_report


@pytest.mark.asyncio
async def test_handler_returns_non_style_without_candidate():
    # The deterministic stand-in flips to NON_STYLE when the rework evidence
    # mentions factual / data issues (a non-style root cause).
    handler = DiagnoseStyleHandler(DeterministicChatModel())
    result = await handler.handle(
        _cmd(rework_suggestion="文中引用的数据与事实有误，需要核查素材")
    )
    assert result.root_cause == "NON_STYLE"
    assert result.proposed_description is None
    assert result.diagnosis_report


@pytest.mark.asyncio
async def test_handler_includes_evolution_history_in_prompt():
    # The history section is rendered into the user prompt; the deterministic
    # stand-in echoes nothing back, but we assert the handler accepts a
    # non-empty history_md without error and still returns a verdict.
    handler = DiagnoseStyleHandler(DeterministicChatModel())
    result = await handler.handle(_cmd(evolution_history_md="【历史】缺语气约束"))
    assert result.root_cause in {"STYLE", "NON_STYLE"}


# ----- handler: input validation -----


@pytest.mark.asyncio
async def test_handler_rejects_empty_style_name():
    handler = DiagnoseStyleHandler(DeterministicChatModel())
    with pytest.raises(ValidationError):
        await handler.handle(_cmd(style_name=""))


@pytest.mark.asyncio
async def test_handler_rejects_empty_current_description():
    handler = DiagnoseStyleHandler(DeterministicChatModel())
    with pytest.raises(ValidationError):
        await handler.handle(_cmd(current_description=""))


# ----- _render_evolution_history -----


def _decided(root_cause: str, *, status: str, note: str | None = None) -> StyleEvolutionProposal:
    p = StyleEvolutionProposal(
        style_id=uuid.uuid4(),
        triggered_by_task_id=uuid.uuid4(),
        triggered_by_review_id=uuid.uuid4(),
        triggered_by_version_id=uuid.uuid4(),
        root_cause=root_cause,
        proposed_version_id=uuid.uuid4() if root_cause == "STYLE" else None,
        diagnosis_report="缺语气约束，正文偏口语" if root_cause == "STYLE" else "事实问题",
    )
    if status == "ACCEPTED":
        p.accept(decided_by=uuid.uuid4(), decision_note=note)
    elif status == "ACCEPTED_EDITED":
        p.accept_edited(decided_by=uuid.uuid4(), decision_note=note)
    elif status == "REJECTED":
        p.reject(decided_by=uuid.uuid4(), decision_note=note or "驳回")
    return p


def test_render_empty_returns_empty_string():
    assert _render_evolution_history([]) == ""


def test_render_partitions_accepted_and_rejected():
    accepted = _decided("STYLE", status="ACCEPTED")
    rejected = _decided("STYLE", status="REJECTED", note="风格不应含 emoji")
    out = _render_evolution_history([rejected, accepted])
    assert "已被人工采纳" in out
    assert "已被人工驳回" in out
    assert "缺语气约束" in out
    assert "风格不应含 emoji" in out  # decision_note surfaced


def test_render_only_accepted():
    out = _render_evolution_history([_decided("STYLE", status="ACCEPTED")])
    assert "已被人工采纳" in out
    assert "已被人工驳回" not in out


def test_render_truncates_long_report():
    long_report = "缺陷" * 500
    p = StyleEvolutionProposal(
        style_id=uuid.uuid4(),
        triggered_by_task_id=uuid.uuid4(),
        triggered_by_review_id=uuid.uuid4(),
        triggered_by_version_id=uuid.uuid4(),
        root_cause="STYLE",
        proposed_version_id=uuid.uuid4(),
        diagnosis_report=long_report,
    )
    p.accept(decided_by=uuid.uuid4())
    out = _render_evolution_history([p])
    # Report line is truncated to _REPORT_TRUNC (200) chars of the report.
    assert long_report not in out
    assert len(out) < len(long_report)


# ----- thinking_override_payload (US5 self-evolving) -----


def test_thinking_override_payload_false_returns_disabled_universal():
    """False → {"type": "disabled"} regardless of preset_key (universal off)."""
    assert thinking_override_payload(False, "GLM") == {"type": "disabled"}
    assert thinking_override_payload(False, "MINIMAX") == {"type": "disabled"}
    # CUSTOM / unknown preset still gets the universal off payload so a
    # user who explicitly asks to disable thinking can't be silently
    # rerouted through a vendor-specific off-state.
    assert thinking_override_payload(False, "CUSTOM") == {"type": "disabled"}
    assert thinking_override_payload(False, None) == {"type": "disabled"}


def test_thinking_override_payload_true_glm_returns_enabled():
    """True + GLM → preset-mapped {"type": "enabled"} (GLM accepts this)."""
    assert thinking_override_payload(True, "GLM") == {"type": "enabled"}


def test_thinking_override_payload_true_minimax_returns_adaptive():
    """True + MiniMax → {"type": "adaptive"} (MiniMax rejects ``enabled``
    with HTTP 400 — verified by the US4 provider integration suite)."""
    assert thinking_override_payload(True, "MINIMAX") == {"type": "adaptive"}


def test_thinking_override_payload_true_unknown_preset_falls_back_to_enabled():
    """True + unknown/CUSTOM → {"type": "enabled"} fallback so callers
    that omit preset_key keep working (historical default)."""
    assert thinking_override_payload(True, "CUSTOM") == {"type": "enabled"}
    assert thinking_override_payload(True, None) == {"type": "enabled"}


def test_thinking_override_payload_none_means_no_override():
    """None → None. The caller (DiagnoseStyleHandler /
    ExtractStyleHandler) should NOT bind() the chat_model — the
    construction-time default thinking payload (baked from
    ``LlmProviderConfig.thinking_enabled``) stays in effect."""
    assert thinking_override_payload(None, "GLM") is None
    assert thinking_override_payload(None, "MINIMAX") is None
    assert thinking_override_payload(None, None) is None
