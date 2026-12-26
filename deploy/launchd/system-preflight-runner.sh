#!/bin/bash
# 盘前只读检查不加载项目凭据。
set -euo pipefail
export PATH="/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin"
cd /Users/alyx/tradeSystem
umask 077
readonly service="${XPC_SERVICE_NAME:-}"
[[ "$#" == 0 && "$service" == "com.alyx.tradesystem.system-preflight" ]] || exit 2
echo "===== $(TZ=Asia/Shanghai /bin/date '+%Y-%m-%d %H:%M:%S') system-preflight start ====="
echo "[env] 只核对本机证据，清空外部服务环境"
[[ $(/bin/date '+%z') == +0800 ]] || { echo "本机时区与上海不符"; exit 2; }
source deploy/launchd/run-clock.sh "system-preflight"
/usr/bin/env -i HOME="$HOME" PATH="/usr/bin:/bin" TZ="Asia/Shanghai" TRADE_AUDIT_SERVICE="$service" \
    ./scripts/project-python -I -B scripts/tools/system_health.py --phase pre \
    --date "$(TZ=Asia/Shanghai /bin/date '+%F')" --input-by launchd --no-push --save
