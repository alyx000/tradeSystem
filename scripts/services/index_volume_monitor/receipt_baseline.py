"""读取同源盘中回执的当日五分钟原值或十五分钟合计，供后续开放日复用。"""
import hashlib
import json
import re
from datetime import datetime, timedelta

from .core import MAX_DELAY, MIN_DELAY, windows_at
from .fallback_coverage import checked_evaluation, checked_scope


def read_slot(folder, day, label, previous, as_of, rule, period=5):
    """返回同一收盘时点各指数已核验的金额证据及有冲突的代码。"""
    end = datetime.fromisoformat(f"{day}T{label}").replace(tzinfo=as_of.tzinfo)
    found, amounts, conflicts = {}, {}, set()
    if period not in (5, 15) or (period, end) not in windows_at(end + MIN_DELAY, periods=(period,)):
        return found, conflicts
    try:
        paths = sorted(folder.glob(f"{end:%H%M}-*.json"))
    except OSError:
        return found, conflicts
    for path in paths:
        if not re.fullmatch(r"[0-9]{4}-[0-9a-f]{32}\.json", path.name):
            continue
        try:
            raw = path.read_bytes()
            report = json.loads(raw)
            started = datetime.fromisoformat(report["captured_at"])
            observed = datetime.fromisoformat(report.get("observed_at", report["captured_at"]))
            if (started.utcoffset() != timedelta(hours=8) or observed.utcoffset() != timedelta(hours=8)
                    or not end + MIN_DELAY <= started <= observed <= end + MAX_DELAY or observed > as_of
                    or report["status"] not in ("complete", "partial") or report["previous_trade_date"] != previous
                    or not isinstance(report["evaluations"], list) or not isinstance(report["errors"], list)):
                continue
            # 旧回执只有请求起点。在同日按历史时刻查询时，须等它的整个有效窗口已过。
            if "observed_at" not in report and as_of < end + MAX_DELAY:
                continue
            scope = rule
            if "archive_fallback_observation" in report:
                scope = checked_scope(report["archive_fallback_observation"], end)
                if scope.rule_id != rule.rule_id or scope.growth_pct != rule.growth_pct:
                    continue
        except (OSError, ValueError, KeyError, TypeError, OverflowError):
            continue
        for row in report["evaluations"]:
            if not isinstance(row, dict) or row.get("period_minutes") != period or row.get("rule_id") != rule.rule_id:
                continue
            code = row.get("code")
            if code not in rule.codes:
                continue
            try:
                _, (amount, _, _) = checked_evaluation(row, started, end, previous, scope)
            except (ValueError, KeyError, TypeError, OverflowError, AttributeError):
                continue
            if code in amounts and amount != amounts[code]:
                conflicts.add(code)
                continue
            if code in found and found[code]["captured_at"] <= observed.isoformat():
                continue
            amounts[code] = amount
            found[code] = {"trade_time": f"{day} {label}", "captured_at": observed.isoformat(),
                           "amount": str(amount), "amount_unit": "CNY",
                           "source_kind": "previous_window_receipt" if period == 15 else "previous_receipt",
                           "code": code, "source": row["source"], "event_id": row["event_id"],
                           "archive": f"{day}/{path.name}", "receipt_sha256": hashlib.sha256(raw).hexdigest()}
            if period == 15:
                found[code]["period_minutes"] = 15
    return found, conflicts
