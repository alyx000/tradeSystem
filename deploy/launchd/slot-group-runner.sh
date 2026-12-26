#!/bin/bash
# 由各业务 runner 独立读取凭据，分发进程不加载凭据。
set -euo pipefail
export PATH="$HOME/.local/bin:/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin"
if [[ $# != 1 || "${XPC_SERVICE_NAME:-}" != "com.alyx.tradesystem.$1" ]]; then
    echo "requires matching launchd label" >&2
    exit 2
fi
export TRADE_SLOT_SERVICE="$XPC_SERVICE_NAME"
cd /Users/alyx/tradeSystem
umask 077
echo "===== $(TZ=Asia/Shanghai date '+%Y-%m-%d %H:%M:%S %Z') $1 dispatch ====="
exec ./scripts/project-python -I -B deploy/launchd/slot_group.py "$1"
