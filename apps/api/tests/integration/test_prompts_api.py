"""Integration tests for ``/v1/prompts`` against the real FastAPI app
+ real Postgres ``craftink_test`` DB (per
``tests/integration/conftest.py``).

Covers the full HTTP round-trip:

  - list returns 6 rows
  - detail returns full text + default + risk_level
  - PUT persists to DB AND updates the in-process cache (write-through)
  - PUT on advanced key without ``acknowledge_risk`` → 422
  - PUT on advanced key WITH ``acknowledge_risk`` → 200
  - POST ``/{key}/restore`` reverts to default in DB + cache
  - unknown key on GET / PUT / restore → 404

Note: integration tests use ``app_client`` from conftest, which spins up
a real ASGI client bound to the test DB. We assume alembic migrations
have provisioned ``system_config``.
"""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))


SAFE_KEY = "prompt.extract_style.system"
RUBRIC_KEY = "prompt.actor.format.rubric"
ADVANCED_KEY = "prompt.schema.markdown_content.description"


@pytest.mark.asyncio
async def test_list_returns_seven_rows(app_client) -> None:
    _, client, _ = app_client
    resp = await client.get("/v1/prompts")
    assert resp.status_code == 200, resp.text
    body = resp.json()
    items = body["data"]
    assert len(items) == 7
    keys = {r["key"] for r in items}
    assert SAFE_KEY in keys
    assert RUBRIC_KEY in keys
    assert ADVANCED_KEY in keys
    assert "prompt.actor.format.paragraph_mode" in keys


@pytest.mark.asyncio
async def test_list_rows_have_no_live_text_field(app_client) -> None:
    """The list endpoint is intentionally NOT redacted — but it MUST
    not leak live ``text`` (only ``preview``). Defense in depth."""
    _, client, _ = app_client
    resp = await client.get("/v1/prompts")
    items = resp.json()["data"]
    for row in items:
        assert "text" not in row
        assert "preview" in row
        assert len(row["preview"]) <= 80


@pytest.mark.asyncio
async def test_get_returns_full_detail(app_client) -> None:
    _, client, _ = app_client
    resp = await client.get(f"/v1/prompts/{SAFE_KEY}")
    assert resp.status_code == 200, resp.text
    detail = resp.json()["data"]
    assert detail["key"] == SAFE_KEY
    assert isinstance(detail["text"], str) and len(detail["text"]) > 0
    assert detail["default"] == detail["text"], (
        "with no prior edits, detail.text should equal the registry default"
    )
    assert detail["risk_level"] == "safe"


@pytest.mark.asyncio
async def test_get_unknown_key_returns_404(app_client) -> None:
    _, client, _ = app_client
    resp = await client.get("/v1/prompts/prompt.does.not.exist")
    assert resp.status_code == 404


@pytest.mark.asyncio
async def test_put_persists_and_writes_through_cache(app_client) -> None:
    """PUT → DB row + in-process cache. The next ``GET`` returns the
    new value without a process restart."""
    _, client, _ = app_client
    new_text = "integration-test-write-through"
    resp = await client.put(
        f"/v1/prompts/{SAFE_KEY}",
        json={
            "text": new_text,
            "acknowledge_risk": False,
        },
    )
    assert resp.status_code == 200, resp.text
    detail = (await client.get(f"/v1/prompts/{SAFE_KEY}")).json()["data"]
    assert detail["text"] == new_text
    assert detail["updated_at"] is not None


@pytest.mark.asyncio
async def test_get_returns_db_value_after_cache_cleared(app_client) -> None:
    """End-to-end regression for the 'saved, then lost after restart' bug.

    Simulates a process restart / cold cache by clearing the in-process
    cache after a successful PUT. The GET must still return the
    persisted value, because ``GetPromptHandler`` reads the DB row as
    the source of truth (not ``cache.get()``, which falls back to the
    registry default on a miss).

    This mirrors the lifespan-load-failed failure mode end-to-end
    through the real HTTP stack. It fails against the pre-fix handler.
    """
    from app.infrastructure.prompts.cache import cache as prompt_cache

    _, client, _ = app_client
    saved_text = "survives-cache-clear-simulating-restart"
    resp = await client.put(
        f"/v1/prompts/{SAFE_KEY}",
        json={"text": saved_text, "acknowledge_risk": False},
    )
    assert resp.status_code == 200, resp.text

    # Simulate a fresh boot where the cache is empty.
    prompt_cache._entries.clear()
    assert prompt_cache._entries == {}

    detail = (await client.get(f"/v1/prompts/{SAFE_KEY}")).json()["data"]
    assert detail["text"] == saved_text, (
        "GET must read the persisted DB row when the cache is empty, "
        "not fall back to the registry default"
    )
    assert detail["updated_at"] is not None


@pytest.mark.asyncio
async def test_put_advances_updated_at_on_subsequent_edit(app_client) -> None:
    """Regression: ``updated_at`` must advance on every PUT, not freeze
    at INSERT time.

    ``SystemConfig.updated_at`` only has an INSERT-time default
    (``server_default=func.now()`` + ``default_factory``); neither fires
    on UPDATE. Without the explicit refresh in ``upsert``'s update
    branch, the column stays at the INSERT timestamp, so the UI's
    "上次更新" column never moves after the first edit.

    This is DB-level — the unit-test ``FakePromptRepo`` already sets
    ``updated_at`` itself, so only an integration test catches it.
    """
    import asyncio

    _, client, _ = app_client
    # First PUT — INSERT path.
    r1 = await client.put(
        f"/v1/prompts/{SAFE_KEY}",
        json={"text": "first edit", "acknowledge_risk": False},
    )
    assert r1.status_code == 200
    first_at = r1.json()["data"]["updated_at"]
    assert first_at is not None

    # Second PUT — UPDATE path. Sleep so the timestamps can't collide
    # at the DB's resolution.
    await asyncio.sleep(0.2)
    r2 = await client.put(
        f"/v1/prompts/{SAFE_KEY}",
        json={"text": "second edit", "acknowledge_risk": False},
    )
    assert r2.status_code == 200
    second_at = r2.json()["data"]["updated_at"]

    # ISO-8601 UTC strings compare lexicographically == chronologically.
    assert second_at > first_at, (
        f"updated_at must advance on re-edit; first={first_at} second={second_at}"
    )

    # And the list endpoint reflects the latest timestamp too.
    listing = (await client.get("/v1/prompts")).json()["data"]
    row = next(r for r in listing if r["key"] == SAFE_KEY)
    assert row["updated_at"] == second_at


@pytest.mark.asyncio
async def test_put_rejects_empty_text(app_client) -> None:
    _, client, _ = app_client
    resp = await client.put(
        f"/v1/prompts/{SAFE_KEY}",
        json={"text": "", "acknowledge_risk": False},
    )
    assert resp.status_code == 422  # pydantic min_length=1


@pytest.mark.asyncio
async def test_put_advanced_without_ack_rejected(app_client) -> None:
    _, client, _ = app_client
    resp = await client.put(
        f"/v1/prompts/{ADVANCED_KEY}",
        json={
            "text": "schema desc — bad edit",
            "acknowledge_risk": False,
        },
    )
    assert resp.status_code == 422, resp.text
    body = resp.json()
    assert body["error"]["code"] == "VALIDATION_ERROR"
    assert body["error"]["details"]["code"] == "ADVANCED_PROMPT_REQUIRES_CONFIRMATION"


@pytest.mark.asyncio
async def test_put_advanced_with_ack_succeeds(app_client) -> None:
    _, client, _ = app_client
    new_text = (
        "段落正文（Markdown，完整不截断）。\n"
        "必须是纯字符串，禁止把 JSON 嵌入此字段。\n"
        "章节标题必须是自然语言短句。"
    )
    resp = await client.put(
        f"/v1/prompts/{ADVANCED_KEY}",
        json={
            "text": new_text,
            "acknowledge_risk": True,
        },
    )
    assert resp.status_code == 200, resp.text
    # verify it stuck
    detail = (await client.get(f"/v1/prompts/{ADVANCED_KEY}")).json()["data"]
    assert detail["text"] == new_text


@pytest.mark.asyncio
async def test_put_unknown_key_returns_404(app_client) -> None:
    _, client, _ = app_client
    resp = await client.put(
        "/v1/prompts/prompt.unknown.key",
        json={"text": "x", "acknowledge_risk": False},
    )
    # NotFoundError → FastAPI maps to 404
    assert resp.status_code == 404


@pytest.mark.asyncio
async def test_restore_reverts_to_default(app_client) -> None:
    _, client, _ = app_client
    # First write a dirty value
    dirty = "this is a dirty value — should be reverted"
    r1 = await client.put(
        f"/v1/prompts/{SAFE_KEY}",
        json={"text": dirty, "acknowledge_risk": False},
    )
    assert r1.status_code == 200

    # Restore
    r2 = await client.post(f"/v1/prompts/{SAFE_KEY}/restore")
    assert r2.status_code == 200, r2.text
    body = r2.json()["data"]
    assert body["text"] != dirty
    # Should match the registry default — non-empty, contains the
    # "文风分析师" marker.
    assert "文风分析师" in body["text"]

    # And the GET reflects the restore.
    detail = (await client.get(f"/v1/prompts/{SAFE_KEY}")).json()["data"]
    assert "文风分析师" in detail["text"]


@pytest.mark.asyncio
async def test_restore_unknown_key_returns_404(app_client) -> None:
    _, client, _ = app_client
    resp = await client.post("/v1/prompts/prompt.unknown.key/restore")
    assert resp.status_code == 404


__all__ = []
