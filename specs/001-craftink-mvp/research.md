# Research & Decisions: CraftInk MVP

**Feature**: `001-craftink-mvp`
**Spec**: [spec.md](spec.md)
**Created**: 2026-07-19

> Phase 0 输出：所有 NEEDS CLARIFICATION 决策与依赖调研结果，供 plan.md / data-model.md / contracts 引用。

## 0. 上下文

本阶段对以下信息作出决策或调研结论：

- 已确认的输入：项目采用 `Next.js 14 + TypeScript + Ant Design 5 + Zustand + React Query + TipTap/react-markdown`（来源：需求文档 §4）
- 已确认的输入：后端采用 `FastAPI + Celery + Redis + LangGraph + PostgreSQL`（来源：需求文档 §4.5）
- LLM 服务商：minmax 与 GLM 预置 + 任意 OpenAI 兼容服务（用户已 Clarify）

## 1. 关键决策汇总

### D-01: 前端设计系统

- Decision: **Ant Design 5 作为唯一组件系统，使用 ConfigProvider 集中主题**，不混用 Material / shadcn / Fluent。
- Rationale: 需求文档 §4.1 已锁定 Ant Design；任务中心、知识库、反省时间线、审核表单等复杂后台 UI 直接受益于成熟的 Table / Tree / Form / Tabs / Steps / Timeline / Drawer 组件，能减少自研成本并保证一致性。
- Alternatives considered:
  - shadcn/ui：可深度定制，但缺失成熟 Table/Tree/Steps 等后台必备组件。
  - Material Web：跨产品一致性高，但与中文后台场景的契合度低于 AntD。
  - Fluent UI：体验偏 Microsoft 企业风，不符合需求文档“墨匠”意象。

### D-02: 视觉风格基线（重要）

- Decision: **「墨·工」克制工作台风格**：背景米白 / 纸色 #F7F5F0，主文字墨色 #1F1B16，强调色朱砂 #B6553A，中性灰用 Zinc 9 阶，圆角 8px，输入 6px，按钮全圆角（pill）。
- Rationale: 「墨匠」品牌天然匹配东方纸墨意象；产品是生产力工具，不应使用渐变 Hero、滚动叙事或 AI 紫色默认。中文场景下米色背景与墨色文字对比度高于纯白+纯黑组合。
- 字体：中文用 `Source Han Sans` 简体 + 英文 `Geist Sans`，数字 `Geist Mono`。
- 不使用 design-taste-frontend 中的 Bento / 大图 Hero / 滚动叙事模板；该 skill 适用于营销页而非工作台。
- Alternatives considered:
  - Linear 风格纯黑+紫：与中文纸墨意象冲突。
  - Apple Liquid Glass：会显著降低数据密度，不适合工作台。

### D-03: 前端状态管理分层

- Decision:
  - **React Query**：所有服务端数据（任务、文风、知识库、文章、审核、LLM 配置、运行历史）。
  - **Zustand**：UI 状态（当前 taskId、活动面板、右侧 Tabs、段落选中、引用选中、布局偏好）。
  - **AntD Form / 组件本地 state**：表单。
  - **WebSocket**：仅发送事件，不缓存业务状态。
- Rationale: 三套状态严格分层可避免“React Query 旧 / Zustand 新 / WebSocket 第三份”数据不一致；事件回放需基于 Query invalidation + 重新拉取快照。

### D-04: LangGraph 与 Celery 职责切分

- Decision:
  - **Celery** 负责多任务调度、Worker 池、并发、重试、定时触发、WebSocket 事件分发。
  - **LangGraph** 负责单任务内部工作流（prepare → retrieve → generate → reflect → rewrite → wait_review）。
  - 审核后返工 = 创建新的 `TaskRun`，**不修改 LangGraph Checkpoint**。
- Rationale: 与需求文档 §4.3 / §4.5 一致；防止 LangGraph 状态与业务历史耦合。

### D-05: 引用溯源粒度

- Decision: 引用锚定到 **MaterialChunk**（素材分块）级别，网页来源锚定到 **WebSource** 抓取快照；段落使用稳定 `paragraphId`，重写后基于 ID 重建映射。
- Rationale: 引用不能只到素材名称，否则“重写之后引用错位”无法解决；段落稳定 ID 是端到端溯源的基础。
- Alternatives considered:
  - JSON 字段存储整篇文章引用：会随文章长度爆炸，重写后无法增量更新。

### D-06: LLM Provider 抽象

- Decision: 抽象接口 `LlmProvider`（generate、reflect、usage），预置 `MinimaxProvider` 与 `GlmProvider` 均实现 OpenAI 兼容协议；任意 OpenAI 兼容 URL/API Key/ModelName 通过 `OpenAiCompatibleProvider` 工厂创建。
- Rationale: Clarify 决策要求“页面配置 URL/API Key/模型名 即可适配”，因此抽象层必须兼容任意 base_url。
- 安全约束（FR-022b）：
  - 拒绝内网 / 169.254 / 127.x / 0.0.0.0 / 10.x / 172.16-31 / 192.168，除非用户在高级选项显式开启；
  - 保存前做连通性测试（最小 chat 请求）。

### D-07: 反省与停机策略

- Decision:
  - 反省轮次 N 由用户在任务级配置，默认 2，最大 5；
  - 终止条件：`达到最大轮次` 或 `AI 自评 ≥ 通过阈值 90`；
  - 失败兜底：单轮反省失败重试 1 次，连续 2 次失败 → `FAILED`；
  - 失败不污染其他任务，状态可恢复（任务详情页提供“重试”入口）。
- Rationale: 用户明确“不能无限循环”；通过阈值 90 取自需求文档 §2 + Assumptions。

### D-08: 评分边界

- Decision:
  - **90 ≤ score ≤ 100 → 通过**
  - **60 ≤ score ≤ 89 → 可返工**
  - **0 ≤ score ≤ 59 → 必须返工**
  - 边界值取闭区间右端（如 90 通过、89 可返工）；同一分数不应出现两种结果。
- Rationale: 修复需求文档 §2 区间重叠的歧义（60 / 80 同时属于两个区间）。

### D-09: 文件与 URL 安全

- Decision:
  - Markdown：单文件 ≤ 5MB，UTF-8；
  - ZIP：解压前扫描路径穿越（绝对路径、`..`、符号链接），总大小 ≤ 200MB；
  - URL：拒绝 loopback / link-local / 私网 / 本地主机；外网超时 10s，最长 2MB HTML；
  - HTML 转 Markdown：使用 `trafilatura`；不执行 JS；剥离 `<script>` / `<iframe>`。
- Rationale: SSRF、压缩炸弹、路径穿越是知识库导入的最大风险，必须在第一版就拦截。

### D-10: 评分阈值写入数据库配置

- Decision: 评分通过阈值 90、反省最大轮次 5、反省默认轮次 2、ZIP 上限 200MB、Markdown 上限 5MB 等运行阈值放到 `system_config` 表，第一版通过 seed 写入，未来支持 Admin UI 调整。
- Rationale: 避免硬编码散落；满足需求文档“可配置最大反省轮次”。

## 2. 技术栈最终选型

| 层 | 选型 |
|------|------|
| 前端框架 | Next.js 14 App Router + TypeScript |
| UI | Ant Design 5（唯一）+ ConfigProvider |
| 客户端状态 | Zustand（仅 UI） |
| 服务端状态 | TanStack React Query v5 |
| 编辑器 | TipTap（基于 ProseMirror） |
| Markdown 预览 | react-markdown + remark-gfm |
| 实时通信 | WebSocket（FastAPI 原生） |
| 后端框架 | FastAPI（Python 3.11+） |
| 任务调度 | Celery + Redis |
| Agent 编排 | LangGraph + PostgresSaver |
| LLM 抽象 | OpenAI 兼容 SDK（minmax / GLM / 任意） |
| 主数据库 | PostgreSQL 16 + JSONB |
| 向量 | pgvector（HNSW） |
| 全文搜索 | PostgreSQL pg_trgm |
| 对象存储 | MinIO（本地） / 阿里云 OSS（生产） |
| 抓取 | httpx + trafilatura |
| 日志 | Loguru |
| 指标 | Prometheus + Grafana |

## 3. 风险与回滚点

| 风险 | 触发条件 | 缓解 |
|------|---------|------|
| LangGraph Checkpoint 与业务 Task 状态错位 | Worker 重启 | Task 状态由业务 DB 权威，Checkpoint 仅做执行恢复 |
| 多 LLM Provider Token 统计口径不一致 | 切换服务商 | `UsageAggregator` 统一归一化到 `{prompt_tokens, completion_tokens, total_tokens}` |
| 知识库导入性能 | 大量 ZIP | 后台异步导入，状态显示进度；超时分块上传 |
| 段落引用错位 | 重写后未重新计算 | 每次生成强制要求模型返回 `paragraph_id → citation` 映射，并校验 |
| 审核返工导致历史丢失 | 覆盖式实现 | `Task → TaskRun → ArticleVersion` 三层分离，返工必新建 Run |

## 4. 后续 Phase 1 任务来源

- `data-model.md`：基于本文档 Key Entities 与 D-05 决策建立字段与关系。
- `contracts/`：基于本文档 D-06 / D-08 决策产出 REST / WebSocket 契约。
- `quickstart.md`：基于本文档 D-09 安全策略产出最小可执行验证路径。