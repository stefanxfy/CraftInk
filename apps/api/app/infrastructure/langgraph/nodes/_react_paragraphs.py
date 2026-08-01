"""ReAct 分段生成辅助 (paragraph_mode=True)。

draft/rewrite 节点在 ``paragraph_mode=True`` 时调用 ``react_generate_paragraphs``
逐段生成:每次 ``invoke_structured(WriteNextParagraph)`` 产出一段,已写段落
作为上下文回传保证衔接,``is_finished`` 或 ``_MAX_PARAGRAPHS`` 终止循环。

循环对 graph messages 通道**完全透明**:结束后构造一个与
``DraftArticle``/``RewriteArticle`` 形状一致的聚合 ``AIMessage``(含全部
paragraphs + 合并 retrieval_queries)——reflect / ToolNode / 下游 actor 看到
的与一次性输出路径毫无差异。每段单独的 ``WriteNextParagraph`` AIMessage 只在
循环内部作为衔接上下文使用,不进入 graph 通道。

设计要点:
  - 终止双保险: 模型 ``is_finished=True`` **或** 段数硬上限 ``_MAX_PARAGRAPHS``
    (防"永不 finished"死循环)。
  - id 对齐 (FR-011): rewrite 按 ``prior_ids`` 顺序逐段取上一版 paragraph_id;
    draft 用 ``p{i+1}``。
  - usage (FR-020): 逐段累加成总 usage,聚合 AIMessage + 节点 finish_stage 共用。
  - 上下文衔接 (D9): 每次把已生成段落全文喂回(保证连贯),接受输入随段数线性
    增长(文章通常 5-10 段,可控)。

持久化仍由节点统一走 ``persist_article_version``(拼完一次落库,零改动)。
逐段 WS 推送 (PARAGRAPH_STREAMED) 通过可选 ``emit_paragraph`` 回调接入(Phase 3)。
"""
from __future__ import annotations

import logging
import uuid
from typing import Any

from langchain_core.messages import AIMessage, HumanMessage

from app.adapters.llm.reasoning import ProviderAdapter
from app.domain.shared.errors import ValidationError
from app.infrastructure.langgraph.nodes._actor import invoke_structured, reasoning_from, usage_from
from app.infrastructure.langgraph.schemas import WriteNextParagraph

logger = logging.getLogger(__name__)

# 段数硬上限(防模型永不 is_finished 的死循环)。真实文章通常 5-10 段,20 留足余量。
_MAX_PARAGRAPHS = 20


def _render_so_far(paragraphs: list[dict[str, Any]]) -> str:
    """把已生成段落渲染成回传给 LLM 的衔接上下文。

    含明确的 ``<written_paragraphs count="N">`` 标记,供 deterministic stand-in
    解析当前段序号(真实 LLM 直接读段落内容即可)。
    """
    lines = [f'<written_paragraphs count="{len(paragraphs)}">']
    for p in paragraphs:
        lines.append(f'段落 {p.get("ordinal")} ({p.get("paragraph_id")}): {p.get("content_md")}')
    lines.append("</written_paragraphs>")
    lines.append(
        f"请继续输出第 {len(paragraphs) + 1} 段(调用 WriteNextParagraph)。"
        "若全文已完整(结构齐备),在本次输出中将 is_finished 设为 true 终止。"
    )
    return "\n".join(lines)


def _merge_usage(usages: list[dict[str, Any] | None]) -> dict[str, int] | None:
    """累加多段 usage 成一个总 usage dict (FR-020)。"""
    clean = [u for u in usages if u]
    if not clean:
        return None
    return {
        "prompt_tokens": sum(int(u.get("prompt_tokens", 0)) for u in clean),
        "completion_tokens": sum(int(u.get("completion_tokens", 0)) for u in clean),
        "total_tokens": sum(int(u.get("total_tokens", 0)) for u in clean),
        "cached_tokens": sum(int(u.get("cached_tokens", 0)) for u in clean),
        "elapsed_ms": sum(int(u.get("elapsed_ms", 0)) for u in clean),
    }


async def react_generate_paragraphs(
    *,
    provider: Any,
    adapter: ProviderAdapter | None,
    messages: list,
    tool_name: str,
    system_prompt: str | None,
    run_id: uuid.UUID,
    task_id: uuid.UUID,
    node_name: str,
    prior_ids: list[str] | None = None,
    log_extra: dict[str, Any] | None = None,
    emit_paragraph: Any = None,
) -> tuple[list[dict[str, Any]], AIMessage, dict[str, int] | None]:
    """ReAct 分段循环。返回 ``(paragraphs, 聚合AIMessage, 合并usage)``。

    ``tool_name`` 是聚合 AIMessage 伪装的 tool 名 (``DraftArticle`` /
    ``RewriteArticle``),使其与一次性输出路径形状一致——ToolNode 按 name dispatch
    retrieval_queries, reflect 读 messages 上下文,都与 once 路径无差异。
    ``prior_ids`` 用于 rewrite 按 ordinal 对齐上一版 paragraph_id (FR-011)。
    ``emit_paragraph`` 可选 async 回调 (段就绪时触发, Phase 3 接 PARAGRAPH_STREAMED)。
    """
    base_messages = list(messages)
    paragraphs: list[dict[str, Any]] = []
    retrieval_queries: list[str] = []
    usages: list[dict[str, int] | None] = []
    reasonings: list[str] = []

    for i in range(_MAX_PARAGRAPHS):
        convo = list(base_messages)
        if paragraphs:
            convo.append(HumanMessage(content=_render_so_far(paragraphs)))
        parsed, ai = await invoke_structured(
            provider, WriteNextParagraph, convo,
            tool_name="WriteNextParagraph",
            system_prompt=system_prompt,
            run_id=run_id,
            node_name=node_name,
            log_extra=log_extra,
            adapter=adapter,
            task_id=task_id,
        )
        assert isinstance(parsed, WriteNextParagraph)

        para = parsed.paragraph.model_dump()
        # id 对齐: rewrite 按 prior_ids 顺序取 (FR-011); draft 用模型给的或 p{i+1}
        para_id = (
            prior_ids[i]
            if prior_ids and i < len(prior_ids) and prior_ids[i]
            else (para.get("paragraph_id") or f"p{i + 1}")
        )
        para["paragraph_id"] = para_id
        para["ordinal"] = i + 1
        paragraphs.append(para)
        retrieval_queries.extend(parsed.retrieval_queries or [])
        usages.append(usage_from(ai))
        r = reasoning_from(ai)
        if r:
            reasonings.append(r)

        if emit_paragraph is not None:
            try:
                await emit_paragraph(para)
            except Exception as exc:  # noqa: BLE001 — emit 失败不阻断生成
                logger.warning("react: emit_paragraph failed: %s", exc)

        if parsed.is_finished:
            break

    if not paragraphs:
        raise ValidationError(f"{tool_name}: react loop produced no paragraphs")

    logger.info(
        "react: %s produced %d paragraphs (run=%s)", node_name, len(paragraphs), run_id,
    )

    # 聚合 AIMessage: 伪装成 DraftArticle/RewriteArticle tool_call,使下游
    # (ToolNode retrieval dispatch + reflect 上下文)与一次性路径完全一致。
    agg_payload: dict[str, Any] = {
        "paragraphs": paragraphs,
        "retrieval_queries": retrieval_queries,
    }
    merged_usage = _merge_usage(usages)
    call_id = "react_" + uuid.uuid4().hex[:16]
    agg_ai = AIMessage(
        content="",
        tool_calls=[{"name": tool_name, "args": agg_payload, "id": call_id}],
        usage_metadata=(
            {
                "input_tokens": merged_usage["prompt_tokens"],
                "output_tokens": merged_usage["completion_tokens"],
                "total_tokens": merged_usage["total_tokens"],
            }
            if merged_usage
            else None
        ),
    )
    if reasonings:
        agg_ai.additional_kwargs["reasoning_content"] = "\n---\n".join(reasonings)
    if merged_usage:
        setattr(agg_ai, "_craftink_elapsed_ms", merged_usage["elapsed_ms"])

    return paragraphs, agg_ai, merged_usage


__all__ = ["react_generate_paragraphs"]
