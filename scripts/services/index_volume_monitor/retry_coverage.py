"""核对主动补查的认领、首查回执和实际结果，按收盘窗口去重。"""
from collections import Counter
from datetime import datetime
import json

from .core import MAX_DELAY, event_id
from .targeted_retry import REQUEST_BUDGET, opening_ready_at, retry_claim_path, retryable_data_status


def _unique(items):
    if not isinstance(items, list) or not all(isinstance(item, str) for item in items):
        raise ValueError("补查记录需要列表")
    values = set(items)
    if len(values) != len(items):
        raise ValueError("同批补查项重复")
    return values


def _claim(root, end, rule_id, now, *, opening=False):
    path = retry_claim_path(root, end, rule_id, opening=opening)
    try:
        record = json.loads(path.read_bytes())
    except FileNotFoundError:
        return None
    claimed = datetime.fromisoformat(record["claimed_at"])
    if claimed > now:
        return None
    if (record["rule_id"] != rule_id or record["window_end"] != end.isoformat()
            or not end <= claimed <= end + MAX_DELAY):
        raise ValueError("补查认领身份或时点错误")
    return record


def _verified(retried=False, codes=(), recovered=(), matched=(), completed=False):
    return {"status": "verified", "retried": retried, "requested_codes": sorted(codes),
            "recovered_checks": sorted(recovered), "matched_checks": sorted(matched),
            "completed_by_retry": completed}


def retry_slot(root, end, previous, now, attempts, fallback_status, *, opening=False, parent_status=None):
    """正常完成从标准回执验收；超时未生成标准回执时从已结算的认领查实发数。"""
    if not attempts:
        return {"status": "no_receipt"}
    eligible_field = "opening_retry_eligible" if opening else "retry_eligible"
    outcome_field = "opening_retry" if opening else "targeted_retry"
    normal = {item["_filename"]: item for _, _, item in attempts if eligible_field in item}
    outcomes = [item for _, _, item in attempts if outcome_field in item]
    try:
        if opening:
            enabled = [item for _, _, item in attempts if item.get("opening_retry_enabled") is True
                       and "retry_eligible" in item and item.get("input_by") == "launchd"]
            if not enabled:
                return {"status": "invalid_evidence" if normal or outcomes else "legacy"}
            if parent_status != "verified":
                return {"status": parent_status or "invalid_evidence"}
            if not normal and not outcomes:
                # 首查已覆盖，或普通补查在生成回执前过期。旧版无启用标记，不能按零计。
                rule_id = enabled[0]["archive_fallback_observation"]["rule_id"]
                if any("targeted_retry" in item for _, _, item in attempts) or _claim(root, end, rule_id, now, opening=True):
                    return {"status": "invalid_evidence"}
                return _verified()
        if not normal and not outcomes:
            return {"status": "legacy"}
        if not normal or fallback_status != "verified":
            return {"status": "invalid_evidence"}
        scope = next(iter(normal.values()))["archive_fallback_observation"]
        rule_id = scope["rule_id"]
        ids = {event_id(code, period, end, rule_id): code
               for code in scope["codes"] for period in scope["periods"]}
        eligible = {name: _unique(item[eligible_field]) for name, item in normal.items()}
        if any(item.get("input_by") != "launchd" or item.get("archive_fallback_observation") != scope
               or not eligible[name] <= ids.keys() for name, item in normal.items()):
            raise ValueError("首查范围错位")

        parent_claim, settled_at = None, None
        if opening:
            for name, item in normal.items():
                parent = item["targeted_retry"]
                pending = _unique(parent["requested_checks"]) - _unique(parent["recovered_checks"])
                if not eligible[name] <= pending:
                    raise ValueError("开盘补查项超出上次实查范围")
            parent_claim = _claim(root, end, rule_id, now)
            if parent_claim and parent_claim["status"] != "claimed":
                stamp = datetime.fromisoformat(parent_claim["observed_at"])
                if stamp <= now:
                    settled_parent = normal[parent_claim["report_path"]]
                    settled_eligible = _unique(parent_claim["opening_retry_eligible"])
                    if (stamp < datetime.fromisoformat(settled_parent["observed_at"])
                            or any(values != settled_eligible for values in eligible.values())):
                        raise ValueError("普通补查结算时点或可重试名单与回执不符")
                    settled_at = stamp
        claims = _claim(root, end, rule_id, now, opening=opening)
        if outcomes:
            # 同一次投递回执被复制时按同一批验收，冲突的补查结果不择一。
            retry = outcomes[0]
            info = retry[outcome_field]
            for item in outcomes[1:]:
                if item[outcome_field] != info or item["evaluations"] != retry["evaluations"] or item["status"] != retry["status"]:
                    raise ValueError("同一时段的补查结果冲突")
        elif claims is not None:
            info = claims
            retry = None
        else:
            if opening and all(not eligible[name] or opening_ready_at(datetime.fromisoformat(item["observed_at"]), settled_at)
                               + REQUEST_BUDGET > end + MAX_DELAY for name, item in normal.items()):
                return _verified()
            return {"status": "missing_outcome"} if any(eligible.values()) else _verified()

        first_name = info["first_report"]
        first = normal[first_name]
        claimed = datetime.fromisoformat(info["claimed_at"])
        if opening:
            if (claims is None or settled_at is None or parent_claim.get("report_path") != first_name
                    or retryable_data_status(parent_claim) != first["status"]
                    or opening_ready_at(datetime.fromisoformat(first["observed_at"]), settled_at) > claimed
                    or claimed + REQUEST_BUDGET > end + MAX_DELAY):
                raise ValueError("开盘补查缺少同窗已结算的普通补查或时间不足")
        if (info["window_end"] != end.isoformat() or info["rule_id"] != rule_id
                or info["previous_trade_date"] != previous
                or not datetime.fromisoformat(first["observed_at"]) <= claimed <= now
                or claimed > end + MAX_DELAY or first["status"] not in ("partial", "source_failed")):
            raise ValueError("补查与首查错位")
        requested = _unique(info["requested_checks"])
        if not requested or not requested <= eligible[first_name]:
            raise ValueError("补查包含非首查缺口")
        if claims is not None:
            if (claims["previous_trade_date"] != previous or claims["first_report"] != first_name
                    or datetime.fromisoformat(claims["claimed_at"]) != claimed
                    or _unique(claims["requested_checks"]) != requested):
                raise ValueError("认领与结果归属不符")
        if retry is None:
            if info["status"] == "claimed" or datetime.fromisoformat(info["observed_at"]) > now:
                return {"status": "claimed_without_result"}
            if (info["status"] == "retry_skipped" and not info.get("report_path")
                    and all(info[key] == [] for key in ("requested_codes", "recovered_checks", "matched_checks"))):
                return _verified()
            if (info["status"] != "expired_window" or info.get("report_path")
                    or info["recovered_checks"] or info["matched_checks"]):
                return {"status": "missing_outcome"}
            if datetime.fromisoformat(info["observed_at"]) <= end + MAX_DELAY:
                raise ValueError("未到截止时刻的过期回执")
            codes = _unique(info["requested_codes"])
            if not codes <= {ids[key] for key in requested}:
                raise ValueError("过期请求身份错位")
            return _verified(retried=bool(codes), codes=codes)

        start = datetime.fromisoformat(retry["captured_at"])
        if start < claimed or retry["input_by"] != "launchd" or retry["archive_fallback_observation"] != scope:
            raise ValueError("补查时点或归属错位")
        codes = _unique(info["requested_codes"])
        recovered = _unique(info["recovered_checks"])
        matched = _unique(info["matched_checks"])
        rows = retry["evaluations"]
        if claims is not None and claims["status"] != "claimed" and datetime.fromisoformat(claims["observed_at"]) <= now:
            report_name = claims.get("report_path")
            if report_name and report_name not in {r["_filename"] for r in outcomes}:
                raise ValueError("认领结算引用了其他结果回执")
            if (codes != _unique(claims["requested_codes"]) or recovered != _unique(claims["recovered_checks"])
                    or matched != _unique(claims["matched_checks"])):
                raise ValueError("认领结算与标准回执冲突")
        earlier = {row["event_id"] for stamp, _, item in attempts if stamp <= start and outcome_field not in item
                   for row in item["evaluations"]}
        if (requested & earlier or not codes <= {ids[key] for key in requested}
                or not recovered <= requested or not {ids[key] for key in recovered} <= codes
                or recovered != {row["event_id"] for row in rows}
                or matched != {row["event_id"] for row in rows if row["matched"]}):
            raise ValueError("补查结果与同窗逐项回执不符")
        complete = bool(recovered) and retry["status"] == "complete" and earlier | recovered == ids.keys()
        return _verified(retried=bool(codes), codes=codes, recovered=recovered, matched=matched, completed=complete)
    except (OSError, KeyError, AttributeError, TypeError, ValueError, OverflowError):
        return {"status": "invalid_evidence"}


def retry_summary(slots, excluded=()):
    slots = list(slots)
    states = Counter(slot["status"] for slot in slots)
    known = [slot for slot in slots if slot["status"] == "verified"]
    return {
        "status": ("complete" if known and len(known) == len(slots) and not excluded else "partial" if known else "unverified"),
        "count_scope": "只计有实发和结果证据的主动补查，额外请求按指数调用计。含未核验时为下界，仅认领和没有结果回执不推定已发，命中不代表送达。",
        "verified_slots": len(known), "unverified_slots": len(slots) - len(known), "evidence_states": dict(states),
        "retry_slots": sum(item["retried"] for item in known) if known else None,
        "additional_requests": sum(len(item["requested_codes"]) for item in known) if known else None,
        "recovered_checks": sum(len(item["recovered_checks"]) for item in known) if known else None,
        "matched_checks": sum(len(item["matched_checks"]) for item in known) if known else None,
        "completed_by_retry_slots": sum(item["completed_by_retry"] for item in known) if known else None,
    }
