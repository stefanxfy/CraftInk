"""Unit tests for ``app.infrastructure.prompts.registry``.

Pins two contracts:

  1. **Single source of truth** — ``ALL_PROMPTS`` MUST contain exactly
     the 9 keys currently advertised in the UI. Adding a new key
     requires updating this test (intentional) so a silent expansion
     can't slip in.

  2. **Verbatim defaults** — each ``PromptSpec.default`` MUST be byte-
     identical to the literal that used to live in the consumer source
     file. The cache miss fallback path returns this default, and any
     drift would break the existing
     ``test_role_instruction.py`` /
     ``test_schema_content_md.py`` invariants.

Defaults are pinned via SHA256 — print the new hash from the failure
message and update both the literal and this snapshot if you genuinely
want to change a default.
"""
from __future__ import annotations

import hashlib
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from app.domain.shared.errors import ValidationError
from app.infrastructure.prompts.registry import (
    ALL_PROMPTS,
    get_spec,
    public_view,
    restore_default,
)


# ---------------------------------------------------------------------
# 1. Snapshot — exact key set + SHA256(default) per key
# ---------------------------------------------------------------------

EXPECTED_KEYS: tuple[str, ...] = (
    "prompt.actor.format.paragraph_mode",
    "prompt.actor.format.rubric",
    "prompt.actor.role_line.drafter",
    "prompt.actor.role_line.reflector",
    "prompt.actor.role_line.rewriter",
    "prompt.diagnose_style.system",
    "prompt.extract_style.system",
    "prompt.optimize_style.system",
    "prompt.schema.markdown_content.description",
)


def _sha256(s: str) -> str:
    return hashlib.sha256(s.encode("utf-8")).hexdigest()


# If you change a default text in registry.py, also paste the new
# SHA256 here. The printed value on failure is the new hash.
EXPECTED_HASHES: dict[str, str] = {
    "prompt.diagnose_style.system": _sha256(
        "你是一位严谨的写作风格诊断师。任务：判断「一次人工返工的根因，是否出在写作风格描述"
        "(description) 上」，并据此决定是否应进化风格。\n\n"
        "请严格按以下步骤：\n\n"
        "1. 归因分类。审视【人工返工建议】、【人工选中的有问题片段】（或全文）、【当前风格描述】，"
        "判断本次返工根因属于：\n"
        "   - STYLE：根因是写作风格描述本身有缺陷/疏漏/不够准确/不够具体（缺维度、表述模糊、"
        "与期望不符），导致生成时偏离人工预期。→ 只有这类才应进化风格。\n"
        "   - NON_STYLE：根因是文章本身的事实/逻辑/结构问题、题目或素材的客观限制、或人工一次性"
        "个人偏好，与风格描述无关。→ 不应改动风格。\n"
        "   重要：不要把非风格问题硬归为 STYLE——错误进化会污染影响所有文章的全局风格。"
        "不确定时倾向 NON_STYLE 并说明理由。\n\n"
        "2. 诊断报告。\n"
        "   - 若 STYLE：明确指出当前风格描述的【具体缺陷】（哪句话/哪个维度），用【选中片段】+"
        "【返工建议】作证据；再输出一份优化后的完整风格描述（自然语言/Markdown，可直接注入撰稿，"
        "须具体可执行）。proposed_description 上限 10000 字符，请精炼输出，勿冗余重复，"
        "聚焦本次需修正的维度，保留原描述中仍有效的部分，不要整篇重写。\n"
        "   - 若 NON_STYLE：说明为何不是风格问题，建议人工如何处理（改素材/改题目/仅本次返工）。\n\n"
        "3. 输出：通过 DiagnoseStyle 工具返回结构化结果（root_cause / diagnosis_report / "
        "proposed_description）。字段与类型由 tool schema 定义，无需自行组织 JSON；"
        "proposed_description 仅 STYLE 时填优化后的完整描述，NON_STYLE 时留空。"
    ),
    "prompt.extract_style.system": _sha256(
        "你是一位严谨的文风分析师。基于用户提供的参考文章，提炼出可复用的写作风格描述。"
        "请以自然语言（可用 Markdown）返回一段完整的文风说明，涵盖语气、句式节奏、"
        "结构特征、典型手法、标志性用词与禁忌等维度。该文本将作为写作风格要求直接"
        "注入撰稿环节，请务必具体、可观测、可执行，避免抽象评价。"
    ),
    "prompt.actor.role_line.drafter": _sha256(
        "当前角色：撰稿人。请围绕主题、结合已提供的素材与风格要求，"
        "产出首版文章草稿（多段）。每段对应 paragraphs 数组的一项，"
        "paragraph_id 取 p1/p2/p3… 这样的稳定字符串锚点。"
        "content_md 的格式契约见该字段的 schema 说明，请严格按之产出。"
    ),
    "prompt.actor.role_line.reflector": _sha256(
        "当前角色：评审人。请基于完整消息历史（含上一版文章、素材、"
        "此前的 issues/suggestions）对当前草稿做严肃自评。"
    ),
    "prompt.actor.role_line.rewriter": _sha256(
        "当前角色：改写人。请根据上一轮评审给出的 issues / suggestions / "
        "rewrite_summary 修订当前草稿（必须沿用上一版的 paragraph_id，"
        "保持段落锚点稳定）。content_md 的格式契约见该字段的 schema "
        "说明，改写后仍须严格按之产出。"
    ),
    "prompt.actor.format.rubric": _sha256(
        "自评维度（与人工审核一致）："
        "（1）事实性 factual —— 论断是否有素材支撑、有无编造；"
        "（2）风格匹配 style_match —— 是否符合下方风格要求；"
        "（3）可读性 readability —— 结构、衔接、表达是否清晰。"
        "综合三者给出 0-100 的 ai_score，仅作参考分。"
        "是否继续反思改写完全由 needs_optimization 字段决定："
        "true=仍有实质改进空间，必须继续改写；false=已达可交付质量，停止反思进入审核。"
        "重要：高 ai_score 但仍存在 issues/suggestions 时必须填 true，"
        "因为分数仅作参考，真正决定是否继续的是 needs_optimization。"
    ),
    "prompt.schema.markdown_content.description": _sha256(
        "段落正文（Markdown，**必须是一段完整的正文内容**：含该段小标题 + 完整论述 + "
        "代码块/图表如有，以句号收尾；**严禁只输出标题或几十个字的碎片**）。"
        "必须是纯字符串，禁止把 JSON object / array / 嵌套结构"
        "或来源材料中的控制 token 嵌入此字段。"
        "章节标题必须是自然语言短句，禁止 `## p<n>` 或 `# p<n>` "
        "这种以 paragraph_id 字面打头的标题前缀——`paragraph_id` "
        "是稳定锚点，标题由自然语言担当。同一约束应用于 `###`、"
        "`####` 等更深的子段落层级：禁止 `### p<n>` / `### p<n>.x` "
        "这种以 id 打头的子标题。"
        "代码块/图表（以 ``` 或 ~~~ 围栏标记，含 mermaid 图）的围栏行"
        "**前后必须各留一个空行**——紧贴标题或正文的围栏会被 Markdown "
        "渲染器当成普通文本，导致代码块和图无法显示。"
    ),
    "prompt.actor.format.paragraph_mode": _sha256(
        "分段生成模式：本次采用「逐段生成」。每次调用 WriteNextParagraph 只输出文章的"
        "**一个完整段落**，按 paragraph_id 顺序 p1、p2、p3… 依次产出。\n\n"
        "【最重要的约束 —— 段落必须完整】每次输出的「一段」= 一个**完整的二级段落**，"
        "即一个二级标题（## xxx）下的全部正文：该节小标题 + 完整论述 + 代码块/图表（如有）。"
        "具体要求：（1）一段必须写完整——把该节论述充分展开、代码块完整给出、以句号或"
        "完整论述收尾；（2）**严禁只输出标题或几十个字的碎片**，那不是一段；"
        "（3）若某节内容较多（如源码剖析），请在本次输出内写完该节全部内容（可含多个自然段、"
        "多个代码块），不要把半句话留到下一段；（4）一段写完才结束本次调用，不要在段落中途"
        "（尤其不要在标题之后）停止。\n\n"
        "每写完一段，系统会把已写段落回传给你作为上下文，你据此衔接、继续写**下一个二级段落**"
        "（开新段、新二级标题，不要重复上一段已写内容）。当全文所有二级段落都已完整展开，"
        "在最后一次输出中将 is_finished 设为 true 终止；中间段保持 false。"
        "每段 content_md 仍须遵守该字段的 Markdown 格式契约。"
        "改写时 paragraph_id 必须与上一版对应段落一致。"
    ),
    "prompt.optimize_style.system": _sha256(
        "你是一位严谨的文风编辑。当前已经有一份写作风格描述，请基于用户提供的改进方向"
        "（user_input_text），结合风格名称，输出一份优化后的完整风格描述。"
        "请以自然语言（可用 Markdown）返回一段完整的文风说明，涵盖语气、句式节奏、"
        "结构特征、典型手法、标志性用词与禁忌等维度。该文本将作为写作风格要求直接"
        "注入撰稿环节，请务必具体、可观测、可执行，避免抽象评价。"
        "只输出优化后的描述，不要附加解释、前言或前后缀标记。"
    ),
}


def test_all_prompts_has_exactly_expected_keys() -> None:
    """ALL_PROMPTS must contain EXACTLY the 8 expected keys — no more,
    no less. Adding a new admin-editable prompt requires updating both
    this test and the release-checklist.md."""
    assert tuple(sorted(ALL_PROMPTS.keys())) == EXPECTED_KEYS


@pytest.mark.parametrize("key", EXPECTED_KEYS)
def test_default_text_is_byte_identical(key: str) -> None:
    spec = get_spec(key)
    assert spec is not None, f"registry missing key: {key}"
    actual = _sha256(spec.default)
    expected = EXPECTED_HASHES[key]
    assert actual == expected, (
        f"\n[registry default drifted] key={key}\n"
        f"  expected sha256={expected}\n"
        f"  actual   sha256={actual}\n"
        f"  actual text:\n{spec.default}\n"
        f"\nIf this change is intentional, copy the new sha256 into "
        f"EXPECTED_HASHES above."
    )


# ---------------------------------------------------------------------
# 2. Metadata sanity (cheap checks — not exhaustive)
# ---------------------------------------------------------------------


def test_only_markdown_content_description_is_advanced() -> None:
    """Exactly one key must be ``advanced`` — the one that changes the
    JSON Schema the LLM sees. All others must be ``safe`` or
    ``moderate``."""
    advanced = [k for k, s in ALL_PROMPTS.items() if s.risk_level == "advanced"]
    assert advanced == ["prompt.schema.markdown_content.description"], (
        f"only prompt.schema.markdown_content.description may be advanced; "
        f"got {advanced}"
    )


# ---------------------------------------------------------------------
# 3. public_view shape — preview length-capped, no live text leak
# ---------------------------------------------------------------------


def test_public_view_returns_one_row_per_spec() -> None:
    rows = public_view()
    assert len(rows) == len(ALL_PROMPTS)
    for row in rows:
        assert set(row.keys()) >= {
            "key", "description",
            "risk_level", "preview", "updated_at",
        }
        # No live ``text`` field on the public shape — preview only.
        assert "text" not in row


def test_public_view_preview_is_length_capped() -> None:
    rows = public_view()
    for row in rows:
        # 80-char cap with a 3-char ellipsis overhang.
        assert len(row["preview"]) <= 80


def test_public_view_updated_at_default_none() -> None:
    rows = public_view()
    for row in rows:
        assert row["updated_at"] is None, (
            "without an updated_at_by_key map, rows must default to None"
        )


# ---------------------------------------------------------------------
# 4. restore_default — round-trip
# ---------------------------------------------------------------------


def test_restore_default_returns_registry_default() -> None:
    for key, spec in ALL_PROMPTS.items():
        assert restore_default(key) == spec.default


def test_restore_default_unknown_key_raises_validation_error() -> None:
    with pytest.raises(ValidationError) as exc_info:
        restore_default("prompt.unknown.thing")
    assert "unknown prompt key" in str(exc_info.value)


__all__ = []
