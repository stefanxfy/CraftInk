"""Integration tests for the evolution proposal API (self-evolving style, P4).

Drives the 5 HTTP endpoints end-to-end against the real ``craftink_test`` DB:
accept (flip candidate→current), reject (delete candidate + keep reason as
memory), accept-edited (build a new current from edited text), list
(PENDING-first), get. Reuses the ``app_client`` + ``seeded_prereqs`` harness.
"""
from __future__ import annotations

import uuid

from app.adapters.persistence.style_repository import (
    StyleEvolutionProposalRepositoryImpl,
    StyleRepositoryImpl,
)
from app.domain.style.evolution import StyleEvolutionProposal
from app.infrastructure.db.models import WritingStyleVersionORM


async def _seed_proposal(
    factory, prereqs: dict, *, root_cause: str = "STYLE", status: str = "PENDING"
) -> tuple[uuid.UUID, uuid.UUID | None]:
    """Seed a proposal (+ dormant AI candidate for STYLE) on the prereq style.
    ``status`` pre-decides the proposal (for the list-ordering test)."""
    style_id = uuid.UUID(prereqs["style_id"])
    candidate_id = uuid.uuid4() if root_cause == "STYLE" else None
    async with factory() as s:
        if candidate_id is not None:
            s.add(
                WritingStyleVersionORM(
                    id=candidate_id,
                    writing_style_id=style_id,
                    description="AI 优化候选",
                    source="AI",
                )
            )
            await s.flush()
        proposal = StyleEvolutionProposal(
            style_id=style_id,
            triggered_by_task_id=uuid.uuid4(),
            triggered_by_review_id=uuid.uuid4(),
            triggered_by_version_id=uuid.uuid4(),
            triggered_paragraph_ids=("p2",) if root_cause == "STYLE" else (),
            root_cause=root_cause,
            diagnosis_report="缺语气约束，正文偏口语" if root_cause == "STYLE" else "非风格问题",
            proposed_version_id=candidate_id,
        )
        if status == "ACCEPTED":
            proposal.accept(decided_by=uuid.uuid4())
        await StyleEvolutionProposalRepositoryImpl(s).add(proposal)
        await s.commit()
    return proposal.id, candidate_id


async def test_accept_flips_candidate_to_current(app_client, seeded_prereqs):
    _app, client, _engine = app_client
    from app.infrastructure.db import session as db_session

    factory = db_session._session_factory
    style_id = uuid.UUID(seeded_prereqs["style_id"])
    proposal_id, candidate_id = await _seed_proposal(factory, seeded_prereqs)

    resp = await client.post(
        f"/v1/styles/{style_id}/evolution/proposals/{proposal_id}/accept"
    )
    assert resp.status_code == 200, resp.text
    assert resp.json()["data"]["status"] == "ACCEPTED"
    # current switched from the seeded pinned version to the dormant candidate
    async with factory() as s:
        cur = await StyleRepositoryImpl(s).get_current_version(style_id)
    assert cur.id == candidate_id


async def test_reject_deletes_candidate_and_records_reason(
    app_client, seeded_prereqs
):
    _app, client, _engine = app_client
    from app.infrastructure.db import session as db_session

    factory = db_session._session_factory
    style_id = uuid.UUID(seeded_prereqs["style_id"])
    pinned = uuid.UUID(seeded_prereqs["style_version_id"])
    proposal_id, candidate_id = await _seed_proposal(factory, seeded_prereqs)

    resp = await client.post(
        f"/v1/styles/{style_id}/evolution/proposals/{proposal_id}/reject",
        json={"reason": "误判，非风格问题"},
    )
    assert resp.status_code == 200, resp.text
    data = resp.json()["data"]
    assert data["status"] == "REJECTED"
    assert data["decision_note"] == "误判，非风格问题"
    # candidate deleted; current unchanged; proposal row kept (memory)
    async with factory() as s:
        repo = StyleRepositoryImpl(s)
        assert await repo.get_version(candidate_id) is None
        assert (await repo.get_current_version(style_id)).id == pinned
        proposals, _ = await StyleEvolutionProposalRepositoryImpl(s).list_for_style(
            style_id
        )
    assert any(p.id == proposal_id for p in proposals)  # memory retained


async def test_accept_edited_builds_new_current(app_client, seeded_prereqs):
    _app, client, _engine = app_client
    from app.infrastructure.db import session as db_session

    factory = db_session._session_factory
    style_id = uuid.UUID(seeded_prereqs["style_id"])
    proposal_id, _candidate_id = await _seed_proposal(factory, seeded_prereqs)

    resp = await client.post(
        f"/v1/styles/{style_id}/evolution/proposals/{proposal_id}/accept-edited",
        json={"description": "## 编辑后的风格\n严谨克制，避免口语。"},
    )
    assert resp.status_code == 200, resp.text
    assert resp.json()["data"]["status"] == "ACCEPTED_EDITED"
    # a NEW version built from the edited text is now current
    async with factory() as s:
        cur = await StyleRepositoryImpl(s).get_current_version(style_id)
    assert cur.description.startswith("## 编辑后的风格")


async def test_list_proposals_pending_first(app_client, seeded_prereqs):
    _app, client, _engine = app_client
    from app.infrastructure.db import session as db_session

    factory = db_session._session_factory
    style_id = uuid.UUID(seeded_prereqs["style_id"])
    accepted_id, _ = await _seed_proposal(factory, seeded_prereqs, status="ACCEPTED")
    pending_id, _ = await _seed_proposal(factory, seeded_prereqs)  # PENDING

    resp = await client.get(f"/v1/styles/{style_id}/evolution/proposals")
    assert resp.status_code == 200
    ids = [r["id"] for r in resp.json()["data"]]
    # PENDING surfaces before ACCEPTED regardless of insert order
    assert ids.index(str(pending_id)) < ids.index(str(accepted_id))
    assert resp.json()["meta"]["total"] == 2


async def test_get_proposal_detail(app_client, seeded_prereqs):
    _app, client, _engine = app_client
    from app.infrastructure.db import session as db_session

    factory = db_session._session_factory
    style_id = uuid.UUID(seeded_prereqs["style_id"])
    proposal_id, _ = await _seed_proposal(factory, seeded_prereqs)

    resp = await client.get(
        f"/v1/styles/{style_id}/evolution/proposals/{proposal_id}"
    )
    assert resp.status_code == 200
    assert resp.json()["data"]["id"] == str(proposal_id)
    assert resp.json()["data"]["root_cause"] == "STYLE"
