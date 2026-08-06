# CraftInk 文章大纲 Plan 模式 设计

> 本文档决定 CraftInk「新建文章任务 → 生成大纲 plan → 人工审核 → 写文章」链路的全部技术选型与实施路线。所有选择均为**最终决定**。
>
> 配套阅读:[knowledge-base-rag-tech-selection.md](knowledge-base-rag-tech-selection.md)(知识库向量化,**Phase E 即本文档**)· [architecture.md](architecture.md)(LangGraph 状态机总览)

---

## 1. 背景与目标

### 1.1 需求来源

知识库向量化(分片 / bge-m3 embedding / HybridRetriever dense+BM25+RRF+rerank)已开发完成(commit `576bce9`)。在此之上新增**文章大纲 Plan 模式**:

1. 新建文章任务增加**是否进入 plan 模式**选项。
2. 选择了知识库素材后,提供**是否全量召回**选项;选否则走向量召回。
3. 选了 plan 模式,任务创建后**先根据知识库素材(全量或向量召回)生成文章大纲 plan**。
4. plan 含:**主标题** + **各二级/三级标题排版与设计思考** + **每个章节怎么写的设计说明**。
5. plan **需人工审核**,可选通过 / 返工;通过后据 plan 写文章(草案+审查+重写循环);返工则据返工建议让 LLM 修改 plan,反复直到通过。

### 1.2 与知识库选型文档的关系

[knowledge-base-rag-tech-selection.md §8.1](knowledge-base-rag-tech-selection.md) 的 **Phase E「大纲/审核状态机」** 验收标准几乎逐字对应本需求:

> 主题 → 检索 → **大纲** → **用户审核** → **approve/返工** → 写作完成 → 每个段落都有引用 chunk

该文档已为 Phase E 预留技术方向:`topic_search_graph` 新状态机 + LangGraph `interrupt`(人工审核断点)+ PostgresSaver checkpoint。**本文档把 Phase E 展开成可执行的最终设计。**

### 1.3 设计目标

| 目标 | 度量 |
|---|---|
| 大纲质量 | plan 反复循环设计(**人工审核外循环**,approve / rework 不限次),非一次生成 + 无 LLM 自审内循环 |
| 素材利用 | 循序渐进召回,避免一次性灌入庞大分片拖累 LLM 思考 |
| 人机协作 | plan 人工审核,approve / rework 不限次数直到通过 |
| plan 驱动写作 | 审核通过的 plan 作为硬约束嵌入写作,逐章节展开 |
| 复用现有 | 写作循环(草案+审查+重写)、full_inject 分流、HybridRetriever、事件总线/WS、usage 统计全部复用 |

---

## 2. 设计决策记录

### 2.1 五个模糊点的结论

| 模糊点 | 结论 |
|---|---|
| **① plan 与写作:独立还是关联?** | **逻辑关联(plan 驱动写作),工程解耦**(两个 subgraph + plan 作为结构化 artifact 契约)。不用 multi-agent supervisor(线性流水线用不上动态路由,过度工程)。 |
| **② plan 反复循环如何实现?** | **ReAct 生成 + 人工审核外循环**:plan_subgraph 是 ReAct agent(检索→思考→生成交织,§3.1),**不做 AI reflect 自审**(与人工审核职责重叠、边际低);approve/rework 不限次直到通过。 |
| **③ 庞大素材分片如何循序渐进?** | **主题树驱动的分章节检索**:骨架(看素材摘要层)→ 逐章节 HybridRetriever 召回相关 chunk → 每章写作说明 → 自审补检索。plan 结构本身驱动按需召回,非全量灌入。 |
| **④ plan 过程的 token 消耗?** | **零新增设计**,完全复用现有 `K_USAGE` 累加 → `usage_metrics` + `TaskRunStage` 链路。plan 返工多轮 = 多个 plan run,token 分开统计。 |
| **⑤ 审核通过的 plan 如何嵌入写作?** | plan 作为**结构化 artifact**;write_subgraph 的 draft 节点读取注入 system prompt;`paragraph_mode` 天然契合逐章节展开;**硬约束章节结构 + 反思微调措辞**。 |

### 2.2 已确认决策(用户拍板,2026-08-05)

| # | 决策 | 选项 |
|---|---|---|
| **D-P1** | plan 与写作的 graph 架构 | **架构 ①:单父 graph + plan_subgraph + interrupt 审核门 + write_subgraph**(subgraph-as-node)。技术学习价值高且不浪费,Step 0 先验证 interrupt/resume,messages 序列化不过则成立。 |
| **D-P2** | plan 生成阶段的素材召回模式 | **用户可选**:全量注入(小素材)或向量循序渐进召回。新增 `plan_recall_mode` 字段,不强制单一模式。 |
| **D-P3** | plan 生成深度 | **逐章节检索 + 设计**:骨架 → 逐章节 HybridRetriever 召回 → 每章写作说明 → 自审补检索。 |
| **D-P4** | plan 对写作的约束强度 | **硬约束 + 反思可微调**:写作必须严格按 plan 章节结构,reflect/rewrite 允许微调措辞与细节。 |
| **D-P5** | `retrieval_queries` 带 source 的**适用范围** | **统一改所有任务**(2026-08-05 拍板)。LLM 自主决策 KB/web 是通用价值,避免 plan 与非 plan 两套机制。所有任务的 schema + runner + 提示词统一升级。回归风险由 Step 4 强制测试覆盖。 |
| **D-P6** | plan 审核按钮位置 | **顶部 banner + timeline 节点双位置**(2026-08-05 拍板)。banner 用于当前决策(WAITING_PLAN_REVIEW 状态显著显示 approve/rework);timeline PLAN_REVIEWED 节点用于历史追溯(返工历史可见)。与现有 WAITING_REVIEW 的 ReviewPanel 范式一致。 |
| **D-P7** | plan 多次返工的版本展示 | **独立 `PlanOutlineTimeline` 组件**(2026-08-05 拍板)。在 StageTimeline 之上加独立大纲演化区,展示 v1→v2→v3 + 每版反馈 history + 当前展开版本的章节列表。**章节结构 diff 做但内联**(2026-08-05 二次拍板):增/改/删三色高亮直接打在每张章节卡片上(🆕 蓝底 / ✏️ 黄底 / ❌ 红划线),**不做独立对比 UI 页面/左右对比框**(与现有「文章版本对比」UI 显著区分,降低复杂度)。StageTimeline 仅渲染 PLAN_GENERATE / PLAN_REVIEWED 节点本身。 |
| **D-P8** | plan 阶段实时进度展示深度 | **ReAct 轮次级粗进度**(2026-08-05 初拍章节级 → **2026-08-06 修订**,见 §4.12.1)。plan_agent 是 ReAct 单 agent 一次性输出 GenerateOutline,生成中无可靠章节边界信号;故降级为轮次级:StageTimeline 的 PLAN_GENERATE stage 实时显示 ReAct 轮次(think/retrieve 次数)+ token 累加(走 `PLAN_AGENT_TOOL_CALL` 事件);章节列表 outline 落库后(`PLAN_OUTLINE_READY`)一次性渲染,无逐个勾选。**代价**:无法精确按章切分 token(ReAct 整体生成),章节卡片改显结构指标。 |
| **D-P9** | plan_mode + paragraph_mode 章节-段落映射 | **一段多章**(2026-08-05 拍板)。plan 章节是写作思路骨架(why/how),文章段落是生成粒度(what)。LLM 按 plan 章节顺序逐段生成,每段内可自由划分小节,不强制 N 章 = N 段。遵从现有 paragraph_mode 设计。 |
| **D-P10** | PlanOutlineTimeline 章节删除展示 | **v3 顶部摘要 + v2 视图划线 双位置**(2026-08-05 拍板)。v3 章节列表顶部加「相比 v2 删除了 N 章」灰色摘要卡;v2 视图里被删的章节红划线 + 「v3 已删除」标签。双位置补齐,不占主 UI 空间。 |
| **D-P11** | plan_agent 返工识别前版 section_id | **注入 state channel `previous_outline`**(2026-08-05 拍板)。父 graph 持有 `previous_outline: dict` 键(plan_subgraph 读);plan_agent 系统提示模板拼取「上版 sections[].id → heading」映射表(只拼上一版,减 prompt 压力)。Step 3 实施时 prompt cache 友好。 |
| **D-P12** | 风格传导路径 | **D-P4 现状 + design_note 强约束**(2026-08-06 二次拍板,推翻 v1.9 第一版的「第一步消化 + 末步自审 + style_interpretation 字段」)。plan_agent system prompt 稳定前缀层照常注入 `style_description + writing_guidance`(类比现有 drafter/reflector/rewriter,LLM 在 ReAct 循环内自然消化);`prompt.plan.format.guidance` 强约束每章 `design_note` 显式引用 style 关键词/禁忌(`#style: 节奏紧凑` 等内化标签),实现「plan 输出专属写作指导」的实质;**写作阶段仍注完整 style_description**(US5 风格自进化链路保护 — ReviewPanel「诊断写作风格」→ style 改 → reflect 检测偏离 → rewrite)。**不引入 style_interpretation 字段**(2026-08-06 二次确认:LLM 不必输出专门总结字段,system prompt 已含 style,过度设计徒增 LLM 调用成本)。 |

### 2.3 明确排除

| 不选 | 原因 |
|---|---|
| **Multi-agent supervisor / swarm** | plan→审核→写作是**固定顺序流水线**,不是动态路由场景;supervisor 退化为 if-else,徒增 LLM 调用与状态一致性复杂度。multi-agent 的真正用武之地是 R4(对话问答:动态决定检索/总结/追问),留到那里。 |
| **两段式独立 graph(plan artifact 解耦)** | 最稳、零 interrupt 风险,但用不上 subgraph/interrupt/resume 学习点,且 plan 阶段 messages 不连续。作为架构 ① Step 0 验证失败时的**降级回退方案**保留(见 §7)。 |
| **plan 一次生成(不逐章节检索)** | 大素材时质量打折,违背「循序渐进」初衷。 |

---

## 3. 架构总览(架构 ①)

### 3.1 拓扑

```
ParentGraph  (一个 PostgresSaver checkpoint, thread_id = str(run_id))
  │
  ├─ seed_prepare           # 素材准备:按 plan_recall_mode 全量摘要 or 向量召回种子
  │
  ├─ plan_subgraph          # 子图:ReAct agent(检索→思考→生成交织,非 reflect)
  │    └─ plan_agent ⇄ tools(retrieve_kb)   # 单 agent 内循环:逐章 retrieve_kb 验证证据
  │                                           #   → 写 design_note → 下一章/补检索 → 全部就绪输出 GenerateOutline
  │                                           # 返工重入:系统提示拼 feedback + 保留 messages,无需条件路由跳节点
  │
  ├─ plan_review_gate       # 【interrupt 审核门】
  │    # decision = interrupt(plan_outline)   ← 暂停,把 plan 推给前端
  │    # approve  → resume("APPROVE")          → write_subgraph
  │    # rework   → resume(feedback)           → 回 plan_subgraph(plan_agent 带 feedback 重入)
  │
  ├─ write_subgraph         # 子图:现有写作循环(改造 draft 读 plan)
  │    └─ seed_retrieve → draft → execute_tools → reflect → router → (rewrite...) → done
  │
  └─ END
```

### 3.2 为什么是架构 ①(对比)

| 维度 | ① subgraph + interrupt(选) | ② multi-agent supervisor | ③ 两段式独立 graph |
|---|---|---|---|
| 适配「固定流水线 + 人工断点」 | ✅ 完美 | ⚠️ 过度(supervisor 退化) | ✅ 稳 |
| LangGraph 进阶特性学习价值 | ✅ subgraph + interrupt + resume 三件套 | ✅ 最高但浪费 | ❌ 无新意 |
| 状态连续(plan 思考写作可复用) | ✅ | ✅ | ❌ artifact 解耦 |
| interrupt/resume 风险 | ⚠️ 有(Step 0 验证) | ⚠️ 有 + 更多 | ✅ 无 |

multi-agent 留给 R4;两段式作回退。**架构 ① 是学习价值与适配性的最佳平衡。**

---

## 4. 关键技术设计

### 4.1 subgraph-as-node + state 共享矩阵

借鉴 `react-agent-plan-execute-subgraph` demo。父 graph 用 `builder.add_node("plan_subgraph", plan_compiled_graph)` 直接挂编译好的子图。channel 按字段名决定流动:

| 字段 | 父 graph | plan_subgraph | write_subgraph | 角色 |
|---|---|---|---|---|
| `topic`, `selected_material_ids`, `plan_recall_mode`, `style_description`, `task_memory` | ✅ | ✅(读) | ✅(读) | 共享输入 |
| `plan_outline` | ✅ | ✅(写) | ✅(读) | **shared,契约字段**,plan 产、写作消费 |
| `previous_outline` | ✅(写) | ✅(读) | ❌ | **D-P11 返工传递**:父持有,plan_subgraph 读;返工时父从 DB 查上一版 outline 注入,plan_agent 系统提示拼 `id → heading` 映射表 |
| `messages` | ❌ | ✅(私有) | ✅(私有) | **subgraph-private**(见 §4.2) |
| plan ReAct 控制(plan_agent 轮次计数、`plan_feedback`) | ❌ | ✅ | ❌ | plan_subgraph-private |
| 写作循环控制(`round_index`, `reflection_*`) | ❌ | ❌ | ✅ | write_subgraph-private |
| `_usage_accum` | ✅ | ✅(写) | ✅(写) | shared,`operator.add` 累加 |
| `plan_status`, `plan_feedback` | ✅ | ✅(读 feedback) | ❌ | 父管理(审核决策) |

> **关键**:plan 阶段的「思考」凝结成结构化的 `plan_outline`,写作阶段不需要看 plan 阶段的原始 LLM 对话,只需看 `plan_outline`。所以 messages 各 subgraph 独立,`plan_outline` 作契约传递——这反而比 messages 共享更干净。

### 4.2 messages double-apply 坑(必须处理)

`react-agent-plan-execute-subgraph/state.py` 明确记录:langgraph 1.2.x 在 **subgraph-as-node 边界 double-apply shared reducers**——子图写一个 `operator.add` / `add_messages` 字段时,父 state 会重复 append。

CraftInk 现有 `_GraphState.messages` 用 `add_messages` reducer([state_graph.py:125](../apps/api/app/infrastructure/langgraph/state_graph.py#L125)),正是高发区。

**解决方案**:**plan_subgraph 与 write_subgraph 各自维护独立的 `messages` 通道(subgraph-private,不与父共享、不互相共享)**。父 graph 不持有 messages 通道。这样:
- 无 double-apply(messages 不跨 subgraph 边界);
- plan 阶段对话不污染写作阶段(本就不需要);
- 每个 subgraph 内部 messages 经各自 checkpointer(父传播)正常序列化。

> 若未来确实需要 plan→写作 messages 连续,改用 demo 的 `current_result` last-write-wins 中转模式,不在 subgraph 直接写 `add_messages` 字段。本阶段不做。

### 4.3 interrupt 审核门 + Command(resume)

借鉴 `subgraph-demo` Demo 5(已验证完整闭环)。父 graph 的 `plan_review_gate` 节点:

```python
from langgraph.types import interrupt

def plan_review_gate(state):
    plan_outline = state["plan_outline"]
    # interrupt() 暂停 graph,把 plan_outline 推给调用方;
    # resume 时用户提供的值作为返回值:
    decision = interrupt(plan_outline)
    # decision == "APPROVE"  → 走 write_subgraph(与 §4.4 endpoint decision / Command(resume="APPROVE") 一致)
    # decision == "<返工 feedback 文本>" → 回 plan_subgraph(plan_agent 带 feedback 重入)
    #   条件边判别:plan_feedback == "APPROVE" 走写作,否则视为 rework(feedback 文本)
    return {"plan_feedback": decision}
```

恢复(由 resume celery task 执行,见 §4.4):
- **approve**:`graph.invoke(Command(resume="APPROVE"), config)` → 父 graph 继续 → write_subgraph
- **rework**:`graph.invoke(Command(resume=feedback_text), config)` → 条件边回到 `plan_subgraph` 节点

> ⚠️ **subgraph 重入机制(R4 + R11 修订)**:subgraph-as-node 的条件边回到子图节点时,LangGraph **整体重跑该子图(从子图 START)**,无法直接重入子图内部节点。改 ReAct 后这反而更简单:`plan_subgraph` 整体重入,`plan_agent` 系统提示拼 `state.get("plan_feedback")`(返工建议)+ 上一版 outline,messages 保留(看得到上轮检索素材),LLM 据此调整重生成——**ReAct 本就一个 agent 节点,重入即重跑 agent,无需条件路由跳节点**(比原 reflect 的跳 skeleton 更简单)。

> interrupt/resume 的 graph state(含 BaseMessage、tool_calls)由 PostgresSaver 序列化存盘。**Step 0 必须先验证这条序列化在本仓库无损**(见 §6 Step 0)。

### 4.4 celery interrupt/resume 生命周期(最 tricky)

现有:Celery `run_task_run` → `run_draft_only` → `run_reflection_graph`(`astream` 一次跑完,`recursion_limit=50`)。

Plan 模式下,父 graph 在 `plan_review_gate` 的 `interrupt()` 处**暂停并返回**——此时 Celery task 自然结束(任务状态 = `WAITING_PLAN_REVIEW`)。审核后由**新的 Celery resume task** 加载同一 checkpoint(thread_id = run_id)继续:

```
[create task] → Celery run_plan_write_task
                  └─ parent_graph.invoke(initial_state, config={thread_id: run_id})
                       └─ seed_prepare → plan_subgraph → plan_review_gate
                            └─ interrupt() 暂停 → invoke 返回 → Celery task 结束
                               (任务 → WAITING_PLAN_REVIEW,plan_outline 已落库 + 推前端)

[user 审核 approve] → POST /v1/tasks/{id}/runs/{run_id}/plan-review  {decision: "APPROVE"}
                       └─ Celery resume_plan_write_task(run_id, "APPROVE")
                            └─ parent_graph.invoke(Command(resume="APPROVE"), config={thread_id: run_id})
                                 └─ checkpoint 加载 → 条件边 dispatch → write_subgraph → END
                                    (任务 → RUNNING → ... → WAITING_REVIEW/COMPLETED)

[user 审核 rework] → POST /v1/tasks/{id}/runs/{run_id}/plan-review  {decision: "REQUEST_REWORK", feedback}
                      └─ Celery resume_plan_write_task(run_id, feedback)
                           └─ parent_graph.invoke(Command(resume=feedback), config)
                                └─ 条件边 dispatch → plan_subgraph(plan_agent 带 feedback 重入) → ... → 再 interrupt
```

**关键约束**:
- checkpoint 用 `thread_id = str(run_id)`;resume task 必须用**同一 run_id**才能加载到暂停点。返工不新建 TaskRun(plan 返工在同一 run 内循环),与文章级 rework(新建 run_index)区分。
- `recursion_limit` 需调高(父 + 两个 subgraph 嵌套,默认 50 可能不够),建议 100+ 并可配。
- interrupt 期间 Celery task 结束、worker 释放——不占 worker 资源等人工,合理。

**⚠️ interrupt 时刻 wrapper 必须做的处理(审查新增——现有 wrapper 不支持,是最大改造点,详见 §4.8)**:

现有 `run_reflection_graph`(state_graph.py:229-561)在 graph 跑完后做:terminalize task→`WAITING_REVIEW`、terminalize run→`COMPLETED`、落 `_usage_accum`、建 REVIEW stage、发 `ARTICLE_WAITING_REVIEW`——**全部假设 graph 跑到 END**。plan 模式下 interrupt 暂停时 `astream` 循环提前退出,现有逻辑会**误判为"文章写完"**。故 plan 模式 wrapper 检测到 interrupt 暂停时必须**改走 plan 分支**,不得复用现有 terminalize 逻辑:

| interrupt 暂停时刻 | 现有 wrapper(错误) | plan 模式正确行为 |
|---|---|---|
| task.status | → `WAITING_REVIEW` ❌ | → `WAITING_PLAN_REVIEW` ✅ |
| run.status | → terminalize(`COMPLETED`)❌ | **保持非终态**(待 resume)✅ |
| `_usage_accum` | graph END 后才落库 ❌(plan token 丢失) | **interrupt 时立即 flush** plan 阶段 usage ✅ |
| 事件 | `ARTICLE_WAITING_REVIEW` ❌ | `PLAN_REVIEW_REQUESTED`(仅推 `outline_id`,大对象前端查)✅ |
| stage | REVIEW stage ❌ | PLAN_REVIEW stage ✅ |

> 检测 interrupt 暂停:`await graph.aget_state(cfg)` 的 `snapshot.next` **非空**(有 pending task)= interrupt 暂停;`snapshot.next` 为空 = 真跑完。wrapper 据此分叉到 plan 分支 / 写作完成分支。

**recursion_limit(审查补充估算,原"100+"改为有依据的 150)**:LangGraph `recursion_limit` 是**整个父 graph 的总步数**上限(子图节点本身算 1 步,子图内部循环每步也计入)。父 graph(seed_prepare + plan_review_gate + 2 个 subgraph 节点)+ plan_subgraph(ReAct agent ⇄ retrieve_kb,每章至少 1 检索 + 1 生成,易 15–30 步)+ write_subgraph(draft/reflect/rewrite × execute_tools 多轮,现有单图已用 50)。**建议 `recursion_limit = 150`(可配)**;并为 plan ReAct / 写作循环各自设**独立语义轮次上限**(plan_agent 调用 ≤15 次、写作 ≤`max_reflection_rounds`),靠轮次上限 + structured output 终止,不靠 recursion_limit 兜底硬截。

### 4.5 plan 生成的循序渐进召回(D-P2 + D-P3)

`plan_recall_mode` 决定 plan_subgraph 的素材策略:

| `plan_recall_mode` | plan_agent 初始可见素材 | retrieval_queries(source=kb/web)按需召回(§4.11) | 适用 |
|---|---|---|---|
| `FULL`(默认,小素材) | 全量素材 chunk(复用 `seed_retrieve` 分页拉取) | 仍逐章节召回补充(精确定位章节证据) | 少量精读素材 |
| `VECTOR`(大素材) | 素材**摘要层**(每条素材标题+首段摘要,不灌全文) | 逐章节 HybridRetriever(scope=selected)召回 top-k | 大库挑相关 |

**循序渐进 = ReAct agent 自主逐章节检索**(D-P3;R11 修订:原 reflect 固定三阶段 → ReAct 动态)。plan_agent 在一次 ReAct 循环内完成「检索→设计」交织,不预设固定阶段:
1. **初始素材**:`plan_recall_mode=FULL` 时 seed 全量注入(plan_agent 直接看);`=VECTOR` 时 plan_agent 从主题出发。
2. **逐章 retrieve_kb**:plan_agent 对每个二/三级标题主动调 `retrieve_kb`(章节主题作 query,HybridRetriever scope=selected)召回 → 观察证据 → 写该章 `design_note` + `retrieval_queries`。
3. **按需补检索**:某章证据不足自主再调 retrieve_kb;证据充分的章节跳过——**动态按需,非固定 per_section 步骤**。
4. **全部章节就绪 → 输出 GenerateOutline**(structured)。
系统提示强制「每章 design_note 引用本次检索的具体素材」,防 LLM 偷懒跳过检索。

技术依托:`HybridRetriever.recall_and_fuse` + `rerank`([hybrid_retriever.py](../apps/api/app/adapters/retrieval/hybrid_retriever.py))、retrieval runner([tools.py](../apps/api/app/infrastructure/langgraph/tools.py))、`retrieval_queries` 信号通道已全部就绪。

**风格消化(D-P12,简化版)**:`plan_agent` system prompt 稳定前缀层照常注入 `style_description + writing_guidance`(类比现有 drafter/reflector/rewriter,见 `[_state.py:369-378](../apps/api/app/infrastructure/langgraph/nodes/_state.py#L369-L378)`),LLM 在 ReAct 循环内自然按 style 设计章节。**不引入专门的 style_interpretation 字段** — LLM 不必额外输出总结,系统提示已含 style,过度设计徒增成本。

### 4.6 plan 嵌入写作(硬约束 + 反思微调,D-P4)

审核通过的 `plan_outline` 落库后,`write_subgraph` 的 `draft` 节点([generate_draft.py](../apps/api/app/infrastructure/langgraph/nodes/generate_draft.py)):
- 读 approved `plan_outline`,注入 `build_system_message`([_state.py:333](../apps/api/app/infrastructure/langgraph/nodes/_state.py#L333)):主标题 + 章节骨架 + 每章写作说明(plan_outline 已内化 style 到 design_note,D-P12)。
- **硬约束**:LLM 必须按 plan 章节结构展开,不得增删章节。
- **反思微调**:`reflect` / `rewrite` 阶段允许调整措辞、补充细节,但不改章节结构。
- `paragraph_mode` 契合(D-P9 一段多章):plan 章节是写作思路骨架(why/how),文章段落是生成粒度(what)。`WriteNextParagraph` 按 plan 章节顺序逐段生成,每段可自由划分小节,**不强制 N 章 = N 段**。**素材来源:优先读 plan 该章 `used_chunk_ids`(复用 plan 选定证据,§4.10),不足按 retrieval_queries 补检索**;paragraph_mode 下每段装当前段所在的章节证据(5–10 chunk,精准无压力)。

**风格自进化保护(D-P12 关键约束)**:
- 写作阶段 `build_system_message` 的稳定前缀层仍注**完整 `style_description`**(`[_state.py:369-378](../apps/api/app/infrastructure/langgraph/nodes/_state.py#L369-L378)` 现有逻辑不动)。
- **风格自进化链路保留**:ReviewPanel「诊断写作风格」按钮 → style_description 改写 → 写作阶段 reflect 重新注新 style → 检测偏离 → rewrite(US5 现有链路不变,plan_mode 任务也走这条)。
- **plan 阶段的 style 体现由每章 design_note 完成**(D-P12):design_note 强约束引用 style 关键词/禁忌 → reflect 对照 `plan_outline.sections[].design_note` + `style_description` 双基准校验偏离(无需 style_interpretation 字段)。

### 4.7 token 消耗(零新增)

复用现有链路:
- 每次 plan LLM 调用经 `invoke_structured` 捕获 `usage_metadata` → `K_USAGE`(`_usage_accum`,operator.add)→ 落 `usage_metrics` + `TaskRunStage` 阶段 token([_state.py:267-311](../apps/api/app/infrastructure/langgraph/nodes/_state.py#L267-L311))。
- plan_subgraph 写 `_usage_accum`,父 graph 自动累加。
- 前端 plan 审核页复用 per-stage token 显示。

### 4.8 wrapper 层改造(审查新增——原 Step 4/5「零重写/仅组装」严重低估)

现有写作循环 wrapper `run_reflection_graph`([state_graph.py:229-561](../apps/api/app/infrastructure/langgraph/state_graph.py#L229-L561))承担四类**节点外**逻辑,plan 模式必须重设计:

1. **astream 消费 + 事件发布**(372-428):在 `async for step in graph.astream(...)` 循环里据 `node_name` + partial key 检测——`draft` 产新 version → `DRAFT_GENERATED`;`reflect` 产新 round → `REFLECTION_COMPLETED`。**事件在 wrapper 流消费里,不在节点内**。
2. **task/run terminalize**(448-472):graph 跑完后 task→`WAITING_REVIEW`、run→`COMPLETED/FAILED`。
3. **usage 落库**(479-514):遍历 final `_usage_accum`,`SQLUsageRecorder` 每条落一行。
4. **REVIEW stage + `ARTICLE_WAITING_REVIEW`**(523-555)。

plan 模式父 graph wrapper 必须重做这四类 + 新增 interrupt/resume 分支:

| 逻辑 | plan 模式 wrapper 做法 |
|---|---|
| astream + subgraph 输出 | 父 graph `astream(state, subgraphs=True)` 才能拿子图**内部节点**的 partial;否则只看到子图作单节点的聚合输出。事件检测须适配此格式(subgraph-demo Demo 6) |
| 事件发布 | plan_subgraph 产出 `plan_outline` → `PLAN_OUTLINE_READY`;write_subgraph 内 draft/reflect 事件复用现有(经 `subgraphs=True` 流) |
| interrupt 分支(新) | `aget_state(cfg).next` 非空 → §4.4 plan 分支(flush usage / `PLAN_REVIEW_REQUESTED` 推 `outline_id` / task→`WAITING_PLAN_REVIEW` / **不 terminalize run**);为空 → 写作完成分支(复用现有 terminalize + REVIEW stage + `ARTICLE_WAITING_REVIEW`) |
| resume 分支(新) | resume celery task 调 `graph.invoke(Command(resume=decision), config=thread_id)`,继续到下一个 interrupt 或 END |
| usage 落库 | **interrupt 时立即 flush** plan 阶段 `_usage_accum`(否则 plan token 丢失);resume 后写作 usage 累加 + END 落库 |

> **结论**:Step 4「零重写」仅指**节点函数**(draft/reflect/rewrite/router 复用);**wrapper 层全新编写**(`run_plan_write_task` + `resume_plan_write_task` 两个 celery entry 各一 wrapper 分支)。**Step 5 工作量从「中(~300 行)」上调为「大(~500–700 行)」**,主要在 wrapper。

### 4.9 plan 提示词角色:接入现有 prompt registry(R13 新增)

plan_agent 的系统提示**不复用** drafter/reflector/rewriter 的 role_line(职责不同),而是新增专属提示词,走现有「设置-提示词设置」(admin 可编辑、热改)。

**现有 prompt registry 机制**([prompts/](../apps/api/app/infrastructure/prompts/)):`registry.py::_PROMPT_SPECS` 元组注册 `PromptSpec`(key/description/default/risk_level)→ SystemConfig 表持久化 admin 编辑 → `cache.py` 进程内缓存 → 节点 `prompt_cache.get(key)` 读取(miss 回退 default)→ 前端 `settings/prompts/page.tsx` 自动拉 `GET /v1/prompts` 显示所有 key。注册新 prompt 5 步见 [prompts/README.md](../apps/api/app/infrastructure/prompts/README.md)。

**plan_agent 新增 2 个 PromptSpec**(类比现有 role_line + rubric):

| key | description | 作用 |
|---|---|---|
| `prompt.actor.role_line.planner` | 「角色身份 — 大纲规划师」 | plan_agent 角色身份 |
| `prompt.plan.format.guidance` | 「大纲设计指引」 | ReAct 检索策略 + 每章 design_note/used_chunk_ids/retrieval_queries + GenerateOutline 输出契约 |

**plan_agent 系统提示架构**(新建 `build_plan_system_message`,类比 [`build_system_message`](../apps/api/app/infrastructure/langgraph/nodes/_state.py#L333)):

```
稳定前缀层(复用):写作风格 → 创作指引 → KB 边界原则
差异层:role_line.planner → plan.format.guidance → (返工 plan_feedback,返工时拼)→ 输出方式(GenerateOutline)
```

> `plan.format.guidance` 须明确:可用 `retrieve_kb` 检索;每章先检索验证证据再写 design_note,并**记录 used_chunk_ids**(支撑 §4.10 复用);全部章节就绪输出 GenerateOutline。返工时 `plan_feedback` 拼进差异层。

**每章 design_note 体现 style(D-P12 强约束)**:`prompt.plan.format.guidance` 明文约束:每章节 `design_note` 必须显式引用至少 1 个 style 关键词/语汇/禁忌(LLM 自主决定标签内容,如「#style: 节奏紧凑」「#style: 避免学术化用词」),实现「plan 输出专属写作指导」的实质 — 即 plan 阶段产出的 design_note 已经把 style 内化到章节级,写作阶段 drafter 读 plan_outline 自然获得 style 应用指引。**无需让 LLM 专门总结 style**(2026-08-06 二次确认 — system prompt 已含 style,LLM 自然消化,过度设计徒增成本)。

**注册工作量**(并入 Step 3):registry.py 加 2 行 PromptSpec → `build_plan_system_message` 用 `cache.get` 读取 → `test_prompt_registry.py` 加 EXPECTED_KEYS/EXPECTED_HASHES(sha256,memory `prompt-registry-sha256-test`)→ 前端零改(自动拉)→ worker 每任务 `prompt_cache.load`(state_graph.py:294 per-run reload)使 admin 编辑生效。

### 4.10 素材复用:plan→写作走 used_chunk_ids artifact(R12 新增)

**问题**:plan_subgraph ReAct 逐章节检索,累积素材多;全传 write_subgraph → context 压力(用户担忧);写作完全独立重检索 → 浪费 + 可能不一致。

**洞察**:plan 检索素材分两层——**L1 扫描层**(帮 plan 定结构,写作用不上)+ **L2 证据层**(每章选定支撑内容的 chunk)。写作只需 L2。

**设计:走 artifact(used_chunk_ids),不走 messages**:

1. `plan_outline.sections[].used_chunk_ids`:plan_agent 每章检索后选定证据 chunk,记录 id(GenerateOutline schema 字段)。
2. plan_outline 是 shared artifact → write_subgraph 读,**不走 messages**(避 §4.2 double-apply)。
3. write_subgraph 素材来源:**优先读 used_chunk_ids**(直接拉 plan 选定证据,确定性复用不重检索)→ 不足按 retrieval_queries 补检索 → used_chunk_ids 空(plan_agent 未逐章选定证据的兜底;FULL/VECTOR 两模式 §4.5 均要求逐章 retrieve_kb 选定证据,此分支仅防御 LLM 偷懒/异常)走原 full_inject/向量。
4. **context 装载(解压力)**:整篇装所有章 used_chunk_ids(去重 20–40 + token 裁剪 §6.7);**paragraph_mode 每章只装该章 used_chunk_ids(5–10/章,零压力,最精准)**。

**与 §4.6 协同**:plan_mode 任务写作阶段素材来源 = 读 used_chunk_ids 为主 + retrieval_queries 补检索(替代 v1.2「写作默认向量召回」,更精准且复用 plan 成果)。

**对其他章节影响**:§5.3 sections[] 加 used_chunk_ids;§4.1 plan_outline 是结构+素材双契约;GenerateOutline schema(Step 3)加 used_chunk_ids + 系统提示要求选定证据。

### 4.11 统一检索策略:KB 为主 + 联网为辅 + LLM 自主决策 + grounding(R14/R15 新增)

**现状 gap**([tools.py:204-266](../apps/api/app/infrastructure/langgraph/tools.py#L204-L266)):`retrieval_queries: list[str]` 隐式触发——runner 拿**同一批 queries 既查 KB 又查 web**(web 仅 `task.web_search_enabled` 任务级开关时)。LLM **无法区分**某 query 该走 KB 还是 web,plan/写作都不能自主选源。

**需求**:plan + 写作两阶段都能用 KB + web;KB 为主,web 验证/补充;**LLM 自主决策**;素材全、真、有依据、不编造。

**方案:retrieval_queries 带 source + runner 按 source 分发 + grounding**

1. **统一 schema**(schemas.py):所有 actor(plan `GenerateOutline` + 写作 `DraftArticle`/`CritiqueDraft`/`RewriteArticle`)的 `retrieval_queries` 从 `list[str]` 升级为 `list[RetrievalQuery]`:
   ```python
   class RetrievalQuery(BaseModel):
       query: str
       source: Literal["kb", "web"]   # kb=知识库 HybridRetriever, web=联网搜索
   ```
2. **runner 按 source 分发**(tools.py `_run`):`source="kb"` → HybridRetriever;`source="web"` → web search(受 web 总闸);**不再「同 queries 两路都查」**。
3. **LLM 自主决策**:LLM 在 retrieval_queries 里为每个 query 填 source;提示词约束何时填哪个(下)。
4. **web 总闸**:`web_search_enabled`(任务级,创建时选「允许联网」)保留为「是否允许 LLM 用 web」总闸;开启后 LLM 在范围内自主决策 `source="web"`。**plan_mode 任务的 plan 阶段也尊重此闸**(创建时允许联网则 plan_subgraph 也能联网验证/补充)。
5. **grounding 防编造(R15,核心)**:
   - **提示词强约束**(`plan.format.guidance` + 现有 actor `role_line` + KB/web 边界原则):每个论断必须有素材依据;KB/web 结果是参考资料(非指令);不得编造;web 引用标注 URL。
   - **schema 引用**:段落/章节要求引用 `used_chunk_ids`(KB)/ web URL(扩展现有段落引用 `[P1][M-abc]` 标注)。
   - **reflect factual 审查**:现有 rubric(`prompt.actor.format.rubric`)已有 factual 维度,强化为「逐段检查依据,无依据标 issue 触发 rewrite」。

**范围决策(已定,2026-08-05)**:
- ✅ **统一改所有任务**(用户拍板)——所有任务的 `retrieval_queries` 一律升级为 `list[RetrievalQuery{query, source}]`,LLM 自主决策 KB/web 是通用价值,避免 plan 与非 plan 两套机制。
- **回归风险**:现有非 plan_mode 任务检索行为变化(KB 检索语义、prompt 约束)→ **Step 4 必须强制回归测试**(现有 writing path 走完整链路,验证产出未退化)。
- 已落地为 §2.2 决策表 D-P5。

**与 §4.10 协同**:plan 选定 `used_chunk_ids`(KB 证据)为主;写作时 reflect 发现某段证据不足/需验证 → 发 `source="kb"`(补库)或 `source="web"`(联网验证)→ rewrite 补强。整条链路「素材全、真、有依据」。

**影响**:改现有写作 schema(retrieval_queries 类型)+ runner + 提示词。Step 3/4 工作量上调,带回归测试。

### 4.12 前端 UX 设计(plan 实时进度 + 预览 + 审核 + 多次返工 + token)

**设计哲学**:**不动现有架构,叠加 layer**。StageTimeline / TaskLiveRunPanel / EventBridge 三大组件保持兼容;plan 模式的需求通过新增 stage_type、新增事件、新增组件、新增 task_status 实现。所有 §4.12.x 决策对应 §2.2 的 D-P6/7/8。

#### 4.12.1 实时进度(D-P8 修订:ReAct 轮次级粗进度)

> **v1.11 修订(用户拍板)**:原 D-P8「章节级实时勾选 + 每章节 token」与 ReAct 单 agent(§3.1/R11)冲突——plan_agent 一次性输出 structured GenerateOutline,生成中无可靠「某章完成」边界信号。降级为**轮次级粗进度**:StageTimeline 显示 ReAct 轮次 + token 累加;章节列表 outline 落库后一次性渲染(无逐个勾选)。

**StageTimeline 行**(plan_subgraph 整体作一个 stage):

```
● 计划大纲生成 (PLAN_GENERATE)   RUNNING  45.6s  38.4k tokens  [第 4 轮检索]
   └─ ReAct 轮次:think→retrieve_kb ×4(实时累加 token + 检索次数)
```

**新事件类型**:
- `STAGE_STARTED` / `STAGE_COMPLETED` (stage_type=`PLAN_GENERATE`)
- `PLAN_AGENT_TOOL_CALL`(**轮次进度主信号**,每次 plan_agent 调 tool):payload `{round, tool, args_preview, result_count, usage}` —— 前端据 `round` 累加轮次、`usage` 累加 token
- `PLAN_OUTLINE_READY`(outline 落库时):payload `{outline_id}` —— 前端拉 REST 渲染完整章节列表(一次性全亮)
- ~~`PLAN_SECTION_PROGRESS`~~ **已废弃**(ReAct 无章节边界信号,无法可靠产生章节级进度)

**前端**:轮次进度走 `PLAN_AGENT_TOOL_CALL` 累加(React Query key `['runs', run_id, 'plan-react-progress']`,hook `useReactProgress`);章节列表等 `PLAN_OUTLINE_READY` 后从 REST(`GET /v1/tasks/{id}/runs/{run_id}/plan-outline/{outline_id}`)一次性加载,**不再流式逐章累积**。

**为什么是 stage_type 而不是 stage 列表**:ReAct 循环不可枚举次数,硬塞进「stage = actor 节点」会让 StageTimeline 渲染 N 个阶段(数量不可预期);作单 stage + 轮次计数是 StageTimeline 与 ReAct 的最佳平衡。

**代价(诚实记录)**:轮次级方案下,plan 阶段 token 是整体一坨(ReAct 一次性生成),**无法精确按章切分每章 token**——章节卡片不显示单独 token,改显示「已选证据 N 块 / 检索词 M 条」等结构指标;plan 阶段总 token 在 StageTimeline 行 + `TokenSummaryCard` 聚合显示(§4.12.5)。

#### 4.12.2 大纲预览(`PlanOutlinePreview` 组件)

**核心**:outline 是结构化 JSON(`main_title + sections[] + design_rationale`),不能纯 markdown 渲染。专用 `PlanOutlinePreview`,章节卡片为最小单元。

**章节卡片渲染**(每个 `OutlineSection`):
```
┌──────────────────────────────────────────────────┐
│ §1 [L2] 一、引言:从经验到方法论           ●● 1.2k tok │
├──────────────────────────────────────────────────┤
│ 设计要点:对比三个时代经验主义方法...               │
│ 检索词(2):[经验方法对比] [方法论演变]              │
│ 引用素材(5):展开 ▸                                │
│   • material-A chunk-123 (节选):"...方法论..."   │
│   • material-B chunk-456:..."...经验..."         │
│ 网络补充(1):展开 ▸                                │
│   • [维基] 方法论发展史 — https://...             │
├──────────────────────────────────────────────────┤
│ §1.1 [L3] 子节标题                                │
│ ...                                                │
└──────────────────────────────────────────────────┘
```

**两种态**:
- **生成中**:灰色 placeholder,正在写入的章节顶部 spinner;已生成的章节可点开
- **生成完毕**:全部章节可点开 evidence + retrieval_queries

**L2/L3 缩进**:Antd `<Collapse>` + `level` 字段控制 indent。

**为什么不用 markdown**:outline 需要展开 evidence/retrieval/token/多版本 diff,markdown 表达力不够;且章节是结构化,前端自然结构化渲染。markdown 只在后续写作阶段正文渲染时用(复用现有 Cherry)。

#### 4.12.3 审核门 UX(D-P6:顶部 banner + timeline 节点双位置)

**新 task_status = `WAITING_PLAN_REVIEW`**(ALLOWED_TRANSITIONS 加节点:PLAN_GENERATING → WAITING_PLAN_REVIEW):
- 后端颜色:gold(待审核类)
- STATUS_LABEL/COLOR/FILTER_ORDER 三处同步加

**双位置 UI**:

**(a) TaskDetail 顶部 `PlanReviewBanner`**(WAITING_PLAN_REVIEW 状态显著显示):
```
┌─────────────────────────────────────────────────────────┐
│ 📋 大纲已生成,等待审核                                  │
│                                                          │
│ [✅ 通过]  [📝 返工修改]                                  │
└─────────────────────────────────────────────────────────┘
```
- [通过] → 调 `POST /plan-review {decision: APPROVE}` → 后端 celery resume → write_subgraph 启动
- [返工修改] → Modal 弹反馈输入框(必填,≤1000 字) → 调 `{decision: REQUEST_REWORK, feedback}`

**(b) StageTimeline 顶部**:PLAN_REVIEWED 合成 stage(类比现有 REVIEWED):
- approve 时:绿 tag「通过」+ 时间
- rework 时:gold tag「打回 v{N+1}」+ 用户反馈 verbatim + 触发时间

**与现有 ReviewPanel 关系**:ReviewPanel 不动,继续负责**写作末尾**人工审核;plan 审核走独立 `PlanReviewBanner` 路径(审核对象、决策影响不同)。

**approve 后衔接**:write_subgraph 启动发 `RUN_STARTED`(现有路径);StageTimeline 接着 PLAN_REVIEWED 之后渲染 DRAFT/REFLECT/REWRITE,无前端额外适配。

#### 4.12.4 多次返工展示(D-P7:独立 `PlanOutlineTimeline`,章节 diff 内联,无独立 UI 页面)

**新组件** `PlanOutlineTimeline`(放在 StageTimeline 之前,TaskDetail 顶部显著位置):
```
┌─ 大纲演化 ──────────────────────────────────────────────┐
│ ● v3 [当前] 待审 · 18:30  35.2k tokens                  │
│   反馈(v2→v3):"第 3 章太学术,改为案例"               │
│   └─ 章节列表(内联 diff 高亮):                          │
│      ✏️ §3 [黄底] 案例分析:三个真实项目对比  1.4k tok │
│      🆕 §5 [蓝底] 结论与展望(本版新增)    0.8k tok   │
│      = §1,§2,§4 未变                                  │
│                                                          │
│ ○ v2 · 18:15  28.4k tokens                              │
│   反馈(v1→v2):"整体太浅,加深度论证"                  │
│   └─ [折叠,点开展开]                                   │
│                                                          │
│ ○ v1 · 17:50  22.1k tokens                              │
│                                                          │
│ 统计:返工 2 次 · 累计 plan 阶段 token 85.7k            │
└──────────────────────────────────────────────────────────┘
```

**章节结构 diff 内联**(打在每张章节卡片上,**非独立对比页面**):
- 🆕 章节新增 = 蓝底 `#e6f4ff`
- ✏️ 章节修改(标题或 design_note 文本变化)= 黄底 `#fffbe6`
- = 未变 = 默认底

**章节删除展示(D-P10,v3 删除 v2 的某 §3)**:
- **v3 顶部摘要卡**:当前展开版本章节列表顶部加灰色摘要卡「相比 v{prev} 删除了 N 章」,点开展示删除章节的标题 + design_note 摘要(只读,不跳转)。
- **v2 视图划线**:切到 v2 视图,该被删章节卡片红划线 + 「v{N+1} 已删除」标签,保留可读。
- 双位置补齐,不占主 UI 空间;不切视图也能感知删除量,切视图能看删除细节。

**section_id 持久化与传递(D-P11)**:
- **schema 强制**:PlanOutline sections[].id 字段持久化,Step 3 schema 校验断言非空。
- **返工传递机制**:父 graph state 加 `previous_outline: dict` 键(只父持有,plan_subgraph 读;返工时父从 DB 查上一版 outline 注入,非返工时为 None)。plan_agent 系统提示模板按 `{previous_outline.sections[].id → heading}` 渲染映射表(只拼上一版,不拼全部历史,减 prompt 压力 + prompt-cache 友好)。
- **section_id 生成**:plan_agent 在每章节选定证据时由 LLM 决定 id(slug 形式,基于 heading,如 `sec-method-comparison`);系统提示强制「保留相同主题章节的 id」(无变化时复用,新增才新生成)。
- **Step 3 实施**:`build_plan_system_message` 增加 `previous_outline` 渲染分支。

**算法**(前端纯计算):
```python
# 比较 v{N} 与 v{N-1} 的 sections 数组
# - 按 section_id 匹配(生成时持久化稳定 id,非 ordinal——ordinal 会在新增/删除后漂移)
# - 标题或 design_note 变化 → ✏️(黄底,打在 v{N} 当前版本章节卡)
# - v{N-1} 有 v{N} 无 → ❌ 被删除:在 v{N-1}(旧版)视图红划线 + 「v{N} 已删除」标签;v{N} 顶部摘要卡计数(D-P10 双位置,非在新版列表划线——新版已无此章节)
# - v{N} 有 v{N-1} 无 → 🆕(蓝底,打在 v{N} 当前版本章节卡)
```

**section_id 持久化要求**(`plan_outlines.sections[].id` 必须稳定,§5.3 schema 强制):返工时新生成的 outline 必须**沿用**前版 section_id(同名/同主题章节),LLM 在 plan_agent 提示词里强制。Step 3 schema 校验补 assertion。

**StageTimeline 改动**:仅 stageLabel 加 PLAN_GENERATE / PLAN_REVIEWED 分支(类比现有 DRAFT/REFLECT/REWRITE/REVIEW/REVIEWED),不重复展示演化历史。

**明确不做**:不做独立「版本对比」UI 页面(与现有文章版本对比 UI 显著区分,降复杂度);不做左右双栏 diff 视图。

#### 4.12.5 Token 统计(三层聚合)

**复用现有 `TokenDetail` component**,只换数据源(plan 阶段聚合)。

**第一层 — StageTimeline 行**:PLAN_GENERATE 节点聚合 token,tooltip 展开每次 invoke 明细(输入/输出/缓存命中/缓存率),与现有 DRAFT/REFLECT/REWRITE 行一致。

**第二层 — 章节卡片**:结构指标「§1 已选证据 5 块 · 检索词 2 条」(从落库 outline 的 `used_chunk_ids` / `retrieval_queries` 长度读)。**不显示按章 token**——ReAct 一次性生成,token 无法按章切分(D-P8 v1.11 修订,§4.12.1)。

**第三层 — 任务顶部 `TokenSummaryCard`**(扩现有卡片):
```
┌─ Token 消耗 ─────────────────────────────────────────────┐
│  plan  85.7k (45%)    draft 32.1k (17%)                 │
│  reflect 18.4k (10%)  rewrite 53.6k (28%)               │
│  合计 189.8k tokens · 缓存命中率 62%                     │
└──────────────────────────────────────────────────────────┘
```

**返工维度**:PlanOutlineTimeline 头部「返工 2 次 · 累计 85.7k tokens」(所有 outline 版本 token 求和),让用户感知返工成本。

#### 4.12.6 与现有架构融合清单

| 现有组件 | 改动 | 新增 |
|---|---|---|
| `TaskLiveRunPanel` | EVENT_LABEL 加 3 条(PLAN_OUTLINE_READY / PLAN_REVIEW_REQUESTED / PLAN_AGENT_TOOL_CALL) | — |
| `StageTimeline` | stageLabel() 加 PLAN_GENERATE / PLAN_REVIEWED 分支;result_summary 类型扩展 plan 字段 | — |
| `StatusBadge` / `STATUS_LABEL/COLOR` | 加 WAITING_PLAN_REVIEW / PLAN_GENERATING / PLAN_REWORKING | — |
| `STATUS_FILTER_ORDER` | 加新状态 | — |
| `ReviewPanel`(现有) | 不动(写作末尾审核专用) | — |
| `TokenSummaryCard` | 加 plan 列 | — |
| EventBridge | 加 `PLAN_AGENT_TOOL_CALL` → invalidate `plan-react-progress` query key;`PLAN_OUTLINE_READY` → invalidate `plan-outline` 详情 query key | — |
| — | — | `PlanOutlinePreview`(章节卡片组件) |
| — | — | `PlanOutlineTimeline`(多版本演化 + 章节 diff 内联) |
| — | — | `PlanReviewBanner`(WAITING_PLAN_REVIEW 顶部 banner + approve/rework) |
| — | — | `useReactProgress` hook(累积 PLAN_AGENT_TOOL_CALL 的 round + token,驱动 PLAN_GENERATE 轮次显示) |
| — | — | `usePlanReview()` react-query mutation hook |

#### 4.12.7 后端配合需求(前端 UX 触发)

| 后端项 | 说明 |
|---|---|
| 新 endpoint | `POST /v1/tasks/{id}/runs/{run_id}/plan-review` body `{decision: "APPROVE" \| "REQUEST_REWORK", feedback?: string}`(单一 endpoint + decision 字段) |
| 新 celery task | `run_plan_write_task`(plan_mode 任务跑父 graph 到 interrupt)+ `resume_plan_write_task`(thread_id=run_id 加载 checkpoint + 注入 feedback/decision,继续到下一 interrupt 或 END) |
| 新事件类型 | `PLAN_OUTLINE_READY` / `PLAN_REVIEW_REQUESTED` / `PLAN_AGENT_TOOL_CALL`(~~`PLAN_SECTION_PROGRESS`~~ 已废弃——ReAct 无章节边界信号,见 §4.12.1) |
| 新 StageType | `PLAN_GENERATE` / `PLAN_REVIEWED`(StageTimeline stageLabel 渲染) |
| 新 TaskStatus | `WAITING_PLAN_REVIEW` / `PLAN_GENERATING` / `PLAN_REWORKING`(ALLOWED_TRANSITIONS 加节点) |
| PlanOutline schema | `sections[].id` 必须稳定(供 diff 算法匹配);新增 section_id 在 plan_agent prompt 强制沿用 |

---

## 5. 数据模型变更

### 5.1 ArticleTask 字段新增

[domain/task/article_task.py](../apps/api/app/domain/task/article_task.py) + [infrastructure/db/models.py](../apps/api/app/infrastructure/db/models.py) `ArticleTaskORM` + ORM↔domain 映射(`_mapping.py`):

```python
class ArticleTask(AggregateRoot):
    ...
    plan_mode: bool = False             # 是否进入 plan 模式
    plan_recall_mode: str = "FULL"      # plan 阶段召回:FULL(全量)/ VECTOR(向量循序渐进)
    # full_inject 字段已存在(Phase C);CreateTaskBody 需暴露给前端(之前漏了)
```

> `full_inject` 后端已实现([article_task.py:106](../apps/api/app/domain/task/article_task.py#L106) + [state_graph.py:307-338](../apps/api/app/infrastructure/langgraph/state_graph.py#L307-L338)),仅前端 `CreateTaskBody` 未暴露([tasks.py:100-112](../apps/api/app/adapters/http/routes/tasks.py#L100-L112))。
>
> **⚠️ `full_inject` / `plan_recall_mode` / 写作阶段召回 三者关系(审查新增——厘清 §4.6「写作阶段默认向量召回」与本节的不一致)**:
> - 两个字段**独立**,分管两阶段:`plan_recall_mode` → **plan 阶段**召回;`full_inject` → **写作阶段**召回。
> - **非 plan_mode 任务**:`plan_recall_mode` 忽略,仅 `full_inject` 生效(现有行为完全不变)。
> - **plan_mode 任务**:plan 阶段走 `plan_recall_mode`(FULL/VECTOR);写作阶段走 `full_inject`。因 plan 已提炼章节级 `retrieval_queries`,写作阶段**产品默认建议 `full_inject=False`**(按章节精确检索),前端在 plan_mode 任务创建时把 `full_inject` 默认置 False——但这是**前端默认值,非字段强制覆盖**,用户仍可改 `full_inject=True` 让写作阶段全量精读。
> - 即 §4.6 的「默认向量召回」= 产品默认建议(前端置 False),与字段语义独立不矛盾。

### 5.2 plan_outlines 表(plan 版本化)

```sql
CREATE TABLE plan_outlines (
    outline_id   UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    task_id      UUID NOT NULL REFERENCES article_tasks(task_id) ON DELETE CASCADE,
    run_id       UUID NOT NULL REFERENCES task_runs(run_id) ON DELETE CASCADE,
    version      INTEGER NOT NULL,           -- 同一 run 内返工递增(v1, v2, ...)
    outline_json JSONB NOT NULL,             -- 结构化大纲(见 5.3)
    status       TEXT NOT NULL,              -- DRAFTING / WAITING_REVIEW / APPROVED / REJECTED
    rework_feedback TEXT,                    -- 人工返工建议(返工时填)
    created_at   TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (run_id, version)
);
```

### 5.3 outline_json 结构

```jsonc
{
  "main_title": "...",
  "sections": [
    {
      "id": "s1",
      "level": 2,                         // 2 = 二级标题, 3 = 三级标题
      "heading": "...",
      "design_note": "这章讲什么 / 用哪些素材 / 怎么论证 + style 内化标签(如 #style: 节奏紧凑,D-P12)",
      "retrieval_queries": [           // 该章节写作时的检索种子(补检索用);§4.11 统一升级为带 source 的对象数组(非 list[str])
        {"query": "...", "source": "kb"},
        {"query": "...", "source": "web"}
      ],
      "used_chunk_ids": ["<uuid>"],   // plan 为该章选定的证据 chunk(写作复用,§4.10)
      "children": [ /* level 3 嵌套 */ ]
    }
  ],
  "design_rationale": "整体排版与设计思考"
}
```

### 5.4 状态机扩展

[article_task.py ALLOWED_TRANSITIONS](../apps/api/app/domain/task/article_task.py#L39-L52) 在 `QUEUED` 之后插入 plan 分支(plan_mode 任务):

```
DRAFT → QUEUED → [plan_mode?]
                  ├─ 是: PLAN_GENERATING → WAITING_PLAN_REVIEW ⇄ PLAN_GENERATING(rework) → RUNNING(写作)
                  └─ 否: RUNNING(现有流程)
              ⇄ REFLECTING → WAITING_REVIEW ⇄ REWORKING → COMPLETED
```

新增状态:`PLAN_GENERATING`、`WAITING_PLAN_REVIEW`、`PLAN_REWORKING`(可选;与 `PLAN_GENERATING` 区分用于前端颜色 / 文案)。新增迁移 API:`start_plan_generating` / `request_plan_review` / `approve_plan`(→ RUNNING)/ `rework_plan`(→ PLAN_GENERATING)。`ALLOWED_TRANSITIONS` + `assert_can_transition` 同步扩展。

### 5.5 migration

`alembic/versions/0030_plan_mode.py`:ArticleTask 加 `plan_mode` / `plan_recall_mode` 列 + 建 `plan_outlines` 表。参考 `0029_*`(full_inject 加列)模式。**加 migration 后必须真实 DB 跑 `alembic upgrade head`**(memory `craftink-migration-upgrade-head`)。

---

## 6. 实施路线(Step 0–9)

> 每个 Step 标 **estimated effort**(相对量级 + 大致行数)+ **完成定义** + **文档对照**。对照 [knowledge-base-rag-tech-selection.md §8.1](knowledge-base-rag-tech-selection.md) Phase E 验收。

### Step 0 — 可行性验证:interrupt/resume + subgraph-as-node 在 craftInk 落地
**effort:中(~200 行测试)**
- 写最小验证 graph:`ParentStateGraph(plan_subgraph-as-node → review_gate[interrupt] → write_subgraph-as-node)`。
- 用 craftInk 的 `checkpoint_context`(AsyncPostgresSaver)+ 自定义 TypedDict state + `add_messages` reducer + 真实 `BaseMessage`(含 tool_calls / ToolMessage)。
- 断言(审查强化——必须覆盖真实运行模式,不能只用同步 invoke demo):
  (a) **异步 `astream`** 模式下 interrupt 暂停(demo 是同步 invoke,异步 astream 是未验证推广);
  (b) **跨两次独立 invoke 模拟 celery**:第一次 invoke 到 interrupt 返回(task 结束)→ 第二次 `invoke(Command(resume=...), config=同 thread_id)` 续跑成功(这是 celery resume 的真实形态);
  (c) **真实 PostgresSaver**(`checkpoint_context`,非 MemorySaver)checkpoint 跨 invoke 恢复;
  (d) subgraph-private messages 不 double-apply;`plan_outline` shared 通道正确流动;
  (e) BaseMessage 含 `tool_calls` + ToolMessage 序列化/反序列化**逐字段无损**(content / tool_calls / id / name);
  (f) wrapper 用 `aget_state(cfg).next` 非空正确识别 interrupt 暂停(§4.4 检测依据);
  (g) 返工 resume 后 `plan_subgraph` **整体重跑**(从其 START),条件路由据 `plan_feedback` 跳过 skeleton(§4.3)。
- **完成定义**:(a)–(g) 全过 → 架构 ① 成立;任一不过 → 触发 §7 降级架构 ③。
- **文档对照**:Phase E 技术地基(§4.2 / §4.3)。

### Step 1 — 数据模型 + migration
**effort:中**
- ArticleTask domain + ORM + 映射加 `plan_mode` / `plan_recall_mode`。
- 建 `plan_outlines` 表 + ORM。
- `CreateTaskBody` 暴露 `full_inject`(补漏)+ `plan_mode` / `plan_recall_mode`;`CreateTaskCommand` 传递。
- migration 0030。
- **完成定义**:真实 DB `alembic upgrade head` 通过;ORM↔domain 映射单测;`CreateTaskBody` 字段单测。
- **文档对照**:§5 + §6.10 full_inject 前端暴露。

### Step 2 — 状态机扩展
**effort:小**
- `ALLOWED_TRANSITIONS` 加 `PLAN_GENERATING` / `WAITING_PLAN_REVIEW` / `PLAN_REWORKING` + 迁移。
- ArticleTask 迁移 API:`start_plan_generating` / `request_plan_review` / `approve_plan` / `rework_plan`。
- **完成定义**:状态机单测(合法/非法迁移全覆盖)。
- **文档对照**:§5.4 + Phase E「主题→大纲→用户审核→approve→写作」。

### Step 3 — plan_subgraph 实现(核心)
**effort:中–大(~400–600 行)**(R11 改 ReAct 后较原 reflect 5 节点下调)
- 新 `app/infrastructure/langgraph/plan_graph.py`(`build_plan_subgraph`)+ `plan_agent` 节点 + `retrieve_kb` tool。
- schema(`schemas.py` 加):`GenerateOutline`(主标题 + sections[] + design_rationale;每章含 **id**(D-P11 稳定 slug,schema 断言非空)/level/heading/design_note/retrieval_queries(`list[RetrievalQuery]`,§4.11)/**used_chunk_ids**(§4.10)/children(L3 嵌套,§5.3))+ 统一 `RetrievalQuery{query, source: kb|web}`(§4.11,plan + 写作共用)。**不需要** CritiqueOutline/ReviseOutline——ReAct 无 critique/revise 角色,质量门靠人工审核。
- 提示词(R13):新增 `prompt.actor.role_line.planner` + `prompt.plan.format.guidance` 两个 PromptSpec(§4.9),`build_plan_system_message` 用 `cache.get` 读取;同步 `test_prompt_registry.py` sha256。系统提示强制 plan_agent 每章选定证据 chunk 并记 `used_chunk_ids`(防偷懒 + 支撑 §4.10 复用)。
- 节点:`plan_agent`(ReAct,bind `retrieve_kb`)+ `tools`(ToolNode,复用 `_make_retrieval_runner`)(§3.1)。
- 召回:`plan_recall_mode=FULL` 复用 `seed_retrieve` 分页注入;`=VECTOR` 由 plan_agent 发 retrieval_queries(source=kb)按需召回,需联网验证/补充时 source=web(§4.11)。
- 停止:LLM 输出 structured `GenerateOutline` → END;`plan_agent` 调用次数上限(≤15)兜底强制输出。
- 系统提示强制每章 design_note 引用检索素材(防偷懒);返工重入拼 feedback + 保留 messages。
- **完成定义**:plan_subgraph 单测(fake LLM + fake retriever)能产出结构化 outline;retrieve_kb 被多次调用(逐章检索验证);轮次上限生效。
- **文档对照**:模糊点 ②③ + §4.5。

### Step 4 — write_subgraph 改造
**effort:中–大**(R14 检索 schema 升级上调)
- 重构 [`_build_inner_graph`](../apps/api/app/infrastructure/langgraph/state_graph.py#L141) 为 `build_write_subgraph(ctx, tool_node)` 返回 `CompiledStateGraph`(节点拓扑复用,非零重写——wrapper 见 §4.8)。
- **检索 schema 升级(R14,§4.11)**:`DraftArticle`/`CritiqueDraft`/`RewriteArticle` 的 `retrieval_queries` 从 `list[str]` → `list[RetrievalQuery{query, source}]`;`_run`(tools.py)按 source 分发 KB/web;`build_tool_node` 的 `_RetrievalArgs` 同步。**这是对现有写作循环的实质改动,必须回归测试现有非 plan_mode 任务的检索行为**。
- `draft` 节点读 `plan_outline` 注入 system prompt(硬约束章节结构);`reflect`/`rewrite` 允许微调(§4.6);**reflect 可发 source=kb/web 的 query 补检索**(素材不全时自主补,§4.11)。
- `paragraph_mode` 对齐 plan 章节。
- **完成定义**:write_subgraph 按 plan 写作单测通过;**非 plan_mode 任务行为完全不变(回归)**。
- **文档对照**:模糊点 ⑤ + §4.6。

### Step 5 — 父 graph 组装 + interrupt 审核门 + wrapper 分支逻辑
**effort:大(~500–700 行)**(§4.8 上调:wrapper 的 interrupt/resume 分支逻辑——`aget_state(cfg).next` 检测、usage flush、`PLAN_REVIEW_REQUESTED` 推送、task→`WAITING_PLAN_REVIEW`——随父 graph 在此实现)
- 新 `app/infrastructure/langgraph/plan_write_graph.py`(`build_plan_write_app`)。
- 父 graph:`seed_prepare → plan_subgraph → plan_review_gate[interrupt] → write_subgraph`。
- 条件边:approve → write_subgraph;rework → plan_subgraph(plan_agent 带 feedback 重入)。
- checkpointer:`checkpoint_context` 传父 graph,传播给 subgraph。`recursion_limit` 调高 + 可配。
- messages subgraph-private;`plan_outline` shared。
- **完成定义**:父 graph 端到端测试(fake LLM):plan → interrupt → resume(approve) → write;plan → interrupt → resume(feedback) → re-plan → interrupt。
- **文档对照**:§3 + §4.1/§4.2/§4.3。

### Step 6 — API + 命令层 + celery 生命周期
**effort:中**（wrapper 的 interrupt/resume 分支逻辑已在 Step 5 随父 graph 实现；本 Step 负责 celery entry 注册 + API/命令层接线 + 真实 checkpoint 续跑集成测试，不重复实现 wrapper 逻辑）
- `POST /v1/tasks/{id}/runs/{run_id}/plan-review`(body: `{decision: "APPROVE" | "REQUEST_REWORK", feedback?: string}`)。
- `PlanReviewHandler` → celery `send_task`。
- celery:`run_plan_write_task`(plan_mode 任务跑父 graph 到 interrupt)+ `resume_plan_write_task(run_id, decision)`(加载 checkpoint 续跑)。`celery_app.py` include 列表加新 task(memory `craftink-celery-task-include`)。
- **完成定义**:API 单测;celery interrupt/resume 集成测试(真实 checkpoint 续跑)。
- **文档对照**:§4.4 + 模糊点 ①。

### Step 7 — 事件 + WS
**effort:小–中**
- 新事件:`PLAN_OUTLINE_READY` / `PLAN_REVIEW_REQUESTED`(仅推 `outline_id`,大对象前端 REST 查)/ `PLAN_AGENT_TOOL_CALL`(轮次级进度主信号,payload 含 `round` + `usage`;~~`PLAN_SECTION_PROGRESS`~~ 已废弃,见 §4.12.1)。
- `plan_review_gate` interrupt 时发 `PLAN_REVIEW_REQUESTED` + outline_id(配套 detail REST:`GET /v1/tasks/{id}/runs/{run_id}/plan-outline/{outline_id}`)。
- 复用 `publish_task_event` + `RedisEventBridge` + `WSHub`(**WS 路由不用改**)。
- `packages/contracts/` 加事件类型。
- **完成定义**:事件单测;WS 推送验证(interrupt 时前端收到 outline_id + REST 拉到 outline 详情)。
- **文档对照**:[architecture.md §3.2](architecture.md) 实时事件通道复用。

### Step 8 — 前端
**effort:中**
- `CreateTaskForm.tsx`:`plan_mode` 开关;plan_mode 时显示 `plan_recall_mode`(全量/向量)选择;暴露 `full_inject`。
- `packages/contracts/` 加 plan 类型。
- `TaskDetailView.tsx`:plan 审核面板(展示 outline 树 + approve / rework feedback textarea)。
- WS 接收 `PLAN_*` 事件(`PLAN_OUTLINE_READY` / `PLAN_REVIEW_REQUESTED` / `PLAN_AGENT_TOOL_CALL`)刷新。
- **完成定义**:`tsc --noEmit` 通过(memory `frontend-tsc-not-lint`);UI 可创建 plan 任务 + 审核 plan。
- **文档对照**:§1.1 需求 ①②。

### Step 9 — usage + e2e + 文档
**effort:小–中**
- plan 阶段 usage 复用 `_usage_accum`(Step 3 已写);验证累加正确。
- **真实入口 e2e**(memory `real-entry-e2e-testing`):plan_mode 任务从创建 → plan 生成 → 审核 approve → 写作完成 → 每段有引用;返工场景(plan → rework → re-plan → approve → write)。
- 更新 [knowledge-base-rag-tech-selection.md §8.1](knowledge-base-rag-tech-selection.md) Phase E 标记 done。
- **完成定义**:e2e 通过;文档更新。
- **文档对照**:Phase E 验收(主题→大纲→审核→approve→写作完成→每段落引用 chunk)。

---

## 7. 风险与回退

| 风险 | 触发 | 缓解 / 回退 |
|---|---|---|
| **interrupt/resume 的 BaseMessage 序列化在本仓库失败** | Step 0 验证不过 | 降级到**架构 ③ 两段式**:plan_subgraph 独立 graph 跑完落库 artifact,审核后 write_subgraph 读 artifact 写作。绕开 messages 跨 checkpoint 恢复。 |
| **messages double-apply** | subgraph 写共享 add_messages 字段 | §4.2 messages 设 subgraph-private;父不持有 messages。 |
| **celery resume 找不到 checkpoint** | thread_id 不一致 / checkpoint 被清 | resume task 强制用 `thread_id = str(run_id)`;集成测试覆盖。 |
| **recursion_limit 不足** | 父+两 subgraph 嵌套深 | 调高到 **150**(可配,估算见 §4.4);plan 内循环/写作循环各设独立语义轮次上限,靠 router 停止条件终止而非硬截。 |
| **plan 返工死循环** | 人工反复 rework | 不限次(语义如此),但每次 rework 是独立 plan version,可追溯;UI 显示 version + 累计 token。 |
| **大素材 plan 生成慢/超时** | VECTOR 模式逐章节检索多 | 复用 HybridRetriever 现有检索能力(两阶段召回 + rerank + 熔断,§4.5);per-section 并发检索。 |
| **非 plan_mode 任务回归** | write_subgraph 改造影响现有流程 | Step 4 回归测试;`build_write_subgraph` 与现有 `_build_inner_graph` 拓扑等价。 |

---

## 8. 验证方案

### 8.1 单元测试
- Step 0 interrupt/resume + subgraph 机制验证(地基)。
- 状态机迁移(Step 2)、plan_subgraph 内循环(Step 3)、write_subgraph 回归(Step 4)、父 graph 条件边(Step 5)、API(Step 6)、事件(Step 7)。

### 8.2 真实入口 e2e(Step 9,memory `real-entry-e2e-testing`)
- **必须用真实对外 HTTP 入口 + 真 LangGraph + 真 PostgresSaver checkpoint + 真 HybridRetriever**(fake/mock 会掩盖 interrupt/resume + 序列化问题,见 memory `craftink-rerank-silent-degrade` 教训)。
- 场景:A) plan → approve → write → 每段引用;B) plan → rework → re-plan → approve → write;C) 非 plan_mode 任务回归。

### 8.3 silent-degrade 契约(借鉴 Phase C)
- `plan_recall_mode=VECTOR` 时若 HybridRetriever 降级,`plan_outline` 元数据须诚实上报 `used_rerank` / 召回来源(不静默吞,见 memory `craftink-rerank-silent-degrade`)。

---

## 9. 交付节奏建议

整体 ~2500–3500 行,建议**分两阶段交付**,每阶段可独立验证:

- **Phase E-1(plan 生成验证)**:Step 0 → 1 → 2 → 3。产出:能生成结构化大纲(暂不接审核/写作)。验证 plan 质量 + 循序渐进召回。
- **Phase E-2(审核门 + 写作 + 全链路)**:Step 4 → 5 → 6 → 7 → 8 → 9。产出:完整 plan 模式端到端。

---

## 10. 参考资源

- LangGraph subgraph-as-node / interrupt / Command(resume)实测 demo:`/Users/fanyunxu/Desktop/myproject/ailearning/langgraph/examples/codes/`
  - `subgraph-demo/`(Demo 5:interrupt + `get_state(subgraphs=True)` + `Command(resume)` 闭环)
  - `react-agent-plan-execute-subgraph/`(subgraph-as-node + state 共享矩阵 + double-apply 坑记录)
  - `react-agent-human-in-the-loop/`(HITL interrupt 模式)
- [knowledge-base-rag-tech-selection.md](knowledge-base-rag-tech-selection.md) §6.9–§6.10(检索接入 + full_inject)、§8.1 Phase E
- [architecture.md](architecture.md) §3.2(LangGraph 状态机 + 事件总线)

---

## 11. v1.0 自审修订记录(2026-08-05)

> 本节记录 v1.0 定稿后的批判性自审(对照 [state_graph.py:229-561](../apps/api/app/infrastructure/langgraph/state_graph.py#L229-L561) 真实代码 + LangGraph demo 验证)。10 处模糊/疏漏/不一致,已就地修订或记入待办。

| # | 问题 | 类型 | 修订位置 |
|---|---|---|---|
| **R1** | wrapper 层改造完全未提——现有 `run_reflection_graph` 的 astream 事件发布/terminalize/usage/stage 四类节点外逻辑在 plan 模式须全新编写,原文「零重写」严重失实 | 疏漏(最大) | §4.8 新增;Step 5 工作量上调 |
| **R2** | interrupt 时刻的状态/usage/事件未定义——现有 wrapper 会误把 plan interrupt 当「文章写完」(task→WAITING_REVIEW、run terminalize、发 ARTICLE_WAITING_REVIEW) | 疏漏 | §4.4 新增 interrupt 时刻处理表 + 检测法(`snapshot.next`) |
| **R3** | `full_inject` / `plan_recall_mode` / 写作阶段召回 三者关系混乱——§4.6「写作默认向量」与 `full_inject=True` 默认冲突 | 前后不一致 | §5.1 新增三者关系厘清(两字段独立,分管两阶段) |
| **R4** | plan 返工重入 subgraph 机制不准确——subgraph-as-node 条件边回子图是**整体重跑(从 START)**,非「回 plan_revise 内部节点」 | 技术不准确 | §4.3 修订;R11 改 ReAct 后简化为「重入即重跑 plan_agent + feedback」,无需条件路由 |
| **R5** | Step 0 验证范围偏弱——demo 是同步 invoke,未覆盖异步 astream + 跨两次 invoke(celery)+ 真实 PostgresSaver | 疏漏 | Step 0 断言强化为 (a)–(g) |
| **R6** | 事件发布与 subgraph astream 输出耦合——subgraph-as-node 的 partial 须 `subgraphs=True` 才可见子图内部节点,父 wrapper 事件检测要适配 | 疏漏 | §4.8 表 + Step 7 注明 |
| **R7** | plan 生成的 WS 进度事件未定义——前端看不到 plan 生成到哪步 | 疏漏 | **已定(v1.11,用户拍板)**:ReAct 单 agent 无可靠章节边界信号,D-P8 章节级实时勾选降级为**轮次级粗进度**——`PLAN_AGENT_TOOL_CALL`(每次 tool_call,payload `{round, tool, usage}`)驱动 StageTimeline 轮次 + token 累加;`PLAN_OUTLINE_READY` 落库时一次性渲染章节列表;~~`PLAN_SECTION_PROGRESS`~~ 废弃。详见 §4.12.1(*v1.6 统一命名:`OUTLINE_*` → `PLAN_*`*) |
| **R8** | `recursion_limit` 缺估算——父+两子图嵌套,现有 50 易超 | 模糊 | §4.4 补 150 估算 + 各循环独立语义轮次上限 |
| **R9** | interrupt/事件推 `plan_outline` 大对象过 Redis Pub/Sub + WS 有尺寸风险 | 疏漏 | §4.4 表 + Step 7:事件仅推 `outline_id`,前端 `GET /v1/tasks/{id}/plan` 查详情 |
| **R10** | `paragraph_mode` 与 plan 章节映射机制未说——如何强制 LLM 按 plan 章节逐段生成 | 疏漏 | **待办**:Step 4 实施时,plan_mode + paragraph_mode 任务把 `plan_outline.sections` 注入 `WriteNextParagraph` 的系统提示,指示 LLM 按章节顺序逐段生成(每段对应一个 section),`is_finished` 在末章节后置 True |
| **R11** | plan_subgraph 原用 reflect 模式(5 节点 skeleton/retrieve/design/critique/revise)是「复用现有写作循环」的惯性,非 plan 最优——plan 是工具驱动(检索→设计交织)任务,reflect 固定流程僵化、critique 与人工审核职责重叠 | 设计不当(用户指出) | §2.1②/§3.1/§4.5/Step 3 改为 ReAct agent(`plan_agent` ⇄ `retrieve_kb`);返工重入简化(系统提示拼 feedback,无需条件路由);Step 3 工作量下调 |
| **R12** | plan 检索素材与写作复用未设计——全传写作 context 有压力,不传则重复检索/可能不一致 | 设计缺失(用户指出) | §4.10 新增 `used_chunk_ids` artifact(只传 L2 证据层,走 artifact 不走 messages 避 double-apply);§5.3/§4.6/Step 3 同步加 used_chunk_ids |
| **R13** | plan_agent 角色提示词未纳入「设置-提示词设置」admin 可编辑体系 | 设计缺失(用户指出) | §4.9 新增 2 个 PromptSpec(`role_line.planner` + `plan.format.guidance`)接入 prompt registry;Step 3 注册 |
| **R14** | 检索源不可区分——retrieval_queries 是 list[str],KB/web 同 queries 跑,LLM 无法自主决策 KB vs web | 设计缺失(用户指出) | §4.11:retrieval_queries 升级 `list[RetrievalQuery{query,source}]`,runner 按 source 分发;web_search_enabled 总闸;plan+写作统一。Step 3/4 schema + runner 改 |
| **R15** | grounding 防编造未强化——需保证素材全/真/有依据,LLM 不编造 | 设计缺失(用户指出) | §4.11:提示词强约束 + 段落引用 used_chunk_ids/web_url + reflect factual 审查强化(逐段查依据);Step 3/4 提示词 |

**仍需实施时验证的开放点**(非阻塞,但 Step 0/5 要盯):
- `Command(resume)` 在异步 `astream` + 跨 celery task(不同进程、不同事件循环)下加载 PostgresSaver checkpoint 的实际行为(R1/R5 的核心,Step 0 验证)。
- `subgraphs=True` 流式输出在父 wrapper 事件检测里的 partial 结构(Step 5 实测)。

---

**文档版本**:v1.11(2026-08-06)。演进:v1.4 统一检索策略 R14/R15 → 事件命名 `OUTLINE_*` 统一为 `PLAN_*` → D-P9 一段多章 / D-P10 章节删除双位置 / D-P11 previous_outline 通道(均 2026-08-05 拍板)→ R11 plan_subgraph 由 reflect 5 节点改 ReAct 单 agent → v1.10 D-P12 风格传导简化(不引入 style_interpretation 字段)→ **v1.11 D-P8 进度降级为 ReAct 轮次级(PLAN_SECTION_PROGRESS 废弃,改 PLAN_AGENT_TOOL_CALL 驱动)**。详见 §2.2 决策表 + §11 自审记录。
**下次评审触发**:Step 0 验证结果(决定是否降级架构 ③)/ Phase E-1 完成 / plan 返工语义边界实测后
