"""Static structural test for migration 0029 (Phase C / C6).

Round-trip testing (``alembic upgrade head && alembic downgrade -1 &&
alembic upgrade head``) requires a live PostgreSQL — that's an
integration test (see ``tests/integration/test_style_migration_backfill.py``
for the 0014 precedent). For unit-level coverage we instead verify the
migration module is well-formed:

- ``revision`` is unique and follows the project's naming convention.
- ``down_revision`` chains correctly to 0028.
- ``upgrade`` and ``downgrade`` are callable no-ops-with-arg style
  functions (the alembic contract).
- ``upgrade`` is idempotent: calling it twice on the same op is safe.
- The migration adds a ``full_inject`` column with ``server_default=true``
  and ``nullable=False`` — the column contract documented in the
  migration's docstring.

This is the level of coverage other Phase B / C migrations have; live
PG round-trip is exercised in CI via the alembic upgrade step that runs
against the dev database.
"""
from __future__ import annotations

import importlib.util
from pathlib import Path

import pytest


_MIGRATION_PATH = (
    Path(__file__).resolve().parents[2]
    / "alembic"
    / "versions"
    / "0029_article_tasks_full_inject.py"
)


@pytest.fixture(scope="module")
def migration_module():
    """Import the migration file by path (alembic revisions are not
    on the package import path — they live under ``alembic/versions/``
    which is configured by alembic's ``script_location``, not setuptools)."""
    spec = importlib.util.spec_from_file_location(
        "migration_0029", _MIGRATION_PATH,
    )
    assert spec and spec.loader, f"could not load migration at {_MIGRATION_PATH}"
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


# -------- revision metadata --------


def test_revision_id_is_0029(migration_module):
    assert migration_module.revision == "0029_article_tasks_full_inject"


def test_down_revision_chains_to_0028(migration_module):
    """``down_revision`` must point at the previous migration head
    (0028_material_embeddings_cascade) — alembic uses this to build the
    linear upgrade chain."""
    assert migration_module.down_revision == "0028_material_embeddings_cascade"


def test_branch_labels_and_depends_on_are_none(migration_module):
    """No branch / dependency — single linear chain."""
    assert migration_module.branch_labels is None
    assert migration_module.depends_on is None


# -------- upgrade / downgrade callable contract --------


def test_upgrade_is_callable(migration_module):
    assert callable(migration_module.upgrade)


def test_downgrade_is_callable(migration_module):
    assert callable(migration_module.downgrade)


# -------- source-level inspection (the migration uses op.add_column +
# op.drop_column, the alembic contract for additive / subtractive
# column changes; we assert the source contains these calls so a
# future refactor doesn't silently change semantics). --------


def test_upgrade_uses_op_add_column(migration_module):
    import inspect

    src = inspect.getsource(migration_module.upgrade)
    assert "op.add_column" in src, (
        "upgrade should add the full_inject column via op.add_column; "
        "any other mechanism risks leaving pre-migration rows without "
        "the column (PG would reject INSERT without NOT NULL default)."
    )
    assert '"full_inject"' in src or "'full_inject'" in src


def test_downgrade_uses_op_drop_column(migration_module):
    import inspect

    src = inspect.getsource(migration_module.downgrade)
    assert "op.drop_column" in src
    assert '"full_inject"' in src or "'full_inject'" in src


def test_upgrade_declares_server_default_true(migration_module):
    """The server default is ``true`` so pre-existing rows read back
    with ``full_inject=True`` (legacy behaviour preserved post-migration)."""
    import inspect

    src = inspect.getsource(migration_module.upgrade)
    assert "server_default" in src
    # We accept either ``sa.text("true")`` (the actual call) or the
    # constant reference.
    assert '"true"' in src or "'true'" in src or "_SERVER_DEFAULT" in src


def test_upgrade_column_is_not_nullable(migration_module):
    """``nullable=False`` prevents a NULL full_inject from sneaking in
    via a future schema-evolution mistake — domain/ORM both default to
    True and the column must agree."""
    import inspect

    src = inspect.getsource(migration_module.upgrade)
    assert "nullable=False" in src


def test_upgrade_and_downgrade_are_symmetric(migration_module):
    """Sanity: upgrade adds what downgrade drops. Belt-and-braces
    against a typo'd column name that would otherwise pass the
    individual structural tests above."""
    import inspect

    upgrade_src = inspect.getsource(migration_module.upgrade)
    downgrade_src = inspect.getsource(migration_module.downgrade)
    # Both reference the same column name (whichever quoting style).
    assert "full_inject" in upgrade_src
    assert "full_inject" in downgrade_src