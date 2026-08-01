"""Integration tests for StyleEvolutionProposalRepositoryImpl (self-evolving style).

Exercises the real ``craftink_test`` PG (no mocks) via the ``app_client``
harness: add/get round-trip, ``list_for_style`` (status filter + total +
PENDING-first ordering), ``update`` (persist a decision), and
``recent_for_style`` (decided-only, the evolution-memory read path).
"""
from __future__ import annotations

import uuid

from app.adapters.persistence.style_repository import (
    StyleEvolutionProposalRepositoryImpl,
)
from app.domain.style.evolution import StyleEvolutionProposal
from app.infrastructure.db.models import WritingStyleORM, WritingStyleVersionORM


async def _seed_style(factory) -> uuid.UUID:
    """Seed one WritingStyle + a current version (FK target for proposals)."""
    style_id = uuid.uuid4()
    version_id = uuid.uuid4()
    async with factory() as s:
        s.add(
            WritingStyleVersionORM(
                id=version_id,
                writing_style_id=style_id,
                description="repo-test 风格",
                source="MANUAL",
            )
        )
        s.add(
            WritingStyleORM(
                id=style_id,
                name="repo-test 风格",
                owner_id=uuid.uuid4(),
                current_version_id=version_id,
            )
        )
        await s.commit()
    return style_id


def _make_proposal(style_id, *, root_cause="NON_STYLE") -> StyleEvolutionProposal:
    return StyleEvolutionProposal(
        style_id=style_id,
        triggered_by_task_id=uuid.uuid4(),
        triggered_by_review_id=uuid.uuid4(),
        triggered_by_version_id=uuid.uuid4(),
        triggered_paragraph_ids=("p1", "p3") if root_cause != "NON_STYLE" else (),
        root_cause=root_cause,
        diagnosis_report="诊断报告" if root_cause != "NON_STYLE" else "非风格问题",
        proposed_version_id=uuid.uuid4() if root_cause == "STYLE" else None,
    )


async def test_add_get_roundtrip(app_client):
    from app.infrastructure.db import session as db_session

    factory = db_session._session_factory
    style_id = await _seed_style(factory)
    repo_session = factory

    p = _make_proposal(style_id, root_cause="STYLE")
    async with repo_session() as s:
        await StyleEvolutionProposalRepositoryImpl(s).add(p)
        await s.commit()

    async with repo_session() as s:
        got = await StyleEvolutionProposalRepositoryImpl(s).get(p.id)
    assert got is not None
    assert got.root_cause == "STYLE"
    assert got.triggered_paragraph_ids == ("p1", "p3")
    assert got.status == "PENDING"
    assert got.proposed_version_id is not None


async def test_list_status_filter_total_and_pending_first(app_client):
    from app.infrastructure.db import session as db_session

    factory = db_session._session_factory
    style_id = await _seed_style(factory)

    p_pending = _make_proposal(style_id)  # NON_STYLE PENDING
    p_decided = _make_proposal(style_id, root_cause="STYLE")
    async with factory() as s:
        repo = StyleEvolutionProposalRepositoryImpl(s)
        await repo.add(p_pending)
        await repo.add(p_decided)
        p_decided.accept(decided_by=uuid.uuid4())
        await repo.update(p_decided)
        await s.commit()

    async with factory() as s:
        repo = StyleEvolutionProposalRepositoryImpl(s)
        rows, total = await repo.list_for_style(style_id)
        assert total == 2
        # PENDING surfaces first regardless of insert order.
        assert rows[0].id == p_pending.id
        assert rows[1].id == p_decided.id

        pending_rows, pending_total = await repo.list_for_style(
            style_id, status="PENDING"
        )
        assert pending_total == 1
        assert pending_rows[0].id == p_pending.id


async def test_recent_for_style_returns_only_decided(app_client):
    """The evolution-memory read path must exclude PENDING (no verdict yet)."""
    from app.infrastructure.db import session as db_session

    factory = db_session._session_factory
    style_id = await _seed_style(factory)

    pending = _make_proposal(style_id)
    accepted = _make_proposal(style_id, root_cause="STYLE")
    rejected = _make_proposal(style_id, root_cause="STYLE")
    async with factory() as s:
        repo = StyleEvolutionProposalRepositoryImpl(s)
        await repo.add(pending)
        await repo.add(accepted)
        await repo.add(rejected)
        accepted.accept(decided_by=uuid.uuid4())
        await repo.update(accepted)
        rejected.reject(decided_by=uuid.uuid4(), decision_note="误判")
        await repo.update(rejected)
        await s.commit()

    async with factory() as s:
        repo = StyleEvolutionProposalRepositoryImpl(s)
        recent = await repo.recent_for_style(style_id)
    recent_ids = {r.id for r in recent}
    assert pending.id not in recent_ids
    assert accepted.id in recent_ids
    assert rejected.id in recent_ids
    assert all(r.status != "PENDING" for r in recent)
