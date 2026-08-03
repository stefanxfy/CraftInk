"""Unit tests for MiniMaxImageAdapter (mocks httpx — no network)."""
from __future__ import annotations

import pytest

from app.adapters.imaging.error_translate import ImageGenerationError
from app.adapters.imaging.minimax_adapter import MiniMaxImageAdapter
from app.application.ports.image_generation import ImageGenerationRequest


def _adapter() -> MiniMaxImageAdapter:
    return MiniMaxImageAdapter(
        api_key="sk-test",
        base_url="https://api.minimaxi.com/v1/image_generation",
        model_name="image-01",
    )


def _patch_client(monkeypatch, resp_json, status=200, text=""):
    """Patch httpx.AsyncClient with a fake returning ``resp_json``."""
    captured: dict = {}

    class _FakeResp:
        def __init__(self):
            self.status_code = status
            self.text = text

        def json(self):
            return resp_json

    class _FakeClient:
        def __init__(self, **kw):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            return False

        async def post(self, url, headers=None, json=None):
            captured["url"] = url
            captured["headers"] = headers
            captured["json"] = json
            return _FakeResp()

    monkeypatch.setattr(
        "app.adapters.imaging.minimax_adapter.httpx.AsyncClient", _FakeClient
    )
    return captured


@pytest.mark.asyncio
async def test_generate_parses_image_urls(monkeypatch):
    captured = _patch_client(
        monkeypatch,
        {
            "id": "task-1",
            "data": {"image_urls": ["https://u/1.png", "https://u/2.png"]},
            "metadata": {"success_count": 2, "failed_count": 0},
            "base_resp": {"status_code": 0, "status_msg": "success"},
        },
    )
    result = await _adapter().generate(
        ImageGenerationRequest(
            prompt="a cat",
            model_name="image-01",
            base_url="https://api.minimaxi.com/v1",
            aspect_ratio="1:1",
            n=2,
        )
    )
    # request shape
    assert captured["url"] == "https://api.minimaxi.com/v1/image_generation"
    assert captured["headers"]["Authorization"] == "Bearer sk-test"
    assert captured["json"]["model"] == "image-01"
    assert captured["json"]["prompt"] == "a cat"
    assert captured["json"]["aspect_ratio"] == "1:1"
    assert captured["json"]["n"] == 2
    assert captured["json"]["response_format"] == "url"
    # response parse
    assert len(result.images) == 2
    assert result.images[0].url == "https://u/1.png"
    assert result.success_count == 2
    assert result.task_id == "task-1"


@pytest.mark.asyncio
async def test_generate_parses_base64(monkeypatch):
    _patch_client(
        monkeypatch,
        {"data": {"image_base64": ["AAA", "BBB"]}, "base_resp": {"status_code": 0}},
    )
    result = await _adapter().generate(
        ImageGenerationRequest(
            prompt="x",
            model_name="image-01",
            base_url="https://api.minimaxi.com/v1",
            response_format="base64",
        )
    )
    assert [img.b64_json for img in result.images] == ["AAA", "BBB"]


@pytest.mark.asyncio
async def test_generate_translates_auth_error(monkeypatch):
    _patch_client(
        monkeypatch,
        {"base_resp": {"status_code": 1004, "status_msg": "auth failed"}},
    )
    with pytest.raises(ImageGenerationError) as ei:
        await _adapter().generate(
            ImageGenerationRequest(prompt="x", model_name="image-01", base_url="u")
        )
    assert ei.value.code == "AUTH_FAILED"
    assert not ei.value.retriable


@pytest.mark.asyncio
async def test_generate_translates_balance_and_content_errors(monkeypatch):
    for status, expected in [(1008, "INSUFFICIENT_BALANCE"), (1026, "CONTENT_BLOCKED"), (1002, "RATE_LIMITED")]:
        _patch_client(
            monkeypatch, {"base_resp": {"status_code": status, "status_msg": "x"}}
        )
        with pytest.raises(ImageGenerationError) as ei:
            await _adapter().generate(
                ImageGenerationRequest(prompt="x", model_name="image-01", base_url="u")
            )
        assert ei.value.code == expected


@pytest.mark.asyncio
async def test_generate_http_error_unreachable(monkeypatch):
    _patch_client(monkeypatch, {}, status=500, text="boom")
    with pytest.raises(ImageGenerationError) as ei:
        await _adapter().generate(
            ImageGenerationRequest(prompt="x", model_name="image-01", base_url="u")
        )
    assert ei.value.code == "PROVIDER_UNREACHABLE"
    assert ei.value.retriable


@pytest.mark.asyncio
async def test_generate_request_model_and_extra_passed_through(monkeypatch):
    """Request-level ``model_name`` overrides the adapter's configured model,
    and ``extra`` keys (seed/width/height/...) land in the wire payload."""
    captured = _patch_client(
        monkeypatch, {"data": {"image_urls": ["u"]}, "base_resp": {"status_code": 0}}
    )
    await _adapter().generate(
        ImageGenerationRequest(
            prompt="x",
            model_name="image-01-live",  # overrides adapter's image-01
            base_url="u",
            extra={"seed": 7, "width": 512, "height": 512},
        )
    )
    assert captured["json"]["model"] == "image-01-live"
    assert captured["json"]["seed"] == 7
    assert captured["json"]["width"] == 512
    assert captured["json"]["height"] == 512
