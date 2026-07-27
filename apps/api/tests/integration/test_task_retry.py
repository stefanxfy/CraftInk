"""Integration tests for POST /v1/tasks/{id}/retry.

End-to-end through the HTTP layer + the in-process event publisher:

1. Happy path: create a task → flip to FAILED → POST /retry → 200,
   task is QUEUED, run_history now has 2 runs, TASK_RETRIED was emitted.
2. Idempotency-Key: a second retry with the same key returns the cached
   response verbatim (no second run, no second event).
3. Without Idempotency-Key, retrying an already-QUEUED task (because the
   first retry already requeued it) surfaces 409 NOT_RETRYABLE.
4. Retry on a COMPLETED task is rejected.
"""
from __future__ import annotations

from sqlalchemy import update as _update

from app.infrastructure.db.models import ArticleTaskORM
from tests.integration.conftest import create_task


async def _force_task_status(task_id: str, status: str) -> None:
    """Slide a task directly to the requested terminal status via SQL.

    Bypasses the state machine — the state machine doesn't admit
    QUEUED → COMPLETED / FAILED transitions, and a real transition
    requires either a full worker run or an explicit cancel. For the
    retry endpoint what we need is "a task in status X"; the path
    that got it there is incidental. We then load it back via the
    detail route so the rest of the test sees the new status.
    """
    from app.infrastructure.db import session as db_session

    factory = db_session._session_factory
    assert factory is not None
    async with factory() as s:
        await s.execute(
            _update(ArticleTaskORM)
            .where(ArticleTaskORM.id == task_id)
            .values(status=status)
        )
        await s.commit()


async def test_retry_failed_task_requeues_and_emits_event(
    app_client, seeded_prereqs
):
    _, client, _ = app_client
    from app.infrastructure.events.publisher import publisher

    task_id, _ = await create_task(client, seeded_prereqs, "待重跑任务")
    await _force_task_status(task_id, "FAILED")

    received: list[dict] = []

    async def handler(envelope: dict) -> None:
        received.append(envelope)

    topic = f"task:{task_id}"
    publisher.subscribe(topic, handler)
    try:
        resp = await client.post(f"/v1/tasks/{task_id}/retry")
        assert resp.status_code == 200, resp.text
        body = resp.json()["data"]
        assert body["id"] == task_id
        assert body["status"] == "QUEUED"
        assert body["run_index"] == 2  # one prior run was created on POST /tasks
        new_run_id = body["run_id"]

        # Detail route reflects QUEUED + a 2nd run.
        detail = (await client.get(f"/v1/tasks/{task_id}")).json()["data"]
        assert detail["status"] == "QUEUED"
        runs = (await client.get(f"/v1/tasks/{task_id}/runs")).json()["data"]
        assert len(runs) == 2
        assert runs[-1]["id"] == new_run_id

        # WS-style envelope was emitted.
        retried = [e for e in received if e.get("type") == "TASK_RETRIED"]
        assert len(retried) == 1, f"expected one TASK_RETRIED, got {received}"
        assert retried[0]["payload"]["new_run_id"] == new_run_id
        assert retried[0]["payload"]["previous_run_id"] is not None
    finally:
        publisher.unsubscribe(topic, handler)


async def test_retry_is_idempotent_under_same_key(app_client, seeded_prereqs):
    _, client, _ = app_client
    task_id, _ = await create_task(client, seeded_prereqs, "幂等重跑任务")
    await _force_task_status(task_id, "FAILED")
    key = "idem-retry-" + task_id
    headers = {"Idempotency-Key": key}

    first = await client.post(f"/v1/tasks/{task_id}/retry", headers=headers)
    second = await client.post(f"/v1/tasks/{task_id}/retry", headers=headers)

    assert first.status_code == 200
    assert second.status_code == 200
    assert first.json() == second.json(), "idempotent retry did not return the cached payload"

    # Only one new run was created — second call hit the cache.
    runs = (await client.get(f"/v1/tasks/{task_id}/runs")).json()["data"]
    assert len(runs) == 2


async def test_retry_after_already_queued_is_conflict(app_client, seeded_prereqs):
    _, client, _ = app_client
    task_id, _ = await create_task(client, seeded_prereqs, "二次重跑任务")
    await _force_task_status(task_id, "FAILED")

    first = await client.post(f"/v1/tasks/{task_id}/retry")
    assert first.status_code == 200

    # Without an Idempotency-Key the second call sees the task in QUEUED
    # and surfaces the conflict so the caller can distinguish a duplicate
    # retry from the real thing.
    second = await client.post(f"/v1/tasks/{task_id}/retry")
    assert second.status_code == 409, second.text
    err = second.json()["error"]
    assert err["code"] == "NOT_RETRYABLE"
    assert err["details"]["status"] == "QUEUED"


async def test_retry_completed_task_is_rejected(app_client, seeded_prereqs):
    _, client, _ = app_client
    task_id, _ = await create_task(client, seeded_prereqs, "已完成不可重跑")
    await _force_task_status(task_id, "COMPLETED")

    resp = await client.post(f"/v1/tasks/{task_id}/retry")
    assert resp.status_code == 409, resp.text
    assert resp.json()["error"]["code"] == "NOT_RETRYABLE"


async def test_retry_cancelled_task_is_allowed(app_client, seeded_prereqs):
    _, client, _ = app_client
    task_id, _ = await create_task(client, seeded_prereqs, "取消后重跑")
    # Cancel via the API rather than sliding SQL — exercises the real path.
    cancel = await client.post(f"/v1/tasks/{task_id}/cancel", json={"reason": "x"})
    assert cancel.status_code == 200
    assert cancel.json()["data"]["status"] == "CANCELLED"

    resp = await client.post(f"/v1/tasks/{task_id}/retry")
    assert resp.status_code == 200, resp.text
    assert resp.json()["data"]["status"] == "QUEUED"


async def test_retry_missing_task_is_not_found(app_client, seeded_prereqs):
    _, client, _ = app_client
    # Use a valid UUID format that doesn't exist (pydantic path validation
    # accepts the format; the handler returns 404 via NotFoundError).
    resp = await client.post("/v1/tasks/00000000-0000-0000-0000-000000000000/retry")
    assert resp.status_code == 404, resp.text