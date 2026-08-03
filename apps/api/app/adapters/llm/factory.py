"""LLM provider factory (US5 refactor — Step 7 done).

The canonical constructor is ``build_chat_model(config) -> BaseChatModel``
(``ChatOpenAI``) — the single HTTP core the graph nodes, ExtractStyle, and
connectivity all consume. ``LlmProviderFactory.build_chat_model`` is a thin
instance wrapper that reuses a configured ``ApiKeyCipher``; ``get_default_config``
resolves the first active provider config row.
"""
from __future__ import annotations

import logging
from typing import Any

from langchain_core.language_models import BaseChatModel
from langchain_openai import ChatOpenAI
from sqlalchemy import select

from app.adapters.llm.presets import PRESETS
from app.domain.llm.provider_config import LlmProviderConfig
from app.domain.shared.errors import NotFoundError, ValidationError
from app.infrastructure.db.models import LlmProviderConfigORM
from app.infrastructure.security.api_key_cipher import ApiKeyCipher
from app.observability.llm_http_logger import get_instrumented_async_client

logger = logging.getLogger(__name__)


def build_chat_model(
    config: LlmProviderConfig,
    *,
    cipher: ApiKeyCipher | None = None,
    max_retries: int = 2,
    skip_http_log: bool = False,
) -> BaseChatModel:
    """Build the langchain ``ChatOpenAI`` for a stored provider config.

      * decrypt the stored ciphertext key (FR-026 — the plaintext key never
        touches the DB or logs; ``ChatOpenAI`` receives it directly);
      * apply the preset ``default_base_url`` only when the caller left
        ``config.base_url`` empty (CUSTOM falls through verbatim);
      * plumb admin-configured ``max_tokens`` / ``temperature`` / ``timeout``
        as instance defaults so LangGraph nodes that omit them still inherit
        the per-config values (same contract the legacy httpx path enforced);
      * ``thinking`` toggle is forwarded through OpenAI's per-request
        ``extra_body`` channel (NOT ``model_kwargs``) so the OpenAI SDK
        accepts it without exploding with
        ``AsyncCompletions.create() got an unexpected keyword argument
        'thinking'``. The actual ``thinking.type`` value is per-vendor
        (GLM uses ``enabled``; MiniMax only accepts ``adaptive`` /
        ``disabled`` — see ``presets.thinking_mode_for``); the admin's
        ``thinking_enabled: bool`` is the unified on/off knob that the
        preset mapper translates to the wire format the vendor accepts.
        Unknown presets (CUSTOM) and vendors without a CoT toggle
        silently omit the field — they fall through to the vendor default.

    Two-stage CoT policy:
      1. **thinking is ON at the model** so the LLM reasons internally
         (the user wants quality, not tokens);
      2. **thinking is OFF at the memory layer** — ``invoke_structured``
         runs the provider adapter's ``normalize`` right after each
         ``ainvoke``: MiniMax ``<think>…</think>`` is relocated from
         ``AIMessage.content`` into
         ``additional_kwargs["reasoning_content"]`` (GLM already puts it
         there), so content stays clean. Because langchain's whitelist
         serializer never sends ``additional_kwargs``, raw CoT never
         re-enters the conversation, never reaches the reviewer UI, and
         never gets re-fed on the next turn. The structural seam makes
         FR-013/FR-025 compliance trivial.

    ``SecurityError`` on a bad ciphertext propagates to the caller; we do NOT
    fall back silently.
    """
    # Only a TEXT-modality config can serve the chat path. Fail fast with a
    # clear error for image/video/audio configs instead of handing ChatOpenAI
    # a wrong model. chat params (temperature/max_tokens/thinking/timeout) now
    # live in config.text_settings() (migration 0023 — 一模态一配置).
    if config.modality != "TEXT":
        raise ValidationError(
            f"build_chat_model requires a TEXT-modality config (got {config.modality})",
            details={"display_name": config.display_name},
        )
    if not config.model_name:
        raise ValidationError(
            "no default model_name configured for this TEXT provider; "
            "add one in Settings → LLM Providers",
            details={"display_name": config.display_name},
        )
    ts = config.text_settings()
    text_model = config.model_name

    api_key = (cipher or ApiKeyCipher()).decrypt(config.api_key_ciphertext)
    base_url = config.base_url
    preset = PRESETS.get(config.preset_key) if config.preset_key else None
    if preset:
        if not base_url:
            base_url = preset.default_base_url
        logger.info(
            "creating chat model for preset=%s model=%s",
            preset.preset_key,
            text_model,
        )

    extra_body: dict[str, Any] = {}
    if preset is not None:
        # Per-vendor mapper (GLM -> "enabled", MiniMax -> "adaptive", etc.).
        # Returns ``None`` when the preset doesn't support a CoT toggle,
        # in which case we simply omit the field rather than crashing the
        # admin's whole request because their preset is wrong.
        thinking_payload = preset.thinking_mode_for(bool(ts["thinking_enabled"]))
        if thinking_payload is not None:
            extra_body["thinking"] = thinking_payload

    # HTTP audit logger: inject an instrumented httpx.AsyncClient so
    # every ChatOpenAI call writes its wire request/response to
    # ``var/log/llm-http.log``. The probe at ``connectivity.py`` opts
    # out via ``skip_http_log=True`` so its 4-token ping doesn't pollute
    # the audit log — mirroring the existing convention where the probe
    # is excluded from the LangChain-callback ``llm-calls.log`` by
    # virtue of not passing ``config={"callbacks": ...}``.
    http_async_client: Any | None = None
    if not skip_http_log:
        http_async_client = get_instrumented_async_client(
            timeout=float(ts["timeout_seconds"]),
        )

    return ChatOpenAI(
        model=text_model,
        base_url=base_url,
        api_key=api_key,
        temperature=ts["temperature"],
        max_tokens=ts["max_tokens"],
        request_timeout=ts["timeout_seconds"],
        max_retries=max_retries,
        # Thinking goes via OpenAI's official ``extra_body`` extension
        # channel — NOT ``model_kwargs`` (that would be rejected as an
        # unexpected kwarg). Per-vendor mapping above decides the actual
        # ``thinking.type`` value the vendor accepts.
        extra_body=extra_body or None,
        # ``http_async_client=`` plumbs the instrumented AsyncClient
        # into ``openai.AsyncOpenAI(http_client=...)`` at
        # langchain_openai/chat_models/base.py:1317. ``None`` leaves
        # the default client in place (probe path).
        http_async_client=http_async_client,
    )


class LlmProviderFactory:
    def __init__(self, cipher: ApiKeyCipher | None = None) -> None:
        self._cipher = cipher or ApiKeyCipher()

    def build_chat_model(
        self,
        config: LlmProviderConfig,
        *,
        skip_http_log: bool = False,
    ) -> BaseChatModel:
        """Instance wrapper over the module-level ``build_chat_model``.

        Uses this factory's configured ``ApiKeyCipher``. Re-exports
        ``skip_http_log`` so the connectivity probe can opt out.
        """
        return build_chat_model(
            config,
            cipher=self._cipher,
            skip_http_log=skip_http_log,
        )

    async def get_default_config(self, session, *, modality: str = "TEXT") -> LlmProviderConfig:
        """Resolve the default LlmProviderConfig for a modality (first active by created_at)."""
        row = (
            await session.execute(
                select(LlmProviderConfigORM)
                .where(LlmProviderConfigORM.is_active == True)  # noqa: E712
                .where(LlmProviderConfigORM.modality == modality)
                .order_by(LlmProviderConfigORM.created_at.asc())
                .limit(1)
            )
        ).scalar_one_or_none()
        if row is None:
            raise NotFoundError(
                f"no active {modality} LLM provider configured; "
                "add one in Settings → LLM Providers",
                details={"hint": "POST /v1/llm-providers", "modality": modality},
            )
        return LlmProviderConfig(
            id=row.id,
            display_name=row.display_name,
            preset_key=row.preset_key,
            modality=row.modality,
            base_url=row.base_url,
            api_key_ciphertext=row.api_key_ciphertext,
            model_name=row.model_name,
            models=list(row.models or []),
            settings=dict(row.settings or {}),
            allow_private_network=row.allow_private_network,
            is_active=row.is_active,
            last_connected_at=row.last_connected_at.isoformat() if row.last_connected_at else None,
            created_at=row.created_at,
        )


__all__ = ["build_chat_model", "LlmProviderFactory"]