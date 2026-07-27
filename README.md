# 墨匠 · CraftInk

> 「有根有据 · 可反省 · 可审核」的智能文章输出产品。

CraftInk 是一个端到端的内容生产工作台：

- 从 1–N 篇参考文章中提炼或手动管理**文风**；
- 把 Markdown、网页、源码项目统一收纳为**知识库素材**，并自动分块、向量化；
- 创建文章任务（主题 + 文风 + 素材 + 反省轮次），由 LangGraph 多轮反省自动生成；
- 审核者按段落查看**引用溯源**，提交评分；低于阈值自动创建新运行版本；
- 支持配置多家 LLM（minmax / GLM 预置，任意 OpenAI 兼容 URL/API Key/模型名）。

---

## 仓库结构

```text
craftInk/
├─ apps/
│  ├─ web/          Next.js 14 + Ant Design 5 前端工作台
│  └─ api/          FastAPI + LangGraph + Celery 后端服务
├─ packages/
│  └─ contracts/    OpenAPI + 共享类型
├─ infra/           Docker Compose / Prometheus / Grafana / 备份 / 部署
├─ docs/            架构图与运维手册
└─ specs/
   └─ 001-craftink-mvp/
       ├─ spec.md          需求规格
       ├─ plan.md          实施计划
       ├─ data-model.md    领域模型
       ├─ research.md      技术决策
       ├─ quickstart.md    端到端验证剧本
       ├─ tasks.md         161 个任务清单
       └─ contracts/       REST + WebSocket 契约
```

## 本地启动

### 前置

- Node.js ≥ 20（见 [.nvmrc](.nvmrc)）
- Python ≥ 3.11（见 [.python-version](.python-version)）
- Docker / Docker Compose
- pnpm ≥ 9

### 一键启动依赖 + 服务

```bash
# 启动 PostgreSQL / Redis / MinIO / Prometheus / Grafana
docker compose -f infra/docker-compose.yml up -d

# 后端 API（首次会自动 pip install -e . + alembic upgrade head）
cd apps/api
python -m venv .venv && source .venv/bin/activate
pip install -e .
alembic upgrade head
uvicorn app.main:app --reload --port 8000

# Celery Worker（另一个终端）
celery -A app.worker worker -l info

# 前端（另一个终端）
cd apps/web
pnpm install
pnpm dev
```

启动后访问：

| 地址 | 用途 |
|------|------|
| http://localhost:3000 | 前端工作台 |
| http://localhost:8000/docs | 后端 OpenAPI |
| http://localhost:8000/health | 健康检查 |
| http://localhost:9001 | MinIO 控制台 |
| http://localhost:3001 | Grafana |
| http://localhost:9090 | Prometheus |

## 端到端验证剧本

`specs/001-craftink-mvp/quickstart.md` 给出 6 个验证剧本：

1. 创建任务并完成文章
2. 返工闭环
3. 自定义 LLM Provider
4. 知识库导入安全
5. 引用溯源
6. 实时进度与断线补齐

## 评分规则（严格）

| 分数区间 | 决策 |
|----------|------|
| 90–100 | 通过 |
| 60–89 | 可返工 |
| 0–59 | 必须返工 |

边界值取闭区间右端（90 通过、89 可返工），同一分数不应出现两种结果。

## 安全与默认

- API Key 通过 AES-GCM + 环境变量 KEK 加密存储。
- 上传 Markdown ≤ 5MB；ZIP ≤ 200MB，路径穿越自动拒绝。
- URL 抓取拒绝 loopback / link-local / 私网地址。
- 引用完整性 ≥ 90% 段落。
- 单反省轮连续 2 次失败 → 任务 `FAILED`。

## 许可证

待补（内部 PoC 阶段）。
