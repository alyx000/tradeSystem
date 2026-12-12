#!/usr/bin/env bash
set -euo pipefail

repo_root="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

api_pid=""
web_pid=""

cleanup() {
  local code=$?
  trap - EXIT INT TERM
  if [[ -n "${web_pid}" ]] && kill -0 "${web_pid}" 2>/dev/null; then
    kill "${web_pid}" 2>/dev/null || true
  fi
  if [[ -n "${api_pid}" ]] && kill -0 "${api_pid}" 2>/dev/null; then
    kill "${api_pid}" 2>/dev/null || true
  fi
  wait 2>/dev/null || true
  exit "${code}"
}

trap cleanup EXIT INT TERM

echo "[dev] starting api on http://localhost:8000"
(
  cd "$repo_root/scripts"
  exec "$repo_root/scripts/project-python" -m uvicorn api.main:app --reload --port 8000
) &
api_pid=$!

echo "[dev] starting web on http://localhost:5173"
(
  cd "$repo_root/web"
  exec npm run dev
) &
web_pid=$!

# macOS 自带的 Bash 3.2 逐个 wait，任一服务退出后交给 EXIT 清理另一个。
while kill -0 "$api_pid" 2>/dev/null && kill -0 "$web_pid" 2>/dev/null; do
  sleep 1
done
if ! kill -0 "$api_pid" 2>/dev/null; then
  wait "$api_pid"
else
  wait "$web_pid"
fi
