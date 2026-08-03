"""DiagnoseStyle command — the "self-evolving style" diagnosis kernel (P2).

Triggered when a human checks 「诊断并进化写作风格」 on a rework. The handler
is a **pure computation** (no repo / no event): it asks the LLM to attribute
the rework's root cause (STYLE vs NON_STYLE) and, only for STYLE, produce an
optimized description candidate. Wiring the candidate into a dormant
``StyleVersion`` + proposal row happens in the Celery ``diagnose_style_task``
(P3); persisting a human verdict happens in the evolution API (P4).

**Structured output via function calling, NOT free-text JSON.** The diagnosis
output is a structured verdict (root_cause enum + report + candidate), the
same shape as reflection's ``CritiqueDraft``. So we reuse
``invoke_structured`` (``bind_tools`` + ``tool_choice`` + PydanticToolsParser)
— the path reflection already uses to force the schema. This avoids the
``extract_style`` 422 regression (``response_format``/``with_structured_output``
break when an admin rewrites the system prompt to emit Markdown): function
calling rides the API's independent ``tools`` channel, so the schema is
respected regardless of the system-prompt text. See
``docs/style-self-evolution-design.md`` §5.4.

This module also owns ``_render_evolution_history`` — the pure function that
turns a style's recent decided proposals into the memory prefix injected into
the next diagnosis (accepted directions to reinforce + rejected directions
not to re-suggest). Called by the diagnose task (P3).
"""
from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from typing import Any, Literal

from langchain_core.messages import HumanMessage
from pydantic import BaseModel, Field, model_validator

from app.adapters.llm.reasoning import ProviderAdapter
from app.domain.shared.errors import ValidationError
from app.domain.style.evolution import StyleEvolutionProposal
from app.infrastructure.langgraph.nodes._actor import invoke_structured
from app.infrastructure.prompts.cache import cache as prompt_cache


# =====================================================================
# Structured tool schema (function calling, mirrors CritiqueDraft)
# =====================================================================


class DiagnoseStyle(BaseModel):
    """Structured diagnosis verdict the LLM MUST return via tool-call.

    ``root_cause`` drives the branch: STYLE → create a dormant candidate
    version; NON_STYLE → record only. The ``model_validator`` enforces the
    business invariant (STYLE must carry a candidate description) at the
    schema layer so ``invoke_structured``'s retry loop can correct a
    half-filled call instead of the handler raising after the fact.
    """

    root_cause: Literal["STYLE", "NON_STYLE"] = Field(
        description="根因分类: STYLE=写作风格描述缺陷(应进化); NON_STYLE=事实/结构/题目问题(不动风格)"
    )
    diagnosis_report: str = Field(
        description="归因说明; STYLE 时须含具体缺陷定位(哪句话/哪个维度)+证据(引用选中片段/返工建议)"
    )
    proposed_description: str | None = Field(
        default=None,
        max_length=10_000,
        description="仅 STYLE 时:优化后的完整风格描述(自然语言/Markdown,可直接注入撰稿); NON_STYLE 时为 null。上限 10000 字符（与 StyleVersion.description DB 约束对齐）",
    )

    @model_validator(mode="after")
    def _style_requires_candidate(self) -> "DiagnoseStyle":
        if self.root_cause == "STYLE" and not (
            self.proposed_description and self.proposed_description.strip()
        ):
            raise ValueError("root_cause=STYLE 时 proposed_description 不能为空")
        return self


# =====================================================================
# Command / Result
# =====================================================================


@dataclass
class DiagnoseStyleCommand:
    """Inputs for one diagnosis call. All context the LLM needs is here;
    the diagnose task (P3) assembles it from Review + ArticleVersion +
    StyleVersion + evolution memory before invoking the handler."""

    style_name: str = ""
    current_description: str = ""  # current StyleVersion.description
    rework_suggestion: str = ""  # this rework's Review.rework_suggestion
    rejected_paragraphs: list[dict[str, str]] = field(default_factory=list)
    # [{"paragraph_id": "p1", "content_md": "..."}]; human-selected evidence
    style_id: uuid.UUID | None = None  # audit log_extra only
    evolution_history_md: str = ""  # _render_evolution_history output; "" = none


@dataclass
class DiagnoseStyleResult:
    root_cause: str  # "STYLE" | "NON_STYLE"; PARSE_FAILED is produced by the task
    diagnosis_report: str
    proposed_description: str | None  # STYLE: non-empty; NON_STYLE: None


# =====================================================================
# Handler (pure computation — reuses invoke_structured)
# =====================================================================


def _system_prompt() -> str:
    """Admin-editable system prompt; cache miss falls back to the registry
    default so the pipeline never crashes on a prompt miss."""
    return prompt_cache.get("prompt.diagnose_style.system")


def _user_prompt(cmd: DiagnoseStyleCommand) -> str:
    parts: list[str] = [f"风格名称：{cmd.style_name}"]
    parts.append(f"当前风格描述：\n{cmd.current_description}")
    parts.append(
        f"人工返工建议：\n{cmd.rework_suggestion or '（人工未填写文字建议）'}"
    )
    if cmd.rejected_paragraphs:
        frags = "\n\n".join(
            f"[{p.get('paragraph_id', '?')}]\n{p.get('content_md', '')}"
            for p in cmd.rejected_paragraphs
        )
        parts.append(f"人工选中的有问题片段：\n{frags}")
    else:
        parts.append("人工选中的有问题片段：（人工未指定具体片段，请结合全文判断）")
    if cmd.evolution_history_md:
        parts.append(f"该风格的历史进化履历：\n{cmd.evolution_history_md}")
    parts.append(
        "请据此判断本次返工的根因（STYLE 或 NON_STYLE），若为 STYLE 请给出"
        "优化后的完整风格描述。"
    )
    return "\n\n".join(parts)


class DiagnoseStyleHandler:
    """Diagnose handler. Ctor accepts a chat-model instance so callers inject
    a real model (``LlmProviderFactory.build_chat_model``) or a fake for tests.
    Pure computation: no repository, no events."""

    __slots__ = ("_chat_model", "_adapter")

    def __init__(
        self, chat_model: Any, adapter: ProviderAdapter | None = None
    ) -> None:
        self._chat_model = chat_model
        self._adapter = adapter

    async def handle(self, cmd: DiagnoseStyleCommand) -> DiagnoseStyleResult:
        # Defence-in-depth: the diagnose task resolves these before invoking,
        # but a future caller that bypasses it should get a 422, not an empty
        # prompt shipped to the LLM.
        if not cmd.style_name or len(cmd.style_name) > 120:
            raise ValidationError(
                "style_name must be 1..120 chars",
                details={"length": len(cmd.style_name) if cmd.style_name else 0},
            )
        if not cmd.current_description:
            raise ValidationError(
                "current_description must be non-empty to diagnose",
                details={"length": len(cmd.current_description)},
            )

        messages = [HumanMessage(content=_user_prompt(cmd))]
        parsed, _ai = await invoke_structured(
            self._chat_model,
            DiagnoseStyle,
            messages,
            tool_name="DiagnoseStyle",
            system_prompt=_system_prompt(),
            node_name="diagnose_style",
            adapter=self._adapter,
            log_extra={"style_id": str(cmd.style_id)} if cmd.style_id else None,
        )
        assert isinstance(parsed, DiagnoseStyle)
        return DiagnoseStyleResult(
            root_cause=parsed.root_cause,
            diagnosis_report=parsed.diagnosis_report,
            proposed_description=parsed.proposed_description,
        )


# =====================================================================
# Evolution-memory renderer (pure; called by the diagnose task in P3)
# =====================================================================

# Per-field truncation so one verbose historical diagnosis can't blow up the
# prompt. Tuned to keep the memory prefix readable, not to preserve every word.
_REPORT_TRUNC = 200
_NOTE_TRUNC = 120
_MEMORY_MAX_CHARS = 2000


def _render_evolution_history(
    proposals: list[StyleEvolutionProposal],
) -> str:
    """Render a style's recent DECIDED proposals as a memory prefix.

    Two sections: accepted directions (keep reinforcing, don't regress) and
    rejected directions (do NOT re-suggest — the human already said no).
    PENDING rows carry no verdict and are excluded by the caller
    (``recent_for_style``). Empty input → ``""`` so the handler omits the
    section entirely (no "history" line in the prompt).
    """
    if not proposals:
        return ""
    accepted: list[str] = []
    rejected: list[str] = []
    for p in proposals:
        line = f"- 根因({p.root_cause})：{(p.diagnosis_report or '')[:_REPORT_TRUNC]}"
        if p.decision_note:
            line += f" ｜ 人工意见：{p.decision_note[:_NOTE_TRUNC]}"
        if p.status == "REJECTED":
            rejected.append(line)
        else:  # ACCEPTED / ACCEPTED_EDITED
            accepted.append(line)
    sections: list[str] = []
    if accepted:
        sections.append(
            "【已被人工采纳的进化方向（请延续，勿回退）】\n" + "\n".join(accepted)
        )
    if rejected:
        sections.append(
            "【已被人工驳回的方向（勿重复提出）】\n" + "\n".join(rejected)
        )
    out = "\n\n".join(sections)
    return out[:_MEMORY_MAX_CHARS]


__all__ = [
    "DiagnoseStyle",
    "DiagnoseStyleCommand",
    "DiagnoseStyleResult",
    "DiagnoseStyleHandler",
    "_render_evolution_history",
]
