"""从盘中回执验证同源归档实际补齐的指数和周期，按收盘窗口合并重试。"""
from collections import Counter
from datetime import datetime, timedelta
import re

from .core import MAX_DELAY, MIN_DELAY, event_id, meets_growth, money, windows_at
from .rules import INDEX_NAMES, LEGACY_INDEX_VOLUME_GROWTH, IndexVolumeRule, baseline_receipt_rules


def fallback_observation(rule, slots):
    """采集程序写入的观察范围，也用于识别所有请求均失败的新回执。"""
    return {"version": 1, "rule_id": rule.rule_id, "threshold_pct": rule.growth_pct,
            "codes": list(rule.codes), "periods": [period for period, _ in slots]}


def checked_scope(marker, end):
    if not isinstance(marker, dict) or type(marker.get("version")) is not int or marker["version"] != 1:
        raise ValueError("归档回退观测版本未识别")
    rule = IndexVolumeRule(marker["rule_id"], marker["threshold_pct"],
                           tuple(marker["periods"]), tuple(marker["codes"]))
    slots = windows_at(end + MIN_DELAY, periods=rule.periods)
    if fallback_observation(rule, slots) != marker:
        raise ValueError("范围与时段不符")
    return rule


def _bar_source(bar, closed, previous, code, rule, *, whole=False):
    """验证出具金额的归档类型与事实日。日期或槽位错误的回执不能贡献上一日金额。"""
    kind = bar.get("source_kind", "ohlcv")
    day = closed.date().isoformat()
    if not whole and kind == "ohlcv" and bar["archive"] == f"ohlcv-5m/{day}.json":
        return kind
    if kind == ("previous_window_receipt" if whole else "previous_receipt") and day == previous:
        pattern = rf"{day}/{closed:%H%M}-[0-9a-f]{{32}}\.json"
        saved = datetime.fromisoformat(bar["captured_at"])
        if (re.fullmatch(pattern, bar["archive"]) and re.fullmatch(r"[0-9a-f]{64}", bar["receipt_sha256"])
                and bar["code"] == code
                and bar["source"] == "eastmoney:index_5min" and saved.utcoffset() == timedelta(hours=8)
                and MIN_DELAY <= saved - closed <= MAX_DELAY
                and (not whole or (type(bar.get("period_minutes")) is int and bar["period_minutes"] == 15))
                and any(bar["event_id"] == event_id(code, 15 if whole else 5, closed, rule_id)
                        for rule_id in baseline_receipt_rules(rule))):
            return kind
    raise ValueError("归档根来源或前日回执身份不符")


def checked_evaluation(row, stamp, end, previous, rule):
    """核对单条比较回执的身份、当窗金额、比较基数与归档来源。"""
    code, period = row["code"], row["period_minutes"]
    day = end.date().isoformat()
    if (code not in rule.codes or type(period) is not int or period not in rule.periods
            or row["event_id"] != event_id(code, period, end, rule.rule_id)
            or row["name"] != INDEX_NAMES[code]
            or row["trade_date"] != day or row["previous_trade_date"] != previous
            or row["rule_id"] != rule.rule_id or row["threshold_pct"] != rule.growth_pct
            or row["window_end"] != end.isoformat() or row["end_time"] != end.strftime("%H:%M")
            or row["start_time"] != (end - timedelta(minutes=period)).strftime("%H:%M")
            or row["source"] != "eastmoney:index_5min" or row["amount_unit"] != "CNY"
            or datetime.fromisoformat(row["captured_at"]) != stamp):
        raise ValueError("比较回执身份错位")
    amount, base = money(row["current_amount"]), money(row["previous_amount"])
    if (base <= 0 or str((amount / base - 1) * 100) != row["growth_pct"]
            or row["matched"] is not meets_growth(amount, base, rule.growth_pct)):
        raise ValueError("比较原值不一致")
    kind = "live"
    if "data_origin" in row:
        origin = row["data_origin"]
        kind = origin["kind"]
        evidence = origin["archive_rows"]
        whole = origin.get("previous_window_receipt")
        if (not isinstance(evidence, list) or (not evidence and whole is None) or not isinstance(origin["primary_error"], str)
                or not origin["primary_error"].strip() or kind not in ("archive_only", "live_and_archive")):
            raise ValueError("缺少回退证据")
        labels = {f"{d} {(end - timedelta(minutes=i)):%H:%M}"
                  for d in (day, previous) for i in range(0, period, 5)}
        used, receipt_labels = {}, []
        for bar in evidence:
            label = bar["trade_time"]
            saved = datetime.fromisoformat(bar["captured_at"])
            closed = datetime.fromisoformat(label).replace(tzinfo=end.tzinfo)
            if (label not in labels or label in used or bar["amount_unit"] != "CNY"
                    or saved.tzinfo is None or not closed <= saved <= stamp):
                raise ValueError("归档根身份、取得时点或单位错位")
            if _bar_source(bar, closed, previous, code, rule) == "previous_receipt":
                receipt_labels.append(label)
            used[label] = money(bar["amount"])
        whole_proof = None
        covered = set(used)
        if whole is not None:
            label = f"{previous} {end:%H:%M}"
            closed = datetime.fromisoformat(label).replace(tzinfo=end.tzinfo)
            if (period != 15 or whole["trade_time"] != label or whole["amount_unit"] != "CNY"
                    or money(whole["amount"]) != base or datetime.fromisoformat(whole["captured_at"]) > stamp):
                raise ValueError("上日整窗证据与比较区间或基数不同")
            _bar_source(whole, closed, previous, code, rule, whole=True)
            covered.update(t for t in labels if t[:10] == previous)
            whole_proof = (whole["event_id"], whole["archive"], whole["receipt_sha256"])
        if (kind == "archive_only") != (covered == labels):
            raise ValueError("归档根数不符")
        for d, total in ((day, amount), (previous, base)):
            values = [value for label, value in used.items() if label[:10] == d]
            if sum(values) > total or (len(values) == period // 5 and sum(values) != total):
                raise ValueError("归档根金额与该日窗口合计不符")
        fingerprint = (kind, tuple(sorted(used.items())), tuple(sorted(receipt_labels)), whole_proof)
    else:
        fingerprint = (kind, (), (), None)
    return f"{code}/{period}分钟", (amount, base, fingerprint)


def slot_observation(attempts, status, end, previous):
    if status not in ("complete", "partial", "source_failed"):
        return {"status": status}
    if any(state == "invalid_receipt" for _, state, _ in attempts):
        return {"status": "invalid_evidence"}
    marked = [receipt["archive_fallback_observation"] for _, _, receipt in attempts
              if "archive_fallback_observation" in receipt]
    if not marked and not any(isinstance(row, dict) and "data_origin" in row
                              for _, _, receipt in attempts for row in receipt["evaluations"]):
        return {"status": "legacy"}
    try:
        if marked:
            rule = checked_scope(marked[0], end)
            if any(other != marked[0] for other in marked):
                raise ValueError("同窗观测范围冲突")
        else:
            slots = windows_at(end + MIN_DELAY, periods=LEGACY_INDEX_VOLUME_GROWTH.periods)
            rule = checked_scope(fallback_observation(LEGACY_INDEX_VOLUME_GROWTH, slots), end)
        expected = {f"{code}/{p}分钟" for code in rule.codes for p in rule.periods}
        checks = {}
        latest = max(stamp for stamp, _, _ in attempts)
        full_accounting = len(marked) == len(attempts)
        for stamp, state, receipt in attempts:
            if state == "source_failed" and receipt["evaluations"]:
                raise ValueError("来源失败回执含成功的评估")
            for row in receipt["evaluations"]:
                key, evidence = checked_evaluation(row, stamp, end, previous, rule)
                if key in checks and checks[key] != evidence:
                    raise ValueError("同窗重复比较结论冲突")
                checks[key] = evidence
        for stamp, state, receipt in attempts:
            if stamp == latest:
                failures = [error.partition(": ") for error in receipt["errors"]]
                if (any(not message.strip() for _, _, message in failures)
                        or {key for key, _, _ in failures} != expected.difference(checks)):
                    full_accounting = False
        evaluated_state = ("complete" if set(checks) == expected else
                           "partial" if checks else "source_failed")
        full_accounting = full_accounting and evaluated_state == status
    except (KeyError, ValueError, TypeError, OverflowError, AttributeError):
        return {"status": "invalid_evidence"}
    recovered = sorted(key for key, (_, _, fingerprint) in checks.items() if fingerprint[0] != "live")
    receipt_checks = sorted(key for key, (_, _, fingerprint) in checks.items() if fingerprint[2])
    whole_checks = sorted(key for key, (_, _, fingerprint) in checks.items() if fingerprint[3] is not None)
    result = {"status": "verified" if full_accounting else "partial_evidence", "recovered": recovered,
              "completed_with_fallback": (bool(recovered) and status == "complete") if full_accounting else None}
    if receipt_checks:
        result["receipt_baselines"] = receipt_checks
    if whole_checks:
        result["whole_window_baselines"] = whole_checks
    return result


def summarize(observations):
    observations = list(observations)
    states = Counter(item["status"] for item in observations)
    recovered = Counter(key for item in observations for key in item.get("recovered", ()))
    receipts = Counter(key for item in observations for key in item.get("receipt_baselines", ()))
    whole = Counter(key for item in observations for key in item.get("whole_window_baselines", ()))
    observed = states["verified"]
    known = bool(observed or recovered)
    unverified = len(observations) - observed
    return {"status": ("complete" if observed and not unverified else "partial" if known else "unverified"),
            "count_scope": "按盘中回执去重统计已证实的归档补齐项。含未核验时为下界，无可核验证据时为null。等待首次回执的在途时段除外。零表示没有补齐项，不能据此判断是否尝试过回退。",
            "verified_slots": observed, "unverified_slots": unverified, "evidence_states": dict(states),
            "recovered_slots": sum(bool(item.get("recovered")) for item in observations) if known else None,
            "recovered_checks": sum(recovered.values()) if known else None,
            "recovered_by_index_period": dict(sorted(recovered.items())) if known else None,
            "receipt_baseline_checks": sum(receipts.values()) if known else None,
            "receipt_baseline_by_index_period": dict(sorted(receipts.items())) if known else None,
            "whole_window_baseline_checks": sum(whole.values()) if known else None,
            "completed_with_fallback_slots": sum(item.get("completed_with_fallback") is True
                                                 for item in observations) if observed else None}
