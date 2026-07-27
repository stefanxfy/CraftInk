# CraftInk — 架构文档

> 本文档面向新加入的工程师 / 运维 / 测评。配套 [requirements.md](requirements.md) 一起阅读。

---

## 1. 系统全景

```mermaid
flowchart LR
  subgraph Browser
    UI[Next.js Web<br/>墨匠控制台]
  end
  subgraph "Backend (apps/api)"
    API[FastAPI<br/>异步 REST + WebSocket]
    Worker[Celery Worker<br/>LangGraph 状态机]
    Obs[Observability<br/>health / metrics / sentry]
  end
  subgraph "Data plane"
    PG[(PostgreSQL<br/>主库)]
    Redis[(Redis<br/>broker + cache)]
    MinIO[(MinIO / S3<br/>知识库素材)]
  end
  subgraph "LLM providers"
    P1[MINIMAX]
    P2[GLM]
    P3[CUSTOM<br/>OpenAI 兼容]
  end

  UI -- HTTPS REST<br/>+ WebSocket --> API
  UI -- direct presign --> MinIO
  API -- SQLAlchemy async --> PG
  API -- cache / pub-sub --> Redis
  API -- enqueue task --> Redis
  Worker -- BRPOP --> Redis
  Worker -- SQLAlchemy --> PG
  Worker -- LangGraph invoke --> P1
  Worker -- LangGraph invoke --> P2
  Worker -- LangGraph invoke --> P3
  API -. /metrics .-> Prometheus
  Obs -. Sentry SDK .-> Sentry
```

---

## 2. 仓库布局

```
craftInk/
├── apps/
│   ├── api/                   # FastAPI 后端 (Python 3.13)
│   │   ├── app/
│   │   │   ├── domain/        # 纯业务规则 (无 IO、无 framework 依赖)
│   │   │   ├── application/   # 命令 / 查询 / 服务编排
│   │   │   ├── adapters/      # 框架胶水: HTTP 路由、SQL ORM、LLM provider、对象存储
│   │   │   ├── infrastructure/# DB / Redis / Celery 生命周期
│   │   │   ├── observability/ # health / metrics / 日志脱敏
│   │   │   ├── core/          # settings + 启动配置
│   │   │   └── main.py        # FastAPI app factory
│   │   ├── alembic/           # 数据库迁移
│   │   └── tests/             # pytest 套件
│   └── web/                   # Next.js 14 前端 (App Router + TS)
│       ├── app/               # 路由 (login / tasks / styles / knowledge / review / settings)
│       ├── components/        # 业务组件 (task / style / knowledge / review / llm)
│       ├── lib/               # api client, hooks, websocket, i18n, theme, llm, query
│       ├── stores/            # Zustand 状态
│       ├── messages/          # next-intl 翻译 (zh-CN.json / en-US.json)
│       ├── tests/             # e2e (Playwright) + a11y (axe-core)
│       └── playwright.config.ts
├── packages/
│   └── contracts/             # 前后端共享 TS 类型 (article-tasks / providers / reviews …)
├── infra/
│   ├── docker-compose.yml     # 本地一键启动 (postgres + redis + minio + api + worker + web)
│   ├── deploy/                # 蓝绿 / 单实例 compose
│   ├── perf/                  # Locust 负载脚本
│   └── scripts/               # init-env / backup / snapshot
├── specs/001-craftink-mvp/    # Spec-Kit 落地产物
│   ├── tasks.md               # 161 任务清单 (Phase 1..10)
│   └── checklists/            # 验收 / 部署检查表
└── docs/
    ├── requirements.md        # 需求文档 (中文, F-编号映射)
    ├── architecture.md        # 本文件
    └── quickstart.md          # 5 分钟上手
```

---

## 3. 关键设计

### 3.1 DDD 分层

* **domain** — 纯 Python dataclass + 错误类型。不依赖 SQLAlchemy / FastAPI,纯规则。
* **application** — 命令(Command) / 查询(Query) / 服务(Service)。每个用例一个 dataclass + handler。
* **adapters** — HTTP 路由(SQLModel 反序列化) / LLM provider 工厂 / 对象存储 / WebSocket。
* **infrastructure** — DB engine、Redis client、Celery app 的生命周期管理。

依赖方向:**adapters → application → domain**。反向依赖禁止,由 CI 静态检查。

### 3.2 LangGraph 状态机

每个 `TaskRun` 由 Celery 任务驱动 LangGraph 状态图:

```
QUEUED → RUNNING → REFLECTING ⇄ RUNNING → WAITING_REVIEW → COMPLETED
                                       ↘ FAILED
```

* **入口节点** `expand_outline`:基于文风 + 知识库素材生成大纲。
* **写作节点** `write_draft`:逐段生成,每段都强制引用素材(`[P1][M-abc]` 标注)。
* **反省节点** `reflect`:检查引用完整性 / 事实一致性,产出 AI 自评分。
* **终止条件**:AI 自评分 ≥ 阈值 OR 反省轮次耗尽。

详细见 `app/worker/graph/`。

#### 实时事件通道(Redis Pub/Sub 桥)

上面每一次状态跃迁都发一个领域事件(`RUN_STARTED` / `DRAFT_GENERATED` / `REFLECTION_COMPLETED` / `ARTICLE_WAITING_REVIEW` / `TASK_COMPLETED|FAILED|CANCELLED`),前端详情页通过 WebSocket `/ws/tasks/{id}` 实时接收。因为 `TaskRun` 跑在 **Celery worker 进程**,而 WS 连接在 **FastAPI 进程**,事件不能走进程内发布订阅——`app/infrastructure/events/redis_bus.py` 用 Redis Pub/Sub 桥接:

* **生产端** `RedisEventPublisher`:worker / REST 命令经 `publish_task_event` 把事件 `PUBLISH` 到 `craftink:events:pub:task:{id}`(best-effort,失败只记日志,不回滚 DB)。
* **消费端** `RedisEventBridge`:FastAPI lifespan 启动,`PSUBSCRIBE craftink:events:pub:task:*`,把每条消息重发到进程内 `InMemoryEventPublisher` 单例——`WSHub` 的 live tail 订阅的就是它,因此 `WSHub` 本身无需改动。
* **兜底**:事件同时落 `EventStore`(DB),WS 重连时 `?since=N` 从 DB 补播;Redis 不可用时实时暂时哑火,REST 刷新 + 重连补播仍可拿到最新状态。
* 开关:`events_redis_enabled`(默认开,单测关闭走进程内 bus)。详见 `app/infrastructure/events/redis_bus.py`。

### 3.3 LLM Provider 工厂

`app/adapters/llm/factory.py` 根据 `LlmProviderConfigORM.preset_key` 选择对应客户端:

* `MINIMAX` / `GLM` / `OPENAI` / `ANTHROPIC` 等内置 preset,带预填 base_url。
* `CUSTOM` 接受任意 OpenAI 兼容 base_url + model_name。
* API key 用 **AES-256-GCM** 加密落盘(`api_key_ciphertext`),运行时由 KEK 解密。
* `ConnectivityTester`(T136)在保存前对 base_url 做内网/loopback 校验 + ping 探测,避免误配到内网。

### 3.4 全链路可观测

* 每个 `TaskRun` 关联若干 `UsageMetricORM`(prompt/completion/total/elapsed_ms)。
* `ObservabilityService`(T145)聚合成 `ObservabilitySnapshot`,前端 `ReviewOverview` 一屏可读。
* Prometheus `/metrics` 暴露 HTTP 计数 / Worker 队列长度 / 健康探针。
* Sentry SDK(T158)捕获未处理异常,自动 PII 脱敏。

### 3.5 安全

* AES-GCM 加密落盘 API key + 启动时 KEK 校验(T130)。
* pure-ASGI 中间件统一挂载 CSP / HSTS / Permissions-Policy(T154)。
* `RedactingFilter`(T154)对所有 log record 做 key=value 正则脱敏。
* 错误统一 envelope `{ "error": { "code", "message" } }`,500 路径仍保留 CORS 头。

---

## 4. 数据模型速览

```
WritingStyle (1) ──< ArticleTask (1) ──< TaskRun (1) ──< ArticleVersion (1) ──< Review
                                │                            │
                                └─< UsageMetric              └─< ReflectionRound
KnowledgeMaterial (N) ──< ArticleVersion×Material (citation join table)
LlmProviderConfig (1) ──< ArticleTask
User (1) ──< ArticleTask.created_by, Review.reviewer_id
```

迁移文件:`apps/api/alembic/versions/0001_init.py` … `0003_schema_drift.py`。

---

## 5. 部署拓扑

| 组件 | 端口 | 副本 | 说明 |
|------|------|------|------|
| web | 3000 | 1+ | Next.js standalone build |
| api | 8000 | 2+ | uvicorn, 纯 ASGI |
| worker | — | 1+ | Celery + LangGraph 推理 |
| postgres | 5432 | 1 | 主库,单实例 + WAL-G 备份 |
| redis | 6379 | 1 | broker + cache,可换 cluster |
| minio | 9000/9001 | 1 | S3 兼容,知识库素材 + 导出 |

蓝绿切换见 `infra/deploy/docker-compose.blue-green.yml`(T156)。

---

## 6. 关联文档

* [requirements.md](requirements.md) — 30 FR + 10 SC 需求基线
* [quickstart.md](quickstart.md) — 5 分钟本地启动
* [release-checklist.md](release-checklist.md) — 发版流程
* [../specs/001-craftink-mvp/checklists/acceptance.md](../specs/001-craftink-mvp/checklists/acceptance.md) — FR × SC 验收矩阵