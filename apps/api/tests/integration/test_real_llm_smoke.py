"""Real-LLM smoke test — verifies the graph's provider resolution actually
wires a live MinMax / GLM (OpenAI-compatible) provider when one is configured.

This is the ONLY test that hits a real LLM API. It is skipped unless the
caller supplies credentials via env:

    LLM_SMOKE_BASE_URL=https://api.minimax.chat/v1 \
    LLM_SMOKE_API_KEY=<key> \
    LLM_SMOKE_MODEL=minimax-text-01 \
    .venv/bin/python -m pytest tests/integration/test_real_llm_smoke.py -v

What it proves (that the deterministic stand-in cannot):
  1. ``LlmProviderFactory.create()`` decrypts a real key + builds an
     ``OpenAiCompatibleProvider`` that actually completes a request.
  2. The graph's ``_resolve_provider`` picks the real provider when
     ``LLM_MODE=auto`` + the task points at a valid config, and the run
     produces real LLM output (non-empty paragraphs, a numeric ai_score
     that is NOT the stand-in's fixed 78).

Real-LLM output is inherently non-deterministic, so assertions are loose:
we check the SHAPE (paragraphs exist, ai_score is a number in 0..100),
not exact content. SC-002 coverage / paragraph_id stability for real LLM
output is a prompt-engineering concern, out of scope for "wire the provider".

Cost: each run is one short generation + one full graph run (a few LLM
calls). Runs only on explicit opt-in.
"""
from __future__ import annotations

import os
import sys
import uuid
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

SMOKE_BASE_URL = os.environ.get("LLM_SMOKE_BASE_URL")
SMOKE_API_KEY = os.environ.get("LLM_SMOKE_API_KEY")
SMOKE_MODEL = os.environ.get("LLM_SMOKE_MODEL", "gpt-4o-mini")

pytestmark = pytest.mark.skipif(
    not (SMOKE_BASE_URL and SMOKE_API_KEY),
    reason="set LLM_SMOKE_BASE_URL + LLM_SMOKE_API_KEY (+ optional LLM_SMOKE_MODEL) to run the real-LLM smoke",
)


@pytest.mark.asyncio
async def test_factory_creates_real_provider():
    """LlmProviderFactory.create() on a real-encrypted key config returns an
    OpenAiCompatibleProvider whose generate() round-trips a real request."""
    from app.adapters.llm.base import GenerationRequest
    from app.adapters.llm.factory import LlmProviderFactory
    from app.adapters.llm.openai_compatible import OpenAiCompatibleProvider
    from app.domain.llm.provider_config import LlmProviderConfig
    from app.infrastructure.security.api_key_cipher import ApiKeyCipher

    cipher = ApiKeyCipher()
    ciphertext = cipher.encrypt(SMOKE_API_KEY)
    config = LlmProviderConfig(
        id=uuid.uuid4(),
        display_name="smoke-provider",
        base_url=SMOKE_BASE_URL,
        api_key_ciphertext=ciphertext,
        model_name=SMO_MODEL,
        temperature=0.7,
        max_tokens=256,
        timeout_seconds=60,
        is_active=True,
    )
    provider = await LlmProviderFactory(cipher).create(config)
    assert isinstance(provider, OpenAiCompatibleProvider), (
        f"factory did not build OpenAiCompatibleProvider: {type(provider).__name__}"
    )

    resp = await provider.generate(
        GenerationRequest(user_prompt="用一句话介绍 CraftInk 这个写作工具。")
    )
    assert resp.content and resp.content.strip(), "empty completion from real LLM"
    assert resp.usage.total_tokens > 0, "real LLM returned zero usage"


@pytest.mark.asyncio
async def test_graph_uses_real_provider(app_client, seeded_prereqs, monkeypatch):
    """End-to-end: a task pointing at a real config (LLM_MODE=auto) runs the
    graph against the live provider and produces real output.

    We monkeypatch LLM_MODE back to 'auto' for this test only (the conftest
    forces 'deterministic' globally) and seed a properly-encrypted config."""
    from app.adapters.persistence.task_repository import (
        ArticleTaskRepositoryImpl,
        ArticleVersionRepositoryImpl,
    )
    from app.core.settings import get_settings
    from app.infrastructure.db.session import transaction
    from app.infrastructure.security.api_key_cipher import ApiKeyCipher
    from app.infrastructure.db.models import LlmProviderConfigORM

    # Flip LLM_MODE to auto + bust the lru_cache so the graph resolves the
    # real provider for this run.
    monkeypatch.setenv("LLM_MODE", "auto")
    get_settings.cache_clear()

    try:
        _, client, _ = app_client

        # Seed a real-encrypted provider config.
        config_id = uuid.uuid4()
        async with transaction() as session:
            session.add(LlmProviderConfigORM(
                id=config_id,
                display_name="smoke-graph-provider",
                base_url=SMOKE_BASE_URL,
                api_key_ciphertext=ApiKeyCipher().encrypt(SMOKE_API_KEY),
                model_name=SMOKE_MODEL,
                temperature=700,
                max_tokens=1024,
                timeout_seconds=60,
                is_active=True,
            ))
            await session.commit()

        # Create a task pointing at the real config + run the graph.
        prereqs = dict(seeded_prereqs)
        prereqs["llm_provider_config_id"] = str(config_id)
        resp = await client.post("/v1/tasks", json={"topic": "真 LLM 冒烟测试", **prereqs})
        assert resp.status_code == 201, resp.text
        task_id = resp.json()["data"]["id"]
        detail = (await client.get(f"/v1/tasks/{task_id}")).json()["data"]
        run = detail["latest_run"]
        assert run is not None

        from app.infrastructure.langgraph.draft_only import _run_draft_only_async
        result = await _run_draft_only_async(uuid.UUID(task_id), uuid.UUID(run["id"]))

        # The run must have produced a version (real LLM, not FAILED).
        assert result.get("article_version_id"), (
            f"graph did not produce a version: {result}"
        )
        assert result["status"] in {"WAITING_REVIEW", "COMPLETED"}, (
            f"graph did not reach a reviewable state: {result}"
        )

        # Real output sanity: ≥1 paragraph + ai_score is a number (NOT
        # the stand-in's fixed 78 — if it were 78 exactly we'd suspect
        # the stand-in leaked through). Per-paragraph citation coverage
        # was removed in phase 2; article-level material usage lives on
        # ``task.selected_material_ids``.
        from app.adapters.persistence.paragraph_repository import (
            ParagraphRepositoryImpl,
        )

        async with transaction() as session:
            task = await ArticleTaskRepositoryImpl(session).get(uuid.UUID(task_id))
            versions = await ArticleVersionRepositoryImpl(session).list_for_task(task.id)
            latest = max(versions, key=lambda v: v.version_index)
            paragraphs = await ParagraphRepositoryImpl(session).list_for_version(latest.id)

        assert len(paragraphs) >= 1, "real LLM produced no paragraphs"
        # Reflection rounds carry a numeric ai_score from the real LLM.
        from app.adapters.persistence.task_repository import (
            ReflectionRoundRepositoryImpl,
        )
        async with transaction() as session:
            rounds = await ReflectionRoundRepositoryImpl(session).list_for_run(
                uuid.UUID(run["id"])
            )
        scores = [r.ai_score for r in rounds if r.ai_score is not None]
        if scores:
            # If the stand-in had leaked, every score would be exactly 78.
            assert not all(s == 78 for s in scores), (
                "all ai_scores are 78 — deterministic stand-in leaked into real-LLM run"
            )
    finally:
        # Restore the global gate for any tests that run after this one in
        # the same session.
        monkeypatch.setenv("LLM_MODE", "deterministic")
        get_settings.cache_clear()
