"""Integration tests for the publish task's async core (``_run_publish``).

Drives ``_run_publish`` directly (tests already have an event loop, so the
sync Celery wrapper's ``asyncio.run`` is bypassed). Seeds a COMPLETED task +
version + a PublishJob whose preprocess/render are already SUCCESS (i.e. the
job is AWAITING_CONFIRM, past the one-click chain), plus a wechat credential,
then asserts the third-stage publish behaves.

Regression target (2026-08-01): ``_run_publish`` had a local-variable trap —
``job_status`` was initialised to ``"FAILED"`` and the *success* branch (cred
found, ``mark_publish_running`` called) forgot to reassign it, so every normal
publish was misjudged as FAILED right after marking RUNNING. The DB ended up
with ``publish_status=RUNNING`` forever (frontend stuck on「执行中」, refresh
no-op) while celery returned ``FAILED + error=None`` (no exception in logs).
These tests pin both the happy path (must reach PUBLISHED) and the real-failure
path (publisher.publish raises → publish_error_message populated for the
frontend + PUBLISH_FAILED event emitted).
"""
from __future__ import annotations

import uuid

import pytest
from sqlalchemy import select

from app.adapters.persistence.publish_job_repository import PublishJobRepositoryImpl
from app.application.ports.publisher import PublishResult
from app.infrastructure.db.models import (
    ArticleTaskORM,
    ArticleVersionORM,
    PlatformCredentialORM,
    PublishJobORM,
    TaskEventORM,
    TaskRunORM,
)
from app.worker.tasks.publish import _run_publish


# ---------- seed helpers ----------


async def _seed_completed_task_with_version(
    factory, style_version_id: uuid.UUID
) -> tuple[uuid.UUID, uuid.UUID]:
    """Seed a COMPLETED task + run + version. Returns (task_id, version_id)."""
    task_id = uuid.uuid4()
    run_id = uuid.uuid4()
    version_id = uuid.uuid4()
    async with factory() as s:
        s.add(
            ArticleTaskORM(
                id=task_id,
                topic="发布测试主题",
                status="COMPLETED",
                style_version_id=style_version_id,
                created_by=uuid.uuid4(),
            )
        )
        await s.flush()  # FK order: flush each layer before dependents.
        s.add(TaskRunORM(id=run_id, task_id=task_id, run_index=1, status="COMPLETED"))
        await s.flush()
        s.add(
            ArticleVersionORM(
                id=version_id,
                run_id=run_id,
                task_id=task_id,
                version_index=1,
                title="发布测试版本",
                status="COMPLETED",
            )
        )
        await s.commit()
    return task_id, version_id


async def _seed_ready_publish_job(
    factory, task_id: uuid.UUID, version_id: uuid.UUID
) -> uuid.UUID:
    """Seed a PublishJob whose preprocess + render are already SUCCESS (the
    state ConfirmPublish hands off to ``publish_publish_run``). preview_html
    carries an ``<h1>`` so the title-extraction path is exercised."""
    job_id = uuid.uuid4()
    async with factory() as s:
        s.add(
            PublishJobORM(
                id=job_id,
                article_version_id=version_id,
                task_id=task_id,
                platform="wechat",
                theme_id="moyu-green",
                preprocess_status="SUCCESS",
                render_status="SUCCESS",
                prepared_markdown="# 测试标题\n正文",
                preview_html="<h1>测试标题</h1><p>正文</p>",
            )
        )
        await s.commit()
    return job_id


async def _seed_wechat_credential(factory) -> None:
    async with factory() as s:
        s.add(
            PlatformCredentialORM(
                platform="wechat",
                app_id="wx_test",
                app_secret_ciphertext="enc:stub",  # publisher is mocked; never decrypted
            )
        )
        await s.commit()


async def _fetch_events(
    factory, task_id: uuid.UUID, type_: str
) -> list[TaskEventORM]:
    """Read ``task_events`` rows for this task+type in a fresh session."""
    async with factory() as s:
        stmt = (
            select(TaskEventORM)
            .where(TaskEventORM.task_id == task_id, TaskEventORM.type == type_)
            .order_by(TaskEventORM.sequence)
        )
        return list((await s.execute(stmt)).scalars().all())


class _FakePublisher:
    """Returns a fixed media_id — stands in for the wechat draft/add flow."""

    platform = "wechat"

    def __init__(self, *, media_id: str = "media-123") -> None:
        self._media_id = media_id

    async def publish(self, req):  # noqa: ANN001, ANN201
        return PublishResult(platform="wechat", media_id=self._media_id)


class _BoomPublisher:
    """Simulates a real publish failure (e.g. token exchange / draft/add)."""

    platform = "wechat"

    async def publish(self, req):  # noqa: ANN001, ANN201
        raise RuntimeError("wechat token 换取失败: invalid appsecret")


def _patch_factory(monkeypatch, publisher):
    """Make ``PublisherFactory().build(...)`` return ``publisher``.

    ``_run_publish`` does a function-local ``from ... import PublisherFactory``
    which resolves the module attribute at call time, so patching the module
    attribute is the correct seam (mirrors the diagnose-style publish patch)."""

    class _FakeFactory:
        def __init__(self, *args, **kwargs) -> None:
            pass

        def build(self, *, platform, app_id, app_secret_ciphertext):
            return publisher

    monkeypatch.setattr(
        "app.adapters.publishing.factory.PublisherFactory", _FakeFactory
    )


# ---------- happy path (regression for the dead-loop bug) ----------


async def test_run_publish_happy_path_marks_published(
    app_client, seeded_prereqs, monkeypatch
):
    """Normal publish (prereq SUCCESS + credential present) must reach
    PUBLISHED. Before the fix, the success branch forgot to reassign
    ``job_status``, so this path returned FAILED while the DB stayed RUNNING
    — the exact「永远执行中」symptom."""
    from app.infrastructure.db import session as db_session

    factory = db_session._session_factory
    style_version_id = uuid.UUID(seeded_prereqs["style_version_id"])
    task_id, version_id = await _seed_completed_task_with_version(
        factory, style_version_id
    )
    job_id = await _seed_ready_publish_job(factory, task_id, version_id)
    await _seed_wechat_credential(factory)

    _patch_factory(monkeypatch, _FakePublisher(media_id="media-123"))

    result = await _run_publish(str(job_id))

    # Regression: pre-fix this was {"status": "FAILED", "error": None}.
    assert result["status"] == "PUBLISHED", result
    assert result["media_id"] == "media-123"
    assert result.get("error") in (None,)  # no error key on success

    # DB landed in the terminal SUCCESS state (frontend reads publish_status).
    async with factory() as s:
        job = await PublishJobRepositoryImpl(s).get(job_id)
    assert job is not None
    assert job.publish_status == "SUCCESS"
    assert job.status == "PUBLISHED"
    assert job.media_id == "media-123"
    assert job.publish_error_message is None

    # Exactly one PUBLISH_DONE event on the task's WS stream.
    events = await _fetch_events(factory, task_id, "PUBLISH_DONE")
    assert len(events) == 1


# ---------- real-failure path (error message for logs + frontend) ----------


async def test_run_publish_publisher_failure_records_error_message(
    app_client, seeded_prereqs, monkeypatch
):
    """When ``publisher.publish`` raises, the worker must (1) return FAILED with
    a non-empty error, (2) persist ``publish_error_message`` so the frontend's
    「发布失败: ...」Alert renders, and (3) emit PUBLISH_FAILED. Pre-fix this
    path was the ONLY one that worked — the happy path stole its success by
    accident; this test pins the failure surfacing the user asked for."""
    from app.infrastructure.db import session as db_session

    factory = db_session._session_factory
    style_version_id = uuid.UUID(seeded_prereqs["style_version_id"])
    task_id, version_id = await _seed_completed_task_with_version(
        factory, style_version_id
    )
    job_id = await _seed_ready_publish_job(factory, task_id, version_id)
    await _seed_wechat_credential(factory)

    _patch_factory(monkeypatch, _BoomPublisher())

    result = await _run_publish(str(job_id))

    assert result["status"] == "FAILED", result
    # error message carries the real cause (logged via logger.exception too).
    assert result["error"] is not None
    assert "invalid appsecret" in result["error"]

    # publish_error_message is what PublishPanel.tsx reads to render the Alert.
    async with factory() as s:
        job = await PublishJobRepositoryImpl(s).get(job_id)
    assert job is not None
    assert job.publish_status == "FAILED"
    assert job.publish_error_message is not None
    assert "invalid appsecret" in job.publish_error_message

    # PUBLISH_FAILED event emitted so the frontend invalidates + stops polling.
    events = await _fetch_events(factory, task_id, "PUBLISH_FAILED")
    assert len(events) == 1


# ---------- no-credential path (deterministic, no mocking needed) ----------


async def test_run_publish_without_credential_fails_with_message(
    app_client, seeded_prereqs
):
    """No wechat credential seeded → NO_CREDENTIAL failure. Must return FAILED
    with a non-empty message (frontend「发布失败: 无 wechat 凭据」), NOT deadlock
    on RUNNING. This is the other branch that the pre-fix dead-code fallback
    pretended to cover but never reached."""
    from app.infrastructure.db import session as db_session

    factory = db_session._session_factory
    style_version_id = uuid.UUID(seeded_prereqs["style_version_id"])
    task_id, version_id = await _seed_completed_task_with_version(
        factory, style_version_id
    )
    job_id = await _seed_ready_publish_job(factory, task_id, version_id)
    # NOTE: intentionally no _seed_wechat_credential() call.

    result = await _run_publish(str(job_id))

    assert result["status"] == "FAILED", result
    assert result["error"] is not None
    assert "凭据" in result["error"]

    async with factory() as s:
        job = await PublishJobRepositoryImpl(s).get(job_id)
    assert job is not None
    assert job.publish_status == "FAILED"  # not stuck on RUNNING
    assert job.publish_error_message is not None
