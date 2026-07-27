"""Celery tasks: import_markdown_material / import_web_material / import_project_material.

Each task loads the persisted `Material` (created by the HTTP layer in
`IMPORTING` state), delegates to `ImportMaterialCommand` to resolve content
by `payload_cache["kind"]`, parse, chunk, embed, persist and finally flip
the material to READY. Any exception is captured and turned into a FAILED
material with a structured `import_error` so the user can inspect and retry.

No `# intentionally stubbed` paths remain — the MVP pipeline is fully
implemented behind the command layer; the worker only orchestrates Celery +
DB session lifetime.
"""
from __future__ import annotations

import asyncio
import logging
import os
import uuid
from typing import Any

from app.application.commands.import_material import (
    ImportMaterialCommand,
    ImportMaterialHandler,
)
from app.infrastructure.celery.app import celery_app
from app.infrastructure.db.session import transaction

logger = logging.getLogger(__name__)


async def _run_command(material_id: uuid.UUID) -> None:
    """Build the command and run it inside a transactional session.

    Loads the material to fetch `payload_cache` (jsonb) — this is the same
    payload the HTTP layer stored when the import was enqueued, so retries
    and task invocations are interchangeable.
    """
    from app.adapters.persistence.knowledge_repository import MaterialRepositoryImpl

    async with transaction() as session:
        repo = MaterialRepositoryImpl(session)
        material = await repo.get(material_id)
        if material is None:
            raise RuntimeError(f"material {material_id} not found")
        payload = material.payload_cache or {
            "kind": "markdown",
            "content": "",
        }
        handler = ImportMaterialHandler(session)
        await handler.handle(
            ImportMaterialCommand(material_id=material_id, payload=payload)
        )


@celery_app.task(
    name="app.worker.tasks.import_material.import_markdown_material",
    bind=True,
    max_retries=0,
    acks_late=True,
)
def import_markdown_material(self, *, material_id: str, markdown: str) -> dict[str, Any]:
    """Import a markdown payload.

    The HTTP layer has already created the Material in IMPORTING state and
    cached the markdown in `payload_cache["content"]`. We re-read it from
    the cache (not from `markdown` arg, in case the worker is invoked via
    retry) to keep behaviour consistent with `retry_import`.
    """
    logger.info("import_markdown start material_id=%s", material_id)
    try:
        asyncio.run(_run_command(uuid.UUID(material_id)))
    except Exception as exc:  # noqa: BLE001 — Celery must always log the failure
        logger.exception("import_markdown failed material_id=%s err=%s", material_id, exc)
        _mark_failed_sync(material_id, str(exc))
        return {"material_id": material_id, "status": "FAILED", "error": str(exc)}
    return {"material_id": material_id, "status": "READY"}


@celery_app.task(
    name="app.worker.tasks.import_material.import_web_material",
    bind=True,
    max_retries=0,
    acks_late=True,
)
def import_web_material(
    self,
    *,
    material_id: str,
    source_url: str,
    allow_private_network: bool,
) -> dict[str, Any]:
    """Import a web page.

    Like markdown: payload is cached on the Material row; `source_url` /
    `allow_private_network` kwargs are passed for backwards compatibility
    with the HTTP layer but the handler reads from `payload_cache`.
    """
    logger.info("import_web start material_id=%s url=%s", material_id, source_url)
    try:
        asyncio.run(_run_command(uuid.UUID(material_id)))
    except Exception as exc:  # noqa: BLE001
        logger.exception("import_web failed material_id=%s err=%s", material_id, exc)
        _mark_failed_sync(material_id, str(exc))
        return {"material_id": material_id, "status": "FAILED", "error": str(exc)}
    return {"material_id": material_id, "status": "READY"}


@celery_app.task(
    name="app.worker.tasks.import_material.import_project_material",
    bind=True,
    max_retries=0,
    acks_late=True,
)
def import_project_material(self, *, material_id: str, zip_path: str) -> dict[str, Any]:
    """Import a project from a ZIP file.

    The ZIP has already been scanned by `ZipSafetyGuard` at upload time.
    The handler still re-validates because files on disk may have been
    replaced, and cleans up the staged file after the import completes.
    """
    logger.info("import_project start material_id=%s zip=%s", material_id, zip_path)
    try:
        asyncio.run(_run_command(uuid.UUID(material_id)))
    except Exception as exc:  # noqa: BLE001
        logger.exception("import_project failed material_id=%s err=%s", material_id, exc)
        _mark_failed_sync(material_id, str(exc))
        return {"material_id": material_id, "status": "FAILED", "error": str(exc)}
    finally:
        # Best-effort cleanup; never raise on cleanup failure.
        try:
            if zip_path and os.path.exists(zip_path):
                os.unlink(zip_path)
        except Exception:  # noqa: BLE001
            logger.warning("failed to remove staged zip %s", zip_path)
    return {"material_id": material_id, "status": "READY"}


def _mark_failed_sync(material_id: str, error_message: str) -> None:
    """Persist a FAILED state when the async path raised before the handler
    could mark the material itself (e.g. DB session failure mid-pipeline)."""
    from app.adapters.persistence.knowledge_repository import MaterialRepositoryImpl

    async def _run() -> None:
        try:
            async with transaction() as session:
                repo = MaterialRepositoryImpl(session)
                material = await repo.get(uuid.UUID(material_id))
                if material is None:
                    return
                material.mark_failed(
                    {
                        "code": "IMPORT_PIPELINE_ERROR",
                        "message": error_message,
                    }
                )
                await repo.update(material)
        except Exception:  # noqa: BLE001 — outer catch-all so worker never crashes
            logger.exception("mark_failed_sync also failed material_id=%s", material_id)

    try:
        asyncio.run(_run())
    except Exception:  # noqa: BLE001
        logger.exception("asyncio.run failed during mark_failed_sync")