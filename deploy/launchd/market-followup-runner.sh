#!/bin/bash
set -eo pipefail
export PATH="$HOME/.local/bin:/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin"
cd /Users/alyx/tradeSystem
if [[ "${XPC_SERVICE_NAME:-}" == "com.alyx.tradesystem.market-followup" && -f deploy/launchd/run-clock.sh ]]; then
    source deploy/launchd/run-clock.sh "market-followup"
fi
(
umask 077
if [ -f "$HOME/.config/tradeSystem.env" ]; then
    set -a
    source "$HOME/.config/tradeSystem.env"
    set +a
fi
echo "===== $(TZ=Asia/Shanghai /bin/date '+%Y-%m-%d %H:%M:%S %Z') market-followup start ====="
echo "[env] HITHINK_FINANCE_API_KEY=${HITHINK_FINANCE_API_KEY:+set} TUSHARE_TOKEN=${TUSHARE_TOKEN:+set}"
exec ./scripts/project-python scripts/tools/market_followup.py daily --input-by launchd
)
