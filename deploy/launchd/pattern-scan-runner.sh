#!/bin/bash
# 形态篇选股形态观察清单定时入口（launchd 调用）。
#
# 由 ~/Library/LaunchAgents/com.alyx.tradesystem.pattern-scan.plist 触发（工作日 22:45）。
# 跑 main.py pattern-scan daily：主线板块内筛「均线多头排列 + MACD 零上金叉/运行 +
# 阳放阴缩 + 未加速」四条件共振 → 渲染只读观察清单（标 [判断]）+ 推钉钉。
# 出处 teacher_notes#444（鞠磊《形态篇》），认知 cog_3b32e660。
set -e

# 定时运行复用同日串阳首阴报告。保留统一 PATH 供本地工具使用。
export PATH="$HOME/.local/bin:/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin"

REPO_ROOT="/Users/alyx/tradeSystem"
cd "$REPO_ROOT"
if [[ "${XPC_SERVICE_NAME:-}" == "com.alyx.tradesystem.pattern-scan" && -f deploy/launchd/run-clock.sh ]]; then
    source deploy/launchd/run-clock.sh "pattern-scan"
fi

# `set -a` 让 source 进来的变量自动导出给 `exec` 的子进程。两个 env 文件形式不同：
#   ~/.config/tradeSystem.env → 14 行 `export KEY=value`，本来就会传给子进程
#   scripts/.env              → 11 行**裸** `KEY=value`，不加 set -a 则子进程读不到
# 实测（env -i 干净环境模拟）：不加 set -a 时 wrapper 里 TUSHARE_TOKEN=set，
# 而 python 子进程 os.getenv 拿到的是 None。
# 功能上目前不坏——main.py:69 有 `load_dotenv(SCRIPT_DIR/".env")` 自己兜住了；
# 但下面那行 `[env] ... =set` 诊断反映的是 **wrapper 视角**，与子进程实际可见性不一致，
# 靠它排障会被误导（「显示 set 却仍报缺 token」）。set -a 消除这个语义裂缝，
# 并防止将来新增一个「只靠 shell 环境、Python 侧不 load_dotenv」的变量时静默失效。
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

echo "===== $(date '+%Y-%m-%d %H:%M:%S') pattern-scan daily start ====="
echo "[env] DINGTALK_WEBHOOK_TOKEN=${DINGTALK_WEBHOOK_TOKEN:+set} DINGTALK_WEBHOOK_SECRET=${DINGTALK_WEBHOOK_SECRET:+set} TUSHARE_TOKEN=${TUSHARE_TOKEN:+set}"

# 原扫描独立完成，保留其推送逻辑和退出码。六组试点只消费各自归档。
scan_status=0
weak_auction_date="$(TZ=Asia/Shanghai date +%F)"
# 低位分型只在本机原时钟运行。与原形态扫描并行，保留原扫描退出码。
fractal_pid=""
if [[ "$#" == 0 && "${XPC_SERVICE_NAME:-}" == "com.alyx.tradesystem.pattern-scan" ]]; then
    ./scripts/project-python -B scripts/tools/julei_fractal.py --date "$weak_auction_date" --input-by launchd --push &
    fractal_pid=$!
fi
(exec ./scripts/project-python scripts/main.py pattern-scan daily) || scan_status=$?
# 同一晚间入口核对今日 0408 竞价，并准备严格下一开放日样本。与形态复核相互独立。
./scripts/project-python -B scripts/tools/course_0408_auction.py close --date "$weak_auction_date" --save --input-by launchd --no-push &
weak_auction_pid=$!
# 先独立归档 0323 六项。复核开关不停止原始采集。
./scripts/project-python -B scripts/tools/course_0323.py --tick "$weak_auction_date" --slot close --save --input-by launchd --no-push &
course_0323_pid=$!
if [ "${SHAPE_PILOT_DISABLED:-0}" != "1" ]; then
    echo "===== $(date '+%Y-%m-%d %H:%M:%S') shape-pilot start ====="
    echo "[env] OPENAI_API_KEY=${OPENAI_API_KEY:+set}"
    ./scripts/project-python -B scripts/tools/shape_pilot.py scheduled --input-by launchd \
        || echo "[shape-pilot] 复核存在缺口，请核对本地回执"
fi
wait "$weak_auction_pid" || echo "[pattern-scan] 0408 样本存在缺口，详见本地回执"
# 原六组释放共用预算锁、竞价事前名单落盘后，独立归档四模式。停用付费不停止统计。
monitor_astra=""
if [ "${SHAPE_PILOT_DISABLED:-0}" != 1 ] && [ "${COURSE_0408_ASTRA_DISABLED:-0}" != 1 ]; then
    monitor_astra=1
fi
./scripts/project-python -B scripts/tools/course_0408_monitor.py close --date "$weak_auction_date" \
    --save --input-by launchd --no-push ${monitor_astra:+--astra} \
    || echo "[pattern-scan] 0408 四模式存在缺口，详见本地回执"
wait "$course_0323_pid" || echo "[course-0323] 六项未核全，见本地回执"
# 六组和 0408 释放共用预算锁后，只读同日已封存的 0323 原名单。
review_0323=""
if [ "${SHAPE_PILOT_DISABLED:-0}" != 1 ] && [ "${COURSE_0323_ASTRA_DISABLED:-0}" != 1 ]; then
    review_0323=1
fi
./scripts/project-python -B scripts/tools/course_0323.py --tick "$weak_auction_date" --slot review \
    --save --input-by launchd --no-push ${review_0323:+--astra} \
    || echo "[course-0323] 形态复核有缺口，原名单保留，查本地回执"
if [[ -n "$fractal_pid" ]]; then
    wait "$fractal_pid" || echo "[pattern-scan] 低位分型存在缺口，检查两组归档与发送回执"
fi
exit "$scan_status"
