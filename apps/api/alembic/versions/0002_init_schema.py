"""init schema (all core tables)

Revision ID: 0002_init_schema
Revises: 0001_init_extensions
Create Date: 2026-07-19 00:00:01

"""
from __future__ import annotations

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from pgvector.sqlalchemy import Vector
from sqlalchemy.dialects import postgresql


revision: str = "0002_init_schema"
down_revision: Union[str, None] = "0001_init_extensions"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    # ---------- Enum types ----------
    task_status = postgresql.ENUM(
        "DRAFT", "QUEUED", "RUNNING", "REFLECTING",
        "WAITING_REVIEW", "REWORKING", "COMPLETED", "FAILED", "CANCELLED",
        create_type=False, name="task_status",
    )
    task_run_status = postgresql.ENUM(
        "QUEUED", "RUNNING", "COMPLETED", "FAILED", "CANCELLED",
        create_type=False, name="task_run_status",
    )
    article_version_status = postgresql.ENUM(
        "DRAFT", "WAITING_REVIEW", "COMPLETED", "DISCARDED",
        create_type=False, name="article_version_status",
    )
    citation_source = postgresql.ENUM(
        "MATERIAL_CHUNK", "WEB_SOURCE",
        create_type=False, name="citation_source_type",
    )
    review_decision = postgresql.ENUM("APPROVE", "REQUEST_REWORK", create_type=False, name="review_decision")
    style_source = postgresql.ENUM("MANUAL", "EXTRACTED", "OPTIMIZED", create_type=False, name="style_source")
    proposal_status = postgresql.ENUM("PENDING", "ACCEPTED", "REJECTED", create_type=False, name="proposal_status")
    material_type = postgresql.ENUM("MARKDOWN", "WEB", "PROJECT", create_type=False, name="material_type")
    material_status = postgresql.ENUM("IMPORTING", "READY", "FAILED", "ARCHIVED", create_type=False, name="material_status")
    llm_preset = postgresql.ENUM("MINIMAX", "GLM", "CUSTOM", create_type=False, name="llm_preset")

    bind = op.get_bind()
    for enum in (
        task_status,
        task_run_status,
        article_version_status,
        citation_source,
        review_decision,
        style_source,
        proposal_status,
        material_type,
        material_status,
        llm_preset,
    ):
        enum.create(bind, checkfirst=True)

    # ---------- system_config ----------
    op.create_table(
        "system_config",
        sa.Column("key", sa.String(length=120), primary_key=True),
        sa.Column("value_json", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("description", sa.Text(), nullable=True),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
    )

    # ---------- writing style ----------
    op.create_table(
        "writing_styles",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("name", sa.String(length=120), nullable=False),
        sa.Column("description", sa.Text(), nullable=True),
        sa.Column("owner_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
    )
    op.create_index("ix_writing_styles_owner_id", "writing_styles", ["owner_id"])

    op.create_table(
        "style_versions",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("style_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("writing_styles.id"), nullable=False),
        sa.Column("version_index", sa.Integer(), nullable=False),
        sa.Column("description", sa.Text(), nullable=False),
        sa.Column("source", style_source, nullable=False),
        sa.Column("is_locked", sa.Boolean(), nullable=False, server_default=sa.text("false")),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.UniqueConstraint("style_id", "version_index"),
    )

    op.create_table(
        "style_optimization_proposals",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column(
            "source_style_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("writing_styles.id"),
            nullable=False,
        ),
        sa.Column("proposed_description", sa.Text(), nullable=False),
        sa.Column("reason_summary", sa.Text(), nullable=False),
        sa.Column("status", proposal_status, nullable=False, server_default="PENDING"),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("decided_at", sa.DateTime(timezone=True), nullable=True),
    )

    # ---------- knowledge base ----------
    op.create_table(
        "directories",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column(
            "parent_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("directories.id"),
            nullable=True,
        ),
        sa.Column("name", sa.String(length=120), nullable=False),
        sa.Column("path", sa.String(length=1024), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
    )

    op.create_table(
        "materials",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("name", sa.String(length=255), nullable=False),
        sa.Column("material_type", material_type, nullable=False),
        sa.Column(
            "directory_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("directories.id"),
            nullable=True,
        ),
        sa.Column("status", material_status, nullable=False, server_default="IMPORTING"),
        sa.Column("import_error", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column("retry_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("source_task_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("tags", postgresql.JSONB(astext_type=sa.Text()), nullable=False, server_default=sa.text("'[]'")),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
    )
    op.create_index("ix_materials_status", "materials", ["status"])

    op.create_table(
        "material_chunks",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column(
            "material_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("materials.id"),
            nullable=False,
        ),
        sa.Column("ordinal", sa.Integer(), nullable=False),
        sa.Column("content_md", sa.Text(), nullable=False),
        sa.Column("token_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.UniqueConstraint("material_id", "ordinal"),
    )

    op.create_table(
        "material_embeddings",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column(
            "chunk_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("material_chunks.id"),
            nullable=False,
        ),
        sa.Column("embedding", Vector(256), nullable=False),
        sa.Column("model_name", sa.String(length=120), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.UniqueConstraint("chunk_id"),
    )
    op.execute(
        "CREATE INDEX ix_material_embeddings_hnsw ON material_embeddings USING hnsw (embedding vector_cosine_ops)"
    )

    op.create_table(
        "web_sources",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("source_url", sa.Text(), nullable=False),
        sa.Column("fetched_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("archived_html_path", sa.String(length=1024), nullable=True),
        sa.Column("archive_hash", sa.String(length=128), nullable=True),
    )

    # ---------- LLM provider ----------
    op.create_table(
        "llm_provider_configs",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("display_name", sa.String(length=120), nullable=False),
        sa.Column("preset_key", llm_preset, nullable=True),
        sa.Column("base_url", sa.String(length=512), nullable=False),
        sa.Column("api_key_ciphertext", sa.Text(), nullable=False),
        sa.Column("model_name", sa.String(length=120), nullable=False),
        sa.Column("temperature", sa.Integer(), nullable=False, server_default="700"),  # 0.7 stored as 700 ‰
        sa.Column("max_tokens", sa.Integer(), nullable=False, server_default="2048"),
        sa.Column("timeout_seconds", sa.Integer(), nullable=False, server_default="60"),
        sa.Column("allow_private_network", sa.Boolean(), nullable=False, server_default=sa.text("false")),
        sa.Column("is_active", sa.Boolean(), nullable=False, server_default=sa.text("true")),
        sa.Column("last_connected_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.UniqueConstraint("display_name"),
    )

    # ---------- tasks ----------
    op.create_table(
        "article_tasks",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("topic", sa.String(length=200), nullable=False),
        sa.Column("status", task_status, nullable=False, server_default="DRAFT"),
        sa.Column("max_reflection_rounds", sa.Integer(), nullable=False, server_default="2"),
        sa.Column("web_search_enabled", sa.Boolean(), nullable=False, server_default=sa.text("false")),
        sa.Column("use_knowledge_base", sa.Boolean(), nullable=False, server_default=sa.text("true")),
        sa.Column(
            "selected_material_ids",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=False,
            server_default=sa.text("'[]'"),
        ),
        sa.Column(
            "style_version_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("style_versions.id"),
            nullable=False,
        ),
        sa.Column(
            "llm_provider_config_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("llm_provider_configs.id"),
            nullable=False,
        ),
        sa.Column("score_threshold_pass", sa.Integer(), nullable=False, server_default="90"),
        sa.Column("created_by", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
    )
    op.create_index("ix_article_tasks_status", "article_tasks", ["status"])
    op.create_index("ix_article_tasks_created_by", "article_tasks", ["created_by"])

    op.create_table(
        "task_runs",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column(
            "task_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("article_tasks.id"),
            nullable=False,
        ),
        sa.Column("run_index", sa.Integer(), nullable=False),
        sa.Column("status", task_run_status, nullable=False, server_default="QUEUED"),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("usage_metrics_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("ai_review_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("error_code", sa.String(length=64), nullable=True),
        sa.Column("error_message", sa.Text(), nullable=True),
        sa.Column("celery_task_id", sa.String(length=64), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.UniqueConstraint("task_id", "run_index"),
    )

    op.create_table(
        "article_versions",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column(
            "run_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("task_runs.id"),
            nullable=False,
        ),
        sa.Column(
            "task_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("article_tasks.id"),
            nullable=False,
        ),
        sa.Column("version_index", sa.Integer(), nullable=False),
        sa.Column("title", sa.String(length=512), nullable=False, server_default=""),
        sa.Column("status", article_version_status, nullable=False, server_default="DRAFT"),
        sa.Column("snapshot_diff_summary", postgresql.JSONB(astext_type=sa.Text()), nullable=False, server_default=sa.text("'{}'")),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
    )

    op.create_table(
        "paragraphs",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column(
            "article_version_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("article_versions.id"),
            nullable=False,
        ),
        sa.Column("paragraph_id", sa.String(length=64), nullable=False),
        sa.Column("ordinal", sa.Integer(), nullable=False),
        sa.Column("content_md", sa.Text(), nullable=False),
        sa.UniqueConstraint("article_version_id", "ordinal"),
        sa.UniqueConstraint("article_version_id", "paragraph_id"),
    )

    op.create_table(
        "paragraph_citations",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column(
            "paragraph_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("paragraphs.id"),
            nullable=False,
        ),
        sa.Column("source_type", citation_source, nullable=False),
        sa.Column("material_chunk_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("web_source_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("quote_text", sa.Text(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.CheckConstraint(
            "(material_chunk_id IS NOT NULL) <> (web_source_id IS NOT NULL)",
            name="ck_paragraph_citations_one_source",
        ),
    )

    op.create_table(
        "reflection_rounds",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column(
            "run_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("task_runs.id"),
            nullable=False,
        ),
        sa.Column("round_index", sa.Integer(), nullable=False),
        sa.Column("article_version_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("issues", postgresql.JSONB(astext_type=sa.Text()), nullable=False, server_default=sa.text("'[]'")),
        sa.Column("suggestions", postgresql.JSONB(astext_type=sa.Text()), nullable=False, server_default=sa.text("'[]'")),
        sa.Column("rewrite_summary", sa.Text(), nullable=True),
        sa.Column("ai_score", sa.Integer(), nullable=True),
        sa.Column("reflection_summary", sa.Text(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
    )

    op.create_table(
        "reviews",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column(
            "article_version_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("article_versions.id"),
            nullable=False,
        ),
        sa.Column("reviewer_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("score", sa.Integer(), nullable=False),
        sa.Column("comment", sa.Text(), nullable=True),
        sa.Column("rating_detail", postgresql.JSONB(astext_type=sa.Text()), nullable=False, server_default=sa.text("'{}'")),
        sa.Column("decision", review_decision, nullable=False),
        sa.Column("rework_suggestion", sa.Text(), nullable=True),
        sa.Column("requested_reflection_rounds", sa.Integer(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.CheckConstraint("score >= 0 AND score <= 100", name="ck_reviews_score_range"),
    )

    op.create_table(
        "usage_metrics",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column(
            "run_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("task_runs.id"),
            nullable=False,
        ),
        sa.Column("provider_name", sa.String(length=120), nullable=False),
        sa.Column("model_name", sa.String(length=120), nullable=False),
        sa.Column("prompt_tokens", sa.Integer(), nullable=False),
        sa.Column("completion_tokens", sa.Integer(), nullable=False),
        sa.Column("total_tokens", sa.Integer(), nullable=False),
        sa.Column("elapsed_ms", sa.Integer(), nullable=False),
        sa.Column("extra_json", postgresql.JSONB(astext_type=sa.Text()), nullable=False, server_default=sa.text("'{}'")),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
    )

    op.create_table(
        "task_events",
        sa.Column("sequence", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column(
            "task_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("article_tasks.id"),
            nullable=False,
        ),
        sa.Column("run_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("type", sa.String(length=64), nullable=False),
        sa.Column("payload_json", postgresql.JSONB(astext_type=sa.Text()), nullable=False, server_default=sa.text("'{}'")),
        sa.Column("occurred_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
    )
    op.create_index("ix_task_events_task_id_seq", "task_events", ["task_id", "sequence"])


def downgrade() -> None:
    op.drop_index("ix_task_events_task_id_seq", table_name="task_events")
    op.drop_table("task_events")
    op.drop_table("usage_metrics")
    op.drop_table("reviews")
    op.drop_table("reflection_rounds")
    op.drop_table("paragraph_citations")
    op.drop_table("paragraphs")
    op.drop_table("article_versions")
    op.drop_table("task_runs")
    op.drop_table("article_tasks")
    op.drop_table("llm_provider_configs")
    op.drop_table("web_sources")
    op.execute("DROP INDEX IF EXISTS ix_material_embeddings_hnsw")
    op.drop_table("material_embeddings")
    op.drop_table("material_chunks")
    op.drop_table("materials")
    op.drop_table("directories")
    op.drop_table("style_optimization_proposals")
    op.drop_table("style_versions")
    op.drop_table("writing_styles")
    op.drop_table("system_config")
    for name in (
        "task_status",
        "task_run_status",
        "article_version_status",
        "citation_source_type",
        "review_decision",
        "style_source",
        "proposal_status",
        "material_type",
        "material_status",
        "llm_preset",
    ):
        op.execute(f"DROP TYPE IF EXISTS {name}")
