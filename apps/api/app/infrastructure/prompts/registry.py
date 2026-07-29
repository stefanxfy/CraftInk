"""Prompt registry — single source of truth for the prompts the admin can
edit via Settings → 提示词配置 (T-?).

Scope (locked with the user 2026-07-23, extended 2026-07-29 for the AI
Optimize feature): 8 keys across 6 prompt families:

  1. ``prompt.extract_style.system`` — system msg for style extraction
  2. ``prompt.optimize_style.system`` — system msg for AI Optimize (US2+
     2026-07-29). Added in Step 9 of the reversal plan; default text
     follows the same free-form Markdown contract as extract_style so
     the handler can pass the LLM reply verbatim into
     ``StyleDescription.raw`` without a structured-output parse.
  3. ``prompt.actor.role_line.drafter|reflector|rewriter`` — role identity
     line for each graph actor (3 keys, one per actor)
  4. ``prompt.actor.format.rubric`` — reflector's self-eval rubric
  5. ``prompt.actor.format.paragraph_mode`` — drafter/rewriter suffix
     injected when the task runs in paragraph_mode=True
  6. ``prompt.schema.markdown_content.description`` — pydantic Field
     description used in ``bind_tools`` JSON Schema (MarkdownContent type
     + ArticleParagraph.content_md share this key)

Every prompt is a plain static text — the admin edits only ``text``.
There is NO placeholder/template mechanism: an earlier ``{threshold}``
template on the rubric was removed (threshold is decided purely by the
router code via per-task ``score_threshold_pass``), and with no
remaining consumer the whole placeholders machinery (field, validator,
``cache.format`` rendering, UI editor) was deleted.

Hardcoded prompts OUT OF SCOPE for this iteration (documented in
``docs/release-checklist.md``):

  - role_line.unknown fallback
  - style_prefix / output_method
  - system_principles.kb_boundary
  - retrieval.placeholder_note
  - corrective.{pydantic,markdown_hint,generic}
  - extract_style.user_{intro,divider,per_article}
  - optimize_style.user_template (single-shot, no template list)
  - seed.kb_*
  - draft.style_name_prefix
  - all schema Field descriptions other than markdown_content.description
  - connectivity.py admin "ping" probe

Architecture:

  - ``PromptSpec`` is the immutable spec (default + metadata).
  - ``ALL_PROMPTS`` is the frozen module-level dict — built once at
    import. Tests must pin its defaults verbatim (see
    ``tests/unit/test_prompt_registry.py``).
  - ``public_view()`` returns the listing shape used by the
    ``GET /v1/prompts`` route — never leaks the live ``text`` value
    (only a length-capped preview), so the index endpoint is safe to
    render without redacting.
  - ``restore_default(key)`` returns the canonical default text for
    the restore button.

``ALL_PROMPTS`` is intentionally tiny (8 entries) — expanding it is
explicit, not silent. Add a new prompt by appending a new tuple here
and bumping the snapshot test in ``test_prompt_registry.py``.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Literal, Optional

from app.domain.shared.errors import ValidationError

RiskLevel = Literal["safe", "moderate", "advanced"]


@dataclass(frozen=True)
class PromptSpec:
    """Immutable description of a single admin-editable prompt.

    ``default`` is the literal text currently in the source file the
    prompt is consumed from — copying it here is the contract that
    guarantees cache miss → fallback to the exact pre-existing string.
    """

    key: str
    description: str  # short Chinese label, shown in the Settings table
    default: str
    risk_level: RiskLevel = "safe"
    extra: dict[str, Any] = field(default_factory=dict)


# ---------------------------------------------------------------------
# The 7 spec rows — copy ``default`` verbatim from the source line noted
# in the ``source`` extra dict. Keep them in this single source of truth;
# every other layer (cache, route, UI) reads from ALL_PROMPTS.
# ---------------------------------------------------------------------

_PROMPT_SPECS: tuple[PromptSpec, ...] = (
    PromptSpec(
        key="prompt.extract_style.system",
        description="「文风抽取 — 系统提示词」",
        default=(
            "你是一位严谨的文风分析师。基于用户提供的参考文章，提炼出可复用的写作风格描述。"
            "请以自然语言（可用 Markdown）返回一段完整的文风说明，涵盖语气、句式节奏、"
            "结构特征、典型手法、标志性用词与禁忌等维度。该文本将作为写作风格要求直接"
            "注入撰稿环节，请务必具体、可观测、可执行，避免抽象评价。"
        ),
        risk_level="safe",
        extra={"source": "apps/api/app/application/commands/extract_style.py:38-42"},
    ),
    PromptSpec(
        key="prompt.optimize_style.system",
        description="「文风优化 — 系统提示词（AI 优化当前版本）」",
        default=(
            "你是一位严谨的文风编辑。当前已经有一份写作风格描述，请基于用户提供的改进方向"
            "（user_input_text），结合风格名称，输出一份优化后的完整风格描述。"
            "请以自然语言（可用 Markdown）返回一段完整的文风说明，涵盖语气、句式节奏、"
            "结构特征、典型手法、标志性用词与禁忌等维度。该文本将作为写作风格要求直接"
            "注入撰稿环节，请务必具体、可观测、可执行，避免抽象评价。"
            "只输出优化后的描述，不要附加解释、前言或前后缀标记。"
        ),
        risk_level="safe",
        extra={
            "source": (
                "apps/api/app/application/commands/optimize_style.py "
                "(Step 10 — prompt.optimize_style.system). Mirrors the "
                "free-form-Markdown contract of extract_style so the "
                "handler can pass the LLM reply verbatim into "
                "StyleDescription.raw without a structured-output parse."
            ),
        },
    ),
    PromptSpec(
        key="prompt.actor.role_line.drafter",
        description="「角色身份 — 撰稿人」",
        default=(
            "当前角色：撰稿人。请围绕主题、结合已提供的素材与风格要求，"
            "产出首版文章草稿（多段）。每段对应 paragraphs 数组的一项，"
            "paragraph_id 取 p1/p2/p3… 这样的稳定字符串锚点。"
            "content_md 的格式契约见该字段的 schema 说明，请严格按之产出。"
        ),
        risk_level="safe",
        extra={"source": "apps/api/app/infrastructure/langgraph/nodes/_state.py:194-199"},
    ),
    PromptSpec(
        key="prompt.actor.role_line.reflector",
        description="「角色身份 — 评审人」",
        default=(
            "当前角色：评审人。请基于完整消息历史（含上一版文章、素材、"
            "此前的 issues/suggestions）对当前草稿做严肃自评。"
        ),
        risk_level="safe",
        extra={"source": "apps/api/app/infrastructure/langgraph/nodes/_state.py:200-204"},
    ),
    PromptSpec(
        key="prompt.actor.role_line.rewriter",
        description="「角色身份 — 改写人」",
        default=(
            "当前角色：改写人。请根据上一轮评审给出的 issues / suggestions / "
            "rewrite_summary 修订当前草稿（必须沿用上一版的 paragraph_id，"
            "保持段落锚点稳定）。content_md 的格式契约见该字段的 schema "
            "说明，改写后仍须严格按之产出。"
        ),
        risk_level="safe",
        extra={"source": "apps/api/app/infrastructure/langgraph/nodes/_state.py:205-212"},
    ),
    PromptSpec(
        key="prompt.actor.format.rubric",
        description="「反思自评维度」",
        default=(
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
        risk_level="moderate",
        extra={"source": "apps/api/app/infrastructure/langgraph/nodes/_state.py:153-164"},
    ),
    PromptSpec(
        key="prompt.schema.markdown_content.description",
        description="「段落正文 Markdown 字段说明（Schema 描述，影响 LLM 看到的 JSON Schema）」",
        default=(
            "段落正文（Markdown，**必须是一段完整的正文内容**：含该段小标题 + 完整论述 + "
            "代码块/图表如有，以句号收尾；**严禁只输出标题或几十个字的碎片**）。"
            "必须是纯字符串，禁止把 JSON object / array / 嵌套结构"
            "或来源材料中的控制 token 嵌入此字段。"
            "章节标题必须是自然语言短句，禁止 `## p<n>` 或 `# p<n>` "
            "这种以 paragraph_id 字面打头的标题前缀——`paragraph_id` "
            "是稳定锚点，标题由自然语言担当。同一约束应用于 `###`、"
            "`####` 等更深的子段落层级：禁止 `### p<n>` / `### p<n>.x` "
            "这种以 id 打头的子标题。"
        ),
        risk_level="advanced",
        extra={
            "source": (
                "apps/api/app/infrastructure/langgraph/schemas.py:49-58 + "
                "schemas.py:76-85 (MarkdownContent + ArticleParagraph.content_md 共享同一描述)"
            ),
        },
    ),
    PromptSpec(
        key="prompt.actor.format.paragraph_mode",
        description="「分段生成模式说明（paragraph_mode=True 时注入 drafter/rewriter）」",
        default=(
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
        risk_level="safe",
        extra={"source": "apps/api/app/infrastructure/langgraph/nodes/_state.py:build_system_message"},
    ),
)


def _freeze() -> dict[str, PromptSpec]:
    out: dict[str, PromptSpec] = {}
    for spec in _PROMPT_SPECS:
        if spec.key in out:
            raise RuntimeError(f"duplicate prompt key: {spec.key}")
        out[spec.key] = spec
    return out


# Frozen dict — built once at import. Callers must NOT mutate.
ALL_PROMPTS: dict[str, PromptSpec] = _freeze()


def get_spec(key: str) -> Optional[PromptSpec]:
    return ALL_PROMPTS.get(key)


def restore_default(key: str) -> str:
    """Return the canonical default text for a key.

    Raises ``ValidationError`` (NOT_FOUND semantics) if the key is unknown.
    """
    spec = ALL_PROMPTS.get(key)
    if spec is None:
        raise ValidationError(
            "unknown prompt key",
            details={"key": key, "known_keys": sorted(ALL_PROMPTS)},
        )
    return spec.default


# Public view shape used by the list endpoint — NO live ``text`` leak,
# only a length-capped preview so the table can render without redaction.
_PREVIEW_MAX = 80


def public_view(updated_at_by_key: Optional[dict[str, Optional[str]]] = None) -> list[dict[str, Any]]:
    """Return one entry per spec, with ``preview`` instead of ``text``.

    ``updated_at_by_key`` (when provided) lets the route layer merge in
    per-row ``updated_at`` from ``system_config``; missing keys get
    ``None`` so the UI can render "—" for never-edited rows.
    """
    rows: list[dict[str, Any]] = []
    for spec in _PROMPT_SPECS:
        preview = spec.default
        if len(preview) > _PREVIEW_MAX:
            preview = preview[: _PREVIEW_MAX - 3] + "..."
        rows.append(
            {
                "key": spec.key,
                "description": spec.description,
                "risk_level": spec.risk_level,
                "preview": preview,
                "updated_at": (updated_at_by_key or {}).get(spec.key),
            }
        )
    return rows


__all__ = [
    "ALL_PROMPTS",
    "PromptSpec",
    "RiskLevel",
    "get_spec",
    "public_view",
    "restore_default",
]
