---
description: "Task list for CraftInk MVP implementation"
---

# Tasks: CraftInk 智能文章输出产品 MVP

**Input**: Design documents from `/specs/001-craftink-mvp/`

**Prerequisites**:
- [plan.md](plan.md)（required）
- [spec.md](spec.md)（required，含 7 个用户故事 P1-P3）
- [research.md](research.md)（D-01 至 D-10 决策）
- [data-model.md](data-model.md)（10 个实体 + 状态机）
- [contracts/README.md](contracts/README.md)（REST + WebSocket）
- [quickstart.md](quickstart.md)（端到端验证剧本）

**Tests**: 本任务列表包含测试任务（端到端 + 关键单元 + 集成），与实施任务一一对应。

**Organization**: 任务按 user story 划分，确保每个 story 可独立实现、独立测试、独立交付。

## Format: `[ID] [P?] [Story] Description`

- **[P]**：可并行（不同文件，无未完成依赖）
- **[Story]**：任务归属的用户故事标签（US1-US7）
- 描述中给出明确文件路径

## Path Conventions

- 后端：`apps/api/`
- 前端：`apps/web/`
- 共享契约：`packages/contracts/`
- 基础设施：`infra/`

---

## Phase 1: Setup (Shared Infrastructure)

**Purpose**: 项目初始化、Monorepo 骨架、基础设施与开发环境。

- [X] T001 [P] 初始化 Monorepo 骨架（apps/web、apps/api、packages/contracts、infra）在仓库根目录
- [X] T002 [P] 编写根目录 README.md（含本地启动、依赖、目录结构）
- [X] T003 编写 .gitignore / .editorconfig / .nvmrc / .python-version 在仓库根目录
- [X] T004 [P] 配置前端工具链（Next.js 14 + TypeScript + ESLint + Prettier）在 apps/web/package.json
- [X] T005 [P] 配置后端工具链（pyproject.toml + ruff + mypy + pytest）在 apps/api/pyproject.toml
- [X] T006 编写 docker-compose.yml（PostgreSQL 16 + Redis 7 + MinIO + Prometheus + Grafana）在 infra/docker-compose.yml
- [X] T007 [P] 编写前端 Dockerfile（多阶段构建）在 apps/web/Dockerfile
- [X] T008 [P] 编写后端 Dockerfile（多阶段构建，含 curl 健康检查）在 apps/api/Dockerfile
- [X] T009 编写基础设施初始化脚本（MinIO bucket + Prometheus scrape config）在 infra/scripts/

---

## Phase 2: Foundational (Blocking Prerequisites)

**Purpose**: 所有用户故事的阻塞性前置。完成后才能进入任何 US。

**⚠️ CRITICAL**: US1-US7 全部依赖此 Phase。

- [X] T010 初始化数据库迁移框架（Alembic）在 apps/api/alembic/
- [X] T011 [P] 初始化 PostgreSQL schema 扩展（pgvector、pg_trgm、uuid-ossp）在 apps/api/migrations/versions/0001_init_extensions.py
- [X] T012 [P] 实现领域层基类（AggregateRoot、ValueObject、DomainError）在 apps/api/app/domain/shared/
- [X] T013 [P] 实现应用层端口抽象（MaterialRepository、CitationRepository、StyleRepository、TaskRepository、UsageRecorder、EventPublisher）在 apps/api/app/application/ports/
- [X] T014 [P] 实现持久化基础设施（SQLModel Session、事务管理、迁移挂钩）在 apps/api/app/infrastructure/db/
- [X] T015 [P] 实现 Celery 应用初始化（Redis broker、Worker 信号、监控）在 apps/api/app/infrastructure/celery/
- [X] T016 [P] 实现 Redis 客户端封装（带 keyspace 命名 + 健康检查）在 apps/api/app/infrastructure/redis/
- [X] T017 [P] 实现对象存储抽象（MinIO / S3 兼容）+ URL 生成器 在 apps/api/app/infrastructure/storage/
- [X] T018 [P] 实现 LLM Provider 接口与工厂（OpenAI 兼容统一）在 apps/api/app/adapters/llm/base.py
- [X] T019 [P] 实现事件信封与 WebSocket 鉴权 token 工具 在 apps/api/app/adapters/events/
- [X] T020 [P] 实现 FastAPI 应用入口（路由注册、依赖注入、错误中间件、CORS）在 apps/api/app/main.py
- [X] T021 [P] 实现健康检查与 Prometheus 指标暴露 在 apps/api/app/main.py 与 apps/api/app/observability/
- [X] T022 [P] 初始化前端 App Router 骨架（layout.tsx、ErrorBoundary、Providers）在 apps/web/app/layout.tsx
- [X] T023 [P] 实现 Ant Design ConfigProvider 主题（墨·工配色 + 字体）在 apps/web/app/providers/ThemeProvider.tsx
- [X] T024 [P] 实现 React Query 客户端封装（默认 staleTime、retry、错误边界）在 apps/web/lib/query/client.ts
- [X] T025 [P] 实现 Zustand UI 状态切片骨架（task / panel / layout）在 apps/web/stores/
- [X] T026 [P] 实现 API 客户端封装（fetch 包装 + Idempotency-Key + 错误归一化）在 apps/web/lib/api/client.ts
- [X] T027 [P] 实现 WebSocket 客户端（重连、since、心跳）在 apps/web/lib/websocket/client.ts
- [X] T028 [P] 编写契约同步脚本（OpenAPI → 前端类型）在 packages/contracts/scripts/sync.sh
- [X] T029 [P] 编写数据库种子脚本（system_config、predefined LLM 模板占位）在 apps/api/scripts/seed.py
- [X] T030 编写 CI 最小流水线（lint、type-check、unit、docker build）在 .github/workflows/ci.yml

**Checkpoint**: 基础就绪，可进入各 US 并行。

---

## Phase 3: User Story 1 - 创建并完成一篇文章任务 (Priority: P1) 🎯 MVP

**Goal**: 用户输入主题 + 文风 + 素材 → 生成 → 反省 → 待审核 → 评分 → 完成（或转返工）。这是产品主线。

**Independent Test**: 在 mock LLM 条件下，完成“创建任务 → 状态推进到 WAITING_REVIEW → 提交审核 95 → COMPLETED”端到端流程。

### Tests for User Story 1

- [X] T031 [P] [US1] 编写 ArticleTask 状态机单元测试（合法/非法迁移）在 apps/api/tests/unit/test_task_state_machine.py
- [X] T032 [P] [US1] 编写评分边界单元测试（90/89/60/59/0）在 apps/api/tests/unit/test_review_score.py
- [X] T033 [P] [US1] 编写 Task/TaskRun/ArticleVersion 集成测试（返工新建 Run）在 apps/api/tests/integration/test_task_run_lifecycle.py
- [X] T034 [P] [US1] 编写端到端 Playwright 剧本：创建任务→待审核→提交通过 在 apps/web/tests/e2e/us1-completion.spec.ts

### Implementation for User Story 1

- [X] T035 [P] [US1] 实现 ArticleTask 实体 + 状态机 在 apps/api/app/domain/task/article_task.py
- [X] T036 [P] [US1] 实现 TaskRun / ArticleVersion 实体 在 apps/api/app/domain/task/task_run.py
- [X] T037 [P] [US1] 实现 Review 实体 + 评分决策 在 apps/api/app/domain/review/review.py
- [X] T038 [P] [US1] 实现 StyleSnapshot / LlmProviderSnapshot 不可变值对象 在 apps/api/app/domain/task/snapshots.py
- [X] T039 [US1] 实现 CreateTaskCommand + CreateTaskHandler（带文风快照）在 apps/api/app/application/commands/create_task.py
- [X] T040 [US1] 实现 SubmitReviewCommand + SubmitReviewHandler（评分+决策+返工）在 apps/api/app/application/commands/submit_review.py
- [X] T041 [US1] 实现 GetTaskDetailQuery + GetTaskHistoryQuery 在 apps/api/app/application/queries/task_queries.py
- [X] T042 [US1] 实现 TaskRepository 端口 SQLModel 实现 在 apps/api/app/adapters/persistence/task_repository.py
- [X] T043 [US1] 实现 FastAPI 路由（/v1/tasks、/v1/tasks/{id}、/v1/tasks/{id}/cancel）在 apps/api/app/adapters/http/routes/tasks.py
- [X] T044 [US1] 实现 FastAPI 路由（/v1/article-versions/{id}、/v1/article-versions/{id}/reviews）在 apps/api/app/adapters/http/routes/article_versions.py
- [X] T045 [US1] 实现最小 LangGraph 工作流占位（prepare → generate_draft → wait_review，仅 1 轮）**interim placeholder, replaced by T112** 在 apps/api/app/infrastructure/langgraph/draft_only.py
- [X] T046 [US1] 实现 Celery 任务 `run_task_run`（先调占位 LangGraph，后续替换）在 apps/api/app/worker/tasks/run_task.py
- [X] T047 [US1] 前端：App Shell + 左侧导航 + 顶部栏 在 apps/web/components/shell/AppShell.tsx
- [X] T048 [US1] 前端：任务中心列表页（React Query + AntD Table）在 apps/web/app/(workspace)/tasks/page.tsx
- [X] T049 [US1] 前端：新建任务表单（多步骤 AntD Steps）在 apps/web/app/(workspace)/tasks/new/page.tsx
- [X] T050 [US1] 前端：任务工作台页面（三栏骨架 + 占位内容）在 apps/web/app/(workspace)/tasks/[taskId]/page.tsx
- [X] T051 [US1] 前端：文章 Markdown 预览组件（react-markdown + remark-gfm）在 apps/web/components/article/ArticleReader.tsx
- [X] T052 [US1] 前端：审核抽屉（评分 + 评价 + 决策）在 apps/web/components/review/ReviewPanel.tsx
- [X] T053 [US1] 前端：Zustand slice（task、panel、layout）在 apps/web/stores/
- [X] T054 [US1] 前端：错误/空/加载状态组件统一封装 在 apps/web/components/feedback/
- [X] T054a [P] [US1] 前端 ConfirmDestructiveModal 通用组件（删除素材/文风/转存覆盖统一二次确认，覆盖 FR-028）在 apps/web/components/feedback/ConfirmDestructiveModal.tsx

**Checkpoint**: US1 完整可走通，含 mock LLM。

---

## Phase 4: User Story 2 - 提取与管理写作文风 (Priority: P1)

**Goal**: 用户能手动创建、编辑、提取、搜索、删除文风，并能基于人工评价生成优化建议。

**Independent Test**: 在不写文章的前提下，可创建 3 个文风、编辑其中一个、删除一个，并触发优化建议。

### Tests for User Story 2

- [X] T055 [P] [US2] 编写文风版本不可变快照测试 在 apps/api/tests/unit/test_style_version_immutable.py
- [X] T056 [P] [US2] 编写文风优化建议采纳/拒绝单元测试 在 apps/api/tests/unit/test_style_optimization.py
- [X] T057 [P] [US2] 编写端到端 Playwright 剧本：创建文风 → 列表 → 编辑 → 删除 在 apps/web/tests/e2e/us2-style.spec.ts

### Implementation for User Story 2

- [X] T058 [P] [US2] 实现 WritingStyle / StyleVersion / StyleOptimizationProposal 实体 在 apps/api/app/domain/style/
- [X] T059 [P] [US2] 实现文风不可变快照语义（被引用版本不可改） 在 apps/api/app/domain/style/style_version.py
- [X] T060 [US2] 实现 ExtractStyleCommand（参考文章 → 文风描述） 在 apps/api/app/application/commands/extract_style.py
- [X] T061 [US2] 实现 CreateStyleCommand / UpdateStyleCommand / DeleteStyleCommand 在 apps/api/app/application/commands/style_crud.py
- [X] T062 [US2] 实现 ProposeStyleOptimizationCommand / AcceptProposalCommand / RejectProposalCommand 在 apps/api/app/application/commands/style_optimization.py
- [X] T063 [US2] 实现 StyleRepository SQLModel 实现 在 apps/api/app/adapters/persistence/style_repository.py
- [X] T064 [US2] 实现 FastAPI 路由（/v1/styles、/v1/styles/extract、/v1/styles/{id}/optimization-proposals）在 apps/api/app/adapters/http/routes/styles.py
- [X] T065 [US2] 前端：文风列表页（搜索、排序、删除）在 apps/web/app/(workspace)/styles/page.tsx
- [X] T066 [US2] 前端：文风详情页（编辑、版本、优化建议列表）在 apps/web/app/(workspace)/styles/[styleId]/page.tsx
- [X] T067 [US2] 前端：文风提取 Modal（输入多篇参考文章）在 apps/web/components/style/ExtractStyleModal.tsx
- [X] T068 [US2] 前端：优化建议 Diff 视图（采纳前后对比）在 apps/web/components/style/StyleDiffView.tsx

**Checkpoint**: US2 与 US1 独立，任务创建可选用任何已存在文风。

---

## Phase 5: User Story 3 - 维护知识库与素材 (Priority: P1)

**Goal**: 支持 Markdown / Web / ZIP 三类素材导入、分块、向量化、检索、目录树、标签、转存。

**Independent Test**: 上传 3 类素材成功，搜索关键词命中，目录树正确，转存文章生成新素材。

### Tests for User Story 3

- [X] T069 [P] [US3] 编写 ZIP 路径穿越安全测试（绝对路径、..、符号链接）在 apps/api/tests/unit/test_zip_safety.py
- [X] T070 [P] [US3] 编写 SSRF 防护测试（loopback、私网、link-local）在 apps/api/tests/unit/test_url_safety.py
- [X] T071 [P] [US3] 编写 Markdown 大小限制与编码测试 在 apps/api/tests/unit/test_markdown_limits.py
- [X] T072 [P] [US3] 编写端到端 Playwright 剧本：上传 → 搜索 → 目录树 在 apps/web/tests/e2e/us3-knowledge.spec.ts

### Implementation for User Story 3

- [X] T073 [P] [US3] 实现 Directory / Material / MaterialChunk / MaterialEmbedding 实体 在 apps/api/app/domain/knowledge/
- [X] T074 [P] [US3] 实现 MaterialImportStatus 状态机（IMPORTING/READY/FAILED）在 apps/api/app/domain/knowledge/material.py
- [X] T075 [US3] 实现 ZipSafetyGuard（路径穿越、压缩炸弹、文件计数）在 apps/api/app/infrastructure/security/zip_guard.py
- [X] T076 [US3] 实现 UrlSafetyGuard（SSRF、loopback、私网、URL 长度）在 apps/api/app/infrastructure/security/url_guard.py
- [X] T077 [US3] 实现 MarkdownParser（按标题 + 段落分块）在 apps/api/app/adapters/knowledge/markdown_parser.py
- [X] T078 [US3] 实现 WebFetcher（httpx + trafilatura + 快照）在 apps/api/app/adapters/knowledge/web_fetcher.py
- [X] T079 [US3] 实现 ProjectParser（ZIP 解压 + 排除 node_modules / .git / 编译产物）在 apps/api/app/adapters/knowledge/project_parser.py
- [X] T080 [US3] 实现 EmbeddingService（统一 embedding 接口 + pgvector 写入）在 apps/api/app/adapters/knowledge/embedding_service.py
- [X] T081 [US3] 实现 ImportMaterialCommand + ImportMaterialHandler 在 apps/api/app/application/commands/import_material.py
- [X] T082 [US3] 实现 SearchMaterialQuery（关键词 + pg_trgm + pgvector 混合）在 apps/api/app/application/queries/material_search.py
- [X] T083 [US3] 实现 TransferArticleToKnowledgeCommand（默认拒绝同名覆盖；支持 replace / rename 选项，覆盖 FR-007）在 apps/api/app/application/commands/transfer_article.py
- [X] T084 [US3] 实现 MaterialRepository / DirectoryRepository SQLModel 实现（支持 import_error / retry_count 字段写入）在 apps/api/app/adapters/persistence/knowledge_repository.py
- [X] T085 [US3] 实现 FastAPI 路由（/v1/materials/markdown、/v1/materials/web、/v1/materials/project、/v1/materials/search、/v1/directories）在 apps/api/app/adapters/http/routes/knowledge.py
- [X] T086 [US3] 前端：知识库首页（左侧目录树 + 右侧素材列表）在 apps/web/app/(workspace)/knowledge/page.tsx
- [X] T087 [US3] 前端：素材详情页（分块、引用历史、跳转任务）在 apps/web/app/(workspace)/knowledge/[materialId]/page.tsx
- [X] T088 [US3] 前端：素材导入抽屉（三种类型 + 标签 + 目录选择）在 apps/web/components/knowledge/ImportDrawer.tsx
- [X] T089 [US3] 前端：素材搜索栏（关键词 + 标签筛选）在 apps/web/components/knowledge/SearchBar.tsx
- [X] T089a [P] [US3] 实现 RetryImportCommand（针对 status=FAILED 的素材，提供指数退避重试与上限 3 次）在 apps/api/app/application/commands/retry_import.py

**Checkpoint**: US3 与 US1/US2 独立；US1 任务可选 US3 素材作为依据。

---

## Phase 6: User Story 4 - 多任务并行与任务中心 (Priority: P2)

**Goal**: 5+ 任务并行不阻塞；切换 / 取消 / 历史可查；失败原因可读。

**Independent Test**: 同时跑 5 个 mock-LLM 任务，互不阻塞，可在任务中心切换。

### Tests for User Story 4

- [X] T090 [P] [US4] 编写并发 5 任务互不串扰集成测试 在 apps/api/tests/integration/test_concurrent_tasks.py
- [X] T091 [P] [US4] 编写任务取消与回滚测试 在 apps/api/tests/integration/test_task_cancel.py
- [X] T092 [P] [US4] 编写任务历史与事件序列测试 在 apps/api/tests/integration/test_task_history.py

### Implementation for User Story 4

- [X] T093 [P] [US4] 实现 UsageMetric 实体（prompt_tokens、completion_tokens、elapsed_ms）在 apps/api/app/domain/task/usage_metric.py
- [X] T094 [US4] 实现 CancelTaskCommand + CancelTaskHandler（标记 Run 为 CANCELLED，停止 Celery 任务）在 apps/api/app/application/commands/cancel_task.py
- [X] T095 [US4] 实现 ListTasksQuery（筛选 + 排序 + 分页）在 apps/api/app/application/queries/list_tasks.py
- [X] T096 [US4] 实现 EventStore（基于 sequence 的事件写入与查询）在 apps/api/app/adapters/events/event_store.py
- [X] T097 [US4] 实现 UsageRecorder 接口 + Celery 信号钩子 在 apps/api/app/application/ports/usage_recorder.py
- [X] T097a [P] [US4] 实现 UsageAggregationService（统一归一化 prompt/completion/total_tokens 与 elapsed_ms，覆盖 FR-024）在 apps/api/app/application/services/usage_aggregation.py
- [X] T098 [US4] 实现 WebSocket Hub（Fan-out + Sequence 单调递增）在 apps/api/app/adapters/events/ws_hub.py
- [X] T099 [US4] 实现 FastAPI WebSocket 路由 `/ws/tasks/{taskId}` 在 apps/api/app/adapters/http/ws.py
- [X] T100 [US4] 实现 REST 事件补齐 `/v1/tasks/{id}/events?since=` 在 apps/api/app/adapters/http/routes/events.py
- [X] T101 [US4] 前端：任务中心筛选/排序/分页（状态、主题、时间、评分）在 apps/web/components/task/TaskFilters.tsx
- [X] T102 [US4] 前端：任务状态徽章（QUEUED/RUNNING/REFLECTING/WAITING_REVIEW/COMPLETED/FAILED/CANCELLED）在 apps/web/components/task/StatusBadge.tsx
- [X] T103 [US4] 前端：任务取消按钮 + 二次确认 Modal 在 apps/web/components/task/CancelTaskButton.tsx
- [X] T104 [US4] 前端：WebSocket 客户端 → React Query 失效（事件 → invalidate queries）在 apps/web/lib/websocket/event_bridge.ts
- [X] T105 [US4] 前端：断线恢复 UI 提示（connection restored / syncing）在 apps/web/components/feedback/ConnectionBanner.tsx

**Checkpoint**: 5 任务并行；任务切换流畅；WS 断线 30s 内恢复。

---

## Phase 7: User Story 5 - 自我反省、引用溯源与审核 (Priority: P2)

**Goal**: 完整 LangGraph 工作流（多轮反省 + 引用锚定 + 文风快照）+ 段落溯源交互 + 反省时间线。

**Independent Test**: 1 个真实 LLM 任务跑完整 3 轮反省，每段均有引用，UI 点击段落定位来源。

### Tests for User Story 5

- [X] T106 [P] [US5] 编写 LangGraph 状态机单元测试（stop conditions）在 apps/api/tests/unit/test_langgraph_state.py
- [X] T107 [P] [US5] 编写引用完整性校验测试（≥90% 段落有引用）在 apps/api/tests/unit/test_citation_coverage.py *(实现在 tests/integration/ — 需真 PG;另加 test_reflection_resume.py 验 SC-005)*
- [X] T108 [P] [US5] 编写重写后段落 ID 稳定性测试 在 apps/api/tests/integration/test_paragraph_id_stability.py
- [X] T109 [P] [US5] 编写端到端 Playwright 剧本：段落 → 引用 → 素材详情 在 apps/web/tests/e2e/us5-citation.spec.ts *(defer CI — 沿用 Phase 6 惯例)*

### Implementation for User Story 5

- [X] T110 [P] [US5] 实现 Paragraph / ParagraphCitation / CitationSource 实体 在 apps/api/app/domain/citation/
- [X] T111 [P] [US5] 实现 ReflectionRound 实体（含批改建议、改写摘要、AI 自评）在 apps/api/app/domain/task/reflection.py
- [X] T112 [US5] 实现 LangGraph StateGraph（prepare → retrieve → web_search → generate → reflect → rewrite → wait_review）在 apps/api/app/infrastructure/langgraph/state_graph.py
- [X] T113 [US5] 实现 KnowledgeRetrieverNode（关键词 + 向量 + LLM 重排）在 apps/api/app/infrastructure/langgraph/nodes/retrieve.py
- [X] T114 [US5] 实现 WebSearchNode（可选，未启用时短路）在 apps/api/app/infrastructure/langgraph/nodes/web_search.py
- [X] T115 [US5] 实现 DraftGeneratorNode（要求模型输出段落 ID + 引用映射）在 apps/api/app/infrastructure/langgraph/nodes/generate_draft.py
- [X] T116 [US5] 实现 ReflectionNode（输出批改建议、改写指令、自评分）在 apps/api/app/infrastructure/langgraph/nodes/reflect.py
- [X] T117 [US5] 实现 RewriteNode（基于改写指令 + 引用重建）在 apps/api/app/infrastructure/langgraph/nodes/rewrite.py
- [X] T118 [US5] 实现 StopConditionRouter（最大轮次 / AI 自评 ≥ 90 / 失败兜底）在 apps/api/app/infrastructure/langgraph/nodes/router.py
- [X] T119 [US5] 实现 CitationService（段落→来源映射解析 + 完整性校验）在 apps/api/app/application/services/citation_service.py
- [X] T120 [US5] 实现 PostgresSaver 检查点（在 worker 中挂入 LangGraph）在 apps/api/app/infrastructure/langgraph/checkpoint.py
- [X] T121 [US5] 实现 ResumeTaskService（LangGraph 暂停 → Human Review → 恢复）在 apps/api/app/application/services/resume_task.py
- [X] T122 [US5] 实现 Review → StyleOptimizationProposal 触发器（评分后写提案）在 apps/api/app/application/services/review_followup.py
- [X] T123 [US5] 前端：TipTap 文章编辑器（段落级 Mark + 自定义 Citation Mark）在 apps/web/components/article/TiptapEditor.tsx
- [X] T124 [US5] 前端：段落选中 → 依据面板（Tabs） 在 apps/web/components/citation/CitationPanel.tsx
- [X] T125 [US5] 前端：反省时间线（AntD Timeline + 可展开每轮详情）在 apps/web/components/reflection/ReflectionTimeline.tsx
- [X] T126 [US5] 前端：版本差异对比（前后两版本 diff 视图）在 apps/web/components/article/ArticleDiffView.tsx
- [X] T127 [US5] 前端：审核面板完整版（含 AI 自评分、AI 评价、反省摘要）在 apps/web/components/review/ReviewPanel.tsx
- [X] T127a [P] [US5] 实现 LLM 推理脱敏过滤器（覆盖 FR-013 / FR-025：剥离内部 CoT / 工具链原文，仅保留 reflection_summary + suggestion）在 apps/api/app/infrastructure/llm/redaction.py
- [X] T127b [P] [US5] 前端展示层脱敏兜底（防止异常事件泄漏原文；与 FR-013 / FR-025 配套）在 apps/web/lib/llm/redact.ts

**Checkpoint**: 真实 LLM 跑完整流程，段落点击溯源 < 1s。

---

## Phase 8: User Story 6 - LLM 配置与多服务商 (Priority: P2)

**Goal**: 页面配置任意 OpenAI 兼容服务；预置 minmax / GLM；保存前连通性测试；运行时统一 Usage。

### Tests for User Story 6

- [X] T128 [P] [US6] 编写 LLM Provider 工厂测试（任意 base_url + 模型名）在 apps/api/tests/unit/test_llm_provider_factory.py
- [X] T129 [P] [US6] 编写连通性测试客户端的测试桩（mock chat.completions）在 apps/api/tests/unit/test_llm_connectivity.py
- [X] T130 [P] [US6] 编写 API Key 加密往返测试（AES-GCM + KMS 兼容接口）在 apps/api/tests/unit/test_api_key_encryption.py
- [X] T131 [P] [US6] 编写 Usage 聚合归一化测试 在 apps/api/tests/unit/test_usage_aggregation.py

### Implementation for User Story 6

- [X] T132 [P] [US6] 实现 LlmProviderConfig 实体（含加密 API Key 字段；支持任意 OpenAI 兼容 base_url；覆盖 FR-022a / FR-022b）在 apps/api/app/domain/llm/provider_config.py
- [X] T133 [P] [US6] 实现 OpenAiCompatibleProvider（统一 httpx 调用 + Usage 提取）在 apps/api/app/adapters/llm/openai_compatible.py
- [X] T134 [US6] 实现 MinimaxProvider / GlmProvider 预置（preset_key + 默认 base_url）在 apps/api/app/adapters/llm/presets.py
- [X] T135 [US6] 实现 LlmProviderFactory（按 LlmProviderConfig 创建 Provider 实例）在 apps/api/app/adapters/llm/factory.py
- [X] T136 [US6] 实现 ConnectivityTester（最小 chat 请求 + 超时 + 重试；保存前对 base_url 做内网/loopback 校验，allow_private_network=true 除外；覆盖 FR-022b）在 apps/api/app/adapters/llm/connectivity.py
- [X] T137 [US6] 实现 ApiKeyCipher（AES-GCM + 环境变量 KEK）在 apps/api/app/infrastructure/security/api_key_cipher.py
- [X] T138 [US6] 实现 CreateProviderConfigCommand + TestConnectionCommand 在 apps/api/app/application/commands/llm_provider.py
- [X] T139 [US6] 实现 FastAPI 路由（/v1/llm-providers、/v1/llm-providers/{id}/test-connection）；统一错误码（URL_NOT_ALLOWED / AUTH_FAILED / TIMEOUT；对应 FR-023）在 apps/api/app/adapters/http/routes/llm_providers.py
- [X] T140 [US6] 前端：LLM 配置页（服务商列表 + 新增/编辑 Modal + 测试连接）在 apps/web/app/(workspace)/settings/llm/page.tsx
- [X] T141 [US6] 前端：API Key 输入框（保存后显示 masked）在 apps/web/components/llm/ApiKeyInput.tsx
- [X] T142 [US6] 前端：新建任务时服务商选择器（含连通性状态）在 apps/web/components/llm/ProviderSelect.tsx

**Checkpoint**: 用户能新增任意 OpenAI 兼容服务并跑通任务。

---

## Phase 9: User Story 7 - 可观测性与返工闭环 (Priority: P3)

**Goal**: 审核前集中展示运行数据；返工历史清晰；文风优化建议接入。

### Tests for User Story 7

- [X] T143 [P] [US7] 编写 UsageMetric 精度测试（误差 < 5%）在 apps/api/tests/unit/test_usage_accuracy.py
- [X] T144 [P] [US7] 编写返工历史对比测试 在 apps/api/tests/integration/test_rework_history.py

### Implementation for User Story 7

- [X] T145 [P] [US7] 实现 ObservabilitySnapshot 聚合器（在 ArticleVersion 上聚合 UsageMetric + ReflectionRound）在 apps/api/app/application/services/observability.py
- [X] T146 [US7] 实现 GetObservabilityQuery 在 apps/api/app/application/queries/observability.py
- [X] T147 [US7] 实现 RequestReworkCommand（在已有 ArticleVersion 上创建新 TaskRun，保留旧 Run）在 apps/api/app/application/commands/request_rework.py
- [X] T148 [US7] 前端：审核前概览页（反省次数、耗时、Token、AI 自评）在 apps/web/components/review/ReviewOverview.tsx
- [X] T149 [US7] 前端：返工 Modal（评分 + 建议 + 调整反省轮次）在 apps/web/components/review/ReworkModal.tsx
- [X] T150 [US7] 前端：返工历史时间线（在任务工作台左侧栏显示） 在 apps/web/components/task/RunHistoryList.tsx

**Checkpoint**: 全部 US 联动；返工不丢失历史。

---

## Phase 10: Polish & Cross-Cutting Concerns

**Purpose**: 影响多个用户故事的横切关注点。

- [X] T151 [P] 性能基准（locust：10 并发任务创建 + 任务切换 P95 < 1.5s）在 infra/perf/
- [X] T152 [P] 可访问性审计（axe-core + 键盘走查 + 对比度 WCAG AA）在 apps/web/tests/a11y/
- [X] T153 [P] 国际化基础结构（next-intl zh-CN 默认，i18n key 列表）在 apps/web/lib/i18n/
- [X] T154 [P] 安全加固（CSP、API Key 屏蔽日志、错误堆栈脱敏）在 apps/api/app/main.py 与前端 CSP 头
- [X] T155 [P] README + 文档站（架构图、目录说明、快速启动）在 docs/
- [X] T156 [P] 部署脚本（蓝绿 / 单实例 compose）在 infra/deploy/
- [X] T157 [P] 备份与恢复演练（pg_dump + MinIO 快照脚本）在 infra/scripts/backup/
- [X] T158 [P] 错误监控埋点（Sentry 前端 + 后端集成）在 apps/web/lib/sentry.ts 与 apps/api/app/observability/
- [X] T159 [P] 端到端回归脚本（quickstart.md 6 剧本全自动）在 apps/web/tests/e2e/regression.spec.ts
- [X] T160 [P] 验收清单自检（spec.md 30 条 FR + 10 条 SC 全部打勾）在 specs/001-craftink-mvp/checklists/acceptance.md
- [X] T161 [P] 最终发布前冒烟（5 任务 + 返工 + 转存 + LLM 切换）在 docs/release-checklist.md

---

## Dependencies & Execution Order

### Phase Dependencies

- **Setup (Phase 1)**: 无依赖，立即启动。
- **Foundational (Phase 2)**: 依赖 Phase 1 完成；阻塞全部 US。
- **US1 (Phase 3)** → 可启动；不依赖其他 US。
- **US2 (Phase 4)** → 与 US1 并行；US1 创建任务时引用 US2 文风。
- **US3 (Phase 5)** → 与 US1/US2 并行；任务可选 US3 素材作为依据。
- **US4 (Phase 6)** → 依赖 US1 的 Task/Run 实体；可与 US2/US3 并行。
- **US5 (Phase 7)** → 依赖 US1 + US3（LangGraph 用素材检索）。
- **US6 (Phase 8)** → 独立；预置 Provider 在 Phase 2 完成；页面在 US1 落地后接入。
- **US7 (Phase 9)** → 依赖 US1 + US4 + US5。
- **Polish (Phase 10)** → 所有目标 US 完成后。

### User Story Dependencies

```text
US1 (P1) ─┬─ US2 (P1) ─ (并行)
          ├─ US3 (P1) ─ (并行)
          ├─ US6 (P2) ─ (并行)
          └─ US4 (P2) ─ 依赖 US1 实体
               │
               └─ US5 (P2) ─ 依赖 US1 + US3
                    │
                    └─ US7 (P3) ─ 依赖 US1+US4+US5
```

### Within Each User Story

1. 测试任务 → 期望失败 → 实施 → 测试转绿。
2. 实体 → 仓库 → 命令/查询 → HTTP 路由。
3. 前端 store/lib → 组件 → 页面。
4. e2e 跑通后完成 Checkpoint。

### Parallel Opportunities

- Phase 1 的所有 `[P]` 任务可并行。
- Phase 2 的 `[P]` 任务按域（domain / infrastructure / frontend / contracts）分组并行。
- 完成后，US1/US2/US3/US6 可并行启动（团队多人力场景）。
- US4/US5/US7 顺序启动。
- 每个 US 内的实体创建任务（标 [P]）可并行。

---

## Parallel Example: User Story 1

```bash
# 实体并行创建：
Task T035 [US1] ArticleTask 实体
Task T036 [US1] TaskRun/ArticleVersion 实体
Task T037 [US1] Review 实体
Task T038 [US1] StyleSnapshot/LlmProviderSnapshot 实体

# 测试任务并行：
Task T031 [US1] 状态机单元测试
Task T032 [US1] 评分边界单元测试
Task T033 [US1] 集成测试
Task T034 [US1] Playwright e2e
```

---

## Implementation Strategy

### MVP First (User Story 1 + Foundational + Setup)

1. 完成 Phase 1（Setup）。
2. 完成 Phase 2（Foundational）。
3. 完成 Phase 3（US1）。
4. **暂停并验收**：mock LLM 下端到端可走通；US1 通过 quickstart 验证 1。
5. 部署演示。

### Incremental Delivery

1. Setup + Foundational → 基础就绪。
2. **US1 → MVP 演示**（生成 → 待审核 → 通过）。
3. US2 → 文风可管理。
4. US3 → 知识库可用。
5. US6 → LLM 服务商可配置。
6. US4 → 多任务并行。
7. US5 → 真实反省 + 引用溯源。
8. US7 → 可观测性 + 返工闭环。
9. Phase 10 → 横切质量与生产化。

### Parallel Team Strategy

多开发者场景：

1. 共同完成 Phase 1 + Phase 2。
2. 完成后拆分：
   - 开发者 A：US1 + US4 + US7。
   - 开发者 B：US2 + US3。
   - 开发者 C：US6 + 集成测试。
   - 开发者 D：US5（依赖前 3 个）。
3. 最后 Phase 10 全部共同完成。

---

## Notes

- `[P]` 任务必须满足：不同文件 + 不依赖未完成任务。
- `[Story]` 标签映射到 [spec.md](spec.md) 中的 User Story。
- 每个 US 必须独立可完成、可测试、可演示。
- 所有破坏性操作（删除素材、删除文风、转存覆盖）必须提供二次确认（FR-028）。
- 评分区间严格遵循 SC-010。
- 引用完整性 ≥ 90% 段落（SC-002 / FR-011）。
- 任务状态机不允许跳跃式迁移（如 RUNNING → COMPLETED 非法）。
- 完成后跑 quickstart.md 6 个验证剧本。