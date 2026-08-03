"""Image generation error translation — MiniMax base_resp.status_code → domain.

Mirrors the llm/websearch error_translate pattern: provider-specific error
shapes collapse to an ``ImageGenerationError`` with a stable ``code`` +
``retriable`` flag so callers can decide retry / failover.
"""
from __future__ import annotations


class ImageGenerationError(Exception):
    """Stable-code error raised by image adapters."""

    def __init__(
        self,
        message: str,
        *,
        code: str = "PROVIDER_UNREACHABLE",
        retriable: bool = False,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.retriable = retriable


# MiniMax base_resp.status_code → (domain code, retriable).
# Ref: https://platform.minimaxi.com/docs/api-reference/image-generation-t2i
_MINIMAX_STATUS_MAP: dict[int, tuple[str, bool]] = {
    1004: ("AUTH_FAILED", False),  # 账号鉴权失败
    2049: ("AUTH_FAILED", False),  # 无效的 api key
    1008: ("INSUFFICIENT_BALANCE", False),  # 账号余额不足
    1002: ("RATE_LIMITED", True),  # 触发限流, 请稍后再试
    1026: ("CONTENT_BLOCKED", False),  # 图片描述涉及敏感内容
    2013: ("BAD_REQUEST", False),  # 传入参数异常
}


def translate_minimax_error(status_code: int, status_msg: str) -> ImageGenerationError:
    code, retriable = _MINIMAX_STATUS_MAP.get(status_code, ("PROVIDER_UNREACHABLE", False))
    return ImageGenerationError(
        f"minimax image generation failed: [{status_code}] {status_msg}",
        code=code,
        retriable=retriable,
    )


__all__ = ["ImageGenerationError", "translate_minimax_error"]
