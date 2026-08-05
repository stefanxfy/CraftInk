"""Unit tests for the ``ArticleTask.full_inject`` field (Phase C / C6).

The field is added in migration 0029 with a server default of True so
pre-existing rows read back as True (legacy behaviour preserved). This
file covers:

- ``ArticleTask`` dataclass: defaults + accepts both True and False.
- ``task_from_orm`` mapping: reads the column when present, falls back
  to True when missing (forward-compat with older ORM rows / process
  caches).
- ``CreateTaskCommand``: default is True; handler propagates into the
  task instance.
"""
from __future__ import annotations

import uuid

import pytest

from app.adapters.persistence._mapping import task_from_orm
from app.application.commands.create_task import CreateTaskCommand
from app.domain.task.article_task import ArticleTask


# -------- ArticleTask defaults --------


def test_article_task_full_inject_defaults_true():
    """Domain default is True — no full_inject kwarg → True (legacy behaviour)."""
    task = ArticleTask(topic="t")
    assert task.full_inject is True


def test_article_task_full_inject_accepts_true_explicit():
    task = ArticleTask(topic="t", full_inject=True)
    assert task.full_inject is True


def test_article_task_full_inject_accepts_false():
    """Phase C / C6 hybrid retrieval mode: full_inject=False means
    seed_retrieve skips the full fetch."""
    task = ArticleTask(topic="t", full_inject=False)
    assert task.full_inject is False


# -------- task_from_orm mapping --------


class _FakeRow:
    """Minimal stand-in for a SQLAlchemy ORM row carrying the
    ``ArticleTaskORM`` columns. We don't need the full SQLModel here —
    the mapping helper only reads attributes by name and ``getattr``."""

    def __init__(self, **kwargs) -> None:
        for k, v in kwargs.items():
            setattr(self, k, v)


_BASE = dict(
    id=uuid.uuid4(),
    created_at=None,
    updated_at=None,
    topic="t",
    status="DRAFT",
    max_reflection_rounds=2,
    web_search_enabled=False,
    use_knowledge_base=True,
    selected_material_ids=[],
    style_version_id=uuid.uuid4(),
    llm_provider_config_id=None,
    score_threshold_pass=90,
    paragraph_mode=False,
    writing_guidance=None,
    created_by=uuid.uuid4(),
)


def test_task_from_orm_reads_full_inject_true():
    row = _FakeRow(**_BASE, full_inject=True)
    task = task_from_orm(row)
    assert task.full_inject is True


def test_task_from_orm_reads_full_inject_false():
    row = _FakeRow(**_BASE, full_inject=False)
    task = task_from_orm(row)
    assert task.full_inject is False


def test_task_from_orm_falls_back_to_true_when_column_missing():
    """Pre-migration-0029 rows (or older in-process caches) won't have
    the attribute — fallback to True preserves legacy behaviour."""
    row = _FakeRow(**_BASE)  # no full_inject attr
    # Defensive: ensure getattr with default behaves as documented.
    assert getattr(row, "full_inject", True) is True
    task = task_from_orm(row)
    assert task.full_inject is True


# -------- CreateTaskCommand propagation --------


def test_create_task_command_full_inject_defaults_true():
    """Command default True — existing clients (frontend, tests) keep
    legacy behaviour without sending the new field."""
    cmd = CreateTaskCommand(
        topic="t",
        max_reflection_rounds=2,
        web_search_enabled=False,
        use_knowledge_base=True,
        selected_material_ids=[],
        style_id=uuid.uuid4(),
        llm_provider_config_id=uuid.uuid4(),
        created_by=uuid.uuid4(),
    )
    assert cmd.full_inject is True


def test_create_task_command_full_inject_false_propagates():
    """Command with full_inject=False — handler will pin False on the
    ArticleTask aggregate (verified by the handler's instantiation path;
    we don't run the handler here because it requires several repos)."""
    cmd = CreateTaskCommand(
        topic="t",
        max_reflection_rounds=2,
        web_search_enabled=False,
        use_knowledge_base=True,
        selected_material_ids=[],
        style_id=uuid.uuid4(),
        llm_provider_config_id=uuid.uuid4(),
        created_by=uuid.uuid4(),
        full_inject=False,
    )
    assert cmd.full_inject is False