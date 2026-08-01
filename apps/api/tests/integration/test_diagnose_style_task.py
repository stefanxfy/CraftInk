"""Integration tests for the diagnose_style task's async core (P3).

Drives ``_run_diagnose`` directly — tests already have an event loop, so the
sync Celery wrapper's ``asyncio.run`` (for the broker) is bypassed. Seeds a
reworked task + version + paragraphs + a REQUEST_REWORK review, runs the
diagnosis, and asserts the PENDING proposal + dormant candidate land correctly
for both STYLE and NON_STYLE root causes. Uses the deterministic LLM stand-in
(conftext LLM_MODE=deterministic), so the root_cause flips by the rework
suggestion's keywords.
"""
from __future__ import annotations

import json
import uuid

from sqlalchemy import select

from app.adapters.persistence.style_repository import (
    StyleEvolutionProposalRepositoryImpl,
    StyleRepositoryImpl,
)
from app.adapters.persistence.task_repository import ArticleTaskRepositoryImpl
from app.infrastructure.db.models import (
    ArticleTaskORM,
    ArticleVersionORM,
    ParagraphORM,
    ReviewORM,
    TaskEventORM,
    TaskRunORM,
    WritingStyleORM,
    WritingStyleVersionORM,
)
from app.worker.tasks.diagnose_style import _run_diagnose


async def _seed_reworked_task(factory, prereqs: dict) -> tuple[uuid.UUID, uuid.UUID]:
    """Seed task (REWORKING, pinning the prereq style version) + run + version
    + two paragraphs. Returns (task_id, version_id)."""
    style_version_id = uuid.UUID(prereqs["style_version_id"])
    provider_id = uuid.UUID(prereqs["llm_provider_config_id"])
    task_id = uuid.uuid4()
    run_id = uuid.uuid4()
    version_id = uuid.uuid4()
    async with factory() as s:
        s.add(
            ArticleTaskORM(
                id=task_id,
                topic="诊断测试主题",
                status="REWORKING",
                style_version_id=style_version_id,
                llm_provider_config_id=provider_id,
                created_by=uuid.uuid4(),
            )
        )
        await s.flush()  # FK order: SQLAlchemy doesn't order pure-FK-column
        # inserts (no relationship), so flush each layer before its dependents.
        s.add(TaskRunORM(id=run_id, task_id=task_id, run_index=1, status="QUEUED"))
        await s.flush()
        s.add(
            ArticleVersionORM(
                id=version_id,
                run_id=run_id,
                task_id=task_id,
                version_index=1,
                title="诊断测试",
                status="WAITING_REVIEW",
            )
        )
        await s.flush()
        s.add(
            ParagraphORM(
                id=uuid.uuid4(),
                article_version_id=version_id,
                paragraph_id="p1",
                ordinal=1,
                content_md="## 引言\n本文围绕主题展开。",
            )
        )
        s.add(
            ParagraphORM(
                id=uuid.uuid4(),
                article_version_id=version_id,
                paragraph_id="p2",
                ordinal=2,
                content_md="## 主体\n这玩意儿挺牛的，语气很随意。",
            )
        )
        await s.commit()
    return task_id, version_id


async def _seed_review(factory, version_id: uuid.UUID, suggestion: str) -> None:
    """Seed a REQUEST_REWORK review — the authoritative rework_suggestion source."""
    async with factory() as s:
        s.add(
            ReviewORM(
                id=uuid.uuid4(),
                article_version_id=version_id,
                reviewer_id=uuid.uuid4(),
                score=55,
                decision="REQUEST_REWORK",
                rework_suggestion=suggestion,
                requested_reflection_rounds=2,
            )
        )
        await s.commit()


async def _seed_extra_style_version(
    factory, style_id: uuid.UUID, description: str, *, label: str | None = None
) -> uuid.UUID:
    """Seed a second (dormant) WritingStyleVersion on an EXISTING style —
    used by the AC-14 baseline-override tests so the task pins V1 but the
    human diagnoses against V2. Returns the new version id."""
    new_id = uuid.uuid4()
    async with factory() as s:
        s.add(
            WritingStyleVersionORM(
                id=new_id,
                writing_style_id=style_id,
                description=description,
                source="MANUAL",
                version_label=label,
            )
        )
        await s.commit()
    return new_id


async def _seed_foreign_style_version(factory, description: str) -> tuple[uuid.UUID, uuid.UUID]:
    """Seed a brand-new WritingStyle + one version on it — a version that
    belongs to a DIFFERENT style than the task's. Used by the cross-style
    defensive test. Returns (foreign_style_id, foreign_version_id)."""
    style_id = uuid.uuid4()
    version_id = uuid.uuid4()
    async with factory() as s:
        s.add(
            WritingStyleORM(
                id=style_id,
                name="foreign-style",
                owner_id=uuid.uuid4(),
                current_version_id=version_id,
            )
        )
        await s.flush()
        s.add(
            WritingStyleVersionORM(
                id=version_id,
                writing_style_id=style_id,
                description=description,
                source="MANUAL",
            )
        )
        await s.commit()
    return style_id, version_id


async def test_run_diagnose_style_creates_dormant_candidate(app_client, seeded_prereqs):
    from app.infrastructure.db import session as db_session

    factory = db_session._session_factory
    style_id = uuid.UUID(seeded_prereqs["style_id"])
    pinned_version_id = uuid.UUID(seeded_prereqs["style_version_id"])
    task_id, version_id = await _seed_reworked_task(factory, seeded_prereqs)
    await _seed_review(factory, version_id, "正文语气太随意，缺乏专业感")

    result = await _run_diagnose(str(task_id), str(version_id), '["p2"]')

    assert result["status"] == "OK"
    assert result["root_cause"] == "STYLE"

    async with factory() as s:
        proposals, _ = await StyleEvolutionProposalRepositoryImpl(s).list_for_style(
            style_id
        )
        repo = StyleRepositoryImpl(s)
        current = await repo.get_current_version(style_id)
        candidate = await repo.get_version(proposals[0].proposed_version_id)

    assert len(proposals) == 1
    p = proposals[0]
    assert p.root_cause == "STYLE"
    assert p.status == "PENDING"
    assert p.proposed_version_id is not None
    assert p.triggered_paragraph_ids == ("p2",)  # human-selected anchor persisted
    # The candidate is a dormant AI version AND current_version is UNCHANGED
    # (the human gate in P4 flips current — never the diagnosis task).
    assert candidate is not None and candidate.source == "AI"
    assert current.id == pinned_version_id


async def test_run_diagnose_non_style_records_without_candidate(
    app_client, seeded_prereqs
):
    from app.infrastructure.db import session as db_session

    factory = db_session._session_factory
    style_id = uuid.UUID(seeded_prereqs["style_id"])
    task_id, version_id = await _seed_reworked_task(factory, seeded_prereqs)
    await _seed_review(factory, version_id, "文中引用的数据与事实有误，需核查素材")

    result = await _run_diagnose(str(task_id), str(version_id), "")  # full text

    assert result["status"] == "OK"
    assert result["root_cause"] == "NON_STYLE"

    async with factory() as s:
        proposals, _ = await StyleEvolutionProposalRepositoryImpl(s).list_for_style(
            style_id
        )
    assert len(proposals) == 1
    p = proposals[0]
    assert p.root_cause == "NON_STYLE"
    assert p.proposed_version_id is None  # no candidate created
    assert p.diagnosis_report  # the human-readable "not a style problem" note


# =====================================================================
# STYLE_DIAGNOSIS_COMPLETED fan-out tests (2026-07-30)
# =====================================================================
#
# These tests pin the contract added on 2026-07-30:
#   - diagnose_style_run emits exactly one task event of type
#     STYLE_DIAGNOSIS_COMPLETED after the proposal row commits (D1:
#     out-of-transaction publish — the race documented at
#     apps/web/lib/websocket/event_bridge.ts:90-92).
#   - The payload carries the 6 documented fields (NO diagnosis_report,
#     which can run up to 2000 chars and would bloat Redis/task_events).
#   - All three root causes share the same type; the frontend dispatches
#     off ``payload.root_cause`` (D2).
#   - A publish failure does NOT fail the diagnosis (docstring invariant
#     「Never raises out of the task」); the proposal lands in PENDING
#     anyway.


async def _fetch_events(
    factory, task_id: uuid.UUID, type_: str = "STYLE_DIAGNOSIS_COMPLETED"
) -> list:
    """Read ``task_events`` rows for this task+type in a fresh session, so the
    read sees committed state irrespective of how the publish session ended."""
    async with factory() as s:
        stmt = (
            select(TaskEventORM)
            .where(TaskEventORM.task_id == task_id, TaskEventORM.type == type_)
            .order_by(TaskEventORM.sequence)
        )
        return list((await s.execute(stmt)).scalars().all())


async def test_run_diagnose_style_emits_completed_event(app_client, seeded_prereqs):
    """STYLE root cause: exactly one STYLE_DIAGNOSIS_COMPLETED row lands in
    task_events, payload carries the 6 documented fields, and the proposal
    the event references is readable in a fresh session (commit-before-publish
    invariant).
    """
    from app.infrastructure.db import session as db_session

    factory = db_session._session_factory
    style_id = uuid.UUID(seeded_prereqs["style_id"])
    task_id, version_id = await _seed_reworked_task(factory, seeded_prereqs)
    await _seed_review(factory, version_id, "正文语气太随意，缺乏专业感")

    result = await _run_diagnose(str(task_id), str(version_id), '["p2"]')

    assert result["status"] == "OK"
    assert result["root_cause"] == "STYLE"
    assert result["event_published"] is True

    events = await _fetch_events(factory, task_id)
    assert len(events) == 1
    ev = events[0]
    assert ev.type == "STYLE_DIAGNOSIS_COMPLETED"
    assert ev.run_id is None  # diagnose is not part of any ArticleRun
    assert ev.sequence >= 1

    # The 6 documented fields; ``diagnosis_report`` must NOT be in payload.
    assert set(ev.payload_json.keys()) == {
        "style_id",
        "proposal_id",
        "root_cause",
        "proposed_version_id",
        "status",
        "triggered_by_version_id",
    }
    assert ev.payload_json["style_id"] == str(style_id)
    assert ev.payload_json["root_cause"] == "STYLE"
    assert ev.payload_json["status"] == "PENDING"
    assert ev.payload_json["proposed_version_id"] is not None

    # Commit-before-publish invariant: the proposal the event references must
    # be readable in an independent session. If we raced the worker's commit,
    # this list_for_style call would return [] and the assertion would fail
    # — exactly the symptom the bug produced.
    async with factory() as s:
        proposals, _ = await StyleEvolutionProposalRepositoryImpl(s).list_for_style(
            style_id
        )
    assert len(proposals) == 1
    assert ev.payload_json["proposal_id"] == str(proposals[0].id)


async def test_run_diagnose_non_style_also_emits_completed_event(
    app_client, seeded_prereqs
):
    """NON_STYLE root cause: SAME type as STYLE (D2), but proposed_version_id
    is None and root_cause in payload distinguishes — frontend renders the
    card without a diff and no「采纳」button."""
    from app.infrastructure.db import session as db_session

    factory = db_session._session_factory
    task_id, version_id = await _seed_reworked_task(factory, seeded_prereqs)
    await _seed_review(factory, version_id, "文中引用的数据与事实有误，需核查素材")

    result = await _run_diagnose(str(task_id), str(version_id), "")

    assert result["status"] == "OK"
    assert result["root_cause"] == "NON_STYLE"
    assert result["event_published"] is True

    events = await _fetch_events(factory, task_id)
    assert len(events) == 1
    ev = events[0]
    assert ev.type == "STYLE_DIAGNOSIS_COMPLETED"  # same type as STYLE branch
    assert ev.payload_json["root_cause"] == "NON_STYLE"
    assert ev.payload_json["proposed_version_id"] is None
    assert ev.payload_json["status"] == "PENDING"


async def test_publish_failure_does_not_fail_diagnosis(
    app_client, seeded_prereqs, monkeypatch
):
    """A broken publish_task_event MUST NOT prevent the PENDING proposal from
    landing — that's the docstring invariant 「Never raises out of the task」.
    Regressing this would silently swallow the diagnose on a flaky Redis.

    The worker imports publish_task_event inside the helper (function-local),
    so attribute patching on the imported module name is the right seam."""
    import app.adapters.events.envelope  # noqa: F401  (sanity import path)
    from app.infrastructure.events import publish as publish_mod
    from app.infrastructure.db import session as db_session

    async def _boom(*args, **kwargs):  # noqa: ANN001, ANN201
        raise RuntimeError("simulated publish transport outage")

    monkeypatch.setattr(publish_mod, "publish_task_event", _boom)

    factory = db_session._session_factory
    style_id = uuid.UUID(seeded_prereqs["style_id"])
    task_id, version_id = await _seed_reworked_task(factory, seeded_prereqs)
    await _seed_review(factory, version_id, "正文语气太随意，缺乏专业感")

    result = await _run_diagnose(str(task_id), str(version_id), '["p2"]')

    assert result["status"] == "OK", result
    assert result["root_cause"] == "STYLE"
    assert result["event_published"] is False

    # Proposal still committed despite the publish explosion.
    async with factory() as s:
        proposals, _ = await StyleEvolutionProposalRepositoryImpl(s).list_for_style(
            style_id
        )
    assert len(proposals) == 1
    assert proposals[0].status == "PENDING"

    # No task_events row for the failed publish.
    events = await _fetch_events(factory, task_id)
    assert events == []  # zero rows — the DB write inside publish_task_event
    # never reached; the publish helper's inner transaction is the ONLY thing
    # that persists to task_events.


# =====================================================================
# AC-14 — diagnose baseline style version override (worker)
# =====================================================================


async def test_run_diagnose_uses_override_baseline_description(app_client, seeded_prereqs):
    """AC-14 — passing base_version_id_json=V2 makes the diagnosis use V2's
    description (NOT the task's pinned V1), and the proposal records V2 as
    ``diagnose_base_style_version_id`` while ``triggered_by_version_id`` stays
    the ArticleVersion. This is the chain-evolution fix: the second diagnose
    on the same task builds on the accepted V2, not the stale pin V1."""
    from app.infrastructure.db import session as db_session

    factory = db_session._session_factory
    style_id = uuid.UUID(seeded_prereqs["style_id"])
    pinned_version_id = uuid.UUID(seeded_prereqs["style_version_id"])
    # V2: a second version on the SAME style with a distinct description.
    v2_id = await _seed_extra_style_version(
        factory, style_id, "V2 baseline description — more formal tone"
    )
    assert v2_id != pinned_version_id

    task_id, version_id = await _seed_reworked_task(factory, seeded_prereqs)
    await _seed_review(factory, version_id, "正文语气太随意，缺乏专业感")

    result = await _run_diagnose(
        str(task_id),
        str(version_id),
        '["p2"]',
        "null",
        "null",
        json.dumps(str(v2_id)),
    )

    assert result["status"] == "OK"
    assert result["root_cause"] == "STYLE"

    async with factory() as s:
        proposals, _ = await StyleEvolutionProposalRepositoryImpl(s).list_for_style(
            style_id
        )
    assert len(proposals) == 1
    p = proposals[0]
    # Audit snapshot = the override baseline, NOT the task pin.
    assert p.diagnose_base_style_version_id == v2_id
    # triggered_by_version_id is STILL the ArticleVersion (unchanged contract).
    assert p.triggered_by_version_id == version_id
    # The task's pin was NOT mutated by the diagnosis (version isolation).
    async with factory() as s:
        task = await ArticleTaskRepositoryImpl(s).get(task_id)
    assert task.style_version_id == pinned_version_id


async def test_run_diagnose_cross_style_baseline_does_not_raise(app_client, seeded_prereqs):
    """AC-14 — a baseline version belonging to a DIFFERENT style (delete race
    or hand-crafted Celery message) must NOT raise out of the task (docstring
    invariant). The worker early-returns FAILED and writes NO proposal, so a
    mismatched description never feeds the LLM."""
    from app.infrastructure.db import session as db_session

    factory = db_session._session_factory
    style_id = uuid.UUID(seeded_prereqs["style_id"])
    _, foreign_version_id = await _seed_foreign_style_version(
        factory, "belongs to another style"
    )

    task_id, version_id = await _seed_reworked_task(factory, seeded_prereqs)
    await _seed_review(factory, version_id, "正文语气太随意，缺乏专业感")

    result = await _run_diagnose(
        str(task_id),
        str(version_id),
        '["p2"]',
        "null",
        "null",
        json.dumps(str(foreign_version_id)),
    )

    assert result["status"] == "FAILED"
    assert "cross_style" in result["error"]
    # No proposal landed — the worker bailed before the LLM/persist step.
    async with factory() as s:
        proposals, _ = await StyleEvolutionProposalRepositoryImpl(s).list_for_style(
            style_id
        )
    assert proposals == []


async def test_run_diagnose_legacy_5arg_call_uses_task_pin(app_client, seeded_prereqs):
    """AC-14 — backward compat: an in-flight Celery message that predates the
    trailing base_version_id_json arg (only 5 positional args) still runs and
    diagnoses against the task's pinned version. Proves the trailing-arg
    addition didn't break queued messages."""
    from app.infrastructure.db import session as db_session

    factory = db_session._session_factory
    style_id = uuid.UUID(seeded_prereqs["style_id"])
    pinned_version_id = uuid.UUID(seeded_prereqs["style_version_id"])

    task_id, version_id = await _seed_reworked_task(factory, seeded_prereqs)
    await _seed_review(factory, version_id, "正文语气太随意，缺乏专业感")

    # Call with the OLD 5-arg signature (no base_version_id_json) → default
    # "null" → worker falls back to task.style_version_id.
    result = await _run_diagnose(
        str(task_id),
        str(version_id),
        '["p2"]',
        "null",
        "null",
    )

    assert result["status"] == "OK"
    assert result["root_cause"] == "STYLE"
    async with factory() as s:
        proposals, _ = await StyleEvolutionProposalRepositoryImpl(s).list_for_style(
            style_id
        )
    assert len(proposals) == 1
    # No override → baseline audit = the task pin.
    assert proposals[0].diagnose_base_style_version_id == pinned_version_id
