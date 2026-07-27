# Data Model: CraftInk MVP

**Feature**: `001-craftink-mvp`
**Spec**: [spec.md](spec.md)
**Created**: 2026-07-19

> 本文档定义领域实体、字段、关系与状态机。文档不绑定 ORM 实现，仅描述语义。
> 实现细节约束：见 [research.md](research.md) D-04 / D-05 / D-08。

## 1. 实体总览

```text
ArticleTask ──< TaskRun ──< ArticleVersion ──< Paragraph ──< ParagraphCitation
                │                                  │
                │                                  ├──> MaterialChunk
                │                                  └──> WebSource
                │
                ├──> WritingStyle
                └──> LlmProviderConfig

KnowledgeBase ──< Directory ──< Material ──< MaterialChunk ──< MaterialEmbedding
                                                       │
                                                       └──< MaterialTag

Review ──> ArticleVersion
```

## 2. 实体定义

### 2.1 ArticleTask（文章任务）

| 字段 | 类型 | 说明 |
|------|------|------|
| id | uuid | 主键 |
| topic | string(1-200) | 文章主题 |
| status | enum | 详见 §3 状态机 |
| max_reflection_rounds | int(1-5) | 最大反省轮次，默认 2 |
| web_search_enabled | bool | 是否启用联网搜索 |
| use_knowledge_base | bool | 是否使用知识库 |
| selected_material_ids | uuid[] | 引用的素材 ID 列表 |
| style_id | uuid | 引用的写作文风（可变，编辑后对所有任务即时生效） |
| llm_provider_config_id | uuid | 当时使用的服务商配置（不可变） |
| created_at / updated_at | timestamp | 创建/更新时间 |
| created_by | uuid | 创建者 |

约束：

- 同一任务可生成多个 `TaskRun`（返工场景）。
- `style_id` 引用 `WritingStyle`；文风编辑后对所有引用它的任务（含重跑）即时生效（2026-07 取消快照锁定）。

### 2.2 TaskRun（任务运行）

| 字段 | 类型 | 说明 |
|------|------|------|
| id | uuid | 主键 |
| task_id | uuid | 所属任务 |
| run_index | int | 第几次运行（1, 2, ...） |
| status | enum | RUNNING / COMPLETED / FAILED / CANCELLED |
| started_at / finished_at | timestamp | 起止时间 |
| usage_metrics_id | uuid | Token 用量与耗时 |
| ai_review_id | uuid | AI 自评（可选） |
| error_code / error_message | string | 失败信息 |

约束：

- 返工 = 新建 TaskRun，**不修改**已有 Run。
- `run_index` 在同一任务内严格递增。

### 2.3 ArticleVersion（文章版本）

| 字段 | 类型 | 说明 |
|------|------|------|
| id | uuid | 主键 |
| run_id | uuid | 所属运行 |
| version_index | int | 在该 Run 内的版本（初稿 = 1，重写后递增） |
| title | string | 标题 |
| status | enum | DRAFT / WAITING_REVIEW / COMPLETED / DISCARDED |
| created_at | timestamp | 创建时间 |
| snapshot_diff_summary | jsonb | 与上一版差异摘要 |

### 2.4 Paragraph（段落）

| 字段 | 类型 | 说明 |
|------|------|------|
| id | uuid | 主键 |
| article_version_id | uuid | 所属文章版本 |
| paragraph_id | string | **稳定 ID**（前端锚点 key） |
| ordinal | int | 段落顺序 |
| content_md | text | Markdown 正文 |
| citation_ids | uuid[] | 引用列表 |

约束：

- `paragraph_id` 在生成时由后端分配，重写后保持稳定；前端用其做段落到引用的绑定。

### 2.5 ParagraphCitation（段落引用）

| 字段 | 类型 | 说明 |
|------|------|------|
| id | uuid | 主键 |
| paragraph_id | uuid | 段落 |
| source_type | enum | MATERIAL_CHUNK / WEB_SOURCE |
| material_chunk_id | uuid? | 当 source_type=MATERIAL_CHUNK |
| web_source_id | uuid? | 当 source_type=WEB_SOURCE |
| quote_text | text | 引用文本片段（用于 UI 展示） |
| created_at | timestamp | 创建时间 |

约束：

- 一段可多引用，但至少需 1 条（除非段落被显式标注为非事实段）。

### 2.6 MaterialChunk / MaterialEmbedding / WebSource

| 字段 | 类型 | 说明 |
|------|------|------|
| id | uuid | 主键（MaterialChunk） |
| material_id | uuid | 所属素材 |
| ordinal | int | 在素材内的顺序 |
| content_md | text | 分块 Markdown |
| token_count | int | 分块 Token 数 |
| embedding_id | uuid | 向量引用（pgvector） |
| web_source_id | uuid | WebSource 主键 |
| source_url | text | 原始 URL |
| fetched_at | timestamp | 抓取时间 |
| archived_html_path | string | 抓取快照存储路径（MinIO/OSS） |
| archive_hash | string | 抓取内容 hash（用于重复检测） |

### 2.7 Material / Directory / Tag

| 字段 | 类型 | 说明 |
|------|------|------|
| id | uuid | 主键 |
| name | string | 素材名称 |
| material_type | enum | MARKDOWN / WEB / PROJECT |
| directory_id | uuid | 所属目录 |
| status | enum | IMPORTING / READY / FAILED |
| import_error | jsonb? | 失败信息（错误码、消息、可重试） |
| retry_count | int | 已重试次数 |
| created_at / updated_at | timestamp | |
| tags | string[] | 标签 |

Directory：

| 字段 | 类型 | 说明 |
|------|------|------|
| id | uuid | 主键 |
| name | string | 目录名 |
| parent_id | uuid? | 上级目录（支持树形） |
| path | string | 物化路径（用于快速检索） |

### 2.8 WritingStyle

| 字段 | 类型 | 说明 |
|------|------|------|
| id | uuid | 主键 |
| name | string | 用户命名 |
| description | text | 文风描述（语气、句式、结构、特征），可变 |
| owner_id | uuid | 所有者 |
| created_at / updated_at | timestamp | |

文风为单一可变记录（2026-07 简化）：任务通过 `style_id` 引用，编辑 `description` 后对所有引用它的任务即时生效。不再有版本链（`StyleVersion`）与优化建议（`StyleOptimizationProposal`）。

### 2.9 LlmProviderConfig

| 字段 | 类型 | 说明 |
|------|------|------|
| id | uuid | 主键 |
| display_name | string | 界面显示名 |
| preset_key | enum? | MINIMAX / GLM / CUSTOM |
| base_url | string | OpenAI 兼容 base_url |
| api_key_ciphertext | text | 加密保存的 API Key |
| model_name | string | 模型名 |
| temperature | float(0-2) | 默认 0.7 |
| max_tokens | int | 默认 2048 |
| timeout_seconds | int | 默认 60 |
| allow_private_network | bool | 高级选项，默认 false（FR-022b） |
| is_active | bool | 启用状态 |
| last_connected_at | timestamp? | 最近连通性测试时间 |

约束：

- 保存前必须执行连通性测试。
- `api_key_ciphertext` 在数据库中不可被明文检索；前端只能看到 `display_name` 与 `model_name`。

### 2.10 Review

| 字段 | 类型 | 说明 |
|------|------|------|
| id | uuid | 主键 |
| article_version_id | uuid | 审核对象 |
| reviewer_id | uuid | 审核者 |
| score | int(0-100) | 人工评分 |
| comment | text | 文字评价 |
| rating_detail | jsonb | 评分详情（如各维度小分） |
| decision | enum | APPROVE / REQUEST_REWORK |
| rework_suggestion | text? | 返工建议 |
| requested_reflection_rounds | int? | 返工时调整的反省轮次 |
| created_at | timestamp | |

## 3. 状态机

### 3.1 ArticleTask 状态

```text
DRAFT
  └─ 创建完成 → QUEUED

QUEUED
  ├─ Worker 领取 → RUNNING
  └─ 用户取消 → CANCELLED

RUNNING
  ├─ 进入反省 → REFLECTING
  ├─ 进入待审核 → WAITING_REVIEW
  ├─ 失败 → FAILED
  └─ 取消 → CANCELLED

REFLECTING
  ├─ 继续 → RUNNING
  ├─ 达到最大轮次 → WAITING_REVIEW
  ├─ 失败 → FAILED
  └─ 取消 → CANCELLED

WAITING_REVIEW
  ├─ APPROVE + 转存 → COMPLETED
  ├─ REQUEST_REWORK → REWORKING
  └─ 取消 → CANCELLED

REWORKING
  └─ 创建新 TaskRun → QUEUED

COMPLETED
  └─ 终态

FAILED / CANCELLED
  └─ 终态（可手动重试，重试 = 创建新 TaskRun）
```

### 3.2 ArticleVersion 状态

```text
DRAFT → WAITING_REVIEW → COMPLETED
                    └─ DISCARDED（被新版本替换或返工放弃）
```

### 3.3 Review 决策

```text
APPROVE  → score ≥ 90 且无返工要求
REQUEST_REWORK → score < 90
```

## 4. 索引与约束

- `ArticleTask(status, updated_at DESC)`：任务中心列表。
- `ArticleTask(created_by, created_at DESC)`：个人任务历史。
- `TaskRun(task_id, run_index UNIQUE)`：同一任务运行号唯一。
- `Paragraph(article_version_id, ordinal UNIQUE)`：版本内段落顺序唯一。
- `Paragraph(article_version_id, paragraph_id UNIQUE)`：稳定段落 ID 唯一。
- `MaterialChunk(material_id, ordinal UNIQUE)`：素材内分块顺序。
- `MaterialEmbedding USING ivfflat/hnsw(embedding vector_cosine_ops)`：向量索引。
- `LlmProviderConfig(display_name UNIQUE)`：避免重名。

## 5. 安全与生命周期

- 删除素材：软删除 `status = ARCHIVED`，保留可读 30 天后物理清理。
- 删除文风：检查是否被 `ArticleTask.style_id` 引用，引用中禁止物理删除。
- 删除任务：保留 ArticleTask 与 TaskRun 历史，只隐藏在前端列表。
- 转存文章：写入新 `Material`，并写入反向指针 `Material.source_task_id`。