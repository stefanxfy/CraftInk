"""Publisher port — 平台发布抽象 (首发: 微信公众号).

低耦合可扩展: 新增平台只需实现 ``Publisher`` 接口 + 在
``PublisherFactory`` 注册一行, 不改发布流程。仿
``application/ports/web_search.py`` 的 Port 形态。
"""
from __future__ import annotations

import uuid
from dataclasses import dataclass
from typing import Protocol


@dataclass
class PublishRequest:
    """一次发布的输入 (平台无关).

    ``content_html`` 是渲染好的微信内联 HTML, 但图片 ``src`` 仍是原始
    (本地路径 / 端点 URL / 网络 URL) —— 由 publisher 在发布前迁移到微信
    CDN。``cover_src`` 为空时, publisher 用正文第一张迁移后的微信图做封面。

    ``article_id`` 字段实际指 article_version_id (mermaid PNG 目录的
    内容键; 2026-08-01 加 ``task_id`` 字段配合磁盘路径加 task_id 层)。
    """

    article_id: uuid.UUID
    title: str
    content_html: str
    task_id: uuid.UUID | None = None
    cover_src: str | None = None
    author: str | None = None
    content_source_url: str | None = None


@dataclass
class PublishResult:
    platform: str
    media_id: str  # 草稿 media_id


class Publisher(Protocol):
    """平台发布器。

    publish() 编排: 换 access_token → 图片迁移到微信 CDN → 封面 → draft/add
    → 返回草稿 media_id。止于草稿箱, 不群发 (design §1.3)。
    """

    platform: str

    async def publish(self, req: PublishRequest) -> PublishResult:
        ...
