"""Phase 1 publishing unit tests — wechat_client (mock httpx + fake redis),
image_migration, WechatPublisher (fake client), PublisherFactory.

全离线: httpx 经 ``client_factory`` 注入 fake; redis 经 monkeypatch 注入
fake; WechatPublisher 注入 fake client。覆盖 design §4.4 token 缓存 + 图片
迁移 + draft 编排。
"""
from __future__ import annotations

import uuid

import pytest

from app.adapters.publishing.factory import PublisherFactory
from app.adapters.publishing.image_migration import migrate_images
from app.adapters.publishing.wechat.wechat_client import WechatApiError, WechatClient
from app.adapters.publishing.wechat.wechat_publisher import WechatPublisher
from app.application.ports.publisher import PublishRequest
from app.domain.shared.errors import ValidationError
from app.infrastructure.security.api_key_cipher import ApiKeyCipher


# ---------- fakes ----------


class _FakeRedis:
    def __init__(self) -> None:
        self._d: dict[str, str] = {}

    async def get(self, k):
        return self._d.get(k)

    async def set(self, k, v, ex=None):
        self._d[k] = v

    async def delete(self, k):
        self._d.pop(k, None)


class _FakeResp:
    def __init__(self, payload, status=200):
        self._p = payload
        self.status_code = status
        self.content = b""

    def json(self):
        return self._p


class _FakeHttpx:
    def __init__(self, handler):
        self._h = handler

    async def __aenter__(self):
        return self

    async def __aexit__(self, *a):
        return False

    async def get(self, url, params=None, **kw):
        return self._h("GET", url, params, kw)

    async def post(self, url, params=None, **kw):
        return self._h("POST", url, params, kw)


def _client_factory(handler):
    return lambda **kw: _FakeHttpx(handler)


class _FakeWechatClient:
    def __init__(self) -> None:
        self.uploads: list[str] = []
        self.draft_call: dict | None = None

    async def get_access_token(self, app_id, app_secret):
        return "fake-token"

    async def upload_material(self, token, data, filename, mime):
        self.uploads.append(filename)
        return f"media-{filename}", f"https://mmbiz.qpic.cn/{filename}"

    async def add_draft(self, token, *, title, content, thumb_media_id, **kw):
        self.draft_call = {
            "title": title,
            "content": content,
            "thumb_media_id": thumb_media_id,
        }
        return "draft-media-id"


# ---------- wechat_client ----------


async def test_token_cached_in_redis(monkeypatch):
    fake_redis = _FakeRedis()
    monkeypatch.setattr(
        "app.adapters.publishing.wechat.wechat_client.get_redis", lambda: fake_redis
    )
    calls = {"n": 0}

    def handler(method, url, params, kw):
        if "/token" in url:
            calls["n"] += 1
            return _FakeResp({"access_token": "tok", "expires_in": 7200})
        return _FakeResp({"errcode": 1, "errmsg": "?"})

    client = WechatClient(client_factory=_client_factory(handler))
    t1 = await client.get_access_token("wx", "secret")
    t2 = await client.get_access_token("wx", "secret")
    assert t1 == "tok" == t2
    assert calls["n"] == 1  # 第二次命中缓存, 没再换 token
    assert fake_redis._d  # 缓存有值


async def test_token_error_raises(monkeypatch):
    monkeypatch.setattr(
        "app.adapters.publishing.wechat.wechat_client.get_redis", lambda: _FakeRedis()
    )

    def handler(method, url, params, kw):
        return _FakeResp({"errcode": 40164, "errmsg": "invalid ip"})

    client = WechatClient(client_factory=_client_factory(handler))
    with pytest.raises(WechatApiError):
        await client.get_access_token("wx", "secret")


async def test_upload_material_returns_media_and_url():
    def handler(method, url, params, kw):
        return _FakeResp({"media_id": "m1", "url": "http://mmbiz.qpic.cn/x"})

    client = WechatClient(client_factory=_client_factory(handler))
    mid, url = await client.upload_material("tok", b"data", "a.png", "image/png")
    assert mid == "m1"
    assert url == "https://mmbiz.qpic.cn/x"  # http→https 规范化


async def test_add_draft_returns_media_id():
    def handler(method, url, params, kw):
        return _FakeResp({"media_id": "draft1"})

    client = WechatClient(client_factory=_client_factory(handler))
    mid = await client.add_draft("tok", title="T", content="<p>x</p>", thumb_media_id="m1")
    assert mid == "draft1"


# ---------- image_migration ----------


async def test_migrate_images_replaces_src_and_returns_first():
    html = '<p><img src="/local/a.png"> <img src="/local/b.png"></p>'

    async def resolve(src):
        return b"bytes-" + src.encode()

    async def upload(data, filename):
        return f"media-{filename}", f"https://mmbiz.qpic.cn/{filename}"

    new_html, first = await migrate_images(html, resolve_bytes=resolve, upload=upload)
    assert "https://mmbiz.qpic.cn/a.png" in new_html
    assert "https://mmbiz.qpic.cn/b.png" in new_html
    assert "/local/" not in new_html
    assert first == ("media-a.png", "https://mmbiz.qpic.cn/a.png")


async def test_migrate_images_skips_existing_mmbiz():
    html = '<img src="https://mmbiz.qpic.cn/old.png">'
    uploaded: list = []

    async def resolve(src):
        uploaded.append(src)
        return b"x"

    async def upload(data, filename):
        uploaded.append(filename)
        return "m", "u"

    new_html, first = await migrate_images(html, resolve_bytes=resolve, upload=upload)
    assert "https://mmbiz.qpic.cn/old.png" in new_html  # src 保留, 未改
    assert uploaded == []  # 未调 resolve/upload
    assert first is None  # 无新上传 → 无封面来源


# ---------- WechatPublisher ----------


async def test_publisher_migrates_images_and_uses_first_as_cover(fixed_kek_b64):
    cipher = ApiKeyCipher(kek_b64=fixed_kek_b64)
    fake_client = _FakeWechatClient()

    async def resolve(src):
        return b"png-bytes"

    pub = WechatPublisher(
        app_id="wx",
        app_secret_ciphertext=cipher.encrypt("secret"),
        cipher=cipher,
        client=fake_client,
        resolve_bytes=resolve,
    )
    result = await pub.publish(
        PublishRequest(
            article_id=uuid.uuid4(),
            title="T",
            content_html='<p><img src="/local/a.png"></p>',
        )
    )
    assert result.media_id == "draft-media-id"
    assert result.platform == "wechat"
    assert fake_client.draft_call is not None
    # 图片 src 被替换为 mmbiz
    assert "mmbiz.qpic.cn/a.png" in fake_client.draft_call["content"]
    assert "/local/a.png" not in fake_client.draft_call["content"]
    # 无 cover_src → 封面用首图 media_id
    assert fake_client.draft_call["thumb_media_id"] == "media-a.png"


async def test_publisher_uses_cover_src_when_given(fixed_kek_b64):
    cipher = ApiKeyCipher(kek_b64=fixed_kek_b64)
    fake_client = _FakeWechatClient()

    async def resolve(src):
        return b"bytes"

    pub = WechatPublisher(
        app_id="wx",
        app_secret_ciphertext=cipher.encrypt("s"),
        cipher=cipher,
        client=fake_client,
        resolve_bytes=resolve,
    )
    await pub.publish(
        PublishRequest(
            article_id=uuid.uuid4(),
            title="T",
            content_html='<img src="/local/a.png">',
            cover_src="/covers/c.jpg",
        )
    )
    # cover_src="/covers/c.jpg" → _cover_filename="c.jpg" → media-c.jpg
    assert fake_client.draft_call["thumb_media_id"] == "media-c.jpg"


async def test_publisher_no_image_no_cover_raises(fixed_kek_b64):
    cipher = ApiKeyCipher(kek_b64=fixed_kek_b64)
    fake_client = _FakeWechatClient()

    async def resolve(src):
        return None  # 都解析不到

    pub = WechatPublisher(
        app_id="wx",
        app_secret_ciphertext=cipher.encrypt("s"),
        cipher=cipher,
        client=fake_client,
        resolve_bytes=resolve,
    )
    with pytest.raises(ValidationError):
        await pub.publish(
            PublishRequest(article_id=uuid.uuid4(), title="T", content_html="<p>无图</p>")
        )


# ---------- factory ----------


def test_factory_builds_wechat(fixed_kek_b64):
    cipher = ApiKeyCipher(kek_b64=fixed_kek_b64)
    pub = PublisherFactory(cipher=cipher).build(
        platform="wechat", app_id="wx", app_secret_ciphertext=cipher.encrypt("s")
    )
    assert pub.platform == "wechat"


def test_factory_rejects_disabled_platform(fixed_kek_b64):
    cipher = ApiKeyCipher(kek_b64=fixed_kek_b64)
    with pytest.raises(ValidationError):
        PublisherFactory(cipher=cipher).build(
            platform="zhihu", app_id="wx", app_secret_ciphertext="x"
        )
