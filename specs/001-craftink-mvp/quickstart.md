# Quickstart：CraftInk MVP 验证路径

> 本文件是“验证可运行”的最小步骤，不包含实现代码。
> 完整实现细节见 [data-model.md](data-model.md) 与 [contracts/](./contracts/)。

## 0. 前置

- Node.js 20+
- Python 3.11+
- Docker / Docker Compose
- 已克隆仓库并切到 `001-craftink-mvp` 分支

## 1. 启动依赖

```bash
docker compose up -d postgres redis minio
```

预期：PostgreSQL、Redis、MinIO 三个容器健康检查通过。

## 2. 启动后端

```bash
cd apps/api
python -m venv .venv && source .venv/bin/activate
pip install -e .
alembic upgrade head
uvicorn app.main:app --reload --port 8000
```

预期：`http://localhost:8000/health` 返回 `{"status":"ok"}`；`/docs` 显示 OpenAPI 页面。

## 3. 启动 Worker

```bash
celery -A app.worker worker -l info
```

预期：Worker 注册成功，eventlet/gevent pool 启用。

## 4. 启动前端

```bash
cd apps/web
pnpm install
pnpm dev
```

预期：`http://localhost:3000` 可访问首页。

## 5. 端到端验证剧本

### 验证 1：创建任务并完成文章

1. 打开 `/tasks/new`
2. 填写主题、文风（先手工创建一个）、至少 1 个知识库素材
3. 提交任务
4. 等待任务从 `QUEUED` → `RUNNING` → `WAITING_REVIEW`
5. 进入 `/tasks/{id}`，确认：
   - 文章每个段落都有引用
   - 点击段落右侧高亮来源
6. 提交人工评分 95 → `COMPLETED`

预期：通过该路径能看到 D-08 评分规则的实现。

### 验证 2：返工闭环

1. 重复验证 1，但提交评分 60 → `REQUEST_REWORK`
2. 系统创建新 `TaskRun`，状态 `QUEUED`
3. 旧版本文章仍可查看
4. 新版本反省轮次如用户调整则按新值运行

预期：D-04 “返工 = 新 Run” 成立。

### 验证 3：自定义 LLM Provider

1. 进入 `/settings/llm`
2. 新增 OpenAI 兼容服务商（任意公网 URL）
3. 系统执行连通性测试 → 返回成功
4. 创建一个使用该服务商的任务
5. 任务详情显示服务商为 `CUSTOM`

预期：D-06 抽象生效；非法 URL 被拦截。

### 验证 4：知识库导入安全

| 用例 | 输入 | 期望 |
|------|------|------|
| Markdown 上传 | 6MB 文件 | 拒绝 `MARKDOWN_TOO_LARGE` |
| ZIP 路径穿越 | `../etc/passwd` | 拒绝 `ZIP_PATH_TRAVERSAL` |
| 网页内网 | `http://192.168.1.1` | 拒绝 `URL_NOT_ALLOWED` |
| 网页外网 | `https://example.com` | 抓取并保存 |

预期：见 D-09 安全策略全部命中。

### 验证 5：引用溯源

1. 验证 1 完成后，进入文章详情
2. 点击第 3 段 → 右侧“依据” Tab 自动激活
3. 显示 `MaterialChunk` 内容 + 跳转到素材详情

预期：稳定 `paragraphId` 起作用，无错位。

### 验证 6：实时进度与重连

1. 在 `RUNNING` 阶段故意断网 10s
2. 重连后任务状态自动恢复
3. 事件序列按 `since=` 补齐

预期：见 contracts/websocket.md 断线补齐行为。

## 6. 通过判据

- 上述 6 个验证全部通过。
- 每个验证的失败信息符合 [contracts/README.md §2](./contracts/README.md) 错误格式。
- UI 在 768px / 1280px / 1440px 下均无横向滚动条。
- 关键操作（创建任务、提交审核、查看引用）在 3 次点击内可达（对齐 SC-007）。

## 7. 不在本阶段范围

- 多用户 / 团队权限
- LangSmith 链路追踪（默认关闭，可选）
- 移动端完整功能
- 实时协作编辑（多人同时编辑同一文章）