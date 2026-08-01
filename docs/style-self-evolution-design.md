# 写作风格自进化（Self-Evolving Writing Style）— 设计文档

> **状态**：已确认设计（2026-07-29），待实现。本文档是实现的 **hard constraint**
> （参见反偷懒规则 §2）。偏离本文档任意决策前必须与作者 confirm。
> **作者**：xufanyun + Claude
> **关联**：建立在 2026-07-29 写作风格「group + versions」逆转架构之上。

---

## 1. 背景与目标

### 1.1 问题
文章任务到达 `WAITING_REVIEW` 后进入人工审核。当人工认为当前正文不满意、提交返工
（`WAITING_REVIEW → REWORKING → QUEUED`，创建新 TaskRun）时，往往根因是**生成的文章
与写作风格要求有出入**——可能是写作风格描述（description）本身有疏漏、不够准确、不够具体。

当前系统里，返工建议（`Review.rework_suggestion`）和 AI 自评意见（`ReflectionRound`）
**只影响本次/本任务的生成**（注入 drafter/rewriter 的 system prompt + 任务级 `task_memory`），
**永远不会回流到 `StyleVersion.description`**。也就是说：同一份写作风格会在不同文章上
反复犯同样的错，**风格本身无法从人工反馈中学习**。

### 1.2 目标
让写作风格能**自我诊断、自我进化**：

1. 人工返工时，由 AI 诊断「这次返工的根因是不是出在写作风格描述上」；
2. 若是风格问题，AI 定位 description 的具体缺陷、给出证据、产出优化后的 description 候选；
3. 候选作为**待确认提案**挂到写作风格下（dormant 版本，不自动生效）；
4. 由**人工裁决**：是否认可 AI 找到的问题、是否认可优化内容；
5. 认可则进化生效（设为当前版本，影响未来所有用此风格的文章）；驳回则把驳回理由
   记入**进化记忆**，未来诊断不再重复提已被驳回的方向——风格越用越准。

### 1.3 非目标（本期不做）
- AI 自动切换当前版本（进化**永远**经人工 gate，见 §11）。
- 跨任务的批量返工聚合诊断（本期诊断输入仅用本次返工；进化记忆另算，见 §8）。
- AI 预标「疑似有问题段落」供人工确认（未来增强，不在本期 plan）。

---

## 2. 现状与缺口

### 2.1 现成可复用的积木

| 能力 | 现成积木 | 位置 |
| --- | --- | --- |
| 写作风格版本机制 | `WritingStyle`(group) + `StyleVersion`(description 行) + `current_version_id` 指针 | `app/domain/style/style.py:161,214` |
| 版本来源枚举 | `source ∈ {MANUAL, AI, EXTRACTED}` | `app/domain/style/style.py:210` |
| **版本写入口（唯一）** | `CreateVersionHandler`（校验 + `add_version` + 可选 `set_current_version` + 发事件） | `app/application/commands/style_versions.py:60-125` |
| 切换当前版本（原子） | `StyleRepository.set_current_version` 单条 guarded UPDATE（membership 校验 + 写入原子，并发安全） | `app/adapters/persistence/style_repository.py:182-206` |
| AI 改风格的纯函数范式 | `OptimizeStyleHandler`（注入 chat_model，不碰 repo/event，宽容透传 LLM 回复） | `app/application/commands/optimize_style.py:134` |
| 任务 pin 具体版本 | `article_tasks.style_version_id`（已 pin，进化后旧任务不受影响） | `app/domain/task/article_task.py:84` |
| 段落稳定锚点 | `ArticleParagraph.paragraph_id`（p1/p2/p3，逐段生成/改写复用） | `app/infrastructure/langgraph/schemas.py:61-70` |
| 返工建议权威源 | `Review.rework_suggestion`（落 Review 表，**非** `/rework` 入参） | `app/domain/task/review.py:49` |
| 历史反馈聚合范式 | `_collect_task_memory`（已能合并 Review + ReflectionRound） | `app/infrastructure/langgraph/draft_only.py:105-182` |
| prompt 热更新 | `registry.py` 加 `PromptSpec` + admin 经 `system_config` 覆盖 + Celery per-task reload | `app/infrastructure/prompts/registry.py`、`cache.py` |
| 前端两步确认流 | `OptimizeStyleModal`（候选可编辑 → 确认 → set_as_current） | `apps/web/components/style/OptimizeStyleModal.tsx` |
| 前端版本 diff | `StyleVersionDiffModal`（行级 diff，纯前端算） | `apps/web/components/style/StyleVersionDiffModal.tsx` |

### 2.2 核心缺口（本期要补的**唯一**新管线）
**`Review / 返工 → StyleVersion.description` 的反馈回路完全不存在**。grep 风格模块对
Review/Reflection 零命中。本期工作 = 把上面这些积木连成一条「返工 → 诊断 → 提案 →
裁决 → 进化 + 记忆」的闭环，并新增一张 `style_evolution_proposals` 表 + 一个
`diagnose_style` prompt/handler。**不发明新地基。**

### 2.3 关键架构事实（实现时必须遵守）
- 返工是**两步式**：`POST /{version_id}/reviews`（`SubmitReviewHandler` 落 Review 行，含
  `rework_suggestion`）→ `POST /{version_id}/rework`（`RequestReworkHandler` 启动新 run）。
  `/rework` body 里的 `rework_suggestion` 是**孤儿字段**（只进事件流，不落库）。
  → **诊断读权威源必须查 Review 表**（`ReviewRepositoryImpl.latest_for_task`）。
- 风格 description 只能被 4 个命令改：`style_crud`(create/update)、`style_versions`(
  `CreateVersionHandler`)、`optimize_style`、`extract_style`。**进化落版本必须走
  `CreateVersionHandler`**，不得另开写路径。
- 系统教训（**重要区分**）：`response_format=json_schema` / `with_structured_output` 会炸
  （`extract_style` 422 regression）—— 它们把 JSON 要求混进**文本通道**，admin 改 prompt
  让 LLM 输出纯 Markdown 时 `json.loads` 失败。→ 诊断**既不用** `with_structured_output`
  /`response_format`，**也不用**自由文本 JSON 解析。→ 诊断**用** `bind_tools`+`tool_choice`
  （function calling），走 API **独立的 `tools` 通道**，结构由 tool schema 强制，admin 改
  system prompt 不破坏结构化输出。这是 reflection graph 已验证的方案（`invoke_structured`，
  见 §5.2/§5.4）。

---

## 3. 完整闭环

```
[审核页] 人工返工, 勾选「诊断并进化写作风格」, 段落级多选有问题片段(或全选)
   │  SubmitReworkBody += diagnose_style: bool, diagnose_paragraph_ids: list[str]|None
   ▼
[RequestReworkHandler] 返工 run 照常启动(返工生成零阻塞)
   │  └─► 若 diagnose_style=True → fan-out 异步 Celery 任务 diagnose_style_task
   ▼
[diagnose_style_task]
   组装输入:
     • 当前 StyleVersion.description            (被诊断对象)
     • 本次 Review.rework_suggestion            (人为何不满, 权威源=Review表)
     • 本次被返工正文的【选中段落】content_md    (反例证据; paragraph_id 过滤; None=全文)
     • 该风格的【进化履历摘要】                  (历史已采纳/已驳回方向, 见 §8)
   ▼
[DiagnoseStyleHandler] 纯函数(仿 OptimizeStyleHandler), 调 LLM, 宽容解析 JSON
   ▼ ①强制归因
   root_cause = STYLE | NON_STYLE
   │
   ├─ NON_STYLE ─► 只建 proposal(root_cause=NON_STYLE, proposed_version_id=None),
   │                diagnosis_report="为何不是风格问题 + 建议人工如何处理", 结束
   │                (告诉人工: 这次别动风格)
   │
   └─ STYLE ─────► AI 给: 缺陷定位 + 证据 + 优化后 description
                    │
                    ▼ ②落地: CreateVersionHandler(source='AI', set_as_current=False)
                       建 dormant 候选版本 + 建 proposal(status=PENDING) 关联它
                    ▼
[风格详情页 · 进化建议区] 人工裁决(见 §7)
   ├─ 认可        → SetCurrentVersionHandler 切候选为 current + proposal=ACCEPTED      + 写记忆
   ├─ 编辑后认可  → 用编辑后 description 建新版本设 current + proposal=ACCEPTED_EDITED  + 写记忆
   └─ 驳回        → 删除 dormant 候选 + proposal=REJECTED + 驳回理由写记忆             (防重犯)
                    ▼
[未来诊断] 读进化记忆 → 不提被驳方向、强化已认方向 → 越用越准
```

---

## 4. 数据模型

### 4.1 新增领域实体 `StyleEvolutionProposal`
> 文件：`app/domain/style/evolution.py`（新建）
> 一张表**兼「提案管理」与「进化记忆」双重职责**（见 §8），不另设 memory 表。

```python
# 根因分类（强制归因的输出）
ALLOWED_ROOT_CAUSES: frozenset[str] = frozenset({"STYLE", "NON_STYLE"})
# 提案状态机
ALLOWED_PROPOSAL_STATUS: frozenset[str] = frozenset({
    "PENDING", "ACCEPTED", "ACCEPTED_EDITED", "REJECTED",
})

@dataclass(kw_only=True)
class StyleEvolutionProposal(AggregateRoot):
    style_id: uuid.UUID
    triggered_by_task_id: uuid.UUID
    triggered_by_review_id: uuid.UUID        # 关联 Review(权威 suggestion 源)
    triggered_by_version_id: uuid.UUID       # 被返工的正文版本(反例来源)
    triggered_paragraph_ids: tuple[str, ...] = ()  # 人工选中的段落锚点; ()=全文

    root_cause: str                            # "STYLE" | "NON_STYLE"
    diagnosis_report: str = ""                 # 归因说明 + (STYLE 时)缺陷定位+证据
    proposed_version_id: uuid.UUID | None = None  # STYLE 时关联的 dormant AI 候选; NON_STYLE=None

    status: str = "PENDING"
    decision_note: str | None = None           # 人工裁决理由(驳回理由是记忆核心)
    decided_by: uuid.UUID | None = None
    decided_at: datetime | None = None

    def __post_init__(self) -> None:
        if self.root_cause not in ALLOWED_ROOT_CAUSES: raise ValidationError(...)
        if self.status not in ALLOWED_PROPOSAL_STATUS: raise ValidationError(...)
        if self.root_cause == "NON_STYLE" and self.proposed_version_id is not None:
            raise ValidationError("NON_STYLE proposal must not carry a candidate version")
        if self.root_cause == "STYLE" and self.proposed_version_id is None:
            raise ValidationError("STYLE proposal must carry a candidate version")

    # 状态迁移：PENDING → ACCEPTED | ACCEPTED_EDITED | REJECTED（终态不可改）
    def accept(self, *, decided_by, decision_note=None) -> None: ...
    def accept_edited(self, *, decided_by, decision_note=None) -> None: ...
    def reject(self, *, decided_by, decision_note: str) -> None: ...
```

**领域事件**（供审计/WS 广播）：
- `StyleEvolutionProposalCreatedEvent`（诊断完成、proposal 落库时）
- `StyleEvolutionDecidedEvent`（人工裁决时，带 status + decision_note）

### 4.2 ORM / migration / mapping
- `StyleEvolutionProposalORM`：`app/infrastructure/db/models.py`（仿 `Review` ORM 范式）。
  `triggered_paragraph_ids` 用 `JSONB`（或 `JSON`）存锚点列表。
- migration `alembic/versions/0015_add_style_evolution_proposals.py`：
  建表 + CHECK 约束（`root_cause IN ('STYLE','NON_STYLE')`、`status IN (...)`）。
  **测试库注意**：`craftink_test` 的 version 表被 conftest TRUNCATE，加 migration
  要**先 stamp 上一版再 upgrade head**（参见 [[craftink-alembic-test-stamp]]）。
- `app/adapters/persistence/_mapping.py` 加 ORM ↔ domain 映射。

### 4.3 Repository
- port：`app/application/ports/style_repository.py` 新增 `StyleEvolutionProposalRepository`：
  ```python
  class StyleEvolutionProposalRepository(Protocol):
      async def add(self, proposal) -> None: ...
      async def get(self, proposal_id) -> StyleEvolutionProposal | None: ...
      async def list_for_style(self, style_id, *, status=None, limit=50, offset=0) -> tuple[list, int]: ...
      async def update(self, proposal) -> None: ...          # 裁决后改 status/decision_note/...
      async def recent_for_style(self, style_id, limit=10) -> list[StyleEvolutionProposal]: ...  # 供记忆
  ```
- impl：`app/adapters/persistence/style_repository.py`（仿 `ReviewRepositoryImpl.latest_for_task`）。

---

## 5. 诊断内核（功能的灵魂）

### 5.1 新 prompt key `prompt.diagnose_style.system`
加入 `app/infrastructure/prompts/registry.py` 的 `_PROMPTS_SPECS`（**同步 bump
`tests/unit/test_prompt_registry.py` 快照**）。默认文本：

```
你是一位严谨的写作风格诊断师。任务：判断"一次人工返工的根因，是否出在写作风格描述
(description) 上"，并据此决定是否应进化风格。

请严格按以下步骤：

1. 归因分类。审视【人工返工建议】、【人工选中的有问题片段】（或全文）、【当前风格描述】，
   判断本次返工根因属于：
   - STYLE：根因是写作风格描述本身有缺陷/疏漏/不够准确/不够具体（缺维度、表述模糊、
     与期望不符），导致生成时偏离人工预期。→ 只有这类才应进化风格。
   - NON_STYLE：根因是文章本身的事实/逻辑/结构问题、题目或素材的客观限制、或人工一次性
     个人偏好，与风格描述无关。→ 不应改动风格。
   重要：不要把非风格问题硬归为 STYLE——错误进化会污染影响所有文章的全局风格。不确定时
   倾向 NON_STYLE 并说明理由。

2. 诊断报告。
   - 若 STYLE：明确指出当前风格描述的【具体缺陷】（哪句话/哪个维度），用【选中片段】+
     【返工建议】作证据；再输出一份优化后的完整风格描述（自然语言/Markdown，可直接注入
     撰稿，须具体可执行）。
   - 若 NON_STYLE：说明为何不是风格问题，建议人工如何处理（改素材/改题目/仅本次返工）。

3. 输出：通过 DiagnoseStyle 工具返回结构化结果（root_cause / diagnosis_report /
   proposed_description）。字段与类型由 tool schema 定义，无需自行组织 JSON；
   proposed_description 仅 STYLE 时填优化后的完整描述，NON_STYLE 时留空。
```

### 5.2 结构化 schema `DiagnoseStyle`（function calling，仿 `CritiqueDraft`）
> 诊断输出是**结构化判定**（root_cause 枚举 + 报告 + 候选），与 reflection 的
> `CritiqueDraft`（`schemas.py:90`）同类，**不是** extract/optimize 的自由 Markdown 文本。
> 因此走 function calling（`bind_tools`），不走自由文本 JSON 解析。论证见 §5.4。

新增 pydantic tool schema（放 `schemas.py` 与 `CritiqueDraft` 同类，或 `diagnose_style.py`
自包含——P2 定）：

```python
class DiagnoseStyle(BaseModel):
    root_cause: Literal["STYLE", "NON_STYLE"]
    diagnosis_report: str = Field(description="归因说明；(STYLE时)具体缺陷定位+证据")
    proposed_description: str | None = Field(
        default=None,
        description="仅 STYLE 时:优化后的完整风格描述;NON_STYLE 时为 null",
    )

    @model_validator(mode="after")
    def _style_requires_candidate(self) -> "DiagnoseStyle":
        if self.root_cause == "STYLE" and not (
            self.proposed_description and self.proposed_description.strip()
        ):
            raise ValueError("root_cause=STYLE 时 proposed_description 不能为空")
        return self
```

schema 层强制业务不变量（STYLE 必带候选）；违反时由 `invoke_structured` 的重试机制
（§5.4）触发 field-path corrective message，让模型修正具体字段。

### 5.3 `DiagnoseStyleHandler`（复用 `invoke_structured`）
> 文件：`app/application/commands/diagnose_style.py`（新建）
> **复用** `app/infrastructure/langgraph/nodes/_actor.py:invoke_structured`（reflection graph
> 的统一结构化调用原语），**不**仿 `OptimizeStyleHandler` 的 `chain.ainvoke`。

```python
@dataclass
class DiagnoseStyleCommand:
    style_id: uuid.UUID | None = None              # 仅用于审计 log_extra
    style_name: str
    current_description: str                       # 当前 version description（task 注入）
    rework_suggestion: str                         # 本次 Review.rework_suggestion
    rejected_paragraphs: list[dict]                # [{"paragraph_id","content_md"}, ...] 反例
    evolution_history_md: str = ""                 # 进化履历摘要（见 §8）；无历史则空

@dataclass
class DiagnoseStyleResult:
    root_cause: str                                # "STYLE" | "NON_STYLE" | "PARSE_FAILED"(降级)
    diagnosis_report: str
    proposed_description: str | None               # STYLE 时非空

class DiagnoseStyleHandler:
    def __init__(self, chat_model, adapter: ProviderAdapter | None = None):
        self._chat_model = chat_model
        self._adapter = adapter

    async def handle(self, cmd: DiagnoseStyleCommand) -> DiagnoseStyleResult:
        # 防御性校验：style_name / current_description 非空
        ...
        messages = [HumanMessage(content=_user_prompt(cmd))]  # 风格名+当前desc+suggestion+片段+履历
        parsed, _ai = await invoke_structured(
            self._chat_model, DiagnoseStyle, messages,
            tool_name="DiagnoseStyle",
            system_prompt=_system_prompt(),        # prompt.diagnose_style.system
            node_name="diagnose_style",
            adapter=self._adapter,
            log_extra={"style_id": str(cmd.style_id)} if cmd.style_id else None,
        )
        return DiagnoseStyleResult(
            root_cause=parsed.root_cause,
            diagnosis_report=parsed.diagnosis_report,
            proposed_description=parsed.proposed_description,
        )
```

- **user_prompt 拼装**（`_user_prompt`）：风格名 + 当前 description + 返工建议 + 选中片段
  （按 paragraph_id 列出；无片段或全文时注明）+ 进化履历。
- **plumbing 全部由 `invoke_structured` 承担**：`bind_tools([DiagnoseStyle], tool_choice=...)`
  强制结构化、`PydanticToolsParser` 解析、schema 失败自动重试（field-path corrective
  message）、thinking 经 `adapter.normalize` 归一化、`http_trace_id` + `LlmCallLogger`
  审计。handler 自身**不再**手写 max_tokens/temperature/thinking/trace plumbing。
- handler 仍是**纯计算**（不碰 repo/event）；**组装输入 + 落库**在 `diagnose_style_task`
  里（见 §6.2），保持 handler 可单测、可被 deterministic provider 跑。
- provider/adapter 由诊断任务按 `/optimize` route 同样的 provider 解析方式构造
  （`LlmProviderFactory.build_chat_model` + 对应 `ProviderAdapter`）。
- 分层注记：`invoke_structured` 位于 `infrastructure/langgraph/nodes/`；诊断 handler 在
  `application/commands/`。这与现有 application→infrastructure 依赖方向一致（`optimize_style.py`
  已 import `infrastructure.prompts`/`adapters.llm`/`observability`）。若 P2 想更干净，可把
  `invoke_structured` 提升到 `infrastructure/llm/` 中立位置——**可选重构，非本期强制**。

### 5.4 为什么用 function calling 而非 JSON 解析（论证 + 降级）
**论证**：`extract_style`/`optimize_style` 炸的根因是 `response_format`/`with_structured_output`
把 JSON 要求混进**文本通道**——admin 改 system prompt 让 LLM 输出纯 Markdown 时，
`json.loads` 失败（422）。function calling（`bind_tools`）走 API **独立的 `tools` 通道**，
结构由 tool schema 强制，**不受 system prompt 文本影响**。这正是 reflection graph 当初从
`response_format=json_object` 迁到 `bind_tools` 的原因（`_actor.py:1-10` 注释：「Tool-calling
forces the schema... structurally eliminated」），已在 GLM/MiniMax 验证。诊断的结构化判定与
`CritiqueDraft` 同类，理应同路径——`invoke_structured` 还免费带来 schema 失败自动重试
（不 anchoring）+ thinking 归一化 + 统一审计。

**降级**：`invoke_structured` 重试 `max_retries=3` 次仍无法产出合法 tool_call → `raise
ValidationError`（带 field-path issues）。诊断任务 catch 后降级——**用户已定方案 (a)**：落
一条 `PARSE_FAILED` proposal（`diagnosis_report` 存原始回复 +「解析失败，请人工复核」，
可追溯，不静默丢弃）。`PARSE_FAILED` 是罕见兜底（`tool_choice` 强制 + 自动重试后极罕见），
不是常态路径。

> 注：`PARSE_FAILED` 使 `root_cause` 实际取三值（STYLE / NON_STYLE / PARSE_FAILED）。P2 实现
> 时：proposal 表 `root_cause` 列的 DB CHECK 与 domain `ALLOWED_ROOT_CAUSES` 都加 `PARSE_FAILED`
> 三值。

---

## 6. 触发与 API

### 6.1 触发（人工勾选 + 段落多选）
`app/adapters/http/routes/reviews.py` 的 `SubmitReworkBody` 新增两个字段：
```python
class SubmitReworkBody(BaseModel):
    requested_reflection_rounds: int = Field(ge=1, le=5)
    rework_suggestion: str = ""
    llm_provider_config_id: Optional[uuid.UUID] = None
    paragraph_mode: Optional[bool] = None
    # —— 新增 ——
    diagnose_style: bool = False                          # 是否触发风格诊断
    diagnose_paragraph_ids: Optional[list[str]] = None    # 选中段落锚点; None=全文
```
`RequestReworkCommand` 透传这两字段；`RequestReworkHandler.handle` 在返工 run 启动后，
若 `diagnose_style=True` → **fan-out 异步 Celery 任务**（见 §6.2），**不 await**，返工
生成零阻塞。

> 段落多选语义：`diagnose_paragraph_ids=None` 或等于该版本全部段落 id → 传全文；
> 否则只传选中段落的 `content_md`。与 `rework_suggestion`（文字「什么问题」）互补，
> 两者各自可空。

### 6.2 异步诊断任务 `diagnose_style_task`
> 文件：`app/worker/tasks/run_task.py` 旁（或新建 `app/worker/tasks/diagnose_style.py`），
> 注册进 Celery，复用现有 worker 模式。

入参：`task_id`, `version_id`(被返工正文), `style_id`, `paragraph_ids`。
流程（在独立 DB session 里）：
1. `ReviewRepositoryImpl.latest_for_task(task_id)` 取最新 `REQUEST_REWORK` review 的
   `rework_suggestion`（权威源）。
2. `ArticleVersionRepositoryImpl` 取被返工 version 的 paragraphs；按 `paragraph_ids`
   过滤（None=全部）→ `rejected_paragraphs`。
3. 取诊断**基线** description + 风格名。基线 = 人工在返工时选择的 WritingStyleVersion，
   缺省回落 `task.style_version_id`（详见 §6.2 末「基线版本选择」与 AC-14）。链式进化的
   关键：同一任务反复返工+采纳后，下次诊断可指向已被采纳的新版本，而非永远停在创建时
   pin 的旧版本。
4. `StyleEvolutionProposalRepository.recent_for_style(style_id)` → 渲染
   `evolution_history_md`（见 §8）。
5. 解析 provider（仿 `/optimize` route 的 provider 解析）→ `LlmProviderFactory.
   build_chat_model` → `DiagnoseStyleHandler(...).handle(cmd)`。
6. 落地（同一事务）：
   - `root_cause == "STYLE"`：`CreateVersionHandler(style_repo).handle(
       CreateVersionCommand(style_id, proposed_description, source="AI",
       set_as_current=False))` 建 dormant 候选 → 建 proposal 关联它，`status=PENDING`。
   - `root_cause == "NON_STYLE"`：建 proposal（`proposed_version_id=None`），
     `status=PENDING`（人工可见「这次不是风格问题」）。
   - `root_cause == "PARSE_FAILED"`：见 §5.4 降级策略。
7. **WS 通知（已实施 2026-07-30 ✅）**：proposal row 在 step 6 同一事务
   commit 后，worker 单独开第二段短事务调
   `publish_task_event(STYLE_DIAGNOSIS_COMPLETED, ...)` 落地 + 推
   `task:{task_id}` 主题（out-of-transaction 发布，commit-ordering 不变量；
   详见 [`apps/web/lib/websocket/event_bridge.ts:90-92` scar]）。
   三种 `root_cause` 共用同一个 `type="STYLE_DIAGNOSIS_COMPLETED"`，
   `payload.root_cause` 区分；`run_id=None`（诊断不属于任何
   `ArticleRun`）。Payload 6 字段：`style_id` / `proposal_id` /
   `root_cause` / `proposed_version_id` / `status="PENDING"` /
   `triggered_by_version_id`；**不含** `diagnosis_report`（≤2000 字符，
   由前端按需 REST 拉，避免 Redis/task_events 膨胀）。
   Publish 失败只 `loguru.warning` + 返回 `event_published=False`，**不**
   抛 Celery 异常（`diagnose_style_run` invariant 「Never raises out
   of the task」）。两条 early-return（task not found / pinned style
   version not found）有意跳过发布——上下文不足，proposal 也没了。
   域事件 `StyleEvolutionProposalCreatedEvent`（`evolution.py`）作领域
   语义保留，**不**走 WS——WS 通知通过 task event，避免双发。

**失败处理**：诊断任务异常不回滚返工 run（两者独立 session/事务）。
**PARSE_FAILED 与 NON_STYLE 走同一 `STYLE_DIAGNOSIS_COMPLETED` 事件
（root_cause 字段区分）**，不另发「诊断失败」事件——前端按
`payload.root_cause` 渲染带/不带 diff 的卡片，避免前端订阅两个 type；
诊断本身不可重试（PARSE_FAILED 也允许裁决链路收到 proposal 后人工
驳回）。Celery 任务退避由 task 自身的 `max_retries=0` 决定（LANGGRAPH
路径已统一约束），不再叠加重试。

#### 基线版本选择（AC-14，2026-07-30）

**问题修复**：任务创建时 pin 住一个 `style_version_id`，之后不动。反复
返工+采纳导致诊断 base 永远停在 V1，新采纳的 V2/V3 无法串入进化链。

**契约**（跨层统一字段名 `diagnose_style_version_id`）：

| 层 | 字段 | 类型 | 备注 |
|---|---|---|---|
| 返工表单（ReviewPanel） | `diagnose_style_version_id` | `string?` | 默认 = `task.style_version_id`（pin） |
| `SubmitReworkBody` | `diagnose_style_version_id` | `UUID?` | Optional，Omit → 走 pin |
| `RequestReworkCommand` | `diagnose_style_version_id` | `UUID?` | handler 预检 + 透传 |
| Celery 位置参数 | `base_version_id_json` | `str="null"` | **追加在尾部**（老 5 参任务兼容） |
| domain entity + ORM | `diagnose_base_style_version_id` | `UUID?` | 审计快照，无 FK，与 `triggered_by_version_id`（ArticleVersion）区分 |

**校验链**（先 commit 前预检 → worker 防御）：

1. `RequestReworkHandler` 在「任何返工写入 → commit」之前调
   `resolve_diagnose_base_style_version(style_repo, pinned_version_id=task.style_version_id, requested_version_id=cmd.diagnose_style_version_id)`：
   * 加载 pin 派生 task style → 无 pin `pin_not_found` → raise 404。
   * 显式 override 不为空且 ≠ pin → 加载之，无则 `not_found` → 404，
     `writing_style_id` ≠ task style → `cross_style` → 422 ValidationError。
   * 通过 → 解析到的 `version.id` 透传给 worker（args[5]）。
2. `diagnose_style_run` worker 同样调解析器做防御（删除竞态 / 手工构造消息）：
   失败 early-return `FAILED`（不抛，不调 LLM，不写 proposal）—— 跟现有
   `pin_not_found` 早返回语义一致。

**前端 picker（`StyleVersionPicker`）**：
- 列出 `useStyleVersions(styleId)` 返回的全部版本。
- 默认 = `task.style_version_id`（task pin，绝不自动改写）。
- pin 不在列表（已删除）时回退：先 `useStyleDetail().current_version_id`、
  再 `versions[0]`，**不**用「current 一定对」或「newest 一定对」猜。
- 当前版本（与 `current_version_id` 相等的）加「（当前）」badge。
- payload 只传 UUID，**绝不**传 `description`（最大 2000 字符保护 Redis/event 表）。

**审计列**：`StyleEvolutionProposal.diagnose_base_style_version_id` 记录
worker 实际采用的版本，溯源 — 不重叠 `triggered_by_version_id`（那一直是
ArticleVersion id，旧字段语义不变）。

**已知缺失**：StageTimeline 的独立「立刻诊断」按钮（POST `/diagnose-style`）
本次未接 picker，仍 fire-and-forget 默认 pin。彻底覆盖留 follow-up（共享
picker + 独立 Modal 校验）。

### 6.3 新增 API（挂 `/v1/styles/{style_id}/evolution`）
> 文件：`app/adapters/http/routes/styles.py`（或新建 `evolution.py` 子路由）。

| 方法 | 路径 | 用途 |
| --- | --- | --- |
| GET | `/styles/{id}/evolution/proposals` | 列提案（PENDING 优先 + 历史，分页） |
| GET | `/styles/{id}/evolution/proposals/{pid}` | 详情（诊断报告 + 候选 vs 当前 description 的 diff 数据） |
| POST | `/styles/{id}/evolution/proposals/{pid}/accept` | 认可 → 切候选为 current + `ACCEPTED` |
| POST | `/styles/{id}/evolution/proposals/{pid}/accept-edited` | body 带新 description → 建新版本设 current + `ACCEPTED_EDITED` |
| POST | `/styles/{id}/evolution/proposals/{pid}/reject` | body 带 reason → 删 dormant 候选 + `REJECTED` |

**契约补充**：`specs/001-craftink-mvp/contracts/openapi.md` 加这 5 个端点。

---

## 7. 人工裁决三态（核心交互）

人工在「风格详情页 · 进化建议区」对每条 PENDING 提案裁决。**这是 per-task 反馈 →
跨-task 规则跃迁的唯一 gate，AI 永不自动切 current**。

| 裁决 | 后端动作 | proposal.status | 写记忆 |
| --- | --- | --- | --- |
| **认可**（诊断对、优化好） | `SetCurrentVersionHandler` 切候选为 current | `ACCEPTED` | `decision_note`（可选） |
| **编辑后认可**（诊断对、优化要改） | 用编辑后 description 调 `CreateVersionHandler(source=AI, set_as_current=True)` 建新版本设 current；原 dormant 候选删除 | `ACCEPTED_EDITED` | `decision_note`（可选） |
| **驳回**（诊断错/不该动风格） | 删除 dormant 候选（走 `DeleteVersionHandler`，候选非 current 可删） | `REJECTED` | `decision_note`（**必填**，驳回理由） |

- 状态迁移由 domain `StyleEvolutionProposal.accept/accept_edited/reject` 守卫（PENDING →
  终态；终态不可改）。
- 「编辑后认可」复用 `OptimizeStyleModal` Step2 的「可编辑候选 → 建 AI 版本 set_as_current」
  交互范式；区别仅 source 标记与来源是进化提案。
- 驳回时 dormant 候选删除，但 **proposal 记录保留**（`diagnosis_report` + 驳回理由是
  进化记忆核心）。

---

## 8. 进化记忆机制（让风格越用越准）

**一张 `style_evolution_proposals` 表兼顾提案管理与进化记忆**：

- **写入**：每次诊断产 proposal；每次裁决写 `status` + `decision_note`。
- **读取**：未来诊断（§6.2 step 4）调 `recent_for_style(style_id, limit=10)`，渲染为
  `evolution_history_md` 注入诊断 prompt，分两段：
  - 「已被人工采纳的进化方向」：`status ∈ {ACCEPTED, ACCEPTED_EDITED}` 的
    `diagnosis_report` 摘要 → 强化已认可方向，避免回退。
  - 「已被人工驳回的方向（勿重复提出）」：`status == REJECTED` 的根因 + 驳回理由 →
    防止 AI 反复提同样被驳的建议。
- 这是把现有 `_collect_task_memory`（任务级）的思路**提升到风格级**，形成跨任务的
  自学习闭环。
- 记忆渲染逻辑封装为 `_render_evolution_history(proposals) -> str`，独立单测；
  超长截断（仿 `_TASK_MEMORY_MAX_CHARS`）。

---

## 9. 前端

> 改动后跑 `tsc --noEmit`（[[frontend-tsc-not-lint]]）；`replace_all` 后回扫目标行。

1. **返工时勾选 + 段落多选**：`apps/web/components/review/ReviewPanel.tsx`
   提交返工处加：
   - checkbox「诊断并进化写作风格」；
   - 勾选后展开**段落多选 UI**（复用现有段落渲染 + checkbox，每段一个，锚点
     `paragraph_id`）+「全选」按钮（= 传 `null`/全部 id）；
   - `useSubmitRework` 请求体加 `diagnose_style` + `diagnose_paragraph_ids`。
2. **风格详情页 · 进化建议区**：`apps/web/features/styles/StyleDetailView.tsx` 新增区块：
   - PENDING 提案卡片：根因 Tag（风格/非风格/解析失败）、诊断报告、**候选 vs 当前
     description 的 diff**（复用 `StyleVersionDiffModal` 行级 diff 逻辑）、裁决三按钮
     + 驳回理由输入框。
   - 提案就绪的 WS 通知（复用现有 WS hook；由 backend 在 `STYLE_DIAGNOSIS_COMPLETED` 发布后，桥接 `event_bridge.ts:170-178` 失效两把 key：`['styles', styleId, 'evolution', 'proposals']` + `['styles', styleId, 'versions']`。STYLE 根因必须同时刷两把，否则 diff 右列空白）。
   - 已知局限：WS 目前只有 `task:{task_id}` 主题，**风格详情页不实时刷新**——必须路由回任务详情页才看到新卡片（详见 §9.5）。
3. **进化履历**：`apps/web/components/style/StyleVersionList.tsx` 旁（或独立 tab）展示
   历史提案（采纳/驳回 + 理由），体现「越用越准」+ 透明度（人工能复盘 AI 学到什么）。
4. **API hooks**：`apps/web/lib/api/hooks.ts` 加 `useStyleEvolutionProposals` /
   `useAcceptProposal` / `useAcceptEditedProposal` / `useRejectProposal`（注释带端点映射，
   仿现有 style hooks）。

### 9.5 已知局限（已记录 2026-07-30）

WS 主题目前只有 `task:{task_id}` 粒度（详见
`apps/web/lib/websocket/event_bridge.ts:48-52` 的订阅请求与
`apps/api/app/adapters/events/event_store.py` 的 pub 渠道）。
由此造成两个风格详情页无法实时刷新的场景：

1. **诊断完成后刷新风格详情页**：`diagnose_style` worker 落 PENDING
   proposal + 发 `STYLE_DIAGNOSIS_COMPLETED`——订阅方是任务详情页
   （`useTaskEvents(taskId)` mounted by `TaskLiveRunPanel`），任务详情页
   右栏 `StyleEvolutionProposals` 即时出现；风格详情页无任何订阅者，
   **必须用户主动重新导航或刷新页面**才能看到新履历。
2. **裁决（accept/reject）后刷新风格详情页**：裁决端点当前不发
   task event（`accept_proposal`、`accept_edited_proposal`、
   `reject_proposal` 三端点直接 PATCH DB），因此 Task 详情页右栏的
   卡片状态旧值依旧；REST 路由的 `useAcceptProposal` 等 mutation 内部
   自己 invalidate `['styles', id, 'evolution', 'proposals']`，所以
   风格详情页的 `StyleEvolutionHistory` **会**在 mutation 完成后刷新
   （但用户停留在任务详情页右栏时不会）。

**现状（缓解）**：
- 任务详情页右栏是 §6.2 step 7 的用户体验主入口，本期已完整。
- 风格详情页用户流本身更偏历史回看，「主动刷新」可接受。

**彻底覆盖（follow-up，不在本次 PR）**：
- 新增 `style:{style_id}` WS 主题，`useTaskEvents` 改造成多路订阅；
  或
- 给风格详情页接入 task hook 后按 `style_id` 解出活动 task 列表订阅
  兜底（重连接到全量刷一次）；
- 或在裁决端点 inline 一个 `STYLE_PROPOSAL_DECISION_*` task event。
- 触发裁决 → 主动 push 风格详情页刷新。

---

## 10. 分阶段实现 Plan（effort + 完成定义）

> 反偷懒规则 §3：大任务先列 plan，每步标 estimated effort + 完成定义，approve 后再写代码。
> 任何 stub 必须写 `# intentionally stubbed: <reason>`（§6）。完成定义对照本文档验收标准（§12）。

| Phase | 内容 | Est. 行数 | 完成定义 |
| --- | --- | --- | --- |
| **P1 数据层** | `StyleEvolutionProposal` domain entity + 事件 + ORM + migration 0015 + `_mapping` + repository(port/impl) | ~280 | 单测 entity 不变量 + 状态迁移 + repo CRUD；`craftink_test` stamp+upgrade 通过 |
| **P2 诊断内核** | `prompt.diagnose_style.system` PromptSpec（bump 快照测试）+ `DiagnoseStyle` schema + `DiagnoseStyleHandler`（复用 `invoke_structured`）+ `_render_evolution_history` | ~300 | 单测：STYLE/NON_STYLE 路径 + `invoke_structured` 重试/降级（PARSE_FAILED）；deterministic provider 可跑 |
| **P3 触发链路** | `SubmitReworkBody`/`RequestReworkCommand` 加字段 + `RequestReworkHandler` fan-out + Celery `diagnose_style_task`（组装输入 + 调 handler + 落库） | ~280 | 集成测：勾选返工 → 诊断跑完 → dormant AI 版本 + PENDING proposal 落库；返工 run 不被阻塞；NON_STYLE 路径不建候选 |
| **P4 裁决 API** | 5 个 evolution 端点 + accept/accept-edited/reject handler + 写记忆 + OpenAPI 更新 | ~320 | 单测三裁决分支 + 状态机校验；认可后 current 正确切换；驳回删候选、留记忆 |
| **P5 前端** | 返工勾选 + 段落多选 + 进化建议区（diff + 裁决）+ 进化履历 + hooks | ~420 | `tsc --noEmit` 通过；e2e 跑通「返工勾选 → 诊断就绪 → 裁决 → current 切换」 |
| **P6 测试+文档** | 集成测试补全 + CHANGELOG + OpenAPI 契约定稿 | ~180 | pytest 全绿；OpenAPI 与实现一致 |

**总计 ~1800 行**，6 阶段，每阶段独立可测、可 review。

---

## 11. 安全约束（hard constraint，不可破）

1. **AI 永不自动切 current**：诊断产出的 AI 版本必为 dormant（`set_as_current=False`）；
   per-task 反馈 → 跨-task 规则的跃迁**只经人工 gate**（复用既有「候选不落库→人确认」契约）。
2. **强制归因**：只有 `root_cause=STYLE` 才创建候选版本；`NON_STYLE` 不动风格。防止把
   事实/结构问题误诊为风格缺陷、污染全局风格。
3. **版本隔离**：任务已 pin `style_version_id`，进化（切 current）**不影响已 pin 旧版本
   的任务**；版本历史天然支持一键回滚（`StyleVersionList` 设为首选）。
4. **诊断不阻塞返工**：返工 run 与诊断任务独立 session/事务，诊断失败不回滚返工。
5. **驳回即删候选**：被驳的 dormant 候选删除，proposal 记录 + 驳回理由保留入记忆。
6. **不破坏现有写路径**：进化落版本走 `CreateVersionHandler`（唯一 version writer），
   不另开写路径；切换走 `set_current_version` 原子 guarded UPDATE。
7. **DB schema migration 收敛（2026-07-30 教训）**：ORM model 一旦声明新列（AC-14
   `diagnose_base_style_version_id`），**所有访问该 model 的 SELECT 都会强制拉取该列**，
   若 DB schema 未跑对应 alembic revision（`0016_diag_base_style_version`），
   应用会在写路径之前就以 `asyncpg.UndefinedColumnError` 500 崩溃——这是**直接
   面向用户的生产事故**。Mitigation：
   - **CI** 必须在 `alembic check`（或 `alembic upgrade head --sql` 干跑
     检 schema diff）阶段 fail；不允许 model/revision 之间出现 drift。
   - **发布顺序**：`alembic upgrade head` 必须在 app 进程启动**之前**完成
     （init container / release job / pre-deploy hook 任选其一）；
     同 pod 双副本滚动时也必须等所有 DB 迁移落地再启动新实例。
   - **历史教训**（2026-07-30）：本地 dev DB 跑 alembic 0016 之后用户面
     端立刻复 200；ORM 不缓存 schema 所以不需要重启进程，但**每个新
     DB 节点都只查一次**——下一个 prod 部署没跑会立刻 500。
---

## 12. 验收标准（对照本文档）

- [ ] **AC-1（触发）**：人工返工勾选「诊断并进化风格」+ 选 ≥1 段落（或全选）→ 返工 run
  正常启动且不被阻塞；异步诊断完成后产生 1 条 proposal（PENDING）。
- [ ] **AC-2（归因·STYLE）**：根因为风格问题时，proposal 带 dormant `source='AI'` 候选
  版本 + `diagnosis_report`（含缺陷定位与证据）+ `proposed_description`。
- [ ] **AC-3（归因·NON_STYLE）**：根因非风格问题时，proposal 无候选版本，
  `diagnosis_report` 说明理由，**不创建任何版本**。
- [ ] **AC-4（裁决·认可）**：认可 → 候选设为 current，未来新任务读到新 description；
  已 pin 旧版本的任务不受影响。
- [ ] **AC-5（裁决·编辑后认可）**：编辑后认可 → 以编辑内容建版本设 current。
- [ ] **AC-6（裁决·驳回）**：驳回 → dormant 候选被删除；proposal 留 `REJECTED` +
  驳回理由；版本列表不残留被驳候选。
- [ ] **AC-7（进化记忆）**：对该风格的后续诊断，其 prompt 输入包含历史已采纳/已驳回
  方向摘要（单测验证 `_render_evolution_history`）。
- [ ] **AC-8（解析降级）**：LLM 经 `invoke_structured` 重试后仍无法产出合法
  `DiagnoseStyle` tool-call 时，落 `PARSE_FAILED` proposal（用户已定方案），不静默丢弃、不抛 500。
- [ ] **AC-9（段落多选）**：选中 k 段时，诊断输入仅含这 k 段 `content_md`（单测验证
  过滤）；全文时含全部段落。
- [ ] **AC-10（安全）**：AI 任何路径都不会自动 `set_as_current=True`（代码审查 +
  单测断言诊断任务调用 `CreateVersionHandler` 时 `set_as_current=False`）。
- [ ] **AC-11（契约）**：OpenAPI 含 5 个 evolution 端点；前端 `tsc --noEmit` 通过；
  pytest 全绿。
- [ ] **AC-12（实时通知·2026-07-30 ✅）**：诊断完成后，停留于对应文章任务的详情页
  **无需手动刷新页面**，「进化建议（待裁决）」卡片自动浮现。STYLE 根因时卡片含
  候选 vs 当前 description 的 diff 行；NON_STYLE / PARSE_FAILED 渲染无 diff 无
  采纳按钮的提示态。验证路径：积分测 3 例断言 task_events 落 1 行
  `STYLE_DIAGNOSIS_COMPLETED` + payload 6 字段；前端单测 4 例断言
  `event_bridge.ts:170-178` 同时 invalidate
  `['styles', styleId, 'evolution', 'proposals']` 与（STYLE 根因时）
  `['styles', styleId, 'versions']`。
- [ ] **AC-14（诊断基线版本·2026-07-30 ✅）**：
  1. 返工表单（ReviewPanel）勾选「诊断并进化写作风格」后呈现
     `StyleVersionPicker`，列出该风格全部 `WritingStyleVersion`。
  2. 默认选中 `task.style_version_id`（task pin）；pickee 存在时绝不自动改写；
     pin 被删后从 `current_version_id` 回退，再退化到 `versions[0]`（newest）。
  3. 选中版本以 `diagnose_style_version_id` UUID 字符串透传 HTTP →
     `RequestReworkCommand` → Celery 尾部 `base_version_id_json` → worker
     实际基线。**任何 payload 不含 `description` 文本**。
  4. 后端 `RequestReworkHandler` 预检先于返工 commit：缺版本 404、跨风格 422、
     失败路径 零写入 / 零 dispatch。
  5. `diagnose_style_run` worker 防御性再校验，跨风格/删除竞态不抛（不调 LLM、
     不写 STYLE proposal），与现有 `pin_not_found` 早返回语义一致。
  6. 旧 5 参 Celery 任务仍以 task pin 作为基线（向后兼容，args[5] 默认 "null"）。
  7. `StyleEvolutionProposal.diagnose_base_style_version_id` 记录 worker 实际采用
     的版本；`triggered_by_version_id` 仍为 ArticleVersion id（语义不变）。
  8. 验证：后端 `test_application_commands.py` 4 例（override 透传 / 缺省回落
     task pin / 跨风格 422 / 缺版本 404）+ `test_diagnose_style_task.py`
     3 例（override 用 V2 description / 跨风格不抛 / 旧 5 参兼容）+
     `test_rework_diagnose_fanout.py` 锁定 args[5] 长度与内容；前端
     `style-version-picker` 3 例（默认/选中/删除回退）+ `diagnose-baseline-version`
     1 例（ReviewPanel mutation body 透传）。
## 附录 A：与现有命令的复用关系

```
diagnose_style_task
  ├─ 读: ReviewRepositoryImpl.latest_for_task     (返工建议, 权威源)
  ├─ 读: ArticleVersionRepositoryImpl             (被返工正文段落)
  ├─ 读: StyleRepository.get_current_version      (当前 description)
  ├─ 读: StyleEvolutionProposalRepository.recent_for_style  (进化履历)  ← 新
  ├─ 调: DiagnoseStyleHandler.handle              (复用 invoke_structured)  ← 新(仿 CritiqueDraft 范式)
  ├─ 写: CreateVersionHandler (source=AI, set_as_current=False)         (复用, 进化产物)
  └─ 写: StyleEvolutionProposalRepository.add                            ← 新

裁决端点
  ├─ SetCurrentVersionHandler  (认可: 切 current)                         (复用)
  ├─ CreateVersionHandler      (编辑后认可: 建版本设 current)              (复用)
  ├─ DeleteVersionHandler      (驳回: 删 dormant 候选)                     (复用)
  └─ StyleEvolutionProposalRepository.update (写 status + decision_note)  ← 新
```

## 附录 B：关键文件清单（新建 / 修改）

**新建**：
- `app/domain/style/evolution.py`（entity + 事件）
- `app/application/commands/diagnose_style.py`（handler + command + result + `DiagnoseStyle` schema + `_user_prompt`/`_render_evolution_history`）
- `app/worker/tasks/diagnose_style.py`（Celery 任务）
- `app/adapters/http/routes/evolution.py`（或并入 styles.py）
- `alembic/versions/0015_add_style_evolution_proposals.py`
- 前端：进化建议区组件、履历组件、hooks

**修改**：
- `app/infrastructure/db/models.py`（+ ORM）
- `app/adapters/persistence/_mapping.py`、`style_repository.py`（+ impl/port）
- `app/application/ports/style_repository.py`（+ port）
- `app/infrastructure/prompts/registry.py`（+ PromptSpec，bump 测试）
- `app/adapters/http/routes/reviews.py`（`SubmitReworkBody` +字段）
- `app/application/commands/request_rework.py`（command + fan-out）
- `app/adapters/http/dto/styles.py`（裁决 body DTO）
- `specs/001-craftink-mvp/contracts/openapi.md`（+5 端点）
- `apps/web/components/review/ReviewPanel.tsx`、`features/styles/StyleDetailView.tsx`、
  `components/style/StyleVersionList.tsx`、`lib/api/hooks.ts`
- `CHANGELOG.md`
