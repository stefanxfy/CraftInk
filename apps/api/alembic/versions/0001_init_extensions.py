"""init extensions

Revision ID: 0001_init_extensions
Revises:
Create Date: 2026-07-19 00:00:00

Extensions (uuid-ossp, pgcrypto, pgvector, pg_trgm) are provisioned out of
band by the platform layer:

  - Production: docker-compose `initdb/01-extensions.sql` runs before this
    migration. The CREATE EXTENSION here is intentionally skipped because
    the psycopg2 client bundled with this app resolves the extension
    control-file directory from its compiled-in libpq path, which on some
    hosts (notably homebrew PG17) does not match the server's
    extension_dir. Falling back to "extensions must be pre-installed" is
    both safer (no surprise CREATE EXTENSION in app-managed migrations)
    and the de facto prod setup.

This revision therefore exists only as the alembic anchor that precedes
0002_init_schema. downgrade is a no-op for the same reason (leaving
extensions intact is safer — they may be shared with other schemas).
"""
from __future__ import annotations

from typing import Sequence, Union


revision: str = "0001_init_extensions"
down_revision: Union[str, None] = None
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    # No-op: extensions are provisioned by docker-compose initdb / DBA.
    pass


def downgrade() -> None:
    # No-op: see module docstring.
    pass