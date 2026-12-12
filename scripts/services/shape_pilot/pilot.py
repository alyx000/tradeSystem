"""六组共享同一把本机锁。每批报告本身是计费回执，先预占再发请求，丢失回包不重试。"""

from __future__ import annotations

import fcntl
import hashlib
import json
import os
import signal
from contextlib import contextmanager
from datetime import date, datetime, timedelta
from time import monotonic
from zoneinfo import ZoneInfo

from services.shape_pilot import review, sources
from tools.tgb_wide_range_archive import atomic_write
from utils import openai_responses as api

TZ = ZoneInfo("Asia/Shanghai")
START = date(2026, 12, 14)
TRIAL_DAYS = 20
MAX_SECONDS = 900


class CalendarError(ValueError):
    """仅携带可安全显示的本地日历原因。"""


def now():
    return datetime.now(TZ)


def calendar(conn, day, scheduled):
    """仅看截至当天的完整 SSE 自然日日历，漏调度不延长试点。"""
    target = date.fromisoformat(day)
    if scheduled and target < START:
        return [], None
    oldest = conn.execute(
        "SELECT date FROM trade_calendar WHERE exchange='SSE' AND is_open=1 AND date<=? "
        "ORDER BY date DESC LIMIT 1 OFFSET 99",
        (day,),
    ).fetchone()
    if not oldest:
        raise CalendarError("SSE 历史不足 100 个开放日")
    first = date.fromisoformat(oldest[0])
    if scheduled:
        first = min(first, START)
    rows = conn.execute(
        "SELECT date,is_open FROM trade_calendar WHERE exchange='SSE' AND date BETWEEN ? AND ? ORDER BY date",
        (first.isoformat(), day),
    ).fetchall()
    days = []
    index = 0
    for i, (d, flag) in enumerate(rows):
        if d != (first + timedelta(days=i)).isoformat() or type(flag) is not int or flag not in (0, 1):
            raise CalendarError("SSE 日历中断或标记无效")
        if flag:
            days.append(d)
            if scheduled and d >= START.isoformat():
                index += 1
                if index > TRIAL_DAYS or (index == TRIAL_DAYS and d < day):
                    return [], None
    if not rows or rows[-1][0] != day or len(days) < 100:
        raise CalendarError("SSE 日历缺失或历史不足")
    if days[-1] != day:
        return [], None
    return days[-100:], index if scheduled else None


def encode(obj):
    return json.dumps(obj, ensure_ascii=False, sort_keys=True, allow_nan=False).encode()


def checksum(obj):
    return hashlib.sha256(encode(obj)).hexdigest()


@contextmanager
def locked(root):
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    with (root / ".lock").open("a") as handle:
        fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield


def save(path, data):
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    atomic_write(path, encode({"sha256": checksum(data), "data": data}))


def read(path):
    doc = json.loads(path.read_bytes())
    if checksum(doc["data"]) != doc["sha256"]:
        raise ValueError("回执摘要不符")
    return doc["data"]


def load_batches(root):
    batches = []
    for mode in ("scheduled", "sample"):
        for folder in sorted((root / mode).glob("*")):
            if not folder.is_dir():
                continue
            b = read(folder / "report.json")
            if (
                b["date"] != folder.name
                or b["mode"] != mode
                or b["version"] != review.VERSION
                or b["model"] != review.MODEL
                or not isinstance(b["rows"], list)
                or (mode == "scheduled" and b["date"] != b["run_day"])
            ):
                raise ValueError("回执日期、来源或版本不符")
            batches.append(b)
    return batches


def budget(batches, month):
    metered = reserved = 0
    for b in batches:
        if b["run_day"][:7] != month:
            continue
        for row in b["rows"]:
            hold = row.get("hold", 0)
            sources.require(type(hold) is int and hold >= 0)
            if "usage" in row:
                fee = row["usage"]["micro_usd"]
                sources.require(type(fee) is int and fee > 0 and hold > 0)
                metered += fee
            else:
                sources.require(hold or row["status"] in ("not_run", "missing_data"))
                reserved += hold
    return {"metered": metered, "reserved": reserved}


def in_window(t):
    return "2245" <= t.strftime("%H%M") < "2355"


def prepare_batch(batch, mode):
    """把含行情的工作对象与只含本地摘要的归档严格分开。"""
    tasks, picked, rows = [], set(), []
    for source in batch["rows"]:
        row = {k: v for k, v in source.items() if not k.startswith("_")}
        rows.append(row)
        if mode == "sample":
            row["sample_skip"] = True
        if row.get("status") == "missing_data":
            continue
        try:
            prompt, expected = review.prepare(source)
        except (ValueError, KeyError, TypeError, ArithmeticError, IndexError):
            row.update(status="missing_data", reason="无法构造匿名证据")
            continue
        bars = source["_bars"]
        row.update(
            input_sha256=hashlib.sha256(prompt.encode()).hexdigest(),
            count=len(bars),
            start=bars[0]["trade_date"],
            status="not_run",
            reason="尚未调用",
        )
        key = sources.group_for(row["kind"])
        if mode == "sample" and key in picked:
            row.update(reason="样本联调仅取每组首个可核对象")
            continue
        row.pop("sample_skip", None)
        picked.add(key)
        tasks.append((row, source, prompt, expected))
    return dict(batch, rows=rows, mode=mode, model=review.MODEL, version=review.VERSION), tasks


@contextmanager
def request_limit(seconds):
    """专用 CLI 主进程的整次请求时限。requests 的读取超时仅约束相邻数据包。"""

    def expire(*_):
        raise TimeoutError()

    if signal.getitimer(signal.ITIMER_REAL)[0]:
        raise RuntimeError("已有计时器")
    previous = signal.signal(signal.SIGALRM, expire)
    try:
        signal.setitimer(signal.ITIMER_REAL, seconds)
        yield
    finally:
        signal.setitimer(signal.ITIMER_REAL, 0)
        signal.signal(signal.SIGALRM, previous)


def _call(row, source, prompt, expected, timeout):
    try:
        with request_limit(timeout):
            payload = review.request(prompt, timeout)
        # 明确计费的未完成或拒答仍要记账，模型身份不符则保留预占。
        api.check_response_model(payload, model=review.MODEL)
        row["usage"] = review.usage(payload)
        text = api.response_text(payload, model=review.MODEL)
        row.update(review.parse(source, text, expected))
    except api.ResponseFailure as exc:
        # 仅使用固定的类别，绝不保存异常原文。
        kind = str(exc).split(":", 1)[0]
        reason = {
            "code 429": "API 额度或速率受限",
            "not authenticated": "API 鉴权失败",
            "timeout": "API 超时",
            "misconfigured": "API 配置异常",
        }.get(kind)
        row.update(status="source_failed", reason=reason or "模型身份、网络或完成状态核验失败")
    except TimeoutError:
        row.update(status="source_failed", reason="API 超时")
    except (ValueError, KeyError, TypeError, AttributeError, RecursionError, StopIteration):
        row.update(status="source_failed", reason="模型用量、理由或证据日未通过校验")
    except Exception:  # noqa: BLE001 -- 网络边界统一脱敏，避免异常含凭据、回包或代理地址。
        row.update(status="source_failed", reason="请求未完成或模型身份异常")


def sample_scope(batch, kind):
    """旧样本仍是一批。新增组须明确指定，每组最多联调一次，样本日期不能重复。"""
    if kind is not None and kind not in sources.ADDITIONAL:
        raise ValueError("样本组别不符")
    keys = {kind} if kind is not None else {"wave", "range", "volume"}
    return dict(
        batch,
        sample_kind=kind,
        sources={k: v for k, v in batch["sources"].items() if k in keys},
        rows=[r for r in batch["rows"] if sources.group_for(r["kind"]) in keys],
    )


def process(root, batch, mode, actor, *, sample_kind=None):
    with locked(root):
        batches = load_batches(root)
        if mode == "sample":
            batch = sample_scope(batch, sample_kind)
        elif sample_kind is not None:
            raise ValueError("正式复核不可改组")
        for saved in batches:
            if saved["mode"] == mode and saved["date"] == batch["date"]:
                sources.require(saved.get("sample_kind") == sample_kind)
                return saved
        started = now()
        run_day = started.date().isoformat()
        if mode == "scheduled":
            if (
                actor != "launchd"
                or batch["date"] != run_day
                or started.date() < START
                or type(batch.get("ordinal")) is not int
                or not 1 <= batch["ordinal"] <= TRIAL_DAYS
                or not in_window(started)
                or sum(x["mode"] == mode for x in batches) >= TRIAL_DAYS
            ):
                raise ValueError("不在正式试点时窗")
        elif (
            mode != "sample"
            or actor != "USER"
            or batch["date"] >= START.isoformat()
            or batch["date"] >= run_day
            or any(x["mode"] == "sample" and x.get("sample_kind") == sample_kind for x in batches)
        ):
            raise ValueError("只允许一次独立的历史样本联调")
        report, tasks = prepare_batch(batch, mode)
        if sample_kind is not None:
            sources.require(len(tasks) == 1 and batch["sources"][sample_kind]["status"] in sources.VALID)
        report.update(input_by=actor, started_at=started.isoformat(), run_day=run_day, status="partial")
        path = root / mode / batch["date"] / "report.json"
        used = sum(budget(batches, run_day[:7]).values())
        deadline = monotonic() + MAX_SECONDS
        stop = "" if os.getenv("OPENAI_API_KEY", "").strip() else "未配置 API 密钥"
        for row, source, prompt, expected in tasks:
            timeout = min(60, int(deadline - monotonic()))
            t = now()
            if timeout < 1 or t.date() != started.date() or (mode == "scheduled" and not in_window(t)):
                stop = "已超出复核时窗"
            hold = review.reserve(prompt)
            if stop or used + hold > review.MONTHLY_MICRO_USD:
                row["reason"] = stop or "月度余额不足以预留本次费用"
                continue
            row.update(status="unconfirmed", hold=hold, reason="计费已预留，未获确认")
            save(path, report)
            _call(row, source, prompt, expected, timeout)
            fee = row.get("usage", {}).get("micro_usd")
            if fee is None or fee > hold:
                stop = "上次费用未确认或超过预留，停止本批"
            used += hold if fee is None else fee
            save(path, report)
        rows_verified = all(
            r["status"] == "complete" or (r.get("sample_skip") and r["status"] == "not_run")
            for r in report["rows"]
        )
        report["status"] = sources.coverage(report, rows_verified)
        save(path, report)
        return report
