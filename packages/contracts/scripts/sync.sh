#!/usr/bin/env bash
# Synchronise the OpenAPI spec from the FastAPI app into packages/contracts.
#
# Usage:
#   ./scripts/sync.sh
#
# The script spins the API in non-headless dev mode just long enough to dump
# /openapi.json, then normalises it via `python -m json.tool`. The resulting
# JSON is committed alongside the auto-generated `index.ts` builder.

set -euo pipefail

CONTRACT_DIR="$(cd "$(dirname "$0")/.." && pwd)"
ROOT_DIR="$(cd "$CONTRACT_DIR/.." && pwd)"
API_DIR="$ROOT_DIR/apps/api"
OPENAPI_PATH="$CONTRACT_DIR/openapi.json"

if ! command -v python3 >/dev/null 2>&1; then
  echo "python3 not found in PATH" >&2
  exit 1
fi

echo "→ Boot FastAPI app to dump /openapi.json"
(cd "$API_DIR" && python3 -c "import json; from app.main import app; print(json.dumps(app.openapi(), indent=2))") \
  > "$OPENAPI_PATH.tmp"

python3 -m json.tool "$OPENAPI_PATH.tmp" > "$OPENAPI_PATH"
rm "$OPENAPI_PATH.tmp"

echo "→ Wrote openapi schema to $OPENAPI_PATH"
echo "→ Generate TypeScript DTOs (manual placeholder — see packages/contracts/scripts/build-dto.ts)"
if [ -x "$(dirname "$0")/node_modules/.bin/ts-node" ] 2>/dev/null; then
  "$(dirname "$0")/node_modules/.bin/ts-node" "$(dirname "$0")/build-dto.ts"
else
  echo "  (skipped ts build — type-builder not installed yet)"
fi

echo "✓ Sync complete."
