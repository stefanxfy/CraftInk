"""`_preview_for_client` 单测 — 发布 preview HTML 的 img src 改写.

覆盖 publish 图片 bug 修复 (2026-08-01):
- 相对 src 必须拼出 *完整 API URL* (``settings.public_api_base_url + /v1/...``),
  不能只拼 ``/v1/...`` —— 后者浏览器会按前端 origin 解析 → Next dev server
  无 /v1 rewrite → 404。
- URL 含 task_id 段 (``/v1/tasks/{task_id}/article-versions/{article_version_id}/...``),
  对应磁盘路径 ``articles/<task_id>/<article_version_id>/images/``。

每次都要 ``get_settings.cache_clear()`` 才能拿到新的 env (LRU-cache 住
第一次解析的 Settings 实例)。
"""
from __future__ import annotations

import os
import uuid

import pytest

ARTICLE_VERSION_ID = uuid.UUID("11111111-1111-1111-1111-111111111111")
TASK_ID = uuid.UUID("22222222-2222-2222-2222-222222222222")


@pytest.fixture(autouse=True)
def _reset_settings_cache():
    from app.core.settings import get_settings

    get_settings.cache_clear()
    yield
    get_settings.cache_clear()


def _call(
    html: str,
    base_url_env: str = "http://localhost:8000",
    *,
    task_id: uuid.UUID | None = None,
    article_version_id: uuid.UUID | None = None,
):
    """调 _preview_for_client 并注入 PUBLIC_API_BASE_URL."""
    os.environ["PUBLIC_API_BASE_URL"] = base_url_env
    from app.adapters.http.routes.publish import _preview_for_client

    return _preview_for_client(
        html,
        article_version_id or ARTICLE_VERSION_ID,
        task_id or TASK_ID,
    )


def test_relative_src_becomes_full_api_url_with_task_id_segment():
    """相对 src 改写成完整 URL, 含 task_id + article_version_id 两段路径."""
    html = '<p><img src="mermaid_01.png"></p>'
    out = _call(html, base_url_env="http://localhost:8000")

    # 完整 URL 含 task_id 段, origin + path, 不是 path-only ``/v1/...``
    expected = (
        f'src="http://localhost:8000/v1/tasks/{TASK_ID}'
        f"/article-versions/{ARTICLE_VERSION_ID}"
        f'/publish/images/mermaid_01.png"'
    )
    assert expected in out


def test_trailing_slash_on_base_url_deduped():
    """``public_api_base_url`` 末尾带 / 时不能拼出 ``//v1`` 双斜杠."""
    html = '<img src="mermaid_02.png">'
    out = _call(html, base_url_env="https://api.example.com/")

    assert "https://api.example.com/v1/tasks/" in out
    assert "https://api.example.com//v1/" not in out


def test_absolute_url_with_scheme_left_alone():
    """已是完整 URL (含 ://) 的 src 不动 —— CDN/已自带 origin 的内嵌图."""
    html = '<img src="https://cdn.example.com/foo.png">'
    out = _call(html)

    assert "https://cdn.example.com/foo.png" in out
    assert "cdn.example.com/foo.png/v1" not in out  # 没被二次改写


def test_absolute_path_src_left_alone():
    """已是 absolute path (/) 的 src 不动 —— 可能来自其他服务的相对引用."""
    html = '<img src="/some/other/path.png">'
    out = _call(html)

    assert 'src="/some/other/path.png"' in out


def test_empty_src_skipped():
    """空 src 不被改写 (避免拼出 ``.../images/``)."""
    html = '<img src="">'
    out = _call(html)

    assert "/v1/tasks/" not in out


def test_multiple_imgs_all_rewritten():
    html = (
        '<img src="mermaid_01.png">'
        '<img src="mermaid_02.png">'
        '<img src="https://cdn.example.com/keep.png">'
    )
    out = _call(html, base_url_env="http://api.local:9000")

    # 两个相对 src 改写, 一个绝对 URL 保留
    assert out.count("http://api.local:9000/v1/tasks/") == 2
    assert "https://cdn.example.com/keep.png" in out


def test_task_id_segment_reflects_input():
    """不同的 task_id 拼出不同的 URL —— 验证 task_id 真的进了路径."""
    other_task = uuid.UUID("33333333-3333-3333-3333-333333333333")
    html = '<img src="mermaid_03.png">'
    out_a = _call(html, task_id=TASK_ID)
    out_b = _call(html, task_id=other_task)

    assert str(TASK_ID) in out_a
    assert str(other_task) in out_b
    assert str(TASK_ID) not in out_b
    assert str(other_task) not in out_a