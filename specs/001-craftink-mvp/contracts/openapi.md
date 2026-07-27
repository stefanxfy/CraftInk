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
  "description": "..."
}
```

### POST /v1/styles/{id}/optimization-proposals

请求：

```json
{
  "review_ids": ["uuid"]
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