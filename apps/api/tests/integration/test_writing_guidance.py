"""Integration tests for writing_guidance (创作指引) — migration 0012.

Covers the full HTTP → DB → detail round-trip for the per-task free-text
guidance column, plus the schema-layer ``max_length=200`` guard. The
prompt-injection contract (every actor's system prompt carries it) is
pinned in the unit test ``test_role_instruction.py::test_writing_guidance_*``.
"""
from __future__ import annotations

import pytest


@pytest.mark.asyncio
async def test_create_task_with_writing_guidance_persists_and_returned(
    app_client, seeded_prereqs
):
    """POST /v1/tasks with writing_guidance stores it; GET detail echoes it
    back verbatim (proves ORM ↔ domain ↔ response round-trip)."""
    client = app_client[1]
    guidance = "开头要有悬念，多用短句，避免长难句。"
    resp = await client.post(
        "/v1/tasks",
        json={
            "topic": "带创作指引的任务",
            "style_id": seeded_prereqs["style_id"],
            "llm_provider_config_id": seeded_prereqs["llm_provider_config_id"],
            "writing_guidance": guidance,
        },
    )
    assert resp.status_code == 201, resp.text
    task_id = resp.json()["data"]["id"]

    detail = (await client.get(f"/v1/tasks/{task_id}")).json()["data"]
    assert detail["writing_guidance"] == guidance


@pytest.mark.asyncio
async def test_create_task_without_writing_guidance_returns_null(
    app_client, seeded_prereqs
):
    """Omitting writing_guidance is allowed (non-required); detail returns
    null — the detail card renders 「无」 for this."""
    client = app_client[1]
    resp = await client.post(
        "/v1/tasks",
        json={
            "topic": "不带创作指引的任务",
            "style_id": seeded_prereqs["style_id"],
            "llm_provider_config_id": seeded_prereqs["llm_provider_config_id"],
        },
    )
    assert resp.status_code == 201, resp.text
    task_id = resp.json()["data"]["id"]

    detail = (await client.get(f"/v1/tasks/{task_id}")).json()["data"]
    assert detail["writing_guidance"] is None


@pytest.mark.asyncio
async def test_create_task_writing_guidance_max_length_rejected(
    app_client, seeded_prereqs
):
    """writing_guidance longer than 200 chars is rejected at the schema
    layer (Pydantic max_length → 422), matching the form's maxLength=200."""
    client = app_client[1]
    resp = await client.post(
        "/v1/tasks",
        json={
            "topic": "超长创作指引",
            "style_id": seeded_prereqs["style_id"],
            "llm_provider_config_id": seeded_prereqs["llm_provider_config_id"],
            "writing_guidance": "字" * 201,
        },
    )
    assert resp.status_code == 422, resp.text


@pytest.mark.asyncio
async def test_create_task_writing_guidance_at_max_length_accepted(
    app_client, seeded_prereqs
):
    """Boundary: exactly 200 chars is accepted (off-by-one guard against
    the 422 above)."""
    client = app_client[1]
    guidance = "字" * 200
    resp = await client.post(
        "/v1/tasks",
        json={
            "topic": "恰好200字创作指引",
            "style_id": seeded_prereqs["style_id"],
            "llm_provider_config_id": seeded_prereqs["llm_provider_config_id"],
            "writing_guidance": guidance,
        },
    )
    assert resp.status_code == 201, resp.text
    task_id = resp.json()["data"]["id"]
    detail = (await client.get(f"/v1/tasks/{task_id}")).json()["data"]
    assert detail["writing_guidance"] == guidance
