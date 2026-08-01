"""WechatPublisher — 编排 token / 图片迁移 / draft (implements Publisher).

publish() (design §4.4 + §2.2 发布阶段):
  1. decrypt app_secret (ApiKeyCipher)
  2. get access_token (WechatClient, Redis 缓存)
  3. 图片迁移: content_html 的 ``<img>`` 上传微信素材库 → 替换为 mmbiz url
     (相对文件名 ``mermaid_NN.png`` 经 ``article_image_dir`` 解析为本地图,
     路径为 ``~/.craftInk/articles/<task_id>/<article_version_id>/images/``,
     2026-08-01 加 task_id 层)
  4. 封面: ``cover_src`` 上传; 无则用正文第一张新上传图的 media_id
  5. ``draft/add`` → 草稿 media_id (止于草稿箱, 不群发)
"""
from __future__ import annotations

import logging
import mimetypes
import os
from typing import Awaitable, Callable, Optional

import httpx

from app.adapters.publishing.image_migration import migrate_images
from app.adapters.publishing.wechat.wechat_client import WechatClient
from app.application.ports.publisher import PublishRequest, PublishResult, Publisher
from app.domain.shared.errors import ValidationError
from app.infrastructure.local_workspace import article_image_dir
from app.infrastructure.security.api_key_cipher import ApiKeyCipher

logger = logging.getLogger(__name__)


def _guess_mime(filename: str) -> str:
    mime, _ = mimetypes.guess_type(filename)
    return mime or "image/png"


async def default_resolve_bytes(src: str) -> Optional[bytes]:
    """默认图片解析: 网络 URL → httpx 下载; 本地绝对路径 → 读文件; 否则 None.

    相对文件名 (``mermaid_NN.png``) 不在此处理 —— 由 ``WechatPublisher``
    的 ``_build_image_resolver`` 经 ``article_image_dir`` 解析 (mermaid 产物,
    路径含 task_id 层)。
    """
    if src.startswith(("http://", "https://")):
        try:
            async with httpx.AsyncClient(timeout=30) as c:
                r = await c.get(src)
                return r.content if r.status_code == 200 else None
        except httpx.HTTPError:
            return None
    if os.path.isfile(src):
        with open(src, "rb") as f:
            return f.read()
    return None


class WechatPublisher:
    """微信公众号发布器."""

    platform = "wechat"

    def __init__(
        self,
        *,
        app_id: str,
        app_secret_ciphertext: str,
        cipher: ApiKeyCipher,
        client: Optional[WechatClient] = None,
        resolve_bytes: Optional[Callable[[str], Awaitable[Optional[bytes]]]] = None,
    ) -> None:
        self._app_id = app_id
        self._app_secret_ciphertext = app_secret_ciphertext
        self._cipher = cipher
        self._client = client or WechatClient()
        self._resolve_bytes = resolve_bytes or default_resolve_bytes

    async def publish(self, req: PublishRequest) -> PublishResult:
        app_secret = self._cipher.decrypt(self._app_secret_ciphertext)
        token = await self._client.get_access_token(self._app_id, app_secret)

        async def upload(data: bytes, filename: str) -> tuple[str, str]:
            return await self._client.upload_material(token, data, filename, _guess_mime(filename))

        resolve_bytes = self._build_image_resolver(req.article_id, req.task_id)
        new_html, first_upload = await migrate_images(
            req.content_html, resolve_bytes=resolve_bytes, upload=upload
        )
        thumb_media_id = await self._resolve_cover(
            token, req.cover_src, first_upload, resolve_bytes, upload
        )
        media_id = await self._client.add_draft(
            token,
            title=req.title,
            content=new_html,
            thumb_media_id=thumb_media_id,
            author=req.author,
            content_source_url=req.content_source_url,
        )
        logger.info(
            "wechat publish ok: task=%s article_version=%s media_id=%s",
            req.task_id,
            req.article_id,
            media_id,
        )
        return PublishResult(platform=self.platform, media_id=media_id)

    def _build_image_resolver(self, article_version_id, task_id):
        """构造图片解析闭包: 相对文件名 (``mermaid_NN.png``) →
        ``~/.craftInk/articles/<task_id>/<article_version_id>/images/``;
        否则 fallback 到注入的 ``self._resolve_bytes`` (http / 本地绝对路径)."""

        async def resolve(src: str) -> Optional[bytes]:
            if "://" not in src and not os.path.isabs(src):
                try:
                    candidate = article_image_dir(
                        str(article_version_id), str(task_id)
                    ) / src
                    if candidate.is_file():
                        return candidate.read_bytes()
                except Exception:  # noqa: BLE001
                    pass
            return await self._resolve_bytes(src)

        return resolve

    async def _resolve_cover(
        self,
        token: str,
        cover_src: Optional[str],
        first_upload: Optional[tuple[str, str]],
        resolve_bytes: Callable[[str], Awaitable[Optional[bytes]]],
        upload: Callable[[bytes, str], Awaitable[tuple[str, str]]],
    ) -> str:
        """封面 thumb_media_id: 有 cover_src → 上传; 否则用正文首图 media_id."""
        if cover_src:
            data = await resolve_bytes(cover_src)
            if data is not None:
                media_id, _ = await upload(data, _cover_filename(cover_src))
                return media_id
            logger.warning("cover_src resolve failed: %s, fallback to first image", cover_src)
        if first_upload is not None:
            return first_upload[0]
        raise ValidationError(
            "微信草稿必须有封面图: 指定 cover_src, 或正文至少一张可上传的图片",
        )


def _cover_filename(src: str) -> str:
    name = src.rsplit("/", 1)[-1].split("?")[0]
    return name or "cover.jpg"
