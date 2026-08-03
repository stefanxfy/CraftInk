"""Integration tests for the standalone diagnose-style HTTP route
(POST /v1/article-versions/{id}/diagnose-style).

The async worker core is covered by ``test_diagnose_style_task.py`` (it drives
``_run_diagnose`` directly). THESE tests cover the route layer only: that the
request's ``style_version_id`` (AC-14 baseline override) is (a) forwarded to
the Celery fan-out as the trailing ``base_version_id_json`` arg, and (b)
validated same-style before fan-out (404/422), mirroring the /rework path.

Celery is stubbed in conftest (``send_task`` returns a fake AsyncResult), so we
spy on ``send_task`` to capture the forwarded positional args instead of
running the worker — the worker's consumption of that arg is already asserted
in ``test_diagnose_style_task.py::test_*base_version*``.
"""
from __future__ import annotations

import json
import uuid

from app.infrastructure.celery.app import celery_app
from app.infrastructure.db.models import (
    ArticleTaskORM,
    ArticleVersionORM,
    TaskRunORM,
    WritingStyleORM,
    WritingStyleVersionORM,
)


async def _seed_task_version(factory, prereqs) -> tuple[uuid.UUID, uuid.UUID]:
    """Seed a task (pinning the prereq style version) + a completed run + one
    article version. Returns (task_id, version_id). The diagnose-style route
    resolves the baseline via ``version.task_id → task.style_version_id``."""
    pinned = uuid.UUID(prereqs["style_version_id"])
    provider_id = uuid.UUID(prereqs["llm_provider_config_id"])
    task_id, run_id, version_id = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    async with factory() as s:
        s.add(
            ArticleTaskORM(
                id=task_id,
                topic="诊断 route 测试",
                status="WAITING_REVIEW",
                style_version_id=pinned,
                llm_provider_config_id=provider_id,
                created_by=uuid.uuid4(),
            )
        )
        await s.flush()
        s.add(TaskRunORM(id=run_id, task_id=task_id, run_index=1, status="COMPLETED"))
        await s.flush()
        s.add(
            ArticleVersionORM(
                id=version_id,
                run_id=run_id,
                task_id=task_id,
                version_index=1,
                title="诊断 route",
                status="WAITING_REVIEW",
            )
        )
        await s.commit()
    return task_id, version_id


async def _seed_same_style_version(factory, prereqs) -> uuid.UUID:
    """Seed a SECOND WritingStyleVersion on the prereq style (override target)."""
    style_id = uuid.UUID(prereqs["style_id"])
    v_id = uuid.uuid4()
    async with factory() as s:
        s.add(
            WritingStyleVersionORM(
                id=v_id,
                writing_style_id=style_id,
                description="第二个版本（override 候选）",
                source="MANUAL",
            )
        )
        await s.commit()
    return v_id


async def _seed_foreign_style_version(factory) -> uuid.UUID:
    """Seed a WritingStyleVersion on a DIFFERENT style (cross-style case).

    style + version share a circular FK (style.current_version_id → version,
    version.writing_style_id → style). We mirror ``seeded_prereqs``: add both
    then commit with NO intermediate flush — a flush would insert the version
    before the style exists and trip the immediate FK check, whereas the
    unit-of-work commit resolves the cycle."""
    style_id, v_id, owner = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    async with factory() as s:
        s.add(
            WritingStyleVersionORM(
                id=v_id,
                writing_style_id=style_id,
                description="外风格版本",
                source="MANUAL",
            )
        )
        s.add(
            WritingStyleORM(
                id=style_id,
                name="外风格",
                owner_id=owner,
                current_version_id=v_id,
            )
        )
        await s.commit()
    return v_id


def _install_send_task_spy() -> tuple[dict, object]:
    """Wrap the (already-stubbed) Celery ``send_task`` to capture the forwarded
    positional args. Returns ``(captured, real)``: install the spy as
    ``celery_app.send_task`` and restore ``real`` in a ``finally``."""
    captured: dict = {}
    real = celery_app.send_task

    def spy(*a, **k):
        # Route calls send_task(name, args=[...]); capture the args list.
        captured["args"] = list(k.get("args", a[1] if len(a) > 1 else []))
        return real(*a, **k)

    celery_app.send_task = spy  # type: ignore[assignment]
    return captured, real


async def test_diagnose_style_route_forwards_baseline_override(
    app_client, seeded_prereqs
):
    """AC-14 — ``style_version_id`` in the body is forwarded as the trailing
    ``base_version_id_json`` arg (JSON-quoted uuid), not silently dropped."""
    _app, client, _engine = app_client
    from app.infrastructure.db import session as db_session

    factory = db_session._session_factory
    _task_id, version_id = await _seed_task_version(factory, seeded_prereqs)
    v2_id = await _seed_same_style_version(factory, seeded_prereqs)

    captured, real = _install_send_task_spy()
    try:
        resp = await client.post(
            f"/v1/article-versions/{version_id}/diagnose-style",
            json={"style_version_id": str(v2_id)},
        )
    finally:
        celery_app.send_task = real  # type: ignore[assignment]

    assert resp.status_code == 202, resp.text
    forwarded = captured["args"]
    assert forwarded[1] == str(version_id)
    # Trailing base_version_id_json arg (index 5) = JSON-quoted V2.
    assert forwarded[5] == json.dumps(str(v2_id))


async def test_diagnose_style_route_omits_baseline_defaults_null(
    app_client, seeded_prereqs
):
    """No ``style_version_id`` → trailing arg = ``json.dumps(None)`` ("null") →
    worker falls back to ``task.style_version_id`` (byte-identical pre-AC-14
    behaviour). Guards backward compat for older 5-field callers via the UI."""
    _app, client, _engine = app_client
    from app.infrastructure.db import session as db_session

    factory = db_session._session_factory
    _task_id, version_id = await _seed_task_version(factory, seeded_prereqs)

    captured, real = _install_send_task_spy()
    try:
        resp = await client.post(
            f"/v1/article-versions/{version_id}/diagnose-style", json={}
        )
    finally:
        celery_app.send_task = real  # type: ignore[assignment]

    assert resp.status_code == 202, resp.text
    assert captured["args"][5] == json.dumps(None)


async def test_diagnose_style_route_rejects_cross_style_baseline(
    app_client, seeded_prereqs
):
    """A baseline version belonging to a DIFFERENT style → 422 before fan-out
    (mirrors /rework). No Celery message is sent."""
    _app, client, _engine = app_client
    from app.infrastructure.db import session as db_session

    factory = db_session._session_factory
    _task_id, version_id = await _seed_task_version(factory, seeded_prereqs)
    foreign_v = await _seed_foreign_style_version(factory)

    captured, real = _install_send_task_spy()
    try:
        resp = await client.post(
            f"/v1/article-versions/{version_id}/diagnose-style",
            json={"style_version_id": str(foreign_v)},
        )
    finally:
        celery_app.send_task = real  # type: ignore[assignment]

    assert resp.status_code == 422, resp.text
    # Cross-style rejection short-circuits before fan-out.
    assert captured.get("args") is None
