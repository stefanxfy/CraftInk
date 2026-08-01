"""Prune superseded article bodies from the messages channel (优化点 4).

The messages channel is append-only, so once a draft/rewrite is superseded
by a newer version, the OLD article body (``DraftArticle`` /
``RewriteArticle`` tool_call args, ~21k chars each) keeps riding along in
every subsequent actor's context — pure overhead for reflect/rewrite, which
only need the LATEST version + all critiques.

``prune_old_article_bodies`` is a **pure filter** applied AFTER an actor
reads ``state[K_MESSAGES]`` and BEFORE it hands the list to
``invoke_structured`` / ``react_generate_paragraphs``. It does NOT mutate
state, so checkpoint (PostgresSaver keeps the full history), WS events,
paragraph streaming, and the router's ``MAX_TOTAL_QUERIES`` budget (which
reads full state) are all unaffected.

Critiques (``CritiqueDraft`` pairs) are always preserved — reflector needs
them to check "did we re-introduce a prior issue", and they are small
(~1.5k). See ``docs/llm-token-usage-diagnosis`` 优化点 4.
"""
from __future__ import annotations

from langchain_core.messages import AIMessage, BaseMessage, ToolMessage

# Tool names whose ``tool_call.args`` carry a full article body.
_ARTICLE_TOOLS = frozenset({"DraftArticle", "RewriteArticle"})


def _article_tool_name(ai: AIMessage) -> str | None:
    """Return the article-body tool name (DraftArticle/RewriteArticle) if this
    AIMessage carries one, else None. ``tool_calls`` entries are langchain
    TypedDicts (``{name, args, id}``), so dict access works."""
    tcs = getattr(ai, "tool_calls", None) or []
    if not tcs:
        return None
    name = tcs[0].get("name")
    return name if name in _ARTICLE_TOOLS else None


def prune_old_article_bodies(
    messages: list[BaseMessage], *, keep_last: int = 1
) -> list[BaseMessage]:
    """Drop superseded article bodies; keep the latest version + all critiques.

    Keeps the last ``keep_last`` Draft/Rewrite AIMessages (together with their
    paired ToolMessage), drops every earlier Draft/Rewrite pair. All
    CritiqueDraft pairs and non-article messages (e.g. the ``<kb>`` Human) are
    preserved verbatim. Pairs are removed TOGETHER so every remaining
    AIMessage tool_call still has its matching ToolMessage — OpenAI's protocol
    rejects a turn whose tool_calls lack a tool result (and vice versa).

    No-op when there are fewer article versions than ``keep_last`` (e.g. the
    first draft, which has no prior versions).
    """
    article_idx = [
        i
        for i, m in enumerate(messages)
        if isinstance(m, AIMessage) and _article_tool_name(m)
    ]
    if keep_last >= len(article_idx):
        # Nothing to prune (fewer article versions than we want to keep).
        return list(messages)

    # Indices of the superseded article AIMessages (all but the last keep_last).
    drop_ai = set(article_idx[: len(article_idx) - keep_last])

    # For each dropped article AIMessage, also drop its paired ToolMessage
    # (the immediately-following message, matched by tool_call_id — the graph
    # topology draft→execute_tools→reflect… guarantees they are adjacent).
    drop: set[int] = set()
    for i in drop_ai:
        drop.add(i)
        ai = messages[i]
        tc_id = ai.tool_calls[0].get("id") if ai.tool_calls else None
        if i + 1 < len(messages) and isinstance(messages[i + 1], ToolMessage):
            tm = messages[i + 1]
            if tc_id is None or tm.tool_call_id == tc_id:
                drop.add(i + 1)

    return [m for idx, m in enumerate(messages) if idx not in drop]


__all__ = ["prune_old_article_bodies"]
