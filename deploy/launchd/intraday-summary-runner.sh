#!/bin/bash
# 半小时扫描、0811 和 0812 五分钟复核、0323 四次本地采样共用每分钟时钟。
set -euo pipefail

export PATH="$HOME/.local/bin:/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin"

SHANGHAI_WEEKDAY="$(TZ=Asia/Shanghai /bin/date '+%u')"
SHANGHAI_HHMM="$(TZ=Asia/Shanghai /bin/date '+%H%M')"
if [ "$SHANGHAI_WEEKDAY" -gt 5 ]; then
    echo "[intraday-summary] skip non-weekday; weekday=$SHANGHAI_WEEKDAY hhmm=$SHANGHAI_HHMM"
    exit 0
fi

summary=false
course=false
case "$SHANGHAI_HHMM" in
    093[0-5]|100[0-5]|103[0-5]|110[0-5]|113[0-5]|130[0-5]|133[0-5]|140[0-5]|143[0-5]|150[0-5]) summary=true ;;
esac
case "$SHANGHAI_HHMM" in
    093[56]|09[45][0156]|10[0-5][0156]|11[0-2][0156]|113[01]|130[56]|13[1-5][0156]|14[0-5][0156]|150[01])
        course=true ;;
esac
if [ "$summary" = false ] && [ "$course" = false ]; then exit 0; fi

course_0323_slot=""
case "$SHANGHAI_HHMM" in
    103[0-5]) course_0323_slot=1030 ;;
    143[01]) course_0323_slot=1430 ;;
    145[01]) course_0323_slot=1450 ;;
    145[56]) course_0323_slot=1455 ;;
esac

REPO_ROOT="/Users/alyx/tradeSystem"
cd "$REPO_ROOT"
if [[ "${XPC_SERVICE_NAME:-}" == "com.alyx.tradesystem.intraday-summary" && -f deploy/launchd/run-clock.sh ]]; then
    source deploy/launchd/run-clock.sh "intraday-summary"
fi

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

echo "===== $(TZ=Asia/Shanghai date '+%Y-%m-%d %H:%M:%S %Z') intraday-summary start ====="
echo "[env] DINGTALK_WEBHOOK_TOKEN=${DINGTALK_WEBHOOK_TOKEN:+set} DINGTALK_WEBHOOK_SECRET=${DINGTALK_WEBHOOK_SECRET:+set}"

course_pid=""
course_0812_pid=""
course_0323_pid=""
if [ "$course" = true ]; then
    ./scripts/project-python -B scripts/tools/course_0811.py --tick --save --input-by launchd --no-push &
    course_pid=$!
    # 固定唤醒时所对应的闭合时点，下一分钟仍指向同一份回执。
    printf -v course_0812_slot '%04d' "$((10#$SHANGHAI_HHMM / 5 * 5))"
    ./scripts/project-python -B scripts/tools/course_0812.py --tick "$(TZ=Asia/Shanghai /bin/date +%F)" --slot "$course_0812_slot" --save --input-by launchd --no-push &
    course_0812_pid=$!
fi
run_course_0323() {
    ./scripts/project-python -B scripts/tools/course_0323.py --tick "$course_0323_day" --slot "$course_0323_slot" --save --input-by launchd --no-push
}
if [ -n "$course_0323_slot" ]; then
    course_0323_day="$(TZ=Asia/Shanghai /bin/date +%F)"
    # 尾盘独立取价，不能等半小时扫描结束才采。
    if [ "$course_0323_slot" != 1030 ]; then
        run_course_0323 &
        course_0323_pid=$!
    fi
fi
summary_exit=0
if [ "$summary" = true ]; then
    (exec ./scripts/project-python scripts/main.py intraday-summary run --json) || summary_exit=$?
fi
# 首小时依赖本轮 10:30 归档，后续分钟只在未形成有效批次时复核。
if [ "$course_0323_slot" = 1030 ]; then
    run_course_0323 || echo "[course-0323] 首小时未核全，见本地回执"
fi
if [ -n "$course_pid" ]; then
    wait "$course_pid" || echo "[course-0811] 本槽未核全，见独立回执"
fi
if [ -n "$course_0323_pid" ]; then
    wait "$course_0323_pid" || echo "[course-0323] 尾盘未核全，见本地回执"
fi
if [ -n "$course_0812_pid" ]; then
    wait "$course_0812_pid" || echo "[course-0812] $course_0812_slot 未核全，退出码 $?，查本地回执"
fi
exit "$summary_exit"
