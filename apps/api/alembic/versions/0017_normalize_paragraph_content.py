"""normalize paragraph content_md: collapse intra-paragraph blank lines

Revision ID: 0017_normalize_paragraph_content
Revises: 0016_diag_base_style_version
Create Date: 2026-07-30 00:00:00

Data-only backfill (no schema change). Pairs with the generate-side guard
``_persist._normalize_paragraph_content`` so that BOTH historical rows and
newly-generated rows obey the same contract.

Contract being enforced
-----------------------
The human-edit endpoint ``PATCH /article-versions/{id}/body`` splits the
submitted markdown into paragraphs on ``\\n{2,}``
(``articles.py::_split_markdown_paragraphs``); the frontend prefills the
textarea by joining paragraphs with ``\\n\\n``
(``EditArticleBodyButton::paragraphsToMarkdown``). These two are inverses
**only if a single paragraph's ``content_md`` contains no ``\\n\\n``**.

When an LLM emitted a paragraph whose body contained a blank line (loose
list / blockquote / code-fence padding / model just splitting mid-paragraph),
that ``\\n\\n`` was persisted verbatim. Opening the edit modal then re-split
the paragraph into N segments → the paragraph count inflated on save even
when the user changed nothing. This migration backfills the historical rows
so every existing version is also safe to edit.

Semantics (mirrors ``_normalize_paragraph_content``, minus the CRLF/strip
steps which do not affect paragraph counting):
  * ``\\n{2,}``  →  ``\\n``   (collapse 2+ consecutive newlines to one)
  * leading/trailing whitespace and ``\\r`` are NOT touched here — they are
    not paragraph-separator material and ``_split_markdown_paragraphs``
    already strips each segment.

The ``WHERE`` clause skips rows that already obey the contract so the
UPDATE only touches dirty rows (faster, fewer dead tuples).

Downgrade is a no-op: the original blank-line layout is information that
cannot be reconstructed once collapsed.
"""
from __future__ import annotations

from typing import Sequence, Union

from alembic import op


revision: str = "0017_normalize_paragraph_content"
down_revision: Union[str, None] = "0016_diag_base_style_version"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    # chr(10) = newline, used to avoid Python/SQL/regex escape ambiguity.
    # Pattern "<LF>{2,}" matches 2+ consecutive newlines; 'g' replaces all.
    op.execute(
        "UPDATE paragraphs "
        "SET content_md = regexp_replace(content_md, chr(10) || '{2,}', chr(10), 'g') "
        "WHERE content_md ~ (chr(10) || '{2,}')"
    )


def downgrade() -> None:
    # Intentionally a no-op: collapsing blank lines is a lossy transform —
    # the original intra-paragraph layout cannot be reconstructed. Re-running
    # upgrade() is idempotent (rows already obeying the contract are skipped).
    pass
