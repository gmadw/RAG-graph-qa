#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")"

PY="${PYTHON:-}"
if [ -z "$PY" ] && [ -x ".venv/bin/python" ]; then
  PY=".venv/bin/python"
fi
if [ -z "$PY" ]; then
  PY="$(command -v python3 || command -v python)"
fi

if ! "$PY" -c "from mcp.server.fastmcp import FastMCP" >/dev/null 2>&1; then
  echo "[*] Installing compatible MCP SDK (v1.x)..."
  "$PY" -m pip install "mcp>=1.30,<2.0"
fi

exec "$PY" backend/mcp_server.py "$@"
