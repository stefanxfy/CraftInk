# LLM Token 消耗诊断与优化建议

- **诊断日期**：2026-07-31
- **数据来源**：`apps/api/var/log/llm-http-6441efdb-2c8a-441b-a9a3-a5f3f1d9462f.log`
- **Run**：`6441efdb-2c8a-441b-a9a3-a5f3f1d9462f`
- **Provider / 模型**：智谱 GLM（`open.bigmodel.cn` / `chat/completions`）
- **样本**：一次完整 run 的 6 次调用（draft → reflect → rewrite → reflect → rewrite → reflect）
- **任务主题**：LangGraph subgraph 教程解读文章

## 一、Token 占比总览

| Call | 角色 | 输入 prompt | 输出 completion | 含 reasoning | 可见输出 | 缓存命中 | 耗时 |
|------|------|------------:|----------------:|-------------:|--------:|---------:|-----:|
| 1 | draft 撰稿   | 11,168 | 15,466 | 6,190 | 9,276 | **0**     | 162s |
| 2 | reflect 评审 | 20,461 |  2,904 | 2,060 |   844 | **0**     |  48s |
| 3 | rewrite 改写 | 21,254 |  4,824 |   171 | 4,653 | **0**     |  39s |
| 4 | reflect 评审 | 25,964 |  1,633 | 1,293 |   340 | 20,416    |  32s |
| 5 | rewrite 改写 | 26,254 |  4,675 |    56 | 4,619 | 21,248    |  64s |
| 6 | reflect 评审 | 30,930 |    354 |    20 |   334 | 25,920    |  18s |

**总计（6 次调用）：**

| 指标 | 值 | 占比 |
|------|---:|-----:|
| 输入 prompt | 136,031 | 82.0% |
| 输出 completion | 29,856 | 18.0% |
| └ 其中 reasoning | 9,790 | 占输出 32.8% |
| 缓存命中 cached | 67,584 | 命中率 49.7% |

> `usage` 字段口径：`prompt_tokens`（输入）/ `completion_tokens`（输出，含 `reasoning_tokens`）/ `prompt_tokens_details.cached_tokens`（缓存命中）。

## 二、哪些内容在吃 Token

### 输入侧（占 82%，优化主战场）
- **`<kb>` 素材块 ≈ 29,630 字符，每次调用原样重发** —— 单条最大的 message，占每次输入字符约 80%。因含代码/英文（LangGraph 教程），token 密度低于纯中文。
- **system message ≈ 4,600–4,960 字符** —— reflector 因多了自评 rubric 比 drafter/rewriter 长约 340 字符。
- **历史累积** —— reflect/rewrite 把前一阶段 assistant 的 tool_call（含完整文章正文）也带入 messages，故 Call 2 > 1、Call 6 最大（30,930）。

### 输出侧
- **Call 1 draft reasoning 6,190**（占该次输出 40%）—— 首版草稿 thinking 最重，单点最大消耗。
- **Call 2 reflect reasoning 2,060，占该次输出 71%** —— 首轮评审"想得多"，可见输出仅 844。

## 三、缓存命中：前 3 次全 miss 是最大问题

`cached_tokens` 模式很说明问题：**Call 1 / 2 / 3 全部 cached = 0，从 Call 4 才开始命中，且越往后命中率越高。**

**根因**：[`build_system_message`](../apps/api/app/infrastructure/langgraph/nodes/_state.py#L327) 里 `parts` 的**第一段就是角色行**（"当前角色：撰稿人／评审人／改写人"）。GLM 的 prompt cache 是**前缀匹配**，而 system message 恰在 `messages[0]` —— 角色一换，整个前缀（system + kb）都变，缓存立即失效：

- Call 1 draft 建 cache(A)
- Call 2 reflect 换 system → **miss**，重建 cache(B)
- Call 3 rewrite 换 system → **miss**，重建 cache(C)
- Call 4 reflect 回到 system(B) → 命中 cache(B)；此后历史累积，命中越来越高

**Call 2 + Call 3 的输入合计 41,715 token 全是全价**（未命中），这部分本可避免。

## 四、优化建议（按收益排序）

### 🔴 优化点 1：统一 system 前缀（收益最大） · ⚠️ 实测：GLM 跨角色不缓存（见七）
把 [`build_system_message`](../apps/api/app/infrastructure/langgraph/nodes/_state.py#L353-L395) 里**角色差异部分**（`role_line`、reflector 的 `rubric`、`输出方式`、`paragraph_mode`）移到 system **末尾**，把**所有角色共享的稳定内容**（写作风格、创作指引、任务记忆、系统级原则）前置。

- **效果**：不同角色的 system 共享一个长稳定前缀 → Call 2 / 3 也能命中 Call 1 建立的缓存。
- **预估收益**：把约 **41,715 token 从全价转为缓存价**（智谱 GLM 缓存命中单价约为全价的 1/3 ~ 1/2），是本次最高性价比改动。
- **权衡**：把角色行放到 system 末尾（紧邻 user message），对"当前要做什么"的提示反而更近，语义可接受。

#### 优化点 1 详解：`build_system_message` 推荐排版与原因

**当前 `parts` 顺序**（[`_state.py` L353–395](../apps/api/app/infrastructure/langgraph/nodes/_state.py#L353-L395)，按 `parts.append` 出现顺序）：

| # | 段 | 内容 | 跨角色稳定性 |
|---|---|---|---|
| 1 | `role_line` | 当前角色：撰稿人／评审人／改写人 | ❌ 每角色不同 |
| 2 | `rubric` | 自评维度（事实性/风格/可读性 + ai_score） | ❌ 只 reflector |
| 3 | `style` | 写作风格要求 | ✅ 所有角色、run 内不变 |
| 4 | `writing_guidance` | 创作指引 | ✅ 所有角色、run 内不变 |
| 5 | `task_memory` | 任务历史注意事项 | △ 只 drafter/rewriter |
| 6 | `rework_suggestion` | 返工建议 + 返工基础提示 | △ 返工时的 drafter/rewriter |
| 7 | 输出方式（`tool_name`）| 调用 X 结构化工具 | ❌ 每角色不同（DraftArticle/CritiqueDraft/RewriteArticle）|
| 8 | `paragraph_mode` | 分段生成提示 | △ drafter/rewriter |
| 9 | KB 边界原则 | 引用材料约定（安全） | ✅ 常量，所有角色 |
| 10 | WEB 原则 | 联网搜索约定 | ✅ 常量（web 开启时）|

**问题**：`role_line` 在第 1 位 → system 从第 1 个 token 起就因角色而异 → **缓存前缀长度 ≈ 0**，稳定段（3/4/9/10）全被挡在差异点之后，无法进缓存前缀。

**推荐顺序**：稳定层全部前置，差异层全部后置。

| 层 | # | 段 | 为什么放这里 |
|---|---|---|---|
| **稳定前缀层** | 1 | 写作风格 `style` | 所有角色共享、run 内不变 → 进入缓存前缀 |
| | 2 | 创作指引 `writing_guidance` | 同上 |
| | 3 | KB 边界原则 | 常量，所有角色一致 |
| | 4 | WEB 原则（可选） | 常量，run 内开关一致 |
| **差异层** | 5 | `task_memory` | drafter/rewriter 共有 → 进 drafter↔rewriter 二次前缀 |
| | 6 | `rework_suggestion` + base | drafter/rewriter 共有（返工时） |
| | 7 | `paragraph_mode` | drafter/rewriter 共有；与 5/6 同组前置，延长二次前缀 |
| | 8 | `role_line` | 角色专属 — drafter/rewriter 的硬分歧点（撰稿 vs 改写） |
| | 9 | `rubric` | reflector 专属 |
| | 10 | 输出方式（`tool_name`） | 角色专属；放最后紧邻 user，强化结构化输出（recency） |

**缓存命中示意**（GLM 按前缀逐 token 匹配）：

```
Call1 draft   : [style][guidance][KB][WEB][task_mem][rework][para][role=撰稿][输出=DraftArticle]
Call2 reflect : [style][guidance][KB][WEB]·················[role=评审][rubric][输出=CritiqueDraft]
Call3 rewrite : [style][guidance][KB][WEB][task_mem][rework][para][role=改写][输出=RewriteArticle]
                ╰── 稳定前缀：所有角色命中（救回 Call 2/3）──╯
                                      ╰── 二次前缀：drafter↔rewriter 同族命中 ──╯
```

稳定层 `[style + guidance + KB(+WEB)]` 约 5000+ 字符的 token 序列在 6 次调用间完全一致，Call 1 首次写入缓存后，Call 2/3/4/5/6 全部命中（Call 2/3 当前是 0，调整后转为高命中）。

**差异层内部为何也要排序——同族"二次前缀"**：差异层整体虽不进全局稳定前缀，但 drafter 与 rewriter 是**同族**（都非 reflector，都拥有 `task_memory`/`rework`/`paragraph_mode`），它们之间真正的分歧点只有 `role_line`（撰稿 vs 改写）和输出方式（DraftArticle vs RewriteArticle）。因此把这三段共有内容集中前移到 `role_line` 之前，drafter↔rewriter 能再多命中一段二次前缀 `[task_mem][rework][para]`，`role_line` 才是它们的硬分歧点。**`paragraph_mode` 因此从"最后"提到 `role_line` 之前——这是相对原顺序的关键改进。** reflector 因没有这三段，差异层从 `role_line` 起即与他人分歧（稳定层已覆盖，无需二次前缀）。注：此为锦上添花（`paragraph_mode` 仅数百字符），大头仍是稳定层。

**这样排版的三层原因：**

1. **缓存命中（经济层）**：GLM prompt cache 按 messages 序列的前缀逐 token 匹配，system 在 `messages[0]` 是前缀起点。把"跨角色 + 跨调用不变"的内容压到最前，稳定前缀越长，命中越多、省越多。当前 `role_line` 在第 1 位使前缀长度归零；调整后稳定前缀可达数千 token，直接救回 Call 2/3 的 ~41,715 全价输入。

2. **指令分块语义（工程层）**：客观约束（风格/原则）对所有角色一视同仁，放前面建立全局上下文；具体任务指令（角色/工具/返工）放后面。符合"先全局约束、后具体任务"的 prompt 结构，可读性也更好。

3. **recency 强化结构化输出（LLM 行为层）**：输出方式（"调用 X 工具"）仍放最后、紧邻 user message。LLM 对最近指令更敏感，"用什么格式输出"放最后能强化 `tool_call` 稳定性——这条**沿用当前设计意图**，不动。

**两个需要知道的权衡：**

- **KB 边界从"最后"挪到稳定层**：当前代码注释刻意把 KB 边界放最后（recency，紧贴输出方式）。前置后会牺牲一点 recency 强化。但 KB 边界是明确的硬安全规则，LLM 通常能遵守；而换来的缓存命中（数千 token 转缓存价）收益更大。若仍担心，可在稳定层保留完整规则（位置变，内容不变）。
- **`task_memory` 不能进稳定层**：它只 drafter/rewriter 有（reflector 无），若放稳定层会让 reflector 的前缀在此处断裂，反而缩小命中前缀。故归入差异层。同理 `rework_suggestion`（返工时才有）也归差异层。

### 🟠 优化点 2：thinking 预算——按角色/阶段差异化（非一刀切）

总 reasoning 9,790 tok。逐条拆解 reasoning 内容后（见下方依据），结论是**按角色差异化开关**，而非笼统调低：

- **draft**：保留 thinking（素材拆解 + 结构规划必要）；用 prompt 引导「规划完直接产出、勿预写后再推演」压缩收尾反复。
- **reflect 首轮**：保留（逐条事实核对能发现真问题）。
- **rewrite**：**关 thinking** —— reasoning 全是复述 critique（Call 3/5 仅 171/56 tok），近乎冗余。
- **reflect 后续轮**：**关 thinking** —— reasoning 已自然降到 ~0（Call 6 仅 20 tok）。

落地：项目已有 [per-call thinking override](../apps/api/app/infrastructure/langgraph/draft_only.py#L98-L110)，当前是 **run 级单 bind**，需扩展为 **per-actor**（drafter / reflector / rewriter 各自的 thinking 配置，在 [`invoke_structured`](../apps/api/app/infrastructure/langgraph/nodes/_actor.py#L162) 按 role 重绑 `extra_body`）。另：智谱 GLM 官方端点的 thinking 只有 `enabled`/`disabled` 开关，无稳定 budget/effort 参数，故「调低」靠 prompt 引导 + 差异化开关实现，而非连续预算。

**预估收益**：关掉 rewrite（2 次）+ 后续轮 reflect（Call 4/6）的 thinking，省约 1,500+ tok 思考 + 响应更快，几乎不损失有效思考。

#### 优化点 2 依据：reasoning 内容结构剖析

对 6 次调用的 `reasoning_content`（在 response `choices[0].message.reasoning_content`）逐条拆解，看清"思考到底花在哪、哪些可砍"。

**总览**：

| Call | 角色 | reasoning(tok) | 字符/行 | 内容性质 |
|------|------|---------------:|---------|----------|
| 1 | draft | 6,190 | 18,499 / 424 | 素材拆解 + 全文结构规划 + 逐段设计 + 收尾二次推演 |
| 2 | reflect | 2,060 | 8,214 / 80 | 逐维评分 + 逐条事实核对 + 问题清单 |
| 3 | rewrite | 171 | 681 / 8 | **复述** critique 的 6 个问题 + 执行计划 |
| 4 | reflect | 1,293 | 5,373 / 55 | 逐段复核 p1–p8 + 自评 + 收尾判断 |
| 5 | rewrite | 56 | 246 / 4 | **复述** 2 个小问题 + 执行 |
| 6 | reflect | 20 | 93 / 1 | 一句话开场（几乎没思考） |

> 现象：reasoning 全是英文（即使文章是中文）——GLM 用英文思考、中文产出，思考流与最终输出是两条独立路径。

**draft（Call 1，最庞大）—— 四阶段流水线**：
1. 素材拆解（L1–7）：把 `<kb>` 拆成 6 个技术知识点清单（shared state / different state / two levels / persistence / view-state / stream）。
2. 结构规划（L8–9）：对照风格约束定标题公式、段落分配。
3. 逐段设计（中间约 400 行）：为 p1–p8 构思内容、代码块、mermaid 图、经典语录位置。
4. 收尾二次推演（L422–424）：`Let me finalize…` → `One more thought - for p7…` → `OK let me write it all out now`。
→ 重，是因为「在脑内把全文预写了一遍」再实际输出一遍。阶段 1–2 必要；阶段 4 的自我反复（`One more thought…`）可压缩。

**reflect —— 随轮次断崖递减**：固定三段式「逐维评分 → 事实/段落核对 → 问题汇总」。Call 2 首轮认真（逐条事实核对，发现真问题）；Call 4 收敛（自评"deliverable quality"）；Call 6 仅 1 行（已 92 分，无多少可评）。→ 首轮有价值，后续轮 reasoning 已自然降到 ~0。

**rewrite —— 全是复述**：Call 3 / 5 把 reflect 给出的 issues 原样重抄一遍 + 一句「我来改」。reflect 已在结构化输出里给了 `issues` / `suggestions` / `rewrite_summary`，rewrite 直接执行即可 → reasoning 近乎冗余。

**共性结构**：6 次都是 `分析现状 → 编号列点 → 规划/判断 → 收尾过渡句（Let me now…）` 的四段骨架，markdown 编号 + 粗体小标题风格，线性展开、无分支回溯。

**结论 —— 精确"砍哪里"**（把优化点 2 从经验判断升级为内容证据）：
- **draft**：保留，prompt 引导砍阶段 4。
- **reflect 后续轮**：reasoning 已降到 ~0 → **关 thinking 无损**，仅首轮保留。
- **rewrite**：reasoning 全是复述 → **整个阶段关 thinking 或引导「按 issues 直接执行、勿复述」**。

即：关掉 rewrite + 后续轮 reflect 的 thinking，几乎不损失任何有效思考；draft / 首轮 reflect 保留。

### 🟡 优化点 3：reflect 是否需要完整 kb（保留，勿删）
reflect 评审的是 history 里的文章，风格/可读性维度不需要原始 kb；只有"事实性"核对需要。当前每次重发 29,630 字符 kb。**但 kb 恰好是缓存命中的稳定前缀主体** —— 去掉它省输入却丢缓存，得不偿失。**结论：保留 kb，优先做优化点 1 让它真正被命中。**

### 🟢 优化点 4：历史版本正文裁剪（append-only history 的旧版本累积） · ✅ 实测生效（见七）

文章正文不在 assistant 的 `content`（都是 `"None"`），而藏在 `tool_calls[].function.arguments` 里：`DraftArticle` args ≈ **21,283c**（初版全文）、`RewriteArticle` args ≈ **10,622c**（改写版）、`CritiqueDraft` args ≈ 1,470c（issues/suggestions，无正文）。

messages channel 是 **append-only、从不裁剪**（[`K_MESSAGES`](../apps/api/app/infrastructure/langgraph/nodes/_state.py#L89) 情景记忆设计），所以**已被取代的旧版本正文一路留在 history 里**：

| Call | 角色 | history 里的正文 tool_calls | 本次实际需要 | 多余旧版本 |
|------|------|---|---|---|
| 2 | reflect | Draft(21283) | Draft（评审对象） | — |
| 3 | rewrite | Draft(21283), Crit1(1470) | Draft + Crit1 | — |
| 4 | reflect | Draft(21283), Crit1, Rew1(10622) | Rew1（评审对象） | **Draft(21283)** |
| 5 | rewrite | Draft, Crit1, Rew1, Crit2(597) | Rew1 + Crit2 | **Draft(21283), Crit1(1470)** |
| 6 | reflect | Draft, Crit1, Rew1, Crit2, Rew2(10611) | Rew2（评审对象） | **Draft(21283) + Rew1(10622)** |

**draft 初版（21,283c）从 Call 2 一路背到 Call 6**，即使它从 Call 4 起就已被 rewrite1/2 取代；Call 6 reflect 评审的是 rewrite2，却背着 draft 初版 + rewrite1 两个旧版本（合计 ~32,000c）。

**但被缓存缓冲**：旧版本在 history 前缀里，Call 4/5/6 的 cached_tokens 高（20,416 / 21,248 / 25,920），旧版本大部分被缓存命中。所以：
- **经济上**影响小（缓存价便宜）；
- **但仍占 prompt 长度** —— Call 6 的 prompt 30,930 里，真正"本次需要"的只有 rewrite2 + 最新 crit，其余 ~20k 是旧版本，拖慢首 token 延迟、挤占上下文窗口。

**优化方向（区分正文 vs critique）**：
- **旧版本正文**（Draft 21283c / 旧 Rewrite 10622c，大头）→ 可裁剪。reflect / rewrite 严格只需**最新一版正文**（评审/改写的对象），更早的旧版本正文删除或替换成一句摘要（如「初版主题/结构：…」）。
- **历史 critique**（CritiqueDraft 的 issues/suggestions，仅 ~1.5k）→ **应保留，不要裁**。理由：
  1. **防重复犯错的价值真实存在**——但项目已有 [`task_memory`](../apps/api/app/infrastructure/langgraph/draft_only.py#L184) 机制专门承担：从 DB 读历次 `Review`（用户 rework）+ `ReflectionRound`（AI issues/suggestions），聚合后注入 **drafter/rewriter** 的 system prompt（「任务历史注意事项」段，2000 字符 recency 截断）。所以 drafter/rewriter 的"不重蹈覆辙"由 task_memory 覆盖，不依赖 messages 里的旧 critique。
  2. **reflector 不注入 task_memory**（[`build_system_message`](../apps/api/app/infrastructure/langgraph/nodes/_state.py#L370) 刻意排除，保自评客观）——它靠 messages history 看"之前指出过什么"，才能核对当前版本是否重犯旧错。裁掉旧 critique 会削弱这个能力。
  3. critique 本就短（~1.5k vs 正文 21k），裁它收益极小、却损害防重复犯错——**不划算**。

> **⚠️ 边界（本次日志实证）**：task_memory 是**跨 run 记忆**——读的是**之前 run** 持久化的 `ReflectionRound` / `Review`，故**只有返工 run（run_index > 1）才生效**。本日志是首次 run（6 次 system 均无「任务历史注意事项」段、无 rework 段为佐证），task_memory 为空，drafter/rewriter 的反馈**完全靠 messages history**（本次 run 内 reflect→rewrite 的 issues 传递也只走 history，不进 task_memory）。这反向印证：**首次 run 里 history 的 critique 更不能裁**——理由 1 所述的"task_memory 双保险"此时尚未上线，裁掉旧 critique 等于直接砍掉 drafter/rewriter 的反馈来源。

**critique 在三阶段叠加的具体用途**（不止"防重复犯错"一句，日志可证）：
1. **rewrite 的直接执行依据** —— 最新 critique 的 `issues` / `suggestions` / `rewrite_summary` 就是本次改写的指令清单。Call 3 rewrite 的 reasoning 开篇即把 Crit1 的 6 条 issues 复述为执行清单（`The critique identified several key issues: 1. p1 膨胀…`），逐条改完才输出。
2. **reflect 后续轮的"修正核对"** —— 历史 critique 让 reflect 能判断"上轮指出的问题这轮改了没"，形成 `问题 → 改 → 复核` 闭环。Call 4 reflect 的 reasoning 明确对照 Crit1（`the major issues from the first review…`）才给出"已达标"结论。没有它，每轮 reflect 只能从零评审、看不出改进。
3. **改进轨迹与收敛判断** —— 累积 critique 的 `ai_score` 序列（Call 2 → 4 → 6）反映改进是否收敛，驱动 FR-012 的停止决策（连续两轮不达标 → FAILED）。单次 critique 看不出趋势，**必须叠加**。
4. **改写规划的传承** —— 每次 critique 的 `rewrite_summary`（"下版怎么改"的规划）累积下来，让多轮改写连贯递进，而非每轮重新规划、互相矛盾。

- **权衡缓存**：裁剪旧版本正文会改变 messages 中段，但 system + kb 前缀不变 → **不影响优化点 1 的缓存命中**；旧版本正文是缓存价，删掉省的主要是**延迟 / 上下文窗口**，而非直接省钱。

**顺带印证**：后续轮 reflect（Call 4/6）reasoning 仅 1,293 / 20，几乎不再做事实核对 → kb 对它们也趋于多余（但同样被缓存吸收，保留换缓存更划算，见优化点 3）。

### ⚪ 次要：空 tool result 与 "None" content
- Call 2–6 的 tool message content 全是空字符串，单条仍占少量 input token。
- assistant content 序列化成字面量 `"None"`（应为 `""`），顺手清更干净。
- 优先级低。

## 五、结论

四个优化维度按性价比排序：

| 优先级 | 优化点 | 动作 | 主要收益 |
|---|---|---|---|
| 🔴 P0 | 优化点 1：统一 system 前缀 | 稳定内容前置、角色差异后置 | ~41k token 转缓存价（最大省钱点） |
| 🟠 P1 | 优化点 2：thinking 按角色差异化 | rewrite + 后续轮 reflect 关 thinking | 省 ~1.5k tok 思考 + 降延迟，几乎无损 |
| 🟢 P2 | 优化点 4：历史版本正文裁剪 | 只留最新版本正文（critique 保留） | 降延迟 / 腾上下文窗口（非直接省钱） |
| 🟡 P3 | 优化点 3 / 次要 | 保留 kb（换缓存）；清空 tool result | 低优先，保持现状 |

输入占 82%、kb 素材是绝对大头且已在缓存覆盖范围内。**性价比最高的一改仍是优化点 1** —— 角色切换把 system 放在最前导致前 3 次调用缓存全失效，把稳定部分前置、角色差异后置，能让约 41k token 转为缓存价。优化点 2 / 4 是在缓存到位后的进一步精调（省钱 + 降延迟），优化点 3 / 次要保持现状即可。

## 六、复现方法

```bash
cd apps/api
python3 - <<'PY'
import json
f='var/log/llm-http-6441efdb-2c8a-441b-a9a3-a5f3f1d9462f.log'
lines=[json.loads(l) for l in open(f)]
reqs={o['trace_id']:o for o in lines if o['event']=='http_request'}
resps={o['trace_id']:o for o in lines if o['event']=='http_response'}
for i,t in enumerate(sorted(reqs,key=lambda t:reqs[t]['ts'])):
    u=resps[t]['body_json_scrubbed']['usage']
    print(i+1, t[:8], 'prompt=%d completion=%d reasoning=%d cached=%d'%(
        u['prompt_tokens'],u['completion_tokens'],
        u.get('completion_tokens_details',{}).get('reasoning_tokens',0),
        u.get('prompt_tokens_details',{}).get('cached_tokens',0)))
PY
```

## 七、实施与实测验证

优化点 1、4 已实施，并用第二次 run `c181300f`（8 次 / 4 轮）实测对比首次 run `6441efdb`（6 次 / 3 轮）。

### 优化点 4：历史版本正文裁剪 —— ✅ 实测生效

**实施**：
- 新建纯函数 [`prune_old_article_bodies`](../apps/api/app/infrastructure/langgraph/nodes/_messages_prune.py) —— 保留最新 `keep_last` 版正文（含配对 `ToolMessage`）+ 全部 critique，成对删除更早的 Draft/Rewrite。
- 三处 actor（[generate_draft](../apps/api/app/infrastructure/langgraph/nodes/generate_draft.py) / [reflect](../apps/api/app/infrastructure/langgraph/nodes/reflect.py) / [rewrite](../apps/api/app/infrastructure/langgraph/nodes/rewrite.py)）读 `state[K_MESSAGES]` 后调用，**不改 state**（checkpoint / WS / paragraph 流式 / router 预算零副作用）。

**实测**（`c181300f`）：
- messages 里旧版本正文不再累积。Call 8 reflect（msgs=10）= `[sys, kb, Crit1, Crit2, Crit3, Rewrite3]`，**无旧 Draft / 旧 Rewrite**（对比旧 Call 6 背三个版本正文）。
- **单次平均 prompt 15,586（↓31%）**；总 prompt 124,691（8 次）< 旧 136,031（6 次，且多 2 轮）。

### 优化点 1：统一 system 前缀 —— ⚠️ 代码生效，但 GLM 不跨角色缓存

**实施**：
- [`build_system_message`](../apps/api/app/infrastructure/langgraph/nodes/_state.py) 的 parts 重排：稳定层（style / guidance / KB 边界 / WEB）前置，差异层（task_memory / rework / paragraph_mode / role_line / rubric / 输出方式）后置。

**实测**（`c181300f`）：
- 代码生效：drafter / reflector 的稳定层前缀（style + KB 边界，~4400 字符）逐字一致，均位于 system 开头（`style@0, KB边界@4324, 角色行@4449`）。
- **但 Call 2/3 的 `cached_tokens` 仍为 0**。GLM 的 prompt cache **不做「system 开头子串」匹配**——跨角色（system 整体不同 + tools 不同：`DraftArticle` vs `CritiqueDraft`）不命中；仅同角色跨轮命中（Call 4-8）。
- 结论：优化点 1 对 GLM 的跨角色缓存**无效**（但不损害——system 内容未变）。要真正改善，需调研 GLM 是否支持显式 `cache_control` 断点（当前靠自动前缀缓存，对跨 system 失效）。

### 净效果对比

| 指标 | 旧 `6441efdb`（6 次 / 3 轮） | 新 `c181300f`（8 次 / 4 轮） |
|---|---|---|
| 总 prompt | 136,031 | 124,691 |
| 单次平均 prompt | 22,672 | **15,586（↓31%）** |
| 缓存命中率 | 49.7% | 46.6% |
| Call 2/3 cached | 0 / 0 | 0 / 0（优化点 1 对 GLM 无效）|
| 旧版本正文累积 | 是（Call 6 背 3 版） | 否（只留最新版，优化点 4）|

**净效果**：优化点 4 大胜（input ↓31%，随轮次放大）；优化点 1 对 GLM 跨角色缓存无效。缓存命中率略降（46.6% vs 49.7%）是优化点 4 裁剪中段损失的部分 cache（本文优化点 4 已预测），但**省下的 input 远大于损失的 cache**（净赚）。

> 💡 **延伸——style 精简的代价**：style 是稳定层（也是输入大头），精简它能省 token，但实测会损害输出质量。对比同主题两次 run：完整版 style（14 维 / 9717c）产出含 mermaid 架构图的 9 千字深度文；精简版 style（13 维 / 4317c）退化为无图 5 千字。详见 [style-version-quality-comparison_20260731.md](style-version-quality-comparison_20260731.md)——**style 不是该砍 token 的地方**。
