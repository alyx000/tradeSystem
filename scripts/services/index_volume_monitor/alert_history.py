"""只读上一相邻窗口的盘中回执，为钉钉摘要提供可复算的前值。"""
import json
import re
from collections import defaultdict
from datetime import datetime, timedelta

from .core import MAX_DELAY, MIN_DELAY, event_id, windows_at
from .fallback_coverage import checked_evaluation, checked_scope


def previous_windows(events, report_root, *, as_of, rule, evaluations=()):
    """按本窗事件 ID 返回相邻前窗证据，涵盖监控名单中本窗未达标的指数。"""
    wanted = defaultdict(dict)
    # 同一时段内各指数可独立切换。跨来源不把口径差异解释成市场变化。
    current_feeds = {e["event_id"]: (e["source"], e.get("kline_endpoint"))
                     for e in (*evaluations, *events)}
    groups = {(e["period_minutes"], e["window_end"], e["previous_trade_date"]) for e in events}
    for period, stamp, previous in groups:
        end = datetime.fromisoformat(stamp)
        prior_end = end - timedelta(minutes=period)
        if (period, prior_end) in windows_at(prior_end + MIN_DELAY, periods=rule.periods):
            for code in rule.codes:
                prior_id = event_id(code, period, prior_end, rule.rule_id)
                wanted[prior_end][prior_id] = (event_id(code, period, end, rule.rule_id), previous)

    found, amounts, conflicts = {}, {}, set()
    for prior_end, expected in wanted.items():
        folder = report_root / prior_end.date().isoformat()
        try:
            paths = list(folder.glob(f"{prior_end:%H%M}-*.json"))
        except OSError:
            continue
        for path in paths:
            if not re.fullmatch(r"[0-9]{4}-[0-9a-f]{32}\.json", path.name):
                continue
            try:
                receipt = json.loads(path.read_bytes())
                captured_at = receipt["captured_at"]
                stamp = datetime.fromisoformat(captured_at)
                observed = datetime.fromisoformat(receipt.get("observed_at", captured_at))
                if (stamp.utcoffset() != timedelta(hours=8) or observed.utcoffset() != timedelta(hours=8)
                        or not prior_end + MIN_DELAY <= stamp <= observed <= prior_end + MAX_DELAY
                        or observed > as_of
                        or receipt.get("status") not in ("complete", "partial")
                        or not isinstance(receipt.get("evaluations"), list)):
                    continue
                scope = rule
                if "archive_fallback_observation" in receipt:
                    scope = checked_scope(receipt["archive_fallback_observation"], prior_end)
                    if scope.rule_id != rule.rule_id or scope.growth_pct != rule.growth_pct:
                        continue
            except (ValueError, OSError, TypeError, KeyError, OverflowError):
                continue
            for row in receipt["evaluations"]:
                if not isinstance(row, dict) or not isinstance(row.get("event_id"), str):
                    continue
                target = expected.get(row["event_id"])
                if target is None:
                    continue
                key, previous = target
                if receipt.get("previous_trade_date") != previous:
                    continue
                try:
                    _, (amount, base, _) = checked_evaluation(row, stamp, prior_end, previous, scope)
                except (KeyError, ValueError, OverflowError, TypeError, AttributeError):
                    conflicts.add(key)
                    continue
                feed = (row["source"], row.get("kline_endpoint"))
                if key in current_feeds and feed != current_feeds[key]:
                    conflicts.add(key)
                    continue
                pair = (amount, base, feed)
                if row.get("captured_at") != captured_at or (key in amounts and pair != amounts[key]):
                    conflicts.add(key)
                else:
                    amounts[key] = pair
                    found[key] = row
    return {key: row for key, row in found.items() if key not in conflicts}
