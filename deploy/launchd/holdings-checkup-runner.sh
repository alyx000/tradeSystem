#!/bin/bash
set -euo pipefail

# 1. 设 PATH（launchd 不继承 shell PATH）
export PATH="$HOME/.local/bin:/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin"

# 2. cd 到仓库根
cd /Users/alyx/tradeSystem
if [[ "${XPC_SERVICE_NAME:-}" == "com.alyx.tradesystem.holdings-checkup" && -f deploy/launchd/run-clock.sh ]]; then
    source deploy/launchd/run-clock.sh "holdings-checkup"
fi
(

# 3. source 项目专属 env（如含 HITHINK_FINANCE_API_KEY 等）
if [ -f "$HOME/.config/tradeSystem.env" ]; then
    set -a
    source "$HOME/.config/tradeSystem.env"
    set +a
fi

# 4. 时间戳前缀
echo "===== $(TZ=Asia/Shanghai /bin/date '+%Y-%m-%d %H:%M:%S %Z') holdings-checkup start ====="

# 5. 本任务仅落本地归档、不推钉钉
if [ "$#" -eq 0 ]; then
    exec ./scripts/project-python scripts/tools/holdings_checkup.py --input-by launchd
fi

exec ./scripts/project-python scripts/tools/holdings_checkup.py "$@"
)
