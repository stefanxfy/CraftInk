"""TransferArticleToKnowledge command (T083 / US3 / FR-007 + FR-028).

Converts a COMPLETED `ArticleVersion` into a Material so it can be reused in
future tasks. The article's paragraphs are concatenated into a Markdown
body, the material is stored as `material_type=MARKDOWN`, and the
origin `task_id` is preserved on `material.source_task_id` for traceability.

Conflict policy (per FR-007):
  - `reject` (default): if a material with the same name already exists in
    the target directory, raise ConflictError("NAME_CONFLICT"). The user
    can then pick `rename` or `replace` explicitly.
  - `replace`: delete the existing material (cascading its chunks via FK).
  - `rename`: append ` (2)`, ` (3)`, … until a free name is found.

Non-COMPLETED article versions are rejected — we don't want to import a
draft or a discarded version as "the source of truth".
"""
from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from typing import Literal, Optional

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.adapters.persistence.knowledge_repository import MaterialRepositoryImpl
from app.domain.knowledge.material import Material, MaterialChunk
from app.infrastructure.db.models import ArticleVersionORM, ParagraphORM
from app.domain.shared.errors import ConflictError, NotFoundError


ConflictPolicy = Literal["reject", "replace", "rename"]


@dataclass
class TransferArticleToKnowledgeCommand:
    article_version_id: uuid.UUID
    material_name: str
    directory_id: Optional[uuid.UUID] = None
    tags: list[str] = field(default_factory=list)
    conflict_policy: ConflictPolicy = "reject"


class TransferArticleToKnowledgeHandler:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def handle(self, cmd: TransferArticleToKnowledgeCommand) -> Material:
        version = await self._fetch_version(cmd.article_version_id)
        if version.status != "COMPLETED":
            raise ConflictError(
                "only COMPLETED article versions can be transferred",
                details={"version_id": str(cmd.article_version_id), "status": version.status},
            )

        body_md = await self._fetch_version_body(cmd.article_version_id)
        if not body_md.strip():
            raise ConflictError(
                "article version has no paragraph content; nothing to transfer",
                details={"version_id": str(cmd.article_version_id)},
            )

        repo = MaterialRepositoryImpl(self._session)
        name = await self._resolve_name(repo, cmd.material_name, cmd.directory_id, cmd.conflict_policy)

        material = Material(
            name=name,
            material_type="MARKDOWN",
            directory_id=cmd.directory_id,
            status="READY",
            tags=cmd.tags,
            source_task_id=version.task_id,
            payload_cache={"kind": "markdown", "content": body_md},
        )
        await repo.add(material)

        # Split into chunks via MarkdownParser (consistent with import flow).
        from app.adapters.knowledge.markdown_parser import MarkdownParser

        chunks = MarkdownParser().parse(body_md, material_id=material.id)
        for chunk in chunks:
            chunk.material_id = material.id
            await repo.add_chunk(chunk)
        # Already READY (set on construction) but persist status explicitly so
        # the caller sees a uniform transition.
        await repo.update(material)
        return material

    # ------------------------------------------------------------------ helpers

    async def _fetch_version(self, version_id: uuid.UUID) -> ArticleVersionORM:
        row = (
            await self._session.execute(
                select(ArticleVersionORM).where(ArticleVersionORM.id == version_id)
            )
        ).scalar_one_or_none()
        if row is None:
            raise NotFoundError(f"article version {version_id} not found")
        return row

    async def _fetch_version_body(self, version_id: uuid.UUID) -> str:
        rows = (
            await self._session.execute(
                select(ParagraphORM.content_md, ParagraphORM.ordinal)
                .where(ParagraphORM.article_version_id == version_id)
                .order_by(ParagraphORM.ordinal.asc())
            )
        ).all()
        return "\n\n".join(content for content, _ in rows if content)

    async def _resolve_name(
        self,
        repo: MaterialRepositoryImpl,
        base_name: str,
        directory_id: Optional[uuid.UUID],
        policy: ConflictPolicy,
    ) -> str:
        existing = await repo.find_by_name_in_directory(directory_id, base_name)
        if existing is None:
            return base_name
        if policy == "reject":
            raise ConflictError(
                "NAME_CONFLICT: material with the same name already exists",
                details={
                    "name": base_name,
                    "directory_id": str(directory_id) if directory_id else None,
                    "existing_material_id": str(existing.id),
                },
            )
        if policy == "replace":
            await repo.delete(existing.id)
            return base_name
        # policy == "rename" — find the next free suffix
        suffix = 2
        while True:
            candidate = f"{base_name} ({suffix})"
            if await repo.find_by_name_in_directory(directory_id, candidate) is None:
                return candidate
            suffix += 1