# API & WebSocket Contracts: CraftInk MVP

**Feature**: `001-craftink-mvp`
**Created**: 2026-07-19

> 本目录列出与前端对接的所有接口契约。实现阶段必须严格遵循，任何破坏性变更需升级 `/v1` → `/v2`。

## 1. 设计原则

- 资源路径使用复数名词：`/tasks`, `/styles`, `/materials`, `/reviews`。
- 所有写操作走 Command 风格（明确意图 + 幂等键）。
- WebSocket 只发事件，不缓存业务状态；客户端必须能在断线后通过 REST 重新拉取快照。
- 错误响应统一格式：

```json
{
  "error": {
    "code": "VALIDATION_ERROR",
    "message": "topic 不能为空",
    "field": "topic"
  }
}
```

## 2. REST API 摘要

> 完整定义见 [openapi.md](./openapi.md)。

### 任务与运行

| 方法 | 路径 | 说明 |
|------|------|------|
| GET | /v1/tasks | 列表 + 筛选 + 排序 |
| POST | /v1/tasks | 创建任务 |
| GET | /v1/tasks/{taskId} | 任务详情 |
| POST | /v1/tasks/{taskId}/cancel | 取消 |
| GET | /v1/tasks/{taskId}/runs | 运行历史 |
| GET | /v1/tasks/{taskId}/runs/{runId} | 单次运行 |

### 文章与引用

| 方法 | 路径 | 说明 |
|------|------|------|
| GET | /v1/article-versions/{id} | 文章版本详情 |
| GET | /v1/article-versions/{id}/paragraphs | 段落列表（含 paragraphId） |
| GET | /v1/article-versions/{id}/citations | 段落引用列表 |
| GET | /v1/citations/{id}/source | 引用源详情（素材片段或网页） |

### 文风

| 方法 | 路径 | 说明 |
|------|------|------|
| GET | /v1/styles | 文风列表 |
| POST | /v1/styles/extract | 从参考文章提取文风 |
| POST | /v1/styles | 创建文风（手动） |
| GET | /v1/styles/{id} | 文风详情 |
| PATCH | /v1/styles/{id} | 编辑文风 |
| DELETE | /v1/styles/{id} | 删除（被引用时禁止） |
| GET | /v1/styles/{id}/optimization-proposals | 优化建议列表 |
| POST | /v1/styles/{id}/optimization-proposals | 基于评价触发建议 |
| POST | /v1/style-optimization-proposals/{id}/accept | 采纳 |
| POST | /v1/style-optimization-proposals/{id}/reject | 拒绝 |

### 知识库

| 方法 | 路径 | 说明 |
|------|------|------|
| GET | /v1/materials | 素材列表/搜索 |
| POST | /v1/materials/markdown | 上传 Markdown |
| POST | /v1/materials/web | 抓取网页 |
| POST | /v1/materials/project | 上传源码 ZIP |
| GET | /v1/materials/{id} | 素材详情 |
| DELETE | /v1/materials/{id} | 软删 |
| GET | /v1/directories | 目录树 |

### 审核与返工

| 方法 | 路径 | 说明 |
|------|------|------|
| POST | /v1/article-versions/{id}/reviews | 提交审核 |
| POST | /v1/article-versions/{id}/rework | 显式请求返工 |
| POST | /v1/article-versions/{id}/transfer | 转存到知识库 |

### LLM 配置

| 方法 | 路径 | 说明 |
|------|------|------|
| GET | /v1/llm-providers | 服务商列表（不返回密钥） |
| POST | /v1/llm-providers | 新增服务商（保存前自动连通性测试） |
| PATCH | /v1/llm-providers/{id} | 更新 |
| DELETE | /v1/llm-providers/{id} | 删除 |
| POST | /v1/llm-providers/{id}/test-connection | 测试连通性 |

## 3. WebSocket 事件

连接地址：`/ws/tasks/{taskId}`，支持多任务订阅。

### 事件信封

```json
{
  "event_id": "uuid",
  "task_id": "uuid",
  "run_id": "uuid",
  "type": "REFLECTION_COMPLETED",
  "sequence": 42,
  "occurred_at": "2026-07-19T10:00:00Z",
  "payload": { }
}
```

### 事件清单

| type | payload 摘要 |
|------|------------|
| TASK_CREATED | { task } |
| TASK_QUEUED | { } |
| RUN_STARTED | { run } |
| DRAFT_GENERATED | { article_version_id, version_index } |
| PARAGRAPH_STREAMED | { paragraph_id, ordinal, content_md } (paragraph_mode=True 分段生成逐段推送;run_id 在信封顶层,前端按 run_id+ordinal 累积,DRAFT_GENERATED/STAGE_COMPLETED 后对账) |
| REFLECTION_STARTED | { round_index } |
| REFLECTION_COMPLETED | { round_index, article_version_id, summary } |
| ARTICLE_WAITING_REVIEW | { article_version_id, ai_review } |
| REVIEW_SUBMITTED | { review } |
| TASK_REWORK_REQUESTED | { new_run_id } |
| TASK_COMPLETED | { } |
| TASK_FAILED | { code, message } |
| TASK_CANCELLED | { } |
| USAGE_UPDATE | { prompt_tokens, completion_tokens, total_tokens, elapsed_ms } |

## 4. 幂等与重放

- 所有 POST/PATCH 接口支持 `Idempotency-Key` Header。
- 客户端断线后：
  1. 重连 WS；
  2. 拉取最新任务快照（GET /v1/tasks/{id}）；
  3. 拉取事件序列（GET /v1/tasks/{id}/events?since={seq}）补齐缺失事件；
  4. 仍未追上 → 显示“连接恢复中”提示。

## 5. 安全与限制

- API Key 仅在 POST/PATCH 时回显一次明文（用于复制到剪贴板），再次读取仅返回 masked（`sk-***xxx`）。
- base_url 校验见 research.md D-06。
- 上传限制：
  - Markdown ≤ 5MB
  - ZIP ≤ 200MB
  - 单批最多 50 个素材
- 速率限制：每用户每分钟 120 请求（任务创建类 30 请求/分钟）。