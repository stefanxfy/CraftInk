"""LLM adapter package (US5 refactor — Step 7 done).

The old raw-httpx ``LlmProvider`` / ``GenerationRequest`` / ``GenerationResponse``
abstractions are gone. The single HTTP core is now langchain ``ChatOpenAI``,
constructed by :func:`app.adapters.llm.factory.build_chat_model` and wrapped
as a ``BaseChatModel``. ``ProviderError`` stays as the canonical classification
for all error codes the rest of the codebase depends on.
"""
from app.adapters.llm.deterministic import DeterministicChatModel
from app.adapters.llm.error_translate import ProviderError, translate_llm_error
from app.adapters.llm.factory import LlmProviderFactory, build_chat_model
from app.adapters.llm.presets import GLM_PRESET, MINIMAX_PRESET

__all__ = [
    "build_chat_model",
    "LlmProviderFactory",
    "DeterministicChatModel",
    "ProviderError",
    "translate_llm_error",
    "MINIMAX_PRESET",
    "GLM_PRESET",
]