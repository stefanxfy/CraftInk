# Phase C 实现审查(GLM 独立审查)

> **审查者**:GLM(大模型,2026-08-04 切换后)
> **审查依据**:[docs/knowledge-base-rag-tech-selection.md](knowledge-base-rag-tech-selection.md)(设计 hard constraint)
> **审查对象**:Phase C hybrid retrieval 实装代码(dense + BM25 + RRF + bge-reranker + full_inject 分流)
> **独立性声明**:本审查**完全独立**完成,**未参考** `docs/phase-c-doc-vs-code-audit_20260804.md`(该文件为 MiniMax 模型审查产出)。所有发现均由本人阅读 design doc 原文 + 实装代码 + 运行复现脚本得出。
> **方法论**:逐条对照 design doc 的设计契约(§6.1-6.11 检索流程、§9 风险表、参数表、silent-degrade 契约、R2/R5/R6/R10 降级策略),在实装代码里验证「是否做 / 是否做对 / 是否有真测试覆盖」。分类:**疏漏**(doc 要求 code 没做)、**偏差**(code 跟 doc 不符)、**妥协**(有取舍)。

---

## 0. 发现汇总(按严重性)

| ID | 严重性 | 类别 | 摘要 | 设计依据 |
|---|---|---|---|---|
| **F1** | 🔴 **P0 Critical** | 偏差(crash) | `tools.py:247` 调 `HybridRetriever.rerank()` **不 await**(rerank 是 async def)→ `TypeError: 'coroutine' has no len()`,actor `full_inject=False` 检索路径**必 crash** | §6.9 / §6.6 |
| **F2** | ✅ 已决策 | 产品决策(2026-08-05) | `scope.material_ids=[]` 等同 None(全 corpus)— 改写 R2 契约:无 `[]` strict-empty 语义;选 §6.6.3 方案 C(文档化)。docstring 已对齐 8 处,代码不变 | §6.6.3(已翻案) |
| **F3** | 🟡 P2 | ✅代码已实装 / ⏳效果待实测 | §6.3 P4:iterative_scan 已加([dense_retriever.py:189](apps/api/app/adapters/retrieval/dense_retriever.py#L189)),但当前 corpus 小走不到 HNSW,效果待 §6.11 eval + 大 corpus 实测后再定后续 | §6.3 P4 / §6.3.1 |
| **F4** | 🟡 P2 | ⏸暂不实装(用户决策) | §9.4 ⑥ 超时熔断未实装;但不加仅「慢不崩」(`MAX_RERANK_CANDIDATES=512` 兜底),等真超时再加 | §9.4 ⑥ |
| **F5** | ❌ 撤销 | 审查误判 | 实测推翻:dense/bm25 共享 AsyncSession 不支持并发,并发跑直接 crash(`IllegalStateChangeError`);原两次串行 gather 是正确的、被迫的 | §6.4 |
| F6 | 🟢 P3 | 已知边界 | 异质 multi-query rerank 退化为 `queries[0]` 单 topic | §6.6.1(本轮已记) |
| F7 | 🟢 P3 | 已知边界 | rerank_score 负分仍凑 top_k(padding) | §6.6.2(本轮已记) |
| F8 | 🟢 P3 | ⏸跟R3/R4节奏(用户决策) | `MultiQueryReformulator` 未实装;R3/R4 未上线,现在实装=死代码 | §6.2 / §6.9.1 |
| F9 | 🟢 P3 | ⏸跟R3/R4节奏(用户决策) | `ConversationalRewriter` 未实装(R4 专属);R4 未上线 | §6.2 |

> **最关键的一条是 F1**——它是一个会 crash 的 latent bug,且当前**零测试覆盖**(默认 `full_inject=True` 不走该路径,smoke test 不测,真 e2e 只测 HTTP 路由)。下面逐条详述。

---

## 1. 🔴 P0 Critical — F1:`tools.py` 调 `rerank()` 不 await → actor 检索路径必 crash

### 1.1 现象

`tools.py` 的检索 runner(`_make_retrieval_runner` 返回的 `_run`)在 actor 调用检索工具、走到 hybrid 路径时,对 `HybridRetriever.rerank` 的调用**缺少 `await`**,导致拿到的是 coroutine 对象而非结果列表,后续格式化时 `TypeError`。

### 1.2 根因(实锤)

[apps/api/app/infrastructure/langgraph/tools.py:245-256](apps/api/app/infrastructure/langgraph/tools.py#L245-L256):

```python
# ``rerank`` is synchronous (it wraps torch forward
# via BgeReranker.compute_scores — no awaitable).
reranked = hybrid_retriever.rerank(     # ← 没有 await!
    queries[0], pool, top_k=10,
)
blocks.append(_format_retrieved_chunks(reranked, query=queries[0]))
```

注释「rerank is synchronous — no awaitable」暴露了作者的**误解**。实际上 `HybridRetriever.rerank` 是 `async def`([apps/api/app/adapters/retrieval/hybrid_retriever.py:214](apps/api/app/adapters/retrieval/hybrid_retriever.py#L214)):

```python
async def rerank(
    self,
    query: str,
    candidates: list[RetrievedChunk],
    top_k: int = 10,
) -> list[RetrievedChunk]:
```

作者只看到底层 `BgeReranker.compute_scores` 是同步(torch forward),就推断 `HybridRetriever.rerank` 也是同步——但编排层为了接口一致性(将来可能支持 async reranker)声明成了 `async def`。**注释与实际签名矛盾,导致漏掉 await。**

### 1.3 复现脚本(真入口,非 fake)

```python
# /tmp/verify_tools_rerank.py — 用 fake embedder/repo/reranker 走 tools._run 真路径
import asyncio, uuid, inspect
from app.adapters.retrieval.hybrid_retriever import HybridRetriever
from app.adapters.retrieval.dense_retriever import DenseRetriever
from app.adapters.retrieval.bm25_retriever import BM25Retriever
from app.infrastructure.langgraph.tools import _make_retrieval_runner
# ... fakes elided ...
print("rerank iscoroutinefunction:",
      inspect.iscoroutinefunction(HybridRetriever.rerank))  # True
run = _make_retrieval_runner([uuid.uuid4()], hr, use_kb=True)
await run(["LangGraph 状态机"])
```

**实跑输出**:

```
1. HybridRetriever.rerank iscoroutinefunction: True
2. calling tools._run(['LangGraph 状态机']) ...
   ❌ RAISED TypeError: object of type 'coroutine' has no len()
```

`_format_retrieved_chunks(reranked)` 里 `len(chunks)`([tools.py:150/155](apps/api/app/infrastructure/langgraph/tools.py#L150))对 coroutine 取 `len()` 必抛 TypeError。该调用在 `recall_and_fuse` 的 `else` 块里,**没有 try 包裹**,TypeError 直接抛进 LangGraph node → actor 该轮检索失败 / 写作流 crash。

### 1.4 为什么一直没被发现

| 层 | 是否覆盖 tools._run 的 rerank 路径 | 原因 |
|---|---|---|
| `tests/unit/test_hybrid_retrieval_e2e_smoke.py` | ❌ | `test_full_inject_false_triggers_hybrid_recall_and_fuse` 只调 `retriever.recall_and_fuse()`,**没调 rerank,也没经过 tools.py** |
| `tests/unit/test_hybrid_retriever.py` | ❌ | 直接测 `HybridRetriever.rerank`(正确 await),不经过 tools.py |
| `tests/integration/test_hybrid_retrieval_e2e.py` | ❌ | `@pytest.mark.integration` 默认 skip,且测 HybridRetriever 本身 |
| `scripts/e2e_phase_c_real.py` | ❌ | **只打 `POST /v1/retrieval/search`(HTTP 路由)**,[routes/retrieval.py:231](apps/api/app/adapters/http/routes/retrieval.py#L231) 那里**正确 `await`** 了,所以 e2e 通过 |
| 生产 | ⚠️ 潜伏 | 默认 `full_inject=True`([state_graph.py:363](apps/api/app/infrastructure/langgraph/state_graph.py#L363))→ `hybrid_retriever=None` → 走 `_NO_RETRIEVER_NOTE`,rerank 分支**根本没被触发过** |

这是 [§6.6 silent-degrade 契约](knowledge-base-rag-tech-selection.md#L985) 的活例子:**「fake/mock 单测完全掩盖,只有真实路径走完才暴露」**——只不过这次不是 silent degrade,是直接 crash。且与 memory `real-entry-e2e-testing` 的教训完全一致:**真 e2e 只覆盖了 HTTP 一条路径,actor 的 tools.py 路径从未被真入口验证过。**

### 1.5 影响

- **当前无生产影响**:默认 `full_inject=True`,该分支不执行。
- **未来 R3 主题检索 / R4 对话 / 任何 `full_inject=False` 的 actor 调用检索工具** → 立即 crash。这是 Phase C 核心交付物(full_inject 分流)的主路径,**交付即坏**。
- **修复**:加 `await`。`reranked = await hybrid_retriever.rerank(queries[0], pool, top_k=10)`,并删掉那条错误注释。

### 1.6 测试缺口补法

smoke test 必须加一条「真走 `_make_retrieval_runner` 的 `_run` + 验证返回的 KB block 不含 coroutine 且 rerank_score 有值」的用例,fake reranker 的 `compute_scores` 返回分数即可暴露此 bug。HTTP e2e 不能替代 actor 路径覆盖。

---

## 2. ✅ 已决策 — F2:`scope.material_ids=[]` 与 None 同义(产品决策 2026-08-05,原 P1 翻案)

> **翻案记录**:本节原始结论是 P1「R2 契约静默失效」,要求 repo 改 `if material_ids is None:` 显式分支。**用户 2026-08-05 决策**:`material_ids=[]` 就是等同 None——空 list 与未传字段同义,均表示「本维度不约束,全 corpus」。原 "silent 失效" 框架被推翻:**这不是 bug,是产品决策**。

**新决策的依据**:

- **PostgreSQL 限制**:`WHERE material_id = ANY([])` 报 syntax error(空 IN list 不合法),repo 不能用纯 SQL 区分 `[]` vs `None`——必须用 `if material_ids:` 短路或 Python 侧分支
- **代码侧最简路径**:`if material_ids:` 短路同时表达了「None 不约束 / `[]` 不约束」,不增加分支
- **R3/R4 暂未上线**:没有任何调用方需要「严格 0 命中」语义;预留接口(`is_empty()` 仍可区分对象层)即可,R3/R4 真有需求时再走方案 A 单独 PR
- **docstring 改写代价低**:8 处 docstring 已对齐(scope_filter 模块/class/factory/converter/predicate + bm25 模块 + dense `recall` R2 + route `ScopeBody`),`tests/unit/test_scope_filter.py:6-15` 仍验证对象层 `None` vs `()` 可区分,未破坏既有 API

**决策状态**:✅ **已决策 2026-08-05;选 §6.6.3 方案 C(文档化)**。详见 [§6.6.3](knowledge-base-rag-tech-selection.md#L1103) 的新语义表 + 8 处 docstring 改动清单 + A/B/D 方案对比。

**历史依据(已作废,保留供 trace)**:[§6.3 R2](knowledge-base-rag-tech-selection.md#L846) + 旧 [scope_filter.py:20-23](apps/api/app/adapters/retrieval/scope_filter.py#L20-L23) 曾承诺 `material_ids=None` 与 `material_ids=()` **必须不同义**——这条 R2 契约**已正式作废**,新契约是「`None` 和 `()` 都查全 corpus,`is_empty()` 只用于诊断」。

---

## 3. 🟡 P2 — 部分疏漏

### 3.1 F3:§6.3 P4 HNSW 调优

> **状态(2026-08-05):✅ 代码已实装 / ⏳ 效果待实测,实测后再定后续**
>
> 已加 `SET LOCAL hnsw.iterative_scan = strict_order`([dense_retriever.py:189](apps/api/app/adapters/retrieval/dense_retriever.py#L189))+ 单测升级(验 ef_search + iterative_scan 双 SET)+ docstring 同步。**但效果未经实测,且当前无法验证**——corpus 仅 298 chunks,planner 全走顺序扫描,HNSW 根本没被用,iterative_scan 是空操作。要等 ① corpus 长到几千(planner 自动切 HNSW Index Scan)+ ② 跑 [§6.11 eval](knowledge-base-rag-tech-selection.md#L1367)(recall@10 ≥ 0.80)实测召回率后,**才能决定后续动作**(见末尾「待实测后决定」)。实测前本条不视为「已解决」,仅「代码到位」。

**设计依据**:[§6.3 P4 审查修订](knowledge-base-rag-tech-selection.md#L894-L906)要求 4 件事:

1. 确认 pgvector 版本 ≥ 0.7(`SELECT extversion ...`)
2. 检索前 `SET LOCAL hnsw.ef_search = 100`
3. 小 scope(<500 chunk)走顺序扫描 + `ORDER BY embedding <=> vec`,**不走 HNSW**
4. 中大 scope 启用 `SET LOCAL hnsw.iterative_scan = strict_order`(pgvector 0.7+)

**实装状态(2026-08-05)**:

| 项 | 设计 | 实装 | 备注 |
|---|---|---|---|
| pgvector 版本检查 | ✅ 要求 | ⏭️ 省略 | 项目锁 0.8.5(≥0.7),按决策不加判定 |
| `ef_search=100` | ✅ 要求 | ✅ 早已做 | — |
| 小-scope 顺序扫描分支 | ✅ 要求 | ✅ planner 自动 | [§6.3.1](knowledge-base-rag-tech-selection.md#L908):非代码项,planner 看候选占比自动选 Seq Scan |
| `iterative_scan=strict_order` | ✅ 要求 | ✅ **已加** | **效果待实测**(见下) |

**为什么「代码到位」≠「彻底解决」**:

1. **当前走不到 HNSW**(298 chunks 全顺序扫描,实测 EXPLAIN 全 Seq Scan + Sort),iterative_scan 空跑,无法验证它真补搜召回;
2. **红绿验证弱**:删该行 → 单测 fail,只证明「代码在」,不证明「召回真改善」(对比 F1 的端到端 crash 验证);
3. **真正确认召回靠 [§6.11 eval](knowledge-base-rag-tech-selection.md#L1367)(recall@10 ≥ 0.80)**,而那条线整个项目还没真跑(无真实评估集);
4. **strict_order 值未经实测校准**([§6.7](knowledge-base-rag-tech-selection.md#L1100) 自标「待校准」);统计信息靠 autovacuum(已 `last_autoanalyze`,无显式 ANALYZE 加固,批量导入后可能短暂滞后)。

**真正触发 iterative_scan 价值的场景(被我和 design 都表述不全的点)**:不是单看「scope 中大」,而是 **WHERE 过滤后候选不足 LIMIT**。CraftInk 的 WHERE 有两个来源——`material_id IN (scope)`(scope 选中少部分)**和** `status != 'ARCHIVED'`(归档排除大部分)。后者更现实:用户长期用知识库会归档大量旧素材,corpus 大 + 归档占比高时,即使 scope=None 也会触发 HNSW 先搜后过滤召回不足。

**待用户实测后决定的后续动作**:corpus 长到几千 + 跑 eval 实测召回率后,决定 ① `strict_order` vs `relaxed_order` ② 是否在 `reimport_all` 末尾补 `ANALYZE` 加固 ③ 是否需要其他 HNSW 调优。

### 3.2 F4:§9.4 ⑥ 检索硬超时熔断完全未实装

> **状态(2026-08-05):⏸ 暂不实装,等真触发超时再加(用户决策)**
>
> 不加的后果仅「**慢,不崩**」:rerank 慢时请求耗时长(实测 19s@pool_top_n=200),但**不 crash / 不数据错误 / 不无限卡**——有 `MAX_RERANK_CANDIDATES=512` 输入维度兜底(最坏 ~51s 可预估)。默认 pool_top_n=50 → 5s 完全不痛。**触发条件**:有人把 pool_top_n 调爆 + CPU 被并发抢占导致真超时时,再按方案加(rerank 加 `asyncio.wait_for` + `asyncio.to_thread` 超时降级为 RRF 顺序,复用 [§6.6 R5 契约](knowledge-base-rag-tech-selection.md#L976);路由 `used_rerank` 从 `rerank_score` 派生会自动反映降级)。

**设计依据**:[§9.4 ⑥](knowledge-base-rag-tech-selection.md#L1750):

> **超时熔断 + 降级**(检索硬超时 30s,超时退化为 dense-only 快速召回,跳过 rerank,返回部分结果)— 保证不卡死

**实装偏差**:全代码检索路径无任何 `asyncio.wait_for` / `asyncio.timeout`:

```
grep -rn "wait_for\|timeout\|asyncio.timeout\|熔断" \
  app/adapters/retrieval/ app/adapters/http/routes/retrieval.py \
  app/infrastructure/langgraph/tools.py
→ (空)
```

**影响**:本轮召回实测已证——`pool_top_n=200` 时 rerank 跑 19s([§6.6.2](knowledge-base-rag-tech-selection.md#L1042));若调用方把 `pool_top_n` 调更大、或并发检索抢同一 worker CPU 堆积,没有任何熔断,actor 可被拖死。tools.py 只对 `recall_and_fuse` 有 try/except 兜底([tools.py:231-243](apps/api/app/infrastructure/langgraph/tools.py#L231-L243)),rerank 阶段无超时无兜底。

### 3.3 ~~F5~~(撤销):dense + BM25 串行——AsyncSession 约束下的必然,非 bug

> **状态(2026-08-05):❌ 撤销 / 审查误判** — 实测推翻,原串行 gather 是正确的,F5 不成立。

**原审查 claim(已撤销)**:dense + bm25 用两次 `asyncio.gather`(串行),未达 [§6.4](knowledge-base-rag-tech-selection.md#L935)「同时跑两路」要求,是性能偏差。

**实测推翻(2026-08-05)**:并发跑 dense + bm25(同一 session)直接 crash:

```
sqlalchemy.exc.IllegalStateChangeError: Method 'close()' can't be called here;
method '_connection_for_bind()' is already in progress ...
```

**根因**:[state_graph.py:332-338](apps/api/app/infrastructure/langgraph/state_graph.py#L332-L338) 构造时 dense 和 bm25 **共享同一个 `AsyncSession`**(dense 持 session,bm25 持 repo,repo 内含同一 session)。SQLAlchemy `AsyncSession` **明确不支持并发**——底层单 connection,同 session 并发 `execute()` 撞连接状态 → `IllegalStateChangeError`。

**所以原两次串行 gather([hybrid_retriever.py:167-174](apps/api/app/adapters/retrieval/hybrid_retriever.py#L167-L174))是正确的、被迫的**,不是性能疏漏。真要并行须给两路**独立 session**(架构级改造:多开 session + 多借 connection + 重理事务边界),收益仅 ~50ms(bm25 那部分时间;dense 300ms embed 才是瓶颈),成本远大于收益。

**审查失误反思**:列 F5 时只看到「两次 gather = 串行」的表面,没追究「为什么串行」,漏掉 session 共享这个硬约束——靠实测跑出 crash 才推翻,若盲信静态审查会误改架构引入 crash。**教训记入 memory `craftink-asyncsession-no-concurrency`**:AsyncSession 不并发;性能类「未并行」发现必须实测验证能否真并行。

**对应动作**:[hybrid_retriever.py](apps/api/app/adapters/retrieval/hybrid_retriever.py) 两次串行 gather **保持不变**(正确);design [§6.4](knowledge-base-rag-tech-selection.md#L937) 加注说明共享 session 约束。

---

## 4. 🟢 P3 — 已记录的妥协 / 已知边界

### 4.1 F8/F9:MultiQuery / ConversationalRewrite 未实装(文档诚实)

> **状态(2026-08-05):⏸ 跟 R3/R4 节奏实装(用户决策)**
>
> R3(主题检索)/ R4(对话问答)入口当前**未开发**;MultiQuery / ConversationalRewrite 只在这两个场景有用,R2(当前主用:选素材 + full_inject 全读)不靠 query 检索。**现在实装 = 死代码 + LLM 成本浪费**。等 R3/R4 真开发时,按 [§6.2](knowledge-base-rag-tech-selection.md#L807) 实装(`query_reformulator.py` + 接入 `_make_retrieval_runner`/路由 + LLM 降级兜底 + 保证生成同义变体防 [§6.6.1](knowledge-base-rag-tech-selection.md#L994))。

**设计依据**:[§6.2](knowledge-base-rag-tech-selection.md#L807) 设计了 `MultiQueryReformulator`(LLM 3 变体)+ `ConversationalRewriter`(对话重写)。

**实装**:`apps/api/app/adapters/retrieval/query_reformulator.py` **不存在**,代码无任何 multi-query 生成调用点。

**定性**:**已记录的合理推迟,非 hidden debt**。[§6.9.1](knowledge-base-rag-tech-selection.md#L1320-L1328) 明确记录:「MultiQuery 收益在 R3+R4 才显著……先打通 R2/R3(全量注入分流 + HybridRetriever);推到 R3+R4 触发时再加」;[§6.8 目录结构](knowledge-base-rag-tech-selection.md#L1224)也标注 `query_reformulator.py # ⚠️ 未实现`。文档诚实。

> ✅ **F1 前置已解除**:此前标注「F1 与本条矛盾——R3/R4 一用 full_inject=False 检索路径会先撞 crash,F1 必须先修」。**F1 已于 2026-08-05 修复**([tools.py:250](apps/api/app/infrastructure/langgraph/tools.py#L250) 补 await + 防回归测试),前置条件满足,R3/R4 开发时可安全走 actor 检索路径。

### 4.2 F6/F7:已知边界(本轮已记录)

- **F6** multi-query intent collapse(异质 query rerank 退化为 `queries[0]`)— [§6.6.1](knowledge-base-rag-tech-selection.md#L994)
- **F7** rerank padding regression(rerank_score 负分仍凑 top_k)— [§6.6.2](knowledge-base-rag-tech-selection.md#L1042)

两者本轮已记录到 design doc,决策状态⏸等下一轮 Phase C 迭代。此处仅作独立审查的完整性引用,不重复展开。

---

## 5. 实装正确项(审查通过)

下列设计契约经核对**实装正确**,无偏差:

| 契约 | 设计依据 | 实装位置 | 状态 |
|---|---|---|---|
| RRF k=60 + rank 1-indexed + `1/(k+rank)` | §6.5 | [rrf.py:60,133,137](apps/api/app/adapters/retrieval/rrf.py#L133) | ✅ |
| 双源 metadata 合并(dataclasses.replace) | §6.5(本轮补强) | [rrf.py:138-160](apps/api/app/adapters/retrieval/rrf.py#L138) | ✅ |
| R5/R6 任一路失败不阻断(gather return_exceptions) | §6.6 / §9 | [hybrid_retriever.py:167-191](apps/api/app/adapters/retrieval/hybrid_retriever.py#L167) | ✅ |
| R10 候选数上限 512 | §6.5 | [hybrid_retriever.py:60,252-257](apps/api/app/adapters/retrieval/hybrid_retriever.py#L60) | ✅ |
| silent-degrade 契约:`used_rerank` 从 `rerank_score is not None` 派生 | §6.6 | [routes/retrieval.py:240-242](apps/api/app/adapters/http/routes/retrieval.py#L240) | ✅ |
| R-archive:dense + BM25 都过滤 `status != ARCHIVED` | §6.3 | [knowledge_repository.py:261,535](apps/api/app/adapters/persistence/knowledge_repository.py#L261) | ✅ |
| eval recall@10 ≥ 0.80 门槛 | §6.11.4 | [eval.py:82,191-194](apps/api/app/adapters/retrieval/eval.py#L82) | ✅ |
| 纯 Python evaluator(~30 行,拒 LlamaIndex) | §6.11 | [eval.py](apps/api/app/adapters/retrieval/eval.py) | ✅ |
| shape contract(维度不匹配/NaN raise,L2 warn) | §6.2.1 / L1 | [dense_retriever.py:154-170](apps/api/app/adapters/retrieval/dense_retriever.py#L154) | ✅ |
| `full_inject` 分流(C6) | §6.10 | [state_graph.py:307-338](apps/api/app/infrastructure/langgraph/state_graph.py#L307) | ✅ |
| BM25 停用词(哈工大+百度)+ df<2 过滤 + IDF 公式 | §4.3.5 | [bm25_tokeniser / search_bm25](apps/api/app/adapters/persistence/knowledge_repository.py#L473) | ✅ |
| 参数:pool_top_n=50 / top_k=10 / ef_search=100 | §6.7 | [hybrid_retriever.py:65 / dense_retriever.py:98](apps/api/app/adapters/retrieval/hybrid_retriever.py#L65) | ✅ |
| 砍 sparse 路(只 dense+BM25) | §4.3 | 无 SparseRetriever | ✅ |

---

## 6. 测试覆盖缺口(独立审查重点)

design doc [§6.6 硬契约第 3 条](knowledge-base-rag-tech-selection.md#L985)明确警示:「fake/mock 单测完全掩盖这条……只有真实 HTTP + 真 FlagEmbedding + 真 chunk 走完才暴露」。本轮审查验证了这条警示**依然成立**,且缺口比文档预期的更大:

| 路径 | unit(fake) | integration(skip) | 真 e2e | 缺口 |
|---|---|---|---|---|
| HTTP `POST /v1/retrieval/search` | ✅(smoke fake wiring) | ✅(skip) | ✅ e2e_phase_c_real | 覆盖最好 |
| `HybridRetriever.recall_and_fuse` | ✅ | ✅(skip) | ✅ | 覆盖好 |
| `HybridRetriever.rerank` | ✅(直接测,正确 await) | ✅(skip) | ⚠️ 仅经 HTTP | OK |
| **actor `tools._run` full_inject=False 检索** | ❌ **零覆盖** | ❌ | ❌ | **致命缺口(F1 的温床)** |
| `scope.material_ids=[]` strict-empty | N/A(无此语义) | N/A | N/A | ✅ 产品决策 2026-08-05(`[]` 等同 None,见 §6.6.3 / §2);无 strict-empty 行为可测 |
| 超时熔断(§9.4 ⑥) | ❌ | ❌ | ❌ | 缺口(F4) |

**核心结论**:三层测试金字塔(unit smoke / integration / HTTP e2e)只验证了 **HTTP 一条对外路径**,actor 内部通过 LangGraph tool 调检索的路径([tools.py](apps/api/app/infrastructure/langgraph/tools.py))**从未被任何真入口走过**。F1 的 missing-await 正是藏在这个盲区里。这跟 memory `real-entry-e2e-testing` 的教训一致:**必须用真实对外入口 + 真依赖跑通主路径,fake 单测 + skip 的 integration 会系统性漏掉真环境 bug。**

---

## 7. 修复优先级建议

| 优先级 | ID | 动作 | 工作量 |
|---|---|---|---|
| **立即修(上线前)** | F1 | `tools.py:247` 加 `await`;删错误注释;补 smoke test 走 `_run` 真路径 | 小(1 行 + 1 测试) |
| ✅ 已决策 | F2 | 选 §6.6.3 方案 C(文档化):docstring 8 处对齐,代码不变;R3/R4 真要 strict-empty 时再走方案 A | 文档完成 |
| ⏸ 按需(暂不加) | F4 | 不加仅「慢不崩」(`MAX_RERANK_CANDIDATES=512` 兜底,默认 50→5s 不痛);等真超时触发再加(rerank `wait_for`+`to_thread` 降级 RRF) | 中(届时) |
| ✅ 已实装(代码) | F3 | `iterative_scan=strict_order` 已加 + 测试;**效果待实测**(eval + 大 corpus)后决定 strict_order 校准 / ANALYZE 加固 | 待实测 |
| ❌ 撤销 | F5 | 审查误判(AsyncSession 不支持并发,并发直接 crash);原串行 gather 正确,不修 | — |
| 下轮迭代 | F6/F7 | multi-query 语义边界 + rerank 阈值(§6.6.1/6.6.2) | 需业务决策 |
| R3/R4 触发时 | F8/F9 | 实装 reformulator / conversational rewrite(§6.2/6.9.1) | 中 |

---

## 8. 审查者结论

Phase C 的**检索算法核心(RRF / BM25 / dense / rerank 的数学与降级契约)实装质量高**,silent-degrade 契约在 HTTP 层兑现得很好(本轮 `bm25_recall_count` 修复也印证了这点的必要性)。

但存在 **一个会 crash 的潜伏 P0 bug(F1)**,它恰好暴露了测试金字塔的最大盲区:**actor 通过 LangGraph tool 调检索的路径零真入口覆盖**。这个 bug 本身修复极简(1 行 await),但它揭示的**测试覆盖缺口**比 bug 本身更值得重视——[§6.6 已警示](knowledge-base-rag-tech-selection.md#L985)的「fake 掩盖真 bug」在 F1 上彻底应验。~~F2(strict-empty)同样靠这个盲区潜伏~~ — **F2 已翻案**(产品决策 2026-08-05,见 §2 / §6.6.3):空 list 等同 None,原 "silent 失效" 框架作废。

F3/F4 是 design 明确要求但部分/未实装的项,属于**功能完整性债务**;~~F5~~ 已撤销(审查误判——AsyncSession 共享约束下的必然串行)。当前 corpus 小未爆发,scope/并发增大后 F3/F4 会成为召回率/延迟的隐患。

F8/F9 是文档诚实的合理推迟,但**触发它们(上 R3/R4)之前必须先修 F1**,否则 R3/R4 的检索路径一开即崩。

**最高优先级:F1(上线前必修,「真入口测试」+ 1 行 await),F2 已翻案无需补测试。F8/F9 触发 R3/R4 之前必须先修 F1。**
