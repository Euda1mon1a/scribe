#!/usr/bin/env bash
# Launch Scribe backend
set -euo pipefail
cd "$(dirname "$0")/.."
# Load personal config if present (.env is gitignored)
[[ -f .env ]] && set -a && source .env && set +a
# Prefer the project venv when available, otherwise fall back to system python3
PYTHON="./.venv/bin/python"
[[ -x "$PYTHON" ]] || PYTHON="$(command -v python3)"
exec "$PYTHON" -m uvicorn backend.main:app --host 127.0.0.1 --port 8890 --log-level info
