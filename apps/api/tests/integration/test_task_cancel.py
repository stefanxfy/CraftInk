"""T091 — task cancel emits TASK_CANCELLED + is idempotent (US4 / FR-021 / T094).

End-to-end through the HTTP layer + the in-process event publisher:

  1. Create a task, subscribe a fake client to ``task:{id}`` on the module
     publisher singleton (the same one ``publish_task_event`` fans out to).
  2. POST /cancel → assert 200, task is CANCELLED, and the subscriber
     received a ``TASK_CANCELLED`` envelope carrying the reason.
  3. POST /cancel again with the SAME ``Idempotency-Key`` → assert the
     cached 200 response is returned verbatim (no second cancel, no
     ALREADY_TERMINAL 409). A second cancel WITHOUT the key correctly
     surfaces the conflict.
"""
from __future__ import annotations

from tests.integration.conftest import create_task


async def test_cancel_emits_task_cancelled_event(app_client, seeded_prereqs):
    _, client, _ = app_client
    from app.infrastructure.events.publisher import publisher

    task_id, _ = await create_task(client, seeded_prereqs, "待取消任务")

    received: list[dict] = []

    async def handler(envelope: dict) -> None:
        received.append(envelope)

    topic = f"task:{task_id}"
    publisher.subscribe(topic, handler)
    try:
        resp = await client.post(f"/v1/tasks/{task_id}/cancel", json={"reason": "integration-test"})
        assert resp.status_code == 200, resp.text
        assert resp.json()["data"]["status"] == "CANCELLED"

        # publish_task_event awaits the handler inside the route's transaction,
        # so the envelope is delivered before the POST returns.
        cancelled = [e for e in received if e.get("type") == "TASK_CANCELLED"]
        assert len(cancelled) == 1, f"expected one TASK_CANCELLED, got {received}"
        assert cancelled[0]["task_id"] == task_id
        assert cancelled[0]["payload"]["reason"] == "integration-test"
    finally:
        publisher.unsubscribe(topic, handler)


async def test_cancel_is_idempotent_under_same_key(app_client, seeded_prereqs):
    """A repeated cancel with the same Idempotency-Key returns the cached
    response instead of raising ALREADY_TERMINAL (contracts/README §4)."""
    _, client, _ = app_client
    task_id, _ = await create_task(client, seeded_prereqs, "幂等取消任务")
    key = "idem-" + task_id  # unique per task to avoid cross-test cache hits
    headers = {"Idempotency-Key": key}

    first = await client.post(
        f"/v1/tasks/{task_id}/cancel", json={"reason": "first"}, headers=headers
    )
    second = await client.post(
        f"/v1/tasks/{task_id}/cancel", json={"reason": "second"}, headers=headers
    )

    assert first.status_code == 200
    assert second.status_code == 200
    # Cached response is returned verbatim — including the original reason.
    assert first.json() == second.json(), "idempotent retry did not return the cached payload"


async def test_cancel_without_key_after_terminal_is_conflict(app_client, seeded_prereqs):
    """Without an Idempotency-Key, cancelling an already-terminal task surfaces
    the conflict so the caller can distinguish a duplicate from a real cancel."""
    _, client, _ = app_client
    task_id, _ = await create_task(client, seeded_prereqs, "二次取消任务")

    first = await client.post(f"/v1/tasks/{task_id}/cancel", json={"reason": "r"})
    assert first.status_code == 200

    second = await client.post(f"/v1/tasks/{task_id}/cancel", json={"reason": "r"})
    assert second.status_code == 409, second.text
    err = second.json()["error"]
    assert err["code"] == "ALREADY_TERMINAL"
