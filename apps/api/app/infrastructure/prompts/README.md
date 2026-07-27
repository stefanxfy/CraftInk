# `app.infrastructure.prompts` — 提示词配置后端模块

> Settings → 提示词配置 的服务端实现。admin 通过 UI 编辑 6 个物理 key
> (见 [`docs/release-checklist.md` §10.1](../../../../docs/release-checklist.md))。

## 模块组成

| 文件 | 职责 |
|---|---|
| `registry.py` | 单一真源:`ALL_PROMPTS` 字典 + `public_view()` + `restore_default()` |
| `cache.py` | 进程内 `PromptCache` + 模块单例 `cache` + `schema_description(key)` pydantic 包装器 |

## Adding a new prompt

5 步(同 [`docs/release-checklist.md` §10.3](../../../../docs/release-checklist.md)):

1. **注册**:在 `registry.py` 的 `_PROMPT_SPECS` 元组追加一行新 `PromptSpec`。
   `default` 必须从原代码**逐字**拷贝,任何漂移都会破坏 cache-miss 路径与
   现有不变量测试。

2. **替换消费点**:把硬编码常量换成 `cache.get(key)`。

3. **同步更新 snapshot**:`tests/unit/test_prompt_registry.py` 里
   `EXPECTED_KEYS` 与 `EXPECTED_HASHES` 各加一行(sha256 hash 从
   `python -c "import hashlib;print(hashlib.sha256(default.encode()).hexdigest())"` 拿)。

4. **前端**:UI 自动通过 `GET /v1/prompts` 拉取所有 key — 不需要前端改动。
   只有在描述文案需要更新时改 `apps/web/features/settings/SettingsView.tsx`。

5. **文档**:`docs/release-checklist.md` §10.1 表格追加一行;本文档末尾
   "已暴露清单" 也加一行。

## Cache miss safety

- `cache.get(key)` 在 miss 时**永远**回退到 `registry.restore_default(key)`,
  并 log 一条 warning(去重)。管道绝不会因为某条 prompt 未载入而崩。
- `schema_description(key)` 是 pydantic `Field(description=...)` 的薄包装,
  fallback 与 `get` 相同。

## Lifecycle hooks

- `app/main.py::lifespan` 在 Redis bridge 之后、`yield` 之前调
  `cache.load(session=...)`,失败仅 warning 不阻断启动。
- `app/infrastructure/celery/app.py::worker_ready` 信号同步加载,每个 worker
  进程独立维护自己的 cache。
- admin 编辑保存后只更新同进程的 cache;**worker 进程需要重启**才能看到新值。
  没有 pub/sub(显式决定,见 release-checklist §10.2)。

## Validation rules

| 规则 | 触发 | HTTP code |
|---|---|---|
| `text` 非空 | pydantic `min_length=1` | 422 |
| `risk_level == "advanced"` 未勾确认 | handler 校验 | 422 (code=`ADVANCED_PROMPT_REQUIRES_CONFIRMATION`) |
| 未知 key | handler 校验 | 404 |

## 测试覆盖

- `tests/unit/test_prompt_registry.py` — 6 个 default 的逐字 SHA256 守护 + metadata sanity + public_view + restore_default
- `tests/unit/test_prompt_cache.py` — load / get / set_text / schema_description 全路径
- `tests/unit/test_prompts_route.py` — handlers 的 validation 分支全覆盖
- `tests/integration/test_prompts_api.py` — HTTP round-trip + 写穿 cache

## 已暴露清单(本阶段)

| Key | 风险 | 来源行 |
|---|---|---|
| `prompt.extract_style.system` | safe | `app/application/commands/extract_style.py:38-42` |
| `prompt.actor.role_line.drafter` | safe | `app/infrastructure/langgraph/nodes/_state.py:194-199` |
| `prompt.actor.role_line.reflector` | safe | `app/infrastructure/langgraph/nodes/_state.py:200-204` |
| `prompt.actor.role_line.rewriter` | safe | `app/infrastructure/langgraph/nodes/_state.py:205-212` |
| `prompt.actor.format.rubric` | moderate | `app/infrastructure/langgraph/nodes/_state.py:153-164` |
| `prompt.schema.markdown_content.description` | **advanced** | `app/infrastructure/langgraph/schemas.py:49-58` + `:76-85` |

## 本阶段不暴露清单

参见 [`docs/release-checklist.md` §10.5](../../../../docs/release-checklist.md)。
