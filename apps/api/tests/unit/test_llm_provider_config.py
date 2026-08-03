"""Unit tests for LlmProviderConfig — 一模态一配置 (migration 0023)."""
from __future__ import annotations

import pytest

from app.application.commands.llm_provider import (
    CreateProviderConfigCommand,
    CreateProviderConfigHandler,
)
from app.domain.llm.provider_config import LlmProviderConfig
from app.domain.shared.errors import ValidationError


def _mk(**kw) -> LlmProviderConfig:
    return LlmProviderConfig(
        display_name="x", base_url="https://a.com/v1", api_key_ciphertext="k", **kw
    )


class TestModalityConfig:
    def test_text_defaults(self):
        c = _mk(model_name="glm-4-plus")
        assert c.modality == "TEXT"
        ts = c.text_settings()
        assert ts["temperature"] == 0.7
        assert ts["max_tokens"] == 2048
        assert ts["thinking_enabled"] is True
        assert ts["timeout_seconds"] == 60

    def test_text_settings_override(self):
        c = _mk(model_name="glm-4-plus", settings={"temperature": 0.3, "max_tokens": 8192})
        assert c.text_settings()["temperature"] == 0.3
        assert c.text_settings()["max_tokens"] == 8192
        assert c.text_settings()["thinking_enabled"] is True  # default kept

    def test_image_config(self):
        c = _mk(
            modality="IMAGE",
            model_name="image-01",
            settings={"aspect_ratio": "16:9", "response_format": "url", "n": 2},
        )
        assert c.modality == "IMAGE"
        assert c.settings["aspect_ratio"] == "16:9"
        assert c.model_name == "image-01"

    def test_bad_modality_raises(self):
        with pytest.raises(ValidationError):
            _mk(modality="FOO", model_name="x")

    def test_settings_must_be_dict(self):
        with pytest.raises(ValidationError):
            _mk(model_name="x", settings="not-a-dict")  # type: ignore[arg-type]

    def test_models_is_str_list(self):
        c = _mk(
            modality="IMAGE", model_name="image-01", models=["image-01", "image-01-live"]
        )
        assert c.models == ["image-01", "image-01-live"]

    def test_text_temperature_out_of_range_raises(self):
        with pytest.raises(ValidationError):
            _mk(model_name="x", settings={"temperature": 5.0})

    def test_empty_model_name_allowed(self):
        # 配置可暂无模型(model_name 空);build_chat_model 时才报错。
        c = _mk(model_name="")
        assert c.model_name == ""


class _CapturingRepo:
    def __init__(self):
        self.added: list[LlmProviderConfig] = []

    async def add(self, config: LlmProviderConfig) -> None:
        self.added.append(config)


@pytest.mark.asyncio
async def test_create_command_persists_modality_settings() -> None:
    repo = _CapturingRepo()
    handler = CreateProviderConfigHandler(repo=repo)  # type: ignore[arg-type]
    cmd = CreateProviderConfigCommand(
        display_name="MiniMax 图像",
        preset_key="MINIMAX",
        modality="IMAGE",
        base_url="https://api.minimaxi.com/v1",
        api_key="sk-plaintext-supersecret",
        model_name="image-01",
        models=["image-01", "image-01-live"],
        settings={"aspect_ratio": "3:4", "response_format": "url", "n": 1},
        allow_private_network=False,
    )
    out = await handler.execute(cmd)
    assert len(repo.added) == 1
    saved = repo.added[0]
    assert saved.modality == "IMAGE"
    assert saved.model_name == "image-01"
    assert saved.models == ["image-01", "image-01-live"]
    assert saved.settings["aspect_ratio"] == "3:4"
    assert out.modality == "IMAGE"


@pytest.mark.asyncio
async def test_create_command_legacy_minimal_still_works() -> None:
    # Minimal construction (no settings/models) — domain fills defaults.
    repo = _CapturingRepo()
    handler = CreateProviderConfigHandler(repo=repo)  # type: ignore[arg-type]
    cmd = CreateProviderConfigCommand(
        display_name="GLM 文本",
        preset_key="GLM",
        modality="TEXT",
        base_url="https://open.bigmodel.cn/api/paas/v4",
        api_key="sk-plaintext-supersecret",
        model_name="glm-4-plus",
    )
    out = await handler.execute(cmd)
    assert out.modality == "TEXT"
    assert out.model_name == "glm-4-plus"
    assert out.text_settings()["temperature"] == 0.7
