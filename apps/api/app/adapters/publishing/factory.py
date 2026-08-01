"""PublisherFactory — build a Publisher from a stored credential.

仿 ``WebSearchAdapterFactory``: decrypt ``app_secret`` via ``ApiKeyCipher``,
按 ``platform`` 选 adapter。新增平台 = 加 preset (``presets.py``) + 平台
adapter + 这里一个分支, 不改发布流程 (design §4.1)。
"""
from __future__ import annotations

from app.adapters.publishing.presets import PRESETS
from app.adapters.publishing.wechat.wechat_publisher import WechatPublisher
from app.application.ports.publisher import Publisher
from app.domain.shared.errors import ValidationError
from app.infrastructure.security.api_key_cipher import ApiKeyCipher


class PublisherFactory:
    def __init__(self, cipher: ApiKeyCipher | None = None) -> None:
        self._cipher = cipher or ApiKeyCipher()

    def build(
        self,
        *,
        platform: str,
        app_id: str,
        app_secret_ciphertext: str,
    ) -> Publisher:
        preset = PRESETS.get(platform)
        if preset is None or not preset.enabled:
            raise ValidationError(
                f"no enabled publisher for platform={platform}",
                details={"platform": platform},
            )
        if platform == "wechat":
            return WechatPublisher(
                app_id=app_id,
                app_secret_ciphertext=app_secret_ciphertext,
                cipher=self._cipher,
            )
        # presets.enabled=True 但无分支 = 配置遗漏, 显式报错而非静默。
        raise ValidationError(
            f"publisher adapter not wired for enabled platform={platform}",
            details={"platform": platform},
        )
