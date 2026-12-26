#!/bin/bash
set -euo pipefail
umask 077

# 1. 设 PATH 与上海时区（launchd 不继承交互式 shell PATH）
export TZ=Asia/Shanghai
export PATH="$HOME/.gemini/antigravity/plugin_bin/gdrive:$HOME/.gemini/antigravity-cli/plugin_bin/gdrive:$HOME/.local/bin:/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin"

# 2. 周末快速跳过（法定节假日由 Python 侧只读交易日历守卫跳过）
SHANGHAI_WEEKDAY="$(/bin/date '+%u')"
if [ "$SHANGHAI_WEEKDAY" -gt 5 ]; then
    echo "[midday-review-sync] skip weekend; weekday=$SHANGHAI_WEEKDAY"
    exit 0
fi

# 3. cd 到仓库根
REPO_ROOT="/Users/alyx/tradeSystem"
cd "$REPO_ROOT"

# 4. source 项目专属 env（不打印凭据值）
set -a
if [ -f "$REPO_ROOT/scripts/.env" ]; then
    # shellcheck disable=SC1091
    source "$REPO_ROOT/scripts/.env"
fi
if [ -f "$HOME/.config/tradeSystem.env" ]; then
    # shellcheck disable=SC1091
    source "$HOME/.config/tradeSystem.env"
fi
set +a

echo "===== $(/bin/date '+%Y-%m-%d %H:%M:%S %Z') midday-review-sync start ====="
echo "[env] gdrive=$(command -v gdrive || echo missing)"

if [ "$#" -eq 0 ]; then
    set -- --input-by launchd
fi
exec ./scripts/project-python -B .agents/skills/review-and-plan/scripts/sync_midday_gdrive.py "$@"
