#!/bin/bash
# 七天不创新低盘后扫描：工作日 23:20 触发，程序内再以交易日历 fail-closed。
# 全市场最近 8 根有效 K 线机械筛选 → 成交额强池 → LLM 两两 PK → 报告先落盘再推钉钉。
set -e

export PATH="$HOME/.local/bin:/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin"

REPO_ROOT="/Users/alyx/tradeSystem"
cd "$REPO_ROOT"

# 在读取生产环境和运行扫描前固定上海时钟。手工补跑及未配置日更的安装沿用原入口。
scorecard_slot=""
if [[ "$#" == 0 && "${XPC_SERVICE_NAME:-}" == "com.alyx.tradesystem.no-new-low" &&
      -f "$REPO_ROOT/.runtime/backtest-scorecard.pin" ]]; then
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
scan_status=0
(exec ./scripts/project-python scripts/main.py no-new-low daily "$@") || scan_status=$?
if [ "$scan_status" -lt 128 ]; then
    /usr/bin/env -i HOME="$HOME" PATH="/usr/bin:/bin" TZ="Asia/Shanghai" \
        "$REPO_ROOT/scripts/project-python" -I -B "$REPO_ROOT/deploy/launchd/scorecard_after_close.py" "${scorecard_slot%% *}" launchd || {
        score_status=$?
        if [ "$score_status" -eq 3 ]; then
            echo "[scorecard] 计分返回 3，请核对缺口与归档回执，保留原扫描状态 $scan_status" >&2
        else
            echo "[scorecard] 成绩单生成失败，退出码 $score_status，保留原扫描状态 $scan_status" >&2
        fi
    }
fi
exit "$scan_status"
