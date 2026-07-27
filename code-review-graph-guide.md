# code-review-graph 安装与使用操作文档

> 持久化、增量式的代码知识图谱。用 Tree-sitter 解析代码库,构建结构图(函数/类/文件 + 调用/依赖/测试关系),提供 token 友好、上下文感知的代码审查、影响分析、架构总览、语义搜索能力。
>
> 本文档基于本机实测(`uvx` MCP server 方式)+ 官方 docs section 整理。当前图状态:**2983 节点 / 40377 边 / 501 文件**,语言 python / tsx / typescript / javascript / bash / sql。

---

## 1. 它解决什么问题

传统 Grep/Glob/Read 探索代码:慢、费 token、看不到结构关系(谁调用了它、改这个文件的爆炸半径、有没有测试覆盖)。

code-review-graph 把这些预计算成图,直接给:
- **改动审查**:git diff → 受影响函数/flow + 风险评分
- **影响半径**:改一个文件,几跳之内谁会挂
- **结构关系**:callers / callees / imports / tests / 继承
- **架构总览**:community 检测(模块边界)、hub/bridge 节点
- **语义搜索**:按含义找符号(不只是关键词)

项目级约束(见 `CLAUDE.md`):**探索代码先用 graph 工具,只有 graph 覆盖不到时才回退 Grep/Glob/Read。**

---

## 2. 前置依赖

| 依赖 | 说明 |
| --- | --- |
| **uv** | 本项目用 `uvx` 起 MCP server,必须装。macOS: `brew install uv` 或 `curl -LsSf https://astral.sh/uv/install.sh \| sh` |
| Git | 图基于 git diff 做增量更新和改动审查,必须装 |
| Python | `uvx` 自带隔离环境,**不需要** 全局 Python |

> 不需要全局 `pip install code-review-graph`。MCP server 跑在自己的隔离环境里(见下)。

---

## 3. 安装

### 3.1 MCP server 方式(本项目采用,Claude Code 内直接调用工具)

在项目根 `.mcp.json` 配置:

```json
{
  "mcpServers": {
    "code-review-graph": {
      "command": "uvx",
      "args": [
        "--with", "sentence-transformers",
        "code-review-graph",
        "serve"
      ],
      "cwd": "/Users/fanyunxu/Desktop/myproject/craftInk",
      "type": "stdio"
    }
  }
}
```

说明:
- `uvx code-review-graph serve` 会在 `~/.local/share/uv/tools/code-review-graph/` 建立持久工具环境,后续 `uvx` 复用它(不会每次重下)。
- `--with sentence-transformers`:**固化本地 embedding 依赖**(见 §5)。本机实测:不加这行,sentence-transformers 装不进 server 环境,语义搜索会 fallback 到关键词。
- `cwd` 指向项目根,图数据存在项目的 `.code-review-graph/` 目录下(随仓库走)。

> **本机已固化**:`.mcp.json` 已包含 `--with sentence-transformers`。首次启动会下 torch(~几百 MB),之后走缓存。

配好后重启 Claude Code / 重连 MCP server,工具列表里会出现 `mcp__code-review-graph__*` 一系列工具。

### 3.2 独立 CLI 方式(脚本/CI 里用,不进 MCP)

```bash
# 方式 A:uvx 临时跑(不污染环境)
uvx code-review-graph status

# 方式 B:全局装 CLI
uv tool install code-review-graph
# 或: pip install code-review-graph
code-review-graph install   # 装 git hook(可选)
code-review-graph build     # 首次全量构建
```

### 3.3 首次构建图

MCP 接入后,Claude Code 里第一次用会自动触发;也可手动:

- **MCP 工具**:`build_or_update_graph_tool`(默认增量;`full_rebuild=True` 全量)
- **Skill**:`/code-review-graph:build-graph`
- **CLI**:`code-review-graph build`

大型仓库首次 30–60s,增量 <2s。

---

## 4. 核心 MCP 工具速查

> **铁律**:任何任务都先调 `get_minimal_context_tool`(~100 token,给风险分、top community/flow、下一步建议工具);后续能用 `detail_level="minimal"` 就用,省 token。

### 入口 / 总览
| 工具 | 用途 |
| --- | --- |
| `get_minimal_context_tool` | **永远第一个调**。图统计 + 风险分 + top community/flow + 建议下一步 |
| `get_architecture_overview_tool` | 高层架构:community 边界、跨社区耦合、耦合告警 |
| `list_communities_tool` | 列出代码社区(模块聚类),`sort_by=size/cohesion/name` |
| `list_graph_stats_tool` | 节点/边/语言/文件数、最后更新时间(查图是否就绪) |

### 探索 / 搜索
| 工具 | 用途 |
| --- | --- |
| `semantic_search_nodes_tool` | **按语义找符号**(有 embedding 走向量,否则 fallback FTS5 关键词)。`kind` 可过滤 Function/Class/File/Test |
| `query_graph_tool` | 结构查询:`callers_of / callees_of / imports_of / importers_of / tests_for / inheritors_of / children_of` 等 |
| `traverse_graph_tool` | 从匹配节点 BFS/DFS 遍历,带 token 预算 |
| `get_flow_tool` / `list_flows_tool` | 执行流(从 HTTP handler / CLI / 测试等入口的调用链),按 criticality 排序 |

### 改动审查 / 影响分析
| 工具 | 用途 |
| --- | --- |
| `detect_changes_tool` | **改动审查主工具**。git diff → 受影响函数/flow/community + 测试覆盖缺口 + 风险评分 + 优先级 |
| `get_review_context_tool` | 审查上下文:影响分析 + 源码片段 + 审查指引(token 友好) |
| `get_impact_radius_tool` | 爆炸半径:改动文件 N 跳内谁受影响 |
| `get_affected_flows_tool` | 改动命中的执行流 |
| `get_hub_nodes_tool` | 最连通节点(改动它们爆炸半径最大) |
| `get_bridge_nodes_tool` | betweenness 高的桥接节点(断了会断片) |
| `get_surprising_connections_tool` | 意料之外的耦合(跨社区/跨语言/跨测试边界) |
| `get_knowledge_gaps_tool` | 孤立节点、瘦社区、无测试的热点 |

### 重构 / 维护
| 工具 | 用途 |
| --- | --- |
| `refactor_tool` | `rename`(预览改名,返回 refactor_id)/ `dead_code`(无引用符号)/ `suggest`(社区驱动的重构建议) |
| `apply_refactor_tool` | 应用 `rename` 预览(支持 `dry_run` 先看 diff) |
| `find_large_functions_tool` | 找超行数阈值的函数/类/文件(解耦审计) |
| `generate_wiki_tool` / `get_wiki_page_tool` | 按 community 生成/读取 markdown wiki |

### 图维护 / embedding
| 工具 | 用途 |
| --- | --- |
| `build_or_update_graph_tool` | 增量更新(默认)或 `full_rebuild=True` 全量 |
| `run_postprocess_tool` | 单独重跑 flow/community/FTS(签名总会算) |
| `embed_graph_tool` | 给全图算向量(见 §5) |
| `get_docs_section_tool` | 取内置文档某 section(权威,写脚本前先查) |

### MCP Prompts(5 个,对话级)
`review_changes` · `architecture_map` · `debug_issue` · `onboard_developer` · `pre_merge_check`

### Skills(`/code-review-graph:*`)
`build-graph` · `debug-issue` · `explore-codebase` · `refactor-safely` · `review-changes` · `review-delta` · `review-pr`

---

## 5. 启用本地 Embedding(语义搜索)

默认 `semantic_search_nodes_tool` 走 FTS5 关键词匹配。装上 embedding 后走真正的向量语义搜索,**召回质量明显更好**。

### 5.1 持久方式(推荐,本机已采用)

`.mcp.json` 的 args 加 `--with sentence-transformers`(见 §3.1)。下次 server 启动时 uvx 会把 sentence-transformers + torch 一起拉进隔离环境。**一次配置,永久生效。**

### 5.2 运行时即时生效(不重启 server)

本机实测:server 用的是 `~/.local/share/uv/tools/code-review-graph/` 这个持久 uv tool 环境。直接往里装,因为 `sentence_transformers` 是 lazy import,**装完不用重启,下次调 `embed_graph_tool` 就能 import 到**:

```bash
uv pip install --python ~/.local/share/uv/tools/code-review-graph/bin/python sentence-transformers
```

然后调 MCP 工具触发全图 embedding:

```
embed_graph_tool(provider="local")          # 默认模型 all-MiniLM-L6-v2
```

首次会下模型(~90MB)+ 给全图节点算向量(本机 2482 节点,几十秒)。完成后 `semantic_search_nodes_tool` 的 `search_mode` 会变成 `"semantic"`。

### 5.3 其他 provider(云端,不要本地 torch)

`embed_graph_tool` 的 `provider` 可选 `local / openai / google / minimax`:
- `openai`:需 `CRG_OPENAI_BASE_URL` + `CRG_OPENAI_API_KEY` + `CRG_OPENAI_MODEL`(兼容任何 OpenAI 接口:Azure / vLLM / LiteLLM 等)
- `google` / `minimax`:用各自 Gemini / MiniMax 模型 ID
- 模型/Provider 改变会自动给全图重算向量

> ⚠️ 团队协作提醒:`.mcp.json` 是项目内文件(进 git)。`--with sentence-transformers` 会让队友首次启动 server 时下 torch。只想自己本地固化、不影响别人,可改用用户级 MCP 配置(`~/.claude.json`)而非项目 `.mcp.json`。

---

## 6. 标准工作流

### 6.1 探索代码 / 找东西
```
get_minimal_context_tool(task="...")
  → semantic_search_nodes_tool(query="...", kind=Function/Class)   # 定位
  → query_graph_tool(pattern="callers_of"|"callees_of"|"tests_for", target=...)  # 追关系
  → get_flow_tool(flow_id=...)                                      # 看完整调用链
```

### 6.2 审查改动(官方 review-delta,≤5 工具调用 / ≤800 token)
```
get_minimal_context_tool(task="review changes")
  → 风险低: detect_changes_tool(detail_level="minimal") → 报告摘要
  → 风险中/高: detect_changes_tool(detail_level="standard") → 展开高风险项
  → 需要 source: get_review_context_tool(changed_files=[...])
  → 看命中 flow: get_affected_flows_tool()
```
**原则:除非明确要求,不要返回整文件。**

### 6.3 审查 PR(review-pr)
```
拉 PR diff → detect_changes_tool → get_affected_flows_tool
  → 结构化审查(爆炸半径表 + 风险评分)
```

### 6.4 架构总览 / onboarding
```
get_minimal_context_tool → get_architecture_overview_tool
  → list_communities_tool(sort_by=size) → get_community_tool(community_id=..., include_members=true)
  → get_hub_nodes_tool / get_bridge_nodes_tool / get_surprising_connections_tool
```

### 6.5 重构
```
refactor_tool(mode="rename", old_name=..., new_name=...)   # 预览,拿 refactor_id
  → apply_refactor_tool(refactor_id=..., dry_run=true)     # 先看 diff
  → apply_refactor_tool(refactor_id=..., dry_run=false)    # 应用
refactor_tool(mode="dead_code")    # 找无引用函数/类
find_large_functions_tool(min_lines=50)  # 找超大函数
```

---

## 7. CLI 命令参考

```bash
code-review-graph [install|init|build|update|status|watch|visualize|serve|mcp|
                   wiki|detect-changes|postprocess|embed|register|unregister|
                   repos|eval|daemon]
```

常用:
- `status` — 图是否就绪、节点/边数、最后更新
- `build` / `update` — 全量 / 增量构建
- `watch` — 文件保存自动增量更新图(watchdog)
- `serve` / `mcp` — 起 MCP server(stdio)
- `detect-changes` / `postprocess` / `embed` — 单独跑对应步骤
- `register` / `unregister` / `repos` — 多仓库注册表(`~/.code-review-graph/registry.json`),用于 `cross_repo_search_tool`

---

## 8. 自动更新图

两种方式,选其一:
- **CLI watch**:`code-review-graph watch`(文件保存即增量更新)
- **Claude Code hooks**:配 PostToolUse(`Write|Edit|Bash`)hook,后台自动增量更新

本项目图上次更新时间可在 `get_minimal_context_tool` / `list_graph_stats_tool` 的 `updated_at` / `age_seconds` 字段查;太旧就手动 `build_or_update_graph_tool` 或 `/code-review-graph:build-graph`。

---

## 9. 语言支持

Python、JS/TS/TSX、Go、Rust、Java、C/C++、C#、VB.NET、Ruby、Kotlin、Swift、PHP、Scala、Solidity、Dart、R、Perl、Lua/Luau、Objective-C、shell、Elixir、Zig、PowerShell、Julia、ReScript、GDScript、Nix、Verilog/SystemVerilog、SQL、Terraform/OpenTofu(`.tf`)、Ansible、Vue/Svelte SFC、Astro、Jupyter/Databricks notebook、Perl XS。

- 解析器:Tree-sitter(`tree-sitter-language-pack`)
- 自定义语言:加 `.code-review-graph/languages.toml`(扩展名 + 各 grammar 的 node 类型),**无需 fork**。内置语言不可覆盖。
- 通用 YAML **不**当源码处理;`.code-review-graphignore` 控制忽略路径。

---

## 10. 排错

| 现象 | 处理 |
| --- | --- |
| **SQLite DB lock** | WAL 模式,自动恢复。同一时间只能一个 build。等几秒重试 |
| **首次构建慢** | 大仓库 30–60s 正常。加 `.code-review-graphignore` 砍无关路径 |
| **增量不对/缺节点** | 先查语言支持 + ignore 规则;不行 `build_or_update_graph_tool(full_rebuild=True)` 全量重建 |
| **图过期** | 手动 `/code-review-graph:build-graph` 或 `build_or_update_graph_tool` |
| **语义搜索报 "needs sentence-transformers"** | 见 §5。本机:`uv pip install --python ~/.local/share/uv/tools/code-review-graph/bin/python sentence-transformers`,再 `embed_graph_tool(provider="local")` |
| **`embed_graph_tool` 报 provider 未配** | openai 需 `CRG_OPENAI_BASE_URL` + `CRG_OPENAI_API_KEY` + `CRG_OPENAI_MODEL`;本地模型可用 `CRG_EMBEDDING_MODEL` 覆盖 |
| **Windows/WSL 路径** | 用正斜杠;WSL 里确保 `uv` 在 PATH |
| **改了 `.mcp.json` 没生效** | 需重启 Claude Code / 重连 MCP server,新 args 才会用于重建 server 环境 |

---

## 11. Token 效率要点(重要)

1. **永远先 `get_minimal_context_tool`** —— 它就是为省 token 设计的入口(~100 token)。
2. **后续 `detail_level="minimal"`** —— 够用就用,需要细节再升 `"standard"`。
3. **审查走 review-delta 流程** —— 目标 ≤5 工具调用、≤800 token。
4. **不返回整文件** —— 用 `get_review_context_tool` 拿精选片段,除非明确要求。
5. **语义搜索优于关键词** —— 装了 embedding 后召回更准,一次命中省多轮试探。
