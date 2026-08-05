"""SQLModel registry for CraftInk.

Persistence mirrors the domain entities declared in `app/domain/`.
All model classes inherit from `SQLModel` + `table=True`, which is required so
that `SQLModel.metadata` is populated and Alembic can autogenerate migrations.

> Note: keep imports explicit (every model) even when not used at runtime —
> Alembic needs them registered.

NOTE: We intentionally do NOT use `from __future__ import annotations` here.
SQLModel + Pydantic rely on evaluating type hints eagerly to map Python types
to SQLAlchemy column types. PEP 563 lazy strings break that resolution and
surface as `MappedAnnotationError: Could not interpret annotation Optional[str]`.
"""
import uuid
from datetime import datetime, timezone
from typing import Optional

from pgvector.sqlalchemy import Vector
from sqlalchemy import (
    JSON,
    BigInteger,
    Boolean,
    Column,
    DateTime,
    Enum as SAEnum,
    ForeignKey,
    Integer,
    String,
    Text,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlmodel import Field, Relationship, SQLModel


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


# =====================================================================
# System config (D-10) — admin-tunable runtime thresholds
# =====================================================================


class SystemConfig(SQLModel, table=True):
    __tablename__ = "system_config"

    key: str = Field(primary_key=True)
    value_json: dict = Field(sa_column=Column(JSON().with_variant(JSONB(), "postgresql"), nullable=False))
    description: Optional[str] = Field(default=None, sa_column=Column(Text))
    updated_at: datetime = Field(
        default_factory=_utc_now,
        sa_column=Column(DateTime(timezone=True), server_default=func.now()),
    )


# =====================================================================
# Writing style (US2)
#
# 2026-07-29 reversal: a style is now a *group* with 1..N version rows.
# ``WritingStyleORM`` holds metadata + the ``current_version_id`` pointer to
# the version whose ``description`` the drafting pipeline reads.
# ``WritingStyleVersionORM`` is the 1..N child table; each version carries
# its own ``description`` + ``source`` (MANUAL/AI/EXTRACTED) +
# ``version_label`` (optional human tag).
#
# Why the split? The 2026-07-24 deversion collapsed versions because the
# then-existing dual-source-of-truth bug had ``UpdateStyleHandler`` writing
# ``WritingStyle.description`` while the drafter read
# ``StyleVersion.description`` — edits never reached the LLM. The new design
# eliminates that bug *structurally*: ``article_tasks.style_version_id``
# points directly at the version row the drafter reads, so there is no
# second description field to drift out of sync. Manual edits through
# ``PATCH /styles/{id}`` now create a new MANUAL version rather than
# overwriting in place, giving users version history for free.
#
# ``current_version_id`` deliberately has NO DB-level FK constraint: the
# integrity is enforced at the application layer (the version-create and
# set-current handlers verify membership in one statement with a guarded
# UPDATE), and a circular FK with CASCADE here would be a footgun for
# cascade ordering during style deletion.
# =====================================================================


class WritingStyleORM(SQLModel, table=True):
    __tablename__ = "writing_styles"

    id: uuid.UUID = Field(
        default_factory=uuid.uuid4,
        sa_column=Column(UUID(as_uuid=True), primary_key=True),
    )
    name: str = Field(sa_column=Column(String(120), nullable=False))
    owner_id: uuid.UUID = Field(
        sa_column=Column(UUID(as_uuid=True), nullable=False, index=True)
    )
    # Pointer to the version whose description the drafting pipeline reads.
    # No DB-level FK (see module docstring); application-layer validated.
    current_version_id: Optional[uuid.UUID] = Field(
        default=None, sa_column=Column(UUID(as_uuid=True), nullable=True, index=True)
    )
    created_at: datetime = Field(
        default_factory=_utc_now,
        sa_column=Column(DateTime(timezone=True), server_default=func.now()),
    )
    updated_at: datetime = Field(
        default_factory=_utc_now,
        sa_column=Column(DateTime(timezone=True), server_default=func.now()),
    )


class WritingStyleVersionORM(SQLModel, table=True):
    """A single version of a WritingStyle's description.

    Created on style-create (MANUAL) or via the AI Optimize flow (AI) or
    via the extract-style-from-materials flow (EXTRACTED). One row per
    candidate; the parent ``WritingStyleORM.current_version_id`` decides
    which one the drafter reads.

    ON DELETE CASCADE on ``writing_style_id`` so deleting the whole style
    removes its version history (the user already accepted that via
    DeleteStyleHandler's task-reference guard at the application layer).
    """

    __tablename__ = "writing_style_versions"

    id: uuid.UUID = Field(
        default_factory=uuid.uuid4,
        sa_column=Column(UUID(as_uuid=True), primary_key=True),
    )
    writing_style_id: uuid.UUID = Field(
        sa_column=Column(
            UUID(as_uuid=True),
            ForeignKey("writing_styles.id", ondelete="CASCADE"),
            nullable=False,
        )
    )
    description: str = Field(sa_column=Column(Text, nullable=False))
    # VARCHAR(20) + CHECK rather than PG ENUM — autogenerate can't detect
    # orphan ENUM types, and migration 0010 had to hand-write
    # ``DROP TYPE IF EXISTS style_source`` for the same reason. VARCHAR
    # sidesteps that trap.
    source: str = Field(
        default="MANUAL",
        sa_column=Column(
            String(20),
            nullable=False,
            server_default=text("'MANUAL'"),
        ),
    )
    version_label: Optional[str] = Field(default=None, sa_column=Column(String(40)))
    created_at: datetime = Field(
        default_factory=_utc_now,
        sa_column=Column(DateTime(timezone=True), server_default=func.now()),
    )
    created_by: Optional[uuid.UUID] = Field(
        default=None, sa_column=Column(UUID(as_uuid=True), nullable=True)
    )



# =====================================================================
# Knowledge base (US3)
# =====================================================================


class DirectoryORM(SQLModel, table=True):
    __tablename__ = "directories"

    id: uuid.UUID = Field(
        default_factory=uuid.uuid4,
        sa_column=Column(UUID(as_uuid=True), primary_key=True),
    )
    name: str = Field(sa_column=Column(String(120), nullable=False))
    parent_id: Optional[uuid.UUID] = Field(
        default=None,
        sa_column=Column(UUID(as_uuid=True), ForeignKey("directories.id"), nullable=True),
    )
    path: str = Field(sa_column=Column(String(1024), nullable=False))
    created_at: datetime = Field(
        default_factory=_utc_now,
        sa_column=Column(DateTime(timezone=True), server_default=func.now()),
    )


class MaterialORM(SQLModel, table=True):
    __tablename__ = "materials"

    id: uuid.UUID = Field(
        default_factory=uuid.uuid4,
        sa_column=Column(UUID(as_uuid=True), primary_key=True),
    )
    name: str = Field(sa_column=Column(String(255), nullable=False))
    material_type: str = Field(
        sa_column=Column(
            SAEnum("MARKDOWN", "WEB", "PROJECT", name="material_type"),
            nullable=False,
        )
    )
    directory_id: Optional[uuid.UUID] = Field(
        default=None,
        sa_column=Column(UUID(as_uuid=True), ForeignKey("directories.id"), nullable=True),
    )
    status: str = Field(
        default="IMPORTING",
        sa_column=Column(
            SAEnum("IMPORTING", "READY", "FAILED", "ARCHIVED", name="material_status"),
            nullable=False,
            index=True,
        ),
    )
    import_error: Optional[dict] = Field(default=None, sa_column=Column(JSON().with_variant(JSONB(), "postgresql")))
    retry_count: int = Field(default=0, sa_column=Column(Integer, nullable=False, default=0))
    source_task_id: Optional[uuid.UUID] = Field(
        default=None, sa_column=Column(UUID(as_uuid=True), nullable=True)
    )
    tags: list[str] = Field(default_factory=list, sa_column=Column(JSON().with_variant(JSONB(), "postgresql"), nullable=False, default=list))
    payload_cache: Optional[dict] = Field(default=None, sa_column=Column(JSON().with_variant(JSONB(), "postgresql"), nullable=True))
    created_at: datetime = Field(
        default_factory=_utc_now,
        sa_column=Column(DateTime(timezone=True), server_default=func.now()),
    )
    updated_at: datetime = Field(
        default_factory=_utc_now,
        sa_column=Column(DateTime(timezone=True), server_default=func.now()),
    )


class MaterialChunkORM(SQLModel, table=True):
    __tablename__ = "material_chunks"
    __table_args__ = (UniqueConstraint("material_id", "ordinal"),)

    id: uuid.UUID = Field(
        default_factory=uuid.uuid4,
        sa_column=Column(UUID(as_uuid=True), primary_key=True),
    )
    material_id: uuid.UUID = Field(
        sa_column=Column(UUID(as_uuid=True), ForeignKey("materials.id"), nullable=False)
    )
    ordinal: int = Field(sa_column=Column(Integer, nullable=False))
    content_md: str = Field(sa_column=Column(Text, nullable=False))
    token_count: int = Field(sa_column=Column(Integer, nullable=False, default=0))
    chunk_metadata: dict = Field(
        default_factory=dict,
        sa_column=Column(
            "chunk_metadata",
            JSON().with_variant(JSONB(), "postgresql"),
            nullable=False,
            server_default=text("'{}'"),
        ),
    )
    created_at: datetime = Field(
        default_factory=_utc_now,
        sa_column=Column(DateTime(timezone=True), server_default=func.now()),
    )


class MaterialEmbeddingORM(SQLModel, table=True):
    __tablename__ = "material_embeddings"
    __table_args__ = (UniqueConstraint("chunk_id",),)

    id: uuid.UUID = Field(
        default_factory=uuid.uuid4,
        sa_column=Column(UUID(as_uuid=True), primary_key=True),
    )
    chunk_id: uuid.UUID = Field(
        sa_column=Column(
            UUID(as_uuid=True),
            ForeignKey("material_chunks.id", ondelete="CASCADE"),
            nullable=False,
        )
    )
    embedding_v1024: list[float] = Field(
        sa_column=Column(Vector(1024), nullable=False),
    )
    model_name: str = Field(sa_column=Column(String(120), nullable=False))
    created_at: datetime = Field(
        default_factory=_utc_now,
        sa_column=Column(DateTime(timezone=True), server_default=func.now()),
    )


class WordDictionaryORM(SQLModel, table=True):
    """jieba BM25 word dictionary (see docs/knowledge-base-rag-tech-selection.md §4.3.4).

    One row per unique token seen across the corpus. ``df`` is the chunk
    cardinality (number of chunks containing the word) — maintained by
    application code in ``KnowledgeRepository.add_bm25_terms`` /
    ``delete_chunks_for_material`` (see §4.3.5 — explicit transaction-time
    updates, NOT lazy COUNT() at query time). Created in migration 0026.
    """

    __tablename__ = "word_dictionary"

    word_id: int = Field(
        sa_column=Column(
            Integer().with_variant(BigInteger(), "postgresql"),
            primary_key=True,
            autoincrement=True,
        ),
    )
    word_text: str = Field(sa_column=Column(Text, nullable=False, unique=True))
    df: int = Field(sa_column=Column(Integer, nullable=False, server_default=text("0")))
    created_at: datetime = Field(
        default_factory=_utc_now,
        sa_column=Column(DateTime(timezone=True), server_default=func.now()),
    )


class BM25TermORM(SQLModel, table=True):
    """jieba BM25 inverted index (see docs/knowledge-base-rag-tech-selection.md §4.3.4).

    One row per (word_id, chunk_id) pair with the term frequency in that
    chunk. Composite PK enforces uniqueness. Foreign keys cascade so
    deleting a chunk or a word cleans up the index automatically. Created
    in migration 0026.
    """

    __tablename__ = "bm25_terms"

    word_id: int = Field(
        sa_column=Column(
            Integer().with_variant(BigInteger(), "postgresql"),
            ForeignKey("word_dictionary.word_id", ondelete="CASCADE"),
            primary_key=True,
        ),
    )
    chunk_id: uuid.UUID = Field(
        sa_column=Column(UUID(as_uuid=True), ForeignKey("material_chunks.id", ondelete="CASCADE"), primary_key=True),
    )
    tf: int = Field(sa_column=Column(Integer, nullable=False))


class WebSourceORM(SQLModel, table=True):
    __tablename__ = "web_sources"

    id: uuid.UUID = Field(
        default_factory=uuid.uuid4,
        sa_column=Column(UUID(as_uuid=True), primary_key=True),
    )
    source_url: str = Field(sa_column=Column(Text, nullable=False))
    fetched_at: datetime = Field(
        default_factory=_utc_now,
        sa_column=Column(DateTime(timezone=True), server_default=func.now()),
    )
    archived_html_path: Optional[str] = Field(default=None, sa_column=Column(String(1024)))
    archive_hash: Optional[str] = Field(default=None, sa_column=Column(String(128)))


# =====================================================================
# LLM provider (US6)
# =====================================================================


class LlmProviderConfigORM(SQLModel, table=True):
    __tablename__ = "llm_provider_configs"
    __table_args__ = (UniqueConstraint("display_name"),)

    id: uuid.UUID = Field(
        default_factory=uuid.uuid4,
        sa_column=Column(UUID(as_uuid=True), primary_key=True),
    )
    display_name: str = Field(sa_column=Column(String(120), nullable=False))
    preset_key: Optional[str] = Field(
        default=None,
        sa_column=Column(
            SAEnum("MINIMAX", "GLM", "CUSTOM", name="llm_preset"),
            nullable=True,
        ),
    )
    modality: str = Field(
        default="TEXT",  # TEXT / IMAGE / VIDEO / AUDIO — 一模态一配置
        sa_column=Column(String(16), nullable=False, default="TEXT"),
    )
    base_url: str = Field(sa_column=Column(String(512), nullable=False))
    api_key_ciphertext: str = Field(sa_column=Column(Text, nullable=False))
    model_name: str = Field(sa_column=Column(String(120), nullable=False))
    # Same-modality model names this config serves (e.g. ["image-01"]).
    # ``model_name`` above is the default. See migration 0023 (一模态一配置).
    models: list = Field(
        default_factory=list,
        sa_column=Column(
            JSON().with_variant(JSONB(), "postgresql"),
            nullable=False,
            default=list,
        ),
    )
    # Modality-specific config JSON. TEXT: {temperature, max_tokens,
    # thinking_enabled, timeout_seconds}; IMAGE: {aspect_ratio, response_format,
    # n}; VIDEO/AUDIO: {}. See migration 0023.
    settings: dict = Field(
        default_factory=dict,
        sa_column=Column(
            JSON().with_variant(JSONB(), "postgresql"),
            nullable=False,
            default=dict,
        ),
    )
    allow_private_network: bool = Field(default=False, sa_column=Column(Boolean, nullable=False))
    is_active: bool = Field(default=True, sa_column=Column(Boolean, nullable=False))
    last_connected_at: Optional[datetime] = Field(
        default=None, sa_column=Column(DateTime(timezone=True), nullable=True)
    )
    created_at: datetime = Field(
        default_factory=_utc_now,
        sa_column=Column(DateTime(timezone=True), server_default=func.now()),
    )
    updated_at: datetime = Field(
        default_factory=_utc_now,
        sa_column=Column(DateTime(timezone=True), server_default=func.now()),
    )


class WebSearchProviderConfigORM(SQLModel, table=True):
    """Web search provider configs (Bocha / Tavily / CUSTOM).

    Mirrors ``LlmProviderConfigORM`` + ``count_default`` / ``timeout_seconds``
    / ``freshness`` / ``priority``. ``priority`` (0 = default) drives the
    WebSearchOrchestrator failover order. ``preset_key`` is stored as String
    (not a PG ENUM) so adding a new provider preset later is a code-only
    change — no ALTER TYPE; legality is enforced at the domain layer + API
    schema.
    """

    __tablename__ = "web_search_provider_configs"
    __table_args__ = (UniqueConstraint("display_name"),)

    id: uuid.UUID = Field(
        default_factory=uuid.uuid4,
        sa_column=Column(UUID(as_uuid=True), primary_key=True),
    )
    display_name: str = Field(sa_column=Column(String(120), nullable=False))
    preset_key: Optional[str] = Field(
        default=None,
        sa_column=Column(String(32), nullable=True),
    )
    base_url: str = Field(sa_column=Column(String(512), nullable=False))
    api_key_ciphertext: str = Field(sa_column=Column(Text, nullable=False))
    count_default: int = Field(default=8, sa_column=Column(Integer, nullable=False))
    timeout_seconds: int = Field(default=30, sa_column=Column(Integer, nullable=False))
    freshness: Optional[str] = Field(
        default=None,
        sa_column=Column(String(32), nullable=True),
    )
    is_active: bool = Field(default=True, sa_column=Column(Boolean, nullable=False))
    priority: int = Field(default=0, sa_column=Column(Integer, nullable=False))
    last_connected_at: Optional[datetime] = Field(
        default=None, sa_column=Column(DateTime(timezone=True), nullable=True)
    )
    created_at: datetime = Field(
        default_factory=_utc_now,
        sa_column=Column(DateTime(timezone=True), server_default=func.now()),
    )
    updated_at: datetime = Field(
        default_factory=_utc_now,
        sa_column=Column(DateTime(timezone=True), server_default=func.now()),
    )


class PlatformCredentialORM(SQLModel, table=True):
    """Platform publish credentials (首发: 微信公众号; 预留知乎/小红书).

    Mirrors ``WebSearchProviderConfigORM``. ``app_secret`` is AES-GCM
    encrypted via :class:`ApiKeyCipher` (``access_token`` is NOT stored here
    — short-lived, cached in Redis TTL, see design §4.4). ``platform`` is
    String (not PG ENUM) so adding a platform is a code-only change — no
    ALTER TYPE; mirrors ``preset_key``.
    """

    __tablename__ = "platform_credentials"
    __table_args__ = (UniqueConstraint("platform", "app_id"),)

    id: uuid.UUID = Field(
        default_factory=uuid.uuid4,
        sa_column=Column(UUID(as_uuid=True), primary_key=True),
    )
    platform: str = Field(sa_column=Column(String(32), nullable=False))
    app_id: str = Field(sa_column=Column(String(128), nullable=False))
    app_secret_ciphertext: str = Field(sa_column=Column(Text, nullable=False))
    is_active: bool = Field(default=True, sa_column=Column(Boolean, nullable=False))
    created_at: datetime = Field(
        default_factory=_utc_now,
        sa_column=Column(DateTime(timezone=True), server_default=func.now()),
    )
    updated_at: datetime = Field(
        default_factory=_utc_now,
        sa_column=Column(DateTime(timezone=True), server_default=func.now()),
    )


class PublishJobORM(SQLModel, table=True):
    """PublishJob (方案 A, 独立发布任务, 不侵入 ArticleTask 状态机). design §5.1.

    ``article_version_id`` / ``task_id`` 存纯 UUID (不加 FK, 解耦版本表迁移);
    ``task_id`` 冗余让进度事件挂 task WS 流。``beautify_annotations`` 用 JSON
    (跨 sqlite/pg; Phase 4 LLM 美化标注)。

    三阶段子状态 (2026-08-01 扩展):
      preprocess: mermaid→PNG (可扩展封面生成等)
      render:     MD → HTML (主题渲染 + LLM 美化)
      publish:    推平台
    每阶段独立 PENDING/RUNNING/SUCCESS/FAILED; 顶层 ``status`` 由子状态派生。
    老 job (子状态全 NULL) 由 domain 层视为 PENDING。
    """

    __tablename__ = "publish_jobs"

    id: uuid.UUID = Field(
        default_factory=uuid.uuid4,
        sa_column=Column(UUID(as_uuid=True), primary_key=True),
    )
    article_version_id: uuid.UUID = Field(sa_column=Column(UUID(as_uuid=True), nullable=False))
    task_id: uuid.UUID = Field(sa_column=Column(UUID(as_uuid=True), nullable=False))
    platform: str = Field(default="wechat", sa_column=Column(String(32), nullable=False))
    theme_id: str = Field(default="moyu-green", sa_column=Column(String(64), nullable=False))
    # 顶层 status: PENDING/RUNNING/AWAITING_CONFIRM/PUBLISHED/FAILED (domain 派生)
    status: str = Field(default="PENDING", sa_column=Column(String(32), nullable=False))
    prepared_markdown: Optional[str] = Field(default=None, sa_column=Column(Text, nullable=True))
    preview_html: Optional[str] = Field(default=None, sa_column=Column(Text, nullable=True))
    beautify_annotations: Optional[dict] = Field(default=None, sa_column=Column(JSON, nullable=True))
    cover_src: Optional[str] = Field(default=None, sa_column=Column(Text, nullable=True))
    media_id: Optional[str] = Field(default=None, sa_column=Column(String(128), nullable=True))
    error_code: Optional[str] = Field(default=None, sa_column=Column(String(64), nullable=True))
    error_message: Optional[str] = Field(default=None, sa_column=Column(Text, nullable=True))
    celery_task_id: Optional[str] = Field(default=None, sa_column=Column(String(64), nullable=True))
    started_at: Optional[datetime] = Field(default=None, sa_column=Column(DateTime(timezone=True), nullable=True))
    finished_at: Optional[datetime] = Field(default=None, sa_column=Column(DateTime(timezone=True), nullable=True))
    created_at: datetime = Field(
        default_factory=_utc_now,
        sa_column=Column(DateTime(timezone=True), server_default=func.now()),
    )
    updated_at: datetime = Field(
        default_factory=_utc_now,
        sa_column=Column(DateTime(timezone=True), server_default=func.now()),
    )

    # ---- preprocess 子阶段字段 (2026-08-01 加) ----
    preprocess_status: str = Field(
        default="PENDING",
        sa_column=Column(String(16), nullable=False, server_default=text("'PENDING'")),
    )
    preprocess_started_at: Optional[datetime] = Field(
        default=None, sa_column=Column(DateTime(timezone=True), nullable=True)
    )
    preprocess_finished_at: Optional[datetime] = Field(
        default=None, sa_column=Column(DateTime(timezone=True), nullable=True)
    )
    preprocess_images_count: int = Field(
        default=0, sa_column=Column(Integer, nullable=False, server_default=text("0"))
    )
    preprocess_images_failed: int = Field(
        default=0, sa_column=Column(Integer, nullable=False, server_default=text("0"))
    )
    preprocess_errors: list = Field(
        default_factory=list,
        sa_column=Column(
            JSON().with_variant(JSONB(), "postgresql"),
            nullable=False,
            server_default=text("'[]'"),
        ),
    )
    preprocess_output_dir: Optional[str] = Field(
        default=None, sa_column=Column(String(512), nullable=True)
    )
    preprocess_error_code: Optional[str] = Field(
        default=None, sa_column=Column(String(64), nullable=True)
    )
    preprocess_error_message: Optional[str] = Field(
        default=None, sa_column=Column(Text, nullable=True)
    )

    # ---- render 子阶段字段 (theme_id/preview_html/prepared_markdown/beautify_annotations 复用老字段) ----
    render_status: str = Field(
        default="PENDING",
        sa_column=Column(String(16), nullable=False, server_default=text("'PENDING'")),
    )
    render_started_at: Optional[datetime] = Field(
        default=None, sa_column=Column(DateTime(timezone=True), nullable=True)
    )
    render_finished_at: Optional[datetime] = Field(
        default=None, sa_column=Column(DateTime(timezone=True), nullable=True)
    )
    render_error_code: Optional[str] = Field(
        default=None, sa_column=Column(String(64), nullable=True)
    )
    render_error_message: Optional[str] = Field(
        default=None, sa_column=Column(Text, nullable=True)
    )

    # ---- publish 子阶段字段 (media_id 复用老字段) ----
    publish_status: str = Field(
        default="PENDING",
        sa_column=Column(String(16), nullable=False, server_default=text("'PENDING'")),
    )
    publish_started_at: Optional[datetime] = Field(
        default=None, sa_column=Column(DateTime(timezone=True), nullable=True)
    )
    publish_finished_at: Optional[datetime] = Field(
        default=None, sa_column=Column(DateTime(timezone=True), nullable=True)
    )
    publish_error_code: Optional[str] = Field(
        default=None, sa_column=Column(String(64), nullable=True)
    )
    publish_error_message: Optional[str] = Field(
        default=None, sa_column=Column(Text, nullable=True)
    )


# =====================================================================
# Article / task domain (US1 / US4 / US5 / US7)
# =====================================================================


class ArticleTaskORM(SQLModel, table=True):
    __tablename__ = "article_tasks"

    id: uuid.UUID = Field(
        default_factory=uuid.uuid4,
        sa_column=Column(UUID(as_uuid=True), primary_key=True),
    )
    topic: str = Field(sa_column=Column(String(200), nullable=False))
    status: str = Field(
        default="DRAFT",
        sa_column=Column(
            SAEnum(
                "DRAFT",
                "QUEUED",
                "RUNNING",
                "REFLECTING",
                "WAITING_REVIEW",
                "REWORKING",
                "COMPLETED",
                "FAILED",
                "CANCELLED",
                name="task_status",
            ),
            nullable=False,
            index=True,
        ),
    )
    max_reflection_rounds: int = Field(default=2, sa_column=Column(Integer, nullable=False))
    web_search_enabled: bool = Field(default=False, sa_column=Column(Boolean, nullable=False))
    use_knowledge_base: bool = Field(default=True, sa_column=Column(Boolean, nullable=False))
    selected_material_ids: list[uuid.UUID] = Field(
        default_factory=list, sa_column=Column(JSON().with_variant(JSONB(), "postgresql"), nullable=False, default=list)
    )
    style_version_id: uuid.UUID = Field(
        sa_column=Column(UUID(as_uuid=True), ForeignKey("writing_style_versions.id"), nullable=False)
    )
    # Nullable + ON DELETE SET NULL: deleting a provider must not block on
    # referencing tasks. ``draft_only`` already nulls/missing-tolerates the
    # FK at runtime via its deterministic stand-in fallback. See migration
    # 0005_llm_provider_set_null for the matching schema change.
    llm_provider_config_id: Optional[uuid.UUID] = Field(
        default=None,
        sa_column=Column(
            UUID(as_uuid=True),
            ForeignKey("llm_provider_configs.id", ondelete="SET NULL"),
            nullable=True,
        ),
    )
    score_threshold_pass: int = Field(default=90, sa_column=Column(Integer, nullable=False))
    paragraph_mode: bool = Field(
        default=False,
        sa_column=Column(Boolean, nullable=False, server_default=text("false")),
    )
    # 用户自定义「创作指引」(可选自由文本, <=200 字在 schema 层校验)。填了
    # 则在每个生成环节(草稿/反思/重写)的 system prompt 中拼接, 平行于
    # writing_style 的注入方式。nullable 无 server_default: 空/NULL = 无额外
    # 指引, prompt builder 省略该段; 旧行读回 None → "" 即 no-op。
    writing_guidance: Optional[str] = Field(default=None, sa_column=Column(Text, nullable=True))
    # Phase C / C6 (migration 0029): when True (default, current behaviour)
    # ``seed_retrieve`` full-fetches every selected-material chunk into the
    # first HumanMessage and the retrieval runner returns the no-op note.
    # When False the runner uses ``HybridRetriever`` (dense + BM25 → RRF →
    # BgeReranker) to fetch fresh chunks on demand. Selection doc §6.10.
    full_inject: bool = Field(
        default=True,
        sa_column=Column(Boolean, nullable=False, server_default=text("true")),
    )
    created_by: uuid.UUID = Field(sa_column=Column(UUID(as_uuid=True), nullable=False, index=True))
    created_at: datetime = Field(
        default_factory=_utc_now,
        sa_column=Column(DateTime(timezone=True), server_default=func.now()),
    )
    updated_at: datetime = Field(
        default_factory=_utc_now,
        sa_column=Column(DateTime(timezone=True), server_default=func.now()),
    )


class TaskRunORM(SQLModel, table=True):
    __tablename__ = "task_runs"
    __table_args__ = (UniqueConstraint("task_id", "run_index"),)

    id: uuid.UUID = Field(
        default_factory=uuid.uuid4,
        sa_column=Column(UUID(as_uuid=True), primary_key=True),
    )
    task_id: uuid.UUID = Field(
        sa_column=Column(UUID(as_uuid=True), ForeignKey("article_tasks.id"), nullable=False)
    )
    run_index: int = Field(sa_column=Column(Integer, nullable=False))
    status: str = Field(
        default="QUEUED",
        sa_column=Column(
            SAEnum("QUEUED", "RUNNING", "COMPLETED", "FAILED", "CANCELLED", name="task_run_status"),
            nullable=False,
        ),
    )
    started_at: Optional[datetime] = Field(
        default=None, sa_column=Column(DateTime(timezone=True), nullable=True)
    )
    finished_at: Optional[datetime] = Field(
        default=None, sa_column=Column(DateTime(timezone=True), nullable=True)
    )
    usage_metrics_id: Optional[uuid.UUID] = Field(
        default=None, sa_column=Column(UUID(as_uuid=True), nullable=True)
    )
    ai_review_id: Optional[uuid.UUID] = Field(
        default=None, sa_column=Column(UUID(as_uuid=True), nullable=True)
    )
    error_code: Optional[str] = Field(default=None, sa_column=Column(String(64)))
    error_message: Optional[str] = Field(default=None, sa_column=Column(Text))
    celery_task_id: Optional[str] = Field(
        default=None,
        sa_column=Column(String(64), nullable=True),
        description="Celery task identifier (Celery `request.id`) for the in-flight worker driving this run.",
    )
    created_at: datetime = Field(
        default_factory=_utc_now,
        sa_column=Column(DateTime(timezone=True), server_default=func.now()),
    )


class ArticleVersionORM(SQLModel, table=True):
    __tablename__ = "article_versions"

    id: uuid.UUID = Field(
        default_factory=uuid.uuid4,
        sa_column=Column(UUID(as_uuid=True), primary_key=True),
    )
    run_id: uuid.UUID = Field(
        sa_column=Column(UUID(as_uuid=True), ForeignKey("task_runs.id"), nullable=False)
    )
    task_id: uuid.UUID = Field(
        sa_column=Column(UUID(as_uuid=True), ForeignKey("article_tasks.id"), nullable=False)
    )
    version_index: int = Field(sa_column=Column(Integer, nullable=False))
    title: str = Field(default="", sa_column=Column(String(512), nullable=False))
    status: str = Field(
        default="DRAFT",
        sa_column=Column(
            SAEnum("DRAFT", "WAITING_REVIEW", "COMPLETED", "DISCARDED", name="article_version_status"),
            nullable=False,
        ),
    )
    snapshot_diff_summary: dict = Field(
        default_factory=dict, sa_column=Column(JSON().with_variant(JSONB(), "postgresql"), nullable=False)
    )
    created_at: datetime = Field(
        default_factory=_utc_now,
        sa_column=Column(DateTime(timezone=True), server_default=func.now()),
    )


class ParagraphORM(SQLModel, table=True):
    __tablename__ = "paragraphs"
    __table_args__ = (
        UniqueConstraint("article_version_id", "ordinal"),
        UniqueConstraint("article_version_id", "paragraph_id"),
    )

    id: uuid.UUID = Field(
        default_factory=uuid.uuid4,
        sa_column=Column(UUID(as_uuid=True), primary_key=True),
    )
    article_version_id: uuid.UUID = Field(
        sa_column=Column(UUID(as_uuid=True), ForeignKey("article_versions.id"), nullable=False)
    )
    paragraph_id: str = Field(sa_column=Column(String(64), nullable=False))
    ordinal: int = Field(sa_column=Column(Integer, nullable=False))
    content_md: str = Field(sa_column=Column(Text, nullable=False))


class ReflectionRoundORM(SQLModel, table=True):
    __tablename__ = "reflection_rounds"

    id: uuid.UUID = Field(
        default_factory=uuid.uuid4,
        sa_column=Column(UUID(as_uuid=True), primary_key=True),
    )
    run_id: uuid.UUID = Field(
        sa_column=Column(UUID(as_uuid=True), ForeignKey("task_runs.id"), nullable=False)
    )
    round_index: int = Field(sa_column=Column(Integer, nullable=False))
    article_version_id: Optional[uuid.UUID] = Field(
        default=None, sa_column=Column(UUID(as_uuid=True), nullable=True)
    )
    issues: list[str] = Field(default_factory=list, sa_column=Column(JSON().with_variant(JSONB(), "postgresql"), nullable=False))
    suggestions: list[str] = Field(default_factory=list, sa_column=Column(JSON().with_variant(JSONB(), "postgresql"), nullable=False))
    rewrite_summary: Optional[str] = Field(default=None, sa_column=Column(Text))
    ai_score: Optional[int] = Field(default=None, sa_column=Column(Integer, nullable=True))
    needs_optimization: bool = Field(
        default=True,
        sa_column=Column(Boolean, nullable=False, server_default=text("true")),
    )
    reflection_summary: Optional[str] = Field(default=None, sa_column=Column(Text))
    created_at: datetime = Field(
        default_factory=_utc_now,
        sa_column=Column(DateTime(timezone=True), server_default=func.now()),
    )


class ReviewORM(SQLModel, table=True):
    __tablename__ = "reviews"

    id: uuid.UUID = Field(
        default_factory=uuid.uuid4,
        sa_column=Column(UUID(as_uuid=True), primary_key=True),
    )
    article_version_id: uuid.UUID = Field(
        sa_column=Column(UUID(as_uuid=True), ForeignKey("article_versions.id"), nullable=False)
    )
    reviewer_id: uuid.UUID = Field(sa_column=Column(UUID(as_uuid=True), nullable=False))
    score: int = Field(sa_column=Column(Integer, nullable=False))
    comment: Optional[str] = Field(default=None, sa_column=Column(Text))
    rating_detail: dict = Field(default_factory=dict, sa_column=Column(JSON().with_variant(JSONB(), "postgresql"), nullable=False))
    decision: str = Field(
        sa_column=Column(
            SAEnum("APPROVE", "REQUEST_REWORK", name="review_decision"),
            nullable=False,
        )
    )
    rework_suggestion: Optional[str] = Field(default=None, sa_column=Column(Text))
    requested_reflection_rounds: Optional[int] = Field(
        default=None, sa_column=Column(Integer, nullable=True)
    )
    created_at: datetime = Field(
        default_factory=_utc_now,
        sa_column=Column(DateTime(timezone=True), server_default=func.now()),
    )


class StyleEvolutionProposalORM(SQLModel, table=True):
    """One style-evolution diagnosis + its human verdict (self-evolving style).

    Doubles as the style's evolution memory: future diagnoses read a style's
    recent decided rows via ``recent_for_style`` so the LLM avoids re-
    suggesting rejected directions. See ``docs/style-self-evolution-design.md``.

    ``root_cause=STYLE`` rows carry ``proposed_version_id`` → a dormant
    ``source='AI'`` ``WritingStyleVersionORM``; ``NON_STYLE`` / ``PARSE_FAILED``
    carry NULL. No FK on ``proposed_version_id`` — REJECT deletes the candidate
    (§7) and a FK would block that. ``triggered_by_*`` are audit snapshots
    (no FK) so memory survives source-row changes.
    """

    __tablename__ = "style_evolution_proposals"

    id: uuid.UUID = Field(
        default_factory=uuid.uuid4,
        sa_column=Column(UUID(as_uuid=True), primary_key=True),
    )
    style_id: uuid.UUID = Field(
        sa_column=Column(
            UUID(as_uuid=True),
            ForeignKey("writing_styles.id", ondelete="CASCADE"),
            nullable=False,
            index=True,
        )
    )
    # Audit snapshots — no FK (see class docstring).
    triggered_by_task_id: uuid.UUID = Field(
        sa_column=Column(UUID(as_uuid=True), nullable=False)
    )
    triggered_by_review_id: uuid.UUID = Field(
        sa_column=Column(UUID(as_uuid=True), nullable=False)
    )
    triggered_by_version_id: uuid.UUID = Field(
        sa_column=Column(UUID(as_uuid=True), nullable=False)
    )
    triggered_paragraph_ids: list[str] = Field(
        default_factory=list,
        sa_column=Column(
            JSON().with_variant(JSONB(), "postgresql"),
            nullable=False,
            default=list,
        ),
    )
    root_cause: str = Field(
        default="NON_STYLE",
        sa_column=Column(
            String(20),
            nullable=False,
            server_default=text("'NON_STYLE'"),
        ),
    )
    diagnosis_report: str = Field(
        default="",
        sa_column=Column(Text, nullable=False, server_default=text("''")),
    )
    # No DB FK — REJECT deletes the candidate (§7).
    proposed_version_id: Optional[uuid.UUID] = Field(
        default=None, sa_column=Column(UUID(as_uuid=True), nullable=True)
    )
    # Audit snapshot of the WritingStyleVersion whose ``description`` was the
    # diagnosis baseline (human-picked in rework modal, or task pin). No FK —
    # survives version deletes. DISTINCT from ``triggered_by_version_id``
    # (the ArticleVersion). Added 2026-07-30 (AC-14). NULL for rows created
    # before this column existed.
    diagnose_base_style_version_id: Optional[uuid.UUID] = Field(
        default=None, sa_column=Column(UUID(as_uuid=True), nullable=True)
    )
    status: str = Field(
        default="PENDING",
        sa_column=Column(
            String(20),
            nullable=False,
            server_default=text("'PENDING'"),
        ),
    )
    decision_note: Optional[str] = Field(default=None, sa_column=Column(Text))
    decided_by: Optional[uuid.UUID] = Field(
        default=None, sa_column=Column(UUID(as_uuid=True), nullable=True)
    )
    decided_at: Optional[datetime] = Field(
        default=None, sa_column=Column(DateTime(timezone=True), nullable=True)
    )
    created_at: datetime = Field(
        default_factory=_utc_now,
        sa_column=Column(DateTime(timezone=True), server_default=func.now()),
    )
    updated_at: datetime = Field(
        default_factory=_utc_now,
        sa_column=Column(DateTime(timezone=True), server_default=func.now()),
    )


class UsageMetricORM(SQLModel, table=True):
    __tablename__ = "usage_metrics"

    id: uuid.UUID = Field(
        default_factory=uuid.uuid4,
        sa_column=Column(UUID(as_uuid=True), primary_key=True),
    )
    run_id: uuid.UUID = Field(
        sa_column=Column(UUID(as_uuid=True), ForeignKey("task_runs.id"), nullable=False)
    )
    provider_name: str = Field(sa_column=Column(String(120), nullable=False))
    model_name: str = Field(sa_column=Column(String(120), nullable=False))
    prompt_tokens: int = Field(sa_column=Column(Integer, nullable=False))
    completion_tokens: int = Field(sa_column=Column(Integer, nullable=False))
    total_tokens: int = Field(sa_column=Column(Integer, nullable=False))
    elapsed_ms: int = Field(sa_column=Column(Integer, nullable=False))
    extra_json: dict = Field(default_factory=dict, sa_column=Column(JSON().with_variant(JSONB(), "postgresql"), nullable=False))
    created_at: datetime = Field(
        default_factory=_utc_now,
        sa_column=Column(DateTime(timezone=True), server_default=func.now()),
    )


class TaskEventORM(SQLModel, table=True):
    """Append-only event stream used for WS replay (GET /v1/tasks/{id}/events?since=...)."""

    __tablename__ = "task_events"

    sequence: int = Field(sa_column=Column(Integer, primary_key=True, autoincrement=True))
    task_id: uuid.UUID = Field(
        sa_column=Column(UUID(as_uuid=True), ForeignKey("article_tasks.id"), nullable=False, index=True)
    )
    run_id: Optional[uuid.UUID] = Field(
        default=None, sa_column=Column(UUID(as_uuid=True), nullable=True)
    )
    type: str = Field(sa_column=Column(String(64), nullable=False))
    payload_json: dict = Field(default_factory=dict, sa_column=Column(JSON().with_variant(JSONB(), "postgresql"), nullable=False))
    occurred_at: datetime = Field(
        default_factory=_utc_now,
        sa_column=Column(DateTime(timezone=True), server_default=func.now()),
    )


class TaskRunStageORM(SQLModel, table=True):
    """Per-actor progress row for a TaskRun (US-refactor 2026-07: refresh-
    resilient stage timeline + CoT inspection).

    One row per actor invocation (DRAFT / REFLECT_n / REWRITE_n / REVIEW).
    ``stage_key`` is the run-scoped business key (e.g. ``"DRAFT"``,
    ``"REFLECT_2"``) and is unique within a run so a node can re-resolve its
    own row across the RUNNING → COMPLETED two-phase write.
    ``reasoning_content`` carries the model's CoT verbatim — no redaction
    (single-user project, user decision 2026-07).
    """

    __tablename__ = "task_run_stages"
    __table_args__ = (UniqueConstraint("run_id", "stage_key"),)

    id: uuid.UUID = Field(
        default_factory=uuid.uuid4,
        sa_column=Column(UUID(as_uuid=True), primary_key=True),
    )
    run_id: uuid.UUID = Field(
        sa_column=Column(
            UUID(as_uuid=True),
            ForeignKey("task_runs.id"),
            nullable=False,
            index=True,
        )
    )
    task_id: uuid.UUID = Field(
        sa_column=Column(
            UUID(as_uuid=True),
            ForeignKey("article_tasks.id"),
            nullable=False,
            index=True,
        )
    )
    stage_key: str = Field(sa_column=Column(String(64), nullable=False))
    stage_type: str = Field(
        sa_column=Column(
            SAEnum(
                "DRAFT",
                "REFLECT",
                "REWRITE",
                "REVIEW",
                name="task_run_stage_type",
            ),
            nullable=False,
        )
    )
    status: str = Field(
        default="RUNNING",
        sa_column=Column(
            SAEnum(
                "RUNNING",
                "COMPLETED",
                "FAILED",
                "SKIPPED",
                name="task_run_stage_status",
            ),
            nullable=False,
        ),
    )
    round_index: Optional[int] = Field(default=None, sa_column=Column(Integer, nullable=True))
    reasoning_content: Optional[str] = Field(default=None, sa_column=Column(Text))
    result_summary: dict = Field(
        default_factory=dict,
        sa_column=Column(JSON().with_variant(JSONB(), "postgresql"), nullable=False, default=dict),
    )
    article_version_id: Optional[uuid.UUID] = Field(
        default=None, sa_column=Column(UUID(as_uuid=True), nullable=True)
    )
    reflection_round_id: Optional[uuid.UUID] = Field(
        default=None, sa_column=Column(UUID(as_uuid=True), nullable=True)
    )
    started_at: Optional[datetime] = Field(
        default=None, sa_column=Column(DateTime(timezone=True), nullable=True)
    )
    finished_at: Optional[datetime] = Field(
        default=None, sa_column=Column(DateTime(timezone=True), nullable=True)
    )
    elapsed_ms: Optional[int] = Field(default=None, sa_column=Column(Integer, nullable=True))
    # Per-stage token usage (输入/输出/合计/缓存命中) — written by
    # finish_stage from the actor's usage dict. Nullable so historical rows
    # (pre-0018) and RUNNING stages stay valid (UI renders token only when
    # total_tokens > 0).
    prompt_tokens: Optional[int] = Field(default=None, sa_column=Column(Integer, nullable=True))
    completion_tokens: Optional[int] = Field(default=None, sa_column=Column(Integer, nullable=True))
    total_tokens: Optional[int] = Field(default=None, sa_column=Column(Integer, nullable=True))
    cached_tokens: Optional[int] = Field(default=None, sa_column=Column(Integer, nullable=True))
    created_at: datetime = Field(
        default_factory=_utc_now,
        sa_column=Column(DateTime(timezone=True), server_default=func.now()),
    )


class ImageStyleORM(SQLModel, table=True):
    """文生图风格模板 (migration 0024). name 唯一; purpose ∈ COVER/BODY/GENERAL."""

    __tablename__ = "image_styles"
    __table_args__ = (UniqueConstraint("name"),)

    id: uuid.UUID = Field(
        default_factory=uuid.uuid4,
        sa_column=Column(UUID(as_uuid=True), primary_key=True),
    )
    name: str = Field(sa_column=Column(String(120), nullable=False))
    purpose: str = Field(sa_column=Column(String(16), nullable=False))  # COVER/BODY/GENERAL
    prompt: str = Field(sa_column=Column(Text, nullable=False))
    aspect_ratio: Optional[str] = Field(
        default=None, sa_column=Column(String(16), nullable=True)
    )
    is_active: bool = Field(default=True, sa_column=Column(Boolean, nullable=False))
    created_at: datetime = Field(
        default_factory=_utc_now,
        sa_column=Column(DateTime(timezone=True), server_default=func.now()),
    )
    updated_at: datetime = Field(
        default_factory=_utc_now,
        sa_column=Column(DateTime(timezone=True), server_default=func.now()),
    )


# All entities registered
__all__ = [
    "SystemConfig",
    "WritingStyleORM",
    "DirectoryORM",
    "MaterialORM",
    "MaterialChunkORM",
    "MaterialEmbeddingORM",
    "WordDictionaryORM",
    "BM25TermORM",
    "WebSourceORM",
    "LlmProviderConfigORM",
    "ArticleTaskORM",
    "TaskRunORM",
    "ArticleVersionORM",
    "ParagraphORM",
    "ReflectionRoundORM",
    "ReviewORM",
    "StyleEvolutionProposalORM",
    "UsageMetricORM",
    "TaskEventORM",
    "TaskRunStageORM",
    "ImageStyleORM",
]
