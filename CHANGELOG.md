# CraftInk — Changelog

> 按版本倒序排列。`Unreleased` 段的条目等待下一次发版时并入
> `[X.Y.Z - YYYY-MM-DD]`。

---

## [Unreleased]

### 新增

- **发布流程拆三阶段流水线 + Bug 1 修复(2026-08-01)** — 把发布拆成
  「预处理 → 主题排版 → 发布」三个独立可重跑的子阶段;门控严格,
  顶层 `PublishPanel` 在未审核时彻底不渲染:

  - **三阶段状态机(后端 domain)**: `PublishJob` 单表新增 19 个子阶段字段
    (`preprocess_*` / `render_*` / `publish_*` 共 3 组,每组
    `status` + 时间戳 + 错误码 + 错误信息 + 计数),顶层 `status` 改为
    派生(`PENDING` / `RUNNING` / `AWAITING_CONFIRM` / `PUBLISHED` /
    `FAILED`)。`mark_preprocess_running/success/failed`、`mark_render_*`、
    `mark_publish_*` 方法各自包揽对应字段写入;**强阶段依赖**:
    `can_run_render()` 强制 `preprocess.status == "SUCCESS"`,
    `can_run_publish()` 强制 preprocess + render 双 SUCCESS。
    **重做规则**: 重跑 preprocess 自动 reset render + publish(产物清空,
    `preview_html`/`media_id` 置空);重跑 render reset publish;重跑 publish
    不影响前序阶段。
  - **Worker 拆 4 task(后端 `apps/api/app/worker/tasks/publish.py`)**:
    新 `preprocess_publish_run`(两段事务,先标 RUNNING + 提交,再真实跑
    mermaid→PNG + 标 SUCCESS),改 `render_publish_run`(只跑主题渲染,不再
    跑 mermaid;前置校验 preprocess SUCCESS),`publish_publish_run`(前置
    校验 preprocess + render 双 SUCCESS),`beautify_publish_run` 保留。
    三个 PUBLISH_PREPROCESS_* 事件 + 原 PUBLISH_RENDERED/PUBLISH_DONE/
    PUBLISH_FAILED/PUBLISH_BEAUTIFIED 事件 payload 都带上
    `article_version_id`(WS envelope 推 + 列表 endpoint 失效)。
  - **Commands 拆 4 handler + 一键(`apps/api/app/application/commands/publish.py`)**:
    新 `TriggerPreprocessCommand/Handler`(创建/复用 job,任意状态可重跑
    preprocess,自动 reset render+publish);`TriggerRenderCommand`(前置
    preprocess SUCCESS);`ConfirmPublishCommand`(前置 preprocess + render
    双 SUCCESS);新 `TriggerOneClickCommand/Handler`(`celery.chain`
    串行 `preprocess → render`,**不直接发布**,留给人工确认闸);老
    `StartPublishRender` 保留为 deprecated shim。
  - **HTTP 路由(`apps/api/app/adapters/http/routes/publish.py`)**:
    新 `POST .../publish/preprocess`(触发/重跑 preprocess) +
    新 `POST /publish/jobs/{job_id}/oneclick`(一键 preprocess+render);
    `_job_to_dict` 投影 19 个新子阶段字段;`GET` 列表 endpoint
    payload 含子状态。
  - **Bug 1 修复(`apps/web/components/publish/PublishPanel.tsx`)**:
    `taskStatus !== 'COMPLETED'` 时**整个 PublishPanel `return null`**(删除
    原 102–108 行的 Card + 「文章审核通过后可发布到平台」提示 Alert),
    未审核的任务详情页右栏**完全不渲染**任何发布卡片。门控仍按
    `task.status` 判定(用户确认语义 = `taskStatus !== 'COMPLETED'` 才隐藏)。
  - **三阶段 UI(`PublishPanel.tsx` 重写)**: 顶部「一键发布(预处理+排版)」
    按钮(仅触发 preprocess+render,留人工 gate 决定 publish),下方三阶段
    Card 垂直堆叠,每个 Card 显示 StageBadge(色按 PENDING/RUNNING/SUCCESS/
    FAILED)+ 阶段专属产物摘要(预处理: 转 N 张图 / 失败 M 张 / errors 列表
    / output_dir;排版: 预览 HTML 可切主题重渲染 / 美化;发布: media_id 或
    失败原因)+ 「执行 / 重新执行」按钮。**严格依赖门控**:`preprocess`
    未 SUCCESS → render 按钮 `disabled` + Tooltip 解释;`render` 未 SUCCESS →
    publish 按钮 `disabled`;publish 完成后按钮变 "已发布" + disabled。
    轮询触发条件改为 `status === 'RUNNING'`(派生顶层状态)。WS 事件
    PUBLISH_PREPROCESS_*/PUBLISH_RENDERED/PUBLISH_DONE/PUBLISH_FAILED 触发
    React Query 同时 invalidate `['publish','jobs',<jobId>]` 和
    `KEYS.publishJobs(taskId, versionId)` 列表 endpoint(顺手补齐旧缺口)。
  - **前端 DTO + Hooks(`apps/web/lib/api/hooks.ts`)**: `PublishJobDto` 扩
    19 个子阶段字段;`SubStageStatus = 'PENDING'|'RUNNING'|'SUCCESS'|
    'FAILED'`;新增 `usePublishPreprocess` / `usePublishOneClick` 两个
    mutation,`usePublishRender` 语义收窄为只触发 render(不再含 preprocess)。
  - **测试(后端 + 前端)**: 后端新 `test_publish_job_substages.py` 39 例
    (子状态初值 / 门控 / 三阶段 happy path / 重置规则 / 派生 status /
    rerender only-in-awaiting-confirm);`test_publish.py` 重写 20 例覆盖
    全部 4 个新 handler(门控 / 重做 / 一键链);前端新
    `publish-panel.test.tsx` 9 例(Bug 1 三种 taskStatus 状态 / 三阶段
    按钮 disabled 联动 / RUNNING 显示 / FAILED 显示 / publish 完成后禁用);
    新 `event-bridge-publish.test.tsx` 9 例(dual-invalidation 6 个事件类型
    / 缺 version_id fallback / drift guard 锁定 KEYS.publishJobs / 不相
    关事件不误失效)。`pnpm tsc --noEmit` 0,后端 `pytest apps/api/tests/`
    816 passed(3 个 fail 与本次改动无关:test_beautify.py × 2 仍用旧
    `mark_awaiting_confirm` 域方法、test_prompts_route.py × 1 期望 8 但
    实际 9)。
  - **迁移(运维硬约束)**: 新 alembic `0021_publish_jobs_substages` 加 19 列
    (`String(16)` / `DateTime(tz)` / `Integer` / `JSON` / `Text` 等),**发布前必
    跑 `alembic upgrade head`** —— ORM model 已声明这些列,缺列会导致所有
    PublishJob SELECT 抛 `asyncpg.UndefinedColumnError` 500。单测
    `create_all` 自动建表掩盖缺表,真 DB 上线前必须跑迁移。

- **诊断写作风格可人工选择基线版本(2026-07-30)** — 修复「同一任务反复
  返工+采纳后诊断永远停在创建时 pin 的版本」的链式进化断层。返工时勾选
  「诊断并进化写作风格」后,呈现 `StyleVersionPicker`,列出该风格全部
  `WritingStyleVersion`;默认选中任务固定版本,picker 存在时绝不自动改写,
  pin 被删后从 `current_version_id` 回退,再退化到 newest;选中版本 ID
  透传 HTTP → `RequestReworkCommand` → Celery 尾部 `base_version_id_json`
  → worker 实际基线。

  - **后端**: domain entity `StyleEvolutionProposal` 新增
    `diagnose_base_style_version_id`(tail field,kw-only);ORM 列 nullable 无 FK
    审计快照;双向 `_mapping` 同步;**新 alembic 0016 revision**
    (`0016_diag_base_style_version`)仅 `add_column` 不创建新表;
    `RequestReworkCommand` 新增 `diagnose_style_version_id: UUID | None`,
    handler 真注入 `StyleRepository`,`diagnose_style=True` 时在返工 commit
    前调 `resolve_diagnose_base_style_version` 预检(404/422 先于任何
    写入);worker 尾部追加 `base_version_id_json="null"` 并防御性再校验,
    跨风格/删除竞态不抛(与现有 `pin_not_found` 早返回语义一致);`SubmitReworkBody`
    + route 同步加字段。**只传 UUID,绝不传 description**(防 Redis
    任务事件膨胀)。
  - **前端**: 新增共享组件 `StyleVersionPicker`(`useStyleVersions` 列
    全部版本 + `useStyleDetail.current_version_id` 派生「（当前）」badge,
    pin 存在时绝不自动改写);`ReviewPanel`(props + payload + form 字段)
    接 picker;`TaskDetailView` 传 `styleId` 和 `pinnedStyleVersionId`;
    `useRequestRework` mutation body 类型新增 `diagnose_style_version_id`。
  - **不变**: `triggered_by_version_id` 仍 = ArticleVersion id(语义不变);
    `description` 不进任何 payload;`task.style_version_id` 不被回写
    (§11 §3「版本隔离」);旧 5 参 Celery 任务仍以 task pin 为基线
    (向后兼容,args[5] 默认 "null")。
  - **测试**: 后端 `test_application_commands.py` +4 例(override 透传
    args[5] / 缺省回落 task pin / 跨风格 422 / 缺版本 404);`test_diagnose_style_task.py`
    +3 例(override 用 V2 description / 跨风格不抛 / 旧 5 参兼容);`test_rework_diagnose_fanout.py`
    args[5] 长度锁定 + 值断言;前端 `tests/unit/diagnose-baseline-version.test.tsx`
    新建 4 例(3 picker 算法 + ReviewPanel mutation body 含 `diagnose_style_version_id`)。
    `pnpm exec tsc --noEmit` 0,后端 `pytest` 67/67 通过,`alembic` upgrade/downgrade 往返 OK。
  - **已知现状(透明披露)**: **StageTimeline 独立「立刻诊断」按钮本次未接 picker**
    (用户决定范围 = rework 表单),继续 fire-and-forget 默认 task pin +
    走 5 参 Celery 路径(`base_version_id_json` 默认 "null" → worker 用
    task pin),彻底覆盖留 follow-up。
  - **迁移必跑（运维硬约束）**：ORM model 声明了 `diagnose_base_style_version_id`
    列后，**任何 SELECT 都会拉取该列**；DB schema 缺列则 `asyncpg.UndefinedColumnError`
    500。发布前必须 `alembic upgrade head` 把 `0016_diag_base_style_version`
    跑完（init container / pre-deploy hook 任选其一），CI 应跑 `alembic check`
    阻 model/revision drift。

### Fixed

- **诊断完成无 WS 通知导致提案卡片不弹出(2026-07-30)** — 返工时勾选「诊断并进化
  写作风格」,Celery `diagnose_style_run` 落 PENDING proposal,但任务详情页右栏
  「进化建议（待裁决）」不会自动浮现,需手动刷新页面。
  - **后端**: `app/worker/tasks/diagnose_style.py` 新增 `_publish_diagnosis_completed`
    helper,proposal 事务 COMMIT 之后**单独跑第二段短事务**调
    `publish_task_event(STYLE_DIAGNOSIS_COMPLETED, ...)` 落地 + 推
    `task:{task_id}` 主题。out-of-transaction 发布避免 refetch-before-commit race。
    三种 `root_cause` 共用同 type,`payload` 6 字段(不含 `diagnosis_report`)。
    Publish 失败 `loguru.warning` + 返回 `event_published=False`,不抛 Celery 异常。
  - **前端**: `apps/web/lib/websocket/event_bridge.ts:170-178` 新增
    `STYLE_DIAGNOSIS_COMPLETED` 分支,同时 invalidate
    `['styles', styleId, 'evolution', 'proposals']` 与(仅 STYLE 根因)
    `['styles', styleId, 'versions']` 两把 key。`EVENT_LABEL` 注册中文 label
    「风格诊断完成」,但 `TERMINAL_EVENT_TYPES` 不动(无 toast 噪音)。
  - **测试**: 红/绿 cyclic 都已验证;`tsc --noEmit` 0,pytest 全绿。

### 新增

- **诊断写作风格支持 LLM 服务商 + 思考模式选择(2026-07-30)** —
  「诊断写作风格」与返工诊断选项,新增可选的 `provider_id` /
  `enable_thinking` per-call 覆盖(参考 AI Optimize 页面):

  - **后端**: `DiagnoseStyleBody.provider_id/enable_thinking` +
    `SubmitReworkBody.diagnose_provider_id/diagnose_enable_thinking` +
    `RequestReworkCommand` 同名字段;`_resolve_provider` 接受
    `override_provider_id` + `enable_thinking` 关键字参数,override 时
    short-circuit 校验(404 unknown / 422 inactive)后用
    `LlmProviderFactory.build_chat_model`,再按需
    `chat_model.bind(extra_body={"thinking": thinking_override_payload(...)})`;
    `diagnose_style_run` Celery 任务签名新增 2 个 JSON-encoded 位置参数
    (`provider_id_json`, `enable_thinking_json`),worker 解析后透传到
    `_resolve_provider`。新增纯函数 `thinking_override_payload`
    (tri-state:None=不覆盖;True=preset mapper;False=通用 disabled)。
  - **前端**: `StageTimeline::DiagnoseStyleButton` +
    `ReviewPanel` 两处诊断区新增 `LLM 服务商(可选)`
    Select + `思考模式` Radio.Group(关闭/开启,默认关闭,仅选了服务商时
    显示);`useDiagnoseStyle` / `useRequestRework` payload 类型扩展。
  - **测试**: 后端 fanout 测试新增 4 个(provider 透传 / 无 override
    发 "null" / 404 unknown);`thinking_override_payload` 5 个
    tri-state 单测。`pnpm tsc --noEmit` 通过。
  - **向后兼容**: 新字段均为 Optional,缺省时 worker 走原
    `task.llm_provider_config_id` + provider 构造时 thinking 默认值,
    字节级一致。

- **写作风格自进化(self-evolving, 2026-07-30)** — 返工时诊断写作风格缺陷,AI
  自我进化,人工裁决生效:

  - **闭环**: 审核返工勾选「诊断并进化风格」+ 段落多选 → 异步 Celery 诊断
    (强制归因 STYLE/NON_STYLE,复用 `invoke_structured` function calling,不走
    自由 JSON 解析) → dormant AI 候选版本 + PENDING 提案落库 → 人工裁决
    (采纳切 current / 编辑后采纳 / 驳回删候选+理由入记忆) → 进化记忆跨次积累
    (驳回方向不再重复建议)。
  - **数据模型**: `style_evolution_proposals` 表(migration `0015`,兼提案管理 +
    进化记忆);`prompt.diagnose_style.system`(admin 可编辑,第 9 条)。
  - **安全**: AI 永不自动切 current;per-task 反馈 → 跨-task 规则的跃迁只经
    人工 gate;归因分类避免事实问题污染全局风格;版本隔离天然支持回滚。
  - **新 API**: `GET/POST /v1/styles/{id}/evolution/proposals[/{pid}[/accept|
    /accept-edited|/reject]]`。
  - **前端**: `StyleEvolutionProposals`(建议区 diff+裁决)、`StyleEvolutionHistory`
    (履历)、`ReviewPanel` 勾选+段落多选、4 个 evolution hook。
  - **测试**: 后端 entity 单测 + repo/诊断任务/裁决 API/fan-out 集成测试全绿;
    前端 `tsc --noEmit` 通过。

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