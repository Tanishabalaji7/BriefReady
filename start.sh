#!/usr/bin/env bash
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

echo "Building BriefReady frontend..."
npm --prefix "$ROOT_DIR/frontend" run build

echo "Starting unified BriefReady server at http://localhost:8000 ..."
exec "$ROOT_DIR/backend/.venv/bin/uvicorn" app.main:app \
  --app-dir "$ROOT_DIR/backend" \
  --host 127.0.0.1 \
  --port 8000

