"""Integration test: rework with diagnose_style fans out the diagnosis task (P6).

P3 left the /rework → diagnose_style_run wiring covered only by code review
(conftest stubs ``send_task``). This spies on ``celery_app.send_task`` to
assert that when the human checks「诊断并进化写作风格」, BOTH the rework run
task AND the diagnosis task are fanned out — and that the run is NOT blocked
(the POST returns 202 immediately).
"""
from __future__ import annotations

import json
import uuid
from types import SimpleNamespace

from app.infrastructure.celery.app import celery_app
from app.infrastructure.db import session as db_session
from app.infrastructure.db.models import (
    ArticleTaskORM,
    ArticleVersionORM,
    ParagraphORM,
    TaskRunORM,
)


async def _seed_reworkable_task(prereqs):
    """Seed task (WAITING_REVIEW) + a completed run + the version under review
    + one paragraph. Returns (task_id, version_id)."""
    factory = db_session._session_factory
    style_version_id = uuid.UUID(prereqs["style_version_id"])
    provider_id = uuid.UUID(prereqs["llm_provider_config_id"])
    task_id = uuid.uuid4()
    run_id = uuid.uuid4()
    version_id = uuid.uuid4()
    async with factory() as s:
        s.add(
            ArticleTaskORM(
                id=task_id,
                topic="fanout 测试",
                status="WAITING_REVIEW",
                style_version_id=style_version_id,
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
                title="fanout",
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
                content_md="## 引言\n这玩意儿挺牛的。",
            )
        )
        await s.commit()
    return task_id, version_id


async def _post_rework(client, version_id, body):
    """POST /rework with a send_task spy; return (response, [task names sent])."""
    sent: list[str] = []
    real_send = celery_app.send_task

    def spy(name, args=None, kwargs=None, **_kw):
        sent.append(name)
        return SimpleNamespace(id=f"fake-{name}")

    celery_app.send_task = spy
    try:
        resp = await client.post(
            f"/v1/article-versions/{version_id}/rework", json=body
        )
    finally:
        celery_app.send_task = real_send
    return resp, sent


async def test_rework_with_diagnose_fans_out_both_tasks(app_client, seeded_prereqs):
    _app, client, _engine = app_client
    _task_id, version_id = await _seed_reworkable_task(seeded_prereqs)
    resp, sent = await _post_rework(client, version_id, {
        "requested_reflection_rounds": 2,
        "rework_suggestion": "正文语气太随意，缺乏专业感",
        "diagnose_style": True,
        "diagnose_paragraph_ids": ["p1"],
    })
    assert resp.status_code == 202, resp.text
    assert "app.worker.tasks.run_task.run_task_run" in sent
    assert "app.worker.tasks.diagnose_style.diagnose_style_run" in sent


async def test_rework_with_diagnose_and_overrides_propagates_through_celery_args(
    app_client, seeded_prereqs
):
    """US5 self-evolving — when the reviewer checks「诊断并进化写作风格」 AND
    picks a provider / thinking mode, the values reach the diagnose Celery
    task as JSON-encoded positional args. The route validates provider
    existence first; conftest already seeded an active provider, so this
    test focuses on argument propagation, not validation."""
    _app, client, _engine = app_client
    _task_id, version_id = await _seed_reworkable_task(seeded_prereqs)
    provider_id = seeded_prereqs["llm_provider_config_id"]

    sent: list[tuple[str, list]] = []
    real_send = celery_app.send_task

    def spy(name, args=None, kwargs=None, **_kw):
        sent.append((name, args or []))
        return SimpleNamespace(id=f"fake-{name}")

    celery_app.send_task = spy
    try:
        resp = await client.post(
            f"/v1/article-versions/{version_id}/rework",
            json={
                "requested_reflection_rounds": 2,
                "rework_suggestion": "请加强事实标注",
                "diagnose_style": True,
                "diagnose_paragraph_ids": ["p1"],
                "diagnose_provider_id": provider_id,
                "diagnose_enable_thinking": False,
            },
        )
    finally:
        celery_app.send_task = real_send

    assert resp.status_code == 202, resp.text
    diag_args = [
        a for n, a in sent if n == "app.worker.tasks.diagnose_style.diagnose_style_run"
    ][0]
    # args: [task_id, version_id, paragraph_ids_json, provider_id_json,
    # enable_thinking_json, base_version_id_json]
    assert len(diag_args) == 6  # AC-14 — trailing baseline arg always present from rework path
    assert diag_args[2] == '["p1"]'
    assert diag_args[3] == json.dumps(provider_id)
    assert diag_args[4] == "false"
    # AC-14 — no explicit baseline → handler resolves the task pin and
    # forwards it as args[5].
    assert diag_args[5] == json.dumps(seeded_prereqs["style_version_id"])


async def test_rework_with_diagnose_no_overrides_sends_json_null(
    app_client, seeded_prereqs
):
    """US5 self-evolving — when diagnose_provider_id / diagnose_enable_thinking
    are absent, the route fans out ``"null"`` (JSON-encoded None) so the
    worker can parse the positionals unconditionally. Pre-existing callers
    that don't supply overrides stay green (the worker treats ``"null"``
    as no-override and falls back to task-pinned provider + construction-
    time default thinking)."""
    _app, client, _engine = app_client
    _task_id, version_id = await _seed_reworkable_task(seeded_prereqs)

    sent: list[tuple[str, list]] = []
    real_send = celery_app.send_task

    def spy(name, args=None, kwargs=None, **_kw):
        sent.append((name, args or []))
        return SimpleNamespace(id=f"fake-{name}")

    celery_app.send_task = spy
    try:
        resp = await client.post(
            f"/v1/article-versions/{version_id}/rework",
            json={
                "requested_reflection_rounds": 2,
                "rework_suggestion": "语气太随意",
                "diagnose_style": True,
                "diagnose_paragraph_ids": ["p1"],
            },
        )
    finally:
        celery_app.send_task = real_send

    assert resp.status_code == 202, resp.text
    diag_args = [
        a for n, a in sent if n == "app.worker.tasks.diagnose_style.diagnose_style_run"
    ][0]
    assert diag_args[3] == "null"
    assert diag_args[4] == "null"
    # AC-14 — omitted baseline → args[5] carries the resolved task pin (NOT
    # "null"; the handler resolves the default so the worker re-validates a
    # concrete id). The "null" trailing default only applies to legacy 5-arg
    # Celery messages that predate this column.
    assert len(diag_args) == 6
    assert diag_args[5] == json.dumps(seeded_prereqs["style_version_id"])


async def test_rework_with_unknown_diagnose_provider_returns_404(
    app_client, seeded_prereqs
):
    """US5 self-evolving — bogus ``diagnose_provider_id`` must surface as
    a 404 BEFORE the rework commits, so the reviewer isn't left with a
    queued rework + broken diagnosis (and the worker doesn't burn a slot)."""
    _app, client, _engine = app_client
    _task_id, version_id = await _seed_reworkable_task(seeded_prereqs)
    bogus = str(uuid.uuid4())
    resp = await client.post(
        f"/v1/article-versions/{version_id}/rework",
        json={
            "requested_reflection_rounds": 2,
            "rework_suggestion": "x",
            "diagnose_style": True,
            "diagnose_paragraph_ids": ["p1"],
            "diagnose_provider_id": bogus,
        },
    )
    assert resp.status_code == 404, resp.text
    assert bogus in resp.text


async def test_rework_without_diagnose_does_not_fan_out_diagnosis(
    app_client, seeded_prereqs
):
    _app, client, _engine = app_client
    _task_id, version_id = await _seed_reworkable_task(seeded_prereqs)
    resp, sent = await _post_rework(
        client,
        version_id,
        {"requested_reflection_rounds": 2, "rework_suggestion": "语气太随意"},
    )
    assert resp.status_code == 202, resp.text
    assert "app.worker.tasks.run_task.run_task_run" in sent
    assert "app.worker.tasks.diagnose_style.diagnose_style_run" not in sent


async def test_diagnose_style_endpoint_fans_out_without_rework(
    app_client, seeded_prereqs
):
    """POST /article-versions/{id}/diagnose-style (independent of rework) fans
    out diagnose_style_run WITHOUT creating a run or touching task status —
    only the diagnosis task fires, never run_task_run."""
    _app, client, _engine = app_client
    _task_id, version_id = await _seed_reworkable_task(seeded_prereqs)

    sent: list[tuple[str, list]] = []
    real_send = celery_app.send_task

    def spy(name, args=None, kwargs=None, **_kw):
        sent.append((name, args or []))
        return SimpleNamespace(id=f"fake-{name}")

    celery_app.send_task = spy
    try:
        resp = await client.post(
            f"/v1/article-versions/{version_id}/diagnose-style",
            json={"paragraph_ids": ["p1"]},
        )
    finally:
        celery_app.send_task = real_send

    assert resp.status_code == 202, resp.text
    names = [n for n, _ in sent]
    assert "app.worker.tasks.diagnose_style.diagnose_style_run" in names
    assert "app.worker.tasks.run_task.run_task_run" not in names  # does NOT rework
    # args carry task_id + version_id + paragraph_ids json + provider_id json
    # + enable_thinking json + base_version_id json (the last three default
    # to JSON ``null`` so the worker always parses positionals uniformly).
    diag_args = [
        a for n, a in sent if n == "app.worker.tasks.diagnose_style.diagnose_style_run"
    ][0]
    assert diag_args[1] == str(version_id)
    assert diag_args[2] == '["p1"]'
    assert diag_args[3] == "null"
    assert diag_args[4] == "null"
    # AC-14 — the standalone /diagnose-style route (StageTimeline entry) now
    # forwards the trailing ``base_version_id_json`` arg too. No
    # ``style_version_id`` in this body → "null" → worker falls back to the
    # task pin. Lock the 6-arg shape so a future wiring change is caught.
    assert diag_args[5] == "null"
    assert len(diag_args) == 6


async def test_diagnose_style_endpoint_with_overrides_propagates_through_celery_args(
    app_client, seeded_prereqs
):
    """US5 self-evolving — standalone ``/diagnose-style`` route accepts
    ``provider_id`` + ``enable_thinking``; values reach the worker as
    JSON-encoded positional args. Conftest seeds an active provider so
    the route's 404/422 validation passes and the focus stays on
    argument propagation."""
    _app, client, _engine = app_client
    _task_id, version_id = await _seed_reworkable_task(seeded_prereqs)
    provider_id = seeded_prereqs["llm_provider_config_id"]

    sent: list[tuple[str, list]] = []
    real_send = celery_app.send_task

    def spy(name, args=None, kwargs=None, **_kw):
        sent.append((name, args or []))
        return SimpleNamespace(id=f"fake-{name}")

    celery_app.send_task = spy
    try:
        resp = await client.post(
            f"/v1/article-versions/{version_id}/diagnose-style",
            json={
                "paragraph_ids": ["p1"],
                "provider_id": provider_id,
                "enable_thinking": True,
            },
        )
    finally:
        celery_app.send_task = real_send

    assert resp.status_code == 202, resp.text
    diag_args = [
        a for n, a in sent if n == "app.worker.tasks.diagnose_style.diagnose_style_run"
    ][0]
    assert diag_args[2] == '["p1"]'
    assert diag_args[3] == json.dumps(provider_id)
    assert diag_args[4] == "true"


async def test_diagnose_style_endpoint_unknown_provider_returns_404(
    app_client, seeded_prereqs
):
    """US5 self-evolving — standalone ``/diagnose-style`` validates
    ``provider_id`` up-front (404 on miss) so the worker never receives
    a bogus override. P2 closing: previously this route skipped
    validation entirely — a route-level fan-out with no provider guard."""
    _app, client, _engine = app_client
    _task_id, version_id = await _seed_reworkable_task(seeded_prereqs)
    bogus = str(uuid.uuid4())
    resp = await client.post(
        f"/v1/article-versions/{version_id}/diagnose-style",
        json={"paragraph_ids": ["p1"], "provider_id": bogus},
    )
    assert resp.status_code == 404, resp.text
    assert bogus in resp.text
