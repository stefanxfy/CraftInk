"""Writing style HTTP routes (US2 + 2026-07-29 reversal).

Endpoints (mounted under /v1 via router.py):
  GET    /styles                              list with keyword/sort
  POST   /styles                              create (also seeds initial MANUAL version)
  POST   /styles/extract                      extract a candidate via LLM
  GET    /styles/{style_id}                   detail (with current version snapshot)
  PATCH  /styles/{style_id}                   rename +/or append a new MANUAL version
  DELETE /styles/{style_id}                   refuses if any task references any version

  GET    /styles/{style_id}/versions          list (newest first)
  POST   /styles/{style_id}/versions          create a new version (optionally set current)
  PATCH  /styles/{style_id}/versions/{vid}/current   switch preferred version
  DELETE /styles/{style_id}/versions/{vid}    guarded delete (5 layers)

  POST   /styles/{style_id}/optimize          AI-optimize — pure LLM call, no persist

Routes stay thin: HTTP → command/query DTO → application layer. Domain
errors propagate to the DomainErrorHandler registered in main.py.
"""
from __future__ import annotations

import uuid
from typing import Annotated, Optional

from fastapi import APIRouter, Depends, Query, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.adapters.http.dto.styles import (
    CreateStyleBody,
    CreateVersionBody,
    ExtractStyleBody,
    ExtractStyleResponseDto,
    ExtractStyleResponseEnvelopeDto,
    OptimizeStyleBody,
    OptimizeStyleResponseDto,
    OptimizeStyleResponseEnvelopeDto,
    SetCurrentVersionResponseDto,
    StyleDetailDto,
    StyleDetailResponseDto,
    StyleListResponseDto,
    StyleVersionDetailResponseDto,
    StyleVersionListResponseDto,
    UpdateStyleBody,
    WritingStyleDto,
    WritingStyleVersionDto,
)
from app.adapters.persistence.knowledge_repository import MaterialRepositoryImpl
from app.adapters.persistence.llm_repository import LlmProviderRepositoryImpl
from app.adapters.persistence.style_repository import StyleRepositoryImpl
from app.adapters.llm.factory import LlmProviderFactory
from app.application.commands.extract_style import (
    ExtractStyleCommand,
    ExtractStyleHandler,
)
from app.application.commands.optimize_style import (
    OptimizeStyleCommand,
    OptimizeStyleHandler,
)
from app.application.commands.style_crud import (
    CreateStyleCommand,
    CreateStyleHandler,
    DeleteStyleCommand,
    DeleteStyleHandler,
    UpdateStyleCommand,
    UpdateStyleHandler,
)
from app.application.commands.style_versions import (
    CreateVersionCommand,
    CreateVersionHandler,
    DeleteVersionCommand,
    DeleteVersionHandler,
    ListVersionsHandler,
    ListVersionsQuery,
    SetCurrentVersionCommand,
    SetCurrentVersionHandler,
)
from app.application.queries.style_queries import (
    GetStyleDetailHandler,
    GetStyleDetailQuery,
    ListStylesHandler,
    ListStylesQuery,
)
from app.domain.shared.errors import NotFoundError, ValidationError
from app.domain.style.style import StyleVersion, WritingStyle
from app.infrastructure.db.session import get_session


router = APIRouter()


# =====================================================================
# DTO helpers
# =====================================================================


def _style_dto(style: WritingStyle) -> WritingStyleDto:
    """List-shape DTO: group metadata only, no version hydration.

    Per-row version hydration would be N+1 against the database; the
    list view on the frontend shows name + count + updated_at. The
    detail endpoint + the ``/versions`` endpoint cover the rest.
    """
    return WritingStyleDto(
        id=style.id,
        name=style.name,
        owner_id=style.owner_id,
        current_version_id=style.current_version_id,
        created_at=style.created_at,
        updated_at=style.updated_at,
    )


def _version_dto(version: StyleVersion) -> WritingStyleVersionDto:
    return WritingStyleVersionDto(
        id=version.id,
        writing_style_id=version.writing_style_id,
        description=version.description,
        source=version.source,  # type: ignore[arg-type] — Literal accepts the str
        version_label=version.version_label,
        created_at=version.created_at,
        created_by=version.created_by,
    )


async def _hydrate_detail(
    repo: StyleRepositoryImpl, style: WritingStyle
) -> StyleDetailDto:
    """Build the rich detail DTO: group row + current version snapshot.

    Two SELECTs (group + current version) when the style has a current
    pointer; one SELECT when it doesn't (None propagates). The route
    hydrates this on every detail/create/update response so the frontend
    can render the full state in one round-trip (per the AskUserQuestion
    decision that locked the rich-snapshot contract).
    """
    current = None
    if style.current_version_id is not None:
        current = await repo.get_current_version(style.id)
    return StyleDetailDto(
        id=style.id,
        name=style.name,
        owner_id=style.owner_id,
        current_version_id=style.current_version_id,
        created_at=style.created_at,
        updated_at=style.updated_at,
        current_version=_version_dto(current) if current is not None else None,
    )


def _repo(session: AsyncSession) -> StyleRepositoryImpl:
    return StyleRepositoryImpl(session)


# =====================================================================
# Group CRUD
# =====================================================================


@router.get("", response_model=StyleListResponseDto)
async def list_styles(
    session: Annotated[AsyncSession, Depends(get_session)],
    keyword: Optional[str] = Query(default=None, max_length=120),
    owner_id: Optional[uuid.UUID] = Query(default=None),
    sort_by: str = Query(default="updated_at", pattern="^(updated_at|created_at|name)$"),
    order: str = Query(default="desc", pattern="^(asc|desc)$"),
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
):
    """List styles. Returns group rows only (no per-row version JOIN)."""
    repo = _repo(session)
    handler = ListStylesHandler(repo)
    items, total = await handler.handle(
        ListStylesQuery(
            keyword=keyword,
            owner_id=owner_id,
            sort_by=sort_by,
            order=order,
            limit=limit,
            offset=offset,
        )
    )
    return StyleListResponseDto(
        data=[_style_dto(s) for s in items],
        meta={"total": total, "limit": limit, "offset": offset},
    )


@router.post("", status_code=status.HTTP_201_CREATED, response_model=StyleDetailResponseDto)
async def create_style(
    body: CreateStyleBody,
    session: Annotated[AsyncSession, Depends(get_session)],
):
    repo = _repo(session)
    handler = CreateStyleHandler(repo)
    style = await handler.handle(
        CreateStyleCommand(
            name=body.name,
            description=body.description,
            version_label=body.version_label,
            owner_id=body.owner_id,
        )
    )
    detail = await _hydrate_detail(repo, style)
    return StyleDetailResponseDto(data=detail)


@router.get("/{style_id}", response_model=StyleDetailResponseDto)
async def get_style(
    style_id: uuid.UUID,
    session: Annotated[AsyncSession, Depends(get_session)],
):
    repo = _repo(session)
    handler = GetStyleDetailHandler(repo)
    style = await handler.handle(GetStyleDetailQuery(style_id=style_id))
    detail = await _hydrate_detail(repo, style)
    return StyleDetailResponseDto(data=detail)


@router.patch("/{style_id}", response_model=StyleDetailResponseDto)
async def update_style(
    style_id: uuid.UUID,
    body: UpdateStyleBody,
    session: Annotated[AsyncSession, Depends(get_session)],
):
    repo = _repo(session)
    handler = UpdateStyleHandler(repo)
    style, _new_version = await handler.handle(
        UpdateStyleCommand(
            style_id=style_id,
            name=body.name,
            description=body.description,
            version_label=body.version_label,
            set_as_current=body.set_as_current,
        )
    )
    detail = await _hydrate_detail(repo, style)
    return StyleDetailResponseDto(data=detail)


@router.delete("/{style_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_style(
    style_id: uuid.UUID,
    session: Annotated[AsyncSession, Depends(get_session)],
):
    handler = DeleteStyleHandler(_repo(session))
    await handler.handle(DeleteStyleCommand(style_id=style_id))
    return None


# =====================================================================
# Version CRUD (4 routes per plan)
# =====================================================================


@router.get(
    "/{style_id}/versions",
    response_model=StyleVersionListResponseDto,
)
async def list_versions(
    style_id: uuid.UUID,
    session: Annotated[AsyncSession, Depends(get_session)],
    limit: int = Query(default=100, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
):
    """List versions for a style, newest first.

    The 404 is intentional when the style is missing — without it the
    frontend cannot distinguish "style has zero versions" (legitimate
    but transient — should not persist after migration 0014) from
    "style id is wrong". An empty list with 200 would mask both.
    """
    repo = _repo(session)
    handler = ListVersionsHandler(repo)
    rows, _total = await handler.handle(
        ListVersionsQuery(style_id=style_id, limit=limit, offset=offset)
    )
    return StyleVersionListResponseDto(data=[_version_dto(v) for v in rows])


@router.post(
    "/{style_id}/versions",
    status_code=status.HTTP_201_CREATED,
    response_model=StyleVersionDetailResponseDto,
)
async def create_version(
    style_id: uuid.UUID,
    body: CreateVersionBody,
    session: Annotated[AsyncSession, Depends(get_session)],
):
    """Create a new version row.

    Used by the AI-optimize flow after the user confirms the previewed
    description, and by direct POSTs from the version-list UI. ``source``
    distinguishes the route's intent: ``MANUAL`` for human-authored
    patches, ``AI`` for confirmed optimize-output, ``EXTRACTED`` for the
    extract-from-materials flow.
    """
    repo = _repo(session)
    handler = CreateVersionHandler(repo)
    version = await handler.handle(
        CreateVersionCommand(
            style_id=style_id,
            description=body.description,
            source=body.source,
            version_label=body.version_label,
            set_as_current=body.set_as_current,
        )
    )
    return StyleVersionDetailResponseDto(data=_version_dto(version))


@router.patch(
    "/{style_id}/versions/{version_id}/current",
    response_model=SetCurrentVersionResponseDto,
)
async def set_current_version(
    style_id: uuid.UUID,
    version_id: uuid.UUID,
    session: Annotated[AsyncSession, Depends(get_session)],
):
    """Switch the style's current pointer to ``version_id``.

    Refuses (404) when ``version_id`` doesn't belong to ``style_id``;
    refuses (409) on a race with a concurrent change. See
    ``SetCurrentVersionHandler`` for the full failure-mode table.
    """
    repo = _repo(session)
    handler = SetCurrentVersionHandler(repo)
    await handler.handle(
        SetCurrentVersionCommand(style_id=style_id, version_id=version_id)
    )
    return SetCurrentVersionResponseDto(data={"ok": True})


@router.delete(
    "/{style_id}/versions/{version_id}",
    status_code=status.HTTP_204_NO_CONTENT,
)
async def delete_version(
    style_id: uuid.UUID,
    version_id: uuid.UUID,
    session: Annotated[AsyncSession, Depends(get_session)],
):
    """Delete a version. Five-layer guard fires friendly 404 / 409 messages."""
    handler = DeleteVersionHandler(_repo(session))
    await handler.handle(DeleteVersionCommand(style_id=style_id, version_id=version_id))
    return None


# =====================================================================
# AI Optimize (Step 10 — pure LLM, no persist)
# =====================================================================


@router.post(
    "/{style_id}/optimize",
    response_model=OptimizeStyleResponseEnvelopeDto,
)
async def optimize_style(
    style_id: uuid.UUID,
    body: OptimizeStyleBody,
    session: Annotated[AsyncSession, Depends(get_session)],
):
    """Run an AI optimize on the style's current description.

    Pure computation — does NOT persist a new version. The caller (UI)
    previews the returned ``suggested_description`` then confirms via
    ``POST /v1/styles/{style_id}/versions`` with
    ``{description, source: 'AI', set_as_current: <checked>}``. This
    two-step flow matches ``extract_style`` so we never accidentally
    create a throwaway version when the user cancels the preview.
    """
    # Confirm the style exists before invoking the LLM; surface 404
    # early so the user doesn't pay token costs for a typo.
    repo = _repo(session)
    style = await repo.get_style(style_id)
    if style is None:
        raise NotFoundError(
            f"style {style_id} not found",
            details={"style_id": str(style_id)},
        )
    current = await repo.get_current_version(style_id)
    if current is None:
        raise ValidationError(
            f"style {style_id} has no current version; nothing to optimize",
            details={"style_id": str(style_id)},
        )

    # Provider resolution mirrors /extract.
    factory = LlmProviderFactory()
    if body.provider_id is not None:
        config = await LlmProviderRepositoryImpl(session).get(body.provider_id)
        if config is None:
            raise NotFoundError(
                "llm provider not found",
                details={"provider_id": str(body.provider_id)},
            )
        if not config.is_active:
            raise ValidationError(
                "llm provider is inactive; cannot optimize style",
                details={"provider_id": str(body.provider_id)},
            )
        chat_model = factory.build_chat_model(config)
    else:
        try:
            config = await factory.get_default_config(session)
            chat_model = factory.build_chat_model(config)
        except NotFoundError:
            raise

    handler = OptimizeStyleHandler(chat_model)
    description = await handler.handle(
        OptimizeStyleCommand(
            style_name=style.name,
            current_description=current.description,
            user_input_text=body.user_input_text,
            max_tokens=body.max_tokens,
            enable_thinking=body.enable_thinking,
            preset_key=config.preset_key,
        )
    )
    return OptimizeStyleResponseEnvelopeDto(
        data=OptimizeStyleResponseDto(suggested_description=description.as_prompt())
    )


# =====================================================================
# Extract (kept for now — 2026-07 contract path)
# =====================================================================


@router.post("/extract", response_model=ExtractStyleResponseEnvelopeDto)
async def extract_style(
    body: ExtractStyleBody,
    session: Annotated[AsyncSession, Depends(get_session)],
):
    """Use an LLM to derive a candidate StyleDescription from the provided
    knowledge-base materials. The caller passes ``material_ids``; this route
    resolves each id to its chunks (concatenated by ``ordinal``) and feeds the
    resulting texts to the LLM.

    Response shape (per `contracts/openapi.md`):
        {"data": {"suggested_name", "description", "features"}}

    No persistence happens here — the candidate is returned to the caller,
    who persists it via `POST /v1/styles`. The MVP UI uses the response
    directly.
    """
    reference_texts, titles = await _resolve_material_references(
        MaterialRepositoryImpl(session), body.material_ids
    )

    factory = LlmProviderFactory()
    if body.provider_id is not None:
        config = await LlmProviderRepositoryImpl(session).get(body.provider_id)
        if config is None:
            raise NotFoundError(
                "llm provider not found",
                details={"provider_id": str(body.provider_id)},
            )
        if not config.is_active:
            raise ValidationError(
                "llm provider is inactive; cannot extract style",
                details={"provider_id": str(body.provider_id)},
            )
        chat_model = factory.build_chat_model(config)
    else:
        try:
            config = await factory.get_default_config(session)
            chat_model = factory.build_chat_model(config)
        except NotFoundError:
            raise

    handler = ExtractStyleHandler(chat_model)
    description = await handler.handle(
        ExtractStyleCommand(
            name=body.name or "未命名文风",
            reference_texts=reference_texts,
            user_hint=body.user_hint,
            owner_id=body.owner_id,
            max_tokens=config.max_tokens,
            enable_thinking=body.enable_thinking,
            preset_key=config.preset_key,
        )
    )
    return ExtractStyleResponseEnvelopeDto(
        data=ExtractStyleResponseDto(
            suggested_name=body.name or "未命名文风",
            description=description.as_prompt(),
        )
    )


# `titles` is reserved for future use (e.g. injecting per-article labels
# into the LLM prompt); the current handler doesn't need it but we return
# the list so callers can extend without re-issuing repository queries.
async def _resolve_material_references(
    repo,
    material_ids: list[uuid.UUID],
) -> tuple[list[str], list[str]]:
    """Fetch each material's chunks and concatenate them into a reference
    text. Resolution rules (see task §SC-002):

      * Missing material   → 404 NotFoundError
      * Non-READY status   → 422 ValidationError with the offending ids listed
      * Empty chunks (e.g. zero-content or IMPORTING race) → 422 ValidationError
      * Multi-page chunk fetch → loop ``get_chunks(limit=500)`` until drained

    Order of ``reference_texts`` matches the order of ``material_ids``
    so the LLM sees the user's pick order. Chunks within a material are
    concatenated in ``ordinal`` order, separated by a blank line.

    The ``repo`` argument is the Material repository; production passes
    ``MaterialRepositoryImpl(session)`` and tests pass an in-memory double.
    """
    if not material_ids:
        raise ValidationError(
            "at least one material id is required",
            details={"received": 0},
        )

    reference_texts: list[str] = []
    titles: list[str] = []
    not_ready: list[dict] = []
    not_found: list[str] = []

    for material_id in material_ids:
        material = await repo.get(material_id)
        if material is None:
            not_found.append(str(material_id))
            continue
        if material.status != "READY":
            not_ready.append({"id": str(material.id), "status": material.status})
            continue

        chunks: list = []
        page_size = 500
        offset = 0
        while True:
            page = await repo.get_chunks(material_id, limit=page_size, offset=offset)
            if not page:
                break
            chunks.extend(page)
            if len(page) < page_size:
                break
            offset += page_size

        if not chunks:
            raise ValidationError(
                "material has no chunks; cannot extract",
                details={"material_id": str(material_id)},
            )

        ordered = sorted(chunks, key=lambda c: c.ordinal)
        joined = "\n\n".join(c.content_md for c in ordered).strip()
        if not joined:
            raise ValidationError(
                "material has empty chunks; cannot extract",
                details={"material_id": str(material_id)},
            )

        reference_texts.append(joined)
        titles.append(material.name)

    if not_found:
        raise NotFoundError(
            "one or more materials were not found",
            details={"missing_material_ids": not_found},
        )
    if not_ready:
        raise ValidationError(
            "all materials must be in READY status before extraction",
            details={"not_ready": not_ready},
        )
    if not reference_texts:
        raise ValidationError(
            "no reference texts resolved",
            details={"received_material_ids": [str(m) for m in material_ids]},
        )

    return reference_texts, titles