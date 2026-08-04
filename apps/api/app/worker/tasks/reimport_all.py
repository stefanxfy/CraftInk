"""Celery task: reimport_all_materials (Phase B / B6).

Atomically re-chunks + re-embeds every non-FAILED material in the corpus
with the Phase B stack (bge-m3 + jieba BM25). See
[docs/knowledge-base-rag-tech-selection.md §4.4.2](../docs/knowledge-base-rag-tech-selection.md)
for the rationale — the old 256-dim HashBasedEmbedder vectors are
meaningless because Phase A changed chunk_size, added overlap, and
introduced AST-aware code chunking, so we must re-derive chunks from
scratch.

Per-material pipeline (transactional):

  1. ``repo.delete_chunks_for_material(material_id)`` — cascades to
     ``material_embeddings`` and ``bm25_terms`` (FK ON DELETE CASCADE).
  2. Re-parse the payload via ``ImportMaterialHandler.handle()`` (this
     picks the right parser for kind=markdown/web/code/pdf/project).
  3. Embed with the BgeM3Embedder wired in B5 (1024-dim; writes
     ``embedding_v1024``).
  4. Tokenise with jieba + write ``bm25_terms`` + maintain
     ``word_dictionary.df`` via ``repo.add_bm25_terms``.

Progress / observability:
  - Logs ``{ done / total }`` per material so the user can see how long
    the backfill will take.
  - Idempotent: a single-material failure marks that material FAILED
    with a structured error and the loop continues. The task returns a
    summary ``{ processed, failed, errors: [...] }``.

Designed for resumability:
  - The task takes an optional ``material_ids`` filter so an admin can
    re-run just the failed ones.
  - ``reimport_all_materials.delay(material_ids=None)`` does the full
    corpus; ``.delay(material_ids=[...])`` does a subset.
"""
from __future__ import annotations

import asyncio
import logging
import uuid
from dataclasses import dataclass, field
from typing import Iterable, Optional

from app.infrastructure.celery.app import celery_app
from app.infrastructure.db.session import transaction

logger = logging.getLogger(__name__)


@dataclass
class ReimportSummary:
    """Result of ``reimport_all_materials`` — also serialised to the
    Celery result backend so the admin endpoint can show progress."""

    total: int = 0
    processed: int = 0
    failed: int = 0
    errors: list[dict] = field(default_factory=list)


# --------------------------------------------------------------------------
# BM25 tokenisation — see ``app.adapters.knowledge.bm25_tokeniser`` for the
# shared implementation. The import path (``import_material``) and the
# reimport path both use this helper so tokenisation rules (lowercasing,
# cut_for_search vs lcut, stop-word handling) cannot drift.
# --------------------------------------------------------------------------


# --------------------------------------------------------------------------
# Per-material re-chunk + re-embed + re-bm25
# --------------------------------------------------------------------------


async def _reimport_one(
    material_id: uuid.UUID,
    *,
    embedder,
) -> None:
    """Re-parse, re-embed, re-bm25 one material in a single transaction.

    The session is shared with the chunk write — when this function
    returns cleanly, the chunk + embedding + bm25 rows are committed.
    On any exception, the worker boundary catches and flips the material
    to FAILED (see ``ImportMaterialHandler.handle``).
    """
    from app.adapters.knowledge.markdown_parser import MarkdownParser
    from app.adapters.knowledge.markitdown_parser import MarkitdownParser
    from app.adapters.knowledge.project_parser import ProjectParser
    from app.adapters.knowledge.tree_sitter_parser import TreeSitterParser
    from app.adapters.knowledge.web_fetcher import WebFetcher
    from app.adapters.persistence.knowledge_repository import MaterialRepositoryImpl
    from app.application.commands.import_material import (
        ImportMaterialCommand,
        ImportMaterialHandler,
    )

    async with transaction() as session:
        repo = MaterialRepositoryImpl(session)
        material = await repo.get(material_id)
        if material is None:
            raise RuntimeError(f"material {material_id} not found")
        if material.status == "FAILED":
            # Skip already-failed materials — admin uses RetryImportCommand
            # for those. The reimport task is for the bulk happy-path.
            logger.info("reimport: skipping FAILED material id=%s", material_id)
            return

        # 1. Delete old chunks (cascades to embeddings + bm25).
        deleted = await repo.delete_chunks_for_material(material_id)
        logger.info(
            "reimport: material_id=%s deleted %d old chunks",
            material_id,
            deleted,
        )

        # 1a. Flip status to IMPORTING so the handler's ``mark_ready()``
        # call is legal. Without this, a READY material would fail with
        # ``IllegalStateTransition`` (READY→READY not allowed). The
        # MATERIAL_TRANSITIONS table now permits READY→IMPORTING to
        # support reimport.
        material.mark_importing()
        await repo.update(material)

        # 2. Re-parse + re-embed. We bypass ImportMaterialHandler's top-level
        # failure flip because the reimport path is best-effort per-material
        # — a single failure should not abort the whole batch.
        handler = ImportMaterialHandler(
            session,
            parser=MarkdownParser(),
            web_fetcher=WebFetcher(),
            project_parser=ProjectParser(),
            tree_sitter_parser=TreeSitterParser(),
            markitdown_parser=MarkitdownParser(),
            embedder=embedder,
        )
        await handler.handle(
            ImportMaterialCommand(material_id=material_id, payload=material.payload_cache or {})
        )

        # NOTE: BM25 is written by ``ImportMaterialHandler._persist_chunks``
        # — the same path the initial import uses (tokenises each chunk via
        # the shared ``bm25_tokeniser`` and calls ``add_bm25_terms``). An
        # earlier version of reimport duplicated that loop here, which
        # double-wrote every (word, chunk) pair and inflated ``df`` on each
        # reimport run (found via the H1 post-reimport df-consistency check,
        # 2026-08-03). Do NOT re-add a BM25 loop here — ``handler.handle``
        # already did it inside this same transaction.


async def _run_reimport(
    material_ids: Optional[list[uuid.UUID]] = None,
) -> ReimportSummary:
    """Inner async coroutine — runs the per-material reimport inside one
    Celery task. ``material_ids`` is None for the full corpus."""
    from app.adapters.knowledge.embedding_service import EmbeddingService
    from app.adapters.persistence.knowledge_repository import MaterialRepositoryImpl

    summary = ReimportSummary()

    # List materials to reimport. We use a fresh session so the list
    # survives the per-material transaction commits.
    async with transaction() as session:
        repo = MaterialRepositoryImpl(session)
        if material_ids:
            materials = []
            for mid in material_ids:
                m = await repo.get(mid)
                if m is not None:
                    materials.append(m)
        else:
            # Full corpus: READY + IMPORTING materials. ARCHIVED is excluded
            # on purpose — the user explicitly archived it, so reimport must
            # not silently resurrect it. FAILED is excluded because the
            # admin path is ``RetryImportCommand``, not this bulk task.
            from sqlalchemy import select

            from app.infrastructure.db.models import MaterialORM

            rows = (
                await session.execute(
                    select(MaterialORM).where(
                        MaterialORM.status.in_(["READY", "IMPORTING"])
                    )
                )
            ).scalars().all()
            materials = [repo._from_orm(r) for r in rows]  # noqa: SLF001 — internal helper

    summary.total = len(materials)
    logger.info("reimport: starting on %d materials", summary.total)

    # Defensive lazy-load: if the worker_process_init signal failed to
    # warm the embedder (e.g. loguru/stdlib logging mismatch, model not
    # cached yet, etc.), the task itself installs a fresh instance.
    # ``EmbeddingService.default()`` raises RuntimeError when nothing
    # is configured — we catch that and load on demand.
    try:
        embedder = EmbeddingService.default()
    except RuntimeError:
        from app.adapters.knowledge.bge_m3_embedder import BgeM3Embedder

        logger.warning(
            "reimport: EmbeddingService.default() raised — loading BgeM3Embedder on demand"
        )
        lazy = BgeM3Embedder()
        lazy._ensure_model()  # noqa: SLF001 — eager warm inside the task
        EmbeddingService.set_default(lazy)
        embedder = EmbeddingService.default()

    for idx, m in enumerate(materials, start=1):
        try:
            await _reimport_one(m.id, embedder=embedder)
            summary.processed += 1
        except Exception as exc:  # noqa: BLE001 — per-material failure is non-fatal
            summary.failed += 1
            summary.errors.append(
                {
                    "material_id": str(m.id),
                    "error": str(exc),
                    "type": type(exc).__name__,
                }
            )
            logger.exception("reimport: material_id=%s failed", m.id)
        if idx % 10 == 0 or idx == summary.total:
            logger.info(
                "reimport: progress %d/%d (processed=%d failed=%d)",
                idx,
                summary.total,
                summary.processed,
                summary.failed,
            )
    return summary


# --------------------------------------------------------------------------
# Celery task wrappers
# --------------------------------------------------------------------------


@celery_app.task(name="app.worker.tasks.reimport_all.reimport_all_materials")
def reimport_all_materials(material_ids: Optional[Iterable[str]] = None) -> dict:
    """Synchronous Celery entry point.

    Args:
        material_ids: optional list of UUID strings to reimport. ``None``
            means reimport the entire READY+IMPORTING corpus.

    Returns:
        dict with ``total / processed / failed / errors`` so the admin
        endpoint can poll the result.
    """
    ids = [uuid.UUID(m) for m in material_ids] if material_ids else None
    summary = asyncio.run(_run_reimport(material_ids=ids))
    return {
        "total": summary.total,
        "processed": summary.processed,
        "failed": summary.failed,
        "errors": summary.errors,
    }
