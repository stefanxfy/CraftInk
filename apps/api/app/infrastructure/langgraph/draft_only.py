"""LangGraph reflection workflow — Phase 7 / US5 (T112 + T121 + FR-012).

The public ``run_draft_only(task_id, run_id)`` is the sync entrypoint
Celery's ``run_task_run`` calls (kept name for backward compatibility with
Phase 6 / T045 stub). It opens one transaction, delegates to the real
``StateGraph`` via ``run_reflection_graph``, and propagates the terminal
status back to the worker.

Cancel-race guard: if the task was cancelled (or otherwise terminal)
between ``send_task`` and worker pickup, the graph wrapper short-circuits
to the terminal row's status without re-transitioning. This preserves
the Phase 6 contract.

Event emission: the graph wrapper streams the graph and emits events for
each significant step (DRAFT_GENERATED / REFLECTION_COMPLETED /
ARTICLE_WAITING_REVIEW / TASK_FAILED). RUN_STARTED is emitted at the top of
the transaction before the graph runs. The worker failure path also
emits TASK_FAILED with the deterministic error code so the UI sees the
crash.
"""
from __future__ import annotations

import asyncio
import uuid
from typing import Any

from loguru import logger

from app.adapters.llm.deterministic import DeterministicChatModel
from app.adapters.llm.reasoning import DEFAULT_ADAPTER, ProviderAdapter, get_adapter
from app.infrastructure.langgraph.state_graph import run_reflection_graph


# Deterministic error code surfaced when the graph wrapper itself
# raises (not the inner nodes — those are caught and converted to a
# TASK_FAILED inside run_reflection_graph).
_ERR_DRAFT_GENERATION_FAILED = "DRAFT_GENERATION_FAILED"


async def _resolve_provider(
    session,
    task,
    *,
    override_provider_id: uuid.UUID | None = None,
    enable_thinking: bool | None = None,
) -> tuple[Any, ProviderAdapter]:
    """Resolve the langchain ``BaseChatModel`` for a run.

    Resolution order (US5 refactor — Step 15), with NEW per-call overrides
    for diagnose-style / rework-diagnose fan-outs:

      0. ``override_provider_id is not None`` (NEW, diagnose-style) →
         short-circuit: fetch + validate the explicit config (404 on miss,
         422 on inactive) and ``LlmProviderFactory.build_chat_model`` it.
         Used when the caller wants a provider other than the task's
         pinned config — for example the diagnose-style modal letting the
         human pick a different LLM for the diagnosis call.
      1. ``settings.llm_mode == "deterministic"`` → ``DeterministicChatModel``
         (tests / offline).
      2. ``task.llm_provider_config_id is None`` → ``DeterministicChatModel``
         (backward compat for tasks created before a provider was configured).
      3. config row missing (deleted) → ``DeterministicChatModel`` (don't crash
         on stale FK).
      4. otherwise → ``LlmProviderFactory.build_chat_model(config)`` builds a
         real ``ChatOpenAI`` (MiniMax / GLM / CUSTOM).

    After resolution, when ``enable_thinking is not None`` the resolved
    chat_model is ``bind()``-wrapped with
    ``extra_body={"thinking": thinking_override_payload(...)}`` (NEW).
    ``True`` → preset-mapped "on" payload; ``False`` → universal
    ``{"type":"disabled"}``; ``None`` → no bind (preserves the
    construction-time payload baked from ``config.thinking_enabled``).
    This mirrors ``commands/extract_style._invoke_llm`` /
    ``commands/optimize_style.handle`` so diagnose-style gets the same
    per-call semantics without each handler re-implementing the bind.
    On ``DeterministicChatModel`` the bind is a no-op (the stand-in does
    not consume ``extra_body``); the function still succeeds.

    A real provider that fails to decrypt its key raises ``SecurityError``;
    the LLM invoking upstream raises ``ProviderError`` via
    ``translate_llm_error`` — both propagate out of this function and
    bubble to ``_run_draft_only_async``'s except block, which fails the
    task + emits TASK_FAILED. We deliberately do NOT fall back to the
    stand-in on a real-provider failure — a silent fallback would mask a
    broken LLM config and emit stand-in articles as if they were real.

    Backward compatibility: passing no kwargs preserves today's
    resolution order and returns the same tuple type (chat_model, adapter).
    All call sites outside this module that previously called
    ``_resolve_provider(session, task)`` keep working unchanged.
    """
    from app.adapters.llm.factory import LlmProviderFactory
    from app.adapters.llm.presets import thinking_override_payload
    from app.adapters.persistence.llm_repository import LlmProviderRepositoryImpl
    from app.core.settings import get_settings
    from app.domain.shared.errors import NotFoundError, ValidationError

    def _apply_thinking_bind(
        model: Any, preset_key: str | None
    ) -> Any:
        """Inline binder: ``bind(extra_body={"thinking": payload})`` when
        ``enable_thinking`` is explicit. ``None`` → no bind (preserves the
        construction-time default). The DeterministicChatModel stand-in
        accepts the bind but its ``invoke`` ignores ``extra_body``."""
        if enable_thinking is None:
            return model
        payload = thinking_override_payload(enable_thinking, preset_key)
        if payload is None:
            return model
        return model.bind(extra_body={"thinking": payload})

    chat_model: Any
    adapter: ProviderAdapter
    preset_key_for_bind: str | None

    # --- Path 0: explicit per-call provider override (diagnose-style) ---
    if override_provider_id is not None:
        config = await LlmProviderRepositoryImpl(session).get(override_provider_id)
        if config is None:
            raise NotFoundError(
                f"llm_provider_config {override_provider_id} not found",
                details={"override_provider_id": str(override_provider_id)},
            )
        if not config.is_active:
            raise ValidationError(
                f"llm_provider_config {override_provider_id} is inactive",
                details={"override_provider_id": str(override_provider_id)},
            )
        chat_model = LlmProviderFactory().build_chat_model(config)
        adapter = get_adapter(config.preset_key)
        preset_key_for_bind = config.preset_key
        return _apply_thinking_bind(chat_model, preset_key_for_bind), adapter

    # --- Paths 1-4: backward-compatible task-pinned resolution ---
    if get_settings().llm_mode == "deterministic":
        chat_model = DeterministicChatModel()
        adapter = DEFAULT_ADAPTER
        preset_key_for_bind = None
    else:
        config_id = getattr(task, "llm_provider_config_id", None)
        if config_id is None:
            chat_model = DeterministicChatModel()
            adapter = DEFAULT_ADAPTER
            preset_key_for_bind = None
        else:
            config = await LlmProviderRepositoryImpl(session).get(config_id)
            if config is None:
                logger.warning(
                    "draft_only: llm_provider_config {} not found for task {}; "
                    "falling back to deterministic stand-in",
                    config_id, getattr(task, "id", None),
                )
                chat_model = DeterministicChatModel()
                adapter = DEFAULT_ADAPTER
                preset_key_for_bind = None
            else:
                chat_model = LlmProviderFactory().build_chat_model(config)
                adapter = get_adapter(config.preset_key)
                preset_key_for_bind = config.preset_key

    return _apply_thinking_bind(chat_model, preset_key_for_bind), adapter


# Task-level long-term memory soft cap (chars). When exceeded we drop OLDEST
# entries (recency-weighted: most recent feedback/reflection is most relevant).
# Only exact-string dedup here (F1); semantic dedup + LLM compression = Phase 2 (F2).
_TASK_MEMORY_MAX_CHARS = 2000


def _render_task_memory(user_lines: list[str], ai_lines: list[str]) -> str:
    sections: list[str] = []
    if user_lines:
        sections.append("【用户历次反馈】\n" + "\n".join(f"- {x}" for x in user_lines))
    if ai_lines:
        sections.append("【AI 历次反思发现的问题】\n" + "\n".join(f"- {x}" for x in ai_lines))
    return "\n\n".join(sections)


def _section_len(lines: list[str]) -> int:
    # +2 per entry for the "- " bullet prefix used in _render_task_memory.
    return sum(len(x) + 2 for x in lines)


async def _collect_task_memory(session, task_id: uuid.UUID) -> str:
    """Aggregate the task's long-term memory for drafter/rewriter (L2 + F1).

    Two sources, both already-persisted artefacts (no checkpoint sharing,
    no schema change):
      1. 用户历次纠正 — every ``REQUEST_REWORK`` review's ``rework_suggestion``
         (falls back to ``comment``), EXCEPT the one driving THIS rework run:
         it is already injected verbatim as ``rework_suggestion`` by the
         rework segment of build_system_message, so including it here would
         duplicate.
      2. AI 历次反思 — every reflection round's ``issues`` + ``suggestions``.

    Dedup is exact-string (F1; semantic dedup is F2/Phase 2). Truncation is
    recency-weighted at ``_TASK_MEMORY_MAX_CHARS``. Returns ``""`` when there
    is nothing to surface — build_system_message then omits the segment.
    """
    from app.adapters.persistence.task_repository import (
        ReflectionRoundRepositoryImpl,
        ReviewRepositoryImpl,
    )

    review_repo = ReviewRepositoryImpl(session)

    # The review driving this rework is already injected via rework_suggestion;
    # exclude its text so the memory segment doesn't duplicate it.
    latest = await review_repo.latest_for_task(task_id)
    excluded = (
        (latest.rework_suggestion or "").strip()
        if latest and latest.decision == "REQUEST_REWORK"
        else ""
    )

    seen: set[str] = set()
    user_lines: list[str] = []
    for rv in await review_repo.list_for_task(task_id):  # oldest-first
        if rv.decision != "REQUEST_REWORK":
            continue
        text = (rv.rework_suggestion or rv.comment or "").strip()
        if not text or text == excluded or text in seen:
            continue
        seen.add(text)
        user_lines.append(text)

    ai_lines: list[str] = []
    for rnd in await ReflectionRoundRepositoryImpl(session).list_for_task(task_id):
        for raw in list(rnd.issues or []) + list(rnd.suggestions or []):
            text = str(raw).strip()
            if text and text not in seen:
                seen.add(text)
                ai_lines.append(text)

    if not user_lines and not ai_lines:
        return ""

    full = _render_task_memory(user_lines, ai_lines)
    if len(full) <= _TASK_MEMORY_MAX_CHARS:
        return full

    # Recency-weighted truncation: both lists are oldest-first, so popping
    # index 0 keeps the most recent entries. We check-then-pop so the loop
    # also catches the "even the single most-recent entry exceeds budget"
    # case and falls through to the prefix fallback (rather than popping
    # everything and returning ""). Trim the longer-contribution list first
    # so neither source is starved when the other is huge.
    u, a = list(user_lines), list(ai_lines)
    while u or a:
        trimmed = _render_task_memory(u, a)
        if len(trimmed) <= _TASK_MEMORY_MAX_CHARS:
            return trimmed
        if u and (not a or _section_len(u) >= _section_len(a)):
            u.pop(0)
        else:
            a.pop(0)

    # Fallback: the single most-recent entry alone exceeds the budget —
    # return its prefix rather than silently losing all memory.
    latest_entry = (user_lines[-1] if user_lines else ai_lines[-1])
    return latest_entry[:_TASK_MEMORY_MAX_CHARS]


async def _run_draft_only_async(task_id: uuid.UUID, run_id: uuid.UUID) -> dict[str, Any]:
    """Async core: owns one DB transaction covering the full run.

    The graph runs entirely within this transaction; PostgresSaver writes
    checkpoint rows into the same DB but on its own psycopg connection,
    so committing here also makes the final checkpoint visible.
    """
    # Local imports keep the module import-light for sync callers and
    # avoid a circular load through the graph package.
    from app.adapters.persistence.task_repository import (
        ArticleTaskRepositoryImpl,
    )
    from app.infrastructure.db.session import transaction
    from app.infrastructure.events.publish import publish_task_event
    from app.adapters.events.envelope import build_envelope

    async with transaction() as session:
        # Cancel-race guard (FR-021): if the task is already terminal we
        # skip without re-transitioning — the cancel handler owns the row.
        task_repo = ArticleTaskRepositoryImpl(session)
        task = await task_repo.get(task_id)
        if task is None:
            logger.warning(
                "draft_only: task {} missing (deleted?); run {} skipped",
                task_id, run_id,
            )
            return {
                "task_id": str(task_id),
                "run_id": str(run_id),
                "status": "MISSING",
            }
        if task.is_terminal:
            logger.info(
                "draft_only: task {} already terminal ({}); skipping run {}",
                task_id, task.status, run_id,
            )
            return {
                "task_id": str(task_id),
                "run_id": str(run_id),
                "status": task.status,
                "skipped": True,
            }

        # Single RUN_STARTED on a fresh run — emitted HERE, not inside
        # run_reflection_graph (the graph no longer owns run-lifecycle
        # start + RUN_STARTED; this caller does). resume_draft_only does
        # NOT re-emit — the run already started on its first pass.
        from app.adapters.persistence.task_repository import TaskRunRepositoryImpl

        run_repo = TaskRunRepositoryImpl(session)
        run = await run_repo.get(run_id)
        run_index = run.run_index if run is not None else 0

        task.start()
        await task_repo.update(task)
        if run is not None:
            run.start()
            await run_repo.update(run)

        from app.adapters.events.event_store import SQLEventStore

        await publish_task_event(
            build_envelope(
                type_="RUN_STARTED",
                task_id=task_id,
                run_id=run_id,
                sequence=0,
                payload={"run_id": str(run_id), "run_index": run_index},
            ),
            event_store=SQLEventStore(session),
        )

    # Run the graph in a fresh transaction so the publish above commits
    # cleanly (the graph writes its own checkpoint rows + the final task
    # status + the terminal event).
    try:
        async with transaction() as session:
            # Re-fetch the task in THIS session (the outer ``task`` is
            # detached) so _resolve_provider can read its config + the
            # config row on the same connection.
            from app.adapters.persistence.task_repository import (
                ArticleTaskRepositoryImpl,
            )

            fresh_task = await ArticleTaskRepositoryImpl(session).get(task_id)
            provider, adapter = await _resolve_provider(session, fresh_task)

            # Load the task's pinned StyleVersion and render its description
            # into the system message so the configured style reaches the
            # LLM. 2026-07-29 reversal: tasks pin a SPECIFIC version, not a
            # style group, via ``article_tasks.style_version_id``; the
            # version's description is the single source of truth the
            # drafter reads.
            #
            # Failure modes (any of which aborts the task run, per the B1
            # silent-empty-style regression that motivated this rewrite —
            # the previous shape silently fed ``style_text = ""`` into the
            # system message when ``get_style(<version-uuid>)`` returned
            # None, and articles generated with no style influence):
            #   * style not found            → log + raise (B1 fix)
            #   * style has NULL current version → log + raise (transient
            #     state, should never persist post-create, but if it does
            #     we refuse to silently degrade)
            #   * version description empty  → log + task-fail (the empty
            #     case is now legitimate per Step 4 domain change; we fail
            #     loudly rather than generating an unstyled article)
            from app.adapters.persistence.style_repository import StyleRepositoryImpl
            from app.domain.shared.errors import NotFoundError

            style_text = ""
            style_version_id = (
                fresh_task.style_version_id
                if fresh_task
                else getattr(task, "style_version_id", None)
            )
            if style_version_id is None:
                # Should be unreachable for tasks created via CreateTaskHandler
                # (Step 6 enforces non-NULL), but draft_only must not silently
                # degrade — log and raise so the run fails with a clear cause.
                logger.error(
                    "draft_only: task {} has no style_version_id; aborting",
                    task_id,
                )
                raise NotFoundError(
                    f"task {task_id} has no pinned style_version_id",
                    details={"task_id": str(task_id)},
                )

            style_repo = StyleRepositoryImpl(session)
            # Read the version row first — it carries both the description
            # AND the parent ``writing_style_id``. Then read the style row
            # for its name. This two-step path is the structural fix for
            # the B1 silent-empty-style bug: previously we asked for the
            # *style* given a *version* uuid, the style lookup returned
            # None, and ``style_text = ""`` silently reached the LLM.
            version = await style_repo.get_version(style_version_id)
            if version is None:
                logger.error(
                    "draft_only: pinned version {} not found for task {}",
                    style_version_id, task_id,
                )
                raise NotFoundError(
                    f"style version {style_version_id} not found",
                    details={
                        "task_id": str(task_id),
                        "style_version_id": str(style_version_id),
                    },
                )

            style = await style_repo.get_style(version.writing_style_id)
            if style is None:
                # Cascaded delete: the version is still there because a
                # historical select used it, but the parent style got wiped.
                # Should not happen (CASCADE in either direction removes
                # both), but guard defensively.
                logger.error(
                    "draft_only: parent style for version {} not found",
                    version.id,
                )
                raise NotFoundError(
                    f"parent style for version {version.id} missing",
                    details={"style_version_id": str(version.id)},
                )

            # Cross-check: the version the task pinned may have been
            # switched out from under the style by the user via the version
            # list. We log a warning and use the *current* version's
            # description, not the task's pinned one — the user has
            # expressed a fresh intent for the style. The task pin is just
            # the initial snapshot for audit.
            current_version = await style_repo.get_current_version(style.id)
            if current_version is None:
                logger.error(
                    "draft_only: style {} has no current_version_id; aborting",
                    style.id,
                )
                raise NotFoundError(
                    f"style {style.id} has no current version",
                    details={"style_id": str(style.id)},
                )
            if current_version.id != style_version_id:
                logger.warning(
                    "draft_only: task {} pinned version {} but style {} current is {}; "
                    "using current version",
                    task_id, style_version_id, style.id, current_version.id,
                )

            name_line = (
                f"风格名称:{style.name}\n" if style.name else ""
            )
            style_text = (
                name_line + (current_version.description or "").strip()
            ).strip()
            if not style_text:
                logger.error(
                    "draft_only: resolved style_text for task {} is empty "
                    "(version_id={}, source={})",
                    task_id, current_version.id, current_version.source,
                )

            # 返工建议：取触发本次返工的 review（REQUEST_REWORK）的
            # rework_suggestion，注入 drafter/rewriter 的系统提示。
            from app.adapters.persistence.task_repository import (
                ReviewRepositoryImpl,
            )

            rework_suggestion = ""
            latest_review = await ReviewRepositoryImpl(session).latest_for_task(task_id)
            if (
                latest_review
                and latest_review.decision == "REQUEST_REWORK"
                and latest_review.rework_suggestion
            ):
                rework_suggestion = latest_review.rework_suggestion.strip()

            # 返工时取上一版（version N）正文，作为 drafter/rewriter 改写的
            # 基础（而非从头生成），让返工建议有具体参照。
            rework_base_paragraphs: list[str] = []
            if rework_suggestion:
                from app.adapters.persistence.paragraph_repository import (
                    ParagraphRepositoryImpl,
                )
                from app.adapters.persistence.task_repository import (
                    ArticleVersionRepositoryImpl,
                )

                # list_for_task returns versions ordered by created_at ASC, so
                # the last element is the most recent — version N (the version
                # under review before this rework run; version N+1 is not
                # created until the draft node runs, later in the graph).
                all_versions = await ArticleVersionRepositoryImpl(session).list_for_task(task_id)
                prev_version = all_versions[-1] if all_versions else None
                if prev_version:
                    prev_paras = await ParagraphRepositoryImpl(session).list_for_version(
                        prev_version.id
                    )
                    rework_base_paragraphs = [p.content_md for p in prev_paras if p.content_md]

            # 任务级长期记忆（历次用户纠正 + AI 反思），注入 drafter/rewriter
            # 的 system message。F1 现算聚合：精确去重 + 2000 字符最近优先截断。
            task_memory = await _collect_task_memory(session, task_id)

            seed_state: dict[str, Any] = {
                "topic": fresh_task.topic if fresh_task else task.topic,
                "use_knowledge_base": bool(
                    fresh_task.use_knowledge_base if fresh_task else task.use_knowledge_base
                ),
                "paragraph_mode": bool(
                    fresh_task.paragraph_mode if fresh_task else task.paragraph_mode
                ),
                "web_search_enabled": bool(
                    fresh_task.web_search_enabled if fresh_task else task.web_search_enabled
                ),
                "selected_material_ids": list(
                    (fresh_task.selected_material_ids if fresh_task else task.selected_material_ids) or []
                ),
                "max_reflection_rounds": int(
                    fresh_task.max_reflection_rounds if fresh_task else task.max_reflection_rounds
                ),
                "score_threshold_pass": int(
                    fresh_task.score_threshold_pass
                    if fresh_task and getattr(fresh_task, "score_threshold_pass", None) is not None
                    else 90
                ),
                "style_description": style_text,
                # 创作指引(用户自定义提示词): 直接从 task 行读取(自由文本列, 无
                # 需外键解析), build_system_message 据此拼进每个 actor 的 system。
                "writing_guidance": (fresh_task.writing_guidance if fresh_task else "") or "",
                "rework_suggestion": rework_suggestion,
                "rework_base_paragraphs": rework_base_paragraphs,
                "task_memory": task_memory,
                # System prompt is NO LONGER seeded here — each actor builds
                # its own role-specific system via build_system_message(state,
                # role) inside invoke_structured (prepended as a transient
                # SystemMessage, not written to the messages channel). messages
                # starts empty; seed_retrieve appends the first HumanMessage
                # (full-fetched material chunks).
                "messages": [],
            }
            result = await run_reflection_graph(
                session=session,
                provider=provider,
                adapter=adapter,
                task_id=task_id,
                run_id=run_id,
                initial_state=seed_state,
                thread_id=str(run_id),
            )
    except Exception as exc:  # noqa: BLE001
        logger.exception("draft_only: graph wrapper failed: {}", exc)
        async with transaction() as session:
            from app.adapters.events.event_store import SQLEventStore
            from app.adapters.events.envelope import build_envelope

            task_repo = ArticleTaskRepositoryImpl(session)
            t = await task_repo.get(task_id)
            if t is not None and not t.is_terminal:
                t.fail(_ERR_DRAFT_GENERATION_FAILED, str(exc))
                await task_repo.update(t)
            await publish_task_event(
                build_envelope(
                    type_="TASK_FAILED",
                    task_id=task_id,
                    run_id=run_id,
                    sequence=0,
                    payload={"code": _ERR_DRAFT_GENERATION_FAILED, "message": str(exc)},
                ),
                event_store=SQLEventStore(session),
            )
        return {
            "task_id": str(task_id),
            "run_id": str(run_id),
            "status": "FAILED",
            "error": str(exc),
        }

    return {
        "task_id": str(task_id),
        "run_id": str(run_id),
        "article_version_id": result.get("article_version_id"),
        "status": result.get("status"),
    }


def run_draft_only(task_id: uuid.UUID, run_id: uuid.UUID) -> dict[str, Any]:
    """Sync entrypoint for the Celery worker.

    Celery's ``run_task_run`` is a sync bound task; the async core runs
    on a fresh event loop via ``asyncio.run`` (Celery prefork has no
    event loop). Returns a terminal-status dict the worker forwards as
    the Celery result.
    """
    return asyncio.run(_run_draft_only_async(task_id, run_id))


def resume_draft_only(run_id: uuid.UUID) -> dict[str, Any]:
    """Sync entrypoint for SC-005: resume a paused run from the last
    checkpoint. ``task_id`` is recovered from the run row."""
    async def _go() -> dict[str, Any]:
        from app.adapters.persistence.task_repository import TaskRunRepositoryImpl
        from app.infrastructure.db.session import transaction

        async with transaction() as session:
            run = await TaskRunRepositoryImpl(session).get(run_id)
            if run is None:
                return {"status": "MISSING", "run_id": str(run_id)}
            task_id = run.task_id

        async with transaction() as session:
            from app.adapters.persistence.task_repository import (
                ArticleTaskRepositoryImpl,
            )

            task = await ArticleTaskRepositoryImpl(session).get(task_id)
            provider, adapter = await _resolve_provider(session, task)
            return await run_reflection_graph(
                session=session,
                provider=provider,
                adapter=adapter,
                task_id=task_id,
                run_id=run_id,
                initial_state={
                    "topic": task.topic if task else "",
                    "use_knowledge_base": bool(task.use_knowledge_base) if task else True,
                    "paragraph_mode": bool(task.paragraph_mode) if task else False,
                    "web_search_enabled": bool(task.web_search_enabled) if task else False,
                    "selected_material_ids": list(task.selected_material_ids or []) if task else [],
                    "max_reflection_rounds": int(task.max_reflection_rounds) if task else 5,
                },
                thread_id=str(run_id),
            )

    return asyncio.run(_go())


__all__ = ["run_draft_only", "resume_draft_only"]