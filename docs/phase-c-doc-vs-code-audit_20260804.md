# Phase C 文档 vs 代码 — 差异 / 妥协 / 疏漏审查

**审计日期**:2026-08-04
**审计范围**:`docs/knowledge-base-rag-tech-selection.md` 的 §5.2 / §6.1–6.11 / §8.4 / §9.1 + `apps/api/app/adapters/retrieval/*` 全部 7 个文件 + `apps/api/app/infrastructure/langgraph/{tools,state_graph,nodes/generate_draft}.py` + `alembic/versions/0029_article_tasks_full_inject.py` + `app/domain/task/article_task.py` + `app/infrastructure/db/models.py::ArticleTaskORM`
**审计方式**:逐节读文档 claim,逐函数读代码实现,对照生产路径(e2e 跑过)+ memory(`craftink-knowledge-phase-c-done`)
**结论**:Phase C 总体实装度高,**6 处真疏漏**(doc 承诺但代码未做)、**6 处妥协未标注**、**3 处 stale docstring**;详见下表。

---

## 0. 摘要

| 严重度 | 数量 | 性质 |
|---|---|---|
| 🔴 A — 真疏漏 | 6 | doc 承诺但代码未做,可能被踩 |
| 🟡 B — 妥协未标注 | 6 | doc/code 有差距但 doc 未坦白 |
| 🟢 C — 一致 | 10 | 无问题,仅列确认 |
| 🟠 D — docstring stale | 3 | 代码内部注释与产品语义冲突 |

**最严重 3 项**(建议优先处理):
- **A3** §6.10.2 表"未选素材 → 强制 hybrid" 与 `generate_draft.py:182` 实装冲突 — selected 空 + full_inject=True → 不会跳到 hybrid,**会发一个空 `<kb>` 包裹**
- **A5** §6.2 引用不存在的 `query_reformulator.py`(类 + 文件路径),新人按图索骥会 `ModuleNotFoundError`
- **D1** `scope_filter.py:18-30` docstring 写 `material_ids=None` = "strict empty scope, NO whole-corpus fallback",与产品语义相反(应为 None = 全库)

---

## 1. 🔴 A 类 — 文档承诺但代码未实现

### A1. HNSW iterative_scan + 小 scope 顺序扫描未实装

**位置**:doc §6.3.1 (line 884-885)

**doc 承诺**:

> **实施要求**:
> 1. 确认 pgvector 版本 ≥ 0.7(`SELECT extversion FROM pg_extension WHERE extname='vector'`);
> 2. 检索前显式 `SET LOCAL hnsw.ef_search = 100`(默认 40 偏小);
> 3. **小 scope(< 500 chunk)走顺序扫描 + `ORDER BY embedding <=> vec`(不走 HNSW,全量算更准)**;
> 4. **中大 scope 启用 `SET LOCAL hnsw.iterative_scan = strict_order`(pgvector 0.7+)**。

**代码实情**(`apps/api/app/adapters/retrieval/dense_retriever.py`):

```python
ef = int(self._hnsw_ef_search)
await self._session.execute(text(f"SET LOCAL hnsw.ef_search = {ef}"))
# 然后调 repo.search_chunks_by_vector(...)
```

- 第 (2) 条 ✅ 实装
- 第 (3) 条 ❌ 没做小 scope 检测;planner 自然行为,无代码层强制
- 第 (4) 条 ❌ 没设 `iterative_scan`

**风险**:中等 scope 时(几百到几千 chunk)HNSW 召回可能不足;文档给读者"代码会做"的预期,实际是 planner 自由发挥,recall 不稳。

**建议**:要么实装,要么把 doc 改成"建议"(去掉"实施要求"措辞,挪到 §9.1 风险表)。

---

### A2. Reranker 阈值 0.3 无处检查

**位置**:doc §6.7 (line 952)

**doc 承诺**:

> Reranker 阈值 | 0.3(⚠️ 待实测校准) | bge-reranker-v2-m3 输出为 sigmoid(0-1);0.3 语义需在真实数据上验证

**代码实情**:全代码库 `grep "0.3"` 在 rerank 路径上无任何 threshold check;`HybridRetriever.rerank` 纯按 score 排序取 top_k,无最低分截断。

**风险**:拿到 rerank score 0.05 的 chunk 也进 top-10;`scripts/eval_hybrid_retrieval.py` 也没用阈值(只算 recall/MRR)。

**建议**:要么实装阈值裁剪(在 `HybridRetriever.rerank` 加 `min_score` 参数,doc §6.7 加进参数表),要么把 doc 改成"将来选项",不在参数表里 pin 死。

---

### A3. 未选素材时强制 hybrid 召回 — 与代码冲突

**位置**:doc §6.10.2 (line 1146)

**doc 承诺**(执行分支表第三行):

| 场景 | `full_inject` | seed_retrieve 行为 | MultiQuery |
|---|---|---|---|
| **未选素材**(selected 为空) | 标志忽略 | **必须走向量召回**(scope=全库),全量无意义 | 启用(3 变体) |

> **说明**:大知识库或未选素材时,用户/系统可判定不走全量,此时一定走向量召回。`full_inject` 仅在"已选素材"时有效;**未选素材时该标志自动忽略,强制向量召回全库**。

**代码实情**(`apps/api/app/infrastructure/langgraph/nodes/generate_draft.py:182`):

```python
if use_kb and topic.strip() and selected and full_inject:
    # fetch all chunks
    ...
if full_inject and chunks:
    content = f"主题:{topic}\n\n{body}"
    wrapped_content = f"<kb>\n{content}\n</kb>"  # 走全量路径
elif full_inject:
    # full_inject=True but no chunks → empty KB note
    content = f"主题:{topic}\n\n{body}"  # body 为空
    wrapped_content = f"<kb>\n{content}\n</kb>"
else:
    # full_inject=False → topic-only seed
    wrapped_content = f"主题:{topic}"
```

当 `selected=[]`(空)+ `full_inject=True`:
- `if use_kb and topic.strip() and selected and full_inject` → False(`selected` 为空)
- `chunks = []`
- `if full_inject and chunks` → False
- `elif full_inject` → True → **渲染空 `<kb>` 包裹**(主题 + 空 body)
- **不会跳到 hybrid 路径**

**风险**:**产品语义冲突**。doc 说"未选素材 → 强制 hybrid",code 说"未选素材 → 发空 KB 包裹"。e2e 测试印证的是另一个相关 case:`/v1/retrieval/search` `material_ids=[]` 走全库,是因为 hybrid_retriever 路径在 `full_inject=False` 才构造,跟 selected 空无关。

**建议**(二选一):
1. **改 code**:在 `generate_draft.py:182` 条件里加 `if not selected: full_inject = False`,强制跳到 hybrid 路径(需要 state_graph 配合)
2. **改 doc**:承认 `selected=[]` + `full_inject=True` 走"空 KB 包裹"是当前实装,把产品语义改成"用户在选素材时显式决定是否 full_inject"

推荐方案 1 — 产品语义"未选素材就该走检索"更合理,改 doc 是把现状合理化。

---

### A4. R3/R4 用例被写成"已就绪"

**位置**:doc §6.10.4 (line 1160-1162)

**doc 表述**:

| 场景 | 走什么 | 说明 |
|---|---|---|
| R3 主题检索找素材 | HybridRetriever(scope=全库或指定目录) | 从大库发现相关素材 |
| 写作中补充检索 | HybridRetriever(scope=全库或指定) | 某论点缺证据,补查 |
| R4 对话问答 | HybridRetriever | 全量不现实,必须检索 |

**代码实情**:全代码库 grep `主题检索` / `补充检索` / `对话问答` 找不到入口;只有:
- `apps/api/app/adapters/http/routes/retrieval.py` 是 standalone debug 接口
- `apps/api/scripts/eval_hybrid_retrieval.py` 是离线评估
- `apps/api/scripts/e2e_phase_c_real.py` 是 e2e 测试脚本

**风险**:**doc 把未来 Phase 写成已完成**。读者按 §6.10.4 找入口会找不到。

**建议**:在 §6.10.4 加 "🟡 本节为 R3/R4 设计,代码入口待 R3/R4 触发时实施";或把表头改成"目标架构"而非"现状"。

---

### A5. §6.2 引用不存在的文件

**位置**:doc §6.2 (line 819)

**doc 承诺**:

```python
# apps/api/app/adapters/retrieval/query_reformulator.py
class MultiQueryReformulator:
    NUM_VARIANTS = 3
    ...
```

**代码实情**:`apps/api/app/adapters/retrieval/` 下只有 7 个文件(scope_filter / dense_retriever / bm25_retriever / rrf / bge_reranker / hybrid_retriever / eval);**`query_reformulator.py` 不存在**。

`§6.9.1` 已经标了 "MultiQuery 未实现",但 §6.2 仍保留完整类定义和文件路径,**自相矛盾**。

**风险**:新人按图索骥 `from app.adapters.retrieval.query_reformulator import MultiQueryReformulator` → `ModuleNotFoundError`。

**建议**:把 §6.2 代码示例改成伪代码(去掉 import 路径),或加 "⚠️ 本节描述为未来实装,文件 `query_reformulator.py` 当前不存在,§6.9.1 列了偏差"。

---

### A6. ScopeFilter 类型错误

**位置**:doc §6.3 (line 851)

**doc 承诺**:

```python
class ScopeFilter(BaseModel):
    material_ids: list[UUID] | None = None
    ...
```

**代码实情**(`apps/api/app/adapters/retrieval/scope_filter.py:44`):

```python
@dataclass(frozen=True)
class ScopeFilter:
    material_ids: tuple[uuid.UUID, ...] | None = None
    ...
```

- doc: Pydantic `BaseModel`,字段类型 `list[UUID] | None`
- code: frozen `dataclass`,字段类型 `tuple[uuid.UUID, ...] | None`

**风险**:文档代码示例完全不能跑;Pydantic v2 + frozen dataclass 序列化/校验 API 完全不同。

**建议**:把 §6.3 代码示例对齐到实际 `scope_filter.py`(dataclass + tuple)。

---

## 2. 🟡 B 类 — 文档 / 代码有妥协但未标注

### B1. §6.9 scope 构造的妥协

**位置**:doc §6.9 (line 1080)

**doc 写**:

```python
scope = ScopeFilter(material_ids=selected_material_ids)
```

**代码实情**(`apps/api/app/infrastructure/langgraph/tools.py:226-230`):

```python
scope = ScopeFilter(
    material_ids=tuple(selected_material_ids)
    if selected_material_ids
    else None
)
```

**妥协**:空 list 转 None(产品语义正确)。doc 例子直写 `material_ids=selected_material_ids` 会让 selected=`[]` 走到 `ScopeFilter(material_ids=())`,按 `scope_filter.py` docstring 应"零行" —— **stale docstring 还在误导**(详见 D1)。

**建议**:§6.9 例子改成与 tools.py 一致的三元表达式;或加注释"selected=None 与 selected=[] 在生产路径都映射到 material_ids=None(全库)"。

---

### B2. SQL scope 注入位置不透明

**位置**:doc §6.3 (line 860-873)

**doc 写**:

```sql
SELECT chunk_id, embedding <=> :query_vec AS distance
FROM material_embeddings e
JOIN material_chunks c USING (chunk_id)
WHERE c.material_id = ANY(:material_ids)
  AND (:tags IS NULL OR c.tags @> :tags)
ORDER BY distance
LIMIT 50;
```

**代码实情**:`dense_retriever.py` 只透传 `material_ids=scope.to_material_id_list()`,**实际 SQL 在 `knowledge_repository.search_chunks_by_vector`**;doc 没说 SQL 在 repo 层。

**影响**:看 `dense_retriever.py` 找不到 SQL;但 functional 正确。

**建议**:§6.3 注明 "实装 SQL 见 `app/adapters/persistence/knowledge_repository.py::search_chunks_by_vector`";或在 §6.3 加 cross-link。

---

### B3. §6.11 评估集数量下限未强制

**位置**:doc §6.11.5 (line 1256)

**doc 承诺**:

> 1. **人工/抽检**构建评估集(写 `var/eval/<name>.json`,**≥30 样例才有统计意义**)

**代码实情**:`apps/api/app/adapters/retrieval/eval.py:307-316` 只对 `top_k<=0` 抛错,**空 examples 返全 0 metrics 不报错**(CLI 退出码 2,< 30 样例就接受)。

**建议**:要么 eval.py 加 `min_examples` 门槛,要么 doc 把 "≥30" 改成"建议而非强制"。

---

### B4. §6.11 算法行数低估

**位置**:doc §6.11.1 (line 1200)

**doc 承诺**:

> **核心算法**(~30 行)

**代码实情**:`apps/api/app/adapters/retrieval/eval.py` 总 376 行(含 docstring / dataclass / Protocol / evaluate 主函数);纯算法(`_hit_rank` + `_hit` + `_reciprocal_rank` + `_overlap_count` + evaluate 循环)~60 行。

**数量级对(不"几百行"),但 "30" 是低估**;无伤大雅。

**建议**:改成"~50 行纯算法"或直接去掉行数承诺。

---

### B5. C8 调参未真跑

**位置**:doc §8.4 (line 1449)

**doc 承诺**:

> C8. 调参:scope filter / MultiQuery 数量 / RRF k

**代码实情**:**C8 没真跑**。`recall@10 ≥ 0.80` 是 ops 待办(memory `craftink-knowledge-phase-c-done` 明示:"**未跑(留运维)**... 真数字需要 live PG + FlagEmbedding + 真实 chunk_id 评估集");`var/eval/` 下是否有真实评估集未验。

**建议**:`var/eval/` 跑一次 `eval_hybrid_retrieval.py` 出真数字后,§8.4 把 C8 标 [X]。

---

### B6. 延迟预算缺 per-stage latency

**位置**:doc §6.7 (line 962-967) + §5.2 (line 664)

**doc 承诺**:

| 阶段 | 耗时估算(CPU) | 说明 |
|---|---|---|
| query 端 bge-m3 forward(3 变体) | ~0.9s | ~300ms × 3 |
| 两路召回(dense+BM25) | ~0.1-0.2s | pgvector + 倒排,并行 |
| RRF 融合 | <10ms | 纯内存 |
| Rerank(原始 query × 50 pair) | ~5s | ⚠️ 瓶颈 |

**代码实情**:`/v1/retrieval/search` 响应只有 `elapsed_ms` 总数,没拆 dense/bm25/rerank;运维要定位瓶颈只能加 logging。

**e2e 实测**(11 materials, rerank on):whole-corpus 7142ms / single-material 5749ms / rerank 7181ms / multi-query 13428ms —— 总数对得上 ~7s 估算,但**无法验证哪一段超时**。

**建议**:`routes/retrieval.py` 加 `stats: {dense_ms, bm25_ms, rerank_ms, total_ms}` 字段,e2e 用例断言这些字段。

---

## 3. 🟢 C 类 — 文档 / 代码一致

| # | 内容 | 状态 |
|---|---|---|
| C1 | §5.2 + pyproject.toml: transformers 4.x pin(FlagEmbedding 1.4.0 + `XLMRobertaTokenizer.prepare_for_model`) | ✅ 2026-08-04 加 |
| C2 | §6.6 silent degrade 契约 + `routes/retrieval.py` `used_rerank` 从 `rerank_score is not None` 派生 | ✅ 2026-08-04 加 |
| C3 | §6.10.1 full_inject 数据模型 + migration 0029 + `ArticleTask.full_inject` | ✅ 一致 |
| C4 | §6.10.2 已选 + full_inject=True → seed_retrieve 全量 | ✅ `generate_draft.py:208` |
| C5 | §6.10.2 已选 + full_inject=False → HybridRetriever | ✅ `generate_draft.py:228` + `state_graph.py:318` |
| C6 | §6.9.1 已列 4 条偏差(MultiQuery / per-task retriever / R5 degrade / web_search) | ✅ 透明 |
| C7 | §6.11.6 smoke + integration marker(`tests/unit/test_hybrid_retrieval_e2e_smoke.py` + `tests/integration/test_hybrid_retrieval_e2e.py`) | ✅ 文件存在 |
| C8 | C1/C2/C3/C4/C5/C7 步骤实施 | ✅ 全部 |
| C9 | `tools.py` `_NO_RETRIEVER_NOTE` 文案 + 触发条件 | ✅ 一致 |
| C10 | `R10 MAX_RERANK_CANDIDATES = 512` | ✅ code + doc 一致 |

---

## 4. 🟠 D 类 — scope_filter.py docstring 与产品语义冲突

| # | 位置 | docstring 写 | 产品实际语义 | 来源 |
|---|---|---|---|---|
| D1 | `scope_filter.py:18-30` | "`material_ids=None` → **strict empty scope** — retriever must NOT silently fall back to whole-corpus search" | **实际:None → 全库**(`tools.py:229` / `routes/retrieval.py:208` / 用户澄清) | memory `craftink-knowledge-phase-c-done` 已记 |
| D2 | `scope_filter.py:28-30` | "`material_ids=()` → query returns zero rows" | 实际:`tools.py` 从不构造 `()`(空 list → None),这条路径只在 unit test 触发;**生产从未到达** | memory 同上 |
| D3 | `scope_filter.py:55-56` | 字段注释 `material_ids: tuple[...] | None = None`,与 docstring 一致 | OK,但结合 D1/D2 看,**None 的真正语义是"全库"**,字段注释应改 | 需修 |

**复述正确的产品语义**(对应 D1/D2/D3):

```python
@dataclass(frozen=True)
class ScopeFilter:
    """Immutable scope filter for hybrid retrieval.

    None on a field = "this dimension is unset" → retriever treats as
    "no filter" → falls through to whole-corpus search (intentional,
    per product clarification 2026-08-04 — "未选素材 = 全局召回" is the
    normal use case for R3/R4).

    () on a field = "this dimension set to zero matches" → retriever
    returns zero rows. Only constructed by tests; production code
    (tools.py, routes/retrieval.py) maps empty lists to None.

    The distinction is load-bearing for retriever correctness — see R2
    in the Phase C plan and the unit tests in test_scope_filter.py.
    """
```

---

## 5. 建议的下一步(按风险排)

| 优先级 | 行动 | 工作量 |
|---|---|---|
| P0 | 修 D 类 docstring stale(scope_filter.py 3 行 + 模块 docstring)— 需要确认产品语义后再写 | 5 分钟 |
| P0 | 修 A3 真改 generate_draft.py(unselected 时强制 full_inject=False)或 doc 调整 | 30 分钟 |
| P1 | A5 doc 加 ⚠️ "query_reformulator.py 当前不存在" + 改成伪代码 | 10 分钟 |
| P1 | A4 §6.10.4 表头改成"目标架构"或加"🟡 R3/R4 触发时实施" | 5 分钟 |
| P1 | A6 §6.3 ScopeFilter 代码示例对齐实际 dataclass | 5 分钟 |
| P2 | A1 / A2 doc 措辞从"实施要求"改成"建议";或在 §9.1 风险表加新行 | 10 分钟 |
| P2 | B1 §6.9 例子改成 tools.py 实际三元表达式 | 5 分钟 |
| P2 | B2 §6.3 标注 SQL 在 `knowledge_repository.py` | 2 分钟 |
| P2 | B3 eval.py 加 `min_examples` 门槛或 doc 改成"建议" | 15 分钟 |
| P3 | B5 跑 `scripts/eval_hybrid_retrieval.py` 出真数字,§8.4 把 C8 标 [X] | 1-2 小时(运维) |
| P3 | B6 routes/retrieval.py 加 per-stage latency,e2e 断言 | 30 分钟 |

---

## 6. 引用

- `docs/knowledge-base-rag-tech-selection.md` — 被审计的选型文档
- `apps/api/app/adapters/retrieval/{scope_filter,dense_retriever,bm25_retriever,rrf,bge_reranker,hybrid_retriever,eval}.py` — 7 个 retrieval 文件
- `apps/api/app/infrastructure/langgraph/{tools,state_graph,nodes/generate_draft}.py` — LangGraph 接入
- `apps/api/alembic/versions/0029_article_tasks_full_inject.py` — full_inject migration
- Memory `craftink-knowledge-phase-c-done` — Phase C 完成 + e2e 抓 SET LOCAL bind bug + rerank silent degrade 修复
- Memory `craftink-rerank-silent-degrade` — fail-soft 撒谎模式
- Memory `real-entry-e2e-testing` — 真实入口测必要性 + harness 坑
- Memory `direct-import-must-be-pinned` — pyproject.toml 显式 dep 教训
- Memory `pyproject-restart-required` — uvicorn --reload 限制 + 重启标准动作
- `apps/api/scripts/e2e_phase_c_real.py` — e2e 真实入口测试脚本(6/6 PASS)

---

## 附录 A — 三件套(本次审查本身)

| 项 | 状态 |
|---|---|
| **完成** | 通读 7 个 retrieval 文件 + tools/state_graph/generate_draft/migration 0029/ArticleTask + doc §5.2/§6.1-6.11/§8.4/§9.1 + memory。产出 19 项差异(A6 / B6 / C10 / D3),按严重度分级 + 给出 P0-P3 修复建议 |
| **测试结果** | 无新测试 — 纯文档审查,不涉及代码行为变更 |
| **偏差** | 审查覆盖面:retrieval 完整栈 + full_inject 分流 + eval;**未覆盖**:§6.7 延迟预算数字逐阶段实测(只有 e2e 总耗时)、§7.1 Memory(非 Phase C 重点)、§4.3.4 BM25 schema 实装(已通过 B 阶段,没单独验)、UI(§6.10.3 开关在 web 侧,不在 api) |