"""情绪核心生命周期监控编排。"""
from __future__ import annotations

import statistics
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from zoneinfo import ZoneInfo

from services.selection_risk import SelectionRisk
from services.emotion_leader import constants as C
from services.emotion_leader.tracking import annotate, load_tracking_calendar, open_dates, rank_key, tracking_view, should_archive
from services.emotion_leader.history import discover_lifecycles, load_history
from services.emotion_leader.height import load_current_height, current_height_from_payload
from services.emotion_leader.recovery import read_recovered_limits
from services.emotion_leader.metrics import fetch_metrics
from services.emotion_leader.state import plan_incremental_refresh
from services.emotion_leader.suspensions import load_suspensions, reconcile_suspensions


def _industry_map(registry) -> tuple[dict, str | None, str]:
    try:
        result = registry.call("get_stock_sw_industry_map")
    except Exception as exc:  # noqa: BLE001
        return {}, f"申万行业调用异常:{exc}", ""
    data = getattr(result, "data", None)
    if not getattr(result, "success", False) or not isinstance(data, dict) or not data:
        return {}, str(getattr(result, "error", "") or "申万行业映射不可得"), str(getattr(result, "source", "") or "")
    normalized = {str(code).split(".")[0]: value for code, value in data.items() if isinstance(value, dict)}
    return normalized, None, str(getattr(result, "source", "") or "")


def _median(rows: list[dict], key: str) -> float | None:
    values = [row.get(key) for row in rows if isinstance(row.get(key), (int, float))]
    return round(statistics.median(values), 2) if values else None


def _current_state(item: dict, up_codes: set[str], down_codes: set[str]) -> str:
    if item["code"] in up_codes:
        return "涨停"
    if item["code"] in down_codes:
        return "跌停"
    pct = item.get("today_pct_chg")
    if not isinstance(pct, (int, float)):
        return "未计算"
    if pct >= 5:
        return "上涨"
    if pct <= -5:
        return "明显回撤"
    return "震荡"


def _feedback_type(item: dict, up_codes: set[str], down_codes: set[str]) -> str:
    """把当日涨跌翻译为双向反馈，不用正涨幅门槛遮蔽核心回撤。"""

    code = str(item.get("code") or "")
    pct = item.get("today_pct_chg")
    if code in down_codes:
        return "跌停负反馈"
    if not isinstance(pct, (int, float)):
        return "未计算"
    if pct < 0:
        return "负反馈"
    if pct == 0:
        return "平盘"
    if code in up_codes or pct >= 5:
        return "强正反馈"
    return "弱正反馈"


def _active_rank_key(item: dict, _up_codes: set[str]) -> tuple:
    return rank_key(item)


def run_daily(
    conn,
    registry,
    target_date: str,
    *,
    lookback_days: int = C.DEFAULT_LOOKBACK_DAYS,
    previous_report: dict | None = None,
    full_refresh: bool = False,
    history_recovery_dir=None,
    prior_evidence_dir=None,
) -> dict:
    history = load_history(conn, target_date, lookback_days=lookback_days,
                           recovery_dir=history_recovery_dir, prior_evidence_dir=prior_evidence_dir)
    current_height = load_current_height(conn, target_date)
    if history_recovery_dir is not None and current_height["source_status"] != "complete":
        try:
            proof = read_recovered_limits(history_recovery_dir, target_date)
            current_height = current_height_from_payload({
                "date": target_date, "limit_up": {"stocks": proof["rows"]},
            }, target_date)
            current_height.update(recovered_at=proof["retrieved_at"], source_sha256=proof["source_sha256"],
                                  source="tushare.xyz:limit_list_d:historical-recovery")
        except (OSError, ValueError, TypeError, KeyError, AttributeError):
            pass
    base = {
        "date": target_date,
        "generated_at": datetime.now(ZoneInfo("Asia/Shanghai")).isoformat(timespec="seconds"),
        "lookback_days": lookback_days,
        "coverage": history["coverage"],
        "current_height": current_height,
        "recovered_sources": history.get("recovered_sources", []),
        "missing_dates": history["missing_dates"],
        "source_errors": list(history["errors"]),
        "definition": "非ST二连板自动发现；三板或当日连板高度前二自动晋级；复盘第5步人工核心合并",
        "fact_source": "sqlite:daily_market.raw_data + provider:get_stock_daily_range/get_stock_adj_factor_range",
    }
    if history.get("recovered_sources"):
        base["fact_source"] += " + local:limit_list_d (verified archive)"
    if not history["target_ok"]:
        return {
            **base,
            "status": "source_failed",
            "active": [],
            "archived": [],
            "new_candidates": [],
            "promoted_today": [],
            "height_breakthrough": {
                "status": "missing_data",
                "source_status": "failed",
                "as_of": target_date,
                "lookback_open_days": C.HEIGHT_BREAKTHROUGH_LOOKBACK_OPEN_DAYS,
                "previous_window_start": "",
                "previous_window_end": "",
                "current_max_height": None,
                "previous_max_height": None,
                "leaders": [],
                "reason": "目标日涨跌停事实不完整",
            },
            "summary": {},
        }

    discovered = discover_lifecycles(conn, history)
    height_breakthrough = discovered["height_breakthrough"]
    if height_breakthrough.get("status") == "missing_data":
        reason = str(height_breakthrough.get("reason") or "高度节点证据不完整")
        base["source_errors"].append(f"情绪高度节点:{reason}")
    calendar = load_tracking_calendar(conn, target_date, lookback_days)
    dates = open_dates(calendar, target_date)
    base["tracking_calendar"] = calendar
    if not dates:
        base["source_errors"].append("核心分区:交易日历不完整，人工时效待核验")
    risk = SelectionRisk(target_date)
    promoted = [annotate(item, target_date, dates) for item in discovered["promoted"]
                if item.get("manual_confirmed") or not risk.excludes(item["code"], item.get("name"))]
    refresh_items, cached_archived, refresh = plan_incremental_refresh(
        promoted,
        previous_report,
        discovered["current_limit_up_codes"],
        target_date,
        full_refresh=full_refresh,
    )
    base["refresh"] = refresh
    from services.emotion_leader import wave_evidence
    from services.volume_concentration.capacity_history import build as build_capacity_history
    # 一次只读5日背景；缺表/缺日历仅降级证据卡，不改变核心发现和排序。
    try:
        capacity_background = build_capacity_history(conn, target_date, days=5)
    except (ValueError, TypeError, AttributeError, sqlite3.Error):
        capacity_background = {'calendar_status': 'source_failed', 'history': []}
    from analyzers.market_strength import history as strength_history, card_context as strength_context
    strength_background = strength_history(conn, target_date)
    sw_map, sw_error, sw_source = _industry_map(registry)
    if sw_error:
        base["source_errors"].append(sw_error)

    def _load(item: dict) -> tuple[dict, dict]:
        return item, fetch_metrics(registry, item, target_date)

    enriched: list[dict] = []
    if refresh_items:
        with ThreadPoolExecutor(max_workers=C.FETCH_WORKERS, thread_name_prefix="emotion-leader") as executor:
            for item, metric in executor.map(_load, refresh_items):
                row = {**item, **metric}
                row["metric_as_of"] = target_date
                sw = sw_map.get(item["code"].split(".")[0], {})
                sw_l2 = str(sw.get("sw_l2") or "").strip()
                row["industry"] = item.get("manual_sector") or sw_l2 or item.get("limit_industry") or "未分类"
                row["industry_source"] = (
                    "manual_step5" if item.get("manual_sector")
                    else sw_source if sw_l2
                    else "limit_list" if item.get("limit_industry")
                    else "missing"
                )
                if item.get("manual_phase") in C.MANUAL_WAVE_LABELS:
                    row["wave_label"] = item["manual_phase"]
                    row["wave_source"] = "manual_step5"
                else:
                    row["wave_source"] = "mechanical_judgment"
                row[wave_evidence.KEY] = wave_evidence.attach_sector(
                    row.get(wave_evidence.KEY) or wave_evidence.missing(target_date, '行情或复权不可用'),
                    capacity_background, sw_l2)
                row[wave_evidence.KEY]['breadth'] = strength_context(strength_background, sw_l2)
                row["current_state"] = _current_state(
                    row, discovered["current_limit_up_codes"], discovered["current_down_codes"])
                row["feedback_type"] = _feedback_type(
                    row, discovered["current_limit_up_codes"], discovered["current_down_codes"])
                row = annotate(row, target_date, dates)
                row["archived"] = should_archive(row)
                enriched.append(row)

    active = [row for row in enriched if not row.get("archived")]
    archived = [row for row in enriched if row.get("archived")] + cached_archived
    active.sort(
        key=lambda row: _active_rank_key(
            row, discovered["current_limit_up_codes"]
        ),
        reverse=True,
    )
    archived.sort(key=lambda row: (row.get("last_limit_up_date") or "", row["code"]), reverse=True)

    metric_errors = [
        f"{row['code']}:{row.get('metric_error')}"
        for row in enriched if row.get("metric_status") != "ok"
    ]
    base["source_errors"].extend(metric_errors)
    candidates_today = [
        item for item in discovered["candidates"]
        if item.get("candidate_date") == target_date
    ]
    candidates_today = risk.keep(candidates_today)
    promoted_today = [row for row in active if row.get("promoted_date") == target_date]
    status = "partial" if base["source_errors"] or history["missing_dates"] else "ok"
    result = {
        **base,
        "status": status,
        "active": active,
        "archived": archived,
        "new_candidates": candidates_today, "selection_risk": risk.audit,
        "promoted_today": promoted_today,
        "height_breakthrough": height_breakthrough,
        "all_candidate_count": len(discovered["candidates"]),
        "summary": {
            "active_count": len(active),
            "archived_count": len(archived),
            "today_limit_up_count": sum(row["code"] in discovered["current_limit_up_codes"] for row in active),
            "today_limit_down_count": sum(row["code"] in discovered["current_down_codes"] for row in active),
            "new_peak_count": sum(row.get("new_peak_today") is True for row in active),
            "height_breakthrough_count": len(
                height_breakthrough.get("leaders") or []
            ),
            "interval_gain_median_pct": _median(active, "interval_gain_pct"),
            "distance_from_peak_median_pct": _median(active, "distance_from_peak_pct"),
        },
    }

    result = reconcile_suspensions(result, load_suspensions(conn, target_date))
    view = tracking_view(result)
    result["tracking_policy"] = {"version": view["policy_version"],
                                 "manual_open_days": C.MANUAL_PRIORITY_OPEN_DAYS,
                                 "current_open_days": C.CURRENT_CORE_OPEN_DAYS}
    result["summary"].update({f"{group}_tracking_count": len(view[group])
                              for group in ("current", "history", "unverified")})
    return result
