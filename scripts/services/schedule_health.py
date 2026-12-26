"""只读调度证据。计划、进程、业务结果与通知不能相互替代。"""
from collections import Counter
from datetime import datetime
import json
from pathlib import Path
import plistlib
import re
import subprocess
from xml.parsers.expat import ExpatError
from zoneinfo import ZoneInfo

from utils.schedule_meter import KEYS

TZ = ZoneInfo("Asia/Shanghai")
PREFIX = "com.alyx.tradesystem."
PASSIVE = {"intraday-monitor", "midday-review-sync"}
EVENING = {"trend-leader": "趋势主升", "value-watch": "价值观察", "string-yang": "串阳首阴"}
GROUPS = {"evening-scans", "course-models", "market-indicators", "board-break-intraday",
          "recommend", "cognition-digest", "monthly-pattern-monitor"}
BAD = (ValueError, KeyError, TypeError, AttributeError, OSError, OverflowError, RecursionError)


def planned(home, job, day):
    """按当前安装的上海时钟展示，不能用于反推过去某天的漏跑。"""
    try:
        path = home / "Library/LaunchAgents" / (PREFIX + job + ".plist")
        data = plistlib.loads(path.read_bytes())
        if data["Label"] != PREFIX + job:
            return None
        if "StartInterval" in data:
            interval = data["StartInterval"]
            return f"每 {interval} 秒唤醒" if type(interval) is int and interval > 0 else None
        entries = data["StartCalendarInterval"]
        times = set()
        for entry in entries if isinstance(entries, list) else [entries]:
            if ("Weekday" in entry and entry["Weekday"] % 7 != day.isoweekday() % 7
                    or entry.get("Month", day.month) != day.month or entry.get("Day", day.day) != day.day):
                continue
            times.add(datetime(day.year, day.month, day.day, entry["Hour"], entry["Minute"]).strftime("%H:%M"))
        return "、".join(sorted(times)) or "当日无时点"
    except BAD + (plistlib.InvalidFileException, ExpatError, IndexError):
        return None


def loaded(root, home):
    if root != home / "tradeSystem" or home != Path.home():
        return None
    try:
        listing = subprocess.check_output(["/bin/launchctl", "list"], text=True,
                                          stderr=subprocess.DEVNULL, timeout=4)
    except (OSError, subprocess.SubprocessError, UnicodeError):
        return None
    if not listing.strip() or "PID" not in listing.splitlines()[0]:
        return None
    states = {}
    for line in listing.splitlines():
        fields = line.split()
        if len(fields) == 3 and fields[2].startswith(PREFIX):
            states[fields[2][len(PREFIX):]] = "运行中" if fields[0].isdigit() else "已加载"
    return states


def _read(path, limit=4096):
    if path.is_symlink() or not path.is_file() or path.stat().st_size > limit:
        raise ValueError("文件不可验证")
    return path.read_text().strip()


def _single(path, job):
    name, unix, pid, kind = path.name.split(".")
    if name != job or kind != "start" or not pid.isdigit() or _read(path) != job:
        raise ValueError("任务标识不符")
    start = datetime.fromtimestamp(int(unix), TZ)
    if start.date().isoformat() != path.parent.name:
        raise ValueError("事实日错误")
    if not path.with_suffix(".end").exists():
        return start, None, None
    try:
        finished, rc = _read(path.with_suffix(".end")).split()
    except FileNotFoundError:
        return start, None, None
    return start, datetime.fromtimestamp(int(finished), TZ), int(rc)


class LaunchIssue(ValueError):
    """调度器明确证明这次未启动。"""


def _slot(path):
    """只解析调度器第一行与末尾标记，不读业务正文。"""
    if path.is_symlink() or not path.is_file():
        raise ValueError("不可读")
    with path.open("rb") as handle:
        first = handle.readline(512).decode().strip()
        handle.seek(max(path.stat().st_size-1024, 0))
        last = handle.read().splitlines()[-1].decode().strip()
    if first.endswith(" expired before start"):
        raise LaunchIssue("expired")
    if not first.endswith(" starting"):
        raise ValueError("无开始标记")
    start, name = first[:-len(" starting")].split(" ", 1)
    start = datetime.fromisoformat(start.strip("[]"))
    slot = path.stem[11:]
    if (start.tzinfo is None or start.astimezone(TZ).date().isoformat() != path.stem[:10]
            or name not in (slot, path.parent.name + " " + slot, path.parent.name + " ")):
        raise ValueError("时段身份不符")
    match = re.fullmatch(r"(\S+) " + re.escape(name) + r" exit (-?\d+)", last)
    if not match:
        if last.startswith(("start failed ", "runner failed to start ")):
            raise LaunchIssue("start_failed")
        return start, None, None
    return start, datetime.fromisoformat(match[1].strip("[]")), int(match[2])


def _counts(path):
    out = Counter()
    for line in _read(path, 4_000_000).splitlines():
        values = json.loads(line)
        if (not isinstance(values, dict) or not values.keys() <= KEYS
                or any(type(v) is not int or not 0 <= v <= 10**12 for v in values.values())):
            raise ValueError("接口计数无效")
        if (("metered" in values and not {"input_tokens", "output_tokens"} <= values.keys())
                or ("priced" in values and "micro_usd" not in values)
                or values.get("priced", 0) > values.get("metered", 0)
                or values.get("metered", 0) > values.get("ai", 0)
                or values.get("ding_ack", 0) > values.get("ding_attempt", 0)):
            raise ValueError("计量不完整")
        out.update(values)
    return out


def summarize(root, home, job, day, now, state, *, member=None):
    runs = root / "data/runs"
    recent = []
    counts = Counter()
    today = Counter()
    bad = bad_counts = 0
    for n in range(1, day.day+1):
        target = day.replace(day=n).isoformat()
        folder = runs / "schedule" / target
        counter = folder / ((member or job) + ".counts")
        if counter.exists():
            try:
                counts.update(_counts(counter))
            except BAD:
                bad_counts += 1
                if n == day.day:
                    today["meter_invalid"] += 1
        if job in GROUPS:
            files = (runs / "report-slots" / job).glob(target + "-" + (member or "*") + ".log")
        else:
            files = folder.glob(job + ".*.start")
        for f in files:
            try:
                start, end, rc = _slot(f) if job in GROUPS else _single(f, job)
                if start > now or (end is not None and (end.tzinfo is None or not start <= end <= now)):
                    raise ValueError("运行时刻不可用")
                recent.append((start.astimezone(TZ), end.astimezone(TZ) if end else None, rc))
            except LaunchIssue as exc:
                if n == day.day:
                    today[str(exc)] += 1
            except BAD + (IndexError,):
                bad += 1
                if n == day.day:
                    today["invalid"] += 1
    last = max(recent, key=lambda r: r[0], default=None)
    ends = [r for r in recent if r[1] is not None]
    plan = planned(home, job, day)
    if state == "未加载":
        today["unloaded"] += 1
    if plan is None:
        today["schedule"] += 1
    members = {}
    if job == "evening-scans" and member is None:
        for key, label in EVENING.items():
            child = summarize(root, home, job, day, now, state, member=key)
            members[label] = child
            counts.update(child["counts"])
            # 父服务已读各时段日志，子项仅补入各自计量文件的异常。
            bad_counts += child["bad_counts"]
            if child["problems"].get("meter_invalid"):
                today["meter_invalid"] += child["problems"]["meter_invalid"]
    return dict(plan=plan, system=state, passive=job in PASSIVE, problems=dict(today), members=members,
                starts=len(recent) or None, exits=len(ends) if recent else None,
                failures=sum(rc != 0 for _, _, rc in ends) if ends else None, invalid=bad + bad_counts,
                bad_counts=bad_counts,
                elapsed=round(sum((end-start).total_seconds() for start, end, _ in ends)/len(ends), 1) if ends else None,
                last_start=last[0].strftime("%m-%d %H:%M:%S") if last else None,
                last_end=last[1].strftime("%m-%d %H:%M:%S") if last and last[1] else None,
                code=last[2] if last else None, counts=dict(counts),
                today_failures=sum(1 for start, _, rc in ends if start.date() == day and rc != 0),
                today_open=sum(1 for start, end, _ in recent if start.date() == day and end is None))


def daily_issues(events, day, health):
    issues = Counter(health.get("problems", {}) if health else {})
    for run in events:
        if run["day"] != day.isoformat():
            continue
        if run["status"] in ("source_failed", "partial", "missing_data", "failed", "blocked", "unverified"):
            issues[run["status"]] += 1
        if "sent" in run and run["sent"] is None:
            issues["delivery"] += 1
    if health and health["today_failures"]:
        issues["process"] = health["today_failures"]
    if health and health["today_open"]:
        issues["unfinished"] = health["today_open"]
    return dict(issues)
