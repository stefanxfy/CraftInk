"""Style evolution proposal HTTP routes (self-evolving style, P4).

Mounted under ``/v1/styles`` (same prefix as ``styles_router``). Endpoints:

  GET    /{style_id}/evolution/proposals                    list (PENDING-first, paginated)
  GET    /{style_id}/evolution/proposals/{proposal_id}      detail
  POST   /{style_id}/evolution/proposals/{proposal_id}/accept         flip candidate→current + ACCEPTED
  POST   /{style_id}/evolution/proposals/{proposal_id}/accept-edited  build edited version→current + ACCEPTED_EDITED
  POST   /{style_id}/evolution/proposals/{proposal_id}/reject         delete candidate + REJECTED (+reason→memory)

**Human gate**: the diagnosis task (P3) NEVER flips ``current_version``; only
the ``accept`` endpoints here do. ``reject`` deletes the dormant candidate
(user decision) but keeps the proposal row + reason as evolution memory, so
future diagnoses won't re-suggest the rejected direction.
"""
from __future__ import annotations

import uuid
from typing import Annotated, Optional

from fastapi import APIRouter, Depends, Query
from sqlalchemy.ext.asyncio import AsyncSession

from app.adapters.http.dto.styles import (
    AcceptEditedProposalBody,
    EvolutionProposalDto,
    EvolutionProposalListResponseDto,
    EvolutionProposalResponseDto,
    RejectProposalBody,
)
from app.adapters.persistence.style_repository import (
    StyleEvolutionProposalRepositoryImpl,
    StyleRepositoryImpl,
)
from app.application.commands.style_versions import (
    CreateVersionCommand,
    CreateVersionHandler,
    DeleteVersionCommand,
    DeleteVersionHandler,
    SetCurrentVersionCommand,
    SetCurrentVersionHandler,
)
from app.domain.shared.errors import NotFoundError
from app.domain.style.evolution import StyleEvolutionProposal
from app.infrastructure.db.session import get_session


router = APIRouter()


def _proposal_dto(p: StyleEvolutionProposal) -> EvolutionProposalDto:
    return EvolutionProposalDto(
        id=p.id,
        style_id=p.style_id,
        triggered_by_task_id=p.triggered_by_task_id,
        triggered_by_review_id=p.triggered_by_review_id,
        triggered_by_version_id=p.triggered_by_version_id,
        triggered_paragraph_ids=list(p.triggered_paragraph_ids),
        root_cause=p.root_cause,
        diagnosis_report=p.diagnosis_report,
        proposed_version_id=p.proposed_version_id,
        status=p.status,
        decision_note=p.decision_note,
        decided_by=p.decided_by,
        decided_at=p.decided_at,
        created_at=p.created_at,
    )


async def _load(
    style_id: uuid.UUID,
    proposal_id: uuid.UUID,
    prop_repo: StyleEvolutionProposalRepositoryImpl,
) -> StyleEvolutionProposal:
    """Fetch + ownership-check; 404 when missing or foreign to this style."""
    proposal = await prop_repo.get(proposal_id)
    if proposal is None or proposal.style_id != style_id:
        raise NotFoundError(
            f"evolution proposal {proposal_id} not found for style {style_id}",
            details={"style_id": str(style_id), "proposal_id": str(proposal_id)},
        )
    return proposal


@router.get(
    "/{style_id}/evolution/proposals",
    response_model=EvolutionProposalListResponseDto,
)
async def list_proposals(
    style_id: uuid.UUID,
    session: Annotated[AsyncSession, Depends(get_session)],
    proposal_status: Optional[str] = Query(default=None, alias="status"),
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
):
    """List a style's evolution proposals — PENDING first (actionable), then
    newest. ``status`` filters (e.g. ``PENDING`` for the review queue)."""
    prop_repo = StyleEvolutionProposalRepositoryImpl(session)
    rows, total = await prop_repo.list_for_style(
        style_id, status=proposal_status, limit=limit, offset=offset
    )
    return EvolutionProposalListResponseDto(
        data=[_proposal_dto(p) for p in rows], meta={"total": total}
    )


@router.get(
    "/{style_id}/evolution/proposals/{proposal_id}",
    response_model=EvolutionProposalResponseDto,
)
async def get_proposal(
    style_id: uuid.UUID,
    proposal_id: uuid.UUID,
    session: Annotated[AsyncSession, Depends(get_session)],
):
    prop_repo = StyleEvolutionProposalRepositoryImpl(session)
    proposal = await _load(style_id, proposal_id, prop_repo)
    return EvolutionProposalResponseDto(data=_proposal_dto(proposal))


@router.post(
    "/{style_id}/evolution/proposals/{proposal_id}/accept",
    response_model=EvolutionProposalResponseDto,
)
async def accept_proposal(
    style_id: uuid.UUID,
    proposal_id: uuid.UUID,
    session: Annotated[AsyncSession, Depends(get_session)],
):
    """Recognise the diagnosis + candidate; flip the dormant candidate to
    current. ``entity.accept`` guards root_cause=STYLE + has candidate."""
    style_repo = StyleRepositoryImpl(session)
    prop_repo = StyleEvolutionProposalRepositoryImpl(session)
    proposal = await _load(style_id, proposal_id, prop_repo)
    proposal.accept(decided_by=uuid.uuid4())
    await SetCurrentVersionHandler(style_repo).handle(
        SetCurrentVersionCommand(
            style_id=style_id, version_id=proposal.proposed_version_id
        )
    )
    await prop_repo.update(proposal)
    return EvolutionProposalResponseDto(data=_proposal_dto(proposal))


@router.post(
    "/{style_id}/evolution/proposals/{proposal_id}/accept-edited",
    response_model=EvolutionProposalResponseDto,
)
async def accept_edited_proposal(
    style_id: uuid.UUID,
    proposal_id: uuid.UUID,
    body: AcceptEditedProposalBody,
    session: Annotated[AsyncSession, Depends(get_session)],
):
    """Diagnosis OK but the description was edited: build a fresh version from
    the edited text and set it current. The original dormant candidate stays
    in version history (the proposal row still references it as the diagnosis
    output)."""
    style_repo = StyleRepositoryImpl(session)
    prop_repo = StyleEvolutionProposalRepositoryImpl(session)
    proposal = await _load(style_id, proposal_id, prop_repo)
    proposal.accept_edited(decided_by=uuid.uuid4(), decision_note=body.decision_note)
    await CreateVersionHandler(style_repo).handle(
        CreateVersionCommand(
            style_id=style_id,
            description=body.description,
            source="AI",
            set_as_current=True,
        )
    )
    await prop_repo.update(proposal)
    return EvolutionProposalResponseDto(data=_proposal_dto(proposal))


@router.post(
    "/{style_id}/evolution/proposals/{proposal_id}/reject",
    response_model=EvolutionProposalResponseDto,
)
async def reject_proposal(
    style_id: uuid.UUID,
    proposal_id: uuid.UUID,
    body: RejectProposalBody,
    session: Annotated[AsyncSession, Depends(get_session)],
):
    """Reject the diagnosis; delete the dormant candidate (if any). The
    proposal row + ``reason`` stay as evolution memory. ``entity.reject``
    requires a non-empty reason (feeds the memory)."""
    style_repo = StyleRepositoryImpl(session)
    prop_repo = StyleEvolutionProposalRepositoryImpl(session)
    proposal = await _load(style_id, proposal_id, prop_repo)
    proposal.reject(decided_by=uuid.uuid4(), decision_note=body.reason)
    if proposal.proposed_version_id is not None:
        await DeleteVersionHandler(style_repo).handle(
            DeleteVersionCommand(
                style_id=style_id, version_id=proposal.proposed_version_id
            )
        )
    await prop_repo.update(proposal)
    return EvolutionProposalResponseDto(data=_proposal_dto(proposal))
