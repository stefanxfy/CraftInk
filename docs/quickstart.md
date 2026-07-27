# CraftInk — 快速上手 (5 分钟)

> 把代码拉下来,到能在浏览器里跑一个端到端任务为止。

---

## 0. 前置条件

| 工具 | 版本 | 验证 |
|------|------|------|
| Node | ≥ 20 | `node -v` |
| pnpm | ≥ 9 | `pnpm -v` (装: `corepack enable && corepack prepare pnpm@9.12.0 --activate`) |
| Python | 3.13 | `python --version` (建议用 `pyenv` 或 `asdf`) |
| Docker + Compose | v2 | `docker compose version` |
| `uv` | latest | `uv --version` (可选;用 pip 也行) |

---

## 1. 克隆与子模块

```bash
git clone https://github.com/your-org/craftInk.git
cd craftInk
# 复制环境变量模板
cp apps/api/.env.example apps/api/.env
cp apps/web/.env.example apps/web/.env.local
```

按需填两个 `.env`:
* `apps/api/.env` — 至少需要 `API_KEY_ENCRYPTION_KEK`(32 字节 base64)和 `POSTGRES_*`。
* `apps/web/.env.local` — `NEXT_PUBLIC_API_BASE_URL=http://localhost:8000`。

> 不知道怎么生成 KEK?运行 `python -c "import base64,os;print(base64.b64encode(os.urandom(32)).decode())"`。

---

## 2. 启动依赖

```bash
docker compose up -d postgres redis minio
# 等 5 秒,初始化一次 MinIO bucket
docker compose run --rm minio-init
```

确认:
* `pg_isready -h localhost -p 5432`
* `redis-cli -h localhost -p 6379 ping` → `PONG`
* 浏览器打开 `http://localhost:9001`,看到 MinIO 控制台。

---

## 3. 后端

```bash
cd apps/api
uv venv .venv  # 或 python -m venv .venv
source .venv/bin/activate
uv pip install -e ".[dev]"  # 或 pip install -e ".[dev]"
alembic upgrade head
bash ../infra/scripts/init-env.sh   # 创建默认用户 + 文风 + 一个 LLM provider stub
uvicorn app.main:app --reload --port 8000
```

打开 `http://localhost:8000/docs`,应能看到 OpenAPI 文档。

跑测试:

```bash
pytest tests/unit/ -q          # 365 passed
pytest tests/integration/ -q   # 需要 Postgres 在线
```

---

## 4. 前端

```bash
cd apps/web
pnpm install
pnpm dev                       # http://localhost:3000
```

质量门:

```bash
pnpm type-check
pnpm lint
pnpm test                      # vitest 单测
```

---

## 5. 端到端走一遍

1. 浏览器打开 `http://localhost:3000`,登录 (`init-env.sh` 会打印默认账号)。
2. **新建文风**:进入「文风库」,点「新建文风」,手动填一段描述,保存。
3. **上传素材**:进入「知识库」,上传一个 `.txt` / `.md` 文件。
4. **新建任务**:进入「任务工作台」,选文风 + 选素材,主题填「测试 RAG 综述」。
5. 等 ~30 秒,文章进入「等待审核」。点进去看 AI 评分 / 引用 / 反省历史。
6. 满意 → 「通过」;不满意 → 「申请返工」(T149)。

如果一切顺利,恭喜 — MVP 已经在跑了 🎉。

---

## 6. 故障排查

| 现象 | 检查 |
|------|------|
| 前端 401 | `apps/api/.env` 的 `CORS_ORIGINS` 包含 `http://localhost:3000` |
| 后端 `EncryptionError` | `API_KEY_ENCRYPTION_KEK` 长度不是 32 字节 base64 |
| Celery 任务卡 QUEUED | `docker compose logs worker`,看 redis 是否可达 |
| MinIO 上传失败 | bucket `craftink-materials` 不存在 → 重跑 `minio-init` |
| LLM 调用 401 | 检查 provider 配置里的 `api_key`,运行连通性测试 |

更多见 [architecture.md §3 安全](architecture.md#3-关键设计) 与 [release-checklist.md](release-checklist.md)。