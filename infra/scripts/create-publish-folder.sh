#!/usr/bin/env bash
# 创建 MinIO 中的 craftink bucket（手动运行，docker-compose 内 init 已处理）
set -euo pipefail
SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"

mc alias set local "${S3_ENDPOINT:-http://localhost:9000}" "${S3_ACCESS_KEY:-craftink}" "${S3_SECRET_KEY:-craftink123}" || true
mc mb -p "local/${S3_BUCKET:-craftink}" || true
mc anonymous set none "local/${S3_BUCKET:-craftink}" || true
echo "Bucket ${S3_BUCKET:-craftink} ready."
