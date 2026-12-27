"""按上海实际唤醒时间选择一个报告周期。过窗不补跑，启动记录不代表已送达。"""
import os
import subprocess
import sys
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

SHANGHAI = ZoneInfo("Asia/Shanghai")
FAMILIES = ("recommend", "cognition-digest", "monthly-pattern-monitor")


def due(family: str, now: datetime) -> str | None:
    weekday = now.isoweekday()

    def within(hour: int, minute: int) -> bool:
        return 0 <= (now.hour - hour) * 60 + now.minute - minute < 15

    if family == "cognition-digest":
        if now.day == 1 and within(9, 0):
            return "monthly"
        if weekday <= 5 and within(18, 30):
            return "recent3d"
    if family == "recommend" and weekday <= 5 and within(7, 10):
        return "daily"
    if family in ("recommend", "cognition-digest") and weekday == 7 and within(20, 0):
        return "weekly"
    if family == "monthly-pattern-monitor" and weekday <= 5 and within(19, 10):
        return ""  # 原月线 runner 无参数
    return None


def local_now() -> datetime:
    return datetime.now().astimezone()


def run(root: Path, family: str, instant: datetime) -> int:
    now = instant.astimezone(SHANGHAI)
    prefix = f"[{now.isoformat()}] {family}"
    # launchd 的日历以主机时区为准。换区后可能恰好命中另一个报告周期。
    if instant.utcoffset() != now.utcoffset():
        print(prefix, "blocked: host timezone differs from Shanghai", file=sys.stderr)
        return 2
    mode = due(family, now)
    if mode is None:
        print(prefix, "skip outside Shanghai window")
        return 0

    # 原子占用。即使子进程失败也可能已发送，不能凭退出码重试。
    directory = root / "data/runs/report-slots" / family
    directory.mkdir(parents=True, exist_ok=True)
    claim = directory / f"{now.date()}-{mode or 'monitor'}.log"
    try:
        log = claim.open("x", encoding="utf-8")
    except FileExistsError:
        print(prefix, mode, "skip already started")
        return 0

    def still_due(local: datetime) -> bool:
        current = local.astimezone(SHANGHAI)
        return (local.utcoffset() == current.utcoffset() and current.date() == now.date()
                and due(family, current) == mode)

    with log:
        # 独占建档和日志刷新都可能跨过时窗。保留原占用，不改投下一期。
        start = local_now()
        prefix = f"[{start.astimezone(SHANGHAI).isoformat()}] {family}"
        if not still_due(start):
            print(prefix, mode, "expired before start", file=log)
            return 2
        print(prefix, mode, "starting", flush=True)
        print(prefix, mode, "starting", file=log, flush=True)
        args = [root / "deploy/launchd" / f"{family}-runner.sh"]
        if mode:
            args.append(mode)
        env = {**os.environ, "TZ": SHANGHAI.key, "TRADE_METER_ID": f"{now.date()}.{family}"}
        if not still_due(local_now()):
            print("runner failed to start outside original window", file=log)
            return 2
        try:
            code = subprocess.run(args, cwd=root, env=env).returncode
        except OSError as exc:
            print("runner failed to start", exc, file=log)
            raise
        end = f"[{datetime.now(SHANGHAI).isoformat()}] {family}"
        print(end, mode, "exit", code, file=log)
        print(end, mode, "exit", code)
        return code


if __name__ == "__main__":
    if len(sys.argv) != 2 or sys.argv[1] not in FAMILIES:
        raise SystemExit("expected one report family")
    raise SystemExit(run(Path(__file__).resolve().parents[2], sys.argv[1], local_now()))
