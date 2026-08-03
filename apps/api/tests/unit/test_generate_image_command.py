"""Unit tests for GenerateImageHandler (mocks the port — no network)."""
from __future__ import annotations

import pytest

from app.application.commands.generate_image import GenerateImageCommand, GenerateImageHandler
from app.application.ports.image_generation import GeneratedImage, ImageGenerationResult
from app.domain.llm.provider_config import LlmProviderConfig
from app.domain.shared.errors import NotFoundError, ValidationError


class _FakePort:
    def __init__(self) -> None:
        self.last_request = None

    async def generate(self, request):
        self.last_request = request
        return ImageGenerationResult(
            images=[GeneratedImage(url="https://u/x.png")], success_count=1
        )


class _FakeFactory:
    def __init__(self, port) -> None:
        self._port = port

    def build(self, config):
        return self._port


class _FakeRepo:
    def __init__(self, configs) -> None:
        self._configs = configs

    async def list(self, *, only_active=False):
        return [c for c in self._configs if (c.is_active or not only_active)]

    async def get(self, cid):
        for c in self._configs:
            if str(c.id) == str(cid):
                return c
        return None


def _image_config(**kw) -> LlmProviderConfig:
    base = dict(
        display_name="MiniMax 图像",
        preset_key="MINIMAX",
        modality="IMAGE",
        base_url="https://api.minimaxi.com/v1",
        api_key_ciphertext="k",
        model_name="image-01",
        settings={"aspect_ratio": "3:4", "response_format": "url", "n": 1},
        is_active=True,
    )
    base.update(kw)
    return LlmProviderConfig(**base)


def _text_config(**kw) -> LlmProviderConfig:
    base = dict(
        display_name="GLM 文本",
        preset_key="GLM",
        modality="TEXT",
        base_url="https://a/v1",
        api_key_ciphertext="k",
        model_name="glm-4",
        is_active=True,
    )
    base.update(kw)
    return LlmProviderConfig(**base)


@pytest.mark.asyncio
async def test_auto_resolves_first_active_image():
    port = _FakePort()
    repo = _FakeRepo([_image_config(), _text_config()])
    handler = GenerateImageHandler(repo=repo, factory=_FakeFactory(port))
    _cfg, result = await handler.execute(GenerateImageCommand(prompt="a cat"))
    assert port.last_request.model_name == "image-01"
    assert port.last_request.base_url == "https://api.minimaxi.com/v1"
    assert port.last_request.aspect_ratio == "3:4"  # from config.settings default
    assert result.images[0].url == "https://u/x.png"


@pytest.mark.asyncio
async def test_aspect_ratio_override_beats_settings_default():
    port = _FakePort()
    repo = _FakeRepo([_image_config()])  # settings aspect_ratio=3:4
    handler = GenerateImageHandler(repo=repo, factory=_FakeFactory(port))
    await handler.execute(GenerateImageCommand(prompt="x", aspect_ratio="16:9"))
    assert port.last_request.aspect_ratio == "16:9"


@pytest.mark.asyncio
async def test_explicit_provider_id():
    port = _FakePort()
    cfg = _image_config()
    repo = _FakeRepo([cfg, _image_config(display_name="other")])
    handler = GenerateImageHandler(repo=repo, factory=_FakeFactory(port))
    await handler.execute(GenerateImageCommand(prompt="x", provider_id=cfg.id))
    assert port.last_request is not None


@pytest.mark.asyncio
async def test_no_image_provider_raises_not_found():
    port = _FakePort()
    repo = _FakeRepo([_text_config()])
    handler = GenerateImageHandler(repo=repo, factory=_FakeFactory(port))
    with pytest.raises(NotFoundError):
        await handler.execute(GenerateImageCommand(prompt="x"))


@pytest.mark.asyncio
async def test_non_image_provider_id_raises_validation():
    port = _FakePort()
    text_cfg = _text_config()
    repo = _FakeRepo([text_cfg])
    handler = GenerateImageHandler(repo=repo, factory=_FakeFactory(port))
    with pytest.raises(ValidationError):
        await handler.execute(
            GenerateImageCommand(prompt="x", provider_id=text_cfg.id)
        )


@pytest.mark.asyncio
async def test_model_override_beats_config_default():
    port = _FakePort()
    repo = _FakeRepo([_image_config()])  # config model_name=image-01
    handler = GenerateImageHandler(repo=repo, factory=_FakeFactory(port))
    await handler.execute(GenerateImageCommand(prompt="x", model="image-01-live"))
    assert port.last_request.model_name == "image-01-live"


@pytest.mark.asyncio
async def test_response_format_override_beats_config_default():
    port = _FakePort()
    repo = _FakeRepo([_image_config()])  # settings response_format=url
    handler = GenerateImageHandler(repo=repo, factory=_FakeFactory(port))
    await handler.execute(GenerateImageCommand(prompt="x", response_format="base64"))
    assert port.last_request.response_format == "base64"


@pytest.mark.asyncio
async def test_extra_passthrough_to_request():
    port = _FakePort()
    repo = _FakeRepo([_image_config()])
    handler = GenerateImageHandler(repo=repo, factory=_FakeFactory(port))
    await handler.execute(
        GenerateImageCommand(prompt="x", extra={"seed": 42, "width": 1024})
    )
    assert port.last_request.extra == {"seed": 42, "width": 1024}
