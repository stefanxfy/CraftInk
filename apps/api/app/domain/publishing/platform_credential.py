"""PlatformCredential domain entity (发布平台凭据, 首发微信公众号).

Mirrors ``WebSearchProviderConfig``'s shape: ``app_secret_ciphertext`` is
opaque to consumers (AES-GCM via :class:`ApiKeyCipher`). ``platform`` is a
plain String (not a PG ENUM) so adding a new platform (知乎 / 小红书) later
is a code-only change — no ALTER TYPE; mirrors ``preset_key`` on the web
search side. Only ``wechat`` is registered today; other platforms are
rejected at construction (UI 占位, not yet wired).

access_token is NOT held here — it is a short-lived (2h) runtime token
cached in Redis (see design doc §4.4). This entity stores only the
long-lived user-configured secret.
"""
from __future__ import annotations

from dataclasses import dataclass

from app.domain.shared.aggregate import AggregateRoot
from app.domain.shared.errors import ValidationError

# 本期仅微信; 知乎/小红书 UI 占位, 未实现 adapter → 拒绝创建。
_ALLOWED_PLATFORMS = {"wechat"}


@dataclass(kw_only=True)
class PlatformCredential(AggregateRoot):
    platform: str = "wechat"  # wechat / (zhihu / xiaohongshu 预留)
    app_id: str = ""  # 明文 (AppID 非敏感)
    app_secret_ciphertext: str = ""  # ApiKeyCipher.encrypt(app_secret)
    is_active: bool = True

    def __post_init__(self) -> None:
        if self.platform not in _ALLOWED_PLATFORMS:
            raise ValidationError(
                f"platform must be one of {sorted(_ALLOWED_PLATFORMS)} "
                f"(got {self.platform})",
            )
        if not self.app_id:
            raise ValidationError("app_id is required")
        if not self.app_secret_ciphertext:
            raise ValidationError("app_secret_ciphertext is required")
