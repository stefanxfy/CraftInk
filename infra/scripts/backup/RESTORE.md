# Backup & Restore — 灾难恢复指南

> 配合 [pg_dump.sh](../scripts/backup/pg_dump.sh) 和 [minio_snapshot.sh](../scripts/backup/minio_snapshot.sh) 使用。

## 1. 备份策略

| 资源 | 方式 | 频率 | 保留 | 落盘位置 |
|------|------|------|------|----------|
| PostgreSQL | `pg_dump --format=custom` (gzip 6) | 每日 03:30 UTC | 14 天 | `$BACKUP_DIR` (默认 `./backups/pg`) |
| MinIO (知识库) | `mc mirror --remove` + tar 归档 | 每日 04:00 UTC | 30 天 | `$BACKUP_ROOT` (默认 `./backups/minio`) |
| 应用代码 | git 推送 | 每次提交 | 永久 | GitHub |

> 注意:`--format=custom` 是 pg_restore 友好的压缩格式,**不能**用 `psql` 直接灌回去。

## 2. 备份脚本

### 2.1 PostgreSQL

```bash
# 手动跑一次:
POSTGRES_HOST=db.internal \
POSTGRES_USER=craftink \
POSTGRES_DB=craftink \
BACKUP_DIR=/var/backups/craftink/pg \
./infra/scripts/backup/pg_dump.sh
```

输出形如 `craftink-2026-07-20T033001.dump`。
脚本会自动:
1. 用 `pg_dump --format=custom` 导出
2. 用 `pg_restore --list` 校验 dump 里至少含 `writing_styles` 表(防御空 dump)
3. 删除 `RETENTION_DAYS` (默认 14) 天前的旧备份

### 2.2 MinIO

```bash
MINIO_ENDPOINT=https://minio.internal:9000 \
MINIO_ACCESS_KEY=$ACCESS_KEY \
MINIO_SECRET_KEY=$SECRET_KEY \
MINIO_BUCKET=craftink \
BACKUP_ROOT=/var/backups/craftink/minio \
./infra/scripts/backup/minio_snapshot.sh
```

脚本会自动:
1. `mc alias set` 配置客户端
2. `mc ready` 健康检查
3. `mc mirror --remove` 镜像整个 bucket
4. 校验 object count > 0(防御凭证轮换后空备份)
5. `RETENTION_DAYS` 天前的目录打 tar 包后删除

### 2.3 Cron 示例 (`/etc/cron.d/craftink-backup`)

```cron
SHELL=/bin/bash
PATH=/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin
CRAFTINK_HOME=/opt/craftink

# 03:30 UTC — Postgres
30 3 * * *  craftink  $CRAFTINK_HOME/infra/scripts/backup/pg_dump.sh    >> /var/log/craftink/pg.log    2>&1
# 04:00 UTC — MinIO (offset to avoid contention)
 0 4 * * *  craftink  $CRAFTINK_HOME/infra/scripts/backup/minio_snapshot.sh >> /var/log/craftink/minio.log 2>&1
```

## 3. 恢复流程

### 3.1 PostgreSQL — 全量恢复到新集群

```bash
# 1. 起一个新 Postgres 容器/实例(参考 docker-compose.yml)。
# 2. 创建空 database:
createdb -h <HOST> -U postgres craftink_restore
# 3. 灌 dump:
pg_restore \
    --host=<HOST> \
    --port=5432 \
    --username=postgres \
    --dbname=craftink_restore \
    --create \
    --clean \
    --if-exists \
    --jobs=4 \
    /var/backups/craftink/pg/craftink-2026-07-20T033001.dump
# 4. 校验:
psql -h <HOST> -U postgres -d craftink_restore -c "SELECT count(*) FROM article_tasks;"
# 5. 切流:更新 DNS / 边缘代理上游指向新集群,再跑应用级冒烟。
```

### 3.2 PostgreSQL — 单表抢救

```bash
# 只想捞一张表?
pg_restore -t article_tasks --data-only -d craftink_recover \
    craftink-2026-07-20T033001.dump
```

### 3.3 MinIO — 整 bucket 恢复

```bash
# 把备份镜像 push 回 MinIO:
mc mirror --overwrite \
    /var/backups/craftink/minio/craftink-2026-07-20T040012 \
    craftink-prod/craftink
```

### 3.4 MinIO — 单文件抢救

```bash
mc cp /var/backups/craftink/minio/craftink-2026-07-20T040012/materials/foo.pdf \
       craftink-prod/craftink/materials/foo.pdf
```

## 4. 验证清单

- [ ] 每周一抽查一份最近 7 天的 pg_dump,做一次 `pg_restore --list` 校验
- [ ] 每月一次全量恢复演练(新集群跑应用冒烟,关掉再删)
- [ ] 监控 `BACKUP_DIR` 磁盘水位,超过 80% 触发告警
- [ ] 备份脚本的 stderr 输出接告警(空 stderr = 静默失败)

## 5. 已知限制

- **没有 PITR**:只支持全量逻辑备份。要 PITR 需要先开 WAL 归档 + 配 WAL-G / pgBackRest,超出 MVP 范围。
- **MinIO 没有跨区域**:快照落本地盘。要跨区请挂载 S3 / 同步到异地 bucket。
- **凭证轮换期间可能空备份**:脚本会失败并退出非零码,但需要监控 stdout。