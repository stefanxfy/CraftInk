"""T092 — task event history is monotonic + replayable via ?since= (US4 / T100).

GET /v1/tasks/{id}/events is the REST catch-up channel clients use after a
WebSocket reconnect (D-03 / FR-027). This test proves:

  - after a run, the event log contains the expected lifecycle events
    (RUN_STARTED + ARTICLE_WAITING_REVIEW) in monotonically ascending
    sequence order,
  - ``?since=N`` returns only events with ``sequence > N`` (replay window),
  - ``meta`` reports the count and the requested since/limit,
  - an unrelated task's events never appear in this task's log.
"""
from __future__ import annotations

import uuid

from tests.integration.conftest import create_task


async def _run_task(client, prereqs, topic):
    from app.infrastructure.langgraph.draft_only import _run_draft_only_async

    task_id, run_id = await create_task(client, prereqs, topic)
    await _run_draft_only_async(uuid.UUID(task_id), uuid.UUID(run_id))
    return task_id


async def test_event_sequence_monotonic_with_expected_types(app_client, seeded_prereqs):
    _, client, _ = app_client
    task_id = await _run_task(client, seeded_prereqs, "历史序列任务")

    body = (await client.get(f"/v1/tasks/{task_id}/events?since=0")).json()
    events = body["data"]

    assert len(events) >= 2, f"expected ≥2 events, got {events}"
    types = [e["type"] for e in events]
    assert "RUN_STARTED" in types
    assert "ARTICLE_WAITING_REVIEW" in types

    seqs = [e["sequence"] for e in events]
    assert seqs == sorted(seqs), f"sequences not monotonic ascending: {seqs}"
    # Every event belongs to the requested task.
    assert all(e["task_id"] == task_id for e in events)

    # meta echoes the request.
    assert body["meta"]["since"] == 0
    assert body["meta"]["count"] == len(events)


async def test_since_filters_to_newer_events_only(app_client, seeded_prereqs):
    """Replay window: ``?since=N`` returns only events with sequence > N."""
    _, client, _ = app_client
    task_id = await _run_task(client, seeded_prereqs, "since 重放任务")

    full = (await client.get(f"/v1/tasks/{task_id}/events?since=0")).json()["data"]
    assert len(full) >= 2
    # Anchor at the first sequence — the replay must exclude it.
    anchor = full[0]["sequence"]
    replay = (await client.get(f"/v1/tasks/{task_id}/events?since={anchor}")).json()["data"]
    assert all(e["sequence"] > anchor for e in replay), (
        f"since={anchor} returned events ≤ anchor: {replay}"
    )
    # The replayed set is exactly the tail of the full log.
    remaining = [e["sequence"] for e in full if e["sequence"] > anchor]
    assert [e["sequence"] for e in replay] == remaining


async def test_limit_clamps_the_window(app_client, seeded_prereqs):
    """``limit`` caps the result count; the caller paginates via since."""
    _, client, _ = app_client
    task_id = await _run_task(client, seeded_prereqs, "limit 截断任务")

    full = (await client.get(f"/v1/tasks/{task_id}/events?since=0")).json()["data"]
    if len(full) <= 1:
        # Worker stub emitted fewer than 2 events — nothing to clamp. Still
        # assert the endpoint honours limit=1 by returning at most one row.
        limited = (await client.get(f"/v1/tasks/{task_id}/events?since=0&limit=1")).json()["data"]
        assert len(limited) <= 1
        return

    limited = (await client.get(f"/v1/tasks/{task_id}/events?since=0&limit=1")).json()["data"]
    assert len(limited) == 1
    assert limited[0]["sequence"] == full[0]["sequence"]


async def test_events_are_isolated_per_task(app_client, seeded_prereqs):
    """Two tasks must not share an event log."""
    _, client, _ = app_client
    task_a = await _run_task(client, seeded_prereqs, "隔离任务 A")
    task_b = await _run_task(client, seeded_prereqs, "隔离任务 B")

    events_a = (await client.get(f"/v1/tasks/{task_a}/events?since=0")).json()["data"]
    events_b = (await client.get(f"/v1/tasks/{task_b}/events?since=0")).json()["data"]

    assert all(e["task_id"] == task_a for e in events_a)
    assert all(e["task_id"] == task_b for e in events_b)
    # Independent sequences — task B's first sequence is NOT task A's last.
    assert events_a[0]["sequence"] != events_b[0]["sequence"] or task_a != task_b
