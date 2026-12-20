"""以同源成交额回执及十点原始K线复核盘中明确失败的检查项。"""
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import time, timedelta
from functools import lru_cache

from services.intraday_monitor.guards import shanghai_now
from .bar_archive import ENDS
from .core import MAX_DELAY, MIN_DELAY, calendar_basis, meets_growth, money, windows_at
from .coverage import FIRST_5M_DAY, read_attempts
from .fallback_coverage import checked_evaluation, fallback_observation
from .opening_environment import RULE_VERSION, evaluate_opening
from .rules import INDEX_VOLUME_GROWTH as RULE, INDEX_NAMES, LEGACY_INDEX_VOLUME_GROWTH, baseline_receipt_rules


OPENING_FIELD = "opening_environment.items.source_bars"


@dataclass
class _DayReceipts:
    comparisons: dict = field(default_factory=dict)
    failures: dict = field(default_factory=dict)
    opening: dict = field(default_factory=dict)
    unverified_slots: list = field(default_factory=list)
    unrecognized_files: list = field(default_factory=list)
    disputed: set = field(default_factory=set)

    def block_slot(self, end):
        label = end.strftime("%H:%M")
        for period, _ in windows_at(end + MIN_DELAY, periods=RULE.periods):
            self.disputed.update((label, code, period) for code in RULE.codes)


def _opening_amounts(end, attempts, previous, disputed):
    """按实际归档的根取金额。十五分钟只合计同一回执中三个相邻的原值。"""
    amounts = defaultdict(dict)
    for _, status, receipt in sorted(attempts, key=lambda a: (a[0], a[2]["_filename"])):
        env = receipt.get("opening_environment")
        if (status not in ("complete", "partial") or not isinstance(env, dict)
                or env.get("version") != RULE_VERSION or env.get("source") != "eastmoney:index_5min"
                or env.get("teacher_note_id") != 1178 or env.get("window") != "09:30–10:00"
                or env.get("captured_at") != receipt["captured_at"] or env.get("trade_date") != str(end.date())
                or env.get("previous_trade_date") != previous):
            continue
        items = env.get("items")
        if (not isinstance(items, list) or len(items) != len(RULE.codes)
                or any(not isinstance(i, dict) or i.get("code") not in RULE.codes for i in items)
                or {i["code"] for i in items} != set(RULE.codes)):
            continue
        count = sum(i.get("status") == "complete" for i in items)
        if (not count or env.get("expected_count") != len(items) or env.get("complete_count") != count
                or env.get("status") != ("complete" if count == len(items) else "partial")):
            continue
        path = f"{end.date()}/{receipt['_filename']}"
        for item in items:
            code = item["code"]
            if ("kline_endpoint" in item or item.get("status") != "complete" or item.get("name") != INDEX_NAMES[code]
                    or any(("10:00", code, p) in disputed for p in RULE.periods)):
                continue
            try:
                rows = item["source_bars"]
                if not isinstance(rows, list) or len(rows) != 13 or any(r["period_minutes"] != 5 for r in rows):
                    continue
                replay = evaluate_opening(code, end, previous, rows, rule=RULE)
                if any(replay[k] != item.get(k) for k in ("amount_unit", "current_amount", "previous_amount", "source_bars")):
                    continue
            except (ValueError, TypeError, KeyError, AttributeError, OverflowError):
                continue
            by_day = defaultdict(dict)
            for row in replay["source_bars"]:
                day, label = row["trade_time"].split()
                by_day[day][label] = money(row["amount"])
            # 同一回执中的十点比较项可以直接与末一根、末三根双向对账。
            if any(sum(by_day[d][t] for t in ENDS[6 - e["period_minutes"] // 5:6]) != money(e[which])
                   for e in receipt["evaluations"] if e["code"] == code
                   for d, which in ((str(end.date()), "current_amount"), (previous, "previous_amount"))):
                continue
            for day, bars in by_day.items():
                for label, amount in bars.items():
                    amounts[day, (label, code, 5)].setdefault(amount, path)
                for labels in (ENDS[:3], ENDS[3:6]):
                    total = sum(bars[t] for t in labels)
                    amounts[day, (labels[-1], code, 15)].setdefault(total, path)
    return amounts


def _witnesses(key, fact_day, comparison, field, opening):
    """同一事实日和窗口按金额对账，保留来源；调用方只采用唯一值。"""
    values = {}
    if comparison:
        amount, base, current_path, base_path = comparison
        amount, path = (amount, current_path) if field == "current_amount" else (base, base_path)
        if path:
            values[amount] = (path, field)
    for source in opening:
        for amount, path in source.get((fact_day, key), {}).items():
            values.setdefault(amount, (path, OPENING_FIELD))
    return values


def _parts_disagree(key, fact_day, adjacent, field, opening):
    label, code, period = key
    if period != 15 or not any((fact_day, key) in source for source in opening):
        return False
    end = ENDS.index(label) + 1
    for part_end in ENDS[end - 3:end]:
        part = (part_end, code, 5)
        if (part in adjacent.disputed or
                len(_witnesses(part, fact_day, adjacent.comparisons.get(part), field, opening)) > 1):
            return True
    return False


def _slot_records(end, attempts, previous, *, disputed_keys=None):
    periods = windows_at(end + MIN_DELAY, periods=RULE.periods)
    expected = {f"{code}/{p}分钟": (end.strftime("%H:%M"), code, p) for p, _ in periods for code in RULE.codes}
    legacy_marker = fallback_observation(LEGACY_INDEX_VOLUME_GROWTH, periods)
    marker = attempts[0][2].get("archive_fallback_observation", legacy_marker)
    rule = next((candidate for candidate in baseline_receipt_rules(RULE).values()
                 if fallback_observation(candidate, periods) == marker), None)
    if rule is None or any(receipt.get("archive_fallback_observation", legacy_marker) != marker
                           for _, _, receipt in attempts):
        raise ValueError("同窗回执规则未知或冲突")
    checked = {}
    disputed = set()
    last = max(start for start, _, _ in attempts)
    finals = []
    for stamp, status, receipt in attempts:
        if status == "invalid_receipt" or (status == "source_failed" and receipt["evaluations"]):
            raise ValueError("来源或检查范围无法核验")
        path = f"{end.date()}/{receipt['_filename']}"
        for row in receipt["evaluations"]:
            key, (amount, base, proof) = checked_evaluation(row, stamp, end, previous, rule)
            if key not in expected or (key in checked and checked[key][:2] != (amount, base)):
                raise ValueError("同窗金额或周期冲突")
            archived_days = {label[:10] for label, _ in proof[1]}
            earlier = checked.get(key, (amount, base, None, None))
            if "kline_endpoint" in row:
                # 计入当时的检查结果，不作其他日期主节点的金额证据。
                checked[key] = earlier
                continue
            # 两侧金额各自需要当次行情作证，防止把转引待复核日的回执再次当作独立证据。
            cur_path = path if str(end.date()) not in archived_days else earlier[2]
            base_path = path if previous not in archived_days and proof[3] is None else earlier[3]
            checked[key] = (amount, base, cur_path, base_path)
        errors = [err.partition(": ") for err in receipt["errors"]]
        if any(key not in expected or not message.strip() for key, _, message in errors):
            raise ValueError("失败项缺少身份或原因")
        for key, _, message in errors:
            if any(term in message for term in ("冲突", "错位", "不一致", "不符", "非法", "重复",
                                                "身份", "单位", "为0", "为零", "payload_invalid")):
                disputed.add(key)
        if stamp == last:
            finals.append((status, {key for key, _, _ in errors}, path))
    missing = expected.keys() - checked.keys()
    status = "complete" if not missing else "partial" if checked else "source_failed"
    if any(state != status or errors != missing for state, errors, _ in finals):
        raise ValueError("最后回执与逐项证据不符")
    failed_path = min(path for _, _, path in finals)
    if disputed_keys is not None:
        disputed_keys.update(expected[k] for k in disputed)
    return ({expected[k]: row for k, row in checked.items() if k not in disputed},
            {expected[k]: (failed_path, k not in disputed, rule.growth_pct) for k in missing})


def gap_audit(root, start, end, *, now=None, db_path=None):
    now = shanghai_now(now)
    if not FIRST_5M_DAY <= start <= end <= now.date():
        raise ValueError("漏检复核需要有效的5分钟监控日期范围")

    @lru_cache(maxsize=None)
    def basis(day):
        return calendar_basis(str(day), db_path)

    @lru_cache(maxsize=5)
    def records(day, previous):
        times, attempts, invalid, unknown = read_attempts(root, str(day), previous, now)
        result = _DayReceipts(unrecognized_files=unknown)
        for slot, close in times.items():
            expired = close + MAX_DELAY <= now
            group = attempts.get(slot, [])
            if not expired:
                group = [entry for entry in group if "observed_at" in entry[2]]
            if not expired and not group:
                continue
            if slot in invalid or slot not in attempts:
                result.unverified_slots.append(slot)
                if slot in invalid:
                    result.block_slot(close)
                continue
            try:
                checked, missing = _slot_records(close, group, previous, disputed_keys=result.disputed)
            except (KeyError, TypeError, AttributeError, ValueError, OverflowError):
                result.unverified_slots.append(slot)
                result.block_slot(close)
                continue
            result.comparisons.update(checked)
            if expired:
                result.failures.update(missing)
            if slot == "1000":
                result.opening = _opening_amounts(close, group, previous, result.disputed)
        return result

    days = []
    for offset in range((end - start).days + 1):
        day = start + timedelta(days=offset)
        status, previous = basis(day)
        item = {"date": str(day), "status": status}
        days.append(item)
        if status != "complete":
            continue
        try:
            target = records(day, previous)
            gaps, unavailable, unknown = target.failures, target.unverified_slots, target.unrecognized_files
            item.update(failed_checks=len(gaps), unverified_slots=unavailable, unrecognized_files=unknown,
                        previous_trade_date=previous, confirmed_hits=[],
                        disputed_checks=sum(not eligible for _, eligible, _ in gaps.values()))
            following = day + timedelta(days=1)
            while following <= now.date() and basis(following)[0] == "non_trade_day":
                following += timedelta(days=1)
            next_open_known = following <= now.date()
            if next_open_known and basis(following) != ("complete", str(day)):
                item["status"] = "blocked_calendar"
                continue
            prev_status, older = basis(previous)
            if prev_status != "complete":
                item["status"] = "blocked_calendar"
                continue
            before = records(previous, older)
            after = records(following, str(day)) if next_open_known else _DayReceipts()
        except OSError:
            item["status"] = "archive_unreadable"
            continue
        reconstructed = opening_checks = opening_hits = conflicts = 0
        sources = (before.opening, target.opening, after.opening)
        for key, (failed_path, eligible, threshold) in sorted(gaps.items()):
            if not eligible or key in before.disputed or key in after.disputed:
                continue
            bases = _witnesses(key, previous, before.comparisons.get(key), "current_amount", sources)
            currents = _witnesses(key, str(day), after.comparisons.get(key), "previous_amount", sources)
            if (len(bases) > 1 or len(currents) > 1
                    or _parts_disagree(key, previous, before, "current_amount", sources)
                    or _parts_disagree(key, str(day), after, "previous_amount", sources)):
                conflicts += 1
                continue
            if not bases or not currents:
                continue
            (base, (base_path, base_field)), = bases.items()
            (current, (cur_path, cur_field)), = currents.items()
            if base <= 0:
                continue
            reconstructed += 1
            uses_opening = OPENING_FIELD in (base_field, cur_field)
            opening_checks += uses_opening
            if meets_growth(current, base, threshold):
                label, code, period = key
                opening_hits += uses_opening
                item["confirmed_hits"].append({"end_time": label, "code": code, "name": INDEX_NAMES[code],
                        "period_minutes": period, "current_amount": str(current), "previous_amount": str(base),
                        "growth_pct": str((current / base - 1) * 100), "failure_receipt": failed_path,
                        "baseline_receipt": base_path, "baseline_field": base_field, "current_receipt": cur_path,
                        "current_field": cur_field, "next_day_receipt": cur_path if cur_field == "previous_amount" else None})
        day_closed = day < now.date() or now.time() > time(15, 5)
        verified = reconstructed > 0 or (day_closed and not (gaps or unavailable or unknown))
        item.update(next_trade_date=str(following) if next_open_known else None, reconstructed_checks=reconstructed,
                    opening_bar_checks=opening_checks, opening_bar_hits=opening_hits, conflicting_amount_checks=conflicts,
                    unresolved_checks=len(gaps) - reconstructed,
                    confirmed_missed_checks=len(item["confirmed_hits"]) if verified else None)
        if not next_open_known:
            item["status"] = "awaiting_next_open"
        else:
            item["status"] = "partial" if unavailable or unknown or reconstructed < len(gaps) else "complete"
    measured = [d for d in days if "reconstructed_checks" in d]
    confirmed = [d["confirmed_missed_checks"] for d in measured if d["confirmed_missed_checks"] is not None]
    return {"as_of": now.isoformat(), "start_date": str(start), "end_date": str(end),
            "status": "partial" if any(d["status"] not in ("complete", "non_trade_day") for d in days) else "complete",
            "scope": "仅事后复核有明确失败回执的项，使用相邻开放日同源成交额回执及10点归档的原始5分钟K线。已知金额冲突保留待核，确认数为下界。",
            "reconstructed_checks": sum(d["reconstructed_checks"] for d in measured) if measured else None,
            "confirmed_missed_checks": sum(confirmed) if confirmed else None,
            "days": days}
