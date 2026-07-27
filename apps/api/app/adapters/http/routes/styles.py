"""Writing style HTTP routes (US2).

Endpoints (mounted under /v1 via router.py):
  GET    /styles                          list with keyword/sort
  POST   /styles                          create
  POST   /styles/extract                  extract a candidate style via LLM
  GET    /styles/{style_id}               detail
  PATCH  /styles/{style_id}               update name/description (immediate effect)
  DELETE /styles/{style_id}               delete (refuses if referenced by a task)

Revised 2026-07: the version chain (`/versions`, `/lock-version`) and the
optimization-proposal endpoints were removed — a style is a single mutable
row, and editing its description takes effect for every referencing task
immediately. Routes stay thin: HTTP → command/query DTO → application layer.
Domain errors propagate to the DomainErrorHandler registered in main.py.
"""
from __future__ import annotations

import uuid
from typing import Annotated, Optional

from fastapi import APIRouter, Depends, Query, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.adapters.http.dto.styles import (
    CreateStyleBody,
    ExtractStyleBody,
    ExtractStyleResponseDto,
    ExtractStyleResponseEnvelopeDto,
    StyleDetailDto,
    StyleDetailResponseDto,
    StyleListResponseDto,
    UpdateStyleBody,
    WritingStyleDto,
)
from app.adapters.persistence.knowledge_repository import MaterialRepositoryImpl
from app.adapters.persistence.llm_repository import LlmProviderRepositoryImpl
from app.adapters.persistence.style_repository import StyleRepositoryImpl
from app.application.commands.extract_style import (
    ExtractStyleCommand,
    ExtractStyleHandler,
)
from app.application.commands.style_crud import (
    CreateStyleCommand,
    CreateStyleHandler,
    DeleteStyleCommand,
    DeleteStyleHandler,
    UpdateStyleCommand,
    UpdateStyleHandler,
)
from app.application.queries.style_queries import (
    GetStyleDetailHandler,
    GetStyleDetailQuery,
    ListStylesHandler,
    ListStylesQuery,
)
from app.domain.shared.errors import NotFoundError, ValidationError
from app.domain.style.style import WritingStyle
from app.infrastructure.db.session import get_session


router = APIRouter()


# =====================================================================
# DTO helpers
# =====================================================================


def _style_dto(style: WritingStyle) -> WritingStyleDto:
    return WritingStyleDto(
        id=style.id,
        name=style.name,
        description=style.description,
        owner_id=style.owner_id,
        created_at=style.created_at,
        updated_at=style.updated_at,
    )


def _style_detail(style: WritingStyle) -> StyleDetailDto:
    return StyleDetailDto(
        id=style.id,
        name=style.name,
        description=style.description,
        owner_id=style.owner_id,
        created_at=style.created_at,
        updated_at=style.updated_at,
    )


def _repo(session: AsyncSession) -> StyleRepositoryImpl:
    return StyleRepositoryImpl(session)


# =====================================================================
# CRUD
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
    """List styles."""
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
    handler = CreateStyleHandler(_repo(session))
    style = await handler.handle(
        CreateStyleCommand(
            name=body.name,
            description=body.description,
            owner_id=body.owner_id,
        )
    )
    return StyleDetailResponseDto(data=_style_detail(style))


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
    from app.adapters.llm.factory import LlmProviderFactory

    reference_texts, titles = await _resolve_material_references(
        MaterialRepositoryImpl(session), body.material_ids
    )

    # Resolve LLM provider — explicit `provider_id` overrides default selection.
    # We hold onto the config (not just the built provider) so we can feed its
    # max_tokens to the command: reasoning models spend the budget on
    # reasoning_content before content, so the caller's configured ceiling
    # (8..32768) is the right value, not a hard-coded guess.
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
        # `build_chat_model` raises SecurityError on bad ciphertext; that
        # bubbles up as 400 from the global DomainErrorHandler — surfacing it
        # is the right behavior so the user knows which provider key is
        # corrupt.
        chat_model = factory.build_chat_model(config)
    else:
        try:
            # get_default_config gives us the config (for max_tokens) AND
            # surfaces the same NotFoundError the old create_default did.
            config = await factory.get_default_config(session)
            chat_model = factory.build_chat_model(config)
        except NotFoundError:
            raise  # surface 404 from the global DomainErrorHandler

    # ExtractStyleHandler is pure computation — it does NOT persist. The
    # returned StyleDescription is handed back to the caller; the caller
    # persists via POST /v1/styles.
    handler = ExtractStyleHandler(chat_model)
    description = await handler.handle(
        ExtractStyleCommand(
            name=body.name or "未命名文风",
            reference_texts=reference_texts,
            user_hint=body.user_hint,
            owner_id=body.owner_id,
            max_tokens=config.max_tokens,
            enable_thinking=body.enable_thinking,
            # preset_key drives per-vendor thinking payload mapping (GLM →
            # ``"enabled"``, MiniMax → ``"adaptive"``/``"disabled"``). Passed
            # here so a per-call ``enable_thinking=True`` override lands as
            # the right ``thinking.type`` value the vendor accepts; without
            # it, MiniMax would HTTP-400.
            preset_key=config.preset_key,
        )
    )
    return ExtractStyleResponseEnvelopeDto(
        data=ExtractStyleResponseDto(
            suggested_name=body.name or "未命名文风",
            description=description.as_prompt(),
        )
    )


# `titles` is reserved for future use (e.g. injecting per-article labels into
# the LLM prompt); the current handler doesn't need it but we return the list
# so callers can extend without re-issuing repository queries.
async def _resolve_material_references(
    repo,
    material_ids: list[uuid.UUID],
) -> tuple[list[str], list[str]]:
    """Fetch each material's chunks and concatenate them into a reference text.

    Resolution rules (see task §SC-002):
      * Missing material   → 404 NotFoundError
      * Non-READY status   → 422 ValidationError with the offending ids listed
      * Empty chunks (e.g. zero-content or IMPORTING race) → 422 ValidationError
      * Multi-page chunk fetch → loop ``get_chunks(limit=500)`` until drained

    Order of ``reference_texts`` matches the order of ``material_ids`` so the
    LLM sees the user's pick order. Chunks within a material are concatenated
    in ``ordinal`` order, separated by a blank line.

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

        # Auto-paginate chunks until exhausted. limit=500 matches the
        # `/materials/{id}/chunks` endpoint upper bound; the loop terminates
        # when a page comes back smaller than the page size.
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
        # Defensive: shouldn't be reachable given the per-id raises above.
        raise ValidationError(
            "no reference texts resolved",
            details={"received_material_ids": [str(m) for m in material_ids]},
        )

    return reference_texts, titles


@router.get("/{style_id}", response_model=StyleDetailResponseDto)
async def get_style(
    style_id: uuid.UUID,
    session: Annotated[AsyncSession, Depends(get_session)],
):
    repo = _repo(session)
    handler = GetStyleDetailHandler(repo)
    style = await handler.handle(GetStyleDetailQuery(style_id=style_id))
    return StyleDetailResponseDto(data=_style_detail(style))


@router.patch("/{style_id}", response_model=StyleDetailResponseDto)
async def update_style(
    style_id: uuid.UUID,
    body: UpdateStyleBody,
    session: Annotated[AsyncSession, Depends(get_session)],
):
    repo = _repo(session)
    handler = UpdateStyleHandler(repo)
    style = await handler.handle(
        UpdateStyleCommand(
            style_id=style_id,
            name=body.name,
            description=body.description,
        )
    )
    return StyleDetailResponseDto(data=_style_detail(style))


@router.delete("/{style_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_style(
    style_id: uuid.UUID,
    session: Annotated[AsyncSession, Depends(get_session)],
):
    handler = DeleteStyleHandler(_repo(session))
    await handler.handle(DeleteStyleCommand(style_id=style_id))
    return None
