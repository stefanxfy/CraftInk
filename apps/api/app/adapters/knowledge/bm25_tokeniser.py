"""BM25 tokenisation helper (Phase B / B6.1).

Both ``ImportMaterialHandler`` (initial import) and the reimport Celery
task (``app.worker.tasks.reimport_all``) need to tokenise chunk text with
jieba and write rows into the BM25 inverted index. The tokenisation
itself is the same in both places — extracting it here so the import
path and the reimport path cannot drift on stop-word handling or
lowercasing rules.

Lazy import of jieba: keeps this module importable on hosts without
jieba installed (unit-test CI without the runtime dep). The jieba
dictionary is loaded once and cached by jieba itself; subsequent calls
are fast.

Stop-word handling (per selection doc §3.5 / §4.3.5 — "哈工大/百度
停用词表 + df<2 过滤" must coexist):
  - Stop words are loaded from ``stopwords.txt`` (next to this module) —
    the merged 哈工大 + 百度 tables (~2000 deduped tokens: Chinese
    function words, ~547 English function words from Baidu, and the
    punctuation/symbols those tables include). They are filtered **here**,
    at tokenise time, so neither the inverted-index writes nor the
    query-time tokeniser ever see them. This is the *frequency* axis.
  - The ``df < 2`` filter in ``search_bm25`` handles the *rarity* axis
    (tokens appearing in a single chunk inflate IDF with noise). The two
    are complementary, not substitutes — both must stay.

Optional domain dictionary: if ``craftInk_terms.txt`` exists (checked in
``var/`` then next to this module), it is loaded once via
``jieba.load_userdict`` so domain jargon segments as atomic tokens.
"""
from __future__ import annotations

from functools import lru_cache
from pathlib import Path


@lru_cache(maxsize=1)
def _ensure_userdict() -> bool:
    """Load ``craftInk_terms.txt`` once if it exists.

    Searched in ``var/`` (runtime config dir) then next to this module.
    Returns ``True`` if a user dict was loaded. Idempotent via
    ``lru_cache`` so repeated tokenise calls don't re-load.
    """
    import jieba  # local import — keeps the module import light

    candidates = [
        Path("var/craftInk_terms.txt"),
        Path(__file__).with_name("craftInk_terms.txt"),
    ]
    for path in candidates:
        if path.is_file():
            jieba.load_userdict(str(path))
            return True
    return False


@lru_cache(maxsize=1)
def _load_stopwords() -> frozenset[str]:
    """Load the merged HIT + Baidu stop-word table once.

    ``stopwords.txt`` (next to this module) is the deduped union of the
    哈工大 and 百度 stop-word lists. It covers Chinese function words,
    ~547 English function words (Baidu), and the punctuation/symbols those
    tables ship with — so the symbols ``(`` ``)`` ``.`` ``/`` ``-`` etc.
    that appear in the HIT table are filtered along with the words.

    Returns an empty set if the file is missing (tokenise then degrades to
    "no stop-word filtering" — functional but noisy; a warning is logged).
    Idempotent via ``lru_cache``.
    """
    import logging

    path = Path(__file__).with_name("stopwords.txt")
    if not path.is_file():
        logging.getLogger(__name__).warning(
            "stopwords file not found at %s — BM25 tokenise will not filter "
            "stop words. Ship app/adapters/knowledge/stopwords.txt.",
            path,
        )
        return frozenset()
    words: set[str] = set()
    for line in path.read_text(encoding="utf-8").splitlines():
        w = line.strip().lower()
        if w:
            words.add(w)
    return frozenset(words)


def tokenise_for_bm25(text: str) -> list[str]:
    """jieba tokenisation for BM25 (per knowledge-base-rag §4.3.4).

    Returns a list of lowercase tokens with whitespace stripped and the
    merged HIT+Baidu stop words removed. ``jieba.lcut_for_search`` is the
    search-optimised variant (over-segments long phrases for recall).
    """
    import jieba  # local import — keeps the module import light

    _ensure_userdict()  # no-op after first call (lru_cache)
    stopwords = _load_stopwords()
    lowered = text.lower()
    return [
        tok
        for tok in (t.strip() for t in jieba.lcut_for_search(lowered))
        if tok and tok not in stopwords
    ]


__all__ = ["tokenise_for_bm25"]
