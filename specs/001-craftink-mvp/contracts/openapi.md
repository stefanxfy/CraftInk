# OpenAPI 概览：CraftInk MVP REST

> 详细字段见 `data-model.md`。本文件只描述每个端点的输入/输出骨架。

## 通用响应

```json
{
  "data": {},
  "meta": { "request_id": "uuid" }
}
```

错误响应（HTTP 非 2xx）：

```json
{
  "error": {
    "code": "VALIDATION_ERROR",
    "message": "topic 不能为空",
    "field": "topic"
  }
}
```

## 任务

### POST /v1/tasks

请求：

```json
{
  "topic": "写一篇 LangGraph 入门",
  "max_reflection_rounds": 2,
  "web_search_enabled": false,
  "use_knowledge_base": true,
  "selected_material_ids": ["uuid"],
  "style_id": "uuid",
  "llm_provider_config_id": "uuid"
}
```

响应：

```json
{
  "data": {
    "id": "uuid",
    "topic": "...",
    "status": "QUEUED",
    "created_at": "..."
  }
}
```

### GET /v1/tasks

查询参数：`status, sort, order, page, page_size, keyword`

### POST /v1/tasks/{taskId}/cancel

请求：

```json
{ "reason": "不再需要" }
```

响应：当前 TaskRun 状态变更。

## 文风

### POST /v1/styles/extract

请求：

```json
{
  "material_ids": ["uuid", "uuid"],
  "user_hint": "关注叙事节奏与意象密度"
}
```

`material_ids` 必须非空、且全部为知识库中 `status=READY` 的素材；后端
逐个拉 chunks(按 `ordinal` 升序拼接)再交给 LLM。素材缺失返回 404,非
READY 返回 422 并附 `details.not_ready`。响应：

```json
{
  "data": {
    "suggested_name": "技术散文",
    "description": "...",
    "features": [ "长短句交替", "段落较短" ]
  }
}
```

### POST /v1/styles

请求：

```json
{
  "name": "技术散文",
  "description": "...",
  "version_label": "v1"
}
```

创建一个 style *group* + 同事务内创建首个 `source=MANUAL` 的 version,并把
`current_version_id` 指向它。响应是 detail 形状(含 `current_version` 快照)。

> **2026-07-29 reversal**:`POST /v1/styles/{id}/optimization-proposals` 已
> **废弃**(它在 2026-07-24 deversion 时连同一整张 proposal 表被删了)。AI 优化
> 改走下方两步式 `/optimize` + `/versions`。

### GET /v1/styles/{id}/versions

列出某 style 的全部版本,`created_at DESC`(最新在前)。响应:

```json
{
  "data": [
    {
      "id": "uuid",
      "writing_style_id": "uuid",
      "description": "...",
      "source": "AI",
      "version_label": "AI 优化 v1",
      "created_at": "2026-07-29T...",
      "created_by": null
    }
  ]
}
```

### POST /v1/styles/{id}/versions

创建新 version。`source` 可选 `MANUAL`(默认)/`AI`/`EXTRACTED`;
`set_as_current` 默认 true(新版本同时成为该风格的当前生效版本)。

```json
{
  "description": "...",
  "source": "AI",
  "version_label": "AI 优化 v1",
  "set_as_current": true
}
```

### PATCH /v1/styles/{id}/versions/{version_id}/current

切换当前生效版本。guarded UPDATE:`version_id` 必须属于该 style,否则 404;
并发竞态返回 409。响应 `{"data": {"ok": true}}`。

### DELETE /v1/styles/{id}/versions/{version_id}

5-layer guard:
1. style 不存在 → 404
2. version 不存在 → 404
3. version 属于其他 style → 404
4. version 是当前首选 → 409(先切换到别的版本)
5. version 被某 task 引用 → 409(任务快照不可变)
6. 该 style 只剩这一个 version → 409(会让 current 指针悬空)

成功返回 204 No Content。

### POST /v1/styles/{id}/optimize

**纯 LLM 调用,不落库**。前端预览 `suggested_description` 后,
再用 `POST /v1/styles/{id}/versions`(source='AI')提交。这种两步式设计
防止用户取消预览时留下孤儿 version(dual-write bug 的结构性修复)。

请求:

```json
{
  "user_input_text": "压缩到 80 字以内,语气更克制",
  "provider_id": "uuid",
  "enable_thinking": false,
  "max_tokens": 2048
}
```

响应:

```json
{
  "data": {
    "suggested_description": "..."
  }
}
```

## 知识库

### POST /v1/materials/markdown

`multipart/form-data`：

- `file`: .md
- `directory_id`: uuid
- `tags`: csv

### POST /v1/materials/web

```json
{
  "url": "https://...",
  "directory_id": "uuid",
  "tags": ["llm"]
}
```

错误码：

- `URL_NOT_ALLOWED`：命中内网/受限地址
- `FETCH_TIMEOUT`：抓取超时

### POST /v1/materials/project

`multipart/form-data`：

- `file`: .zip
- `directory_id`: uuid

错误码：

- `ZIP_PATH_TRAVERSAL`
- `ZIP_TOO_LARGE`

## 审核

### POST /v1/article-versions/{id}/reviews

```json
{
  "score": 92,
  "comment": "整体不错，第二段可以更简洁",
  "rating_detail": {
    "factuality": 95,
    "style_match": 90,
    "readability": 92
  },
  "decision": "APPROVE"
}
```

`decision = REQUEST_REWORK` 时：

```json
{
  "decision": "REQUEST_REWORK",
  "rework_suggestion": "请补充第三章的事实引用",
  "requested_reflection_rounds": 3
}
```

### POST /v1/article-versions/{id}/transfer

```json
{ "directory_id": "uuid" }
```

## LLM 配置

### POST /v1/llm-providers

```json
{
  "display_name": "我的 OpenAI 兼容",
  "preset_key": "CUSTOM",
  "base_url": "https://api.example.com/v1",
  "api_key": "sk-...",
  "model_name": "gpt-4o-mini",
  "temperature": 0.7,
  "max_tokens": 2048,
  "timeout_seconds": 60,
  "allow_private_network": false
}
```

响应（密钥仅此一次回显明文）：

```json
{
  "data": {
    "id": "uuid",
    "display_name": "...",
    "api_key_masked": "sk-***xyz",
    "test_connection": "OK"
  }
}
```