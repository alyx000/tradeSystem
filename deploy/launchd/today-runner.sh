#!/bin/bash
# 盘前/盘后定时入口（launchd 调用）
# 用法：today-runner.sh pre|post
#
# 由 ~/Library/LaunchAgents/com.alyx.tradesystem.today-{pre,post}.plist 触发。
# 加载 ~/.config/tradeSystem.env 取钉钉 webhook 凭据，调 main.py pre|post。
# cmd_pre / cmd_post 内置 weekday>=5 跳过 + 法定假期校验，周末/假日真触发会安全退出。

set -e

MODE="${1:?usage: today-runner.sh pre|post}"
case "$MODE" in
    pre|post) ;;
    *) echo "invalid mode: $MODE (expect pre|post)" >&2; exit 2 ;;
esac

# launchd 默认 PATH 不含 /opt/homebrew/bin
export PATH="/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin"

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
cd "$REPO_ROOT"
if [[ "${XPC_SERVICE_NAME:-}" == "com.alyx.tradesystem.today-$MODE" && -f deploy/launchd/run-clock.sh ]]; then
    source deploy/launchd/run-clock.sh "today-$MODE"
fi

# 加载钉钉 webhook 凭据
if [ -f "$HOME/.config/tradeSystem.env" ]; then
    # shellcheck disable=SC1091
    source "$HOME/.config/tradeSystem.env"
fi

echo "===== $(date '+%Y-%m-%d %H:%M:%S') today $MODE start ====="
# 只判存在不打值（规避凭据 echo 泄漏），用于排查 source/launchd env 注入失败
echo "[env] DINGTALK_WEBHOOK_TOKEN=${DINGTALK_WEBHOOK_TOKEN:+set} DINGTALK_WEBHOOK_SECRET=${DINGTALK_WEBHOOK_SECRET:+set}"
trade_date="$(TZ=Asia/Shanghai date +%F)"
# 独立、仅按风险标题关键词查增量。与原采集并行，失败不影响主任务退出码。
./scripts/project-python -B scripts/tools/selection_risk.py --save --input-by launchd &
risk_pid=$!
wait_risk() {
    wait "$risk_pid" || echo "[selection-risk] 风险公告未核全，核对本地回执"
}
if [ "$MODE" = pre ]; then
    ./scripts/project-python scripts/tools/theme_intraday_breadth.py --date "$trade_date" --freeze --save --input-by launchd || echo "[pre] 题材名单暂缺"
    pre_status=0
    ./scripts/project-python scripts/main.py pre --date "$trade_date" || pre_status=$?
    # 前夜已封存时只复核原名单。失败不改变原盘前任务状态。
    ./scripts/project-python scripts/tools/course_0408_auction.py prepare --date "$trade_date" --save --input-by launchd --no-push \
        || echo "[pre] 0408 事前样本存在缺口，详见本地回执"
    ./scripts/project-python -B scripts/tools/course_0408_monitor.py prepare --date "$trade_date" --save --input-by launchd --no-push \
        || echo "[pre] 0408 四模式存在缺口，详见本地回执"
    wait_risk
    exit "$pre_status"
fi

# 常规盘后先落成分与行情。后续各项独立保存证据，返回首个非零退出码。
post_status=0
run_post_step() {
    local step="$1" status=0
    shift
    ./scripts/project-python "$@" || status=$?
    echo "[post] date=$trade_date step=$step exit=$status"
    if [ "$post_status" -eq 0 ]; then
        post_status=$status
    fi
}

TRADE_POST_QUOTES_JOB=today-post run_post_step market scripts/main.py post --date "$trade_date"
run_post_step core_minutes scripts/tools/course_core_minutes.py --date "$trade_date" --input-by launchd --retry-previous
run_post_step opening_auction scripts/tools/course_opening_auction.py --date "$trade_date" --input-by launchd
run_post_step board_events scripts/tools/course_board_events.py --date "$trade_date" --input-by launchd
run_post_step theme_breadth scripts/tools/theme_intraday_breadth.py --date "$trade_date" --input-by launchd --save
run_post_step theme_minutes scripts/tools/theme_intraday_breadth.py --date "$trade_date" --input-by launchd --minutes --save
run_post_step cross_market scripts/tools/course_cross_market.py --replay-day --date "$trade_date" --input-by launchd
run_post_step broad_etf scripts/tools/broad_etf_minutes.py --replay-day --date "$trade_date" --input-by launchd
run_post_step domestic_futures scripts/tools/domestic_index_futures.py --date "$trade_date" --input-by launchd
run_post_step bank_broker scripts/tools/bank_broker_intraday.py --date "$trade_date" --input-by launchd --save
run_post_step chinext_weights scripts/tools/chinext_weights.py daily --date "$trade_date" --input-by launchd
wait_risk
exit "$post_status"
