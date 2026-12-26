#!/bin/bash
set -euo pipefail

# 1. 设 PATH（launchd 不继承 shell PATH）
export PATH="$HOME/.local/bin:/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin"

# 2. cd 到仓库根（python import 与 project-python 解析）
cd /Users/alyx/tradeSystem
if [[ "${XPC_SERVICE_NAME:-}" == "com.alyx.tradesystem.opening-auction-brief" && -f deploy/launchd/run-clock.sh ]]; then
    source deploy/launchd/run-clock.sh "opening-auction-brief"
fi
(

# 3. source 项目专属 env（钉钉 webhook 等凭据在此加载）
if [ -f "$HOME/.config/tradeSystem.env" ]; then
    set -a
    source "$HOME/.config/tradeSystem.env"
    set +a
fi

# 4. 时间戳前缀
echo "===== $(TZ=Asia/Shanghai /bin/date '+%Y-%m-%d %H:%M:%S %Z') opening-auction-brief start ====="

# 5. 凭据存在性诊断（仅用 ${VAR:+set}，绝不打印凭据值）
echo "[env] DINGTALK_WEBHOOK_TOKEN=${DINGTALK_WEBHOOK_TOKEN:+set} DINGTALK_WEBHOOK_SECRET=${DINGTALK_WEBHOOK_SECRET:+set}"

# 若无显式 CLI 参数，做上海工作日 09:25-09:27 窗口守卫并在 09:25:00-09:25:34 等待撮合终态落稳
if [ "$#" -eq 0 ]; then
    read -r weekday hour minute second <<< "$(TZ=Asia/Shanghai /bin/date '+%u %H %M %S')"
    case "$weekday:$hour:$minute" in
        [1-5]:09:2[5-7]) ;;
        *)
            echo "[opening-auction-brief] 上海时间非工作日 09:25-09:27 窗口，跳过"
            exit 0
            ;;
    esac
    if [ "$minute" = "25" ] && [ "$((10#$second))" -lt 35 ]; then
        wait_sec=$((35 - 10#$second))
        echo "[opening-auction-brief] 等待 ${wait_sec}s 至 09:25:35 撮合终态落稳"
        sleep "$wait_sec"
    fi
    exec ./scripts/project-python scripts/tools/opening_auction_brief.py --push --wait-ready --input-by launchd
fi

exec ./scripts/project-python scripts/tools/opening_auction_brief.py "$@"
)
