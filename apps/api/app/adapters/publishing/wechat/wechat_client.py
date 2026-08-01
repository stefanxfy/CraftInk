"""微信公众号 API client (httpx + Redis token 缓存).

仿 wenyan 的三端点 (design §4.4):
  GET  /cgi-bin/token                       → access_token (Redis TTL 缓存)
  POST /cgi-bin/material/add_material       → media_id + url (multipart)
  POST /cgi-bin/draft/add                   → 草稿 media_id

access_token 是 2h 短期令牌, 存 Redis (``SET ... EX expires_in - 300``), 不入
DB; celery worker 与 web 进程共享同一 Redis (``settings.redis_url``)。
"""
from __future__ import annotations

import logging
from typing import Any, Callable, Optional

import httpx

from app.infrastructure.redis.client import get_redis

logger = logging.getLogger(__name__)

_TOKEN_URL = "https://api.weixin.qq.com/cgi-bin/token"
_UPLOAD_URL = "https://api.weixin.qq.com/cgi-bin/material/add_material"
_DRAFT_URL = "https://api.weixin.qq.com/cgi-bin/draft/add"

# 微信 access_token 有效期 7200s; 留 5min 缓冲, 避免临界过期。
_TOKEN_BUFFER_SECONDS = 300


def _token_key(app_id: str) -> str:
    return f"craftink:wechat:token:{app_id}"


class WechatApiError(Exception):
    """微信公众号 API 错误 (errcode/errmsg)."""

    def __init__(
        self,
        message: str,
        *,
        errcode: Optional[int] = None,
        retriable: bool = False,
    ) -> None:
        super().__init__(message)
        self.errcode = errcode
        self.retriable = retriable


class WechatClient:
    """微信公众号 API 封装 (async, httpx). token 经 Redis 缓存.

    ``client_factory`` 注入用于测试 (mock httpx); 默认建真实 ``AsyncClient``。
    """

    def __init__(
        self,
        *,
        timeout: float = 30.0,
        client_factory: Optional[Callable[..., Any]] = None,
    ) -> None:
        self._timeout = timeout
        self._client_factory = client_factory

    def _client(self) -> Any:
        if self._client_factory is not None:
            return self._client_factory(timeout=self._timeout)
        return httpx.AsyncClient(timeout=self._timeout)

    async def get_access_token(self, app_id: str, app_secret: str) -> str:
        """换 access_token, Redis 缓存 (命中即用, miss 则换新并 SET EX)."""
        redis = get_redis()
        cached = await redis.get(_token_key(app_id))
        if cached:
            return cached
        async with self._client() as client:
            resp = await client.get(
                _TOKEN_URL,
                params={
                    "grant_type": "client_credential",
                    "appid": app_id,
                    "secret": app_secret,
                },
            )
        data = resp.json()
        if "access_token" not in data:
            raise WechatApiError(
                f"换 access_token 失败: {data.get('errcode')}:{data.get('errmsg')}",
                errcode=data.get("errcode"),
                retriable=data.get("errcode") in {40001, 40164},
            )
        token = data["access_token"]
        expires_in = int(data.get("expires_in", 7200))
        await redis.set(
            _token_key(app_id),
            token,
            ex=max(60, expires_in - _TOKEN_BUFFER_SECONDS),
        )
        return token

    async def reset_access_token(self, app_id: str) -> None:
        """token 失效时清除缓存 (强制下次重换)."""
        await get_redis().delete(_token_key(app_id))

    async def upload_material(
        self, access_token: str, data: bytes, filename: str, mime: str
    ) -> tuple[str, str]:
        """上传图片素材 → (media_id, mmbiz_url). multipart/form-data."""
        async with self._client() as client:
            resp = await client.post(
                _UPLOAD_URL,
                params={"access_token": access_token, "type": "image"},
                files={"media": (filename, data, mime)},
            )
        body = resp.json()
        if "media_id" not in body:
            raise WechatApiError(
                f"上传素材失败: {body.get('errcode')}:{body.get('errmsg')}",
                errcode=body.get("errcode"),
                retriable=body.get("errcode") in {40001, 42001},
            )
        url = (body.get("url") or "").replace("http://", "https://")
        return body["media_id"], url

    async def add_draft(
        self,
        access_token: str,
        *,
        title: str,
        content: str,
        thumb_media_id: str,
        author: Optional[str] = None,
        content_source_url: Optional[str] = None,
    ) -> str:
        """提交图文草稿 → 草稿 media_id."""
        article: dict[str, Any] = {
            "title": title,
            "content": content,
            "thumb_media_id": thumb_media_id,
            "need_open_comment": 0,
            "only_fans_can_comment": 0,
        }
        if author:
            article["author"] = author
        if content_source_url:
            article["content_source_url"] = content_source_url
        async with self._client() as client:
            resp = await client.post(
                _DRAFT_URL,
                params={"access_token": access_token},
                json={"articles": [article]},
            )
        body = resp.json()
        if "media_id" not in body:
            raise WechatApiError(
                f"提交草稿失败: {body.get('errcode')}:{body.get('errmsg')}",
                errcode=body.get("errcode"),
            )
        return body["media_id"]
