#!/bin/bash
# 同花顺投资账本（TZZB）成交流水静默自动同步入口（launchd 调用）。
#
# 由 ~/Library/LaunchAgents/com.alyx.tradesystem.tzzb-executions-sync.plist 触发：
# - 工作日 08:35：静默回看最近 5 个自然日，补写 T+1 清算费用
# - 工作日 21:35 / 22:20：静默同步当日成交并生成本地复盘待办（不推送钉钉；提醒由 Antigravity 定时自动化触发）
set -e

export PATH="$HOME/.local/bin:/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin"

REPO_ROOT="/Users/alyx/tradeSystem"
cd "$REPO_ROOT"
if [[ "${XPC_SERVICE_NAME:-}" == "com.alyx.tradesystem.tzzb-executions-sync" && -f deploy/launchd/run-clock.sh ]]; then
    source deploy/launchd/run-clock.sh "tzzb-executions-sync"
fi
(

if [ -f "$HOME/.config/tradeSystem.env" ]; then
    # shellcheck disable=SC1090
    set -a
    source "$HOME/.config/tradeSystem.env"
    set +a
fi

echo "===== $(date '+%Y-%m-%d %H:%M:%S') tzzb-executions-sync start (silent, dingtalk=off) ====="

exec ./scripts/project-python scripts/automations/tzzb_executions_sync.py \
    --lookback-days 5 \
    --account default \
    --input-by launchd
)
