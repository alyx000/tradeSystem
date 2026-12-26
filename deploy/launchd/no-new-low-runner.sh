#!/bin/bash
# 七天不创新低盘后扫描：工作日 23:20 触发，程序内再以交易日历 fail-closed。
# 全市场最近 8 根有效 K 线机械筛选 → 成交额强池 → LLM 两两 PK → 报告先落盘再推钉钉。
set -e

export PATH="$HOME/.local/bin:/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin"

REPO_ROOT="/Users/alyx/tradeSystem"
cd "$REPO_ROOT"

# 在读取生产环境和运行扫描前固定上海时钟。手工补跑沿用原入口。
# macOS 会在后续 exec 时重写 XPC_SERVICE_NAME，先保存最初的服务身份。
readonly scorecard_service="${XPC_SERVICE_NAME:-}"
scorecard_slot=""
if [[ "$#" == 0 && "$scorecard_service" == "com.alyx.tradesystem.no-new-low" ]]; then
    scorecard_slot=$(TZ=Asia/Shanghai /bin/date '+%Y-%m-%d %H%M') || scorecard_slot=""
fi
readonly scorecard_slot

# source 的变量需要 export 给 Python/Antigravity 子进程；只打印存在性，不打印凭据值。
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

echo "===== $(date '+%Y-%m-%d %H:%M:%S') no-new-low daily start ====="
echo "[env] DINGTALK_WEBHOOK_TOKEN=${DINGTALK_WEBHOOK_TOKEN:+set} DINGTALK_WEBHOOK_SECRET=${DINGTALK_WEBHOOK_SECRET:+set} TUSHARE_TOKEN=${TUSHARE_TOKEN:+set} ANTIGRAVITY_BIN=${ANTIGRAVITY_BIN:+set} AGY_BIN=${AGY_BIN:+set} LLM_TIMEOUT_SECONDS=${LLM_TIMEOUT_SECONDS:+set}"

if [[ "$scorecard_slot" != ????-??-??\ 23[2-5][0-9] ]]; then
    exec ./scripts/project-python scripts/main.py no-new-low daily "$@"
fi

# 只在原任务退出后独立统计。原扫描失败时照实保留缺口，被信号中止则不再启动子任务。
if [[ "${XPC_SERVICE_NAME:-}" == "com.alyx.tradesystem.no-new-low" && -f deploy/launchd/run-clock.sh ]]; then
    source deploy/launchd/run-clock.sh "no-new-low"
fi
scan_status=0
(exec ./scripts/project-python scripts/main.py no-new-low daily "$@") || scan_status=$?
if [ "$scan_status" -lt 128 ]; then
    # 计分与投递分进程。前者只返回本轮 JSON，后者只消费该回执，不查找旧成绩。
    score_status=0
    score_json=$(/usr/bin/env -i HOME="$HOME" PATH="/usr/bin:/bin" TZ="Asia/Shanghai" \
        "$REPO_ROOT/scripts/project-python" -I -B "$REPO_ROOT/deploy/launchd/scorecard_after_close.py" \
        "${scorecard_slot%% *}" launchd) || score_status=$?
    printf '%s\n' "$score_json"
    if [ "$score_status" -eq 3 ]; then
        echo "[scorecard] 计分返回 3，请核对缺口与归档回执，保留原扫描状态 $scan_status" >&2
    elif [ "$score_status" -ne 0 ]; then
        echo "[scorecard] 成绩单生成失败，退出码 $score_status，保留原扫描状态 $scan_status" >&2
    fi
    if [[ ( "$score_status" == 0 || "$score_status" == 3 ) && -f "$REPO_ROOT/.runtime/backtest-scorecard.dingtalk" ]]; then
        # 只在投递子进程中取消其它导出，钉钉凭据不经过命令行或日志。
        printf '%s\n' "$score_json" | (
            for env_name in $(compgen -e); do
                case "$env_name" in
                    HOME|DINGTALK_WEBHOOK_TOKEN|DINGTALK_WEBHOOK_SECRET) continue ;;
                esac
                export -n "$env_name" || exit 2
            done
            export PATH="/usr/bin:/bin" TZ="Asia/Shanghai" TRADESYSTEM_SCORECARD_SERVICE="$scorecard_service"
            exec "$REPO_ROOT/scripts/project-python" -I -B \
                "$REPO_ROOT/scripts/automations/scorecard_dingtalk.py" "${scorecard_slot%% *}"
        ) || echo "[scorecard] 钉钉日报失败或送达未确认，请查当日回执，保留原扫描状态 $scan_status" >&2
    fi
    if [[ -n "${trade_clock_base:-}" ]] && declare -F trade_clock_finish >/dev/null; then
        trap - EXIT
        trade_clock_finish "$scan_status"
    fi
    # 月报在原计分和通知流程结束后单独运行。只读现有回执，不继承凭据。
    /usr/bin/env -i HOME="$HOME" PATH="/usr/bin:/bin" TZ="Asia/Shanghai" TRADE_AUDIT_SERVICE="$scorecard_service" \
        "$REPO_ROOT/scripts/project-python" -I -B "$REPO_ROOT/scripts/tools/schedule_audit.py" \
        --date "${scorecard_slot%% *}" --input-by launchd --no-push --save \
        || echo "[schedule-audit] 月报未生成，保留原任务状态 $scan_status" >&2
    # 独立读取当日证据。月报失败仍核对，保持原任务与计分、投递的状态。
    /usr/bin/env -i HOME="$HOME" PATH="/usr/bin:/bin" TZ="Asia/Shanghai" TRADE_AUDIT_SERVICE="$scorecard_service" \
        "$REPO_ROOT/scripts/project-python" -I -B "$REPO_ROOT/scripts/tools/system_health.py" --phase close \
        --date "${scorecard_slot%% *}" --input-by launchd --no-push --save \
        || echo "[system-health] 运行质量待核，保留原任务状态 $scan_status" >&2
fi
exit "$scan_status"
