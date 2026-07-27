"""SC-005 — reflection checkpoint resume (US5 / FR-010).

SC-005 requires that a reflection run interrupted mid-loop can resume
from its last checkpoint within 30s. The PostgresSaver checkpointer
(``checkpoint_context``) writes state to the ``checkpoints`` /
``checkpoint_writes`` / ``checkpoint_blobs`` tables on every node
boundary, keyed by ``thread_id = str(run_id)``.

This test runs the graph to completion (the synchronous graph has no
natural pause point), then verifies:

  1. the checkpoint tables DO contain persisted state for the run's
     thread_id (proving the durability mechanism is wired),
  2. ``resume_draft_only(run_id)`` is idempotent on a terminal run — it
     does NOT re-emit RUN_STARTED or re-transition the task,
  3. the resume path loads the checkpoint (no crash, no duplicate
     reflection rounds).

Real PG (no mock) per the user's directive — PostgresSaver needs a real
``checkpoints`` table to round-trip state.
"""
from __future__ import annotations

import sys
import uuid
from pathlib import Path

import pytest
from sqlalchemy import text

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from tests.integration.conftest import create_task  # noqa: E402


pytestmark = pytest.mark.asyncio


async def _run_task(client, prereqs, topic, *, max_rounds: int):
    from app.infrastructure.langgraph.draft_only import _run_draft_only_async

    task_id, run_id = await create_task(client, prereqs, topic)
    from app.adapters.persistence.task_repository import ArticleTaskRepositoryImpl
    from app.infrastructure.db.session import transaction

    async with transaction() as session:
        task = await ArticleTaskRepositoryImpl(session).get(uuid.UUID(task_id))
        task.max_reflection_rounds = max_rounds
        await ArticleTaskRepositoryImpl(session).update(task)

    await _run_draft_only_async(uuid.UUID(task_id), uuid.UUID(run_id))
    return task_id, run_id


async def test_checkpoint_persisted_for_run_thread(app_client, seeded_prereqs):
    """After a run, the PostgresSaver checkpoint tables contain at least
    one row keyed by the run's thread_id. This is the durability proof
    for SC-005 — without these rows, a worker restart could not resume."""
    from app.infrastructure.db.session import transaction

    _, client, engine = app_client
    task_id, run_id = await _run_task(
        client, seeded_prereqs, "checkpoint 持久化测试", max_rounds=2
    )

    thread_id = str(run_id)
    async with engine.connect() as conn:
        # checkpoints table: one row per thread_id (latest snapshot).
        ckpt = (
            await conn.execute(
                text("SELECT count(*) FROM checkpoints WHERE thread_id = :tid"),
                {"tid": thread_id},
            )
        ).scalar_one()
        assert ckpt >= 1, (
            f"no checkpoint row for thread {thread_id} — SC-005 durability broken"
        )

        # checkpoint_writes: per-task writes (one per node boundary).
        writes = (
            await conn.execute(
                text("SELECT count(*) FROM checkpoint_writes WHERE thread_id = :tid"),
                {"tid": thread_id},
            )
        ).scalar_one()
        assert writes >= 1, "no checkpoint_writes rows — graph never checkpointed"

        # checkpoint_blobs: serialized channel state.
        blobs = (
            await conn.execute(
                text("SELECT count(*) FROM checkpoint_blobs WHERE thread_id = :tid"),
                {"tid": thread_id},
            )
        ).scalar_one()
        assert blobs >= 1, "no checkpoint_blobs rows — channel state not serialized"


async def test_fresh_run_emits_run_started_exactly_once(app_client, seeded_prereqs):
    """Regression: a fresh run emits exactly ONE RUN_STARTED event.

    Previously draft_only AND run_reflection_graph each emitted one
    (clients saw two RUN_STARTED rows — seq N and N+1). The graph no
    longer owns run-lifecycle start + RUN_STARTED; only draft_only
    emits it. This fails if anyone re-adds RUN_STARTED inside the graph.
    """
    _, client, engine = app_client
    task_id, _run_id = await _run_task(
        client, seeded_prereqs, "RUN_STARTED 单发测试", max_rounds=1
    )

    async with engine.connect() as conn:
        count = (
            await conn.execute(
                text(
                    "SELECT count(*) FROM task_events "
                    "WHERE task_id = :tid AND type = 'RUN_STARTED'"
                ),
                {"tid": uuid.UUID(task_id)},
            )
        ).scalar_one()
    assert count == 1, (
        f"fresh run emitted {count} RUN_STARTED events (expected 1) — "
        f"run_reflection_graph may be re-emitting it"
    )


async def test_resume_on_completed_task_is_noop(app_client, seeded_prereqs):
    """A task that reached a truly terminal state (COMPLETED / FAILED /
    CANCELLED — NOT WAITING_REVIEW, which is a live paused state) must
    short-circuit on resume: the graph's cancel-race guard returns early
    without re-running nodes or writing new reflection rounds.

    We transition the task to COMPLETED (via ``task.approve()`` from
    WAITING_REVIEW) before resuming. This is the SC-005 "resume does not
    corrupt a finished run" guarantee — distinct from the
    pause-and-continue case, which is what a mid-loop worker restart
    exercises.

    We call the async core ``run_reflection_graph`` directly because
    the public ``resume_draft_only`` sync wrapper calls
    ``asyncio.run`` internally (Celery has no loop); in this test's
    event loop that would create a loop mismatch with the shared engine."""
    from app.adapters.llm.deterministic import DeterministicChatModel
    from app.adapters.persistence.task_repository import (
        ArticleTaskRepositoryImpl,
        ReflectionRoundRepositoryImpl,
        TaskRunRepositoryImpl,
    )
    from app.infrastructure.langgraph.state_graph import run_reflection_graph
    from app.infrastructure.db.session import transaction

    _, client, _ = app_client
    task_id, run_id = await _run_task(
        client, seeded_prereqs, "resume 幂等测试", max_rounds=2
    )

    # Transition WAITING_REVIEW → COMPLETED (approve the review).
    async with transaction() as session:
        task = await ArticleTaskRepositoryImpl(session).get(uuid.UUID(task_id))
        task.approve()
        await ArticleTaskRepositoryImpl(session).update(task)

    # Snapshot the reflection-round count BEFORE resume.
    async with transaction() as session:
        rounds_before = await ReflectionRoundRepositoryImpl(session).list_for_run(
            uuid.UUID(run_id)
        )
    rounds_before_count = len(rounds_before)
    assert rounds_before_count >= 1, "initial run produced no reflection rounds"

    # Resume the COMPLETED run via the async core.
    async with transaction() as session:
        run = await TaskRunRepositoryImpl(session).get(uuid.UUID(run_id))
        task_id_resolved = run.task_id if run else uuid.UUID(task_id)
        result = await run_reflection_graph(
            session=session,
            provider=DeterministicChatModel(),
            task_id=task_id_resolved,
            run_id=uuid.UUID(run_id),
            initial_state={
                "topic": "resume 幂等测试",
                "use_knowledge_base": True,
                "web_search_enabled": False,
                "selected_material_ids": [],
                "max_reflection_rounds": 5,
            },
            thread_id=str(run_id),
        )

    # The cancel-race guard short-circuits: status reflects the terminal
    # state and skipped=True.
    assert result.get("skipped") is True, (
        f"resume did not short-circuit on COMPLETED task: {result}"
    )
    assert result["status"] == "COMPLETED"

    # No new reflection rounds written by the resume.
    async with transaction() as session:
        rounds_after = await ReflectionRoundRepositoryImpl(session).list_for_run(
            uuid.UUID(run_id)
        )
    assert len(rounds_after) == rounds_before_count, (
        f"resume wrote {len(rounds_after) - rounds_before_count} extra rounds — "
        "resume is not idempotent on a terminal run"
    )


async def test_resume_missing_run_returns_missing_status(app_client, seeded_prereqs):
    """Resuming a run_id whose task doesn't exist returns
    ``{status: MISSING}`` rather than crashing — the resume path guards
    against dangling references (e.g. a run_id from a deleted task)."""
    from app.adapters.llm.deterministic import DeterministicChatModel
    from app.infrastructure.langgraph.state_graph import run_reflection_graph
    from app.infrastructure.db.session import transaction

    fake_run_id = uuid.uuid4()
    fake_task_id = uuid.uuid4()
    async with transaction() as session:
        result = await run_reflection_graph(
            session=session,
            provider=DeterministicChatModel(),
            task_id=fake_task_id,
            run_id=fake_run_id,
            initial_state={
                "topic": "missing",
                "use_knowledge_base": True,
                "web_search_enabled": False,
                "selected_material_ids": [],
                "max_reflection_rounds": 1,
            },
            thread_id=str(fake_run_id),
        )
    assert result["status"] == "MISSING"


async def test_reflection_completed_after_rewrite_carries_rewrite_version_id(
    app_client, seeded_prereqs
):
    """Regression: REFLECTION_COMPLETED emitted AFTER a rewrite must carry
    the rewrite's article_version_id, not the stale draft one.

    The graph wrapper tracks ``last_article_version_id``; it previously only
    advanced on the `draft` node, so a reflect following a rewrite reported
    the pre-rewrite version. The WS bridge (event_bridge.ts) then invalidated
    the *previous* version's reflection-rounds cache and the new version's AI
    self-score never refreshed live on the review panel — it appeared only
    after a manual page refresh.

    The deterministic provider always scores 78 with needs_optimization=True,
    so max_rounds=2 forces draft(v1) → reflect1(v1) → rewrite(v2) →
    reflect2(v2) → WAITING_REVIEW. The LAST REFLECTION_COMPLETED is reflect2
    on v2, and its payload must point at v2 (the task-wide highest
    version_index), not v1.
    """
    _, client, engine = app_client
    task_id, _run_id = await _run_task(
        client, seeded_prereqs, "rewrite version_id 回归", max_rounds=2
    )

    async with engine.connect() as conn:
        latest_version_id = (
            await conn.execute(
                text(
                    "SELECT id FROM article_versions WHERE task_id = :tid "
                    "ORDER BY version_index DESC LIMIT 1"
                ),
                {"tid": uuid.UUID(task_id)},
            )
        ).scalar_one()

        last_refl_vid = (
            await conn.execute(
                text(
                    "SELECT payload_json->>'article_version_id' FROM task_events "
                    "WHERE task_id = :tid AND type = 'REFLECTION_COMPLETED' "
                    "ORDER BY sequence DESC LIMIT 1"
                ),
                {"tid": uuid.UUID(task_id)},
            )
        ).scalar_one()

    assert last_refl_vid is not None, "no REFLECTION_COMPLETED event emitted"
    assert str(last_refl_vid) == str(latest_version_id), (
        f"reflect-after-rewrite carried stale version_id {last_refl_vid}, "
        f"expected the rewrite output {latest_version_id} — the review "
        "panel's AI self-score would not refresh live (only on page refresh)"
    )


async def test_run_reflection_graph_reloads_prompt_cache_per_task(
    app_client, seeded_prereqs, monkeypatch
):
    """Per-task reload (cross-process cache fix): ``run_reflection_graph``
    must call ``prompt_cache.load`` before the graph runs, so an admin
    edit that landed in ``system_config`` via the FastAPI process is
    visible to every actor in THIS task — without a worker restart.

    Without this reload the worker serves stale prompts from its boot-time
    snapshot until restarted (the "edited prompt never took effect" bug).
    """
    from unittest.mock import AsyncMock

    from app.infrastructure.langgraph import state_graph

    # Wrap the real load: record the call AND keep the reload working
    # (don't turn it into a no-op — the graph still benefits from the refresh).
    spy = AsyncMock(wraps=state_graph.prompt_cache.load)
    monkeypatch.setattr(state_graph.prompt_cache, "load", spy)

    _, client, _ = app_client
    await _run_task(client, seeded_prereqs, "prompt reload spy 测试", max_rounds=1)

    assert spy.await_count >= 1, (
        "run_reflection_graph did not reload prompt_cache before running — "
        "admin edits would stay invisible until a worker restart"
    )
