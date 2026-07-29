"""add writing_style_versions + rename article_tasks.style_id → style_version_id (2026-07-29)

Revision ID: 0014_add_writing_style_versions
Revises: 0013_add_web_search_providers
Create Date: 2026-07-29 00:00:00

2026-07-29 reversal of migration 0010: a writing style is a *group* with
1..N versions again. ``WritingStyleORM`` keeps ``name`` / ``owner_id`` plus
a ``current_version_id`` pointer (no DB FK — application-layer validated
by the repository's guarded UPDATE). ``WritingStyleVersionORM`` holds the
``description`` + ``source`` (MANUAL / AI / EXTRACTED) + optional
``version_label``. ``article_tasks.style_id`` is renamed to
``style_version_id`` and re-FK'd to ``writing_style_versions.id``; this is
the structural fix for the **B1 silent-empty-style** bug class — the
drafter now reads the version row the task actually points at, so there is
no second description column to drift out of sync.

Why VARCHAR(20) + CHECK (not a PG ENUM)? Autogenerate cannot detect when a
Postgres ENUM type becomes orphan after the ORM-side declaration is gone,
and migration 0010 had to hand-write ``DROP TYPE IF EXISTS style_source``
as a result. VARCHAR sidesteps that trap — adding a new source value
later is a code-only change.

``writing_style_versions.writing_style_id`` is FK to ``writing_styles.id``
with ``ON DELETE CASCADE``; the application-layer
``DeleteStyleHandler`` enforces the task-reference guard *before* the
cascade so deleting a style with referencing tasks returns 409, not 500.

**Operational notes**

  * **Atomic deploy.** Steps 1–10 must run in one transaction; the drafter
    reading ``WritingStyleORM.description`` would NPE after step 10 if old
    ORM code were still in flight. Deploy API + worker + web as one unit.
  * **In-migration assertions.** Steps 4 and 7 ``RAISE EXCEPTION`` on bad
    backfill so a half-migrated DB never reaches the application.
  * **Real downgrade.** Inverse the rename, repoint the FK, repopulate
    ``writing_styles.description`` from each style's current version's
    description (best-effort; leaves NULL if a style has no version).
    Test it: ``alembic up → down → up`` against the prod snapshot before
    deploying.
"""
from __future__ import annotations

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql


revision: str = "0014_add_writing_style_versions"
down_revision: Union[str, None] = "0013_add_web_search_providers"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    # === 1. CREATE TABLE writing_style_versions ===
    op.create_table(
        "writing_style_versions",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column(
            "writing_style_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("writing_styles.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("description", sa.Text(), nullable=False),
        sa.Column(
            "source",
            sa.String(length=20),
            nullable=False,
            server_default=sa.text("'MANUAL'"),
        ),
        sa.Column("version_label", sa.String(length=40), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.Column("created_by", postgresql.UUID(as_uuid=True), nullable=True),
        sa.CheckConstraint(
            "source IN ('MANUAL','AI','EXTRACTED')",
            name="ck_writing_style_versions_source",
        ),
    )
    op.create_index(
        "ix_wsv_style_created",
        "writing_style_versions",
        ["writing_style_id", "created_at"],
    )

    # === 1b. GRANT privileges to the application role ===
    # Migrations run as a superuser (e.g. ``fanyunxu``) but the API connects
    # as the ``craftink`` role. CREATE TABLE grants nothing to other roles,
    # so without this the app hits ``permission denied for table
    # writing_style_versions`` on its first query — exactly the bug we hit on
    # 2026-07-29 after the first upgrade. ``ALTER DEFAULT PRIVILEGES`` is NOT
    # used because it only affects objects created by THIS role in future
    # sessions; migrations are typically run ad-hoc by ops, so an explicit
    # per-table GRANT is the deterministic fix. The role name matches the
    # project's single-application-role convention (see ``.env`` DATABASE_URL).
    # Idempotent: GRANT on already-granted privileges is a no-op in PG.
    op.execute("GRANT ALL PRIVILEGES ON TABLE writing_style_versions TO craftink")

    # === 2. ALTER writing_styles ADD COLUMN current_version_id UUID NULL ===
    op.add_column(
        "writing_styles",
        sa.Column("current_version_id", postgresql.UUID(as_uuid=True), nullable=True),
    )
    op.create_index(
        "ix_writing_styles_current_version_id",
        "writing_styles",
        ["current_version_id"],
    )

    # === 3. Data-modifying CTE: backfill one version per style + set pointer ===
    # Done as one statement so we don't need a Python round-trip and so a
    # crash between INSERT and UPDATE doesn't leave dangling rows.
    op.execute(
        """
        WITH inserted AS (
            INSERT INTO writing_style_versions
                (id, writing_style_id, description, source, version_label)
            SELECT
                gen_random_uuid(),
                ws.id,
                COALESCE(ws.description, ''),   -- 0010-backfilled styles
                                                 -- already had a description;
                                                 -- COALESCE guards a (very
                                                 -- unlikely) NULL row.
                'MANUAL',
                NULL
            FROM writing_styles ws
            RETURNING id, writing_style_id
        )
        UPDATE writing_styles ws
           SET current_version_id = ins.id
          FROM inserted ins
         WHERE ins.writing_style_id = ws.id
        """
    )

    # === 4. Assert no style has NULL current_version_id post-backfill ===
    op.execute(
        """
        DO $$
        DECLARE
            bad_rows BIGINT;
        BEGIN
            SELECT COUNT(*) INTO bad_rows
              FROM writing_styles
             WHERE current_version_id IS NULL;
            IF bad_rows > 0 THEN
                RAISE EXCEPTION
                    '0014 upgrade: % writing_styles row(s) still have NULL current_version_id — backfill incomplete',
                    bad_rows;
            END IF;
        END
        $$;
        """
    )

    # === 5. Drop the article_tasks.style_id FK (we'll repoint to versions) ===
    op.drop_constraint(
        "article_tasks_style_id_fkey", "article_tasks", type_="foreignkey"
    )

    # === 6. Rewrite article_tasks.style_id to point at the version row ===
    # At this point each style has exactly one version, so the join is 1:1.
    op.execute(
        """
        UPDATE article_tasks a
           SET style_id = v.id
          FROM writing_style_versions v
         WHERE v.writing_style_id = a.style_id
        """
    )

    # === 7. Assert every article_tasks.style_id now points at a version row ===
    op.execute(
        """
        DO $$
        DECLARE
            bad_rows BIGINT;
        BEGIN
            SELECT COUNT(*) INTO bad_rows
              FROM article_tasks a
              LEFT JOIN writing_style_versions v ON v.id = a.style_id
             WHERE v.id IS NULL;
            IF bad_rows > 0 THEN
                RAISE EXCEPTION
                    '0014 upgrade: % article_tasks row(s) still reference writing_styles.id (not versions) — backfill incomplete',
                    bad_rows;
            END IF;
        END
        $$;
        """
    )

    # === 8. RENAME COLUMN style_id → style_version_id ===
    op.alter_column(
        "article_tasks",
        "style_id",
        new_column_name="style_version_id",
    )

    # === 9. Add FK article_tasks.style_version_id → writing_style_versions.id ===
    # NO ON DELETE: RESTRICT (default) protects the immutable task snapshot.
    # If a style is deleted under a referring task, DeleteStyleHandler refuses
    # at the application layer with 409 — so this FK should never fire in
    # practice. The cascade ON writing_style_versions.writing_style_id is the
    # "with nothing referencing me" cleanup path; this FK never cascades.
    op.create_foreign_key(
        "article_tasks_style_version_id_fkey",
        "article_tasks",
        "writing_style_versions",
        ["style_version_id"],
        ["id"],
    )

    # === 10. DROP writing_styles.description ===
    # description now lives on writing_style_versions only.
    op.drop_column("writing_styles", "description")


def downgrade() -> None:
    """Real rollback. The rename is reversed, the FK repointed, and each
    ``writing_styles.description`` is repopulated from its current version's
    description (best-effort — leaves NULL if a style somehow has no version).
    """

    # === Rev 10. Recreate writing_styles.description (nullable, matches 0002) ===
    op.add_column(
        "writing_styles",
        sa.Column("description", sa.Text(), nullable=True),
    )

    # === Rev 9. Drop article_tasks.style_version_id FK ===
    op.drop_constraint(
        "article_tasks_style_version_id_fkey", "article_tasks", type_="foreignkey"
    )

    # === Rev 8. RENAME COLUMN style_version_id → style_id ===
    op.alter_column(
        "article_tasks",
        "style_version_id",
        new_column_name="style_id",
    )

    # === Rev 6. Rewrite article_tasks.style_id back to the parent style_id ===
    # Pull each task's style_id from its pinned version's parent style.
    op.execute(
        """
        UPDATE article_tasks a
           SET style_id = v.writing_style_id
          FROM writing_style_versions v
         WHERE v.id = a.style_id
        """
    )

    # === Rev 5. Re-add the FK article_tasks.style_id → writing_styles.id ===
    op.create_foreign_key(
        "article_tasks_style_id_fkey",
        "article_tasks",
        "writing_styles",
        ["style_id"],
        ["id"],
    )

    # === Rev best-effort: repopulate writing_styles.description from current version ===
    # If any style has a NULL current_version_id at downgrade time, its
    # description stays NULL — matches the 0002 nullable=True shape.
    op.execute(
        """
        UPDATE writing_styles ws
           SET description = v.description
          FROM writing_style_versions v
         WHERE v.id = ws.current_version_id
        """
    )

    # === Rev 2. DROP writing_styles.current_version_id + its index ===
    op.drop_index(
        "ix_writing_styles_current_version_id", table_name="writing_styles"
    )
    op.drop_column("writing_styles", "current_version_id")

    # === Rev 1. DROP TABLE writing_style_versions ===
    op.drop_index("ix_wsv_style_created", table_name="writing_style_versions")
    op.drop_table("writing_style_versions")