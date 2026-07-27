# Implementation Plan: CraftInk MVP

**Branch**: `[001-craftink-mvp]` | **Date**: 2026-07-19 | **Spec**: [spec.md](spec.md)

**Input**: Feature specification from `/specs/001-craftink-mvp/spec.md`

## Summary

CraftInk 是一款“有根有据、可反省、可审核”的智能文章输出产品。本计划落地面向桌面端工作台 + 单用户的 MVP：覆盖任务中心、文风管理、知识库、文章生成与反省、人工审核与返工、可观测性与 LLM 配置七大模块，端到端打通“创建任务 → 多轮反省 → 段落溯源 → 人工审核 → 评分闭环 → 转存知识库”。

技术路线：

- 前端：Next.js 14 App Router + TypeScript + Ant Design 5（唯一设计系统）+ Zustand + React Query + TipTap / react-markdown
- 后端：FastAPI + SQLModel + Celery + Redis + LangGraph + PostgresSaver
- 数据：PostgreSQL 16 + pgvector + pg_trgm
- LLM：minmax / GLM 预置 + 任意 OpenAI 兼容服务（页面配置 URL/API Key/模型名）
- 存储：MinIO（本地）/ 阿里云 OSS（生产）
- 安全：SSRF / ZIP 路径穿越 / API Key 加密 / 评分区间严格化
- UI 风格：「墨·工」克制工作台（米白纸色背景 + 墨色文字 + 朱砂强调色），不使用 design-taste-frontend 的营销页规则

## Technical Context

**Language/Version**: Python 3.11+（后端）/ TypeScript 5.x（前端）

**Primary Dependencies**:
- 前端：Next.js 14, Ant Design 5, Zustand, @tanstack/react-query, TipTap, react-markdown
- 后端：FastAPI, SQLModel, Celery, Redis, LangGraph, langchain-openai, langchain-anthropic, httpx, trafilatura, python-multipart, alembic
- 数据：PostgreSQL 16, pgvector, pg_trgm
- 存储：MinIO（本地 S3 兼容）

**Storage**: PostgreSQL 16 + JSONB + pgvector + pg_trgm + 对象存储（MinIO/OSS）

**Testing**: pytest（后端单元 + 集成）、vitest + @testing-library/react（前端单元）、Playwright（端到端）、locust（基础压测）

**Target Platform**: Linux 服务器（开发与生产一致），浏览器侧桌面端 Chrome / Edge / Safari 最新版

**Project Type**: Web application（前后端分离，monorepo 单体部署）

**Performance Goals**:
- 任务创建 P95 < 200ms（不含 LLM）
- 文章列表首屏 < 1.5s
- 段落点击 → 引用定位 P95 < 1s
- 审核提交 P95 < 500ms

**Constraints**:
- 单实例部署起步，可水平扩展到 N 个 Worker
- 文章段落必须 ≥ 90% 有引用（SC-002）
- 5 并发任务互不阻塞（SC-004）
- 失败恢复 < 30s（SC-005）
- 评分边界严格（SC-010）：90 通过 / 89 可返工 / 59 必须返工

**Scale/Scope**:
- 知识库素材规模 10k - 100k
- 单任务最大 5 反省轮
- 单用户 50 并发任务上限（首版）

## Constitution Check

> 当前 `constitution.md` 仍为模板占位（项目尚未定制），后续由 `/speckit-constitution` 单独维护。本节记录关键自检结果。

- ✅ 库/特性独立：每个限界上下文（文风、知识库、文章、引用、审核、任务、LLM 配置）单独模块，可独立测试。
- ✅ 测试先行：研究阶段已定义端到端 6 个验证剧本（见 quickstart.md）。
- ✅ 简化优先：避免微服务、避免 Event Sourcing、避免独立向量数据库，延后决策直到确有证据需要。
- ✅ 接口隔离：LlmProvider、CitationRepository、MaterialRepository 等端口放在 Application 层，实现位于 Adapter 层。
- ✅ 可观测：每个 TaskRun 写入 UsageMetric；前端 WebSocket 暴露运行进度。
- ✅ 一致性 UI：Ant Design 5 唯一组件库；不混用第二套。

## Project Structure

### Documentation (this feature)

```text
specs/001-craftink-mvp/
├── plan.md              # 本文件
├── research.md          # Phase 0：决策与调研
├── data-model.md        # Phase 1：领域模型
├── quickstart.md        # Phase 1：端到端验证
├── contracts/
│   ├── README.md
│   ├── openapi.md
│   └── websocket.md
├── checklists/
│   └── requirements.md
├── spec.md
└── tasks.md             # Phase 2：由 /speckit-tasks 生成
```

### Source Code (repository root)

```text
craftInk/
├─ apps/
│  ├─ web/
│  │  ├─ app/
│  │  │  ├─ (workspace)/
│  │  │  │  ├─ tasks/
│  │  │  │  │  ├─ new/
│  │  │  │  │  └─ [taskId]/
│  │  │  │  ├─ styles/
│  │  │  │  │  └─ [styleId]/
│  │  │  │  ├─ knowledge/
│  │  │  │  └─ settings/llm/
│  │  │  └─ layout.tsx
│  │  ├─ components/
│  │  │  ├─ shell/
│  │  │  ├─ task/
│  │  │  ├─ article/
│  │  │  ├─ citation/
│  │  │  ├─ reflection/
│  │  │  ├─ review/
│  │  │  ├─ style/
│  │  │  └─ knowledge/
│  │  ├─ features/        # 跨页面业务功能
│  │  ├─ stores/          # Zustand UI 状态
│  │  ├─ lib/
│  │  │  ├─ api/
│  │  │  ├─ websocket/
│  │  │  └─ query/        # React Query 客户端
│  │  └─ types/
│  │
│  └─ api/
│     ├─ app/             # FastAPI 入口
│     │  ├─ main.py
│     │  ├─ deps.py
│     │  └─ middleware/
│     ├─ domain/          # 实体 + 领域服务（无外部依赖）
│     │  ├─ task/
│     │  ├─ article/
│     │  ├─ style/
│     │  ├─ knowledge/
│     │  ├─ citation/
│     │  ├─ review/
│     │  └─ llm/
│     ├─ application/     # Use Cases / Commands / Queries / Ports
│     │  ├─ commands/
│     │  ├─ queries/
│     │  ├─ ports/
│     │  └─ services/
│     ├─ adapters/        # HTTP / 持久化 / LLM / Search / Event 实现
│     │  ├─ http/
│     │  ├─ persistence/
│     │  ├─ llm/
│     │  ├─ search/
│     │  └─ events/
│     ├─ infrastructure/  # 框架与外部资源
│     │  ├─ db/
│     │  ├─ celery/
│     │  ├─ langgraph/
│     │  ├─ redis/
│     │  └─ storage/
│     └─ worker.py
│
├─ packages/
│  └─ contracts/          # OpenAPI 生成 + 共享类型
│
├─ infra/
│  ├─ docker-compose.yml
│  ├─ prometheus/
│  └─ grafana/
│
└─ docs/
```

**Structure Decision**: 选择 Web application（前后端分离）结构，单仓库单体部署。领域层 `domain/` 不依赖 FastAPI/SQLModel/LangChain，实现可独立测试。

## 实施阶段（高层）

| Phase | 名称 | 关键交付 |
|-------|------|----------|
| P0 | 决策与基线 | spec.md / clarifications 完成 |
| P1 | 领域与持久化 | Task / TaskRun / ArticleVersion / Style / Material 模型 + 状态机 |
| P2 | 知识库 | Markdown / Web / ZIP 导入 + 分块 + 向量 |
| P3 | 文风 | 提取 / 编辑 / 版本 / 优化建议 |
| P4 | LangGraph | 生成 / 反省 / 重写 / 引用 / Checkpointer |
| P5 | Celery + 实时 | 调度 / WebSocket / 断线补齐 |
| P6 | 前端工作台 | 任务中心 / 工作台 / 依据 / 审核 |
| P7 | 审核与返工闭环 | 评分 / 返工 / 转存 / 文风优化触发 |
| P8 | 质量与生产化 | 测试 / 安全 / 可观测 / 性能 / WCAG |

详细任务分解将由 `/speckit-tasks` 在 plan 完成后生成 `tasks.md`。

## Complexity Tracking

> 当前无 Constitution 冲突需要豁免。
>
> 已显式延后的决策（避免 MVP 阶段过早引入）：
>
> - **独立向量数据库**：当前使用 PostgreSQL pgvector；规模在万级到十万级时 HNSW 索引足够，达到百万级再考虑 Milvus / Qdrant。
> - **微服务拆分**：当前采用模块化单体 + 严格端口抽象（domain/application 边界）；一旦出现部署瓶颈或团队规模突破 8 人，再拆分为独立服务。
> - **Event Sourcing**：当前仅使用领域事件（WebSocket 推送 + 历史回放）；任务状态由业务 DB 权威，不做完整事件回放。
> - **多租户 / 团队权限**：MVP 假设单用户桌面端使用，权限模型延后至 Phase 11+。

## 验证策略摘要

- **领域单元测试**：状态机、评分区间、引用完整性、文风版本快照隔离；
- **应用用例测试**：使用 Fake LLM / Fake Repository；
- **集成测试**：PostgreSQL + LangGraph Checkpointer + Celery 真实任务调度；
- **端到端**：quickstart.md 6 个验证剧本；
- **可访问性**：Ant Design 默认 + 键盘可达 + WCAG AA；
- **可观测**：每个 TaskRun 写 UsageMetric，Prometheus 暴露，WebSocket 推送。