"""按上海唤醒窗口分发。子进程各写独立日志，长任务运行期间继续检查后续时点。"""
import os
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path
from typing import NamedTuple
from zoneinfo import ZoneInfo

SHANGHAI = ZoneInfo("Asia/Shanghai")
WORKDAYS = (1, 2, 3, 4, 5)


class Slot(NamedTuple):
    key: str
    start: int  # HHMM，含
    end: int    # HHMM，不含
    command: tuple[str, ...]
    weekdays: tuple[int, ...] = WORKDAYS


GROUPS = {
    # 09:33 第二个计时器必须先启动，不能等待 09:35 的结果。正式取数仍由 CLI 守窗。
    "board-break-intraday": tuple(
        Slot(stage, start, end, ("scripts/project-python", "-B", "scripts/automations/board_break_tail_wait.py",
                                 "--stage", stage, "--input-by", "launchd", "--push"))
        for stage, start, end in (
            ("open-review-5m", 928, 945), ("open-review", 933, 950), ("tail", 1443, 1500),
        )
    ),
    "course-models": tuple(
        Slot(key, start, end, ("scripts/project-python", "-B", "scripts/automations/course_models_daily.py",
                               "--slot", key, "--save", "--input-by", "launchd", "--push"))
        for key, start, end in (
            ("0935", 928, 936), ("1400", 1353, 1401),
            ("1450", 1443, 1451), ("2015", 2008, 2030),
        )
    ),
    "evening-scans": (
        Slot("trend-leader", 2130, 2145, ("deploy/launchd/trend-leader-runner.sh",)),
        Slot("value-watch", 2145, 2200, ("deploy/launchd/value-watch-runner.sh",)),
        Slot("string-yang", 2150, 2205, ("deploy/launchd/string-yang-runner.sh",)),
    ),
    "market-indicators": (
        Slot("sector-correlation", 2115, 2130, ("deploy/launchd/sector-correlation-runner.sh",)),
        Slot("sector-crowding", 2130, 2140, ("deploy/launchd/sector-crowding-runner.sh",)),
        Slot("market-timing", 2140, 2155, ("/bin/bash", "deploy/launchd/market-timing-runner.sh"),
             (*WORKDAYS, 7)),
    ),
}


def due(group: str, now: datetime) -> list[Slot]:
    hhmm = now.hour * 100 + now.minute
    return [s for s in GROUPS[group] if now.isoweekday() in s.weekdays and s.start <= hhmm < s.end]


def local_now():
    return datetime.now().astimezone()


def valid_time(now: datetime, day) -> bool:
    return now.date() == day and now.utcoffset() == now.astimezone(SHANGHAI).utcoffset()


def stop_stalled(process):
    # 原 runner 最终 exec 业务进程。限制收尾等待，保证单一服务可再次唤醒。
    process.terminate()
    try:
        process.wait(timeout=3)
    except subprocess.TimeoutExpired:
        process.kill()
        try:
            process.wait(timeout=3)
        except subprocess.TimeoutExpired:
            print("child still blocked after kill", process.pid, flush=True)


def run(root: Path, group: str, clock=local_now, pause=time.sleep) -> int:
    running = {}
    attempted = set()
    failed = False
    folder = root / "data/runs/report-slots" / group
    day = clock().date()
    while True:
        now = clock()
        for key, (process, stream, deadline) in list(running.items()):
            status = process.poll()
            if status is None and (now.date() != day or time.monotonic() >= deadline):
                print(now.isoformat(), key, "timeout or date changed", file=stream, flush=True)
                stop_stalled(process)
                status = 124
            if status is not None:
                print(now.isoformat(), key, "exit", status, file=stream)
                stream.close()
                print(now.isoformat(), key, "exit", status, flush=True)
                failed |= status != 0
                del running[key]

        # 系统切换时区或休眠跨日后只收尾，不再按错误的日历启动任务。
        if not valid_time(now, day):
            if not failed:
                print(now.isoformat(), group, "blocked: timezone or day changed", flush=True)
            failed = True
        else:
            for slot in due(group, now):
                if slot.key in attempted:
                    continue
                attempted.add(slot.key)
                path = folder / f"{day}-{slot.key}.log"
                try:
                    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
                    stream = path.open("x", encoding="utf-8")
                except FileExistsError:
                    print(now.isoformat(), slot.key, "already claimed", flush=True)
                    continue
                except OSError as exc:
                    print(now.isoformat(), slot.key, "claim failed", exc, flush=True)
                    failed = True
                    continue
                # 文件系统等待或系统休眠可能跨越边界。保留占用，不能补发。
                current = clock()
                if not valid_time(current, day) or slot not in due(group, current):
                    print(current.isoformat(), slot.key, "expired before start", file=stream)
                    stream.close()
                    failed = True
                    continue
                print(current.isoformat(), slot.key, "starting", file=stream, flush=True)
                try:
                    child = subprocess.Popen(
                        slot.command, cwd=root, stdout=stream, stderr=subprocess.STDOUT,
                        env={**os.environ, "TZ": SHANGHAI.key,
                             "TRADE_SLOT_DAY": day.isoformat(), "TRADE_SLOT_KEY": slot.key,
                             "TRADE_METER_ID": f"{day}.{slot.key if group == 'evening-scans' else group}"},
                    )
                except OSError as exc:
                    print("start failed", exc, file=stream)
                    stream.close()
                    print(now.isoformat(), slot.key, "start failed", flush=True)
                    failed = True
                    continue
                running[slot.key] = child, stream, time.monotonic() + 3600
                print(current.isoformat(), slot.key, "started", child.pid, flush=True)
        if not running:
            # 唤醒请求可能在本实例运行期间被合并，最后再检查是否刚进入下一槽。
            last = clock()
            if valid_time(last, day) and any(s.key not in attempted for s in due(group, last)):
                continue
            if not attempted and not failed:
                print(now.isoformat(), group, "skip outside Shanghai window")
            return int(failed)
        # launchd 不同时运行同一标签的两个实例，不能阻塞等待上一项退出。
        pause(1)


if __name__ == "__main__":
    if len(sys.argv) != 2 or sys.argv[1] not in GROUPS:
        raise SystemExit("unknown schedule group")
    if os.environ.get("TRADE_SLOT_SERVICE") != "com.alyx.tradesystem." + sys.argv[1]:
        raise SystemExit("requires matching launchd service")
    raise SystemExit(run(Path(__file__).resolve().parents[2], sys.argv[1]))
