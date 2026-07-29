# CraftInk — Changelog

> 按版本倒序排列。`Unreleased` 段的条目等待下一次发版时并入
> `[X.Y.Z - YYYY-MM-DD]`。

---

## [Unreleased]

### 新增

- **AI 优化 + 写作风格版本链(2026-07-29 reversal)** — 推翻 2026-07-24 的
  "去版本化"决策,恢复版本链并新增 AI 优化能力:

  - **数据模型**: `writing_styles` 改为 *group*(元数据 +
    `current_version_id` 指针,无 `description` 列);新增 `writing_style_versions`
    子表(`description` + `source`[MANUAL/AI/EXTRACTED] + `version_label`)。
    `article_tasks.style_id` → `article_tasks.style_version_id`(FK → versions)。
    迁移 `0014_add_writing_style_versions`(10 步有序 + in-migration
    RAISE 断言 + 真实 downgrade)。
  - **结构修复 B1–B5**(2026-07-24 deversion 留下的 5 个静默数据 bug 全部消除):
    - B1 `draft_only.py`: 任务读取 `style_version_id` 对应的 version + parent style,
      4 条 NotFoundError 路径 + version-drift WARNING,杜绝"静默空文风"。
    - B2 `count_tasks_referencing_style`: JOIN-based(原 direct 比较恒返回 0
      → DELETE 不受保护 → FK 违例 500)。
    - B3 `create_task`: wire-format `style_id` = group id;handler 解析为
      `current_version_id`;group 无 current → 409(非 crash)。
    - B4 `TaskInfoCard`: 读 rich snapshot `task.style`(group + pinned version)。
    - B5 `conftest`: seed style + version + set current_version_id。
  - **新 API**:
    - `GET/POST /v1/styles/{id}/versions`(列表 + 创建版本)。
    - `PATCH /v1/styles/{id}/versions/{vid}/current`(切换首选,guarded UPDATE)。
    - `DELETE /v1/styles/{id}/versions/{vid}`(5-layer guard)。
    - `POST /v1/styles/{id}/optimize`(纯 LLM,不 persist;前端两步
      input→preview→confirm 防双写)。
  - **新提示词**: `prompt.optimize_style.system` 注册到 admin 可编辑表(第 8 条)。
  - **前端**: `OptimizeStyleModal`(两步)、`StyleVersionList`(当前 badge +
    设为首选/删除)、`StyleDetailView` 重写、`TaskInfoCard` rich snapshot。
  - **测试**: 后端 639 unit passed(含 B1 回归 + 版本 5-layer guard + B3 resolution);
    前端 23 unit passed;集成 + e2e spec staged(docker-compose live run)。



- **Settings → 提示词配置**(admin UI 入口 `/settings/prompts`):
  暴露 6 个物理 key(对应 5 条提示词 + 1 个 JSON Schema 描述):

  | Key | 用途 |
  |---|---|
  | `prompt.extract_style.system` | 文风抽取的 system message |
  | `prompt.actor.role_line.drafter` | 撰稿人角色身份行 |
  | `prompt.actor.role_line.reflector` | 评审人角色身份行 |
  | `prompt.actor.role_line.rewriter` | 改写人角色身份行 |
  | `prompt.actor.format.rubric` | 反思自评维度模板(带 `{threshold}` 占位符) |
  | `prompt.schema.markdown_content.description` | `MarkdownContent` JSON Schema 描述 |

  - 持久化复用现有 `system_config` 表(每条 prompt 一行,
    `key='prompt.<namespace>'`, `value_json` 存 `{text, placeholders}`)。
  - 进程内 `PromptCache` 启动时一次性从 DB 加载;`PUT` 写穿内存 dict。
  - 同进程即时生效;Celery worker 进程需要重启才能看到新值(无 pub/sub,
    显式决定,见 `docs/release-checklist.md` §10.2)。
  - `risk_level="advanced"` 条目(`markdown_content.description`)走三道防线:
    metadata 标记 + 服务端 `acknowledge_risk` 校验 + UI 复选框,改坏前必须勾
    选"我已了解此修改会影响 LLM 工具定义"。
  - 后端新增 `apps/api/app/infrastructure/prompts/{registry,cache}.py` +
    `apps/api/app/adapters/http/routes/prompts.py` (REST: `GET /v1/prompts`,
    `GET /v1/prompts/{key}`, `PUT /v1/prompts/{key}`,
    `POST /v1/prompts/{key}/restore`)。
  - 前端新增 `apps/web/features/prompts/PromptsView.tsx` +
    `apps/web/app/(workspace)/settings/prompts/page.tsx` +
    `apps/web/types/prompts.ts` + `usePrompts/usePrompt/useUpdatePrompt/useRestorePrompt`
    hooks + i18n keys(`prompts.*` 命名空间)。

### 文档

- `docs/release-checklist.md` 新增 §10(6 个 key 表格、跨进程语义、
  5 步 recipe、回滚方法、不暴露清单、静态检查清单)。
- `apps/api/app/infrastructure/prompts/README.md` 新增(模块组成、添加
  prompt 步骤、cache miss 安全、lifecycle hooks、validation 规则、测试
  覆盖、已暴露清单)。

### 测试

- 后端单元测试: `test_prompt_registry.py`(19 项 SHA256 守护 + metadata sanity
  + validate_placeholders)、`test_prompt_cache.py`(17 项 load/get/format/set_text)、
  `test_prompts_route.py`(15 项 handler validation)。
- 后端集成测试: `tests/integration/test_prompts_api.py`(13 项 HTTP round-trip)。
- 前端测试: `apps/web/tests/unit/prompts-view.test.tsx`(5 项 hook 接线 +
  advanced-acknowledge 契约)。
- **不变量守护矩阵**(仍绿,逐字未改): `test_role_instruction.py` /
  `test_actor.py` / `test_schema_content_md.py` / `test_llm_call_logger.py` 等
  共 86 项。

### 已知约束

- 单进程可见性:admin 编辑保存只更新同进程 `cache`;Celery worker 进程独立
  加载,**需重启**才能看到新值。
- 默认值来源:本阶段不暴露的 12+ 条提示词继续硬编码在源码
  (见 release-checklist §10.5)。后续如需可单独 plan。

---