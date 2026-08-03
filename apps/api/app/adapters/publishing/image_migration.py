"""图片迁移 — 把 content_html 里的 ``<img src>`` 上传到微信素材库, 替换为 mmbiz url.

微信公众号 ``content`` 的图片必须是微信 CDN (``mmbiz.qpic.cn``), 外部图不
显示 (design §8.2)。本模块解析 HTML 的 ``<img>``, 对每个 src 调用
``resolve_bytes`` 取文件 bytes + ``upload`` 换 mmbiz url, 替换回去。

async (upload 调微信 API 是 async); 纯函数 + 依赖注入 (resolve_bytes /
upload 由调用方注入), 易测, 且与 src 形式解耦 (本地路径 / 端点 URL / 网络
URL 都由 resolver 统一处理)。
"""
from __future__ import annotations

from typing import Awaitable, Callable, Optional

from bs4 import BeautifulSoup


async def migrate_images(
    content_html: str,
    *,
    resolve_bytes: Callable[[str], Awaitable[Optional[bytes]]],
    upload: Callable[[bytes, str], Awaitable[tuple[str, str]]],
) -> tuple[str, Optional[tuple[str, str]]]:
    """迁移 content_html 的图片到微信 CDN。

    返回 ``(new_html, first_upload)``。``first_upload = (media_id, mmbiz_url)``
    是正文第一张**新上传**图的微信结果 —— 无显式封面时, publisher 用它的
    ``media_id`` 做 ``thumb_media_id``。已是 ``mmbiz.qpic.cn`` 的图跳过上传
    (无 media_id 可复用, 不计入 first_upload); resolve_bytes 返回 None 的图
    保留原 src (兜底, 不丢图占位)。
    """
    # html.parser (不是 lxml): content_html 是渲染片段 (微信内联 HTML,
    # <section>... 结构), lxml 会包 <html><body> 外壳破坏内容; html.parser
    # 保留片段原样。
    soup = BeautifulSoup(content_html, "html.parser")
    first: Optional[tuple[str, str]] = None
    for img in soup.find_all("img"):
        src = img.get("src")
        if not src:
            continue
        if src.startswith("https://mmbiz.qpic.cn"):
            continue  # 已是微信图, 无需再传 (也无 media_id 可复用做封面)
        data = await resolve_bytes(src)
        if data is None:
            continue  # resolve 失败, 保留原 src
        media_id, url = await upload(data, _filename_from_src(src))
        img["src"] = url
        if first is None:
            first = (media_id, url)
    return str(soup), first


def _filename_from_src(src: str) -> str:
    """从 src 取文件名 (fallback image.bin)."""
    name = src.rsplit("/", 1)[-1].split("?")[0]
    return name or "image.bin"
