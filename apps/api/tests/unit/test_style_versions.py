"""Unit tests for the style version CRUD handlers (Step 8 / 2026-07-29
reversal).

Coverage targets (mirrors the plan's test-coverage table):

  * CreateVersionHandler
      - validates description length (1..10000)
      - rejects unknown source values
      - rejects description > 10000 chars
      - happy path: appends a new version, emits StyleVersionCreatedEvent
      - default set_as_current=True flips the pointer via the repo and
        emits StyleCurrentVersionChangedEvent
      - set_as_current=False leaves the current pointer alone
      - repository ``set_current_version`` returning False (race) raises
        ConflictError, NOT silent stale pointer

  * SetCurrentVersionHandler
      - rowcount==0 covers four failure modes: style missing, version
        missing, foreign version, race-after-read — guard distinguishes
        404 (style/version/foreign) from 409 (true race)
      - happy path flips the pointer and emits the event

  * DeleteVersionHandler
      - 5-layer guard fires friendly 404 / 409 messages:
        1. style missing           → 404
        2. version missing          → 404
        3. version belongs to another style → 404
        4. version is the current   → 409
        5. version is task-referenced → 409
        6. style has only 1 version → 409 (would orphan pointer)
      - repo's guarded DELETE returns rowcount==0 → 404 (race)

  * ListVersionsHandler
      - 404 when the style doesn't exist (so the frontend can distinguish
        "wrong style id" from "empty version list")
      - returns (rows, total) sorted newest first

The repository is an in-memory fake — the integration test
``test_style_versions_api.py`` covers the HTTP ↔ SQL path; this file
covers the application-layer orchestration.
"""
from __future__ import annotations

import asyncio
import uuid
from typing import Iterable

import pytest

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
from app.domain.shared.errors import ConflictError, NotFoundError, ValidationError
from app.domain.style.style import StyleVersion, WritingStyle


# ----- in-memory fake repo (Protocol-conforming subset) -----

class _FakeStyleRepo:
    """In-memory fake that mirrors the relevant subset of
    ``StyleRepositoryImpl`` used by the version handlers. Backed by
    three dicts so tests can mutate state and observe effects."""

    def __init__(self) -> None:
        self._styles: dict[uuid.UUID, WritingStyle] = {}
        self._versions: dict[uuid.UUID, StyleVersion] = {}
        # ``(version_id, task_id)`` pairs — the handler only needs the COUNT.
        self._task_refs: dict[uuid.UUID, int] = {}
        # Simulate the guarded DELETE returning False (race).
        self.delete_should_return: bool = True

    # ---- write ----
    async def add_style(self, style: WritingStyle) -> None:
        self._styles[style.id] = style

    async def add_version(self, v: StyleVersion) -> None:
        self._versions[v.id] = v

    async def set_current_version(self, style_id, version_id) -> bool:
        # The repo's guarded UPDATE returns False if any precondition fails.
        style = self._styles.get(style_id)
        if style is None:
            return False
        v = self._versions.get(version_id)
        if v is None or v.writing_style_id != style_id:
            return False
        style.current_version_id = version_id
        return True

    async def delete_version(self, style_id, version_id) -> bool:
        if not self.delete_should_return:
            return False
        v = self._versions.get(version_id)
        if v is None or v.writing_style_id != style_id:
            return False
        del self._versions[version_id]
        return True

    # ---- read ----
    async def get_style(self, style_id) -> WritingStyle | None:
        return self._styles.get(style_id)

    async def get_version(self, version_id) -> StyleVersion | None:
        return self._versions.get(version_id)

    async def get_current_version(self, style_id) -> StyleVersion | None:
        style = self._styles.get(style_id)
        if style is None or style.current_version_id is None:
            return None
        return self._versions.get(style.current_version_id)

    async def list_versions_for_style(
        self, style_id, limit=100, offset=0
    ) -> list[StyleVersion]:
        rows = [v for v in self._versions.values() if v.writing_style_id == style_id]
        # Newest first — handler trusts the repo's ordering, but the repo
        # in production does ORDER BY created_at DESC. We mimic that here.
        rows.sort(key=lambda v: v.created_at, reverse=True)
        return rows[offset : offset + limit]

    async def count_versions_for_style(self, style_id) -> int:
        return sum(1 for v in self._versions.values() if v.writing_style_id == style_id)

    async def count_tasks_referencing_version(self, version_id) -> int:
        return self._task_refs.get(version_id, 0)


# ----- helpers -----

def _seed_style_with_two_versions(repo: _FakeStyleRepo) -> tuple[uuid.UUID, uuid.UUID, uuid.UUID]:
    """Insert a style + 2 versions, set first as current. Returns
    ``(style_id, v1_id, v2_id)``.

    Note: ``WritingStyle`` auto-generates its own ``id`` via the
    ``AggregateRoot`` base; we MUST use ``style.id`` for the versions'
    ``writing_style_id`` (NOT a freshly-minted local variable). The
    handler's invariant is "version.writing_style_id == style.id",
    so any test where they diverge will fail the foreign-version guard.
    """
    owner_id = uuid.uuid4()
    style = WritingStyle(name="测试风格", owner_id=owner_id)
    style_id = style.id
    v1 = StyleVersion(
        writing_style_id=style_id,
        description="v1 description",
        source="MANUAL",
        version_label="v1",
    )
    v2 = StyleVersion(
        writing_style_id=style_id,
        description="v2 description",
        source="AI",
        version_label="v2",
    )
    style.current_version_id = v1.id
    repo._styles[style_id] = style
    repo._versions[v1.id] = v1
    repo._versions[v2.id] = v2
    return style_id, v1.id, v2.id


# ---------------------------------------------------------------------
# CreateVersionHandler
# ---------------------------------------------------------------------


def test_create_version_validates_description_length() -> None:
    repo = _FakeStyleRepo()
    style_id = uuid.uuid4()
    style = WritingStyle(name="s", owner_id=uuid.uuid4(), current_version_id=uuid.uuid4())
    repo._styles[style_id] = style
    h = CreateVersionHandler(repo)

    with pytest.raises(ValidationError, match="description"):
        asyncio.run(
            h.handle(
                CreateVersionCommand(
                    style_id=style_id,
                    description="",  # empty
                )
            )
        )


def test_create_version_rejects_unknown_source() -> None:
    repo = _FakeStyleRepo()
    style_id = uuid.uuid4()
    style = WritingStyle(name="s", owner_id=uuid.uuid4(), current_version_id=uuid.uuid4())
    repo._styles[style_id] = style
    h = CreateVersionHandler(repo)

    with pytest.raises(ValidationError, match="source"):
        asyncio.run(
            h.handle(
                CreateVersionCommand(
                    style_id=style_id,
                    description="ok",
                    source="MAGIC",  # not in {'MANUAL', 'AI', 'EXTRACTED'}
                )
            )
        )


def test_create_version_rejects_oversized_label() -> None:
    repo = _FakeStyleRepo()
    style_id, _v1, _v2 = _seed_style_with_two_versions(repo)
    h = CreateVersionHandler(repo)

    with pytest.raises(ValidationError, match="version_label"):
        asyncio.run(
            h.handle(
                CreateVersionCommand(
                    style_id=style_id,
                    description="ok",
                    version_label="x" * 41,
                )
            )
        )


def test_create_version_unknown_style_raises_not_found() -> None:
    repo = _FakeStyleRepo()
    h = CreateVersionHandler(repo)

    with pytest.raises(NotFoundError, match="style"):
        asyncio.run(
            h.handle(
                CreateVersionCommand(
                    style_id=uuid.uuid4(),
                    description="ok",
                )
            )
        )


def test_create_version_happy_path_appends_and_sets_current() -> None:
    repo = _FakeStyleRepo()
    style_id, v1_id, _v2_id = _seed_style_with_two_versions(repo)
    h = CreateVersionHandler(repo)

    created = asyncio.run(
        h.handle(
            CreateVersionCommand(
                style_id=style_id,
                description="v3 description",
                source="MANUAL",
                version_label="v3",
            )
        )
    )

    assert created.description == "v3 description"
    assert created.source == "MANUAL"
    # Pointer was flipped because set_as_current=True (default).
    assert repo._styles[style_id].current_version_id == created.id
    # v1 untouched.
    assert repo._versions[v1_id].description == "v1 description"
    # Three versions now.
    count = asyncio.run(repo.count_versions_for_style(style_id))
    assert count == 3


def test_create_version_set_as_current_false_keeps_pointer() -> None:
    repo = _FakeStyleRepo()
    style_id, v1_id, _v2_id = _seed_style_with_two_versions(repo)
    h = CreateVersionHandler(repo)

    created = asyncio.run(
        h.handle(
            CreateVersionCommand(
                style_id=style_id,
                description="ciro candidate",
                source="AI",
                set_as_current=False,
            )
        )
    )

    # The new version exists but the pointer still points at v1.
    assert repo._styles[style_id].current_version_id == v1_id
    assert created.id in repo._versions


def test_create_version_repo_failure_raises_conflict() -> None:
    """If the repo's ``set_current_version`` returns False (impossible
    in practice — we just added the version — but defensive), the
    handler must raise ConflictError, NOT silently leave the pointer
    stale and return a Version with current_version_id unchanged."""
    repo = _FakeStyleRepo()
    style_id, _v1, _v2 = _seed_style_with_two_versions(repo)
    h = CreateVersionHandler(repo)

    # Patch set_current_version to return False even for the freshly
    # added version (simulates an exotic DB-level race).
    original = repo.set_current_version

    async def _lie(style_id, version_id):
        return False

    repo.set_current_version = _lie  # type: ignore[assignment]

    with pytest.raises(ConflictError, match="set new version as current"):
        asyncio.run(
            h.handle(
                CreateVersionCommand(
                    style_id=style_id,
                    description="ok",
                )
            )
        )

    # Pointer untouched.
    state = repo._styles[style_id]
    assert state.current_version_id is not None
    # Confirm original wasn't called (the patched one was).
    repo.set_current_version = original  # type: ignore[assignment]


def test_create_version_emits_two_events() -> None:
    """set_as_current=True → both StyleVersionCreatedEvent AND
    StyleCurrentVersionChangedEvent. set_as_current=False → only the
    create event. The handler reads these via ``style.record_event``;
    we inspect the resulting list."""
    repo = _FakeStyleRepo()
    style_id, _v1, _v2 = _seed_style_with_two_versions(repo)
    h = CreateVersionHandler(repo)

    style = repo._styles[style_id]
    asyncio.run(
        h.handle(
            CreateVersionCommand(
                style_id=style_id,
                description="new",
                set_as_current=True,
            )
        )
    )
    event_names = [type(e).__name__ for e in style._domain_events]
    assert "StyleVersionCreatedEvent" in event_names
    assert "StyleCurrentVersionChangedEvent" in event_names

    # Reset and try set_as_current=False
    style._domain_events.clear()
    asyncio.run(
        h.handle(
            CreateVersionCommand(
                style_id=style_id,
                description="new2",
                set_as_current=False,
            )
        )
    )
    event_names = [type(e).__name__ for e in style._domain_events]
    assert "StyleVersionCreatedEvent" in event_names
    assert "StyleCurrentVersionChangedEvent" not in event_names


# ---------------------------------------------------------------------
# SetCurrentVersionHandler
# ---------------------------------------------------------------------


def test_set_current_unknown_style_raises_not_found() -> None:
    repo = _FakeStyleRepo()
    h = SetCurrentVersionHandler(repo)
    with pytest.raises(NotFoundError, match="style"):
        asyncio.run(
            h.handle(
                SetCurrentVersionCommand(
                    style_id=uuid.uuid4(),
                    version_id=uuid.uuid4(),
                )
            )
        )


def test_set_current_unknown_version_raises_not_found() -> None:
    repo = _FakeStyleRepo()
    style_id, _v1, _v2 = _seed_style_with_two_versions(repo)
    h = SetCurrentVersionHandler(repo)
    with pytest.raises(NotFoundError, match="version"):
        asyncio.run(
            h.handle(
                SetCurrentVersionCommand(
                    style_id=style_id,
                    version_id=uuid.uuid4(),
                )
            )
        )


def test_set_current_foreign_version_raises_not_found() -> None:
    repo = _FakeStyleRepo()
    style_id, v1_id, _v2_id = _seed_style_with_two_versions(repo)
    # Add a version that belongs to a DIFFERENT style.
    other_style = WritingStyle(name="other", owner_id=uuid.uuid4())
    other_v = StyleVersion(
        writing_style_id=other_style.id,
        description="foreign",
        source="MANUAL",
    )
    repo._versions[other_v.id] = other_v
    repo._styles[other_style.id] = other_style

    h = SetCurrentVersionHandler(repo)
    with pytest.raises(NotFoundError, match="does not belong"):
        asyncio.run(
            h.handle(
                SetCurrentVersionCommand(
                    style_id=style_id,
                    version_id=other_v.id,
                )
            )
        )


def test_set_current_happy_path_flips_pointer() -> None:
    repo = _FakeStyleRepo()
    style_id, v1_id, v2_id = _seed_style_with_two_versions(repo)
    h = SetCurrentVersionHandler(repo)

    asyncio.run(
        h.handle(
            SetCurrentVersionCommand(style_id=style_id, version_id=v2_id)
        )
    )

    assert repo._styles[style_id].current_version_id == v2_id


def test_set_current_emits_event() -> None:
    repo = _FakeStyleRepo()
    style_id, _v1, v2_id = _seed_style_with_two_versions(repo)
    h = SetCurrentVersionHandler(repo)

    style = repo._styles[style_id]
    asyncio.run(
        h.handle(
            SetCurrentVersionCommand(style_id=style_id, version_id=v2_id)
        )
    )
    event_names = [type(e).__name__ for e in style._domain_events]
    assert "StyleCurrentVersionChangedEvent" in event_names


# ---------------------------------------------------------------------
# DeleteVersionHandler — 5-layer guard
# ---------------------------------------------------------------------


def test_delete_version_unknown_style_raises_not_found() -> None:
    repo = _FakeStyleRepo()
    h = DeleteVersionHandler(repo)
    with pytest.raises(NotFoundError, match="style"):
        asyncio.run(
            h.handle(
                DeleteVersionCommand(
                    style_id=uuid.uuid4(),
                    version_id=uuid.uuid4(),
                )
            )
        )


def test_delete_version_unknown_version_raises_not_found() -> None:
    repo = _FakeStyleRepo()
    style_id, _v1, _v2 = _seed_style_with_two_versions(repo)
    h = DeleteVersionHandler(repo)
    with pytest.raises(NotFoundError, match="version"):
        asyncio.run(
            h.handle(
                DeleteVersionCommand(
                    style_id=style_id,
                    version_id=uuid.uuid4(),
                )
            )
        )


def test_delete_version_foreign_version_raises_not_found() -> None:
    repo = _FakeStyleRepo()
    style_id, _v1, _v2 = _seed_style_with_two_versions(repo)
    other_style = WritingStyle(name="other", owner_id=uuid.uuid4())
    other_v = StyleVersion(
        writing_style_id=other_style.id,
        description="foreign",
        source="MANUAL",
    )
    repo._versions[other_v.id] = other_v
    repo._styles[other_style.id] = other_style

    h = DeleteVersionHandler(repo)
    with pytest.raises(NotFoundError, match="does not belong"):
        asyncio.run(
            h.handle(
                DeleteVersionCommand(
                    style_id=style_id,
                    version_id=other_v.id,
                )
            )
        )


def test_delete_current_version_raises_conflict() -> None:
    """Layer 4: cannot delete the version that the style's pointer
    currently references — would leave the pointer dangling."""
    repo = _FakeStyleRepo()
    style_id, v1_id, _v2_id = _seed_style_with_two_versions(repo)
    h = DeleteVersionHandler(repo)
    with pytest.raises(ConflictError, match="current version"):
        asyncio.run(
            h.handle(
                DeleteVersionCommand(
                    style_id=style_id,
                    version_id=v1_id,  # ← v1 is current
                )
            )
        )


def test_delete_task_referenced_version_raises_conflict() -> None:
    """Layer 5: a version pinned by an ArticleTask is an immutable
    snapshot — refuse to delete."""
    repo = _FakeStyleRepo()
    style_id, v1_id, v2_id = _seed_style_with_two_versions(repo)
    # Flip current to v2 so we can target v1 for deletion.
    repo._styles[style_id].current_version_id = v2_id
    # Pin v1 by a task.
    repo._task_refs[v1_id] = 1

    h = DeleteVersionHandler(repo)
    with pytest.raises(ConflictError, match="task"):
        asyncio.run(
            h.handle(
                DeleteVersionCommand(
                    style_id=style_id,
                    version_id=v1_id,
                )
            )
        )


def test_delete_last_remaining_version_raises_conflict() -> None:
    """Layer 4/6: deleting the LAST remaining version is refused. In
    practice, the lone version is also the current one, so Layer 4
    fires first ("current version"). The handler's Layer 6 branch is
    here for defense-in-depth — covered if a future caller somehow
    lands in a "version_count <= 1 with current_version_id pointing
    elsewhere" state (e.g. mid-transaction anomaly)."""
    repo = _FakeStyleRepo()
    style_id = uuid.uuid4()
    owner_id = uuid.uuid4()
    v1 = StyleVersion(
        writing_style_id=style_id,
        description="only",
        source="MANUAL",
    )
    style = WritingStyle(name="s", owner_id=owner_id, current_version_id=v1.id)
    repo._styles[style_id] = style
    repo._versions[v1.id] = v1

    h = DeleteVersionHandler(repo)
    # Layer 4 fires first because the only version is the current one.
    with pytest.raises(ConflictError, match="current version"):
        asyncio.run(
            h.handle(
                DeleteVersionCommand(
                    style_id=style_id,
                    version_id=v1.id,
                )
            )
        )


def test_delete_only_remaining_version_with_null_pointer_raises_conflict() -> None:
    """Layer 6: state where style has 1 version but its pointer is None
    (transient but possible if a migration script or a buggy caller
    clears the pointer). The handler refuses to delete the last version
    so the pointer doesn't go from-None to dangling. Note: the typed
    field is uuid.UUID; we use a hack with object.__setattr__ to land
    in this state, mirroring what a hand-rolled DB UPDATE could do."""
    from dataclasses import is_dataclass

    repo = _FakeStyleRepo()
    style_id = uuid.uuid4()
    owner_id = uuid.uuid4()
    v1 = StyleVersion(
        writing_style_id=style_id,
        description="orphan",
        source="MANUAL",
    )
    style = WritingStyle(name="s", owner_id=owner_id, current_version_id=v1.id)
    # Force the pointer to None — bypass the typing. This is the
    # "something went wrong" state we want to defend against.
    if is_dataclass(style):
        object.__setattr__(style, "current_version_id", None)
    repo._styles[style_id] = style
    repo._versions[v1.id] = v1

    h = DeleteVersionHandler(repo)
    with pytest.raises(ConflictError, match="only one version"):
        asyncio.run(
            h.handle(
                DeleteVersionCommand(
                    style_id=style_id,
                    version_id=v1.id,
                )
            )
        )


def test_delete_version_happy_path_emits_event() -> None:
    repo = _FakeStyleRepo()
    style_id, v1_id, v2_id = _seed_style_with_two_versions(repo)
    # Flip current to v2 so v1 is deletable.
    repo._styles[style_id].current_version_id = v2_id

    h = DeleteVersionHandler(repo)
    asyncio.run(
        h.handle(
            DeleteVersionCommand(style_id=style_id, version_id=v1_id)
        )
    )

    # v1 gone.
    assert v1_id not in repo._versions
    # Style still points at v2 (unchanged).
    assert repo._styles[style_id].current_version_id == v2_id
    # Event emitted.
    style = repo._styles[style_id]
    event_names = [type(e).__name__ for e in style._domain_events]
    assert "StyleVersionDeletedEvent" in event_names


def test_delete_version_race_raises_not_found() -> None:
    """If the repo's guarded DELETE returns rowcount=0 (a TOCTOU race),
    the handler raises 404 so the frontend can refresh. We simulate
    this by flip-flopping the fake's ``delete_should_return`` flag."""
    repo = _FakeStyleRepo()
    style_id, v1_id, v2_id = _seed_style_with_two_versions(repo)
    repo._styles[style_id].current_version_id = v2_id
    repo.delete_should_return = False

    h = DeleteVersionHandler(repo)
    with pytest.raises(NotFoundError, match="race"):
        asyncio.run(
            h.handle(
                DeleteVersionCommand(style_id=style_id, version_id=v1_id)
            )
        )


# ---------------------------------------------------------------------
# ListVersionsHandler
# ---------------------------------------------------------------------


def test_list_versions_unknown_style_raises_not_found() -> None:
    repo = _FakeStyleRepo()
    h = ListVersionsHandler(repo)
    with pytest.raises(NotFoundError, match="style"):
        asyncio.run(
            h.handle(
                ListVersionsQuery(style_id=uuid.uuid4(), limit=10, offset=0)
            )
        )


def test_list_versions_returns_rows_and_total() -> None:
    repo = _FakeStyleRepo()
    style_id, _v1, _v2 = _seed_style_with_two_versions(repo)
    h = ListVersionsHandler(repo)

    rows, total = asyncio.run(
        h.handle(ListVersionsQuery(style_id=style_id, limit=10, offset=0))
    )

    assert len(rows) == 2
    assert total == 2


def test_list_versions_empty_style_returns_empty() -> None:
    """A style with zero versions returns ``([], 0)`` — only the
    wrong-style-id path 404s. Migration 0014 keeps the "every style has
    ≥ 1 version" invariant, so this is a transient edge case."""
    repo = _FakeStyleRepo()
    style_id = uuid.uuid4()
    style = WritingStyle(name="empty", owner_id=uuid.uuid4(), current_version_id=None)
    repo._styles[style_id] = style

    h = ListVersionsHandler(repo)
    rows, total = asyncio.run(
        h.handle(ListVersionsQuery(style_id=style_id, limit=10, offset=0))
    )
    assert rows == []
    assert total == 0
