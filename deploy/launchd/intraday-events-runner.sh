#!/bin/bash
set -euo pipefail
export PATH="$HOME/.local/bin:/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin"
cd "$(dirname "${BASH_SOURCE[0]}")/../.."
if [[ "${XPC_SERVICE_NAME:-}" == "com.alyx.tradesystem.intraday-events" && -f deploy/launchd/run-clock.sh ]]; then
    source deploy/launchd/run-clock.sh "intraday-events"
fi
(

read -r day weekday hour minute <<< "$(TZ=Asia/Shanghai /bin/date '+%F %u %H %M')"
case "$weekday:$hour:$minute" in
    [1-5]:09:15|[1-5]:09:20|[1-5]:09:21|[1-5]:09:24)
        if [ "$minute" = "15" ]; then
            ./scripts/project-python scripts/tools/theme_intraday_breadth.py --date "$day" --freeze --save --input-by launchd &
            freeze_pid=$!
            ./scripts/project-python scripts/tools/course_opening_auction.py --date "$day" --process-slot "09:$minute" --input-by launchd || auction_status=$?
            wait "$freeze_pid" || echo "[intraday-events] 竞价前名单待补"
            exit "${auction_status:-0}"
        fi
        exec ./scripts/project-python scripts/tools/course_opening_auction.py --date "$day" --process-slot "09:$minute" --input-by launchd ;;
esac
slot_minute=$((10#$minute / 10 * 10 + 2))
# 唤醒合并时仅接受本槽前三分钟，不把旧任务补成历史采样。
case "$weekday:$hour:$minute" in
    [1-5]:09:[3-5][2-4]|[1-5]:10:[0-5][2-4]|[1-5]:11:[0-2][2-4]|[1-5]:1[34]:[0-5][2-4]) ;;
    *) echo "[intraday-events] $day $hour:$minute 上海时间不在采样槽，跳过"; exit 0 ;;
esac
printf -v planned '%sT%s:%02d:00+08:00' "$day" "$hour" "$slot_minute"
set -a
if [ -f "$HOME/.config/tradeSystem.env" ]; then
    source "$HOME/.config/tradeSystem.env"
fi
set +a
echo "[intraday-events] 计划 $planned；DingTalk token=${DINGTALK_WEBHOOK_TOKEN:+set} secret=${DINGTALK_WEBHOOK_SECRET:+set}"
# 同槽采样并行发起，各自记录实际收到行情的时间。
./scripts/project-python scripts/tools/intraday_events.py --interval-minutes 10 --push --input-by launchd --scheduled-at "$planned" &
market_pid=$!
printf -v course_slot '%s:%02d' "$hour" "$slot_minute"
./scripts/project-python scripts/tools/course_board_events.py --date "$day" --live-slot "$course_slot" --input-by launchd &
board_pid=$!
./scripts/project-python scripts/tools/theme_catalysts.py --scheduled-at "$planned" --input-by launchd &
catalyst_pid=$!
./scripts/project-python scripts/tools/course_cross_market.py --scheduled-at "$planned" --input-by launchd &
cross_market_pid=$!
./scripts/project-python scripts/tools/broad_etf_minutes.py --scheduled-at "$planned" --input-by launchd &
etf_pid=$!
auction_pid=""
large_bearish_pid=""
weak_auction_pid=""
if [ "$hour" = "09" ] && [ "$slot_minute" -eq 32 ]; then
    ./scripts/project-python scripts/tools/course_opening_auction.py --date "$day" --scheduled-at "$planned" --input-by launchd &
    auction_pid=$!
fi
if [ "$hour" = "09" ] && [ "$slot_minute" -eq 42 ]; then
    ./scripts/project-python scripts/tools/opening_large_bearish.py --date "$day" --push --input-by launchd &
    large_bearish_pid=$!
    ./scripts/project-python scripts/tools/course_0408_auction.py morning --date "$day" --save --input-by launchd --no-push &
    weak_auction_pid=$!
fi

market_exit=0
catalyst_exit=0
cross_market_exit=0
etf_exit=0
wait "$market_pid" || market_exit=$?
./scripts/project-python scripts/tools/theme_intraday_breadth.py --date "$day" --live-slot "$course_slot" --input-by launchd --save &
breadth_pid=$!
# 四模式只读本槽实采。先等原 09:42 竞价证据，再独立核对，不阻塞其他采集启动。
monitor_pid=""
if [ -n "$weak_auction_pid" ]; then
    weak_exit=0
    wait "$weak_auction_pid" || weak_exit=$?
    echo "[intraday-events] course_0408_auction=$weak_exit"
fi
if [ "$course_slot" != "09:32" ]; then
    monitor_astra=""
    if [ "$course_slot" = "09:42" ] && [ "${SHAPE_PILOT_DISABLED:-0}" != 1 ] && [ "${COURSE_0408_ASTRA_DISABLED:-0}" != 1 ]; then
        echo "[env] OPENAI_API_KEY=${OPENAI_API_KEY:+set}"
        monitor_astra=1
    fi
    ./scripts/project-python -B scripts/tools/course_0408_monitor.py intraday --date "$day" --slot "$course_slot" \
        --save --input-by launchd --no-push ${monitor_astra:+--astra} &
    monitor_pid=$!
fi
wait "$board_pid" || echo "[intraday-events] 封板事件来源缺失"
wait "$breadth_pid" || echo "[intraday-events] 时槽题材扩散缺失"
wait "$catalyst_pid" || catalyst_exit=$?
wait "$cross_market_pid" || cross_market_exit=$?
wait "$etf_pid" || etf_exit=$?
if [ -n "$auction_pid" ]; then
    auction_exit=0
    wait "$auction_pid" || auction_exit=$?
    echo "[intraday-events] opening_auction=$auction_exit"
fi
if [ -n "$large_bearish_pid" ]; then
    large_bearish_exit=0
    wait "$large_bearish_pid" || large_bearish_exit=$?
    echo "[intraday-events] opening_large_bearish=$large_bearish_exit"
fi
if [ -n "$monitor_pid" ]; then
    monitor_exit=0
    wait "$monitor_pid" || monitor_exit=$?
    echo "[intraday-events] course_0408_monitor=$monitor_exit"
fi
echo "[intraday-events] slot=$planned market=$market_exit catalysts=$catalyst_exit cross_market=$cross_market_exit broad_etf=$etf_exit"
for status in "$market_exit" "$catalyst_exit" "$cross_market_exit" "$etf_exit"; do
    if [ "$status" -ne 0 ]; then exit "$status"; fi
done
)
