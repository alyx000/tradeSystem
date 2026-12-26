#!/bin/bash
set -euo pipefail
export PATH="/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin"
cd "$(dirname "$0")/../.."
if [[ "${XPC_SERVICE_NAME:-}" == "com.alyx.tradesystem.storage-maintenance" && -f deploy/launchd/run-clock.sh ]]; then
    source deploy/launchd/run-clock.sh "storage-maintenance"
fi
umask 077
if [ -f "$HOME/.config/tradeSystem.env" ]; then
    source "$HOME/.config/tradeSystem.env"
fi
echo "===== $(TZ=Asia/Shanghai date '+%Y-%m-%d %H:%M:%S') storage-maintenance start ====="
echo "[env] 本地维护，不调用行情、账户和推送服务"
if ./scripts/project-python -B scripts/automations/storage_maintenance.py --apply --input-by launchd; then
    exit 0
else
    status=$?
    /usr/bin/osascript -e 'display notification "请检查本地存储巡检报告和维护日志。" with title "交易系统存储需检查"' || echo "本机提醒未确认"
    exit "$status"
fi
