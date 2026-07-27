"""T090 — five concurrent tasks do not cross-contaminate (US4 / SC-004).

SC-004 requires ≥5 tasks to run in parallel with no state bleed. This test
drives the real ``run_draft_only`` worker stub for five tasks at once via
``asyncio.gather`` and asserts:

  - every task ends in ``WAITING_REVIEW`` (its own state machine ran),
  - every task has its own ``RUN_STARTED`` event,
  - no task's event log contains another task's id (no fan-out leak),
  - the per-task event sequences are independent and monotonic.

The on-disk SQLite DB (see conftest) gives each ``run_draft_only`` session
its own connection so the five runs truly overlap; SQLite serialises the
writes but the application-level isolation is what we are proving.
"""
from __future__ import annotations

import asyncio
import uuid

from tests.integration.conftest import create_task

CONCURRENCY = 5


async def test_five_concurrent_tasks_do_not_cross_contaminate(app_client, seeded_prereqs):
    _, client, _ = app_client

    # 1. Create five tasks with distinct topics.
    pairs = await asyncio.gather(
        *(create_task(client, seeded_prereqs, f"并发主题 #{i}") for i in range(CONCURRENCY))
    )
    task_ids = [tid for tid, _ in pairs]
    run_ids = {tid: rid for tid, rid in pairs}
    assert len(set(task_ids)) == CONCURRENCY, "create returned duplicate task ids"

    # 2. Run all five concurrently through the worker stub. Use the async
    #    core directly — the sync shell calls asyncio.run which cannot nest
    #    inside the test's own event loop.
    from app.infrastructure.langgraph.draft_only import _run_draft_only_async

    await asyncio.gather(
        *(
            _run_draft_only_async(uuid.UUID(tid), uuid.UUID(run_ids[tid]))
            for tid in task_ids
        )
    )

    # 3. Each task reached WAITING_REVIEW on its own.
    for tid in task_ids:
        detail = (await client.get(f"/v1/tasks/{tid}")).json()["data"]
        assert detail["status"] == "WAITING_REVIEW", (
            f"task {tid} ended in {detail['status']} (expected WAITING_REVIEW)"
        )

    # 4. Each task has its own RUN_STARTED + ARTICLE_WAITING_REVIEW, and no
    #    event leaked across tasks.
    per_task_types: dict[str, set[str]] = {}
    for tid in task_ids:
        body = (await client.get(f"/v1/tasks/{tid}/events?since=0")).json()
        events = body["data"]
        types = {e["type"] for e in events}
        per_task_types[tid] = types
        assert "RUN_STARTED" in types, f"task {tid} missing RUN_STARTED: {types}"
        assert "ARTICLE_WAITING_REVIEW" in types, f"task {tid} missing WAITING_REVIEW event"
        # No cross-contamination: every event belongs to THIS task.
        for e in events:
            assert e["task_id"] == tid, (
                f"task {tid} received an event belonging to {e['task_id']} — cross-contamination"
            )
        # Sequences are monotonic ascending per task.
        seqs = [e["sequence"] for e in events]
        assert seqs == sorted(seqs), f"task {tid} sequences not monotonic: {seqs}"

    # 5. Sanity: the five tasks really did run independently — each has a
    #    non-empty, distinct event set (a shared/empty log would imply the
    #    runs collapsed onto one task).
    for tid, types in per_task_types.items():
        assert len(types) >= 2
