"""现有任务尾部的同窗补查，只对可恢复的缺项认领一次。"""
from datetime import datetime, timedelta
import hashlib
import json
from pathlib import Path
import re
from typing import NamedTuple

from services.intraday_monitor.state import save_state
from .core import MAX_DELAY, event_id


RETRY_GAP = timedelta(seconds=5)
OPENING_RETRY_GAP = timedelta(seconds=30)
OPENING_RETRY_WINDOWS = ("09:45", "09:50")
REQUEST_BUDGET = timedelta(seconds=20)


class RetryClaim(NamedTuple):
    path: Path
    record: dict
    retained_errors: list
    deadline: datetime
    opening: bool

    @property
    def outcome_field(self):
        return "opening_retry" if self.opening else "targeted_retry"


def retry_deadline(end, first_observed):
    # 09:59 有同一 launchd 任务的独立补扫。此前启动的批次为它预留运行机会。
    final_scan = end.replace(hour=9, minute=59, second=0, microsecond=0)
    if first_observed < final_scan:
        return min(end + MAX_DELAY, final_scan)
    return end + MAX_DELAY


def retryable_data_status(attempt):
    status = attempt.get("status")
    data_status = attempt.get("data_status", status)
    if data_status in ("partial", "source_failed") and status in (data_status, "push_failed"):
        return data_status
    return None


def opening_ready_at(observed, settled_at=None):
    ready = observed + OPENING_RETRY_GAP
    return ready if settled_at is None else max(ready, settled_at)


def can_retry(error, detail, day):
    # 归档冲突需要核验原值，再次请求不能消除已知冲突。
    if "冲突" in detail:
        return False
    if error:
        if not error.startswith(("指数K线请求失败：", "指数K线会话失败：")):
            return False
        failures = error.split("：", 1)[1].split(" → ")
        return all(failure in ("connection_error", "timeout", "http_408", "http_502", "http_503", "http_504")
                   for failure in failures)
    return re.match(r"缺少完整\d+分钟成交额：" + re.escape(day) + " ", detail) is not None


def retry_claim_path(reports, end, rule_id, *, opening=False):
    suffix = hashlib.sha256(rule_id.encode()).hexdigest()[:16]
    folder = "opening-retry" if opening else "targeted-retry"
    return reports / folder / str(end.date()) / f"{end:%H%M}-{suffix}.json"


def claim_retry(first, reports, state, rule, slots, now, previous):
    """调用方持有原账本锁；认领先于请求落盘，进程异常退出也不会再主动认领。"""
    end = slots[0][1]
    opening = first.get("stage") == "opening_retry"
    if first.get("stage") not in (None, "opening_retry") or (opening and end.strftime("%H:%M") not in OPENING_RETRY_WINDOWS):
        return None
    gap = OPENING_RETRY_GAP if opening else RETRY_GAP
    due = retry_deadline(end, datetime.fromisoformat(first["observed_at"]))
    if first["window_end"] != end.isoformat() or now + REQUEST_BUDGET > due:
        return None
    original = Path(first["first_report"])
    if not re.fullmatch(end.strftime("%H%M") + r"-[a-f0-9]{32}\.json", original.name):
        return None
    report = reports / str(end.date()) / original.name
    if state.get("last_attempt", {}).get("report_path") != str(report):
        return None  # 中间已有常规检查，原首查的错误快照已过时。
    receipt = json.loads(report.read_bytes())
    if (receipt["previous_trade_date"] != previous or receipt["input_by"] != "launchd"
            or receipt.get("status") not in ("partial", "source_failed")
            or receipt["observed_at"] != first["observed_at"]
            or receipt.get("archive_fallback_observation", {}).get("rule_id") != rule.rule_id
            or now < datetime.fromisoformat(receipt["observed_at"]) + gap):
        return None
    if opening:
        parent = receipt.get("targeted_retry")
        if not parent or parent.get("status") not in ("partial", "source_failed"):
            return None
        parent_path = retry_claim_path(reports, end, rule.rule_id)
        if not parent_path.is_file():
            return None
        settled = json.loads(parent_path.read_bytes())
        if (settled.get("report_path") != report.name or retryable_data_status(settled) != parent["status"]
                or parent["status"] != receipt["status"]
                or settled.get("opening_retry_eligible") != receipt.get("opening_retry_eligible")
                or any(settled.get(key) != parent[key] for key in
                       ("first_report", "claimed_at", "window_end", "previous_trade_date", "rule_id",
                        "requested_checks", "requested_codes", "recovered_checks", "matched_checks"))):
            return None
        settled_at = datetime.fromisoformat(settled["observed_at"])
        if not datetime.fromisoformat(receipt["observed_at"]) <= settled_at <= now:
            return None
        eligible = set(receipt.get("opening_retry_eligible", ()))
        if not eligible <= set(parent["requested_checks"]) - set(parent["recovered_checks"]):
            return None
    else:
        eligible = set(receipt.get("retry_eligible", ()))
    eligible -= set(state.get("checked_event_ids", ()))
    wanted = [event_id(code, period, end, rule.rule_id) for code in rule.codes for period, _ in slots
              if event_id(code, period, end, rule.rule_id) in eligible]
    if not wanted:
        return None
    path = retry_claim_path(reports, end, rule.rule_id, opening=opening)
    if path.exists():
        return None
    planned = [code for code in rule.codes if any(event_id(code, p, end, rule.rule_id) in eligible for p, _ in slots)]
    claim = {"status":"claimed", "first_report":report.name, "claimed_at":now.isoformat(),
             "window_end":end.isoformat(), "rule_id":rule.rule_id, "previous_trade_date":previous,
             "requested_checks":wanted, "planned_codes":planned}
    save_state(path, claim)
    labels = {f"{code}/{period}分钟" for code in planned for period, _ in slots
              if event_id(code, period, end, rule.rule_id) in eligible}
    retained_errors = [error for error in receipt["errors"] if error.partition(": ")[0] not in labels]
    return RetryClaim(path, claim, retained_errors, due, opening)


def retry_counts(claim, requested_codes, evaluations):
    return {**claim, "requested_codes":requested_codes,
            "recovered_checks":[e["event_id"] for e in evaluations],
            "matched_checks":[e["event_id"] for e in evaluations if e["matched"]]}
