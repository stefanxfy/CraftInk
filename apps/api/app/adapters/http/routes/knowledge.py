"""Knowledge base HTTP routes (US3).

All endpoints under `/v1`:

  Directories:
    GET    /directories/tree           List directory tree.
    POST   /directories/tree           Create directory.

  Materials list / search:
    GET    /materials                  List by directory/status (legacy; use /search).
    GET    /materials/search           Hybrid search (keyword + tag + directory + status).

  Materials detail:
    GET    /materials/{id}             Detail + chunk count.
    GET    /materials/{id}/chunks      Paginated chunk list (FR-009 / T085).

  Imports:
    POST   /materials/markdown         Body={name, markdown, directory_id?, tags?} → enqueue.
    POST   /materials/web              Body={name, source_url, allow_private_network?, ...} → enqueue.
    POST   /materials/project          multipart/form-data with .zip file (FR-005) → enqueue.

  Lifecycle:
    POST   /materials/{id}/retry       Retry a FAILED import (T089a).
    POST   /materials/{id}/archive     Archive.
    POST   /materials/{id}/move        Move into another directory.

  Article → knowledge transfer:
    POST   /articles/{version_id}/transfer-to-knowledge   (FR-007 / T083).
"""
from __future__ import annotations

import json
import os
import shutil
import tempfile
import uuid
from typing import Any, Optional

from fastapi import APIRouter, Depends, File, Form, HTTPException, Query, UploadFile, status
from pydantic import BaseModel, Field, HttpUrl, field_validator
from sqlalchemy.ext.asyncio import AsyncSession

from app.adapters.persistence.knowledge_repository import (
    DirectoryRepositoryImpl,
    MaterialRepositoryImpl,
)
from app.application.commands.import_material import ImportMaterialCommand, ImportMaterialHandler
from app.application.commands.retry_import import RetryImportCommand, RetryImportHandler
from app.application.commands.transfer_article import (
    TransferArticleToKnowledgeCommand,
    TransferArticleToKnowledgeHandler,
)
from app.application.queries.material_search import SearchMaterialQuery
from app.core.settings import get_settings
from app.domain.knowledge.material import Directory, Material, MaterialStatus
from app.domain.shared.errors import DomainError, IllegalStateTransition
from app.infrastructure.celery.app import celery_app
from app.infrastructure.db.session import get_session
from app.infrastructure.security.url_guard import UrlSafetyGuard
from app.infrastructure.security.zip_guard import ZipSafetyGuard


router = APIRouter()


# -------- pydantic models --------


class CreateDirectoryBody(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    parent_id: Optional[uuid.UUID] = None


class ImportMarkdownBody(BaseModel):
    name: str = Field(min_length=1, max_length=255)
    directory_id: Optional[uuid.UUID] = None
    tags: list[str] = Field(default_factory=list)
    markdown: str = Field(min_length=1, max_length=10_000_000)


class ImportWebBody(BaseModel):
    name: str = Field(min_length=1, max_length=255)
    directory_id: Optional[uuid.UUID] = None
    tags: list[str] = Field(default_factory=list)
    source_url: HttpUrl
    allow_private_network: bool = False

    @field_validator("source_url")
    @classmethod
    def _validate_url(cls, v: HttpUrl) -> HttpUrl:
        UrlSafetyGuard().validate(str(v), allow_private_network=False)
        return v


class MoveMaterialBody(BaseModel):
    directory_id: uuid.UUID


class TransferArticleBody(BaseModel):
    material_name: str = Field(min_length=1, max_length=255)
    directory_id: Optional[uuid.UUID] = None
    tags: list[str] = Field(default_factory=list)
    conflict_policy: str = Field(default="reject")

    @field_validator("conflict_policy")
    @classmethod
    def _validate_policy(cls, v: str) -> str:
        if v not in {"reject", "replace", "rename"}:
            raise ValueError("conflict_policy must be reject | replace | rename")
        return v


# -------- helpers --------


def _material_to_dict(m: Material, chunk_count: int = 0) -> dict[str, Any]:
    return {
        "id": str(m.id),
        "name": m.name,
        "material_type": m.material_type,
        "directory_id": str(m.directory_id) if m.directory_id else None,
        "status": m.status,
        "tags": m.tags,
        "retry_count": m.retry_count,
        "import_error": m.import_error,
        "source_task_id": str(m.source_task_id) if m.source_task_id else None,
        "chunk_count": chunk_count,
        "created_at": m.created_at.isoformat(),
        "updated_at": m.updated_at.isoformat(),
    }


async def _material_with_count(
    session: AsyncSession, material: Material
) -> dict[str, Any]:
    repo = MaterialRepositoryImpl(session)
    count = await repo.chunk_count(material.id)
    return _material_to_dict(material, chunk_count=count)


# -------- directories --------


@router.get("/tree")
async def list_directory_tree(session: AsyncSession = Depends(get_session)):
    repo = DirectoryRepositoryImpl(session)
    rows = await repo.list_tree()
    return {
        "data": [
            {"id": str(r.id), "name": r.name, "parent_id": str(r.parent_id) if r.parent_id else None, "path": r.path}
            for r in rows
        ]
    }


@router.post("/tree", status_code=status.HTTP_201_CREATED)
async def create_directory(body: CreateDirectoryBody, session: AsyncSession = Depends(get_session)):
    repo = DirectoryRepositoryImpl(session)
    path: str
    if body.parent_id is not None:
        parent = await repo.get(body.parent_id)
        if parent is None:
            raise HTTPException(status_code=404, detail="parent directory not found")
        path = f"{parent.path}/{body.name}"
    else:
        path = f"/{body.name}"
    directory = Directory(name=body.name, parent_id=body.parent_id, path=path)
    await repo.add(directory)
    return {
        "data": {
            "id": str(directory.id),
            "name": directory.name,
            "parent_id": str(directory.parent_id) if directory.parent_id else None,
            "path": directory.path,
        }
    }


# -------- materials list / search --------


@router.get("")
async def list_materials(
    directory_id: Optional[uuid.UUID] = None,
    status_filter: Optional[str] = Query(default=None, alias="status"),
    keyword: Optional[str] = None,
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    session: AsyncSession = Depends(get_session),
):
    repo = MaterialRepositoryImpl(session)
    if keyword:
        rows = await repo.search_by_keyword(keyword, limit=limit)
    elif directory_id is not None:
        rows = await repo.list_in_directory(directory_id)
        rows = rows[offset : offset + limit]
    else:
        rows = []
    if status_filter:
        rows = [m for m in rows if m.status == status_filter]
    payload = [await _material_with_count(session, m) for m in rows]
    return {"data": payload}


@router.get("/search")
async def search_materials(
    keyword: Optional[str] = None,
    tags: Optional[str] = Query(default=None, description="Comma-separated tag list"),
    directory_id: Optional[uuid.UUID] = None,
    status_filter: Optional[str] = Query(default=None, alias="status"),
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    session: AsyncSession = Depends(get_session),
):
    tag_list = [t.strip() for t in tags.split(",") if t.strip()] if tags else None
    query = SearchMaterialQuery(session)
    rows = await query.execute(
        directory_id=directory_id,
        status=status_filter,
        keyword=keyword,
        tags=tag_list,
        limit=limit,
        offset=offset,
    )
    payload = [await _material_with_count(session, m) for m in rows]
    return {"data": payload}


@router.get("/{material_id}")
async def get_material(material_id: uuid.UUID, session: AsyncSession = Depends(get_session)):
    repo = MaterialRepositoryImpl(session)
    material = await repo.get(material_id)
    if material is None:
        return {"data": None}
    return {"data": await _material_with_count(session, material)}


@router.get("/{material_id}/chunks")
async def get_material_chunks(
    material_id: uuid.UUID,
    limit: int = Query(default=200, ge=1, le=500),
    offset: int = Query(default=0, ge=0),
    session: AsyncSession = Depends(get_session),
):
    repo = MaterialRepositoryImpl(session)
    chunks = await repo.get_chunks(material_id, limit=limit, offset=offset)
    return {
        "data": [
            {
                "id": str(c.id),
                "material_id": str(c.material_id),
                "ordinal": c.ordinal,
                "content_md": c.content_md,
                "token_count": c.token_count,
            }
            for c in chunks
        ]
    }


# -------- imports --------


@router.post("/markdown", status_code=status.HTTP_201_CREATED)
async def import_markdown(body: ImportMarkdownBody, session: AsyncSession = Depends(get_session)):
    repo = MaterialRepositoryImpl(session)
    material = Material(
        name=body.name,
        material_type="MARKDOWN",
        directory_id=body.directory_id,
        status="IMPORTING",
        tags=body.tags,
        payload_cache={"kind": "markdown", "content": body.markdown},
    )
    await repo.add(material)
    celery_app.send_task(
        "app.worker.tasks.import_material.import_markdown_material",
        kwargs={
            "material_id": str(material.id),
            "markdown": body.markdown,
        },
    )
    return {"data": _material_to_dict(material)}


@router.post("/web", status_code=status.HTTP_201_CREATED)
async def import_web(body: ImportWebBody, session: AsyncSession = Depends(get_session)):
    repo = MaterialRepositoryImpl(session)
    material = Material(
        name=body.name,
        material_type="WEB",
        directory_id=body.directory_id,
        status="IMPORTING",
        tags=body.tags,
        payload_cache={
            "kind": "web",
            "url": str(body.source_url),
            "allow_private_network": body.allow_private_network,
        },
    )
    await repo.add(material)
    celery_app.send_task(
        "app.worker.tasks.import_material.import_web_material",
        kwargs={
            "material_id": str(material.id),
            "source_url": str(body.source_url),
            "allow_private_network": body.allow_private_network,
        },
    )
    return {"data": _material_to_dict(material)}


@router.post("/project", status_code=status.HTTP_201_CREATED)
async def import_project(
    name: str = Form(...),
    directory_id: Optional[str] = Form(default=None),
    tags: str = Form(default=""),
    file: UploadFile = File(...),
    session: AsyncSession = Depends(get_session),
):
    """Upload a project ZIP and enqueue a Celery import task.

    Validates the ZIP with `ZipSafetyGuard` *before* persisting the material
    so unsafe uploads never make it into the DB. The file is staged to a
    tmp path the worker can read; the worker is responsible for cleaning up.
    """
    settings = get_settings()
    if not file.filename or not file.filename.lower().endswith(".zip"):
        raise HTTPException(status_code=422, detail="file must be a .zip")

    settings_upload_tmp = settings.upload_tmp
    settings_upload_tmp.mkdir(parents=True, exist_ok=True)
    tmp_path = settings_upload_tmp / f"project_{uuid.uuid4().hex}.zip"

    try:
        with tmp_path.open("wb") as fh:
            shutil.copyfileobj(file.file, fh)
        # Validate before persisting.
        ZipSafetyGuard().scan(str(tmp_path))
    except Exception as exc:  # noqa: BLE001 — DomainError raised by ZipSafetyGuard bubbles here
        tmp_path.unlink(missing_ok=True)
        if isinstance(exc, DomainError):
            raise HTTPException(status_code=exc.http_status, detail=exc.as_dict())
        raise HTTPException(status_code=400, detail=str(exc))

    repo = MaterialRepositoryImpl(session)
    tag_list = [t.strip() for t in tags.split(",") if t.strip()] if tags else []
    directory_uuid = uuid.UUID(directory_id) if directory_id else None
    material = Material(
        name=name,
        material_type="PROJECT",
        directory_id=directory_uuid,
        status="IMPORTING",
        tags=tag_list,
        payload_cache={"kind": "project", "zip_path": str(tmp_path)},
    )
    await repo.add(material)
    celery_app.send_task(
        "app.worker.tasks.import_material.import_project_material",
        kwargs={
            "material_id": str(material.id),
            "zip_path": str(tmp_path),
        },
    )
    return {"data": _material_to_dict(material)}


# -------- lifecycle --------


@router.post("/{material_id}/retry")
async def retry_material(material_id: uuid.UUID, session: AsyncSession = Depends(get_session)):
    handler = RetryImportHandler(session)
    material = await handler.handle(RetryImportCommand(material_id=material_id))
    return {"data": await _material_with_count(session, material)}


@router.post("/{material_id}/archive")
async def archive_material(material_id: uuid.UUID, session: AsyncSession = Depends(get_session)):
    repo = MaterialRepositoryImpl(session)
    material = await repo.get(material_id)
    if material is None:
        return {"data": None}
    try:
        material.archive()
    except IllegalStateTransition as exc:
        # Bug fix (2026-08-04): archive() previously raised uncaught → 500.
        # Map to 409 with the state-machine detail so callers can retry.
        raise HTTPException(status_code=409, detail=str(exc))
    await repo.update(material)
    return {"data": await _material_with_count(session, material)}


@router.post("/{material_id}/restore")
async def restore_material(material_id: uuid.UUID, session: AsyncSession = Depends(get_session)):
    """ARCHIVED → READY (2026-08-04).

    Reverses archive(). Chunks/embeddings/bm25_terms are preserved on disk,
    so the next retrieval will surface this material again automatically.
    No reimport; no retry_count bump.
    """
    repo = MaterialRepositoryImpl(session)
    material = await repo.get(material_id)
    if material is None:
        return {"data": None}
    try:
        material.restore()
    except IllegalStateTransition as exc:
        raise HTTPException(status_code=409, detail=str(exc))
    await repo.update(material)
    return {"data": await _material_with_count(session, material)}


@router.delete("/{material_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_material(material_id: uuid.UUID, session: AsyncSession = Depends(get_session)):
    """物理删除一个素材(2026-08-04)。

    仅允许 ARCHIVED 状态,其他状态 → 409。FK CASCADE 顺序保证:
    chunks → embeddings + bm25_terms(同事务),然后 material ORM 行。
    """
    repo = MaterialRepositoryImpl(session)
    try:
        deleted = await repo.delete(material_id, require_status=MaterialStatus.ARCHIVED)
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc))
    if not deleted:
        raise HTTPException(status_code=404, detail="material not found")
    return None


@router.post("/{material_id}/move", status_code=status.HTTP_202_ACCEPTED)
async def move_material(
    material_id: uuid.UUID,
    body: MoveMaterialBody,
    session: AsyncSession = Depends(get_session),
):
    repo = MaterialRepositoryImpl(session)
    dir_repo = DirectoryRepositoryImpl(session)
    material = await repo.get(material_id)
    directory = await dir_repo.get(body.directory_id)
    if material is None or directory is None:
        raise HTTPException(status_code=404, detail="material or directory not found")
    material.directory_id = directory.id
    await repo.update(material)
    return {"data": await _material_with_count(session, material)}


# -------- article → knowledge transfer --------


@router.post("/articles/{version_id}/transfer-to-knowledge", status_code=status.HTTP_201_CREATED)
async def transfer_article(
    version_id: uuid.UUID,
    body: TransferArticleBody,
    session: AsyncSession = Depends(get_session),
):
    handler = TransferArticleToKnowledgeHandler(session)
    material = await handler.handle(
        TransferArticleToKnowledgeCommand(
            article_version_id=version_id,
            material_name=body.material_name,
            directory_id=body.directory_id,
            tags=body.tags,
            conflict_policy=body.conflict_policy,
        )
    )
    return {"data": await _material_with_count(session, material)}