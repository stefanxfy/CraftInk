"""Lazy-loaded bge-m3 token counter shared by chunking code.

Why this module exists
----------------------
The chunking pipeline (``MarkdownParser``, ``ProjectParser``,
``TreeSitterParser`` — see ``docs/knowledge-base-rag-tech-selection.md`` §3)
all need to count tokens against the **same** model that produces
embeddings. bge-m3's tokenizer is the only one we have a hard contract
with: it must equal the dimension / token boundary the embedder uses.

The tokenizer ships as a HuggingFace model (~5 MB on disk for
``tokenizer.json`` + sentencepiece model). Loading it eagerly on module
import would slow down every test that doesn't care about token counts
and would also pull in ``transformers`` from the app shell — even when
the operator is just running migrations.

So: lazy-load on first call, cached for the rest of the process via
``lru_cache``. Tests inject a fast counter (a ``lambda text: int``) and
never trigger the load.

What this is NOT
----------------
- Not the chunking algorithm. That's in ``markdown_parser`` /
  ``tree_sitter_parser``.
- Not the embedder. That's in ``bge_m3_embedder`` (Phase B).
- Not a substitute for o200k_base (LLM prompt token counting) — that
  belongs at the LLM boundary (see selection doc §3.2.1).
"""
from __future__ import annotations

import logging
from collections.abc import Callable


logger = logging.getLogger(__name__)

# bge-m3 is XLM-RoBERTa-based. Its tokenizer produces subword tokens that
# are also the input IDs consumed by BGEM3FlagModel.encode. We use the same
# tokenizer for chunk-size enforcement so that ``token_count`` on each chunk
# matches what the embedder will actually see.
BGE_M3_MODEL_NAME = "BAAI/bge-m3"

# Public type alias: anything callable that maps text → token count.
# Production binds this to a real bge-m3 encode; tests bind to a mock.
TokenCounter = Callable[[str], int]

# Process-wide state for the lazy tokenizer load (M5):
#   ``_tokenizer_attempted`` False → not tried yet
#   ``_tokenizer`` None       → tried & failed → callers use heuristic
#   ``_tokenizer`` <obj>      → loaded ok
_tokenizer = None
_tokenizer_attempted = False


def _load_tokenizer():
    """Load the bge-m3 tokenizer once per process (M5: failure-tolerant).

    Returns the tokenizer on success, or ``None`` on failure (offline /
    not installed / network blocked) so callers fall back to a heuristic
    instead of crashing the whole import pipeline. ``HF_HUB_OFFLINE=1``
    forces a cache-only load — recommended in production with a
    pre-populated HF cache for accurate token counts. Idempotent: the
    attempt is memoised so the warning logs once, not per chunk.
    """
    global _tokenizer, _tokenizer_attempted
    if _tokenizer_attempted:
        return _tokenizer
    _tokenizer_attempted = True
    try:
        from transformers import AutoTokenizer  # local import: keep startup light

        _tokenizer = AutoTokenizer.from_pretrained(BGE_M3_MODEL_NAME)
        return _tokenizer
    except Exception as exc:  # noqa: BLE001 — offline / missing dep
        logger.warning(
            "bge-m3 tokenizer unavailable (%s); chunk-size estimation "
            "falls back to the len//4 heuristic (underestimates CJK). Set "
            "HF_HUB_OFFLINE=1 with a pre-populated cache for accurate counts.",
            exc,
        )
        _tokenizer = None
        return None


def _heuristic_tokens(text: str) -> int:
    """``len // 4`` fallback — matches the pre-A1 behaviour. Underestimates
    CJK (≈1 token/char vs the heuristic's 4 chars/token) but keeps the
    chunking pipeline running when the real tokenizer cannot load."""
    return max(1, len(text) // 4)


def count_bge_m3_tokens(text: str) -> int:
    """Count bge-m3 subword tokens in ``text`` (no special tokens).

    Falls back to the ``len // 4`` heuristic when the tokenizer cannot
    load (offline / missing) so import never hard-fails on a missing HF
    cache. Used by ``MarkdownParser`` / ``ProjectParser`` /
    ``TreeSitterParser`` for the ``max_tokens_per_chunk`` budget and
    per-chunk token statistics.
    """
    tokenizer = _load_tokenizer()
    if tokenizer is None:
        return _heuristic_tokens(text)
    return len(tokenizer.encode(text, add_special_tokens=False))


__all__ = ["BGE_M3_MODEL_NAME", "TokenCounter", "count_bge_m3_tokens"]