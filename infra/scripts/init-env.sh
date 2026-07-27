#!/usr/bin/env bash
# 初始化本地开发环境配置
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "$0")/../.." && pwd)"

# 默认占位（开发用，生产请通过密钥管理替换）
DEFAULT_KEK_BASE64="$(openssl rand -base64 32)"
DEFAULT_JWT_SECRET="$(openssl rand -hex 32)"

cat > "$ROOT_DIR/.env" <<EOF
# CraftInk development env (generated $(date -u +"%Y-%m-%dT%H:%M:%SZ"))

DATABASE_URL=postgresql+asyncpg://postgres:postgres@localhost:5432/craftink
SYNC_DATABASE_URL=postgresql://postgres:postgres@localhost:5432/craftink
REDIS_URL=redis://localhost:6379/0

S3_ENDPOINT=http://localhost:9000
S3_ACCESS_KEY=craftink
S3_SECRET_KEY=craftink123
S3_BUCKET=craftink

API_KEY_ENCRYPTION_KEK=${DEFAULT_KEK_BASE64}
JWT_SECRET=${DEFAULT_JWT_SECRET}

# --- LLM presets（仅本地开发占位）---
OPENAI_API_KEY=
ANTHROPIC_API_KEY=

LANGCHAIN_TRACING_V2=false
LOG_LEVEL=INFO
EOF

cat > "$ROOT_DIR/apps/api/.env" <<EOF
DATABASE_URL=postgresql+asyncpg://postgres:postgres@localhost:5432/craftink
REDIS_URL=redis://localhost:6379/0
S3_ENDPOINT=http://localhost:9000
S3_ACCESS_KEY=craftink
S3_SECRET_KEY=craftink123
S3_BUCKET=craftink
LOG_LEVEL=INFO
EOF

cat > "$ROOT_DIR/apps/web/.env.local" <<EOF
NEXT_PUBLIC_API_BASE=http://localhost:8000
NEXT_PUBLIC_WS_BASE=ws://localhost:8000
EOF

echo "✓ .env files generated at:"
echo "  - $ROOT_DIR/.env"
echo "  - $ROOT_DIR/apps/api/.env"
echo "  - $ROOT_DIR/apps/web/.env.local"
echo "Run: docker compose -f infra/docker-compose.yml up -d"
