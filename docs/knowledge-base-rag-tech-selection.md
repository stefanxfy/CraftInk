# CraftInk 知识库 RAG 技术选型

> 本文档决定 CraftInk 知识库(分片 / 向量化 / 推理服务 / 检索)的全部技术选型。所有选择均为**最终决定**,不再保留"两种都可以"的余地。
>
> 配套阅读:[architecture.md](architecture.md) · [requirements.md](requirements.md)(中文需求文档) · [specs/001-craftink-mvp/data-model.md](../specs/001-craftink-mvp/data-model.md)

---

## 1. 背景与范围

### 1.1 四个未来需求

以下四个需求决定了本文档的技术选择,任一改变都需要重新评审:

| # | 需求 | 对技术栈的硬约束 |
|---|---|---|
| **R1** | 文章生成过程中,自动提取长期记忆 | 需要可检索的结构化存储 + 写入提取 LLM 流程 |
| **R2** | 用户上传大文件/大项目源码(单素材可达 GB 级) | 必须按 scope 检索,**不能**任务创建时全量加载 |
| **R3** | 主题 → 检索知识库(可指定素材范围)+ 网页 → 生成大纲 → 人工审核 → 返工 → 写作(写作过程持续检索) | 需要 LangGraph 多步状态机 + scope-aware 检索 + 人机协作 |
| **R4** | 基于知识库的循环问答学习,再把聊天记录生成文章笔记 | 需要对话式 query reformulation + 复用 R3 的下游状态机 |

### 1.2 文档范围

**决定**:

- 分片策略与依赖库
- 向量化模型、维度、稀疏向量存储
- 推理服务部署形态
- 检索召回/融合/重排各层技术与参数
- 配套能力(Memory、多格式导入)

**不决定**(已存在或属于其它工作流):

- LLM 推理服务(继续走 `ProviderAdapter` + 商业 API,见 [architecture.md §3.3](architecture.md))
- Web 搜索 tool 实现(已落地,见 memory `craftink-web-search-done` 2026-07-27)
- 段落级引用模型(已退役,见 migration 0007)
- 知识库 UI/前端组件

### 1.3 阅读对象

- 后端工程师(实施各 Phase)
- 数据库工程师(写 migration)
- 数据/算法工程师(检索评估、调参)
- SRE(部署推理服务)

---

## 2. 决策摘要

### 2.1 完整技术栈一览

| 层 | 技术 | License | 备注 |
|---|---|---|---|
| **Markdown/文本分片** | 自写 `MarkdownParser` 升级 + **bge-m3 tokenizer** | Apache 2.0 | 沿用现有 adapter,token 估算用 bge-m3 tokenizer、加 overlap |
| **代码分片** | **tree-sitter** + 各语言独立 grammar 包 | MIT | 按函数/类/方法切分,带符号元数据(不用过时的 tree-sitter-languages,见 §3.3) |
| **多格式文档(PDF/DOCX/PPTX/XLSX)** | **MarkItDown** | MIT | 输出 Markdown,直接喂入 `MarkdownParser` |
| **中文分词 / 句子边界** | **jieba** | MIT | 同时供 BM25 和 overlap 使用 |
| **Embedding 模型** | **BAAI/bge-m3** (1024 维) | MIT | 只用 dense 输出(sparse 不采用,见 §4.3);colbert 不启用 |
| **Reranker 模型** | **BAAI/bge-reranker-v2-m3** | MIT | cross-encoder |
| **Embedding 推理服务** | **FlagEmbedding** in-process + CPU 量化(INT8) | Apache 2.0 | worker 启动时加载,`worker_init` hook |
| **Reranker 推理服务** | **FlagEmbedding FlagReranker** in-process | Apache 2.0 | 与 Embedding 共用 worker 进程;一个库搞定 emb+rerank(§5.1.1) |
| **向量数据库** | **pgvector** `Vector(1024)` + HNSW | PostgreSQL | 维度从 256 升级到 1024,走 migration 0004 同款流程 |
| **bge-m3 sparse 存储** | **不采用**(dense + BM25 两路足够,见 §4.3) | — | 砍掉,保留决策记录 |
| **BM25 存储** | **PostgreSQL 物化表** + 增量更新 | PostgreSQL | 新 chunk 写入时事务内同步更新 |
| **Query Reformulation** | 现有 LLM(走 `ProviderAdapter`)+ MultiQuery(3 个变体,仅向量召回路径) | — | 不引入新 LLM |
| **多路召回融合** | **RRF** (Reciprocal Rank Fusion, k=60) | — | 纯算法,~30 行 |
| **粗排召回数** | Top-50(每路),RRF 后取 Top-50 进 rerank | — | — |
| **精排输出数** | Top-10 | — | — |
| **RAG 框架** | **不引入全栈**;仅 import LlamaIndex evaluation 子模块(§6.11) | — | 自写 retrieval layer;evaluation 用现成工具 |
| **LLM 推理** | 不变,商业 API(Anthropic / OpenAI / 国产) | — | 不在本文档范围 |
| **长期记忆存储** | 新表 `MemoryORM`(沿用现有 schema) | — | schema 见 §7.1 |

### 2.2 不选/退役项(明确排除)

| 不选 | 原因 |
|---|---|
| **HashBasedEmbedder** | 仅 256 维字符 trigram,非语义模型,直接删除 |
| **pg_trgm.similarity** | 对中文基本失效(CJK 无空格,trigram 切不到词边界),改用 jieba BM25 |
| **`len(text)//4` token 估算** | 中英估算误差 2-4 倍,改 **bge-m3 tokenizer**(chunk)+ **o200k_base**(LLM 注入,实测对 GLM 中文 +27-40%) |
| **LlamaIndex / Haystack / RAGFlow(全栈)** | retriever/index/queryengine 抽象与 LangGraph + clean architecture 冲突;自写 retrieval layer。**例外:LlamaIndex 的 evaluation 子模块可用**(仅算指标/生成评估集,不引框架抽象,见 §6.11) |
| **LangChain RecursiveCharacterTextSplitter / MarkdownHeaderTextSplitter** | 当前 `MarkdownParser` 已具备等价能力,引入会增加依赖 |
| **ParadeDB sparsevec** | AGPL-3.0 商用传染风险;倒排表已足够 |
| **sentence-transformers 作主 embedding** | 官方适配不如 FlagEmbedding(bge-m3 是 BAAI 模型,FlagEmbedding 是 BAAI 官方库);且不支持 sparse 升级零迁移。权衡见 §5.1.1 |
| **TEI sidecar 起步** | 当前规模不需要;后续扩到百万级 chunk 再迁移 |
| **colbert 多向量输出** | 第一阶段不启用,索引体积 10-50 倍,投入产出比低 |
| **自训 tokenizer** | 你用商业 LLM,tokenizer 必须与 API 端对齐 |

### 2.3 与现有架构的对接点

| 现有 | 本次新增/改动 |
|---|---|
| `apps/api/app/adapters/knowledge/markdown_parser.py` | token 估算换 bge-m3 tokenizer,加 overlap 窗口 |
| `apps/api/app/adapters/knowledge/project_parser.py` | 文件级包装改为 tree-sitter 函数级切分 |
| `apps/api/app/adapters/knowledge/embedding_service.py` | `HashBasedEmbedder` 删除,新增 `BgeM3Embedder` + `BgeReranker` |
| `apps/api/app/infrastructure/db/models.py` | `MaterialEmbeddingORM.embedding` 改 `Vector(1024)`;新增 `MemoryORM`、`BM25TermORM`(物化表);(SparseLexicalORM 本阶段不建,见 §4.3) |
| `apps/api/alembic/versions/` | 新增 0025~0028 系列 migration |
| `apps/api/app/worker/` | `worker_init` hook 加载模型 |
| `apps/api/app/infrastructure/langgraph/tools.py` | `_make_retrieval_runner` 定位为**补充检索工具**(不替代 seed_retrieve) |
| `apps/api/app/domain/`(ArticleTask) | 新增 `full_inject: bool` 标志,用户选是否全量注入(见 §6.10) |

---

## 3. 分片(Chunking)

### 3.1 设计目标

| 目标 | 度量 |
|---|---|
| Token 估算准确 | **分层**:chunk 切分用 bge-m3 tokenizer(对 embedding 准);LLM 注入用 provider tokenizer(GPT/Claude/GLM 各家,见 §3.2.1) |
| 中文友好 | 句子边界正确,overlap 不切断词 |
| 代码函数级粒度 | 树形结构完整,可按符号查 |
| 多格式入口统一 | 所有 adapter 归一到 Markdown 文本 |
| chunk 大小可控 | 默认 512 token,可在 256-1024 范围调 |

### 3.2 选型:Markdown/文本分片

**沿用现有 `MarkdownParser`,做三项升级**:

1. **token 估算**:`len(text)//4` → **bge-m3 tokenizer**(见下)
2. **overlap 窗口**:新增 `chunk_overlap=80`(可配),相邻 chunk 末尾 80 token 拼接到下一个 chunk 头部
3. **中文句子边界**:overlap 切分时使用 `jieba.posseg` 找最近的句号/问号位置作为切点

**为什么不替换为 LangChain 的 splitters**:
- 现有 `MarkdownParser` 已实现 H1/H2 + 段聚合 + token 阈值 flush,与 `MarkdownHeaderTextSplitter + RecursiveCharacterTextSplitter` 组合等价;
- 引入 LangChain splitter 会带 `langchain-text-splitters` 依赖,但业务逻辑不变;
- 不替换 = 零风险,只替换 token 估算 + 加 overlap 是低风险改造。

**具体参数**:

```python
class MarkdownParser:
    # chunk 切分用 bge-m3 的 tokenizer(XLM-RoBERTa sentencepiece)
    # 理由:chunk 的归宿是被 bge-m3 embedding,用它自己的 token 化才准
    # 512 是 bge-m3 token(bge-m3 上限 8192,512 是合理语义粒度)
    _TOKENIZER = AutoTokenizer.from_pretrained('BAAI/bge-m3')  # 轻量 ~5MB,不需 GPU
    _MAX_TOKENS = 512           # chunk 上限(bge-m3 token)
    _MIN_TOKENS = 64            # chunk 下限,过小则合并到相邻
    _OVERLAP_TOKENS = 80        # 相邻 chunk overlap(bge-m3 token)
    _SENTENCE_OVERLAP = True    # overlap 在句号/问号处切

    def _token_count(self, text: str) -> int:
        return len(self._TOKENIZER(text, add_special_tokens=False)['input_ids'])
```

> **⚠️ chunk 切分为什么用 bge-m3 tokenizer 而非 tiktoken(审查修订)**:
> v1.0 用 tiktoken cl100k_base(OpenAI GPT-4 的 tokenizer)切 chunk,对 bge-m3 不准——cl100k 与 bge-m3 的 XLM-RoBERTa token 化方式不同,同段文本 token 数有偏差。**chunk 的归宿是被 bge-m3 embedding**,所以:
> - chunk 的 token 数必须用 **bge-m3 自己的 tokenizer** 衡量,才能保证不超 bge-m3 的 8192 上限、语义粒度对 embedding 模型合理;
> - **这与用哪家 LLM(GLM/GPT/Claude)无关**——chunk 不直接进 LLM,先进 embedding;
> - `material_chunks.token_count` 字段存的是 **bge-m3 token 数**,与 LLM 计费 token 是两回事(见 §3.2.1);
> - LLM 注入时的 token 预算,用 §3.2.1 的按 provider tokenizer 单独算,不用 bge-m3 token。

### 3.2.1 LLM 注入 token 预算:复用 agent_core 的 o200k_base 方案

> chunk 进 LLM 时(多个 chunk 拼成 `<kb>` block),要算对 LLM 的 token 占用。**直接复用 agent_core 的 `SimpleTokenCounter` 模式**(已用 GLM-4 实测校准,见下),不重新设计多 provider counter。

**为什么用 o200k_base(而非 cl100k / GLM 专属 tokenizer)**:

agent_core 实测校准(2026-06-18,glm-4-flash delta method,对比 API 返回的 `prompt_tokens`):

| tokenizer | GLM-4 中文偏差 | GLM-4 英文偏差 |
|---|---|---|
| 启发式字符估算 | +236%~+300% | — |
| **tiktoken `o200k_base`** | **+27%~+40%(偏保守)** | **<5%** |

结论:**o200k_base(GPT-4o 的 tokenizer)对 GLM-4 高度一致**,一个 tokenizer 通吃 GPT + GLM。不需要为 GLM 单独加载 chatglm tokenizer(开源 tokenizer 与商业 API 旗舰版一致性反而更不可控)。

```python
# 复用 agent_core 的 SimpleTokenCounter(context/tokenizer.py)
class SimpleTokenCounter:
    # 主路径:tiktoken o200k_base(实测对 GLM-4 中文 +27-40%,英文 <5%)
    # 回退:5 类字符启发式(中 0.45 / 英 0.22 / 代码 0.33 / 数字 0.45 / 其他 0.22,实测校准)
    # 消息开销:5 tokens/role(实测 prompt_tokens - tiktoken content = 5)
    def count(self, text) -> int: ...
    def count_messages(self, msgs) -> int: ...  # 含 role 开销
```

**更准的增量估算**(agent_core ContextBudgetManager 模式):
- 用上次 API 返回的 `usage.input_tokens` 作**基准**(权威数字);
- 只对**新增消息**用 SimpleTokenCounter 估算(O(ΔN),比每次全量算省且准);
- 压缩/session 切换后基准失效,降级全量估算。

**各 provider 的处理**:

| Provider | tokenizer | 精度 |
|---|---|---|
| **GPT** | tiktoken o200k_base | ✅ 官方,准 |
| **GLM** | tiktoken o200k_base | ✅ 实测中文 +27-40%(偏保守,留余量即可),英文 <5% |
| Claude | o200k_base 近似 / 或 anthropic count_tokens | △ 未实测,留余量 |

> **修正(对比 v1.2)**:v1.2 用 cl100k_base 且设计了 GPT/Claude/GLM 三个 counter。**改为 o200k_base 一个 tokenizer 通吃 GPT+GLM**(agent_core 实测验证),删掉 GLM 专属 tokenizer(chatglm tokenizer 与商业 API 一致性不可控,反而不如 o200k_base 实测可靠)。Claude 未实测,留余量兜底。

**事后核对 / 计费**:以 API 返回的 `usage.prompt_tokens` 为准(服务端算,绝对准),写入 `UsageMetric`(项目已有);本地估算只用于事前预算,不做精确计费。

### 3.3 选型:代码分片

**全部代码切分由 tree-sitter 处理**,**不再用 `ProjectParser` 的"文件级 Markdown 包装"**。

**`tree-sitter` 解析策略**:

- 按语言加载对应 grammar(`python` / `typescript` / `tsx` / `javascript` / `go` / `rust` / `java` / `c` / `cpp` / `bash` / `sql` 等);
- **依赖选择(审查修订)**:⚠️ `tree-sitter-languages` 包在 tree-sitter 0.22+ 后维护滞后、与新版 Python binding API 不兼容。改用 **各语言独立 grammar 包**(`tree-sitter-python` / `tree-sitter-typescript` 等)或 **`tree_sitter_language_pack`**(社区维护的全语言集合);
- AST 节点遍历,对每种语言取(⚠️ 以下 node 类型名因 grammar 版本而异,**实施时必须以实际 AST / `query.scm` 验证为准,不锁死本列表**):
  - Python:`function_definition` / `class_definition`
  - TypeScript / TSX:`function_declaration` / `arrow_function` / `class_declaration` / `method_definition`
  - JavaScript:同上
  - Go:`function_declaration` / `method_declaration`
  - Rust:`function_item` / `impl_item`
  - Java / C / C++:`function_definition` / `class_declaration`
  - SQL:`create_statement`
- 每个函数/类作为一个 chunk,**软上限 512 token**,超过则按行截断并标 `truncated=True`;
- 每个 chunk 必须带元数据:`file_path / language / symbol_name / symbol_kind / start_line / end_line / parent_symbol`。

**为什么不直接用代码专用 embedder**(如 `jina-code`):
- bge-m3 在代码检索上表现已可用(MTEB Code 任务 60+);
- 引入额外 embedder 意味着双重推理(代码也跑 bge-m3),维护成本翻倍;
- 第一阶段不引入,评估不达标时再叠加。

### 3.4 选型:多格式文档

**MarkItDown**(微软,MIT)作为第四个 adapter:

```python
# app/adapters/knowledge/markitdown_parser.py
from markitdown import MarkItDown

class MarkitdownParser:
    def parse(self, file_bytes: bytes, file_ext: str) -> str:
        md = MarkItDown()
        result = md.convert(file_bytes, file_extension=file_ext)
        return result.text_content  # 已经是 Markdown
```

- 支持:`pdf` / `docx` / `pptx` / `xlsx` / `html` / `csv` / `json` / `xml` / `zip`(后两个再走 ProjectParser);
- 输出 Markdown,直接喂入现有 `MarkdownParser.parse`,**零管道改动**;
- 处理失败时 fallback 到 `import_error`,与现有 adapter 行为一致。

### 3.5 选型:中文分词

**jieba**(MIT)用于:

- BM25 索引构建(tokenization);
- MarkdownParser overlap 切分时的句子边界判定;
- MarkItDown 输出里残留中文段落的预处理(去停用词)。

```python
import jieba
# 初始化:加载自定义词典
jieba.load_userdict("path/to/craftInk_terms.txt")  # 项目术语词典,后续可扩展
# 停用词表(可加载哈工大 / 百度停用词表)
```

**词表设计**:`jieba BM25` 用一张 `word_dictionary` 词 ID 字典(见 §4.3.4)。第一阶段不做 bge-m3 sparse(§4.3),故词表仅供 BM25。

### 3.6 数据流:导入阶段

```
用户上传文件
    │
    ▼
ContentTypeRouter
    │
    ├─ .md                  ─→ MarkdownParser ────────────┐
    ├─ URL                  ─→ WebFetcher → MarkdownParser ┤
    ├─ .zip / .tar.gz       ─→ ZipSafetyGuard → ProjectParser → MarkdownParser
    ├─ .pdf/.docx/.pptx/... ─→ MarkitdownParser → MarkdownParser
    ├─ .py/.ts/.tsx/.go/... ─→ (新增 TreeSitterParser,不走 MarkdownParser,直写 chunk)
    └─ 其它                 ─→ import_error
                                                │
                                                ▼
                                       ChunkList (token_count, content_md, metadata)
                                                │
                                                ▼
                                  事务:bge-m3 embed(只用 dense)+ BM25 写物化表
                                                │
                                                ▼
                                  MaterialEmbeddingORM (dense, 1024 维)
                                  BM25TermORM        (BM25 物化, 每词一行)
                                  (sparse 倒排表本阶段不建,见 §4.3)
```

### 3.7 Schema 增量

```sql
-- material_chunks 表新增元数据列(可选)
ALTER TABLE material_chunks ADD COLUMN metadata JSONB DEFAULT '{}';
-- 现有字段保持:content_md / token_count / ordinal / material_id
```

`metadata` 存语言、符号名、文件路径、起止行号等,代码 chunk 必填,文本 chunk 留空。

---

## 4. 向量化(Embedding)

### 4.1 模型选型

**确定使用 BAAI/bge-m3**,**维度 1024**。

| 维度 | 选择 | 理由 |
|---|---|---|
| 模型 | bge-m3 | 100+ 语言含中文,MTEB 中文 SOTA(可输出 dense+sparse+colbert 三路) |
| 维度 | 1024 | bge-m3 原生输出;与你现有的 256 维不兼容,需 migration |
| 输出 | **只用 dense** | sparse 不采用(与 BM25 重叠,见 §4.3);colbert 不启用(索引体积 10-50 倍) |
| 归一化 | 启用(`normalize_embeddings=True`) | cosine = dot product,可直接用 pgvector cosine_distance |
| 量化 | 推理时 INT8(只在 CPU 推理时) | 内存减半,精度损失 < 1% |

**License**:MIT,可商用。

**bge-m3 三路输出说明**(模型能力;craftInk 第一阶段只用 dense):

| 输出 | 维度 | 用途 | 是否采用 |
|---|---|---|---|
| dense | 1024 | 语义相似度召回 | ✅ 采用,存 `MaterialEmbeddingORM.embedding` (`Vector(1024)`) |
| sparse | 词表大小,每 chunk 约 50-200 个非零 | 字面 / 关键词召回 | ❌ **不采用**(与 jieba BM25 重叠,见 §4.3) |
| colbert | 1024 × token 数 | 细粒度 token 相似度 | ❌ 不启用(索引体积 10-50 倍) |

### 4.2 替换 HashBasedEmbedder

**直接删除 `HashBasedEmbedder`**:

- 不保留向后兼容(用户已确认);
- `EmbeddingService.set_default()` 仍作为 seam,默认注入 `BgeM3Embedder`;
- `EmbeddingService` 接口不变(`embed(texts: list[str]) -> Embeddings`),只换实现。

```python
# app/adapters/knowledge/embedding_service.py 改造后
class EmbeddingService:
    _default: EmbedderProtocol = None  # 由 worker_init 注入

    @classmethod
    def set_default(cls, embedder: EmbedderProtocol) -> None: ...
    @classmethod
    def default(cls) -> EmbedderProtocol: ...

    def embed(self, texts: list[str]) -> EmbeddingResult: ...

@dataclass
class EmbeddingResult:
    dense: list[list[float]]            # 1024 维
    # sparse 字段预留(默认 None),未来启用 sparse 路时填充,见 §4.3.3
    lexical_weights: list[dict[int, float]] | None = None
```

> **⚠️ 维度强校验断言(借鉴 agent_core,防灾难)**
> bge-m3 输出 1024 维。若代码 bug / 模型切换 / 量化异常导致维度漂移,pgvector 写入会报错但可能晚发现。**在两处加硬断言**:
> - **模型层**(`BgeM3Embedder.embed` 后):`assert len(vec) == self.dimension == 1024`,不匹配 raise `EmbeddingError`;
> - **写入前**(`persist_chunks_v1024` 内,INSERT 前):再次校验每条 embedding 维度 == 列声明维度,不匹配拒绝整批写入。
>
> 这能防止"256 维向量被塞进 1024 列"或"换模型后旧代码写出错误维度"的静默损坏。agent_core 的 `ChromaVectorStore._validate_embedding_dim` 已验证此模式有效。

### 4.3 稀疏检索路:bge-m3 sparse 不采用,jieba BM25 实施

> **决策(2026-08-02):第一阶段不采用 bge-m3 sparse 检索路,只用 dense + jieba BM25 两路召回。** 原因与升级路径记录如下,避免日后重复讨论。

#### 4.3.1 为什么不采用 bge-m3 sparse(决策记录)

**bge-m3 sparse 是什么**:bge-m3 模型可同时输出 dense(语义)+ sparse(学习版 BM25,词项权重)+ colbert 三路。v1.0 方案曾设计 dense+sparse+jieba BM25 三路召回。

**砍掉 sparse 路(改为 dense+BM25 两路)的原因**:

1. **sparse 与 jieba BM25 职责重叠**——两者都是"按词找 chunk"的关键词召回(一个是神经网络学的权重,一个是 TF-IDF 公式),召回结果高度重叠。sparse 相对 BM25 的唯一边际优势是"训练学到的语义近义词关联",但这种语义关联 **dense 已经做得更全更好**。sparse 处在"论语义不如 dense、论字面和 BM25 重叠"的尴尬窄带。
2. **query 端 forward 成本实在**——sparse 召回需要 query 端跑一次 bge-m3 forward 才能得到 query 的 sparse 向量(§4.5),每次检索额外 ~300ms;而 jieba BM25 的 query 端是纯字符串分词,零模型成本。
3. **倒排表存储与维护负担**——sparse 倒排表每 chunk ~150 行,10 万 chunk = 1500 万行;还要与 BM25 共用 word_dictionary、用 source 前缀路由,维护复杂度高。
4. **reranker 抹平召回差异**——有 bge-reranker 精排兜底,召回阶段 dense vs sparse 的排序差异会被进一步压缩,sparse 的边际收益更小。

**不影响的决策**:
- **bge-m3 选型不变**——它 dense 仍是中文 SOTA,加载时只取 dense 即可(FlagEmbedding `return_dense=True, return_sparse=False`),砍 sparse 不影响模型选择;
- **HashBasedEmbedder 仍删除**——bge-m3 dense 替代;
- **不删 colbert 决策**——colbert 本就第一阶段不启用,与 sparse 无关。

#### 4.3.2 何时再加回 sparse(触发条件)

不是永远不要,是**现在不要**。出现以下任一情况,再评估启用:

1. **典型 bad case**:dense + BM25 都漏召回了某个本该命中的 chunk,且确认该 chunk 靠 sparse 能召回;
2. **评估不达标**:Phase C 评估脚本显示 dense+BM25 的 recall@10 < 目标,且调参(dense 召回数、BM25 权重、reranker)无效;
3. **内容特征**:知识库出现大量"dense 语义近但字面完全不同"的术语,且 jieba BM25 接不住。

#### 4.3.3 如何加回 sparse(升级路径,受控非重构)

到时再加,是一次受控升级:

1. 导入时 bge-m3 取 dense + sparse(同一次 forward,sparse 边际成本≈0);
2. 加 `sparse_lexical` 倒排表(见 git 历史 v1.2 的 sparse_lexical schema,本仓库现版本已不在此保留);
3. query 端启用 sparse forward;
4. 检索从两路升三路,RRF 融合。

**预留**:`EmbeddingResult` 数据结构(§4.2)保留 `lexical_weights` 可选字段(默认 None),未来启用时无需改接口。

#### 4.3.4 BM25 倒排索引 schema(实施)

> **存储原则(借鉴 agent_core):向量表只存向量,文档/业务字段分离**
> `material_embeddings` 表**只存** `(chunk_id, embedding, model_name)`,**绝不存** `content_md` / 标题 / 元数据。文档内容在 `material_chunks`,元数据在 `material_chunks.metadata`。
>
> 理由:① 向量表是"索引",职责单一;② 检索时向量表只返回 `chunk_id` + `distance`,详情回 `material_chunks` JOIN 读;③ 维度变更时只需重建向量列。**审查时拒绝任何往 `material_embeddings` 加 `content` / `metadata` 列的 PR。**

```sql
-- 词字典(jieba BM25 用)
CREATE TABLE word_dictionary (
    word_id   BIGSERIAL PRIMARY KEY,
    word_text TEXT NOT NULL UNIQUE,
    df        INTEGER NOT NULL DEFAULT 0,  -- 文档频率,BM25 IDF 用
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- jieba BM25 物化表
CREATE TABLE bm25_terms (
    word_id   BIGINT NOT NULL REFERENCES word_dictionary(word_id) ON DELETE CASCADE,
    chunk_id  UUID   NOT NULL REFERENCES material_chunks(chunk_id) ON DELETE CASCADE,
    tf        INTEGER NOT NULL,          -- term frequency in chunk
    PRIMARY KEY (word_id, chunk_id)
);

CREATE INDEX idx_bm25_word       ON bm25_terms     (word_id);
CREATE INDEX idx_bm25_chunk      ON bm25_terms     (chunk_id);
CREATE INDEX idx_word_dict_text  ON word_dictionary (word_text);
```

#### 4.3.5 word_dictionary.df 维护与停用词

> **⚠️ BM25 的 IDF 依赖 `df`(出现该词的 chunk 数),必须随 chunk 增删同步更新。**

| 操作 | df 维护 |
|---|---|
| 新增 chunk 含词 W | `df(W) += 1`(若 W 首次出现,INSERT word_dictionary 行 df=1) |
| 删除 chunk 含词 W | `df(W) -= 1`(若归 0,可保留行 df=0 或删除) |
| 重新导入(§4.4.2) | 整体重算 df(全删后重建最简) |

实现:用 PG 触发器,或在 `persist_chunks` / `delete_chunks` 应用层事务内显式 `UPDATE word_dictionary SET df = df ± 1`。**不要懒计算**(查询时 COUNT 会全表扫)。

**停用词 / 低频词**:
- jieba 初始化时加载停用词表(哈工大 / 百度),BM25 建索引前过滤;
- `df=1` 的极低频词:BM25 的 IDF 会极大(`log(N/1)`),反而拉高噪声——查询时设 IDF 上限或直接过滤 `df < 2` 的词。

### 4.4 维度变更 + 全量重切分 migration

> **⚠️ 审查修订(P1 + P5)**:原方案的 `TRUNCATE material_embeddings` + `re-embed` 有两个致命问题:
> 1. **只 re-embed 不 re-chunk 是无效的**——Phase A 把 chunk_size 从 800 改 512、加 overlap、代码改 tree-sitter 函数级,**旧 chunk 的 `content_md` 边界已全部失效**。对失效的旧 content 重新算向量毫无意义。维度迁移与 chunking 变更**必须原子执行**:删旧 chunk → 用新分片策略重新解析素材 → 新维度嵌入。
> 2. **TRUNCATE 造成服务不可用窗口**——re-embed 是后台任务,CPU 上几万 chunk 可能跑数小时,期间检索质量为零。原 §9.1 又写"双写",自相矛盾。
>
> 统一为**双列过渡 + 全量 re-import** 方案,消除不可用窗口与矛盾。

#### 4.4.1 双列过渡(消除不可用窗口)

migration 不再 TRUNCATE,而是新增并行列,后台填满后原子切流:

```python
# apps/api/alembic/versions/0026_embed_1024.py
def upgrade():
    # 1. 新增 1024 维列(旧 256 列保留,双写期共存)
    op.execute("ALTER TABLE material_embeddings ADD COLUMN embedding_v1024 vector(1024)")
    # 2. 新建 BM25 倒排表(§4.3.4 schema;sparse_lexical 本阶段不建)
    op.create_table("word_dictionary", ...)
    op.create_table("bm25_terms", ...)
    # 注意:HNSW 索引在 re-import 填满数据后再建(空表建索引无意义)

def downgrade():
    op.drop_table("bm25_terms")
    op.drop_table("word_dictionary")
    op.execute("ALTER TABLE material_embeddings DROP COLUMN embedding_v1024")
```

#### 4.4.2 全量 re-import(原子执行 re-chunk + re-embed)

> 关键认知:**不能对旧 chunk re-embed**,必须用新分片策略**重新解析全部素材**。旧 chunk 因为边界已变(800→512+overlap、代码函数级),content 已无效。

```python
# apps/api/app/worker/tasks/reimport_all.py
@celery_app.task(name="reimport_all_materials")
def reimport_all_materials():
    """全量重新导入:用新分片策略重新解析素材 + 新维度嵌入 + 写倒排表
    分批处理,失败素材写入失败表,可断点续跑"""
    for material in repo.iter_all_materials(batch=100):
        try:
            # 1. 删该素材旧 chunk + 旧 embedding + 旧 BM25 行(cascade)
            repo.delete_chunks(material.id)
            # 2. 用新 MarkdownParser/TreeSitterParser 重新分片
            chunks = new_parser.parse(material.source_content, material.id)
            # 3. bge-m3 嵌入(只用 dense;sparse 不取,见 §4.3)
            result = embedder.embed([c.content_md for c in chunks])
            # 4. 写新列 embedding_v1024 + bm25_terms
            repo.persist_chunks_v1024(material.id, chunks, result)
        except Exception:
            repo.mark_reimport_failed(material.id)
```

#### 4.4.3 切流与清理

re-import 完成后原子切流:

```python
# apps/api/alembic/versions/0027_embed_1024_cutover.py
def upgrade():
    # 1. 验证 embedding_v1024 已填满(无 NULL,行数 = 旧列行数)
    # 2. 重建 HNSW 索引指向新列
    op.execute("CREATE INDEX ix_material_embeddings_hnsw_v1024 "
               "ON material_embeddings USING hnsw (embedding_v1024 vector_cosine_ops) "
               "WITH (m = 16, ef_construction = 64)")
    # 3. 删旧列 + 旧索引
    op.execute("DROP INDEX IF EXISTS ix_material_embeddings_hnsw")
    op.execute("ALTER TABLE material_embeddings DROP COLUMN embedding")
    # 4. (实现取舍 2026-08-03)0027 实际**保留** ``embedding_v1024`` 列名,
    #    不执行 RENAME。应用层(ORM ``models.py``、``search_chunks_by_vector``、
    #    ``_persist_embedding``)已统一读写 ``embedding_v1024``;RENAME 反而要
    #    同步改多处代码且风险更大。功能完全等价:旧 256 列已删、HNSW 已指向
    #    新列。如未来需对齐"无版本后缀"列名,可在维护窗口补 RENAME + 应用层 sed。
```

**feature flag 控制**:re-import 期间,`EMBEDDING_VERSION=v1024` flag 控制读取目标;旧列未删前可随时回滚。

#### 4.4.4 迁移耗时预估(待实测)

| 规模 | bge-m3 CPU INT8 估算 | 备注 |
|---|---|---|
| 1 万 chunk | **~8.8 分钟** | batch=32,CPU ~53ms/chunk(fp32,~19 chunks/s,2026-08-03 B0 实测,见 §5.1) |
| 10 万 chunk | ~2.5-5 小时 | 后台 Celery,可断点续跑 |
| GB 级项目源码(R2) | 单素材可能数十万 chunk | 需流式分片,不可阻塞 |

> ⚠️ 上述耗时基于 §5.1 的 CPU 推理估算,**该估算待 Phase B 实测校准**(见 §5.1 注意事项)。

### 4.5 检索时用 bge-m3 的具体形态(两路:dense + BM25)

> **审查修订(P3)+ sparse 砍除**:第一阶段 dense + jieba BM25 两路召回。
>
> **query 端编码成本**:dense 召回需对 query 跑一次 bge-m3 forward 得到 1024 维向量(BM25 召回的 query 端是 jieba 纯字符串分词,零模型成本)。
> - 若 MultiQuery 展开 3 个变体,**3 次 bge-m3 forward**;
> - CPU 上单次 query forward ~300ms,3 变体 ~0.9s。
>
> 这部分延迟纳入 §6.7 的端到端延迟预算。

| 路 | query 端输入 | 是否需 forward | 输出 | 用途 |
|---|---|---|---|---|
| **dense 召回** | query embedding (1024 维) | **是**(1 次 forward) | `MaterialEmbeddingORM.embedding.cosine_distance` 升序 Top-50 | 语义匹配 |
| **BM25 召回** | query words(jieba 切) | **否**(纯字符串) | `BM25TermORM` 按 IDF + TF 算 BM25 分数 Top-50 | 中文关键词 / 字面匹配 |
| ~~sparse 召回~~ | ~~query lexical weights~~ | — | ~~`SparseLexicalORM`~~ | ❌ 不采用(与 BM25 重叠,见 §4.3) |

两路召回后 RRF 融合 → Top-50 → bge-reranker 重排 → Top-10。

> **未来启用 sparse 时**(§4.3.2 触发):query 端需额外跑 sparse forward(与 dense 可合并为一次 FlagEmbedding encode),召回升级为三路。

---

## 5. 推理服务

### 5.1 Embedding 推理:FlagEmbedding in-process

#### 5.1.1 选型权衡:FlagEmbedding vs sentence-transformers

bge-m3 / bge-reranker 都是 BAAI 的模型,加载库有两个候选。**最终选 FlagEmbedding**(BAAI 官方库)。

| 维度 | FlagEmbedding(选) | sentence-transformers |
|---|---|---|
| **BGE-M3 官方适配** | ✅ BAAI 官方库,模型与库同源,适配最优 | △ 通用框架,靠 `config_sentence_transformers.json` + `1_Pooling` 模拟 |
| **dense pooling 是否符合训练设定** | ✅ 官方实现,训练时 pooling 设定 | △ 模拟实现,可能有微差(实测接近但不保证) |
| **长文本(8192)tokenize / 截断** | ✅ 与训练一致 | △ ST 的处理未必一致 |
| sparse / colbert 输出 | ✅ 官方正确实现 | ❌ |
| reranker | ✅ `FlagReranker` | ✅ `CrossEncoder` |
| **一个库搞定 embedding + reranker** | ✅ | ✅ |
| **为 sparse 升级预留**(§4.3.3) | ✅ **零迁移**(`return_sparse=True`) | ❌ 启用 sparse 要换库 |
| 通用性(换非 BGE 模型) | ❌ 只 BGE 系列 | ✅ 几百种模型 |
| 与 agent_core 一致 | ❌ agent_core 用 ST | ✅ |

**选 FlagEmbedding 的决定性理由**:

1. **官方库 + 官方模型 = 适配最优、质量最稳**——dense 的 pooling、长文本 tokenize、sparse/colbert 的输出格式,FlagEmbedding 都是 BGE 训练时的设定本身;sentence-transformers 是通用框架,适配靠模拟,理论等价但非官方保证。BGE 系列任何更新(权重/sparse head/colbert 修正),FlagEmbedding 最先适配,ST 要等社区;
2. **一个库搞定**——`BGEM3FlagModel`(embedding)+ `FlagReranker`(reranker),不引入 sentence-transformers;
3. **sparse 升级零迁移**——文档 §4.3.3 明确保留 sparse 升级路径,`EmbeddingResult.lexical_weights` 也预留字段。FlagEmbedding 一行 `return_sparse=True` 即开;ST 则要换库重构。

**sentence-transformers 何时才更优**:确定**永远不会**换 BGE 系列、**永远不会**启用 sparse、且非常在意与 agent_core 共享加载代码。craftInk 三条都不满足(尤其第三条——专门设计了 sparse 升级路径),故不选。

> 注:agent_core 用 sentence-transformers(它只用 dense、不保留 sparse 升级,通用性优先的取舍成立);craftInk 保留 sparse 升级 + 官方适配优先,故选 FlagEmbedding。两项目取舍不同是合理的。

#### 5.1.2 部署形态

**每个 Celery worker 进程内加载 FlagEmbedding**,INT8 量化。

```python
# apps/api/app/infrastructure/celery/embedding_bootstrap.py
from FlagEmbedding import BGEM3FlagModel

_EMBEDDER_SINGLETON: BGEM3FlagModel | None = None

def init_embedding_model():
    """Celery worker_init 钩子,worker 启动时调用一次"""
    global _EMBEDDER_SINGLETON
    _EMBEDDER_SINGLETON = BGEM3FlagModel(
        "BAAI/bge-m3",
        use_fp16=False,           # CPU 模式
        devices="cpu",
        normalize_embeddings=True,
        # INT8 量化:通过 torch.quantization 或 FlagEmbedding 量化模式
    )
    return _EMBEDDER_SINGLETON

def get_embedder() -> BGEM3FlagModel:
    if _EMBEDDER_SINGLETON is None:
        return init_embedding_model()
    return _EMBEDDER_SINGLETON
```

**资源占用(单 worker)**:

> **⚠️ 审查修订(P7):资源是同进程累加,不是分开**
> 下表是各模型**单独**占用,但它们加载在**同一 Celery worker 进程**,实际累加。单 worker 加载 bge-m3 + bge-reranker 后,还要跑 LangGraph 状态机 + LLM API 调用 + 业务逻辑。

| 资源 | FP32 | INT8(选) |
|---|---|---|
| bge-m3 CPU 内存(单独) | ~10 GB | ~5 GB |
| bge-reranker 内存(单独) | ~3 GB | ~2 GB |
| **同进程累加(实际)** | **~13 GB** | **~7 GB** |
| 启动时间 | ~60s | ~60s |
| 单 chunk 推理(bge-m3) | ~300-500ms | ~150-250ms |
| batch=32 推理(bge-m3) | ~5-8s | ~2-4s |

> **⚠️ 审查修订(P8):CPU 推理速度待实测**
> 原文档"INT8 单 chunk ~80ms / batch ~1.2s"偏乐观。bge-m3 是 XLM-RoBERTa-large(560M 参数),实测 CPU FP32 单条通常 300-500ms;INT8 量化能加速但到 80ms 不现实。**第一阶段只用 dense 输出**(`return_sparse=False`,省掉 sparse head forward),比取三路快 20-30%。**Phase B 必须先实测校准上表数字**,否则 §4.4 的迁移耗时预估会失真。
>
> **✅ B0 实测校准(2026-08-03,Mac M1 / 8 thread / torch 2.13)** — 详见 `var/bench/bge_m3_cpu_*.json`:
>
> | 配置 | ms/chunk | chunks/s | 实测 |
> |---|---|---|---|
> | FP32 batch=1 | ~113ms | 8.8 | 128 chunks × 2 passes |
> | FP32 batch=32 | ~53ms | 18.9 | 4 batches × 2 passes |
> | FP16 batch=1 | ~101ms | 9.9 | 128 chunks × 2 passes |
> | FP16 batch=32 | ~54ms | 18.5 | 4 batches × 2 passes |
>
> **结论**:
> 1. **Apple Silicon CPU 上 FP16 ≈ FP32**(FP16 走 CPU 路径时 torch 内部仍按 FP32 算,加速比 < 20%);真要省内存上 INT8 才有意义,但 FlagEmbedding 1.4.0 不支持 INT8 路径,需等上游。
> 2. **batch=32 相对 batch=1 提速 ~2x**,但单 chunk 推理仍 ~50ms 大量空闲开销,纯 CPU 推理慢在常数开销而非矩阵乘法规模。
> 3. **1 万 chunk 全量 re-import 实际 ~8.8 min**(batch=32,FP32),比文档预估 15-30 min 乐观;§4.4 估算已同步修订。
> 4. **若部署到 x86 CPU(Xeon/EPYC)server**,预期再降 2-3x(Linux + AVX512 比 M1 软浮点省 cycle),需 B5 部署后实测;
> 5. **qps 上限**:单 worker 18 chunks/s,query 端 0.2s/条(query 编码单条 ~50ms)。如果检索并发 ≥ 50qps,必须 TEI sidecar(§5.5)或加 worker。
>
> **部署建议**:
> - 单 worker 总内存预算 **≥ 10 GB**(INT8)或 ≥ 16 GB(FP32);
> - 考虑到模型常驻 ~7GB,worker **concurrency 建议 = 1**,靠多进程(prefork)扩容,不要单进程多并发(会重复加载或 GIL 争抢);
> - 多 worker 时内存翻倍:N worker × 7GB,需据此规划宿主机内存。

### 5.2 Reranker 推理:FlagEmbedding FlagReranker

> **与 §5.1.1 选型一致**:FlagEmbedding 一个库搞定 embedding(BGEM3FlagModel)+ reranker(FlagReranker),不引入 sentence-transformers。

**部署形态**:与 Embedding 同 worker 进程内加载。

```python
from FlagEmbedding import FlagReranker

_RERANKER_SINGLETON: FlagReranker | None = None

def init_reranker():
    global _RERANKER_SINGLETON
    _RERANKER_SINGLETON = FlagReranker(
        "BAAI/bge-reranker-v2-m3",
        use_fp16=False,        # CPU 模式
        devices="cpu",
    )
    return _RERANKER_SINGLETON

def rerank(query: str, chunk_texts: list[str]) -> list[float]:
    pairs = [[query, text] for text in chunk_texts]
    return _RERANKER_SINGLETON.compute_score(pairs)
```

**资源占用**:~2 GB 内存,推理 ~100ms/对,CPU 即可。

**依赖约束(2026-08-04 真实 e2e 暴露,新增)**:

> ⚠️ **`FlagEmbedding==1.4.0` 在内部调用 `tokenizer.prepare_for_model(...)`(XLMRobertaTokenizer 上的方法),transformers 5.x 已删除此方法**。一旦 pyproject 把 transformers 升到 5.x,`FlagReranker.compute_score` 直接 `AttributeError`;若上层走 `HybridRetriever.rerank` 的 R5 fail-soft 降级(§6.6),**rerank 会被静默吞掉**,而 `used_rerank=True` 还在撒谎,持续数周不被发现。

故:

- `pyproject.toml` pin **`transformers>=4.46,<5`**,注释说明 FlagEmbedding 兼容性;
- **任何生产路径升级 transformers 前必须**用 `_diag_rerank.py` 真验 `BgeReranker.compute_scores(...)` 不抛 `AttributeError`;
- 项目自身唯一直接 transformers 用法是 `app/adapters/knowledge/tokenizer.py` 的 `AutoTokenizer.from_pretrained + .encode`(API 自 3.x 起稳定),4.x 不影响业务代码;
- 等 FlagEmbedding 发 transformers-5.x 兼容版本后再放开 pin(届时重跑 §9.5 验收)。

### 5.3 LLM 推理:不变

LLM 推理**不在本文档范围**,继续走:

- `apps/api/app/adapters/llm/factory.py`(LLM Provider 工厂);
- `ProviderAdapter`(已走 `langchain_core`,见 memory `craftink-reasoning-normalization` 2026-07-22);
- 商业 API:MINIMAX / GLM / OPENAI / ANTHROPIC 等。

不引入 vLLM / TGI / SGLang 等自托管推理栈。

### 5.4 worker 启动钩子

```python
# apps/api/app/infrastructure/celery/app.py
from celery.signals import worker_init

@worker_init.connect
def on_worker_init(**kwargs):
    """每个 Celery worker 启动时执行一次"""
    init_embedding_model()
    init_reranker()
    # 可选:预热(jieba 词典、word_dictionary 缓存)
```

**注意**:模型加载增加 worker 启动 ~60s。**deployment 时必须先启动 worker,等其 ready 后再接任务**(systemd 依赖 / healthcheck)。

> **⚠️ api 进程用 lazy load(借鉴 agent_core)**
> worker 用 `worker_init` 预加载(任务来了不卡)。但 **api 进程(FastAPI)不该启动就吃 7GB**——api 主要跑 HTTP,只有少数场景(如知识库搜索接口实时编码 query)才需要 embedding。
>
> 区分加载策略:
> - **Celery worker**:`worker_init` 预加载(高频用,预加载划算);
> - **FastAPI api 进程**:**lazy load**(首次 `embed()` 才加载,用到才吃内存)。用 `BGEM3EmbedFn` 风格的双重检查锁 + 首次调用加载(参考 agent_core `embeddings.py` 的 `_ensure_loaded`)。
>
> 这样 api 进程平时内存轻,只有真的调用 embedding 时才加载;若 api 不调 embedding 就永远不占 7GB。

### 5.5 sidecar 部署:成本与技术选择(审查新增,当前暂缓)

> **当前决定(2026-08-02):暂用 in-process,sidecar 以后再说。** 本节作为未来扩容时的参考保留,不在 Phase B 实施。
>
> 背景:in-process 方案下每个 worker 都加载一份模型(7GB),worker 扩到 2+ 时内存翻倍。未来若内存成为瓶颈,可改为**独立推理 sidecar 进程**,所有 worker HTTP 调用同一份模型。

#### 5.5.1 成本对比(3 worker 为例)

| 部署 | 模型内存 | 业务内存 | 总内存 | 模型份数 | worker 启动 |
|---|---|---|---|---|---|
| in-process | 3 × 7 = 21 GB | 含在内 | **21 GB** | 3 | ~60s(各加载) |
| sidecar | 7 GB(1 份) | 3 × 2 = 6 GB | **13 GB** | 1 | 几秒(不加载) |

worker 越多 sidecar 越省;且 worker 可快速扩缩容(不背模型)。

#### 5.5.2 技术选择(本项目不用 Docker)

| 方案 | 实现 | 优点 | 缺点 | 推荐度 |
|---|---|---|---|---|
| **自写 FastAPI + FlagEmbedding** | systemd 起 1 个 uvicorn,包装 FlagEmbedding,暴露 `/embed`(返回 dense)和 `/rerank`;worker 用 httpx 调 | 裸机直跑,不依赖 Docker;几十行;可控 | 需自实现动态 batching/并发控制 | ⭐ **首选** |
| TEI(HuggingFace)裸机编译 | 源码编译二进制,systemd 起 | Rust,性能最好,内置动态 batching | 编译复杂;文档偏容器 | 进阶(性能不够) |
| Infinity | 类似 TEI | 多模型共存 | 偏容器 | 备选 |

#### 5.5.3 sidecar 额外成本(权衡)

- 本地 HTTP 延迟 ~1-5ms(可忽略);
- 多 1 个 systemd 进程要运维(unit、重启、监控、healthcheck);
- 单 sidecar 推理能力有上限,高并发要排队(自写版需限流或动态 batching);
- 故障域变化:sidecar 挂 → 所有 worker 检索失败(需 healthcheck + 重试降级)。

#### 5.5.4 何时拆 sidecar

- **Phase B 起步**:可 in-process(单 worker 验证链路);
- **当前(2026-08-02):暂用 in-process**,sidecar 以后再说;
- 未来若上 2+ worker 且内存紧张,再拆(自写 FastAPI 版);
- 性能不够再换 TEI 裸机编译。

### 5.6 旧"何时升级 TEI"触发条件(保留,作为远期参考)

- chunk 总量超过 100 万;
- worker CPU 持续 > 80% 归因到推理;
- 多个 worker 同时跑 embedding 任务导致队列拥塞。

**不满足条件时**:**保持 in-process**。

---

## 6. 检索(Retrieval)

### 6.1 整体架构

```
                        Query(主题 / 对话问题 / 文章段落焦点)
                                       │
                                       ▼
                        ┌──────────────────────────────────┐
                        │  ① Query Reformulation           │
                        │     MultiQuery (LLM, 3 个变体)    │
                        │     ⚠️ 仅向量召回路径启用         │
                        │     (full_inject=True 时跳过)     │
                        │     + 对话场景重写(若适用)       │
                        └────────────────┬─────────────────┘
                                         ▼
                        ┌──────────────────────────────────┐
                        │  ② Scope Filter                  │
                        │     - material_ids IN (...)       │
                        │     - memory_type filter          │
                        │     - code-symbol 范围(若适用)    │
                        └────────────────┬─────────────────┘
                                         ▼
                        ┌──────────────────────────────────┐
                        │  ③ 两路召回(并行)                │
                        │  ┌──────────┐    ┌────────┐        │
                        │  │ dense    │    │ jieba  │        │
                        │  │ bge-m3   │    │ BM25   │        │
                        │  │ pgvector │    │ 倒排表 │        │
                        │  └──────────┘    └────────┘        │
                        │  每路 Top-50  (sparse 不采用,§4.3) │
                        └────────────────┬─────────────────┘
                                         ▼
                        ┌──────────────────────────────────┐
                        │  ④ RRF 融合                       │
                        │     k=60,合并去重,Top-50          │
                        └────────────────┬─────────────────┘
                                         ▼
                        ┌──────────────────────────────────┐
                        │  ⑤ Rerank                         │
                        │     bge-reranker-v2-m3            │
                        │     ⚠️ 只用【原始 query】,不用变体 │
                        │     Top-50 → Top-10               │
                        └────────────────┬─────────────────┘
                                         ▼
                                       Top-10 chunks
```

### 6.2 ① Query Reformulation

**目的**:让单条 query 变成多条,提高召回覆盖率。

> **⚠️ 审查修订:MultiQuery 5→3,且仅在向量召回路径启用**
> - v1.0 设 5 个变体偏多(参考 LangChain 默认 3-5)。实际第 4-5 个边际收益递减,但每个都要 1 次 query forward + 1 次 LLM 生成,成本线性叠加。**默认降到 3**;
> - `full_inject=True`(§6.10)时根本不检索,**MultiQuery 整段跳过**;
> - 只在 `full_inject=False` / 主题检索 / 补充检索 / 对话问答时启用。

**实现**:

> **⚠️ 实装状态(2026-08-05)**:下方代码为**设计草案,未实装**。`query_reformulator.py` 当前**不存在**——MultiQuery / ConversationalRewrite 推迟到 R3(主题检索)/ R4(对话问答)开发时实装(见 §6.9.1;R3/R4 入口尚未开发,R2 当前主用不靠 query 检索)。新人**勿按此 import**,会 `ModuleNotFoundError`。详见 `docs/phase-c-glm-audit_20260804.md` §4.1。

```python
# apps/api/app/adapters/retrieval/query_reformulator.py
class MultiQueryReformulator:
    NUM_VARIANTS = 3   # 修订:5→3,边际收益递减 + 省 forward/LLM 成本

    def reformulate(self, query: str, context: dict | None = None) -> list[str]:
        """生成 3 个变体(含原文)。仅向量召回路径调用。"""
        prompt = f"""基于用户原始查询,生成 {self.NUM_VARIANTS - 1} 个语义等价但表述不同的变体。
        覆盖:同义词改写、不同侧重、改写为问句、专业术语表达。

        原始查询:{query}
        {f'对话上下文:{context}' if context else ''}

        输出 JSON 数组,不含原始查询。"""
        return [query] + self.llm.invoke(prompt, response_format=list[str])
```

**对话场景**:MultiQuery 之外,加一个 `ConversationalRewrite` 步骤:

```python
class ConversationalRewriter:
    def rewrite(self, last_user_query: str, chat_history: list[Message]) -> str:
        """把"那第二个呢?"重写为完整的查询"""
        ...
```

只在 R4 启用,R1/R2/R3 不需要。

### 6.3 ② Scope Filter

**实现位置**:`MaterialRepository` 协议扩展,所有召回路径统一过滤。

```python
class ScopeFilter(BaseModel):
    material_ids: list[UUID] | None = None  # None = 不限
    exclude_material_ids: list[UUID] | None = None
    directory_ids: list[UUID] | None = None
    tags: list[str] | None = None
    memory_types: list[MemoryType] | None = None  # 仅检索记忆时
    code_symbols: list[str] | None = None  # 仅代码检索时
```

**各路召回的 SQL 注入**:

```sql
-- dense 召回
SELECT chunk_id, embedding <=> :query_vec AS distance
FROM material_embeddings e
JOIN material_chunks c USING (chunk_id)
WHERE c.material_id = ANY(:material_ids)
  AND (:tags IS NULL OR c.tags @> :tags)
ORDER BY distance
LIMIT 50;

-- sparse 召回本阶段不启用;BM25 召回类似,JOIN 时加 scope 条件
```

**Archived 素材排除(R-archive,2026-08-04)** ⚠️

`Material.status = 'ARCHIVED'` 的素材在两条召回 SQL 上**统一被排除**(dense + BM25),与 re-import 任务早已排除 archived 一致。状态机把 ARCHIVED 设为终态(`app/domain/knowledge/material.py::MATERIAL_TRANSITIONS` 无出向迁移),用户归档即表达"我不想再看到这条素材被自动处理"——retrieval 路径必须兑现这条产品意图,否则归档形同虚设。

**实施**(见 `apps/api/app/adapters/persistence/knowledge_repository.py`):

```sql
-- dense 召回(d 在 JOIN material_chunks 之后再 JOIN materials)
JOIN material m ON m.id = c.material_id
WHERE m.status != 'ARCHIVED'                -- 新增
ORDER BY distance LIMIT 50;

-- BM25 召回:同样 JOIN materials 并 WHERE 过滤
```

**可逆性**:把 `status` 改回 `READY` 后下次查询自动召回,**无需重建 HNSW 索引或 embeddings**(数据本身未动)。

**可观测性**:HTTP 接口的 `stats.archived_materials_in_scope` 字段返回当前 scope 内 archived 素材数量(单条 cheap `COUNT(*)`),给运维一个"归档过滤管线是否活着"的探针——若 archived 数 > 0 但召回结果仍包含该素材的 chunk,说明 SQL 过滤漏了。设计参考 §6.6 silent-degrade 契约:不静默吞掉过滤,显式上报。

> **⚠️ 审查修订(P4):pgvector HNSW + WHERE 过滤的召回率陷阱(必须处理)**
> 上述 SQL 带 `WHERE material_id IN (...)` 过滤时,HNSW 索引行为微妙,是 pgvector filtered search 的头号坑:
> - **scope 很小**(用户只选 1 个素材,几十个 chunk)时,planner 可能放弃 HNSW 改走顺序扫描——这反而更快更准,**不要强制走索引**;
> - **scope 中等**时,HNSW "先搜索后过滤"可能召回不足——`ef_search` 默认 40,过滤后剩余候选可能凑不够 50 个;
> - 只有 pgvector **0.7+** 才有 `iterative_scan` 参数缓解(反复搜索补足配额)。
>
> **实施要求**:
> 1. 确认 pgvector 版本 ≥ 0.7(`SELECT extversion FROM pg_extension WHERE extname='vector'`);
> 2. 检索前显式 `SET LOCAL hnsw.ef_search = 100`(默认 40 偏小);
> 3. 小 scope(< 500 chunk)走顺序扫描 + `ORDER BY embedding <=> vec`(不走 HNSW,全量算更准);
> 4. 中大 scope 启用 `SET LOCAL hnsw.iterative_scan = strict_order`(pgvector 0.7+)。
>
> 这套调优必须写进 `dense_retriever.py`,否则 scope 检索(你的 R2/R3/R4 核心场景)召回率不稳定。
>
> **实装状态(2026-08-05,GLM 审查 + 修复)**:第 2 条(`ef_search=100`)早已实装;第 4 条(`iterative_scan=strict_order`)已加([`dense_retriever.py:189`](apps/api/app/adapters/retrieval/dense_retriever.py#L189))+ 单测;第 1 条版本断言省略(项目锁 pgvector 0.8.5≥0.7);第 3 条小-scope 顺序扫描是 planner 自动行为(见 §6.3.1),非代码项。**但效果未经实测**——当前 corpus 仅 298 chunks 全走顺序扫描,HNSW 未被使用,iterative_scan 空跑;要等 corpus 长到几千(planner 自动切 HNSW)+ 跑 §6.11 eval(recall@10)实测后,才能确认召回质量并校准参数(strict_order 值 / 是否补 ANALYZE 加固)。详见 `docs/phase-c-glm-audit_20260804.md` §3.1 F3。

#### 6.3.1 HNSW 什么时候不走索引(审查补充)

> **关键认知**:小 scope 走顺序扫描**不是 bug,反而是好事**。要防的是"中等 scope 时 HNSW 召回不足"。

pgvector planner 在以下情况**主动放弃** HNSW:

| 情况 | 原因 | 性质 | 处理 |
|---|---|---|---|
| WHERE 过滤后候选占比小(高选择性) | scope 只选 1 个素材(几十 chunk),planner 判断顺序扫+排序比 HNSW 快 | ✅ 好事 | 不干预 |
| `ef_search` 太小 | HNSW 搜 ef_search 个邻居,过滤后不够 LIMIT → 召回不足 | ❌ 坏事 | 调大 ef_search=100 |
| 中等 scope 无 iterative_scan | 一次搜索过滤后剩余不足,不补搜 | ❌ 坏事 | pgvector≥0.7 启用 iterative_scan |
| `ORDER BY` 不是纯距离 | `ORDER BY distance, created_at` 混排,HNSW 用不上 | ❌ | 拆成纯 `ORDER BY distance` |
| 统计信息过期 | planner 靠 ANALYZE 统计决策,没跑可能选错 | ❌ | 定期 `ANALYZE material_embeddings` |
| 向量维度不匹配 | 列 1024 查 256 维 | ❌ 报错 | 修维度 |

**诊断**:`EXPLAIN ANALYZE SELECT ... ORDER BY embedding <=> vec LIMIT 50;` 看是否出现 `Index Scan using ix_..._hnsw`。小 scope 出现 `Seq Scan` 是正常的。

### 6.4 ③ 多路召回

| 路 | 输入 | query 端是否需 forward | 召回表 | 算法 | 输出 Top-N |
|---|---|---|---|---|---|
| dense | query embedding(1024 维) | **是**(1 次 forward) | `material_embeddings` + JOIN | pgvector `cosine_distance` + HNSW | 50 |
| BM25(jieba) | query words(jieba 切) | **否**(纯字符串) | `bm25_terms` + `word_dictionary` | 标准 BM25 公式 | 50 |
| ~~sparse~~ | ~~query lexical weights~~ | — | ~~`sparse_lexical`~~ | — | ❌ 不采用(§4.3) |

> **query 编码次数**:仅 dense 需 forward。3 个 MultiQuery 变体 = 3 次 forward(CPU ~300ms/次 → ~0.9s)。

**并行执行**:用 `asyncio.gather` 同时跑两路召回(dense + BM25);Celery 任务里用 `concurrent.futures.ThreadPoolExecutor`。dense 的 query embedding 编码一次即可。

> **⚠️ 实施约束(2026-08-05,GLM 审查实测澄清)**:上面「同时跑两路」在当前共享 `AsyncSession` 架构下**不可行**——dense 和 bm25 复用同一个 session([state_graph.py:332-338](apps/api/app/infrastructure/langgraph/state_graph.py#L332-L338)),SQLAlchemy `AsyncSession` 单 connection **不支持并发** `execute()`,实测并发直接 `IllegalStateChangeError`。故实装是**两次串行 `asyncio.gather`**(先全 dense 后全 bm25,见 [hybrid_retriever.py:167-174](apps/api/app/adapters/retrieval/hybrid_retriever.py#L167-L174)),这是约束下的正确写法,不是疏漏。真并行须给两路独立 session(架构改造:多开 session + 多借 connection + 重理事务边界),收益仅 ~50ms(bm25 时间;dense 300ms embed 才是瓶颈),成本 > 收益,不做。详见 `docs/phase-c-glm-audit_20260804.md` §3.3。

### 6.5 ④ RRF 融合

**Reciprocal Rank Fusion,k=60**:

```python
def rrf_fuse(rankings: list[list[tuple[UUID, float]]], k: int = 60) -> list[tuple[UUID, float]]:
    """多路排序结果融合
    rankings: [[(chunk_id, score), ...], ...]  每路一个列表
    return:    [(chunk_id, rrf_score), ...]     按 rrf_score 降序
    """
    scores: dict[UUID, float] = defaultdict(float)
    for ranking in rankings:
        for rank, (chunk_id, _) in enumerate(ranking, start=1):
            scores[chunk_id] += 1.0 / (k + rank)
    return sorted(scores.items(), key=lambda x: -x[1])
```

**取 Top-50** 进 reranker(修订:原 Top-100,砍 sparse 后两路候选减少,取 50 平衡延迟与覆盖)。

### 6.6 ⑤ Rerank

> **⚠️ 审查修订(P2):rerank 只用原始 query,不用 MultiQuery 变体**
> 若对每个变体都 rerank,3 变体 × 50 候选 = 150 个 (query, chunk) pair,CPU ~100ms/pair → 15 秒。**正确做法**:MultiQuery 仅用于召回阶段扩大覆盖率;rerank 阶段对所有变体召回的并集(Top-50)**只用原始 query 精排一次** → 50 pair ≈ 5 秒。

```python
def rerank_top_k(query: str, candidates: list[Chunk], top_k: int = 10) -> list[Chunk]:
    # ⚠️ query 必须是原始用户 query,不是 MultiQuery 变体
    pairs = [[query, c.content_md] for c in candidates]
    scores = reranker.predict(pairs)
    ranked = sorted(zip(candidates, scores), key=lambda x: -x[1])
    return [c for c, _ in ranked[:top_k]]
```

**Silent degrade 契约(P19,2026-08-04 真实 e2e 暴露,新增)** ⚠️

`HybridRetriever.rerank` 的 R5 降级路径(无 reranker / `compute_scores` raise / 长度 mismatch)**统一降级为返回 `candidates[:top_k]`**(即 RRF 顺序),**不写 `rerank_score`**。这在生产环境是致命的:上层只看 `used_rerank=True` 就以为真精排了,实际拿到的是 RRF 顺序 —— **rerank 失败被静默吞掉,持续数周不被发现**。

第一次真 e2e(`scripts/e2e_phase_c_real.py`)抓到的就是这条:transformers 5.x → `XLMRobertaTokenizer.prepare_for_model` AttributeError → R5 降级 → 响应里 `used_rerank=true` 但 `rerank_score=null` 且无重排。

**硬契约(必读)**:

1. **生产路径不依赖"rerank 是否降级"做决策**,只看每条 chunk 的 `rerank_score` 是否非 null;
2. 对外 HTTP 接口(参考 `POST /v1/retrieval/search`)必须从"rerank_score 实际填充"派生 `used_rerank`,**不再用"调用过 rerank 函数"作为真值依据**:
   ```python
   used_rerank = bool(ranked) and any(
       c.rerank_score is not None for c in ranked
   )
   ```
3. **fake/mock 单测完全掩盖这条**:`session.execute` 是 AsyncMock 不跑真 SQL,`compute_scores` 路径从不触达 FlagEmbedding。**只有真实 HTTP + 真 FlagEmbedding + 真 chunk 走完才暴露**(memory `real-entry-e2e-testing`)。

**rerank 阶段代码改动后必做**:

- 在 `scripts/e2e_phase_c_real.py` 跑 `rerank reorders candidates` 用例,断言 `off=[...] vs on=[...]` 不同(真排了)+ top rerank_score 非 null;
- 不能只靠 `tests/unit/test_hybrid_retriever.py::test_rerank_*`(用 `_FlagRerankerLike` fake,不验真模型)。

> 同模式(R-archive):archived 素材的 SQL 过滤也属于"不静默吞掉"——`stats.archived_materials_in_scope` 显式返回过滤掉的素材数。详见 §6.3。

#### 6.6.1 已知边界:multi-query 异质意图(`queries[N>1]` 且语义不重合)rerank 退化为单 topic

**用户发现 (2026-08-04, 集成 e2e 直测):**

HTTP endpoint `POST /v1/retrieval/search` 接受 `queries: list[str]`。当用户传入**异质 multi-query**(两个完全不同的 topic)时,rerank 后 top-k 全是 `queries[0]` 的内容,后面的 topic 完全消失。

```bash
curl -s -X POST http://127.0.0.1:8000/v1/retrieval/search \
  -H 'Content-Type: application/json' \
  -d '{"queries":["WebSocket 握手过程","ZooKeeper 集群选举"]}'
# → top-5: 5/5 全是 WebSocket,0/5 命中 ZK
# 期望:WS + ZK 混合
```

**根因**:[apps/api/app/adapters/http/routes/retrieval.py:231](apps/api/app/adapters/http/routes/retrieval.py#L231) rerank 阶段用 `body.queries[0]` 算相关性 → bge-reranker 用 `"WebSocket 握手过程"` 给 pool 里 113 个 chunk(其中 ZK ~50,WS ~50)打分 → ZK chunk 得分 < 0.5,WS 得分 2.6-4.8 → sort desc 后 top-k 全 WS。

**为什么当前是设计取舍而非 bug**:本方案假设 `retrieval_queries` 是**同义变体**(GLM 改写的 paraphrase of the same intent),rerank 用原始 query 一次精排 → 50 pair ≈ 5s,而不是 3 变体 × 50 = 150 pair ≈ 15s。**actor 业务流产生的 `retrieval_queries` 通常就是同义变体,正常业务流碰不到这个问题**。

**复现 + 旁证脚本**:

```bash
# 1. 复现 — 异质 multi-query 时 rerank 退化为单 topic
curl -s -X POST http://127.0.0.1:8000/v1/retrieval/search \
  -H 'Content-Type: application/json' \
  -d '{"queries":["WebSocket 握手过程","ZooKeeper 集群选举"]}' \
  | jq '.data.chunks[].content_md' | head -3
# 期望:WS + ZK 混合,实际:5/5 WS

# 2. 旁证 — pool 里 ZK 都有,rerank 阶段才丢
curl -s -X POST http://127.0.0.1:8000/v1/retrieval/search \
  -H 'Content-Type: application/json' \
  -d '{"queries":["WebSocket 握手过程","ZooKeeper 集群选举"],"use_rerank":false}' \
  | jq '.data.chunks[].content_md' | head -10
# 看到 ZK 出现在 pool 中(5 ZK + 4 WS + 1 模糊)
```

**待决策问题**:actor 的 `retrieval_queries` 实际是同义变体,还是可能异质?这决定下面三个方案哪个合适:

| 方案 | 偏离 §6.6 精神? | 做法 | 何时合适 |
|---|---|---|---|
| **A. 文档化限制** | ❌ 不偏离 | API doc 注明 multi-query 仅支持同义扩展;异质 query 调 `/search` 多次 | 异质 query 是边缘用例 |
| **B. 每 query 独立 rerank + round-robin 合并** | ⚠️ 偏离精神 | 每个 query 独立 rerank 取 top_k,再 round-robin merge | actor 可能产生异质 retrieval_queries |
| **C. 拆分 API** | ❌ 不偏离 | 新增 `topic_queries` 字段区分 multi-intent;`queries` 保持 MultiQuery 语义 | 长期方案,语义最清晰 |

**方案 B 的隐性代价**:N 倍 rerank cost(N=2 → 10s,N=3 → 15s),伪装 multi-intent 成 multi-query 会产生语义 debt,新增异质查询时还要重新评估。

**决策状态**:⏸ **不在本轮决策,等业务明确 multi-query 真实语义边界后再回来选方案**(详见 memory `craftink-multi-query-intent-collapse`)。

#### 6.6.2 已知边界:rerank 凑 top_k 但 rerank_score 为负的 chunk 仍被返回(padding regression)

**用户发现 (2026-08-04, 集成 e2e 调参测试):**

```bash
curl -s -X POST http://127.0.0.1:8000/v1/retrieval/search \
  -H 'Content-Type: application/json' \
  -d '{"queries":["条件边 conditional edge"],"top_k":10,"pool_top_n":200}'
# top-9: 9 个 LangGraph 教程的 conditional edge 内容,教科书答案
# rank 10: chunk 来自 Sandbox 教程(material 7147d835),主题完全无关
# rank 10.rerank_score = -3.34,reranker 明确判负,仍被返回
```

**现象**:当 `pool_top_n` 调大(如 200,bge-reranker 时延 19s)且 positive 召回稀疏时,rerank 必须凑齐 `top_k` 个,这时会把 **rerank_score 为负的 chunk 也塞进响应**。

**根因**:[apps/api/app/adapters/retrieval/hybrid_retriever.py:294-295](apps/api/app/adapters/retrieval/hybrid_retriever.py#L294-L295) rerank 排序后直接截 top_k:

```python
scored.sort(key=lambda c: c.rerank_score or float("-inf"), reverse=True)
return scored[:top_k]
```

没有任何 rerank_score 下限过滤 — 即使整个 pool 的 rerank_score 都是负数,也要返回 top_k 个。

**对比数据**:
| 指标 | `pool_top_n=50` (默认) | `pool_top_n=200` (调大) |
|---|---|---|
| dense 召回 | 50 | 200 |
| BM25 召回 | 29 | 29(词命中稀疏封顶) |
| merged pool | ~50 | 200 |
| positives (rerank_score > 0) | 9 | 9(没多召到) |
| rank 10 来源 | 不会召到无关 | 召到 Sandbox 教程(无关) |
| `elapsed_ms` | ~5s | 19,245(19s) |

**核心负反馈**:
- positive 召回稀疏时,BM25 召回数封顶(词命中只有 29),dense 4x 扩召只召到 distance 0.5+ 的边缘 chunk
- reranker 给这些边缘 chunk 打负分(rank 9: -2.51, rank 10: -3.34),但代码仍把它们塞进 top_k
- 用户拿到的 top-10 包含 1 个 rerank_score 负分的无关 chunk

**为什么这是设计缺口而非 bug**:
- selection doc §6.7 参数表「Reranker 阈值 0.3」⚠️ 待实测校准 — 阈值 0.3 提到了但**未在 rerank 阶段实施硬过滤**,只在「待校准」状态
- §6.6 的 R5 降级契约是「无 reranker / compute_scores raise / 长度 mismatch」三种,没覆盖「rerank 全负」这种语义边界
- rerank 阈值 0.3 实施后,rerank_score < 0.3 的 chunk 应该被丢弃而不是被凑数

**待决策问题**:

| 方案 | 偏离 §6.6 精神? | 做法 | 何时合适 |
|---|---|---|---|
| **A. rerank 截断到第一个负分** | ❌ 不偏离 | rerank 排序后,丢弃 rerank_score < 0(或多拐点)的 chunk,返回实际 positive 数 | 通用,防止凑数 |
| **B. 阈值 0.3 硬过滤** | ❌ 不偏离 | 实装 §6.7 提到的 0.3 阈值,丢弃低于阈值的 chunk | 与表对齐,但需实测校准 |
| **C. 文档化限制** | ❌ 不偏离 | API doc 注明 pool_top_n / top_k 调整不应超出 positive 空间 | 短期止血 |
| **D. 同时 top_k = min(top_k, positives)** | ❌ 不偏离 | 路由响应显式给 `actual_returned_count`,top_k 为上限 | 信息透明 |

**决策状态**:⏸ **不在本轮决策,与 §6.6.1 一起等下一轮 Phase C 迭代时一并治理**。短期若用户频繁踩到,可在 `_summarise_stats` 加 `negative_rerank_in_top_k` 计数先做运营可见性。

#### 6.6.3 `scope.material_ids: []` 与 `None` 同义(产品决策 2026-08-05)

**用户决策 (2026-08-05):** "`scope.material_ids=[]` 就是等同 None"——空 list 与未传字段同义,均表示「本维度不约束,全 corpus」。此前 §6.6.3 草稿描述为 "silent 设计违反"(草稿列了 A/B/C/D 方案,等下一轮治理),本节**翻案**:这不是 bug,是 **产品决策**;但需要把「R2 契约(strict-empty 必须返 0 行)」正式改写。

**改写后的语义表**:

| 字段 | 改写后语义 | 实现位置 |
|---|---|---|
| `material_ids=None`(未传) | 不约束,全 corpus | repo `if material_ids:` 短路 |
| **`material_ids=[]`(空 list)** | **等同 None,全 corpus**(决策) | repo `if material_ids:` 短路 |
| `material_ids=[uuid]`(非空) | 限定到该素材 | repo `WHERE material_id IN (...)` |

**docstring 已对齐** (2026-08-05 改):
- [scope_filter.py:18-35](apps/api/app/adapters/retrieval/scope_filter.py#L18-L35) 模块 docstring — 「R2, revised 2026-08-05」段落,显式声明 `None` 与 `()` 在 retriever 层都查全 corpus
- [scope_filter.py:42-52](apps/api/app/adapters/retrieval/scope_filter.py#L42-L52) `ScopeFilter` class docstring — 「`None` and `()` are both treated as "unset" at the retriever layer」
- [scope_filter.py:62-82](apps/api/app/adapters/retrieval/scope_filter.py#L62-L82) `from_selected_material_ids` — 「None / empty list/tuple → both map to "no constraint"」
- [scope_filter.py:82-93](apps/api/app/adapters/retrieval/scope_filter.py#L82-L93) `to_material_id_list` — 「`()` → `[]` — **but note**: the repo's `if material_ids:` short-circuit treats `[]` the same as `None`」
- [scope_filter.py:112-121](apps/api/app/adapters/retrieval/scope_filter.py#L112-L121) `is_empty` — 「⚠️ Object-level distinction only (2026-08-05)」
- [dense_retriever.py:125-130](apps/api/app/adapters/retrieval/dense_retriever.py#L125-L130) `recall` R2 — 「`scope.to_material_id_list()` passes `None` or `[]` through; the repo treats both as "no constraint"」
- [bm25_retriever.py:9-14](apps/api/app/adapters/retrieval/bm25_retriever.py#L9-L14) 模块 docstring — 「`material_ids=None` and `material_ids=[]` **identically**」
- [routes/retrieval.py:62-72](apps/api/app/adapters/http/routes/retrieval.py#L62-L72) `ScopeBody` — 「`None` or an empty list on a field both mean "do not constrain this dimension"」

**根因(不变,现在合法化)**:[apps/api/app/adapters/persistence/knowledge_repository.py:265-266](apps/api/app/adapters/persistence/knowledge_repository.py#L265-L266)(dense) 与 [538-539](apps/api/app/adapters/persistence/knowledge_repository.py#L538-L539)(BM25) 的 `if material_ids:` 短路**正是这个产品决策的实现**——`[]` 与 `None` 都让 WHERE 子句跳过,等同全 corpus。PostgreSQL `WHERE material_id = ANY([])` 报 syntax error(空 IN list),所以 `if material_ids:` 是合法且唯一干净的写法。

**为什么选「`[]` 等同 None」**(对比旧 A/B/D 方案):

| 旧方案 | 缺点 | 新决策 |
|---|---|---|
| A. 改 repo 加 strict-empty 分支 | 增加 repo 的 "三种状态" 分支(None / `[]` / 非空);SQL 路径多一条;与 PostgreSQL `ANY([])` syntax error 互斥,只能改 Python 侧 | 不选 |
| B. 改 route 把 `[]` 转 `None` | 治标不治本——绕过 docstring 不改,其它调用方直接拿 ScopeFilter 仍看到 `()` | 不选 |
| **C. 文档化「`[]` 等同 None」** | **零代码改动,只改 docstring 契约;最简单** | **✅ 选** |
| D. 加 `scope_empty_count` 计数 | 运营可见性有意义,但前提是「`[]` ≠ None」;新决策下没有"silent empty"需要曝光 | 不选 |

**对象层 `None` vs `()` 的保留价值**:`is_empty()` 仍区分 None 与 () —— 这是诊断接口,不是行为开关。`tests/unit/test_scope_filter.py:6-15` 的两个测试 (`test_from_selected_material_ids_none_is_strict_empty` / `..._empty_list_is_explicit_empty`) 验证对象层区分仍存在,未破坏。

**适用 vs 不适用场景**:

| 场景 | 新语义下 |
|---|---|
| 用户前端 UI「清空所有素材过滤」→ 传 `material_ids: []` | 等同不传,全 corpus 召回(预期行为) |
| multi-material task 误删选中素材 → `selected_material_ids=[]` | 等同不传,全 corpus 召回(预期行为) |
| 测试 fixture 期望「不应召回任何素材」 | 用 `selected_material_ids=[<不存在的 UUID>]`(non-empty + no-match)而不是 `[]` |
| 调用方想"严格空"语义 | 不再支持——若 R3/R4 真需要,改用 A 方案独立 PR |

**决策状态**:✅ **已决策 2026-08-05;选 C。docstring 已对齐,代码不变,旧 R2 契约正式作废**。

### 6.7 端到端参数表 + 延迟预算(审查修订)

**参数表**:

| 参数 | 值 | 备注 |
|---|---|---|
| MultiQuery 变体数 | **3**(修订:5→3) | 含原文;仅向量召回路径启用(full_inject=True 跳过) |
| 每路召回数 | 50 | dense / BM25 各 Top-50(sparse 不采用,见 §4.3) |
| RRF k | 60 | 论文推荐值 |
| RRF 后送 reranker 数 | **50**(修订:100→50) | 两路 × 3 变体召回并集去重后取前 50;平衡延迟与覆盖,可配 |
| Reranker 输入 query | **原始 query(单个)** | ⚠️ 不用变体,避免计算爆炸(§6.6) |
| Reranker 输出 | 10 | Top-10 |
| Reranker 阈值 | 0.3(⚠️ 待实测校准) | bge-reranker-v2-m3 输出为 sigmoid(0-1);0.3 语义需在真实数据上验证 |

> **澄清(审查)**:本方案 rerank 候选是 **Top-50**,不是 Top-500。上文 §6.6 / 风险表里出现的 "Top-500" 是**说明"候选过多会拖慢"的极端举例**(500 pair → 50s),**不是本方案的参数**。

**延迟预算(CPU,审查修订 P2/P3)**:

> ⚠️ 下表为 CPU 估算。**2026-08-05 起运行时背书**:`HybridRetriever.last_timing`(B6)实际测量每阶段 wall-clock 并通过 `POST /v1/retrieval/search` 的 `dense_ms / bm25_ms / rrf_ms / rerank_ms` 字段返回。e2e (`scripts/e2e_phase_c_real.py`) 跑通后会刷新本页数字;遇延迟回归直接看 per-stage 字段定位瓶颈。优化手段(见 §9.4):两阶段检索、结果缓存、reranker 量化。

| 阶段 | 耗时估算(CPU) | 说明 | 2026-08-05 实测(11 materials) |
|---|---|---|---|
| MultiQuery LLM 生成 3 变体 | ~1s | 走 GLM API,网络往返 | 暂未实装(§6.6.1 / F8:F4/R3/R4 触发时) |
| query 端 bge-m3 forward(3 变体) | ~0.9s | ~300ms × 3 | 走 warmup 后 ~0.3s/变体,变体数 1 时此项 ≈ dense_ms 的一部分 |
| 两路召回(dense+BM25) | ~0.1-0.2s | pgvector + 倒排,并行 | dense_ms ≈ 50-200ms / bm25_ms ≈ 50-200ms(实测随 corpus 增大而增长) |
| RRF 融合 | <10ms | 纯内存 | rrf_ms ≈ 0-5ms |
| Rerank(原始 query × 50 pair) | ~5s | ⚠️ 瓶颈;bge-reranker ~100ms/pair | rerank_ms ≈ 5-7s(默认 pool_top_n=50) |
| **单次检索总延迟** | **~7s** | 离线生成可接受;对话场景建议两阶段+缓存 | elapsed_ms ≈ 7s(含路由 + JSON 序列化) |

**注入 LLM 的 token 预算(按 provider tokenizer,见 §3.2.1)**:

| 项 | 说明 |
|---|---|
| 单 chunk 上限 | 512 **bge-m3 token**(chunk 切分粒度,见 §3.2) |
| Top-10 chunk 全注入 | ~5120 bge-m3 token(最坏) |
| **进 LLM 时换算** | 用 **o200k_base**(agent_core 实测对 GLM 中文 +27-40%,英文 <5%);更准用 API usage 基准 + 增量估算(§3.2.1) |
| 截断策略 | 若 kb block token 超 LLM context 预算(留余量给 prompt+输出),按 rerank 分数从低到高裁剪 |
| 事后核对 | 以 API 返回的 `usage.prompt_tokens` 为准(写入 UsageMetric),不用本地估算做精确计费 |

> chunk 数量与 LLM context 的对齐:`HybridRetriever` 返回后,`_render_kb_block` 用 `LLMTokenCounter`(按 task 的 provider)算 kb block 的实际 token,超预算时裁剪,而非无脑全注入。**chunk 切分(bge-m3 token)和 LLM 注入(provider token)是两个度量,不混用。**

### 6.8 不引入 RAG 框架

**全部检索代码自写**,检索层(不含分片/向量化/Memory/状态机)约 600-700 行,落在 `apps/api/app/adapters/retrieval/`(整体 Phase A-F 合计约 2500-3000 行,见 §13;分阶段实施可降低初期工作量):

```
adapters/retrieval/
├── __init__.py
├── query_reformulator.py        # ⚠️ 未实现(MultiQuery 本阶段推迟到 R3+R4 触发;见 §6.9 现状)
├── scope_filter.py              # ✅ ScopeFilter dataclass + to_material_id_list()(R2:[]/None 同义,产品决策 2026-08-05;见 §6.6.3)
├── dense_retriever.py           # ✅ 封装 MaterialRepository.search_chunks_by_vector + SET LOCAL hnsw.ef_search=100 + 维度/NaN/L2-norm 校验
├── sparse_retriever.py          # ⚠️ 未实现(本阶段不实现,sparse 不采用 §4.3;未来启用时填充)
├── bm25_retriever.py            # ✅ jieba + tokenise_for_bm25 + repo.search_bm25(df<2 已在 repo 侧过滤)
├── rrf.py                       # ✅ rrf_fuse(rankings, k=60) 纯函数;stable sort 保留相同排名首次出现序
├── bge_reranker.py              # ✅ bge-reranker-v2-m3 包装 + default_reranker() 单例
├── hybrid_retriever.py          # ✅ dense → bm25 → rrf → rerank 编排,asyncio.gather + return_exceptions 吸收 R5/R6
└── eval.py                      # ✅ 检索评估(纯 Python,~30 行 hit_rate@k/recall@k/MRR,见 §6.11 现状)
```

**端口接口**(对接 LangGraph 节点,async,与 §6.9 接入代码一致):

```python
class HybridRetriever:
    async def recall_and_fuse(
        self,
        queries: list[str],          # ⚠️ 当前=检索原始 queries;MultiQuery 变体扩展是 §6.9 后续项
        scope: ScopeFilter | None = None,
        pool_top_n: int = 50,        # RRF 融合后取前 50 进 rerank
    ) -> list[RetrievedChunk]: ...

    async def rerank(
        self,
        query: str,                  # ⚠️ 原始 query(非变体)
        candidates: list[RetrievedChunk],
        top_k: int = 10,
    ) -> list[RetrievedChunk]: ...
```

`RetrievedChunk` 沿用现有 dataclass(`apps/api/app/application/ports/material_repository.py` 已定义),Phase C 新增 `bm25_score` / `rrf_score` / `rerank_score` 三个可选字段用于分数持久化(msgpack 序列化兼容,默认值填零)。§6.9 的 runner 先 `recall_and_fuse` 再 `rerank`(原始 query),两步分离以避免对变体重复 rerank。

### 6.9 与现有 LangGraph 接入

**当前 `tools.py` 的 `_make_retrieval_runner` 是 placeholder,改为真实实现**(Phase C / C5 已落地,C9 同步 doc):

```python
# apps/api/app/infrastructure/langgraph/tools.py 真实实现(C5 落地)
def _make_retrieval_runner(
    session: AsyncSession,
    selected_material_ids: list[UUID] | None,
    hybrid_retriever: HybridRetriever | None,  # ← 仅 full_inject=False 时非 None
    *,
    use_knowledge_base: bool,
) -> Callable:
    """返回 LangGraph ToolNode 兼容的检索函数。

    full_inject=False 任务:retriever 已构建,直接调 recall_and_fuse + rerank
    full_inject=True  任务:retriever=None,返回 _NO_RETRIEVER_NOTE(占位说明,不检索)
    """

    async def run(retrieval_queries: list[str], **_) -> str:
        # ⚠️ 当前实装:retrieval_queries 直接当 recall 输入,不做 MultiQuery 展开。
        #    §6.2 的 MultiQueryReformulator 已在本阶段推迟(R3+R4 触发时再加),
        #    故 HybridRetriever.recall_and_fuse 一次收到 actor 的原始 queries。
        if hybrid_retriever is None:
            return _NO_RETRIEVER_NOTE  # full_inject=True 任务不重复检索

        # scope:selected 优先;否则全库(scope=None 对应 ScopeFilter(material_ids=None))
        scope = ScopeFilter(material_ids=selected_material_ids)

        candidates = await hybrid_retriever.recall_and_fuse(
            queries=retrieval_queries,
            scope=scope,
            pool_top_n=50,
        )

        # ⚠️ Rerank 只用【原始 query】精排,不用变体(§6.6;当前实装也只一条原始 query)
        original_query = retrieval_queries[0] if retrieval_queries else ""
        chunks = await hybrid_retriever.rerank(
            query=original_query,
            candidates=candidates,
            top_k=10,
        )

        return _format_retrieved_chunks(chunks, query=original_query)

    return run


def build_tool_node(
    session: AsyncSession,
    *,
    selected_material_ids: list[UUID] | None,
    hybrid_retriever: HybridRetriever | None,
    use_knowledge_base: bool,
    web_search_enabled: bool,
) -> ToolNode:
    """C5 入口:state_graph.run_reflection_graph 在 build_graph 前按任务 full_inject 分流构造 retriever,
    把构造好的 retriever 透传给本函数;不再像 v1 那样每次 tool_node 调用时新建 embedder / repo。
    """
    ...
```

**`generate_draft.py` 的 `seed_retrieve` 全量读取 selected_materials 的行为**维持不变(这是正确的)**。是否全量由任务的 `full_inject` 标志决定(见 §6.10),不由系统自动判断 context 上限。

#### 6.9.1 Phase C 实装 vs 本节原草案的偏差

| 原草案 | 实装 | 原因 |
|---|---|---|
| `MultiQueryReformulator` 在 `_make_retrieval_runner` 入口展开 queries | **未实现**;`retrieval_queries` 直接进 HybridRetriever | MultiQuery 收益在 R3+R4(主题检索 + 对话)才显著,本阶段 actor 的 retrieval_queries 通常 1–2 条,先打通 R2/R3(全量注入分流 + HybridRetriever);推到 R3+R4 触发时再加 §6.2 的 reformulator |
| 每次 tool_node 调用时新建 `HybridRetriever(session, embedder, reranker)` | **state_graph.run_reflection_graph 一次构造**,透传到 `build_tool_node` | per-call 重建会让 bge-m3 / bge-reranker 模型加载跨多次调用;per-task 构造既减少开销又让 PoolScopeFilter 与 selected_material_ids 一致 |
| `retriever.rerank` 失败 → 直接抛出 | **R5 degrade**:warn 日志 + 退回 RRF 排序前 top_k | 选择 doc §9.4 ⑥ 熔断,检索失败不应让 actor 整轮 crash |
| `tools.py` 没有 `web_search_enabled` 分支 | **已加**:web 开启时 runner 调 web_search + 同样走 `<web>` 包封 | US5 联网检索 §C(联网搜索 done)同期落地 |

---

### 6.10 全量注入 vs 向量召回(审查修订:用户决策)

> **⚠️ 架构纠正**:v1.0 的 R06("seed_retrieve 改为默认 HybridRetriever")是**错的**。已选素材是用户明确要 AI 参考的,不能被向量召回漏掉。改为:**用户在选素材时显式选择是否全量注入**。

#### 6.10.1 数据模型

```python
class ArticleTask:
    selected_material_ids: list[UUID]
    full_inject: bool = True   # 默认全量;关掉则对该批素材走向量召回
```

#### 6.10.2 执行分支

| 场景 | `full_inject` | seed_retrieve 行为 | MultiQuery |
|---|---|---|---|
| 已选素材(少量精读) | `True`(默认) | 全量读 selected_materials 所有 chunk → `<kb>` 注入 | **跳过** |
| 已选素材(大量挑相关) | `False` | HybridRetriever 向量召回 Top-K(范围限定在 selected_materials) | 启用(3 变体) |
| **未选素材**(selected 为空) | 标志忽略 | **必须走向量召回**(scope=全库),全量无意义 | 启用(3 变体) |

> **说明**:大知识库或未选素材时,用户/系统可判定不走全量,此时一定走向量召回。`full_inject` 仅在"已选素材"时有效;未选素材时该标志自动忽略,强制向量召回全库。无副作用——人决定是否全量,系统不猜。

#### 6.10.3 UI

选素材旁加开关:"全量注入(适合少量精读)/ 向量检索(适合大量挑相关)"。系统**不自动判断 context 上限**,由人决定。

#### 6.10.4 向量召回的真正用途(不与全量注入冲突)

| 场景 | 走什么 | 说明 |
|---|---|---|
| 已选素材 + `full_inject=True` | seed_retrieve 全量 | 代码现状,不改 |
| 已选素材 + `full_inject=False` | HybridRetriever(scope=selected) | 在已选范围内检索 |
| R3 主题检索找素材 | HybridRetriever(scope=全库或指定目录) | 从大库发现相关素材 |
| 写作中补充检索 | HybridRetriever(scope=全库或指定) | 某论点缺证据,补查 |
| R4 对话问答 | HybridRetriever | 全量不现实,必须检索 |

### 6.11 检索评估

> **决策(2026-08-04 修订)**:评估改用**纯 Python ~30 行自写**(`app/adapters/retrieval/eval.py` + `scripts/eval_hybrid_retrieval.py`),**不引入 LlamaIndex**。
>
> 修订原因:`llama-index-core` 间接依赖 `torch + transformers + nltk + spacy + networkx + ...`,bge-m3/bge-reranker 已经在吃 FlagEmbedding 的依赖,再叠加 LlamaIndex 会让检索栈依赖图膨胀 ~1.5 GB,而 hit_rate@k / recall@k / MRR 的算法本身是 ~30 行纯数学。
>
> **API 形状对齐 LlamaIndex**:`EvalExample(query, expected_chunk_ids)` ≈ LlamaIndex 的 `(query, expected_doc_ids)`,未来若要切回 LlamaIndex 是一行替换(`generate_question_context_pairs` → 仍可作为评估集生成器)。

#### 6.11.1 实装:纯 Python evaluator

```python
# apps/api/app/adapters/retrieval/eval.py (C7 落地)
@dataclasses.dataclass(frozen=True)
class EvalExample:
    query: str
    expected_chunk_ids: frozenset[uuid.UUID]
    scope: ScopeFilter | None = None

@dataclasses.dataclass(frozen=True)
class EvalReport:
    n: int
    n_total: int
    k: int
    hit_rate_at_k: float
    recall_at_k: float
    mrr: float
    used_rerank: bool

    def meets_threshold(self, *, recall_threshold: float = DEFAULT_RECALL_K_THRESHOLD) -> bool: ...
    def summary(self) -> str: ...

DEFAULT_RECALL_K_THRESHOLD = 0.80   # 项目硬门槛(§6.11.4)

async def evaluate(retriever, examples, *, top_k=10, use_rerank=True) -> EvalReport: ...
```

**核心算法**(~30 行):

- `_hit_rank(top_k_ids, expected)` → 首个 expected id 的 0-based rank(或 None)
- `_overlap_count(top_k_ids, expected)` → |expected ∩ top-k ∩ top_k.size()|
- per-example `recall@k = overlap / |expected|`,per-example `mrr = 1/(rank+1)`(rank=None → 0)
- 空 `expected_chunk_ids` 的样例**不计入** hit_rate/mrr 分母(无正确答案不算误判)

#### 6.11.2 CLI 入口

```bash
# 评估 + 阈值门控(默认 recall@10 ≥ 0.80)
python scripts/eval_hybrid_retrieval.py \
    --eval-set var/eval/hybrid_sample.json \
    --top-k 10 \
    --threshold 0.80

# A/B 测:关掉 rerank 看纯 RRF 融合表现
python scripts/eval_hybrid_retrieval.py \
    --eval-set var/eval/hybrid_sample.json \
    --no-rerank --no-gate

# 只看报告不卡门控(dry-run)
python scripts/eval_hybrid_retrieval.py \
    --eval-set var/eval/hybrid_sample.json \
    --no-gate
```

退出码:0=PASS(达标),1=FAIL(未达阈值),2=no-ground-truth(评估集空)。

#### 6.11.3 评估集格式(`var/eval/hybrid_sample.json`)

```json
[
  {
    "query": "kotlin 协程 与 通道 的 关系",
    "expected_chunk_ids": ["<uuid>", "<uuid>"],
    "scope": null
  },
  ...
]
```

`scope` 可选:`null` = 全库;否则是 `ScopeFilter` JSON(见 §6.3)。

**不能从 chunk 内容自动挖**(circular:用检索器自己评估自己),必须**人工策划**或人工抽检 LlamaIndex `generate_question_context_pairs`(后者本阶段未启用,§6.11 修订版未包含)。

#### 6.11.4 评估指标与验收

| 指标 | 含义 | 验收 |
|---|---|---|
| `hit_rate@10`(= recall 的"有/无") | retrieved top-10 含 relevant context 的 query 比例 | 监控趋势,无硬阈值 |
| `recall@10` | 期望 chunk 在 top-10 内的召回率(mean overlap / \|expected\|) | **≥ 0.80**(项目硬门槛,§8.1) |
| `MRR` | relevant context 的倒数排名均值 | 监控趋势,无硬阈值 |

#### 6.11.5 评估流程

1. **人工/抽检**构建评估集(写 `var/eval/<name>.json`,≥30 样例才有统计意义)
2. `scripts/eval_hybrid_retrieval.py --eval-set X.json --threshold 0.80` 跑评估 + 门控
3. 调参(`HybridRetriever.rrf_k` / `pool_top_n` / `DenseRetriever.hnsw_ef_search` / rerank candidate 上限)— 见 `hybrid_retriever.py` docstring 的 **Phase C / C8 tuning knobs** 段
4. 触发 sparse 评估:若 recall@10 < 0.80 且调参无效,按 §4.3.2 评估启用 sparse

#### 6.11.6 端到端 smoke + integration marker

- `tests/unit/test_hybrid_retrieval_e2e_smoke.py`:**每次 commit 跑**,全 fake 验证 wiring 契约(任务 full_inject → state_graph 真的构造 HybridRetriever → tool_node 调用 → dense + BM25 都被触达)
- `tests/integration/test_hybrid_retrieval_e2e.py`:`@pytest.mark.integration`,**需要 live PG + FlagEmbedding 模型权重**,默认 skip;`pytest -m integration` 启用后跑真 HybridRetriever + 真 recall@10 ≥ 0.80 门槛(§6.11.4)

---

## 7. 配套能力

### 7.1 长期记忆(Memory)

**确认纳入 R1 需求**:文章生成过程中自动提取长期记忆。

#### 7.1.1 Schema

```python
# apps/api/app/infrastructure/db/models.py 新增
class MemoryORM(SQLModel, table=True):
    __tablename__ = "memories"
    memory_id: UUID = Field(default_factory=uuid4, primary_key=True)
    user_id: UUID = Field(foreign_key="users.id", index=True)
    memory_type: str  # FACT | PREFERENCE | DECISION | ENTITY
    content_md: str
    embedding: Any = Field(sa_column=Column(Vector(1024)))  # bge-m3 dense
    lexical_weights: dict[int, float] | None = Field(default=None, sa_column=Column(JSONB))  # 预留,sparse 启用时填(见 §4.2)
    source_material_id: UUID | None = Field(foreign_key="materials.material_id")
    source_chunk_id: UUID | None = Field(foreign_key="material_chunks.chunk_id")
    confidence: float = Field(default=1.0)
    created_at: datetime
    updated_at: datetime
    last_used_at: datetime | None
    version: int = 1  # 同一记忆多次更新时递增
```

#### 7.1.2 提取流程

**触发点**:文章生成 `COMPLETED` 事件触发;用户在 UI 标记"记住这条"手动触发。

```python
# apps/api/app/application/commands/extract_memory.py
class ExtractMemoryHandler:
    def handle(self, task_run_id: UUID) -> int:
        article = repo.get_article_by_run(task_run_id)
        reflection_rounds = repo.get_reflections(task_run_id)

        # 用 LLM 从 article + reflections 里识别可记忆的事实/偏好/决策
        prompt = f"""基于以下文章及其反省记录,识别应当作为长期记忆的内容:
        - 事实(FACT):客观信息,如"用户主营 SaaS 产品"
        - 偏好(PREFERENCE):用户表达过的偏好,如"用户喜欢 Markdown 风格"
        - 决策(DECISION):用户做出的选择,如"决定使用 bge-m3"
        - 实体(ENTITY):关键名词/项目名

        输出 JSON 数组,每个元素含 type / content_md / confidence。
        """
        memories = self.llm.invoke(prompt, response_format=list[Memory])

        # 写入 DB,带三档去重(借鉴 agent_core,替换原 0.95 单阈值)
        # ⚠️ 单阈值 0.95 会把"否定对"(喜欢/不喜欢,sim 0.77-0.89)误判为重复合并 → 记忆损坏。
        #    三档 + LLM 兜底解决混叠区。实测阈值(bge-m3,短句,agent_core 验证):
        #      否定对(喜欢/不喜欢)   0.77~0.89
        #      近义事实(周杰伦/周深) 0.84
        #      逐字改写重复           0.95~0.98
        # 判定逻辑(去重需用 pgvector 索引加速,不可全表算 cosine):
        #   1. SELECT memory_id FROM memories WHERE user_id=:u
        #        ORDER BY embedding <=> :new_emb LIMIT 1  -- 取 top 相似度
        #   2. top_sim >= 0.95        → AUTO_DUPLICATE(直接判重,UPDATE version+1,省 LLM)
        #   3. 0.85 <= top_sim < 0.95 → NEEDS_JUDGE(交 LLM 判 is_duplicate)
        #      —— 这段是"真重复 vs 否定/近义"混叠区,只能 LLM 区分
        #   4. top_sim < 0.85 / 无召回 → NEW(INSERT 新行)
        # LLM 判定失败 → 默认不当重复(返 False,宁可多存不可误删)
```

#### 7.1.3 去重阈值配置

```python
class DedupConfig:
    enabled: bool = True
    auto_threshold: float = 0.95   # ≥ 此值直接判重,不调 LLM
    judge_floor: float = 0.85      # 此值~auto_threshold 之间交 LLM 判
    top_k: int = 1                 # 只取最相似的 1 条比对
```

阈值依据见 §7.1.2 注释(bge-m3 实测)。切换 embedding 模型后需重新校准。

#### 7.1.4 检索复用(dense-only)

> **⚠️ Memory 检索只走 dense 路,不走 BM25 路**。理由:`bm25_terms.chunk_id` 外键指向 `material_chunks`,而 memory 行不在该表(在 `memories` 表),BM25 倒排套不上。
>
> - **dense 路**:复用——`memories.embedding` 自带 Vector(1024),scope filter 加 `memory_types`;
> - **BM25 路**:仅对 `material_chunks` 生效,Memory 不参与;
> - 若未来需要 Memory 关键词召回,另建 `memory_bm25_terms`(独立 FK 指向 memories),当前不做。

Memory 检索 = `HybridRetriever` 的 dense 单路(关闭 BM25 + 关闭 rerank,或按需)。

### 7.2 多格式文档(MarkItDown)

**确认纳入**:MarkItDown 作为第四个 adapter,落地见 §3.4。

**触发场景**:

- 用户上传 PDF / DOCX / PPTX / XLSX 文件;
- 走 `MarkitdownParser.convert()` → 输出 Markdown → 走 `MarkdownParser.parse()` → 写入 chunk;
- 失败 fallback 到 `import_error`。

### 7.3 文章级素材溯源(审查修订 P11)

> **⚠️ 澄清"段落级引用退役"与"写作时溯源"的区别**
> §1.2 说段落级引用(`paragraph_citations` 表)已在 migration 0007 退役——那是指"文章**每个段落** → chunk"的细粒度边表。但 R3/R4 写作时要"不断检索素材",且需求文档要求"每篇文章可追溯来源依据"。这两者不矛盾:**退役的是段落级边,不是文章级溯源。**

**本文档决定:保留文章级(粗粒度)素材溯源,不恢复段落级边表。**

```python
# ArticleVersion 表新增字段(文章级,非段落级)
class ArticleVersionORM:
    ...
    used_chunk_ids: list[UUID] = Field(sa_column=Column(ARRAY(UUID)))  # 写作时实际检索命中的 chunk
    used_material_ids: list[UUID] = ...  # 从 used_chunk_ids 反查得来
```

- 写作时 `HybridRetriever.retrieve()` 返回的 chunk_id 累积写入 `used_chunk_ids`;
- 前端展示"本文依据"时,按 `used_chunk_ids` → `material_chunks` → `materials` 反查来源;
- **不**做段落↔chunk 的精确映射(那需要恢复 paragraph_citations,成本高、价值有限)。

若未来产品确实要求"点段落看依据",再评估恢复段落级边表(可从 `_retired_domain_citation/` 的旧实现起步)。

### 7.4 Web 搜索(不在本文档范围)

Web 搜索 tool 已落地(方式 C,执行真实搜索 → reflect/rewrite 消费),见 memory `craftink-web-search-done`。本文档不重复决定。

---

## 8. 实施路线

### 8.1 Phase 总览

| Phase | 目标 | 关键产物 | 验收 |
|---|---|---|---|
| **A. 分片升级** | 替换 token 估算、加 overlap、加 tree-sitter、加 MarkItDown | `MarkdownParser` 升级版 / `TreeSitterParser` / `MarkitdownParser` | 单测:中英文 chunk 大小边界 / overlap 切分正确 / 代码按符号切分 |
| **B. 向量化迁移 + 全量 re-import** | bge-m3 替换 HashBasedEmbedder,维度 256→1024,**全量重新解析素材**(非 re-embed),只用 dense,BM25 物化表(sparse 不采用) | `BgeM3Embedder` / `BgeReranker` / migration 0026-0027 / reimport_all Celery 任务 | 单测:embed dense 输出 / 双列过渡可回滚 / BM25 倒排写入与查询 |
| **C. 检索栈搭建** | HybridRetriever + RRF + Rerank 端到端 | `apps/api/app/adapters/retrieval/` 全部新模块 / tools.py 改造 / recall@10 评估脚本 | 集成测试:在评估集上 recall@10 ≥ 0.80(评估集构建见 §9.1 P18) |
| **D. Memory** | 长期记忆提取 + 检索复用 | `MemoryORM` / `ExtractMemoryHandler` / Memory 检索接入 | 单测 + 集成:文章完成后自动写 memory;新一轮任务开始时检索相关 memory |
| **E. 大纲/审核状态机** | 满足 R3:主题 → 检索 → 大纲 → 审核 → 返工 → 写作 | `topic_search_graph` 新状态机 / LangGraph `interrupt` / PostgresSaver checkpoint | E2E:主题 → 大纲 → 用户审核 → approve → 写作完成 → 每个段落都有引用 chunk |
| **F. 对话问答 → 文章** | 满足 R4 | `chat_turn_graph` / `summarize_to_outline_graph` | E2E:对话 5 轮 → 触发总结 → 进入 E 流程 |

### 8.2 Phase A 详细里程碑

```
A0. migration 0025:material_chunks 加 metadata JSONB 列(默认 '{}'),存代码 chunk 的
    file_path / language / symbol_name / symbol_kind / start_line / end_line / parent_symbol
    (见 §3.7)。文本 chunk 留空。此列必须先于 A3(tree-sitter)存在,否则代码 chunk 元数据无处落库。
A1. 在 MarkdownParser 中替换 token 估算为 bge-m3 tokenizer(AutoTokenizer.from_pretrained)
A2. 实现 overlap 切分(基于 jieba 句号位置)
A3. 引入 tree-sitter,实现 TreeSitterParser(支持 python/typescript/javascript/go/rust/java);
    产出的代码 chunk 带 metadata,写入 A0 新增的列
A4. 引入 MarkItDown,实现 MarkitdownParser
A5. 更新 ImportMaterialHandler 路由,新增 TreeSitterParser 与 MarkitdownParser 分支;
    chunk 写入时按类型填充 metadata(代码 chunk 必填,文本 chunk 留空)
A6. 单测覆盖各 parser 边界 + metadata 写入/读取
```

### 8.3 Phase B 详细里程碑

> **⚠️ 审查修订(P1):B 阶段不是"re-embed",而是"全量 re-import"**
> Phase A 改了 chunking 策略(800→512+overlap、代码函数级),旧 chunk content 边界已失效。Phase B 不能对旧 chunk re-embed,必须**用新分片策略重新解析全部素材**。详见 §4.4。

```
B0. 【实测先行】单测 bge-m3 CPU 推理速度,校准 §5.1 资源表(否则耗时预估失真)
B1. 实现 BgeM3Embedder(FlagEmbedding)
B2. 实现 BgeReranker(FlagEmbedding FlagReranker)
B3. 改造 EmbeddingService:删除 HashBasedEmbedder,默认注入 BgeM3Embedder
B4. migration 0026:新增 embedding_v1024 列 + word_dictionary/bm25_terms 表(双列过渡,不 TRUNCATE,见 §4.4.1;sparse_lexical 本阶段不建)
B5. worker_init hook 加载 bge-m3 + bge-reranker
B6. Celery 任务 reimport_all_materials:全量重新解析素材 + 新维度嵌入 + 写倒排表(见 §4.4.2)
B7. 后台跑 reimport,提供进度查询 + 断点续跑
B8. 验证 embedding_v1024 填满 → migration 0027 切流:重建 HNSW + 删旧列(见 §4.4.3)
B9. 单测覆盖:embed dense 输出正确 / BM25 倒排写入与查询 / BM25 计算正确 / 双列过渡可回滚
```

### 8.4 Phase C 详细里程碑

```
C1. 实现 ScopeFilter dataclass
C2. 实现 BM25Retriever(sparse 检索路本阶段不采用,见 §4.3;SparseRetriever 预留不实现)
C3. 实现 RRF 算法
C4. 实现 HybridRetriever facade
C5. 改造 tools.py:_make_retrieval_runner 定位为补充检索工具(不替代 seed_retrieve)
C6. ArticleTask 加 full_inject 标志;seed_retrieve 按 full_inject 分流(全量 / HybridRetriever)
C7. 评估脚本:用 LlamaIndex evaluation 子模块构建评估集 + 算 recall@10 / MRR(见 §6.11)
C8. 调参:scope filter / MultiQuery 数量 / RRF k
```

### 8.5 关键依赖

> **⚠️ 审查修订(P9/P10/P15)**

| Phase | 新增依赖 | 说明 |
|---|---|---|
| A | `transformers`(AutoTokenizer,复用 FlagEmbedding 依赖)`jieba` | bge-m3 tokenizer 切 chunk;核心分词,轻量。LLM 注入用 `tiktoken`(o200k_base,复用 agent_core SimpleTokenCounter) |
| A | `tree-sitter` + 各语言独立 grammar(`tree-sitter-python`/`tree-sitter-typescript`/…)或 `tree_sitter_language_pack` | ⚠️ **不用** `tree-sitter-languages`(已过时,见 §3.3) |
| A | `markitdown`(核心,**不带 `[all]`**) | ⚠️ `markitdown[all]` 会拉入 pdfminer/pptx/docx + 可能的 OCR(torch),镜像膨胀 GB 级。按需格式单独装 extra(`markitdown[pdf]` 等) |
| B | `FlagEmbedding`(含 BGEM3FlagModel + FlagReranker,一个库搞定 emb+rerank,见 §5.1.1) | ⚠️ **依赖验证(P10)**:FlagEmbedding + 已有 langchain 链路都依赖 `transformers`+`torch`,版本约束可能冲突。Phase B 初**必须跑 `pip-audit` / 锁版本验证**。不引入 sentence-transformers(§5.1.1) |
| C | `llama-index-core`(仅 evaluation 子模块,§6.11) | 算 recall/MRR + 生成评估集;不引 retriever/index 抽象 |
| D | 无新依赖 | — |
| E | `langgraph-checkpoint-postgres` | LangGraph 官方 checkpoint store |

> **附加(P17,修订:复用 HF cache,不重复下载)**。本项目生产部署**不用 Docker**(宿主机 venv + systemd 直跑)。模型文件走标准 HuggingFace cache,**复用 agent_core 已下载的 bge-m3,不重复下载**:
>
> | 模型 | 状态 | 位置 |
> |---|---|---|
> | **bge-m3**(6.4G,缓存含 sparse_linear.pt + colbert_linear.pt) | ✅ **已有**(agent_core 下载) | `~/.cache/huggingface/hub/models--BAAI--bge-m3/` |
> | **bge-reranker-v2-m3**(~2G) | ❌ 需新下载 | 同上目录结构 |
>
> - **FlagEmbedding(craftInk)与 sentence-transformers(agent_core)默认读同一份** `~/.cache/huggingface/hub/`,零配置共享,bge-m3 无需重新下载;
> - craftInk 第一阶段只用 dense(`return_sparse=False`),但缓存的 `sparse_linear.pt` 已就位——**未来启用 sparse 路(§4.3.3)时无需额外下载**;
> - **只需新下载 bge-reranker-v2-m3**(首次 `FlagReranker('BAAI/bge-reranker-v2-m3')` 自动拉取 ~2G);
> - 模型升级 = `huggingface-cli download BAAI/bge-m3 --revision <tag>` 或删除 cache 重新加载;
> - 生产部署前确认 `~/.cache/huggingface/hub/` 在持久化磁盘(非临时卷),避免重启丢模型。
>
> 不存在"镜像膨胀"成本(原 P15 的镜像分析作废,仅保留 `markitdown` 按需 extra 的建议)。

---

## 9. 风险与权衡

### 9.1 已知风险

| 风险 | 触发条件 | 缓解措施 |
|---|---|---|
| **bge-m3 中文检索不达标** | 内部术语 / 黑话 / 长尾词 | 评估脚本监控 recall@10;**<0.80 且调参无效时启用 bge-m3 sparse**(§4.3.3) |
| **全量 re-import 耗时长** | 千万级 chunk(见 §4.4.4) | 后台 Celery 任务流式跑,失败重试,断点续跑,提供进度查询 |
| **FlagEmbedding CPU 推理慢** ⚠️(提级) | 大批量 embedding 调用 / 实时检索 query 编码 | **§5.1 数字待实测校准**;短期 batch=32 + INT8;长期 TEI sidecar(§5.5) |
| **rerank 实时延迟超标** ⚠️ | CPU 上 ~100ms/pair,Top-50 → ~5s | R4 对话场景优先:减 MultiQuery 到 2 / 候选降到 30 / reranker 上 GPU |
| **pgvector HNSW + scope 过滤召回不足** ⚠️ | scope 小 / ef_search 不足 | §6.3 已给调优方案(ef_search=100 / 小 scope 走顺序扫描 / iterative_scan) |
| **依赖冲突(transformers/torch)** ⚠️ | FlagEmbedding + langchain 都依赖 transformers+torch | Phase B 初跑 pip-audit 锁版本(§8.5);不引 sentence-transformers;**特别留意 transformers 5.x 兼容性,见 §5.2 约束 + P19 silent degrade 风险** |
| **jieba 词典缺术语** | 项目内部代号 / 行业专有名词 | 提供 `craftInk_terms.txt` 用户词典加载接口 |
| **PostgreSQL 倒排表膨胀** | BM25 单 chunk 词项行多 | 查询时过滤低频词(`df<2`,见 §4.3.5);定期 VACUUM |
| **RRF 某路召回为空** | query 纯语义,BM25 零命中 | 空路不参与 RRF(不报错),退化为 dense 主导;不强制补齐 |
| **bge-m3 模型版本升级** | BAAI 发布新版本 | pin 版本 `bge-m3@<commit>`,升级走完整 re-import 流程(§4.4) |
| **Memory 提取误判** | LLM 提取噪声记忆 | `confidence < 0.5` 的不自动写入;提供用户删除入口 |
| **评估集缺失(无法算 recall)** ⚠️(P18) | Phase C 验收需 ground truth | 用 LlamaIndex `generate_question_context_pairs` 自动生成(§6.11.2)+ 人工抽检;长期从历史成功任务挖掘 |
| **rerank silent degrade 被静默吞** ⚠️(2026-08-04 新增,P19) | transformers 5.x / FlagEmbedding 兼容性破坏 → `compute_scores` raise → HybridRetriever.rerank R5 降级为 RRF 顺序 → `used_rerank=true` 但 `rerank_score=null` | ① `pyproject.toml` pin `transformers>=4.46,<5`(§5.2);② 路由 `used_rerank` 改成从 `rerank_score is not None` 派生(§6.6);③ 上线前必须用 `scripts/e2e_phase_c_real.py` 真跑 rerank 用例,断言 rerank_score 非 null + 顺序与 RRF 不同;memory `craftink-rerank-silent-degrade` |

### 9.2 不做的权衡

| 不做 | 原因 |
|---|---|
| 不切到独立向量库(Qdrant/Milvus) | pgvector + HNSW 在 100 万级 chunk 内足够 |
| 不切到独立检索引擎(Elasticsearch/OpenSearch) | PG 已具备 BM25 物化表能力 |
| 不引入 LlamaIndex/Haystack **全栈** | retriever/index/queryengine 与 LangGraph + clean architecture 冲突;但 LlamaIndex evaluation 子模块可用(§6.11) |
| 不部署 TEI sidecar 起步 | 规模未到,运维成本不划算 |
| 不启用 colbert 多向量 | 索引体积 10-50 倍,投入产出比低 |
| 不训自定义 tokenizer | 你用商业 LLM,tokenizer 必须对齐 API |
| 不存 bge-m3 sparse 在 JSONB 列 | 失去索引价值,退化为对象存储 |
| **第一阶段不采用 sparse 检索路** | 与 jieba BM25 职责重叠,query forward 成本高,有 reranker 兜底;详见 §4.3 |
| 不接 ParadeDB sparsevec | AGPL-3.0 商用传染风险 |

### 9.3 升级路径(条件触发)

| 当前 | 升级条件 | 升级为 |
|---|---|---|
| FlagEmbedding in-process | chunk > 100 万 或 worker CPU 持续 > 80% | TEI sidecar(GPU 优先) |
| pgvector Vector(1024) | chunk > 1000 万 | 评估 Qdrant |
| jieba BM25 | 出现大量不规则词命中失败 | 评估 SPLADE / ColBERTv2;或启用 bge-m3 sparse(§4.3.3) |
| MultiQuery 3 个变体(已修订) | LLM 调用成本仍高 | 减到 2,或对话场景直接单 query |
| 自写 HybridRetriever | 代码维护成本 > 引入框架收益 | 评估 LlamaIndex retriever 替换(仅 retriever 子模块) |

### 9.4 召回耗时优化策略(审查新增)

> 正常检索 ~7s(§6.7)。以下针对**分钟级**拖慢场景的优化,按 ROI 排序。

**分钟级拖慢的触发场景**:
- rerank 候选过多(如临时调到 Top-200+,50+ 秒);
- MultiQuery + GLM API 限流/排队重试;
- 巨型 scope 的 dense 召回统计信息过期 → planner 选错路径;
- CPU 推理队列堆积(多并发检索抢同一 worker);
- BM25 倒排 query 词过多 → SUM 聚合行数爆炸。

**优化手段**:

| # | 手段 | 效果 | 适用 |
|---|---|---|---|
| ① | **两阶段检索**(先 dense Top-50 立即返回粗结果,后台异步 rerank 精修替换) | 体验从"等 7s"到"1s 出结果" | 对话/实时 |
| ② | **结果缓存**(同 `(query, scope)` 缓存 Top-10,Redis TTL 1h)+ **query embedding 缓存**(同 query 不重复 forward) | 命中后 ~0ms | 知识库不常变,命中率高 |
| ③ | 降配(MultiQuery 3→2、rerank 候选 50→30) | 省 30-50% | 对话场景 |
| ④ | **reranker 加速**(bge-reranker 转 ONNX INT8,`optimum`;或换 FlashRank ~30ms/pair) | rerank 快 2-3 倍 | 全场景 |
| ⑤ | 并发控制(worker 内检索信号量限并发 + 独立 Celery 队列不与导入抢资源) | 防堆积 | 多并发 |
| ⑥ | **超时熔断 + 降级**(检索硬超时 30s,超时退化为 dense-only 快速召回,跳过 rerank,返回部分结果) | 保证不卡死 | 所有 |
| ⑦ | 索引(SQL:HNSW ef_search + iterative_scan + 定期 ANALYZE;BM25 限制 query 词数) | 防退化 | 大 scope |

> **⑥ 实装状态(2026-08-05)**:本项**未实装**。用户决策暂不加——不加仅「慢不崩」(rerank 有 `MAX_RERANK_CANDIDATES=512` 输入维度兜底,默认 pool_top_n=50 → 5s 不痛;最坏 ~51s 可预估,不 crash / 不数据错误)。等真触发超时(pool_top_n 调爆 + CPU 抢占)再加:rerank 加 `asyncio.wait_for` + `asyncio.to_thread` 超时降级为 **RRF 顺序**(非本表字面 dense-only——rerank 输入已是 RRF pool,降级复用 RRF 不浪费召回,且与 §6.6 R5 契约一致;路由 `used_rerank` 从 `rerank_score` 派生会自动反映降级)。详见 `docs/phase-c-glm-audit_20260804.md` §3.2 F4。

**建议**:**① + ② 为标配**(两阶段 + 缓存),几乎覆盖所有分钟级场景;③④⑥ 按场景叠加。

---

## 10. 决策记录

### 10.1 已确认决策(2026-08-02)

| # | 决策 | 选项 |
|---|---|---|
| D01 | Embedding 推理部署 | FlagEmbedding in-process + CPU 量化 |
| D02 | Reranker 推理部署 | FlagEmbedding FlagReranker in-process(与 D23 一致,一个库搞定 emb+rerank) |
| D03 | sparse 向量存储 | **不采用**(dense + BM25 两路足够,与 BM25 重叠,见 §4.3) |
| D04 | BM25 存储 | PostgreSQL 物化表 + 增量更新 |
| D05 | 多格式文档导入 | MarkItDown(微软,MIT) |
| D06 | Embedding 模型 | BAAI/bge-m3,1024 维 |
| D07 | Reranker 模型 | BAAI/bge-reranker-v2-m3 |
| D08 | RAG 框架 | 不引入 |
| D09 | LLM 推理 | 不变(ProviderAdapter + 商业 API) |
| D10 | HashBasedEmbedder | 删除,不保留兼容 |
| D11 | pg_trgm.similarity | 不再用,改 jieba BM25 |
| D12 | len(text)//4 token 估算 | **分层**:chunk 切分用 bge-m3 tokenizer;LLM 注入用 **o200k_base**(复用 agent_core SimpleTokenCounter,实测对 GLM 中文 +27-40%),见 §3.2/§3.2.1 |
| D13 | 代码分片 | tree-sitter 函数/类级,带元数据 |
| D14 | chunk 大小 | max 512 token,overlap 80 token |
| D15 | 中文分词 | jieba + 自定义词典接口 |
| D16 | 检索召回融合 | RRF k=60 |
| D17 | 粗排召回数 | 每路 50 |
| D18 | 精排输出数 | 10(可配) |
| D19 | MultiQuery 变体数 | 3(修订:5→3;仅向量召回路径启用,full_inject=True 跳过) |
| D20 | colbert 多向量 | 第一阶段不启用 |
| D21 | 长期记忆 | 纳入范围,新表 MemoryORM |
| D22 | ParadeDB | 不引入(许可证风险) |
| D23 | Embedding 加载库 | **FlagEmbedding**(非 sentence-transformers)——官方适配最优 + 一个库搞定 emb+rerank + sparse 升级零迁移(§5.1.1) |
| D24 | 检索评估工具 | **LlamaIndex evaluation 子模块**(仅 `llama-index-core`,非全栈)——算 recall/MRR + 生成评估集,不引框架抽象(§6.11) |
| D25 | transformers 版本约束 | **`<5`**(>=4.46,<5),为兼容 FlagEmbedding 1.4.0 的 `XLMRobertaTokenizer.prepare_for_model` 调用(§5.2 / §6.6 / §9.1 P19);FlagEmbedding 发 transformers-5.x 兼容版本后再放开 |

### 10.2 已确认不再使用

| # | 旧技术 | 替代 |
|---|---|---|
| R01 | HashBasedEmbedder | BgeM3Embedder |
| R02 | pg_trgm.similarity | jieba BM25(bge-m3 sparse 本阶段不采用,见 §4.3) |
| R03 | len(text)//4 估算 | bge-m3 tokenizer(chunk)+ o200k_base(LLM 注入) |
| R04 | 文件级代码包装 | tree-sitter 函数级切分 |
| R05 | tools.py placeholder runner | HybridRetriever 真实实现 |
| R06 | generate_draft.py seed_retrieve 全量读取 | **维持全量**(代码现状正确);新增 `full_inject` 标志由用户选是否全量(§6.10);HybridRetriever 仅用于 full_inject=False / 主题检索 / 补充检索 / 对话问答 |

### 10.3 待观察决策(评估后确认)

| # | 待观察 | 触发评估 |
|---|---|---|
| W01 | bge-m3 中文检索 recall | Phase C 评估脚本 |
| W02 | bge-reranker 精排耗时 | Phase C 性能测试 |
| W03 | re-import 全量耗时(含 re-chunk + re-embed) | Phase B 跑全量时记录,校准 §4.4.4 预估 |
| W04 | jieba 词典覆盖度 | 长期监控零命中 query 比例 |
| W05 | bge-m3 CPU 推理实测速度 | Phase B 初(B0),校准 §5.1 资源表 |
| W06 | rerank 阈值 0.3 是否合理 | Phase C,在真实数据上测 sigmoid 分布 |
| W07 | o200k_base 与各 provider API 实际计费偏差 | 接入后对比本地估算 vs API 返回 prompt_tokens,校准 SimpleTokenCounter 启发式回退系数 |
| W08 | 是否启用 sparse 检索路 | Phase C 评估:若 dense+BM25 recall@10 不达标且出现 sparse 能补的 bad case,则按 §4.3.3 升级 |

---

## 11. 引用

- [architecture.md](architecture.md) — 系统架构总览,DDD / Celery / LangGraph 状态机
- [requirements.md](requirements.md) — 30 FR + 10 SC 需求基线
- [specs/001-craftink-mvp/data-model.md](../specs/001-craftink-mvp/data-model.md) — 数据库表 schema
- [specs/001-craftink-mvp/plan.md](../specs/001-craftink-mvp/plan.md) — pgvector + pg_trgm 选型历史
- [apps/api/alembic/versions/0004_align_embedding_dim_256.py](../apps/api/alembic/versions/0004_align_embedding_dim_256.py) — 维度变更 migration 参考模板
- Memory `craftink-langchain-refactor-progress` — 已迁 langchain_core,本文档不重复
- Memory `craftink-reasoning-normalization` — ProviderAdapter 现状
- Memory `craftink-web-search-done` — Web 搜索已落地,不在本文档范围
- BGE-M3 官方仓库:https://github.com/FlagOpen/FlagEmbedding (Apache 2.0)
- bge-reranker-v2-m3:https://huggingface.co/BAAI/bge-reranker-v2-m3 (MIT)
- FlagEmbedding Python:https://github.com/FlagOpen/FlagEmbedding (Apache 2.0)
- tiktoken:https://github.com/openai/tiktoken (MIT)
- tree-sitter:https://tree-sitter.github.io/tree-sitter/ (MIT)
- jieba:https://github.com/fxsjy/jieba (MIT)
- MarkItDown:https://github.com/microsoft/markitdown (MIT)
- pgvector:https://github.com/pgvector/pgvector (PostgreSQL License)
- pg_trgm:PostgreSQL contrib(PostgreSQL License)
- sentence-transformers:https://www.sbert.net/(Apache 2.0)——**本方案不采用**(§5.1.1 选 FlagEmbedding),仅 agent_core 在用,列此供参考

---

**文档版本**:v1.3(v1.0 初版 → v1.1 GLM 审查 → v1.2 full_inject+sidecar+成本 → v1.3 砍 sparse 改 dense+BM25 两路;完整触发条件见文末 §13 后)

---

## 12. 审查修订记录(v1.1 初版审查 → v1.2/v1.3 迭代)

> 本节记录 GLM(当前模型)对 MiniMax 所写 v1.0 的独立审查结果与已落地修订。每条标注问题编号、所在章节、修订摘要。

### 12.1 已修订的硬伤(实施会卡住 / 性能灾难)

| 编号 | 问题 | 修订章节 | 修订内容 |
|---|---|---|---|
| **P1** | 迁移策略只 re-embed 不 re-chunk,旧 chunk 边界已失效 | §4.4 / §8.3 | 重写为"双列过渡 + 全量 re-import",re-chunk 与 re-embed 原子执行 |
| **P2** | rerank 对 MultiQuery 每个变体都跑 → 500 pair / 50s | §6.1 / §6.6 / §6.9 | 明确"rerank 只用原始 query",架构图+代码+runner 三处统一 |
| **P3** | sparse 召回的 query 编码成本被隐藏 | §4.5 / §6.4 / §6.7 | 已标注;且 **sparse 路本阶段整体砍除**(见 §4.3),query 编码成本随之消失 |
| **P4** | pgvector HNSW + WHERE scope 过滤召回率陷阱 | §6.3 | 补 ef_search=100 / 小 scope 顺序扫描 / iterative_scan 调优 |
| **P5** | TRUNCATE 造成不可用窗口,且与 §9.1 "双写"自相矛盾 | §4.4 / §9.1 | 统一双列过渡方案,删 TRUNCATE,消除矛盾 |

### 12.2 已修订的中等问题(踩坑)

| 编号 | 问题 | 修订章节 |
|---|---|---|
| **P6** | tiktoken cl100k 是 GPT-4 tokenizer,与 GLM 计费脱节 | §3.1 / §3.2(加用途边界说明) |
| **P7** | worker 内存是同进程累加(~7GB),非分开 | §5.1(补总预算 + concurrency=1) |
| **P8** | bge-m3 CPU 速度偏乐观(80ms/80ms 不现实) | §5.1(标待实测 + 实测值) |
| **P9** | tree-sitter-languages 已过时 | §3.3 / §8.5(改独立 grammar 包) |
| **P10** | FlagEmbedding + sentence-transformers + langchain 依赖冲突 | §8.5(加 pip-audit 验证) |

### 12.3 已修订的小疏漏

| 编号 | 问题 | 修订章节 |
|---|---|---|
| **P11** | 段落引用退役 vs 写作溯源需求矛盾 | §7.3(新增文章级 used_chunk_ids 方案) |
| **P12** | word_dictionary.df 增量维护逻辑缺失 | §4.3.5(新增) |
| **P13** | 停用词 / 低频词处理缺失;低权重物理删破坏一致性 | §4.3.5 |
| **P14** | RRF 某路召回为空无 fallback | §9.1 风险表 |
| **P15** | markitdown[all] 镜像膨胀 | §8.5 |
| **P16** | Memory 去重全表算 cosine | §7.1.2(加 pgvector 加速) |
| **P17** | 模型缓存 / Docker 镜像策略缺失 | §8.5 |
| **P18** | recall 评估集来源未说 | §9.1 风险表 |
| **P19** | 注入 LLM 的 chunk token 预算未定 | §6.7(加 token 预算 + 裁剪策略) |
| **P20** | reranker 阈值 0.3 语义待验证 | §6.7 / §10.3 W06 |

### 12.4 文档内部错误

| 编号 | 错误 | 状态 |
|---|---|---|
| **E1** | §3.4 `markitown_parser.py` typo | ✅ 已修 |
| **E2** | §4.4 TRUNCATE vs §9.1 双写矛盾 | ✅ 已修(随 P5) |
| **E3** | §6.1/6.6/6.9 rerank query 不一致 | ✅ 已修(随 P2) |
| **E4** | §11 tree-sitter 链接缺空格 | ✅ 已修 |

### 12.5 v1.1 审查后维持的技术选择

以下 v1.0 决策经 v1.1 审查**确认合理**(部分在 v1.2/v1.3 进一步精确化):
- bge-m3 / bge-reranker-v2-m3 / 1024 维 / jieba BM25(倒排表)/ RRF k=60 / MarkItDown / 不启用 colbert —— 维持;
- FlagEmbedding in-process —— 维持并精确化(v1.2 加 D23,含 FlagReranker 一个库搞定);
- RAG 框架 —— 精确化为"全栈不引,LlamaIndex evaluation 子模块可用"(v1.2 加 D24)。

### 12.6 v1.2-v1.3 迭代修订记录(非 v1.1 审查问题,后续决策)

| 版本 | 修订 | 章节 |
|---|---|---|
| v1.2 | **full_inject 选项**:已选素材全量注入由用户决定,seed_retrieve 维持全量(纠正 v1.0 R06) | §6.10 |
| v1.2 | **sidecar 分析**(成本+技术),当前暂缓 in-process | §5.5 |
| v1.2 | **成本清单**补到 §13;**不引入 Docker**(宿主机 venv) | §13 / §8.5 |
| v1.2 | **bge-m3 复用 agent_core HF cache**(6.4G,免重下) | §8.5 |
| v1.2 | **agent_core 借鉴**:三档去重(替换 0.95 单阈值)、维度强校验、api 进程 lazy load、向量文档分离 | §7.1.2 / §4.2 / §5.4 / §4.3.4 |
| v1.3 | **sparse 检索路砍除**(dense+BM25 两路),保留决策记录 | §4.3 |
| v1.3 | **FlagEmbedding 选型权衡**(D23,FlagReranker 统一) | §5.1.1 / §5.2 |
| v1.3 | **tokenizer 分层**:chunk 用 bge-m3 tokenizer,LLM 用 o200k_base(实测对 GLM 中文 +27-40%) | §3.2 / §3.2.1 |
| v1.3 | **LlamaIndex evaluation 子模块**(D24,仅算指标/评估集) | §6.11 |

---

## 13. 实施成本清单(按成本降序,2026-08-02 补充)

> 本项目生产部署**不用 Docker**(宿主机 venv + systemd),故无"镜像膨胀"项。以下为各成本项量化,降序排列。

| 排名 | 成本项 | 量级 | 类型 | 累积性 | 降本手段 |
|---|---|---|---|---|---|
| **①** | **bge-m3 + reranker 常驻内存** | **7 GB/worker**(INT8)/ 13 GB(FP32) | 内存 | N worker 翻倍 | worker concurrency=1;未来内存紧张时拆 sidecar(§5.5,当前暂缓) |
| **②** | **宿主机模型文件** | **~2 GB 新增**(bge-m3 6.4G **复用 agent_core HF cache**,只需新下 reranker ~2G) | 磁盘 | 一次性 | 复用 `~/.cache/huggingface/hub/`,见 §8.5 |
| **③** | DB dense 向量 | 4 KB/chunk → 400 MB / 10万 chunk | 磁盘 | 随 chunk 线性 | 超 100 万 chunk 评估分区 |
| **④** | DB BM25 物化表 | 1.6 KB/chunk → 160 MB / 10万 | 磁盘 | 随 chunk 增 | 查询时过滤低频词(不物理删) |
| **⑤** | 全量 re-import 迁移耗时 | 10万 chunk ≈ 2.6-5 小时(CPU) | 时间 | 一次性(换模型重跑) | 双列灰度 + 夜间低峰 + 断点续跑 |
| **⑥** | 实时检索 query 编码 | ~0.9s/次(3 变体 CPU) | CPU | 每次检索 | query embedding 缓存(§9.4 ②) |
| **⑦** | rerank 延迟 | ~5s/次(Top-50 CPU) | CPU | 每次检索 | 两阶段 + ONNX 量化(§9.4 ①④) |
| **⑧** | MultiQuery LLM 调用 | 1 次 GLM/检索 | API 费用 | 每次检索(仅向量召回路径) | full_inject=True 跳过;对话场景减到 2 |
| **⑨** | DB 行数膨胀 | BM25 倒排 10万 chunk ≈ 数百万行 | 磁盘 | 要定期 VACUUM | VACUUM ANALYZE 定期跑 |

**单机起步成本(1 worker,10 万 chunk)**:
- 内存 **≥ 10 GB**(INT8)或 ≥ 16 GB(FP32);
- 磁盘 **~3 GB 新增**(bge-m3 复用 agent_core HF cache,只新增 reranker ~2G + DB ~1G);
- 另需 PG / Redis / MinIO / api / web 本身的占用。

**最大杠杆是 ①**:worker 扩容时内存翻倍最痛。当前暂用 in-process;未来上 2+ worker 且内存紧张时再拆 sidecar(§5.5)。

---

**文档版本**:v1.3(2026-08-02;版本演进见 §11 后 / §12.6)
**下次评审触发条件**:Phase B 实测 CPU 速度(W05)/ Phase C 评估完成(是否启用 sparse,§4.3.2)/ 内存紧张触发 sidecar(§5.5)/ 维度变更迁移完成 / chunk 量级跨过 100 万