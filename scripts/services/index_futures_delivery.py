"""股指期货常规交割日的只读日程提醒；不把规则推算冒充逐月公告。"""
from __future__ import annotations

import sqlite3
from contextlib import closing
from datetime import date, timedelta
from html import escape
from pathlib import Path

NEAR_OPEN_DAYS = 5
GAP = "股指期货交割日历数据不完整"
RULE_URL = "https://www.cffex.com.cn/cn/ssxz/20220718/43093.html"
PRODUCT_URLS = (
    ("IF 沪深300", "https://www.cffex.com.cn/cn/hs300.html"),
    ("IH 上证50", "https://www.cffex.com.cn/cn/sz50gzqh.html"),
    ("IC 中证500", "https://www.cffex.com.cn/cn/zz500.html"),
    ("IM 中证1000", "https://www.cffex.com.cn/u/cms/www/202207/18190308vxpv.pdf"),
)


def _third_friday(month: date) -> date:
    first = month.replace(day=1)
    return first + timedelta(days=(4 - first.weekday()) % 7 + 14)


def load_delivery_window(db_path: str | Path, report_date: str) -> dict:
    """使用完整 SSE 自然日日历作常规交易日代理；缺日/非法状态不推断。"""
    day = date.fromisoformat(report_date)
    result = {"report_date": report_date, "status": "missing-data", "errors": [],
              "nominal_date": None, "delivery_date": None, "remaining_open_days": None,
              "contract_month": None, "near": False, "calendar_exchange": "SSE",
              "notice_verified": False}
    try:
        with closing(sqlite3.connect(Path(db_path).resolve().as_uri() + "?mode=ro", uri=True)) as conn:
            rows = conn.execute(
                "SELECT date, is_open, exchange FROM trade_calendar WHERE date BETWEEN ? AND ?",
                (day.replace(day=1).isoformat(), (day + timedelta(days=75)).isoformat()),
            ).fetchall()
        calendar = {}
        for raw_date, is_open, exchange in rows:
            if raw_date in calendar:
                raise ValueError("交易日历含重复日期")
            calendar[raw_date] = (is_open, exchange)

        def state(current: date) -> int:
            value = calendar.get(current.isoformat())
            if value is None or type(value[0]) is not int or value[0] not in (0, 1) or value[1] != "SSE":
                raise ValueError(f"{current.isoformat()} 缺少有效 SSE 日历状态")
            return value[0]

        month = day.replace(day=1)
        # 本月已交割时切下月（含跨年）；每次顺延均逐自然日核验，不能跳过缺日。
        for _ in range(2):
            nominal = _third_friday(month)
            delivery = nominal
            for _ in range(32):
                if state(delivery):
                    break
                delivery += timedelta(days=1)
            else:
                raise ValueError("交割基准日后32日未找到已核验开放日")
            if delivery >= day:
                remaining = 0
                cursor = day
                while cursor <= delivery:
                    is_open = state(cursor)
                    if cursor > day:
                        remaining += is_open
                    cursor += timedelta(days=1)
                result.update(status="complete", nominal_date=nominal.isoformat(),
                              delivery_date=delivery.isoformat(), remaining_open_days=remaining,
                              contract_month=month.strftime("%y%m"),
                              near=remaining <= NEAR_OPEN_DAYS)
                return result
            month = (month.replace(day=28) + timedelta(days=4)).replace(day=1)
        raise ValueError("未找到下一交割日")
    except (sqlite3.Error, OSError, ValueError) as exc:
        result["errors"] = [str(exc)]
        return result


def render_delivery_window(window: dict | None, report_date: str) -> tuple[str, str, str]:
    """返回⑥正文、速览短提示及 ops 缺口；没有来源时也不得静默漏提示。"""
    attrs = (f'data-as-of="{escape(report_date, quote=True)}" '
             f'data-near-open-days="{NEAR_OPEN_DAYS}" data-calendar-source="trade_calendar:SSE" '
             'data-date-basis="rule-derived" data-notice-verified="false"')
    if not window or window.get("report_date") != report_date or window.get("status") != "complete":
        errors = window.get("errors", []) if window else []
        reason = "；".join(errors) or "未取得同报告日的完整日历推算"
        fragment = (f'<p data-index-futures-delivery="missing-data" {attrs} '
                    f'data-source-status="partial">[事实] {GAP}，无法判断是否临近交割；'
                    '未计算剩余交易日。</p>')
        return fragment, "", f'<p data-delivery-gap="v1">[事实] {GAP}：{escape(reason)}。</p>'
    delivery = window["delivery_date"]
    nominal = window["nominal_date"]
    remaining = window["remaining_open_days"]
    near = window["near"]
    when = "报告日为规则推算交割日" if remaining == 0 else f"距规则推算交割日还有 {remaining} 个交易日"
    title = "股指期货交割提醒" if near else "股指期货交割日程"
    contracts = " / ".join(f"{code}{window['contract_month']}" for code in ("IF", "IH", "IC", "IM"))
    shifted = f"；基准日 {nominal} 休市，按日历顺延" if delivery != nominal else ""
    links = " / ".join(f'<a href="{url}" target="_blank" rel="noopener noreferrer">{name}</a>'
                       for name, url in PRODUCT_URLS)
    text = f"[判断] {title}：{delivery}，{when}；到期合约 {contracts}{shifted}。"
    fragment = (f'<div data-index-futures-delivery="{"v1" if near else "none"}" {attrs} '
                f'data-source-status="complete" data-delivery-date="{delivery}" '
                f'data-remaining-open-days="{remaining}" class="callout {"risk" if near else ""}">'
                f'<p><strong>{escape(text)}</strong></p>'
                f'<p>[事实] <a href="{RULE_URL}" target="_blank" rel="noopener noreferrer">中金所规则</a>：'
                '到期月第三个星期五为最后交易日及交割日；休假或异常未交易时顺延至下一交易日。'
                f'品种：{links}。</p>'
                f'<p>[判断] 提醒窗为交割前 {NEAR_OPEN_DAYS} 个交易日至当日；'
                '剩余天数不含报告日、含交割日。日期由规则与本地 SSE 日历推算，'
                '尚未核验当月交割公告及中金所临时调整；仅作日程提醒，不预设涨跌方向。</p></div>')
    brief = (f'<p data-index-futures-delivery-brief="v1">[判断] 股指期货交割临近：'
             f'{delivery}（规则推算），{when}；详见⑥节点。</p>') if near else ""
    return fragment, brief, ""
