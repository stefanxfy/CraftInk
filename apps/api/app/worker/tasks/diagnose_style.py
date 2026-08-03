"""diagnose_style_run — Celery task driving one style diagnosis (self-evolving).

Fan-out target of ``RequestReworkHandler`` when the human checks
「诊断并进化写作风格」 on a rework. Assembles the diagnosis inputs (rework
suggestion + human-selected paragraphs + current style description + evolution
memory), runs ``DiagnoseStyleHandler``, and persists a PENDING
``StyleEvolutionProposal`` — with a dormant ``source='AI'`` candidate version
when ``root_cause=STYLE``.

Invariants (design §11):

  * **Never flips ``current_version``** — the human gate (P4) does that. The
    candidate is created with ``set_as_current=False``.
  * **Never raises out of the task** — the rework already succeeded; a
    diagnosis failure degrades to a ``PARSE_FAILED`` proposal so the human
    always sees something reviewable.
  * **Does not block the rework run** — separate Celery task + transaction.

Sync entrypoint mirrors ``run_task_run``: Celery prefork has no event loop, so
the async core runs via ``asyncio.run``. Tests call ``_run_diagnose`` directly
(they already have a loop).
"""
from __future__ import annotations

import asyncio
import json
import uuid
from typing import Any

from loguru import logger

from app.infrastructure.celery.app import celery_app


async def _publish_diagnosis_completed(
    *,
    task_id: uuid.UUID,
    style_id: uuid.UUID,
    proposal_id: uuid.UUID,
    root_cause: str,
    proposed_version_id: uuid.UUID | None,
    triggered_by_version_id: uuid.UUID,
) -> bool:
    """Fan out ``STYLE_DIAGNOSIS_COMPLETED`` after the proposal transaction
    commits. Run in a SECOND short transaction so the WS frame never leaves
    the process before the row is visible to subsequent reads — see the scar
    in ``event_bridge.ts:90-92`` (transient refetch-before-commit race that
    produced the original symptom). Best-effort: a publish failure logs
    ``warning`` and returns False; the proposal row is already committed, so
    the human can still see it by re-navigating. This preserves the task's
    docstring invariant 「Never raises out of the task」.
    """
    from app.adapters.events.envelope import build_envelope
    from app.adapters.events.event_store import SQLEventStore
    from app.infrastructure.db.session import transaction
    from app.infrastructure.events.publish import publish_task_event

    try:
        async with transaction() as session:
            await publish_task_event(
                build_envelope(
                    type_="STYLE_DIAGNOSIS_COMPLETED",
                    task_id=task_id,
                    run_id=None,  # diagnose is not part of any ArticleRun
                    sequence=0,  # overridden by EventStore.append
                    payload={
                        "style_id": str(style_id),
                        "proposal_id": str(proposal_id),
                        "root_cause": root_cause,
                        "proposed_version_id": (
                            str(proposed_version_id) if proposed_version_id else None
                        ),
                        "status": "PENDING",
                        "triggered_by_version_id": str(triggered_by_version_id),
                    },
                ),
                event_store=SQLEventStore(session),
            )
        return True
    except Exception as exc:  # noqa: BLE001
        logger.warning(
            "diagnose_style: publish STYLE_DIAGNOSIS_COMPLETED "
            "failed task={} proposal={}: {}",
            task_id, proposal_id, exc,
        )
        return False


@celery_app.task(
    name="app.worker.tasks.diagnose_style.diagnose_style_run",
    bind=True,
    max_retries=0,
)
def diagnose_style_run(
    self,
    task_id: str,
    version_id: str,
    paragraph_ids_json: str,
    provider_id_json: str = "null",
    enable_thinking_json: str = "null",
    base_version_id_json: str = "null",
) -> dict[str, Any]:
    """Execute one style diagnosis end-to-end.

    Args:
        task_id: ArticleTask UUID string (the reworked task).
        version_id: ArticleVersion UUID string (the reworked body — evidence).
        paragraph_ids_json: JSON list of human-selected paragraph anchors, or
            "" / "null" for full text.
        provider_id_json: JSON string — either ``"<uuid>"`` (force a
            specific LLM provider for this diagnosis) or ``"null"`` /
            empty string (use the task's pinned provider, preserving
            today's behaviour). Added in US5 self-evolving style so the
            human can route a diagnosis through a different LLM than the
            one used to draft.
        enable_thinking_json: JSON string — ``"true"`` / ``"false"`` for
            explicit on/off per-call override of the provider's default
            ``thinking`` payload, or ``"null"`` / empty string (keep the
            construction-time default). Tri-state contract mirrors
            ``apps/api/app/adapters/llm/presets.thinking_override_payload``.
        base_version_id_json: JSON string — ``"<uuid>"`` (the
            WritingStyleVersion whose description is the diagnosis
            BASELINE; AC-14) or ``"null"`` / empty (fall back to
            ``task.style_version_id`` = today's behaviour). TRAILING arg
            so in-flight 5-arg Celery messages keep working.

    Returns:
        Dict with terminal status + root_cause + proposal_id.
    """
    logger.info(
        "diagnose_style_run start task={} version={} provider_override={} "
        "thinking_override={} base_override={}",
        task_id, version_id, provider_id_json, enable_thinking_json,
        base_version_id_json,
    )
    try:
        return asyncio.run(
            _run_diagnose(
                task_id,
                version_id,
                paragraph_ids_json,
                provider_id_json,
                enable_thinking_json,
                base_version_id_json,
            )
        )
    except Exception as exc:  # noqa: BLE001
        logger.exception("diagnose_style_run failed: {}", exc)
        return {"task_id": task_id, "status": "FAILED", "error": str(exc)}


def _parse_optional_json_uuid(raw: str) -> uuid.UUID | None:
    """JSON-encode a UUID string into a real ``uuid.UUID`` or return ``None``.

    Accepts ``""`` / ``"null"`` / whitespace as ``None`` so callers can
    serialise an Optional field as ``json.dumps(None)`` and stay portable
    across Celery's JSON serializer. Anything else must be a JSON-string
    (quoted) per ``json.dumps("<uuid>")``; unquoted raw uuids are
    rejected here so we never silently default on a malformed payload.
    """
    if raw is None or not raw.strip() or raw.strip() == "null":
        return None
    value = json.loads(raw)
    if value is None:
        return None
    if not isinstance(value, str):
        raise ValueError(f"provider_id_json must be a uuid string or null; got {type(value).__name__}")
    return uuid.UUID(value)


def _parse_optional_json_bool(raw: str) -> bool | None:
    """JSON-encode a bool into a real ``bool`` or return ``None``.

    Accepts ``""`` / ``"null"`` as ``None`` (default-stands). Anything
    else must be a JSON-boolean (``true`` / ``false``) so we never
    silently coerce ``"True"`` (Python repr) or any other truthy string
    into an override the human did not actually request.
    """
    if raw is None or not raw.strip() or raw.strip() == "null":
        return None
    value = json.loads(raw)
    if value is None:
        return None
    if not isinstance(value, bool):
        raise ValueError(f"enable_thinking_json must be true/false or null; got {type(value).__name__}")
    return value


async def _run_diagnose(
    task_id: str,
    version_id: str,
    paragraph_ids_json: str,
    provider_id_json: str = "null",
    enable_thinking_json: str = "null",
    base_version_id_json: str = "null",
) -> dict[str, Any]:
    """Async core. Owns one transaction covering read-assemble-diagnose-persist."""
    from app.adapters.persistence.paragraph_repository import (
        ParagraphRepositoryImpl,
    )
    from app.adapters.persistence.style_repository import (
        StyleEvolutionProposalRepositoryImpl,
        StyleRepositoryImpl,
    )
    from app.adapters.persistence.task_repository import (
        ArticleTaskRepositoryImpl,
        ReviewRepositoryImpl,
    )
    from app.application.commands.diagnose_style import (
        DiagnoseStyleCommand,
        DiagnoseStyleHandler,
        DiagnoseStyleResult,
        _render_evolution_history,
    )
    from app.application.commands.style_versions import (
        CreateVersionCommand,
        CreateVersionHandler,
    )
    from app.application.style_version_validation import (
        resolve_diagnose_base_style_version,
    )
    from app.domain.style.evolution import (
        StyleEvolutionProposal,
        StyleEvolutionProposalCreatedEvent,
    )
    from app.infrastructure.db.session import transaction
    from app.infrastructure.langgraph.draft_only import _resolve_provider

    tid = uuid.UUID(task_id)
    vid = uuid.UUID(version_id)
    selected_ids: list[str] | None = (
        json.loads(paragraph_ids_json) if paragraph_ids_json else None
    )
    # US5 self-evolving — per-call provider + thinking override. Both are
    # Optional; empty/"null" → None → byte-identical pre-existing path
    # (task-pinned provider + construction-time default thinking).
    # Validation (404 on miss, 422 on inactive) lives in
    # ``_resolve_provider`` so the route handler raises the HTTP error
    # before fan-out, not the worker.
    override_provider_id = _parse_optional_json_uuid(provider_id_json)
    override_enable_thinking = _parse_optional_json_bool(enable_thinking_json)
    # AC-14 — optional baseline WritingStyleVersion override (the version
    # whose description feeds the diagnosis). ""/"null" → None → fall back
    # to ``task.style_version_id`` (byte-identical pre-existing behaviour).
    override_base_version_id = _parse_optional_json_uuid(base_version_id_json)

    async with transaction() as session:
        task = await ArticleTaskRepositoryImpl(session).get(tid)
        if task is None:
            return {"status": "FAILED", "error": "task not found"}

        style_repo = StyleRepositoryImpl(session)
        # AC-14 — resolve the diagnosis BASELINE: explicit human override
        # (already validated same-style by RequestReworkHandler before
        # fan-out) or the task's pin. The worker re-validates defensively
        # against delete / cross-style races (a version can vanish between
        # handler commit and worker execution, or a Celery message can be
        # hand-crafted); on ANY failure it early-returns FAILED — never
        # raises (task invariant) and never feeds a mismatched description
        # to the LLM. Mirrors the existing "task not found" early-return.
        base_style_version, reason = await resolve_diagnose_base_style_version(
            style_repo,
            pinned_version_id=task.style_version_id,
            requested_version_id=override_base_version_id,
        )
        if reason is not None:
            logger.warning(
                "diagnose_style: baseline version unavailable task={} reason={}",
                tid, reason,
            )
            return {
                "status": "FAILED",
                "error": f"baseline style version unavailable: {reason}",
            }
        # ``style_version`` is the resolved baseline — its ``description`` is
        # what the drafter's output is diagnosed against, and its id is the
        # audit snapshot recorded on the proposal.
        style_version = base_style_version
        effective_base_version_id = style_version.id
        style_id = style_version.writing_style_id
        style = await style_repo.get_style(style_id)
        style_name = style.name if style else ""

        # Rework suggestion — authoritative source is the Review table (NOT
        # the /rework body, which is an event-only orphan; see design §2.3).
        review = await ReviewRepositoryImpl(session).latest_for_task(tid)
        suggestion = ""
        review_id: uuid.UUID | None = None
        if review is not None:
            suggestion = (review.rework_suggestion or "").strip()
            review_id = review.id

        # Human-selected paragraphs (None/empty = full text).
        paras = await ParagraphRepositoryImpl(session).list_for_version(vid)
        if selected_ids:
            paras = [p for p in paras if p.paragraph_id in selected_ids]
        rejected_paragraphs = [
            {"paragraph_id": p.paragraph_id, "content_md": p.content_md}
            for p in paras
            if p.content_md
        ]

        # Evolution memory prefix (accepted directions + rejected directions).
        prop_repo = StyleEvolutionProposalRepositoryImpl(session)
        history = await prop_repo.recent_for_style(style_id)
        history_md = _render_evolution_history(history)

        # Provider + adapter — same resolution as the drafting pipeline so a
        # deterministic stand-in (tests) or the task's pinned provider (prod)
        # is used uniformly. Per-call override kwargs (US5) let the human
        # route the diagnosis through a specific provider / thinking mode
        # rather than the task's pinned config; omitted → today's path.
        chat_model, adapter = await _resolve_provider(
            session,
            task,
            override_provider_id=override_provider_id,
            enable_thinking=override_enable_thinking,
        )

        # Diagnose (pure handler). invoke_structured exhaustion / provider
        # error → PARSE_FAILED proposal (degradation, never raises out).
        handler = DiagnoseStyleHandler(chat_model, adapter=adapter)
        try:
            result = await handler.handle(
                DiagnoseStyleCommand(
                    style_id=style_id,
                    style_name=style_name,
                    current_description=style_version.description,
                    rework_suggestion=suggestion,
                    rejected_paragraphs=rejected_paragraphs,
                    evolution_history_md=history_md,
                )
            )
        except Exception as exc:  # noqa: BLE001
            logger.warning("diagnose_style invoke failed task={}: {}", tid, exc)
            result = DiagnoseStyleResult(
                root_cause="PARSE_FAILED",
                diagnosis_report=f"诊断调用失败，请人工复核：{exc}"[:2000],
                proposed_description=None,
            )

        # Persist. STYLE → dormant AI candidate (NEVER set_as_current); else
        # record-only (NON_STYLE / PARSE_FAILED carry no candidate).
        proposed_version_id: uuid.UUID | None = None
        if result.root_cause == "STYLE" and result.proposed_description:
            # Defensive truncation: Pydantic max_length=10_000 should already
            # enforce this via invoke_structured's retry, but if the provider
            # returns a oversized description on the final attempt (no more
            # retries), truncate to 10_000 rather than crash the task.
            # The human reviews the proposal before it takes effect (P4 gate),
            # so truncation is safe.
            safe_description = result.proposed_description[:10_000]
            if len(result.proposed_description) > 10_000:
                logger.warning(
                    "diagnose_style: proposed_description truncated from {} "
                    "to 10000 chars task={}",
                    len(result.proposed_description), tid,
                )
            created = await CreateVersionHandler(style_repo).handle(
                CreateVersionCommand(
                    style_id=style_id,
                    description=safe_description,
                    source="AI",
                    set_as_current=False,  # human gate (P4) flips current
                )
            )
            proposed_version_id = created.id

        proposal = StyleEvolutionProposal(
            style_id=style_id,
            triggered_by_task_id=tid,
            triggered_by_review_id=review_id or uuid.uuid4(),
            triggered_by_version_id=vid,
            triggered_paragraph_ids=tuple(selected_ids or []),
            root_cause=result.root_cause,
            diagnosis_report=result.diagnosis_report,
            proposed_version_id=proposed_version_id,
            # AC-14 — audit snapshot of the baseline version whose
            # description was diagnosed (override or task pin). DISTINCT
            # from triggered_by_version_id (the ArticleVersion).
            diagnose_base_style_version_id=effective_base_version_id,
        )
        proposal.record_event(
            StyleEvolutionProposalCreatedEvent(
                style_id=style_id,
                proposal_id=proposal.id,
                root_cause=result.root_cause,
                proposed_version_id=proposed_version_id,
            )
        )
        await prop_repo.add(proposal)
        # ``transaction()`` commits on clean exit.

    logger.info(
        "diagnose_style done task={} root_cause={} proposal={}",
        tid,
        result.root_cause,
        proposal.id,
    )
    # Out-of-transaction publish: see ``_publish_diagnosis_completed`` docstring
    # for the commit-ordering rationale. The two early returns above
    # (task not found / pinned style version not found) intentionally skip
    # this — no proposal exists, no event is emitted.
    published = await _publish_diagnosis_completed(
        task_id=tid,
        style_id=style_id,
        proposal_id=proposal.id,
        root_cause=result.root_cause,
        proposed_version_id=proposed_version_id,
        triggered_by_version_id=vid,
    )
    return {
        "status": "OK",
        "root_cause": result.root_cause,
        "proposal_id": str(proposal.id),
        "event_published": published,
    }
