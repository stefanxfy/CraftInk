"""C7 — CLI eval runner for the hybrid retriever.

Reads an eval set from a JSON file, instantiates the production
``HybridRetriever`` (dense + BM25 + optional reranker), runs
``evaluate()`` (hit_rate@k / recall@k / MRR), and asserts the
``recall@10 ≥ 0.80`` threshold gate (selection doc §6.11).

Eval set JSON format
--------------------
::

    [
      {
        "query": "R3 主题检索样例",
        "expected_chunk_ids": ["<uuid>", "<uuid>", ...],
        "scope": {                       # optional, default = whole corpus
          "material_ids": ["<uuid>", ...],   # None = absent, [] = explicit empty
          "exclude_material_ids": [],
          "directory_ids": [],
          "tags": [],
          "memory_types": [],
          "code_symbols": []
        }
      },
      ...
    ]

CLI
---
::

    # Run against a saved eval set, default top_k=10, with rerank:
    python scripts/eval_hybrid_retrieval.py --eval-set var/eval/sample.json

    # Run WITHOUT rerank to A/B test the reranker's contribution:
    python scripts/eval_hybrid_retrieval.py --eval-set var/eval/sample.json --no-rerank

    # Custom threshold (e.g. a tighter smoke-test gate):
    python scripts/eval_hybrid_retrieval.py --eval-set X --threshold 0.85

Exit code: 0 if recall@k ≥ threshold (or --no-gate), 1 otherwise.

Note on persistence / fixtures
------------------------------
This script reads from a JSON file the operator authors (or that a
future seed script generates from the live knowledge base). It does
NOT auto-mine queries from chunk content — that would be a circular
"evaluate the retriever against itself" evaluation. The eval set is
human-curated for now; the C8 step is "调参 + 端到端", which validates
the pipeline against a real task end-to-end (the e2e test is a
separate concern from this metric-driven eval).
"""
from __future__ import annotations

import argparse
import asyncio
import json
import logging
import os
import sys
import uuid
from pathlib import Path
from typing import Any

# Set OMP threads BEFORE importing torch — bench_bge_m3_cpu.py pattern.
os.environ.setdefault("OMP_NUM_THREADS", "8")


_DEFAULT_EVAL_SET = Path("var/eval/hybrid_sample.json")
_DEFAULT_THRESHOLD = 0.80
_DEFAULT_TOP_K = 10


def _parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Evaluate the hybrid retriever on a saved eval set "
        "and gate on recall@k.",
    )
    parser.add_argument(
        "--eval-set",
        type=Path,
        default=_DEFAULT_EVAL_SET,
        help=f"Path to the eval set JSON (default: {_DEFAULT_EVAL_SET})",
    )
    parser.add_argument(
        "--top-k",
        type=int,
        default=_DEFAULT_TOP_K,
        help=f"Cutoff for hit / recall computation (default: {_DEFAULT_TOP_K})",
    )
    parser.add_argument(
        "--threshold",
        type=float,
        default=_DEFAULT_THRESHOLD,
        help=f"recall@k floor (default: {_DEFAULT_THRESHOLD})",
    )
    parser.add_argument(
        "--no-rerank",
        action="store_true",
        help="A/B test: skip the BgeReranker step, evaluate fused-only ranking.",
    )
    parser.add_argument(
        "--no-gate",
        action="store_true",
        help="Print report but don't fail on threshold miss (for debugging).",
    )
    parser.add_argument(
        "--verbose",
        action="store_true",
        help="Verbose logging (retriever warnings etc).",
    )
    return parser.parse_args(argv)


# ---------------------------------------------------------------------------
# JSON loader
# ---------------------------------------------------------------------------


def _load_eval_set(path: Path) -> list[dict[str, Any]]:
    """Load the raw JSON list. Schema validation happens in
    ``_parse_examples`` so we surface field-level errors here."""
    if not path.exists():
        raise FileNotFoundError(
            f"eval set not found: {path}. Create it as a JSON list of "
            f"{{query, expected_chunk_ids, [scope]}} objects."
        )
    with path.open("r", encoding="utf-8") as fh:
        data = json.load(fh)
    if not isinstance(data, list):
        raise ValueError(
            f"eval set root must be a JSON list; got {type(data).__name__}"
        )
    return data


def _parse_scope(raw: dict[str, Any] | None) -> Any:
    """Convert a JSON scope object to a ScopeFilter, or ``None`` when the
    key is missing (meaning "whole corpus").

    The conversion is deliberately permissive — unknown fields are
    dropped with a warning rather than rejected, so adding a new scope
    field in the source doesn't break older eval sets.
    """
    if raw is None:
        return None

    from app.adapters.retrieval.scope_filter import ScopeFilter

    def _u(v: Any) -> list[uuid.UUID] | None:
        if v is None:
            return None
        if not isinstance(v, list):
            raise ValueError(f"scope field must be a list; got {type(v).__name__}")
        return [uuid.UUID(str(x)) for x in v]

    return ScopeFilter(
        material_ids=_u(raw.get("material_ids")),
        exclude_material_ids=_u(raw.get("exclude_material_ids")),
        directory_ids=_u(raw.get("directory_ids")),
        tags=list(raw.get("tags") or []),
        memory_types=list(raw.get("memory_types") or []),
        code_symbols=list(raw.get("code_symbols") or []),
    )


def _parse_examples(raw: list[dict[str, Any]]) -> list[Any]:
    """Convert raw JSON dicts to ``EvalExample`` instances, with helpful
    error messages."""
    from app.adapters.retrieval.eval import EvalExample

    examples: list[EvalExample] = []
    for i, entry in enumerate(raw):
        if not isinstance(entry, dict):
            raise ValueError(f"eval[{i}]: must be an object, got {type(entry).__name__}")
        query = entry.get("query")
        if not isinstance(query, str) or not query.strip():
            raise ValueError(f"eval[{i}]: 'query' must be a non-empty string")
        raw_ids = entry.get("expected_chunk_ids") or []
        if not isinstance(raw_ids, list):
            raise ValueError(
                f"eval[{i}]: 'expected_chunk_ids' must be a list; got {type(raw_ids).__name__}"
            )
        try:
            ids = [uuid.UUID(str(x)) for x in raw_ids]
        except (ValueError, AttributeError, TypeError) as e:
            raise ValueError(f"eval[{i}]: bad uuid in expected_chunk_ids: {e}") from e
        scope = _parse_scope(entry.get("scope"))
        examples.append(
            EvalExample.from_iterable(query, ids, scope=scope)
        )
    return examples


# ---------------------------------------------------------------------------
# Production wiring — instantiate the real HybridRetriever + dependencies
# ---------------------------------------------------------------------------


async def _build_production_retriever() -> Any:
    """Build the real HybridRetriever wired to the project's DB session.

    Uses ``EmbeddingService.default()`` + ``default_reranker()`` so the
    script picks up whatever the runtime has registered (bge-m3 in
    prod, a fake in tests). The session is a short-lived one — we
    don't need the LangGraph / checkpoint plumbing here.
    """
    from sqlalchemy.ext.asyncio import AsyncSession

    from app.adapters.knowledge.embedding_service import EmbeddingService
    from app.adapters.persistence.knowledge_repository import MaterialRepositoryImpl
    from app.adapters.retrieval.bge_reranker import default_reranker
    from app.adapters.retrieval.bm25_retriever import BM25Retriever
    from app.adapters.retrieval.dense_retriever import DenseRetriever
    from app.adapters.retrieval.hybrid_retriever import HybridRetriever
    from app.infrastructure.db.session import session_scope

    embedder = EmbeddingService.default()
    async with session_scope() as session:
        repo = MaterialRepositoryImpl(session)
        dense = DenseRetriever(session, repo, embedder)
        bm25 = BM25Retriever(repo)
        reranker = default_reranker()
        # HybridRetriever doesn't strictly need the session — it hands
        # the per-call session to DenseRetriever at construction. So we
        # need the session to outlive the construction; we use the
        # context manager to keep it alive for the whole eval run.
        retriever = HybridRetriever(dense=dense, bm25=bm25, reranker=reranker)

        # Yield the retriever to the caller while keeping the session
        # alive inside the ``async with``.
        yield retriever, session


# ---------------------------------------------------------------------------
# main
# ---------------------------------------------------------------------------


async def _main(args: argparse.Namespace) -> int:
    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s :: %(message)s",
    )

    raw = _load_eval_set(args.eval_set)
    examples = _parse_examples(raw)
    logger_module = logging.getLogger(__name__)
    logger_module.info(
        "loaded %d eval examples from %s",
        len(examples), args.eval_set,
    )

    from app.adapters.retrieval.eval import evaluate

    # The session is held by _build_production_retriever's ``async with``.
    # We collect results inside, then let the context manager close.
    report = None
    async for retriever, _session in _build_production_retriever():
        report = await evaluate(
            retriever,
            examples,
            top_k=args.top_k,
            use_rerank=not args.no_rerank,
        )

    print(report.summary())

    if args.no_gate:
        return 0

    if report.n == 0:
        logger_module.error(
            "no examples had a non-empty expected_chunk_ids; cannot gate on recall@%d",
            args.top_k,
        )
        return 2

    if report.meets_threshold(recall_threshold=args.threshold):
        logger_module.info(
            "PASS: recall@%d = %.3f ≥ %.3f threshold",
            args.top_k, report.recall_at_k, args.threshold,
        )
        return 0

    logger_module.error(
        "FAIL: recall@%d = %.3f < %.3f threshold",
        args.top_k, report.recall_at_k, args.threshold,
    )
    return 1


def main(argv: list[str] | None = None) -> int:
    # asyncio.run is fine here — the script is a one-shot CLI; we
    # don't need a long-lived event loop.
    try:
        return asyncio.run(_main(_parse_args(argv)))
    except KeyboardInterrupt:
        return 130


if __name__ == "__main__":
    sys.exit(main())
