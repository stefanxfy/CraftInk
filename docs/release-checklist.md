# CraftInk — 发版检查表

> 每次发版前**逐项**勾选。任何一项 ✗ = 阻断发版。

---

## 0. 准备(发版前 1 天)

- [ ] 决定本次发版的目标 commit SHA(从 `master` 取,不能是 feature 分支)
- [ ] 决定 IMAGE_TAG(语义版本,例如 `v0.2.0`)
- [ ] 创建 `release/v0.2.0` 分支
- [ ] 通知相关 reviewer(Slack `#craftink-releases`)
- [ ] 准备发版说明(release notes)— 用 `git log v0.1.0..HEAD --oneline` 拉

## 1. 静态质量门

```bash
# 后端
cd apps/api && pytest tests/unit/ tests/integration/ -q --ignore=tests/unit/test_real_llm_smoke.py --ignore=tests/integration/test_real_llm_smoke.py
# 期望: 367 passed, 2 skipped

# 前端
cd apps/web && pnpm type-check && pnpm lint && pnpm test
# 期望: 0 error
```

- [ ] 后端测试通过,无新增 skip
- [ ] 前端 type-check / lint / vitest 三项 0 error
- [ ] 没有未解决的 `TODO` 在新功能代码里(运行 `git diff v0.1.0..HEAD -- apps/ | grep -E "TODO|FIXME|XXX"`)
- [ ] 锁定依赖:`pnpm-lock.yaml` 和 `apps/api/uv.lock` 都已提交

## 2. 安全扫描

- [ ] `trivy fs --security-checks vuln,secret .` 无 CRITICAL
- [ ] `detect-secrets scan` 无新增 secret
- [ ] 日志脱敏单元测试通过(`pytest tests/unit/test_log_redaction.py`)
- [ ] CSP 头存在(`curl -I http://localhost:8000/health` 应包含 `content-security-policy`)
- [ ] API Key 加密往返测试通过(`pytest tests/unit/test_api_key_encryption.py`)

## 3. 集成冒烟(在 staging 环境跑)

```bash
# 起 staging 集群
docker compose -f infra/docker-compose.yml up -d
docker compose -f infra/deploy/single.yml up -d

# 等 /health 通过
until curl -sf http://localhost:8000/health; do sleep 2; done
```

- [ ] `/health` 返回 200,所有 component = `ok`
- [ ] `/metrics` 暴露 Prometheus 指标
- [ ] 创建文风 → 列表可见(`pnpm e2e --grep "1\."`)
- [ ] 上传知识库材料 → 列表可见
- [ ] 创建任务 → 状态流转至 WAITING_REVIEW 或 FAILED(< 2 分钟)
- [ ] 人工评分(> 90) → 通过
- [ ] 人工评分(< 70) → 返工 → 新一轮反省开始

> **关键**:任何一项失败,**不要**继续发布,回到 master 修。

## 4. 性能验证

```bash
locust -f infra/perf/locustfile.py \
    --host http://localhost:8000 \
    --users 10 --spawn-rate 2 --run-time 60s \
    --headless --only-summary \
    --csv=infra/perf/results/pre-release-$(date +%Y%m%d-%H%M%S)
```

- [ ] 任务创建接口 P95 < 1.5s(SC-005)
- [ ] 无 5xx(SC-013)
- [ ] Locust 输出报告归档到 `infra/perf/results/`

## 5. 备份快照(发版前 30 分钟)

```bash
# Postgres
./infra/scripts/backup/pg_dump.sh
# 验证 dump 可读
pg_restore --list backups/pg/craftink-*.dump | grep "TABLE.*writing_styles"

# MinIO
./infra/scripts/backup/minio_snapshot.sh
# 验证 object count > 0
```

- [ ] pg dump 文件存在 + 包含 `writing_styles` 表
- [ ] MinIO 快照存在 + object count > 0
- [ ] 备份文件已上传异地(S3 / OSS)

## 6. 蓝绿切换

### 6.1 部署到 inactive pool

```bash
# 假设当前 live 是 blue,部署到 green:
ACTIVE_POOL=blue \
API_IMAGE_TAG=v0.2.0 \
WEB_IMAGE_TAG=v0.2.0 \
docker compose \
    -f infra/docker-compose.yml \
    -f infra/deploy/docker-compose.blue-green.yml \
    up -d api-green worker-green web-green
```

- [ ] green pool 所有容器 `Up`
- [ ] green api `/health` 200
- [ ] green e2e 全绿(`CRAFTINK_BASE_URL=http://localhost:8002 pnpm e2e --grep @regression`)

### 6.2 切换流量

```bash
ACTIVE_POOL=green docker compose \
    -f infra/docker-compose.yml \
    -f infra/deploy/docker-compose.blue-green.yml \
    up -d nginx-blue-green
```

- [ ] nginx 重启后 `/healthz` 仍 200
- [ ] 浏览器访问 → 看到新版本(版本号 footer / Sentry release)
- [ ] 看 `X-Active-Pool: green` 响应头

### 6.3 监控 30 分钟(rollback window)

- [ ] Sentry 无新 error spike
- [ ] Prometheus `5xx_rate` 持平
- [ ] Celery 队列长度未持续增长
- [ ] 用户没有在 `#craftink-support` 报障

### 6.4 关闭旧 pool

```bash
docker compose \
    -f infra/docker-compose.yml \
    -f infra/deploy/docker-compose.blue-green.yml \
    stop api-blue worker-blue web-blue
```

> **不要 `down`**,保留容器以备 rollback。

## 7. 发版完成

- [ ] 在 `#craftink-releases` 发 release notes
- [ ] 把 IMAGE_TAG 写入 `infra/.deployed`
- [ ] 把 `release/v0.2.0` 分支 merge 回 master
- [ ] 给所有未关闭的 milestone issue 打 `released-in-v0.2.0` 标签
- [ ] 关掉对应的 GitHub milestone

## 8. 回滚(若需要)

```bash
# 1 秒翻流量
ACTIVE_POOL=blue docker compose \
    -f infra/docker-compose.yml \
    -f infra/deploy/docker-compose.blue-green.yml \
    up -d nginx-blue-green
```

- [ ] 监控 5 分钟,确认 error rate 回落
- [ ] 在 `#craftink-releases` 发 incident 通报
- [ ] `git revert` + 重新走 §6

## 9. 发版后

- [ ] 当晚 23:00 跑一次完整 pg_dump,确认无异常
- [ ] 第二天 standup 报告:`released v0.2.0 → live, no incidents in first 12h`
- [ ] 关闭 Sentry alert 中的 `deploy-window` 例外

---

## 10. 提示词配置(Settings → 提示词配置)— 行为约定

> 本节是「提示词配置」功能上线后,所有发版都必须顺手复核的清单。
> 一旦新提示词加入 `system_config`(`prompt.*` 行),这里就要相应更新。

### 10.1 当前已暴露(共 7 个物理 key)

| Key | 风险 | 用途 |
|---|---|---|
| `prompt.extract_style.system` | safe | 文风抽取的 system message |
| `prompt.actor.role_line.drafter` | safe | 撰稿人角色身份行 |
| `prompt.actor.role_line.reflector` | safe | 评审人角色身份行 |
| `prompt.actor.role_line.rewriter` | safe | 改写人角色身份行 |
| `prompt.actor.format.rubric` | moderate | 反思自评维度 |
| `prompt.actor.format.paragraph_mode` | safe | 分段生成模式说明(paragraph_mode=True 时注入 drafter/rewriter) |
| `prompt.schema.markdown_content.description` | **advanced** | `MarkdownContent` JSON Schema 描述(影响 LLM bind_tools 行为) |

### 10.2 跨进程生效语义

- **同进程** 内:编辑保存后**立即**生效(进程内 `cache.set_text` 写穿)。
- **跨进程**:Celery worker 进程独立加载缓存,但 `run_reflection_graph` 在每个生成任务开头会从 DB **重读一次** prompt(per-task reload),所以新值在**下一个生成任务**即生效,无需重启 worker(没有 pub/sub,靠每次任务开头 reload 收敛)。
- **同进程多 worker**:uvicorn 多 worker 进程同样独立缓存,新值在每个 worker 进程的下一个请求里生效(因为 `set_text` 走的是内存 dict,而每个 worker 进程有独立 dict)。

### 10.3 添加新可编辑提示词的 5 步 recipe

1. 在 `apps/api/app/infrastructure/prompts/registry.py` 的 `_PROMPT_SPECS` 元组追加 `PromptSpec(key, description, default, risk_level)` 一行。`default` 必须从原代码**逐字**复制。
2. 替换消费点的硬编码为 `cache.get(key)` 调用。
3. 在 `tests/unit/test_prompt_registry.py` 的 `EXPECTED_KEYS` / `EXPECTED_HASHES` 中追加新行 — sha256 哈希从 `python -c "import hashlib;print(hashlib.sha256(default.encode()).hexdigest())"` 拿到。
4. 在前端 `apps/web/features/settings/SettingsView.tsx` 的描述里更新 "提示词配置" 卡片的 desc 文案(如需),UI 自动读取 registry(后端列表接口返回所有 key)。
5. 在本节 §10.1 表格追加新行,并把 `apps/api/app/infrastructure/prompts/README.md` 的 "Adding a new prompt" 步骤一并更新。

### 10.4 回滚方法

```bash
# 恢复某个 key 到 registry 默认
curl -X POST http://localhost:8000/v1/prompts/prompt.actor.format.rubric/restore
# 整库清空所有 admin 编辑(慎用):会切回 registry default,下一个生成任务即生效
psql -c "DELETE FROM system_config WHERE key LIKE 'prompt.%';"
```

### 10.5 本阶段**不**暴露清单

以下提示词本阶段**没有**走 UI,继续硬编码在源码。后续如需可单独 plan:

- `prompt.actor.role_line.unknown`(兜底角色行)
- `prompt.actor.format.style_prefix` / `output_method`
- `prompt.actor.system_principles.kb_boundary`
- `prompt.retrieval.placeholder_note`
- `prompt.actor.corrective.{pydantic,markdown_hint,generic}`
- `prompt.extract_style.user_{intro,divider,per_article}`
- `prompt.seed.kb_*` 系列
- `prompt.draft.style_name_prefix`
- 除 `markdown_content.description` 外的所有 schema Field description
- `connectivity.py` admin ping 探针

### 10.6 静态检查

- [ ] `tests/unit/test_prompt_registry.py::test_all_prompts_has_exactly_expected_keys` 通过(数量=6)
- [ ] `test_default_text_is_byte_identical` 全部 parametrize 通过(逐字哈希不变)
- [ ] `tests/unit/test_role_instruction.py` / `test_actor.py` / `test_schema_content_md.py` / `test_llm_call_logger.py` 全绿(8 项不变量)
- [ ] `tests/integration/test_prompts_api.py` 13 项全绿

---

## 关联文档

* [architecture.md](architecture.md) — 部署拓扑
* [RESTORE.md](scripts/backup/RESTORE.md) — 灾难恢复
* [../specs/001-craftink-mvp/checklists/acceptance.md](../specs/001-craftink-mvp/checklists/acceptance.md) — FR × SC 验收矩阵