"""RetryImport command (T089a / US3 / FR-005 + FR-008).

Re-runs an ImportMaterial for a FAILED material whose retry budget has not
been exhausted. The original payload must be present in `material.payload_cache`
(jsonb) — set by the first import — because the Celery task kwargs do not
survive across worker restarts and we do not want to force the user to
re-upload.

Behaviour:
  - material.status must be FAILED (enforced by `material.can_retry()`).
  - retry_count < max_retries (default 3).
  - retry_count is incremented on success — *before* the inner handler runs —
    so a transient parser failure does not double-charge the budget.
"""
from __future__ import annotations

import uuid
from dataclasses import dataclass

from sqlalchemy.ext.asyncio import AsyncSession

from app.adapters.persistence.knowledge_repository import MaterialRepositoryImpl
from app.application.commands.import_material import ImportMaterialCommand, ImportMaterialHandler
from app.domain.knowledge.material import Material
from app.domain.shared.errors import ConflictError, NotFoundError


@dataclass
class RetryImportCommand:
    material_id: uuid.UUID


class RetryImportHandler:
    DEFAULT_MAX_RETRIES = 3

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def handle(self, cmd: RetryImportCommand, *, max_retries: int | None = None) -> Material:
        repo = MaterialRepositoryImpl(self._session)
        material = await repo.get(cmd.material_id)
        if material is None:
            raise NotFoundError(f"material {cmd.material_id} not found")

        budget = max_retries or self.DEFAULT_MAX_RETRIES
        if not material.can_retry(max_retries=budget):
            raise ConflictError(
                "material is not in a retryable state",
                details={
                    "current_status": material.status,
                    "retry_count": material.retry_count,
                    "max_retries": budget,
                },
            )

        if not material.payload_cache:
            raise ConflictError(
                "retry requires original payload; please re-import the material",
                details={"material_id": str(material.id)},
            )

        # Optimistically increment retry_count and flip back to IMPORTING so
        # the inner handler can write its chunks without fighting the state
        # machine. If the inner handler fails it will mark FAILED again.
        material.retry_import()
        await repo.update(material)

        inner = ImportMaterialHandler(self._session)
        return await inner.handle(ImportMaterialCommand(material_id=material.id, payload=material.payload_cache))