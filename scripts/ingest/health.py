"""采集健康统计。只处理同一个只读事务返回的记录，保留查询排序。"""
from __future__ import annotations

from datetime import date, datetime, timedelta
from typing import Any

from ingest.labels import health_status_label, health_status_reason, short_interface_meaning


def failure_group(item: dict[str, Any], *, note: str | None, end_date: date) -> dict[str, Any]:
    """从最近一次失败日起倒数连续自然日。同日多条只占一天。"""
    failure_dates = sorted(
        {
            value
            for value in str(item.get("failure_dates_csv") or "").split(",")
            if value
        },
        reverse=True,
    )
    consecutive_failure_days = 0
    if failure_dates:
        cursor = datetime.strptime(failure_dates[0], "%Y-%m-%d").date()
        for value in failure_dates:
            current = datetime.strptime(value, "%Y-%m-%d").date()
            if current != cursor:
                break
            consecutive_failure_days += 1
            cursor = current - timedelta(days=1)
    last_success_biz_date = item.get("last_success_biz_date")
    days_since_last_success = None
    if last_success_biz_date:
        last_success_date = datetime.strptime(last_success_biz_date, "%Y-%m-%d").date()
        days_since_last_success = (end_date - last_success_date).days
    return {
        **item,
        "interface_note": note,
        "interface_label": short_interface_meaning(item.get("interface_name"), note),
        "consecutive_failure_days": consecutive_failure_days,
        "days_since_last_success": days_since_last_success,
    }


def summarize_health(
    *, groups: list[dict[str, Any]], daily_rows: list[dict[str, Any]], total_runs: int,
    coverage: dict[str, Any] | None, start_date: str, end_date: str, days: int,
    limit: int, stage: str | None, interface_name: str | None,
) -> dict[str, Any]:
    """排名只截展示列表，计数与失败率使用所有接口。"""
    top_groups = groups[:limit]
    failed_interface_count = len(groups)
    never_succeeded_count = sum(1 for item in groups if not item.get("last_success_biz_date"))
    total_failures = sum(int(item["failure_count"] or 0) for item in groups)
    unresolved_failures = sum(int(item["unresolved_count"] or 0) for item in groups)
    failure_rate = round(total_failures / total_runs, 4) if total_runs else None
    top_consecutive_failure_days = top_groups[0].get("consecutive_failure_days", 0) if top_groups else 0
    status_inputs = dict(
        unresolved_failures=unresolved_failures,
        failed_interface_count=failed_interface_count,
        never_succeeded_count=never_succeeded_count,
        consecutive_failure_days=top_consecutive_failure_days,
        total_failures=total_failures,
    )
    summary_status_label = health_status_label(**status_inputs)
    summary_status_reason = health_status_reason(**status_inputs)
    if coverage:
        if not total_failures or (summary_status_label == "有波动" and coverage["status"] != "稳定"):
            summary_status_label = coverage["status"]
            summary_status_reason = coverage["reason"]
        else:
            summary_status_reason += " " + coverage["reason"]
    elif not total_runs and not total_failures:
        summary_status_label, summary_status_reason = "未核验", "窗口内无运行记录。"
    return {
        "coverage": coverage,
        "start_date": start_date,
        "end_date": end_date,
        "days": days,
        "stage": stage,
        "interface_name": interface_name,
        "total_runs": total_runs,
        "total_failures": total_failures,
        "unresolved_failures": unresolved_failures,
        "failed_interface_count": failed_interface_count,
        "never_succeeded_count": never_succeeded_count,
        "failure_rate": failure_rate,
        "status_label": summary_status_label,
        "status_reason": summary_status_reason,
        "top_failed_interfaces": top_groups,
        "daily_failures": daily_rows,
    }
