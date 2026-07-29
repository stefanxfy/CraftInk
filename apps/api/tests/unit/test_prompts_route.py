"""Unit tests for the prompt handlers in
``app.application.commands.prompts``.

These exercise the validation rules end-to-end through the command
layer (the route layer just translates wire → command → response,
so testing here is sufficient and avoids standing up a FastAPI app).
The DB is mocked via an in-memory stub repository so the tests stay
fast and DB-free.
"""
from __future__ import annotations

import sys
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from typing import Optional

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from app.application.commands.prompts import (
    GetPromptCommand,
    GetPromptHandler,
    ListPromptsCommand,
    ListPromptsHandler,
    RestorePromptCommand,
    RestorePromptHandler,
    UpdatePromptCommand,
    UpdatePromptHandler,
)
from app.domain.shared.errors import NotFoundError, ValidationError
from app.infrastructure.prompts.cache import cache


# ---------------------------------------------------------------------
# In-memory repository stub — mirrors PromptRepositoryImpl's contract
# enough for handler tests; avoids needing real SQLAlchemy.
# ---------------------------------------------------------------------


class FakePromptRepo:
    def __init__(self) -> None:
        self.rows: dict[str, SimpleNamespace] = {}

    async def list_all(self) -> list[SimpleNamespace]:
        return list(self.rows.values())

    async def get(self, key: str) -> Optional[SimpleNamespace]:
        return self.rows.get(key)

    async def upsert(
        self,
        *,
        key: str,
        text: str,
        description: str,
    ) -> SimpleNamespace:
        existing = self.rows.get(key)
        if existing is None:
            existing = SimpleNamespace(
                key=key,
                value_json={"text": text},
                description=description,
                updated_at=datetime.now(timezone.utc),
            )
            self.rows[key] = existing
        else:
            existing.value_json = {"text": text}
            existing.description = description
            existing.updated_at = datetime.now(timezone.utc)
        return existing


@pytest.fixture(autouse=True)
def reset_module_cache():
    """Don't let cache leaks between tests pollute the assertions."""
    cache._entries.clear()
    cache._missed.clear()
    yield
    cache._entries.clear()
    cache._missed.clear()


# ---------------------------------------------------------------------
# ListPromptsHandler
# ---------------------------------------------------------------------


@pytest.mark.asyncio
async def test_list_returns_all_eight_keys() -> None:
    repo = FakePromptRepo()
    res = await ListPromptsHandler(repo=repo).execute(ListPromptsCommand())
    assert len(res.items) == 8
    keys = {row["key"] for row in res.items}
    assert "prompt.extract_style.system" in keys
    assert "prompt.optimize_style.system" in keys
    assert "prompt.actor.format.rubric" in keys
    assert "prompt.actor.format.paragraph_mode" in keys


@pytest.mark.asyncio
async def test_list_merges_updated_at_from_db_rows() -> None:
    repo = FakePromptRepo()
    repo.rows["prompt.actor.format.rubric"] = SimpleNamespace(
        key="prompt.actor.format.rubric",
        value_json={"text": "x"},
        description="",
        updated_at=datetime(2026, 1, 1, tzinfo=timezone.utc),
    )
    res = await ListPromptsHandler(repo=repo).execute(ListPromptsCommand())
    rubric = next(r for r in res.items if r["key"] == "prompt.actor.format.rubric")
    other = next(r for r in res.items if r["key"] != "prompt.actor.format.rubric")
    assert rubric["updated_at"] == "2026-01-01T00:00:00+00:00"
    assert other["updated_at"] is None


# ---------------------------------------------------------------------
# GetPromptHandler
# ---------------------------------------------------------------------


@pytest.mark.asyncio
async def test_get_returns_full_detail() -> None:
    repo = FakePromptRepo()
    res = await GetPromptHandler(repo=repo).execute(
        GetPromptCommand(key="prompt.actor.format.rubric")
    )
    assert res.key == "prompt.actor.format.rubric"
    assert "自评维度" in res.text  # cache hit on registry default
    assert res.risk_level == "moderate"


@pytest.mark.asyncio
async def test_get_unknown_key_raises_not_found() -> None:
    repo = FakePromptRepo()
    with pytest.raises(NotFoundError):
        await GetPromptHandler(repo=repo).execute(
            GetPromptCommand(key="prompt.does.not.exist")
        )


@pytest.mark.asyncio
async def test_get_returns_cached_value_when_present() -> None:
    cache.set_text("prompt.extract_style.system", "CACHED TEXT")
    repo = FakePromptRepo()
    res = await GetPromptHandler(repo=repo).execute(
        GetPromptCommand(key="prompt.extract_style.system")
    )
    assert res.text == "CACHED TEXT"


@pytest.mark.asyncio
async def test_get_returns_db_value_when_cache_empty() -> None:
    """Regression for the 'saved, then lost after restart' bug.

    When the in-process cache is empty (the lifespan/warm-up load
    failed, or the process just restarted and load hasn't run yet),
    GET must still return the persisted DB value — NOT the registry
    default. The DB row is the source of truth; ``cache.get()``
    silently falls back to the default on a miss and would otherwise
    mask a real save. This test fails against the pre-fix handler
    (which read ``text = cache.get(key)`` unconditionally).
    """
    repo = FakePromptRepo()
    repo.rows["prompt.extract_style.system"] = SimpleNamespace(
        key="prompt.extract_style.system",
        value_json={"text": "persisted-in-db-after-restart"},
        description="",
        updated_at=datetime(2026, 1, 1, tzinfo=timezone.utc),
    )
    # Cache is EMPTY — simulates a fresh boot where the load failed.
    assert cache._entries == {}
    res = await GetPromptHandler(repo=repo).execute(
        GetPromptCommand(key="prompt.extract_style.system")
    )
    assert res.text == "persisted-in-db-after-restart"
    assert res.updated_at == "2026-01-01T00:00:00+00:00"


@pytest.mark.asyncio
async def test_get_returns_db_text_when_present() -> None:
    """A previously-saved DB row's ``text`` is the source of truth for
    what the Drawer shows (NOT the registry default)."""
    repo = FakePromptRepo()
    repo.rows["prompt.actor.format.rubric"] = SimpleNamespace(
        key="prompt.actor.format.rubric",
        value_json={"text": "rubric 自定义文本"},
        description="",
        updated_at=datetime(2026, 1, 1, tzinfo=timezone.utc),
    )
    res = await GetPromptHandler(repo=repo).execute(
        GetPromptCommand(key="prompt.actor.format.rubric")
    )
    assert res.text == "rubric 自定义文本"


# ---------------------------------------------------------------------
# UpdatePromptHandler
# ---------------------------------------------------------------------


@pytest.mark.asyncio
async def test_update_persists_and_writes_through_cache() -> None:
    repo = FakePromptRepo()
    handler = UpdatePromptHandler(repo=repo)
    new_text = "新文案，含一些自定义内容"
    res = await handler.execute(
        UpdatePromptCommand(
            key="prompt.actor.format.rubric",
            text=new_text,
            acknowledge_risk=False,
        )
    )
    assert res.text == new_text
    # DB row exists
    assert repo.rows["prompt.actor.format.rubric"].value_json["text"] == new_text
    # Cache was updated
    assert cache.get("prompt.actor.format.rubric") == new_text


@pytest.mark.asyncio
async def test_update_unknown_key_raises_not_found() -> None:
    repo = FakePromptRepo()
    with pytest.raises(NotFoundError):
        await UpdatePromptHandler(repo=repo).execute(
            UpdatePromptCommand(
                key="prompt.unknown", text="x", acknowledge_risk=False
            )
        )


@pytest.mark.asyncio
async def test_update_rejects_empty_text() -> None:
    repo = FakePromptRepo()
    with pytest.raises(ValidationError):
        await UpdatePromptHandler(repo=repo).execute(
            UpdatePromptCommand(
                key="prompt.extract_style.system",
                text="",
                acknowledge_risk=False,
            )
        )


@pytest.mark.asyncio
async def test_update_advanced_without_ack_rejected() -> None:
    repo = FakePromptRepo()
    with pytest.raises(ValidationError) as exc_info:
        await UpdatePromptHandler(repo=repo).execute(
            UpdatePromptCommand(
                key="prompt.schema.markdown_content.description",
                text="new description",
                acknowledge_risk=False,
            )
        )
    assert exc_info.value.details["code"] == "ADVANCED_PROMPT_REQUIRES_CONFIRMATION"


@pytest.mark.asyncio
async def test_update_advanced_with_ack_succeeds() -> None:
    repo = FakePromptRepo()
    res = await UpdatePromptHandler(repo=repo).execute(
        UpdatePromptCommand(
            key="prompt.schema.markdown_content.description",
            text="新的 description，含 禁止 ## p<n> 等锚点",
            acknowledge_risk=True,
        )
    )
    assert res.text.startswith("新的 description")
    assert cache.get("prompt.schema.markdown_content.description").startswith("新的")


# ---------------------------------------------------------------------
# RestorePromptHandler
# ---------------------------------------------------------------------


@pytest.mark.asyncio
async def test_restore_resets_text_and_cache_to_default() -> None:
    cache.set_text("prompt.actor.format.rubric", "DIRTY")
    repo = FakePromptRepo()
    res = await RestorePromptHandler(repo=repo).execute(
        RestorePromptCommand(key="prompt.actor.format.rubric")
    )
    # Registry default — verbatim
    assert "自评维度" in res.text
    # Cache reset
    assert cache.get("prompt.actor.format.rubric") == res.text
    # DB row exists
    assert repo.rows["prompt.actor.format.rubric"].value_json["text"] == res.text


@pytest.mark.asyncio
async def test_restore_unknown_key_raises_not_found() -> None:
    repo = FakePromptRepo()
    with pytest.raises(NotFoundError):
        await RestorePromptHandler(repo=repo).execute(
            RestorePromptCommand(key="prompt.unknown")
        )


__all__ = []
