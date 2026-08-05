"""article_tasks.full_inject — Phase C / C6

Revision ID: 0029_article_tasks_full_inject
Revises: 0028_material_embeddings_cascade
Create Date: 2026-08-04 00:00:00

Why this migration exists
-------------------------
Phase C splits the retrieval pipeline into two modes:

- **full_inject=True** (default, current behaviour): ``seed_retrieve``
  full-fetches every selected-material chunk into the first
  HumanMessage. The per-actor retrieval runner returns a no-op note
  telling the LLM not to re-query (the corpus is already in its
  context). Suitable for small/medium scopes where stuffing the full
  corpus is cheap.

- **full_inject=False**: ``seed_retrieve`` no longer ships the full
  corpus; the per-actor retrieval runner calls ``HybridRetriever``
  (dense + BM25 → RRF → BgeReranker) to fetch fresh chunks on demand.
  Required for R2 (large-project source retrieval) and R3 (topic
  retrieval across a directory).

This migration adds the ``full_inject`` boolean column with a server
default of ``true`` — every pre-existing row gets ``true``, which
preserves the current end-to-end behaviour exactly (selection doc §6.10).
Operators can opt in to hybrid retrieval on a per-task basis by setting
``full_inject=False`` at create time.

The matching domain field is on ``ArticleTask`` and the ORM column is
on ``ArticleTaskORM``. The mapping helper (``task_from_orm``) reads it
back so a task resumed from a checkpoint carries the same setting as
when it was created. ``create_task`` defaults it to ``True`` (no wire
change for existing clients).

Companion files
---------------
- ``app/infrastructure/db/models.py::ArticleTaskORM.full_inject``
- ``app/domain/task/article_task.py::ArticleTask.full_inject``
- ``app/adapters/persistence/_mapping.py::task_from_orm``
- ``app/application/commands/create_task.py::CreateTaskCommand``
- ``app/infrastructure/langgraph/nodes/generate_draft.py::seed_retrieve``
- ``app/infrastructure/langgraph/state_graph.py`` — builds
  ``HybridRetriever`` only when ``full_inject=False``

Round-trip behaviour
--------------------
``alembic upgrade head && alembic downgrade -1 && alembic upgrade head``
must succeed. The downgrade drops the column; the upgrade re-adds it
with the same server default. Pre-existing rows lose their explicit
``full_inject`` value on downgrade but the default kicks in on the next
upgrade (the pre-existing rows are recreated implicitly as ``true`` by
the ``server_default`` clause).

Pre-conditions
--------------
None. This is a metadata-only change with a server-side default; safe
to run while writes are in flight (PG rewrites only the column
descriptor, no table rewrite).
"""
from __future__ import annotations

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "0029_article_tasks_full_inject"
down_revision: Union[str, None] = "0028_material_embeddings_cascade"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


# Server-side default matches the ORM model and the ArticleTask domain
# default (True — current behaviour, preserve existing runs).
_SERVER_DEFAULT = "true"


def upgrade() -> None:
    op.add_column(
        "article_tasks",
        sa.Column(
            "full_inject",
            sa.Boolean(),
            nullable=False,
            server_default=sa.text(_SERVER_DEFAULT),
        ),
    )


def downgrade() -> None:
    op.drop_column("article_tasks", "full_inject")