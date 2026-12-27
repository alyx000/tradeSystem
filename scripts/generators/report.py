"""
报告生成器
将采集到的原始数据转化为可推送的报告（Markdown格式 + YAML存档）
"""
from __future__ import annotations

import logging
import math
from datetime import datetime
from pathlib import Path

import yaml

from services.post_feedback import FEEDBACK_KEYS, source_digest
from utils.post_archive import archive_lock, atomic_write_archive, read_archive
from utils import is_st_stock
from generators.sector_rhythm import rhythm_streak, rhythm_window_cells, signed_pct
from utils.etf_flow import etf_previous_session, label_etf_flow
from utils.hk_indices import hk_indices_view
from utils.sector_fund_flow import fund_flow_rows_view
from utils.fx_validation import (
    CHINAMONEY_C_SWAP_ALLOWED_URLS,
    CHINAMONEY_C_SWAP_SOURCES,
    CHINAMONEY_SPOT_URL,
    validate_usd_cny_spot_values,
    validate_usd_cny_swap_values,
)

logger = logging.getLogger(__name__)

BASE_DIR = Path(__file__).resolve().parent.parent.parent


def _validate_chinamoney_report_item(
    info: dict,
    *,
    expected_date: str,
    expected_source: str,
    expected_url: str | set[str] | frozenset[str],
    allowed_status: set[str],
    time_field: str,
) -> str | None:
    status = info.get("status")
    if status not in allowed_status:
        return f"状态 {status or '缺失'} 未通过采集校验"
    if info.get("_source") != expected_source:
        return "中国货币网来源端点不匹配"
    allowed_urls = {expected_url} if isinstance(expected_url, str) else expected_url
    if info.get("_source_url") not in allowed_urls:
        return "中国货币网来源 URL 不匹配"
    if info.get("validated_for_date") != expected_date:
        return "缺少采集器的目标日期校验标记"
    try:
        expected_day = datetime.strptime(expected_date, "%Y-%m-%d").date()
        source_day = datetime.strptime(str(info.get("source_date")), "%Y-%m-%d").date()
        observed_at = datetime.strptime(
            str(info.get(time_field))[:19], "%Y-%m-%d %H:%M:%S"
        )
    except (TypeError, ValueError):
        return "日期或时间字段无效"
    if source_day != observed_at.date():
        return "来源日期与时间字段不一致"
    if source_day != expected_day:
        return "来源日期与采集器预期日期不一致"
    return None


def _render_forex_and_swaps(
    lines: list[str],
    market_data: dict,
    report_date: str,
    phase: str,
) -> None:
    context = market_data.get("_fx_context")
    context_error = None
    expected_spot_date = None
    expected_swap_date = None
    if not isinstance(context, dict) or context.get("phase") != phase:
        context_error = "缺少匹配的汇率采集上下文"
    else:
        expected_spot_date = context.get("spot_expected_date")
        expected_swap_date = context.get("swap_expected_date")
        try:
            report_day = datetime.strptime(report_date, "%Y-%m-%d").date()
            spot_day = datetime.strptime(str(expected_spot_date), "%Y-%m-%d").date()
            swap_day = datetime.strptime(str(expected_swap_date), "%Y-%m-%d").date()
        except (TypeError, ValueError):
            context_error = "汇率采集上下文日期无效"
        else:
            if spot_day != report_day:
                context_error = "即期预期日期与报告日期不一致"
            elif phase == "post" and swap_day != report_day:
                context_error = "盘后掉期预期日期与报告日期不一致"
            elif phase == "pre" and not swap_day < report_day:
                context_error = "盘前掉期预期日期不是报告日前一交易日"

    allowed_status = {"latest_available"} if phase == "pre" else {"ok"}
    for key, info in market_data.get("forex", {}).items():
        if not isinstance(info, dict):
            lines.append(f"- {key}: 数据获取失败: 数据结构无效")
            continue
        if info.get("error"):
            lines.append(f"- {key}: 数据获取失败: {info['error']}")
            continue
        if key == "usd_cny":
            validation_error = context_error or _validate_chinamoney_report_item(
                info,
                expected_date=str(expected_spot_date),
                expected_source="chinamoney:rfx-sp-quot",
                expected_url=CHINAMONEY_SPOT_URL,
                allowed_status=allowed_status,
                time_field="snapshot_time",
            )
            if not validation_error and (
                info.get("pair") != "USD/CNY"
                or info.get("mid") is None
                or info.get("close") is None
                or info.get("price_kind") != "computed_bid_ask_mid"
                or info.get("close_semantics") != "computed_bid_ask_mid"
                or info.get("mid_method") != "bid_ask_arithmetic_mean"
            ):
                validation_error = "即期报价字段语义未通过校验"
            if not validation_error:
                try:
                    validate_usd_cny_spot_values(
                        info.get("bid"), info.get("ask"), info.get("mid")
                    )
                    validate_usd_cny_spot_values(
                        info.get("bid"), info.get("ask"), info.get("close")
                    )
                except ValueError:
                    validation_error = "即期报价数值未通过校验"
            if not validation_error and phase == "pre":
                snapshot_at = datetime.strptime(
                    str(info["snapshot_time"])[:19], "%Y-%m-%d %H:%M:%S"
                )
                if snapshot_at.time() >= datetime.strptime("09:30:00", "%H:%M:%S").time():
                    validation_error = "盘前即期页面更新时间不早于 09:30"
            if validation_error:
                lines.append(f"- {key}: 数据可信度校验失败: {validation_error}")
                continue
        pct = info.get("change_pct")
        if pct is None:
            bid = info.get("bid")
            ask = info.get("ask")
            snapshot_time = info.get("snapshot_time")
            detail = ""
            if bid is not None and ask is not None:
                detail = f"（系统按买 {bid} / 卖 {ask} 计算中值"
                if info.get("status") == "latest_available":
                    detail += "，最新可用快照"
                if snapshot_time:
                    detail += f"，数据页更新于 {snapshot_time}"
                if str(info.get("_source", "")).startswith("chinamoney:"):
                    detail += "，来源 中国货币网"
                detail += "）"
            lines.append(
                f"- [事实] {info.get('name', key)}: {info.get('close', 'N/A')}{detail} [★★★]"
            )
        else:
            sign = "+" if pct >= 0 else ""
            lines.append(
                f"- [事实] {info.get('name', key)}: {info.get('close', 'N/A')} ({sign}{pct}%) [★★★]"
            )

    for key, info in market_data.get("fx_swaps", {}).items():
        if not isinstance(info, dict):
            lines.append(f"- {key}: 数据获取失败: 数据结构无效")
            continue
        if info.get("error"):
            lines.append(f"- {key}: 数据获取失败: {info['error']}")
            continue
        validation_error = context_error or _validate_chinamoney_report_item(
            info,
            expected_date=str(expected_swap_date),
            expected_source="chinamoney:fx-c-swap-fixing",
            expected_url=CHINAMONEY_C_SWAP_ALLOWED_URLS,
            allowed_status=allowed_status,
            time_field="curve_time",
        )
        if not validation_error:
            curve_at = datetime.strptime(
                str(info["curve_time"])[:19], "%Y-%m-%d %H:%M:%S"
            )
            if (
                info.get("pair") != "USD/CNY"
                or info.get("tenor") != "1Y"
                or info.get("price_kind") != "c_swap_fixing"
                or info.get("quote_source") not in CHINAMONEY_C_SWAP_SOURCES
                or info.get("fixing_source") != info.get("quote_source")
                or curve_at.strftime("%H:%M:%S") != "16:30:00"
            ):
                validation_error = "C-Swap 定盘字段语义未通过校验"
        if not validation_error:
            try:
                validate_usd_cny_swap_values(
                    info.get("swap_point_pips"), info.get("forward_rate")
                )
            except ValueError:
                validation_error = "C-Swap 定盘数值未通过校验"
        if validation_error:
            lines.append(f"- {key}: 数据可信度校验失败: {validation_error}")
            continue
        curve_time = info.get("curve_time")
        source = info.get("quote_source")
        detail_parts = []
        if info.get("forward_rate") is not None:
            detail_parts.append(f"全价汇率 {info['forward_rate']}")
        if source:
            detail_parts.append(source)
        if curve_time:
            detail_parts.append(f"截至 {curve_time}")
        if str(info.get("_source", "")).startswith("chinamoney:"):
            detail_parts.append("来源 中国货币网")
        detail = f"（{'，'.join(detail_parts)}）" if detail_parts else ""
        lines.append(
            f"- [事实] {info.get('name', key)}: "
            f"{info.get('swap_point_pips', 'N/A')} Pips{detail} [★★★]"
        )


def _retain_recovered_sources(existing, live, day):
    """重跑盘后时保留当日晚间已修好的来源，以同一份数据渲染和发布。"""
    from services.daily_leaders.readiness import DATED_BLOCKS
    from services.daily_leaders.recovery import RANKING_SOURCES, verified_recovery_block

    from contextlib import closing, ExitStack
    from db.connection import get_readonly_connection

    retained = {}
    with ExitStack() as stack:
        conn = None
        for key in (*DATED_BLOCKS, *RANKING_SOURCES):
            block = existing.get(key)
            receipt = block.get("_recovery") if isinstance(block, dict) else None
            if not (isinstance(receipt, dict) and receipt.get("fact_date") == day
                    and receipt.get("input_by") == "launchd"):
                continue
            candidate = live.get(key)
            if conn is None and any(isinstance(item, dict) and
                                    (item.get("data") == [] or item.get("retired_codes") is not None)
                                    for item in (block, candidate)):
                conn = stack.enter_context(closing(get_readonly_connection()))
            if verified_recovery_block(conn, day, key, block) and not verified_recovery_block(conn, day, key, candidate):
                retained[key] = block
    return retained


class ReportGenerator:
    """报告生成器"""

    def __init__(self):
        self.daily_dir = BASE_DIR / "daily"

    def _ensure_dir(self, date: str) -> Path:
        d = self.daily_dir / date
        d.mkdir(parents=True, exist_ok=True)
        return d

    # ==========================================
    # 盘前简报
    # ==========================================

    def generate_pre_market(
        self,
        date: str,
        market_data: dict,
        holdings_announcements: dict,
        watchlist_announcements: dict | None = None,
        news: list[dict] | None = None,
        calendar_events: list[dict] | None = None,
        holdings_info: dict | None = None,
        watchlist_info: dict | None = None,
        holdings_signals: dict | None = None,
    ) -> tuple[str, str]:
        """
        生成盘前简报。
        返回: (markdown报告文本, yaml存档路径)
        """
        watchlist_announcements = watchlist_announcements or {}
        lines = [f"# 盘前简报 {date}\n", f"生成时间: {datetime.now().strftime('%H:%M')}\n"]

        snap = market_data.get("prev_session_snapshot") or {}
        if snap.get("date"):
            lines.append("## 昨日（上一交易日）盘面摘要\n")
            lines.append(f"> 数据日期: {snap.get('date')}\n")
            shc = snap.get("sh_index_close")
            shp = snap.get("sh_index_change_pct")
            if shc is not None:
                sp = shp if shp is None else (f"+{shp}" if shp >= 0 else str(shp))
                lines.append(f"- [事实] 上证收盘: {shc}（{sp}%）" if shp is not None else f"- [事实] 上证收盘: {shc}")
            ta = snap.get("total_amount")
            if ta is not None:
                lines.append(f"- [事实] 两市成交额: {ta} 亿元 [★★★]")
            lu, ld = snap.get("limit_up_count"), snap.get("limit_down_count")
            if lu is not None or ld is not None:
                lines.append(f"- [事实] 涨停 {lu or '-'} / 跌停 {ld or '-'} [★★★]")
            sr, br = snap.get("seal_rate"), snap.get("broken_rate")
            if sr is not None or br is not None:
                lines.append(
                    f"- [事实] 封板率 {sr if sr is not None else '-'}% / "
                    f"炸板率 {br if br is not None else '-'}% [★★★]"
                )
            # 北向净额已下线:沪深交易所 2024-08-16 起停更每日净流入,
            # tushare moneyflow_hsgt.north_money 口径存疑(个股净额全 0 但聚合非 0),不再当"事实"展示。

        prev_rev = market_data.get("prev_review_conclusion")
        if prev_rev:
            lines.append("\n## 昨日复盘要点（主观）\n")
            for t in prev_rev[:2]:
                if str(t).strip():
                    lines.append(f"- [判断] ★★☆ {str(t).strip()}")

        # 一、隔夜外盘：美股/A50 + 亚太 + 风险指标
        lines.append("\n## 一、隔夜外盘\n")
        lines.append("### 美股与A50期货\n")
        gi = market_data.get("global_indices", {})
        for name, label in [("dow_jones", "道琼斯"), ("nasdaq", "纳斯达克"), ("sp500", "标普500"), ("a50", "A50期货")]:
            info = gi.get(name, {})
            if "error" in info:
                lines.append(f"- {label}: 数据获取失败")
            else:
                pct = info.get("change_pct", 0)
                sign = "+" if pct >= 0 else ""
                # 历史日线源（tushare index_global）带 as_of：跨周末/美国节假日时数据日期早于简报日，
                # 显式标出；实时源（akshare 期货/现货）无 as_of，不加后缀。
                as_of = info.get("as_of")
                as_of_str = f"，截至 {as_of}" if as_of else ""
                lines.append(
                    f"- [事实] {label}: {info.get('close', 'N/A')} ({sign}{pct}%{as_of_str}) [★★★]"
                )

        lines.append("\n### 亚太股指\n")
        apac = market_data.get("global_indices_apac", {})
        for name, label in [("nikkei", "日经225"), ("kospi", "韩国综指")]:
            info = apac.get(name, {})
            if "error" in info:
                lines.append(f"- {label}: 数据获取失败")
            else:
                pct = info.get("change_pct", 0)
                sign = "+" if pct >= 0 else ""
                as_of = info.get("as_of")
                as_of_str = f"，截至 {as_of}" if as_of else ""
                lines.append(
                    f"- [事实] {label}: {info.get('close', 'N/A')} ({sign}{pct}%{as_of_str}) [★★★]"
                )

        lines.append("\n### 风险指标\n")
        ri = market_data.get("risk_indicators", {})
        vix_info = ri.get("vix", {})
        if vix_info and "error" not in vix_info:
            pct = vix_info.get("change_pct", 0)
            sign = "+" if pct >= 0 else ""
            lines.append(
                f"- [事实] VIX恐慌指数: {vix_info.get('close', 'N/A')} ({sign}{pct}%) [★★★]"
            )
        us10y_info = ri.get("us10y", {})
        if us10y_info and "error" not in us10y_info:
            close_val = us10y_info.get("close", "N/A")
            # 回退源（bond_zh_us_rate）带 as_of：美债数据滞后/美股休市时数据日期会早于简报日，
            # 显式标出截止日，避免误读为「当日实时」。
            as_of = us10y_info.get("as_of")
            as_of_str = f"，截至 {as_of}" if as_of else ""
            if "change_bps" in us10y_info:
                bps = us10y_info["change_bps"]
                bps_str = f"+{bps}bp" if bps >= 0 else f"{bps}bp"
                lines.append(
                    f"- [事实] 美债10年期收益率: {close_val}% ({bps_str}{as_of_str}) [★★★]"
                )
            else:
                pct = us10y_info.get("change_pct", 0)
                sign = "+" if pct >= 0 else ""
                lines.append(
                    f"- [事实] 美债10年期收益率: {close_val}% ({sign}{pct}%{as_of_str}) [★★★]"
                )

        # 中债 10Y/30Y：内部锚定维度，只给数值与 bp 变动，股债跷跷板解读留给复盘
        for key, label in [("cn10y", "中国10年期国债收益率"), ("cn30y", "中国30年期国债收益率")]:
            info = ri.get(key, {})
            if not info or "error" in info:
                continue
            as_of = info.get("as_of")
            # 中债无实时源，盘前拿到的必然是上一发布日收盘值，不标 as_of 会被误读为实时
            as_of_str = f"，截至 {as_of}" if as_of else ""
            bps = info.get("change_bps", 0)
            bps_str = f"+{bps}bp" if bps >= 0 else f"{bps}bp"
            lines.append(
                f"- [事实] {label}: {info.get('close', 'N/A')}% ({bps_str}{as_of_str}) [★★★]"
            )

        # 二、美股中国金龙（隔夜）
        lines.append("\n## 二、美股中国金龙（隔夜）\n")
        us_cn = market_data.get("us_china_assets", {})
        if "_error" in us_cn:
            lines.append(f"- 数据获取失败: {us_cn['_error']}")
        else:
            sym = "HXC"
            info = us_cn.get(sym, {})
            if "error" in info:
                lines.append(f"- {sym}: {info.get('error', '数据获取失败')}")
            elif not info:
                lines.append("- HXC: 无数据")
            else:
                pct = info.get("change_pct", 0)
                sign = "+" if pct >= 0 else ""
                nm = info.get("name", sym)
                as_of = info.get("as_of")
                as_of_str = f"，截至 {as_of}" if as_of else ""
                lines.append(
                    f"- [事实] {nm}: {info.get('close', 'N/A')} ({sign}{pct}%{as_of_str}) [★★★]"
                )

        # 三、商品、汇率与外汇掉期
        lines.append("\n## 三、大宗商品、汇率 & 外汇掉期\n")
        for key, info in market_data.get("commodities", {}).items():
            if "error" in info:
                lines.append(f"- {key}: 数据获取失败: {info['error']}")
                continue
            pct = info.get("change_pct", 0)
            sign = "+" if pct >= 0 else ""
            lines.append(
                f"- [事实] {info.get('name', key)}: {info.get('close', 'N/A')} ({sign}{pct}%) [★★★]"
            )
        _render_forex_and_swaps(lines, market_data, date, "pre")

        # 四、融资融券（上一交易日）
        lines.append("\n## 四、融资融券（上一交易日）\n")
        md = market_data.get("margin_data") or {}
        if md.get("error"):
            lines.append(f"- 融资融券汇总: {md['error']}")
        elif md.get("trade_date"):
            lines.append(f"> 统计日期: {md.get('trade_date')}\n")
            if md.get("stale"):
                lines.append(
                    f"> ⚠️ 实时融资融券盘前未发布，以上为最近一次入库数据"
                    f"（截至 {md.get('as_of') or md.get('trade_date')}），仅供参考。\n"
                )
            cmp_d = md.get("margin_compare_date")
            drz = md.get("delta_total_rzye_yi")
            drq = md.get("delta_total_rqye_yi")
            drzrq = md.get("delta_total_rzrqye_yi")
            if cmp_d and drz is not None:
                lines.append(
                    f"- [事实] 两市融资余额合计: {md.get('total_rzye_yi', 'N/A')} 亿元 "
                    f"（较 {cmp_d} {drz:+.2f} 亿） [★★★]"
                )
            else:
                lines.append(
                    f"- [事实] 两市融资余额合计: {md.get('total_rzye_yi', 'N/A')} 亿元 [★★★]"
                )
            if cmp_d and drq is not None:
                lines.append(
                    f"- [事实] 两市融券余额合计: {md.get('total_rqye_yi', 'N/A')} 亿元 "
                    f"（较 {cmp_d} {drq:+.2f} 亿） [★★★]"
                )
            else:
                lines.append(
                    f"- [事实] 两市融券余额合计: {md.get('total_rqye_yi', 'N/A')} 亿元 [★★★]"
                )
            if cmp_d and drzrq is not None:
                lines.append(
                    f"- [事实] 融资融券余额合计: {md.get('total_rzrqye_yi', 'N/A')} 亿元 "
                    f"（较 {cmp_d} {drzrq:+.2f} 亿） [★★★]"
                )
            else:
                lines.append(
                    f"- [事实] 融资融券余额合计: {md.get('total_rzrqye_yi', 'N/A')} 亿元 [★★★]"
                )
            for ex in md.get("exchanges", []):
                eid = ex.get("exchange_id", "")
                dline = ""
                if ex.get("delta_rzrqye_yi") is not None and cmp_d:
                    dline = f" （合计较 {cmp_d} {ex['delta_rzrqye_yi']:+.2f} 亿）"
                lines.append(
                    f"  - {eid}: 融资 {ex.get('rzye_yi')} 亿 / 融券 {ex.get('rqye_yi')} 亿 / "
                    f"合计 {ex.get('rzrqye_yi')} 亿{dline}"
                )
        else:
            lines.append("- （无融资融券汇总数据）")

        # 宏观经济指标（无序号，置于固定「四」与动态「五」之间，不影响 _roman(idx) 序号）
        lines.append("\n## 宏观经济指标\n")
        _render_macro_indicators(lines, market_data.get("macro_indicators") or {})

        # 今日日历（采集侧已过滤为高/中、至多约 15 条）
        cal_shown: list[dict] = list(calendar_events or [])

        # 动态章节：从「五」起（持仓 / 关注池 / 日历；全市场快讯已取消）
        idx = 5
        task_lines = _render_holding_task_summary(holdings_signals or {})
        risk_lines = _render_holding_risk_summary(holdings_signals or {})
        if task_lines:
            lines.append(f"\n## {_roman(idx)}、昨日计划未完成持仓\n")
            idx += 1
            lines.extend(task_lines)
        if risk_lines:
            lines.append(f"\n## {_roman(idx)}、持仓风险摘要\n")
            idx += 1
            lines.extend(risk_lines)
        if holdings_announcements:
            lines.append(f"\n## {_roman(idx)}、持仓股公告\n")
            idx += 1
            for code, info in holdings_announcements.items():
                stock_name = info.get("name", code)
                _render_stock_event_lines(lines, stock_name, code, info, pre_market=True)

        if holdings_info:
            lines.append(f"\n## {_roman(idx)}、持仓信息面\n")
            idx += 1
            _render_stock_info_section(lines, holdings_info)

        if watchlist_announcements:
            lines.append(f"\n## {_roman(idx)}、关注池公告\n")
            idx += 1
            for code, info in watchlist_announcements.items():
                stock_name = info.get("name", code)
                _render_stock_event_lines(lines, stock_name, code, info, pre_market=True)

        if watchlist_info:
            lines.append(f"\n## {_roman(idx)}、关注池信息面\n")
            idx += 1
            _render_stock_info_section(lines, watchlist_info)

        if cal_shown:
            lines.append(f"\n## {_roman(idx)}、今日日历\n")
            idx += 1
            if calendar_events and len(cal_shown) <= 15:
                lines.append(
                    f"> 展示高/中重要性事件 {len(cal_shown)} 条（至多 15 条，不含低重要性凑数）\n"
                )
            lines.append("| 事件 | 地区 | 时间 | 重要性 | 预期 | 前值 |")
            lines.append("|------|------|------|--------|------|------|")
            for e in cal_shown:
                importance = e.get("importance", e.get("impact", ""))
                region = e.get("region", e.get("category", ""))
                lines.append(
                    f"| {e.get('event', '')} | {region} | {e.get('time', '')} | "
                    f"{importance} | {e.get('expected', '')} | {e.get('prior', '')} |"
                )

        # 底部提示
        lines.append("\n---")
        lines.append("*以上数据自动采集，[事实] 类信息已标注来源。*")
        lines.append("*情绪判断、节点分析等主观定性请在复盘时手动补充。*")

        md_text = "\n".join(lines)

        # 保存 YAML
        out_dir = self._ensure_dir(date)
        yaml_path = out_dir / "pre-market.yaml"
        yaml_data = {
            "date": date,
            "generated_at": datetime.now().isoformat(),
            "market_data": market_data,
            "holdings_announcements": holdings_announcements,
            "watchlist_announcements": watchlist_announcements,
            "holdings_info": holdings_info or {},
            "watchlist_info": watchlist_info or {},
            "holdings_signals": holdings_signals or {},
            "news": news or [],
            "calendar_events": calendar_events or [],
        }
        with open(yaml_path, "w", encoding="utf-8") as f:
            yaml.dump(yaml_data, f, allow_unicode=True, default_flow_style=False)

        return md_text, str(yaml_path)

    # ==========================================
    # 盘后报告
    # ==========================================

    def generate_post_market(
        self,
        date: str,
        raw_data: dict,
        holdings_data: list[dict] | None = None,
        holdings_announcements: dict | None = None,
        watchlist_data: dict | None = None,
        holdings_summary: dict | None = None,
        holdings_info: dict | None = None,
    ) -> tuple[str, str]:
        """
        生成盘后数据报告。
        返回: (markdown报告文本, yaml存档路径)
        """
        out_dir = self._ensure_dir(date)
        yaml_path = out_dir / "post-market.yaml"
        borrowed_concept = None
        if yaml_path.is_file():
            existing = read_archive(yaml_path)
            if existing.get("date") == date and isinstance(existing.get("raw_data"), dict):
                retained = _retain_recovered_sources(existing["raw_data"], raw_data, date)
                if retained.get("sector_concept", {}).get("retired_codes"):
                    borrowed_concept = retained["sector_concept"]
                raw_data = {**raw_data, **retained}

        lines = [f"# 盘后数据报告 {date}\n", f"生成时间: {datetime.now().strftime('%H:%M')}\n"]

        section_idx = 1

        # ---- 指数表现 ----
        lines.append(f"## {_roman(section_idx)}、指数表现\n")
        section_idx += 1
        lines.append("| 指数 | 收盘 | 涨跌幅 | 成交额(亿) |")
        lines.append("|------|------|--------|-----------|")
        idx_names = {"shanghai": "上证指数", "shenzhen": "深证成指", "chinext": "创业板指", "star50": "科创50"}
        for key, label in idx_names.items():
            info = raw_data.get("indices", {}).get(key, {})
            if "error" in info:
                lines.append(f"| {label} | - | - | - |")
            else:
                # change_pct / amount_billion 可能为 None（如 tushare 失败、akshare sina
                # 降级路径成交额缺列）：缺失统一渲染 '-'，避免字面 None 与 None>=0 崩溃。
                pct = info.get("change_pct")
                close = info.get("close")
                amount = info.get("amount_billion")
                pct_str = f"{'+' if pct >= 0 else ''}{pct}%" if pct is not None else "-"
                lines.append(
                    f"| {label} | {close if close is not None else '-'} | {pct_str} | "
                    f"{amount if amount is not None else '-'} |"
                )

        hk = hk_indices_view(raw_data.get("hk_indices") or {})
        for key, name in (("hsi", "恒生指数"), ("hstech", "恒生科技指数"), ("hstech_etf_proxy", "恒生科技 ETF 代理")):
            item = hk.get(key) or {}
            if key == "hstech_etf_proxy" and not item:
                continue
            close = _finite_float(item.get("close"))
            if close is None:
                lines.append(f"- {name}：当日行情缺失")
                continue
            pct = _finite_float(item.get("change_pct"))
            change = f"{pct:+.2f}%" if pct is not None else "涨跌幅未核验"
            unit = "港元" if key == "hstech_etf_proxy" else "点"
            lines.append(f"- {name}（{item['code']}）：{close:.2f} {unit}，{change}，"
                         f"{item.get('trade_date') or '行情日未核验'}")

        # 成交额 + 对比
        vol = raw_data.get("total_volume", {})
        if "total_billion" in vol:
            vol_line = f"\n两市总成交额: **{vol['total_billion']:.2f}亿**"
            vs_yesterday = vol.get("vs_yesterday_pct")
            if vs_yesterday is not None:
                direction = "放量" if vs_yesterday > 0 else "缩量"
                vol_line += f"，较昨日{direction} {abs(vs_yesterday):.1f}%"
            lines.append(vol_line)
            ma_parts = []
            if "ma5_billion" in vol:
                ma_parts.append(f"5日均量 {vol['ma5_billion']:.2f}亿（{vol.get('vs_ma5', '')}）")
            if "ma20_billion" in vol:
                ma_parts.append(f"20日均量 {vol['ma20_billion']:.2f}亿（{vol.get('vs_ma20', '')}）")
            if ma_parts:
                lines.append(f"{'　|　'.join(ma_parts)}")

            rolling = vol.get("rolling_3m_peak_comparison")
            if isinstance(rolling, dict):
                rolling_status = rolling.get("status")
                if rolling_status == "complete":
                    try:
                        ratio_pct = float(rolling["today_to_peak_pct"])
                        peak = float(rolling["peak_billion"])
                        peak_date = str(rolling["peak_date"])
                        half_peak = float(rolling["half_peak_billion"])
                    except (KeyError, TypeError, ValueError):
                        lines.append("滚动三个月量能：**未计算**（完整态指标字段不完整）")
                    else:
                        state = (
                            "已缩至一半及以下"
                            if rolling.get("triggered") is True
                            else "未缩至一半"
                        )
                        lines.append(
                            "滚动三个月量能（前60个交易日）："
                            f"今日为峰值的 **{ratio_pct:.2f}%**（{state}）；"
                            f"峰值 {peak:.2f} 亿（{peak_date}），"
                            f"50% 阈值 {half_peak:.2f} 亿"
                        )
                elif rolling_status in {"partial", "source_failed"}:
                    observed = rolling.get("observed_days", 0)
                    expected = rolling.get("expected_days", 60)
                    reason = rolling.get("reason") or "历史成交额不可得"
                    lines.append(
                        "滚动三个月量能：**未计算**"
                        f"（{observed}/{expected} 个开放日；{reason}）"
                    )
                elif rolling_status == "skipped":
                    reason = rolling.get("reason") or "目标日不满足计算条件"
                    lines.append(f"滚动三个月量能：**已跳过**（{reason}）")

        # 市场宽度
        breadth = raw_data.get("breadth", {})
        if breadth.get("advance"):
            ratio_val = breadth.get("advance_ratio", "-")
            ratio_str = "∞" if ratio_val == float("inf") else str(ratio_val)
            lines.append(
                f"\n涨跌家数: 涨 {breadth['advance']} / 跌 {breadth['decline']} / "
                f"平 {breadth.get('flat', 0)}　涨跌比 **{ratio_str}**"
            )

        # 均线
        ma = raw_data.get("moving_averages", {}).get("shanghai", {})
        if ma:
            ma_items = []
            for p in [5, 10, 20, 60]:
                k = f"ma{p}"
                if k in ma:
                    above = "上" if ma.get(f"above_{k}") else "下"
                    ma_items.append(f"MA{p}={ma[k]}({above})")
            evidence = ma.get("daily_ma_evidence") or {}
            for name, window in evidence.get("windows", {}).items():
                if "value" not in window:
                    ma_items.append(f"{name.upper()} 待核（{window['observed']}/{window['expected']}）")
            if "ma5w" in ma:
                above_w = "上" if ma.get("above_ma5w") else "下"
                ma_items.append(f"5周线={ma['ma5w']}({above_w})")
            if ma_items:
                lines.append(f"\n上证均线: {'　'.join(ma_items)}")

        # 5 周线全景（沪/深/创业板/科创50 + 平均股价），缺失的标的跳过
        ma_all = raw_data.get("moving_averages", {})
        idx_label = {
            "shanghai": "上证", "shenzhen": "深证", "chinext": "创业板",
            "star50": "科创50", "avg_price": "平均股价",
        }
        wk_items = []
        for key in ("shanghai", "shenzhen", "chinext", "star50", "avg_price"):
            sub = ma_all.get(key)
            if isinstance(sub, dict) and "ma5w" in sub:
                pos = "上" if sub.get("above_ma5w") else "下"
                wk_items.append(f"{idx_label[key]}={sub['ma5w']}({pos})")
        if wk_items:
            lines.append(f"\n5周线: {'　'.join(wk_items)}")

        if raw_data.get("forex") or raw_data.get("fx_swaps"):
            lines.append(f"\n## {_roman(section_idx)}、汇率与外汇掉期\n")
            section_idx += 1
            _render_forex_and_swaps(lines, raw_data, date, "post")

        # ---- 涨跌停数据 ----
        lines.append(f"\n## {_roman(section_idx)}、涨跌停数据\n")
        section_idx += 1
        lu = raw_data.get("limit_up", {})
        ld = raw_data.get("limit_down", {})
        if 'consecutive_pool' in raw_data:
            from analyzers.consecutive_pool import from_archive, summary
            pool = from_archive({'date': date, 'raw_data': raw_data}, date)
            lines.append(f"- [事实] **{summary(pool)}**（连续≥2板，非ST；日线成交额）")
            if pool['gaps']:
                lines.append('- 连板池数据缺口：' + '；'.join(pool['gaps']))
        if "count" in lu:
            # 「连板」类指标统一用排除 ST 的口径（_ex_st 由 collector 算好；老归档缺该字段时回退含 ST 值）。
            # 涨停家数 / 首板细分 / 封板率仍为含 ST 口径（非连板指标，不受本次调整影响）。
            consecutive_ex_st = lu.get(
                "consecutive_board_count_ex_st", lu.get("consecutive_board_count", "-")
            )
            highest_ex_st = lu.get("highest_board_ex_st", lu.get("highest_board", "-"))
            lines.append(
                f"- 涨停: **{lu['count']}家** "
                f"(10cm: {lu.get('first_board_10cm', '-')}, "
                f"20cm: {lu.get('first_board_20cm', '-')}, "
                f"30cm: {lu.get('first_board_30cm', '-')}, "
                f"连板: {consecutive_ex_st})"
            )
            lines.append(f"- 最高连板: **{highest_ex_st}板**")
            seal = lu.get("seal_rate_pct")
            broken = lu.get("broken_count", 0)
            if seal is not None:
                lines.append(
                    f"- 封板率: **{seal}%**　炸板: {broken}家 ({lu.get('broken_rate_pct', 0)}%)"
                    + ("（来源榜单范围）" if lu.get("seal_rate_scope") else "")
                )
            elif "broken_board_pool" in raw_data:
                block = raw_data["broken_board_pool"]
                reason = lu.get("seal_rate_gap") or "、".join(block.get("gaps") or []) or "无可比的触板样本"
                count_text = f"{broken}家" if broken is not None else "待核"
                rate = lu.get("seal_rate_pct_ex_st")
                filtered = f"；剔ST封板率 {rate}%（炸板 {lu.get('broken_count_ex_st')}家）" if rate is not None else ""
                lines.append(f"- 炸板: {count_text}　封板率待核（{reason}）{filtered}")
            # 用 .get(key, fallback) 而非 `or`：board_ladder_ex_st 为空 dict（当日连板全是 ST）时
            # 代表"无 ex-ST 连板"，应渲染空梯队，绝不能 `or` 回退到含 ST 的 board_ladder（否则 ST 又冒出来）。
            # 仅当老归档完全缺该字段时才回退含 ST 版本。
            ladder = lu.get("board_ladder_ex_st", lu.get("board_ladder", {}))
            if ladder:
                lines.append("- 连板梯队:")
                for boards, names in sorted(ladder.items(), key=lambda x: -int(x[0])):
                    lines.append(f"  - {boards}板: {', '.join(names[:8])}")
            industry_ranking = lu.get("industry_ranking", [])
            if industry_ranking:
                parts = [
                    f"{item.get('industry', '')} {item.get('count', 0)}家(最高{item.get('max_board', 1)}板)"
                    for item in industry_ranking[:8]
                ]
                lines.append(f"- 涨停行业分布: {', '.join(parts)}")
        if "count" in ld:
            if ld.get('_source') == 'tushare:daily+stk_limit':
                lines.append(f"- 跌停（非ST）: **{ld['count_ex_st']}家**，含ST共{ld['count']}家")
            else:
                lines.append(f"- 跌停: **{ld['count']}家**")
        elif ld.get('error'):
            lines.append("- 跌停家数：待核")
        if "limit_down_touch" in raw_data:
            from analyzers import limit_down_touch
            try:
                touch = limit_down_touch.verified(raw_data["limit_down_touch"], date)
                lines.append("- [事实] " + limit_down_touch.summary(touch))
            except (ValueError, TypeError, KeyError, IndexError) as exc:
                lines.append(f"- [事实] 非ST跌停触价待核（{exc}）。")
        if "consecutive_limit_down" in raw_data:
            from analyzers.consecutive_limit_down import render as render_consecutive_down
            lines.extend(render_consecutive_down(raw_data["consecutive_limit_down"]))
        down_ladder = {} if "consecutive_limit_down" in raw_data else ld.get("down_ladder", {})
        if down_ladder:
            lines.append("- 连续跌停梯队:")
            for streak, names in sorted(down_ladder.items(), key=lambda x: -int(x[0])):
                lines.append(f"  - {streak}连跌: {', '.join(names[:8])}")

        # ---- 板块排名 ----
        lines.append(f"\n## {_roman(section_idx)}、板块排名\n")
        section_idx += 1
        lines.append("### 行业涨幅前5\n")
        lines.append("| 板块 | 涨跌幅 | 成交额(亿) | 领涨股 |")
        lines.append("|------|--------|-----------|--------|")
        for s in raw_data.get("sector_industry", {}).get("data", [])[:5]:
            vol_str = f"{s.get('volume_billion', 0)}" if s.get("volume_billion") else "-"
            lines.append(
                f"| {s.get('name', '')} | {s.get('change_pct', 0)}% | "
                f"{vol_str} | {s.get('top_stock', '')} |"
            )

        bottom_ind = raw_data.get("sector_industry", {}).get("bottom", [])
        if bottom_ind:
            lines.append("\n### 行业跌幅前5\n")
            lines.append("| 板块 | 涨跌幅 | 领涨股 |")
            lines.append("|------|--------|--------|")
            for s in bottom_ind[:5]:
                lines.append(f"| {s.get('name', '')} | {s.get('change_pct', 0)}% | {s.get('top_stock', '')} |")

        # 板块资金净流入
        fund_section = fund_flow_rows_view(raw_data.get("sector_fund_flow"))
        fund_flow = fund_section.get("data") if isinstance(fund_section, dict) else fund_section
        if isinstance(fund_flow, list) and fund_flow:
            lines.append("\n### 板块资金流向（来源顺序，最多5条）\n")
            lines.append("| 板块 | 净流入(亿) | 涨跌幅 |")
            lines.append("|------|-----------|--------|")
            for s in fund_flow[:5]:
                net = s.get("net_inflow_billion")
                change = _finite_float(s.get("change_pct"))
                net_text = "待核"
                if net is not None:
                    net_text = f"{net:.8g}" if 0 < abs(net) < 0.01 else f"{net:.2f}"
                change_text = f"{change:g}%" if change is not None else "待核"
                lines.append(f"| {s.get('name', '')} | {net_text} | {change_text} |")

        # 北向资金 section 已下线:沪深交易所 2024-08-16 起停更北向每日净额,
        # tushare north_money 口径存疑(个股净额全 0 / 聚合非 0);仍在披露的北向成交额暂未接入,故整段移除。

        # ---- 融资融券 ----
        margin = raw_data.get("margin_data", {})
        detail = raw_data.get("margin_detail") or {}
        if margin.get("trade_date") or detail.get("status"):
            lines.append(f"\n## {_roman(section_idx)}、融资融券\n")
            section_idx += 1
        if margin.get("trade_date"):
            lines.append(
                f"- 汇总事实日 {margin['trade_date']}，融资余额: {margin.get('total_rzye_yi', '-')}亿　"
                f"融券余额: {margin.get('total_rqye_yi', '-')}亿　"
                f"合计: {margin.get('total_rzrqye_yi', '-')}亿"
            )
        if detail.get("status"):
            from providers.margin_detail import report_lines
            lines.extend(report_lines(detail))

        # ---- P0 情绪 / 资金增强 ----
        section_idx = _render_p0_market_enhancements(lines, raw_data, section_idx, date=date)

        # ---- 持仓表现 ----
        if holdings_data:
            lines.append(f"\n## {_roman(section_idx)}、持仓表现\n")
            section_idx += 1
            if holdings_summary:
                tv = holdings_summary.get("total_market_value", 0)
                tp = holdings_summary.get("total_pnl_pct", 0)
                sign_s = "+" if tp >= 0 else ""
                lines.append(f"> 总市值 {tv:,.0f} 元，总盈亏 {sign_s}{tp}%\n")
            lines.append("| 股票 | 收盘 | 涨跌幅 | 成本 | 盈亏 | 成交额(亿) |")
            lines.append("|------|------|--------|------|------|-----------|")
            for s in holdings_data:
                if "error" in s:
                    lines.append(f"| {s.get('name', s['code'])} | - | - | - | - | - |")
                    continue
                pnl_str = f"{s.get('pnl_pct', '-')}%" if "pnl_pct" in s else "-"
                pct = s.get("change_pct", 0)
                sign = "+" if pct >= 0 else ""
                lines.append(
                    f"| {s.get('name', s['code'])} | {s.get('close', '-')} | "
                    f"{sign}{pct}% | {s.get('cost', '-')} | {pnl_str} | "
                    f"{s.get('amount_billion', '-')} |"
                )

        # ---- 盘后公告 ----
        if holdings_announcements:
            has_events = any(
                info.get("announcements") or info.get("disclosure_dates")
                for info in holdings_announcements.values()
            )
            if has_events:
                lines.append(f"\n## {_roman(section_idx)}、持仓盘后公告\n")
                section_idx += 1
                for code, info in holdings_announcements.items():
                    stock_name = info.get("name", code)
                    _render_stock_event_lines(lines, stock_name, code, info, pre_market=False)

        # ---- 持仓信息面（互动易/研报/新闻） ----
        if holdings_info:
            has_info = any(
                info.get("investor_qa") or info.get("research_reports") or info.get("news")
                for info in holdings_info.values()
            )
            if has_info:
                lines.append(f"\n## {_roman(section_idx)}、持仓信息面\n")
                section_idx += 1
                _render_stock_info_section(lines, holdings_info, compact=True)

        # ---- 龙虎榜 ----
        dt_data = raw_data.get("dragon_tiger", {}).get("data", [])
        if dt_data:
            lines.append(f"\n## {_roman(section_idx)}、龙虎榜\n")
            section_idx += 1
            for d in dt_data[:5]:
                net = d.get("net_amount", 0)
                direction = "净买" if net > 0 else "净卖"
                net_yi = abs(net) / 1e8
                lines.append(f"- {d.get('name', '')} | {d.get('reason', '')} | {direction} {net_yi:.2f}亿")

        # ---- 大宗交易 ----
        bt_data = raw_data.get("block_trade", {}).get("data", []) or []
        if bt_data:
            lines.append(f"\n## {_roman(section_idx)}、大宗交易 [事实] ★★★\n")
            section_idx += 1
            # Tushare block_trade 接口 amount 字段单位为万元（见官方数据字典），
            # 故 /1e4 换算为亿元；若未来镜像源单位变化，此处需同步调整。
            # 按成交额降序取前 10
            def _bt_amount_yi(row):
                try:
                    return float(row.get("amount") or 0) / 1e4
                except (TypeError, ValueError):
                    return 0.0

            top_bt = sorted(bt_data, key=_bt_amount_yi, reverse=True)[:5]
            lines.append("| 股票 | 成交价 | 成交额(亿) | 买方 | 卖方 |")
            lines.append("|------|--------|-----------|------|------|")
            for row in top_bt:
                name = row.get("name") or row.get("code") or row.get("ts_code") or "-"
                price = row.get("price", "-")
                lines.append(
                    f"| {name} | {price} | {_bt_amount_yi(row):.2f} | "
                    f"{row.get('buyer', '-')} | {row.get('seller', '-')} |"
                )

        # ---- 板块节奏分析 ----
        section_idx = _render_sector_rhythm(lines, raw_data, section_idx)

        if isinstance(raw_data.get("sector_increment"), dict):
            from analyzers.sector_increment import render as render_sector_increment
            lines.append(f"\n## {_roman(section_idx)}、板块增量归因 [事实·计算]\n")
            lines.extend(render_sector_increment(raw_data["sector_increment"]))
            section_idx += 1

        if 'theme_launch' in raw_data:
            from analyzers.theme_launch import render_markdown as render_theme_launch
            lines.append(render_theme_launch(raw_data['theme_launch'], date))

        from analyzers.theme_feedback import build as build_theme_feedback, render_markdown as render_theme_feedback
        theme_feedback = build_theme_feedback(self.daily_dir, date, current_raw=raw_data)
        lines.append(render_theme_feedback(theme_feedback, date, current_launch=raw_data.get('theme_launch')))

        # ---- 风格化赚钱效应 ----
        section_idx = _render_style_factors(lines, raw_data, section_idx)

        # ---- 低价股赚钱效应 ----
        section_idx = _render_low_price_effect(lines, raw_data, section_idx)
        if 'zhong_prefix_effect' in raw_data:
            from analyzers.zhong_prefix_effect import render_markdown as render_zhong_prefix_effect
            lines.append(render_zhong_prefix_effect(raw_data['zhong_prefix_effect'], date))
        ipo_effect = raw_data.get("ipo_effect")
        if isinstance(ipo_effect, dict):
            from analyzers.ipo_effect import render_ipo_effect

            lines.append(f"\n## {_roman(section_idx)}、次新股赚钱效应 [事实·计算]\n")
            lines.extend(render_ipo_effect(ipo_effect))
            section_idx += 1

        # ---- 连板断板次日反馈 ----
        section_idx = _render_board_break_feedback(lines, raw_data, section_idx)

        if 'strong_stock_feedback' in raw_data:
            from analyzers.strong_stock_feedback import render_markdown as render_strong_feedback
            lines.append(f"\n## {_roman(section_idx)}、昨日涨停股次日反馈 [事实·计算]\n")
            from analyzers.strong_stock_feedback_history import build as build_strong_history
            strong_history = build_strong_history(self.daily_dir, date, current=raw_data['strong_stock_feedback'])
            lines.append(render_strong_feedback(raw_data['strong_stock_feedback'], date, history=strong_history))
            section_idx += 1

        from analyzers.market_strength import load as load_market_strength, view as strength_view
        from analyzers.market_strength_report import render_markdown as render_market_strength
        strength = load_market_strength(date, daily_dir=self.daily_dir, current=strength_view(raw_data.get('market_strength'), date))
        lines.append(f"\n## {_roman(section_idx)}、大涨大跌广度与历史\n")
        lines.append(render_market_strength(strength))
        section_idx += 1

        if "hithink_post_signals" in raw_data:
            from analyzers.hithink_post_signals import render_markdown as render_hithink_post_signals
            lines.append(f"\n## {_roman(section_idx)}、同花顺人气热榜、游资龙虎榜与异动归因\n")
            lines.append(render_hithink_post_signals(raw_data["hithink_post_signals"], date))
            section_idx += 1

        # ---- AI 自动分析摘要 ----
        auto = _generate_auto_analysis(raw_data)
        if auto:
            lines.append(f"\n## {_roman(section_idx)}、数据摘要 [事实] ★★★\n")
            section_idx += 1
            for item in auto:
                lines.append(f"- {item}")

        # 底部
        lines.append("\n---")
        lines.append("*自动采集数据标注 [事实] ★★★；板块节奏判断标注 [判断] ★★☆，仅供参考。*")
        lines.append("*请在 review.yaml 中完成主观确认：情绪周期、三位一体结论等。*")

        md_text = "\n".join(lines)

        # 保存
        yaml_data = {
            "date": date,
            "generated_at": datetime.now().isoformat(),
            "raw_data": raw_data,
            "holdings_data": holdings_data or [],
            "holdings_announcements": holdings_announcements or {},
            "holdings_summary": holdings_summary or {},
            "watchlist_data": watchlist_data or {},
            "holdings_info": holdings_info or {},
        }
        with archive_lock(yaml_path):
            if borrowed_concept and not yaml_path.is_file():
                raise ValueError(f"{date} 生成报告期间停更概念归档已移除")
            if yaml_path.is_file():
                existing = read_archive(yaml_path)
                if existing.get("date") not in (None, date):
                    raise ValueError(f"{date} 盘后归档日期不一致")
                if borrowed_concept:
                    # 锁内复验归档和最新日历，不能让渲染前借用的旧块给自身作证。
                    current = (existing.get("raw_data") or {}).get("sector_concept")
                    checked = _retain_recovered_sources({"sector_concept": current}, {}, date)
                    if existing.get("date") != date or checked.get("sector_concept") != borrowed_concept:
                        raise ValueError(f"{date} 生成报告期间停更概念证据或日历已变化")
                if _retain_recovered_sources(existing.get("raw_data") or {}, raw_data, date):
                    raise ValueError(f"{date} 生成报告期间来源已补齐，请使用最新归档重试")
                feedback = {key: existing[key] for key in FEEDBACK_KEYS if key in existing}
                if feedback and (existing.get("date") != date or source_digest(existing) != source_digest(yaml_data)):
                    raise ValueError(f"{date} 的次日反馈已归档，重跑的来源行情不同")
                yaml_data = {**existing, **yaml_data}
            atomic_write_archive(yaml_path, yaml_data)

        # 同时生成空白的 review.yaml 供手动填写
        review_path = out_dir / "review.yaml"
        if not review_path.exists():
            template_path = BASE_DIR / "templates" / "daily-review.yaml"
            if template_path.exists():
                import shutil
                shutil.copy(template_path, review_path)
                content = review_path.read_text(encoding="utf-8")
                content = content.replace('date: "YYYY-MM-DD"', f'date: "{date}"')
                weekdays = ["周一", "周二", "周三", "周四", "周五", "周六", "周日"]
                from datetime import datetime as dt
                wd = dt.strptime(date, "%Y-%m-%d").weekday()
                content = content.replace('weekday: ""', f'weekday: "{weekdays[wd]}"')
                review_path.write_text(content, encoding="utf-8")

        return md_text, str(yaml_path)


# ------------------------------------------------------------------
# 板块节奏渲染（模块级工具函数）
# ------------------------------------------------------------------

def _render_stock_info_section(lines: list[str], info_dict: dict, compact: bool = False) -> None:
    """渲染个股信息面（互动易/研报/新闻），持仓和关注池共用。

    compact=True 仅用于盘后钉钉单条消息减负：互动易仅 1 条、答案截至 80 字，
    研报/新闻各最多 2 条。compact=False（默认，盘前简报沿用）保持 3/3/3 + 答案 150 字。
    """
    qa_limit = 1 if compact else 3
    answer_limit = 80 if compact else 150
    rr_limit = 2 if compact else 3
    news_limit = 2 if compact else 3
    for code, info in info_dict.items():
        stock_name = info.get("name", code)
        limit_prices = info.get("limit_prices") or {}
        qa_list = info.get("investor_qa", [])
        rr_list = info.get("research_reports", [])
        news_list = info.get("news", [])
        lines.append(f"### {stock_name} ({code})\n")
        # 「盘前边界」是盘前导向数据（今日涨停/跌停价），盘后报告里属噪音（昨收常为空），
        # compact（盘后钉钉）下整块跳过；盘前简报 compact=False 仍渲染。
        if limit_prices and not compact:
            up_limit = limit_prices.get("up_limit")
            down_limit = limit_prices.get("down_limit")
            pre_close = limit_prices.get("pre_close")
            up_str = f"{up_limit}" if up_limit is not None else "-"
            down_str = f"{down_limit}" if down_limit is not None else "-"
            pre_str = f"{pre_close}" if pre_close is not None else "-"
            lines.append(f"**盘前边界**")
            lines.append(f"- [事实] ★★★ 昨收 {pre_str} / 今日涨停价 {up_str} / 今日跌停价 {down_str}")
            lines.append("")
        if qa_list:
            lines.append("**互动易问答**")
            for qa in qa_list[:qa_limit]:
                lines.append(f"- Q: {qa.get('question', '')}")
                ans = qa.get("answer", "")
                if ans:
                    lines.append(f"  A: {ans[:answer_limit]}")
            lines.append("")
        if rr_list:
            lines.append("**研报动态**")
            for rr in rr_list[:rr_limit]:
                inst = rr.get("institution", "")
                rating = rr.get("rating", "")
                tp = rr.get("target_price", 0)
                tp_str = f"，目标价 {tp}" if tp else ""
                lines.append(f"- [观点] ★★☆ {inst}：{rating}{tp_str} ({rr.get('date', '')})")
            lines.append("")
        if news_list:
            lines.append("**个股新闻**")
            for n in news_list[:news_limit]:
                lines.append(f"- [事实] ★★☆ {n.get('title', '')} ({n.get('time', '')})")
            lines.append("")


def _render_holding_risk_summary(holdings_signals: dict) -> list[str]:
    items = holdings_signals.get("items")
    if not isinstance(items, list):
        return []

    label_priority = {
        "触及止损": 0,
        "临近止损": 1,
        "临近跌停价": 2,
        "ST": 3,
        "财报临近": 4,
        "跌破 MA5": 5,
        "非主线承压": 6,
        "量弱": 7,
        "换手偏低": 8,
        "触及止盈": 9,
        "临近止盈": 10,
    }

    def severity(item: dict) -> tuple[int, int]:
        flags = item.get("risk_flags") or []
        levels = [f.get("level") for f in flags if isinstance(f, dict)]
        if "high" in levels:
            return (0, -sum(1 for lv in levels if lv == "high"))
        if "medium" in levels:
            return (1, -sum(1 for lv in levels if lv == "medium"))
        return (2, 0)

    filtered = [item for item in items if isinstance(item, dict) and any((item.get("risk_flags") or []))]
    filtered.extend(
        item for item in items
        if isinstance(item, dict)
        and item.get("latest_task")
        and item not in filtered
    )
    filtered.sort(key=severity)
    lines: list[str] = []
    for item in filtered[:5]:
        flags = [flag for flag in (item.get("risk_flags") or []) if isinstance(flag, dict)]
        prioritized_flags = sorted(
            [flag for flag in flags if flag.get("level") in {"high", "medium"}],
            key=lambda flag: (
                0 if flag.get("level") == "high" else 1,
                label_priority.get(str(flag.get("label") or ""), 999),
            ),
        )
        focus = [flag.get("label") for flag in prioritized_flags][:2]
        stock_name = item.get("stock_name") or item.get("stock_code")
        stock_code = item.get("stock_code") or ""
        latest_task = item.get("latest_task") or {}
        if not focus:
            if latest_task.get("action_plan"):
                lines.append(
                    f"- [事实] ★★★ {stock_name} ({stock_code})：昨日计划待跟踪。"
                    f"{latest_task.get('trade_date', '-')} 计划：{latest_task.get('action_plan')}"
                )
            continue
        reasons = [flag.get("reason") for flag in flags if flag.get("label") in focus][:2]
        detail = "；".join(str(reason) for reason in reasons if reason)
        label_text = " / ".join(str(flag) for flag in focus if flag)
        if detail:
            extra = (
                f"；昨日计划：{latest_task.get('action_plan')}"
                if latest_task.get("action_plan")
                else ""
            )
            lines.append(f"- [事实] ★★★ {stock_name} ({stock_code})：{label_text}。{detail}{extra}")
        else:
            lines.append(f"- [事实] ★★★ {stock_name} ({stock_code})：{label_text}")
    return lines


def _render_holding_task_summary(holdings_signals: dict) -> list[str]:
    items = holdings_signals.get("items")
    if not isinstance(items, list):
        return []

    pending = [
        item for item in items
        if isinstance(item, dict)
        and isinstance(item.get("latest_task"), dict)
        and item["latest_task"].get("action_plan")
    ]
    pending.sort(
        key=lambda item: (
            str((item.get("latest_task") or {}).get("trade_date") or ""),
            str(item.get("stock_code") or ""),
        ),
        reverse=True,
    )

    lines: list[str] = []
    for item in pending[:5]:
        task = item.get("latest_task") or {}
        stock_name = item.get("stock_name") or item.get("stock_code")
        stock_code = item.get("stock_code") or ""
        task_date = task.get("trade_date") or "-"
        action_plan = task.get("action_plan") or "-"
        lines.append(f"- [事实] ★★★ {stock_name} ({stock_code})：{task_date} 计划 {action_plan}")
    return lines


def _roman(n: int) -> str:
    """将整数转为中文序号（一、二、三…十、十一…）。"""
    # 一至九用 n-1 索引，避免依赖「零」占位导致的误读与后续重构风险
    one_to_nine = ["一", "二", "三", "四", "五", "六", "七", "八", "九"]
    if 1 <= n <= 9:
        return one_to_nine[n - 1]
    if n == 10:
        return "十"
    if 11 <= n <= 19:
        return f"十{one_to_nine[n - 11]}"
    if 20 <= n <= 99:
        tens, ones = divmod(n, 10)
        prefix = f"{one_to_nine[tens - 1]}十"
        return prefix if ones == 0 else f"{prefix}{one_to_nine[ones - 1]}"
    return str(n)


_MACRO_ORDER = ["pmi", "cpi", "m2", "lpr", "shrzgm"]


def _format_macro_value(v) -> str:
    """宏观数值格式化：避免大数（M2/社融 亿元量级）被科学计数法表示且丢精度。

    整数值用千分位无小数；非整数保留 2 位并去尾零；非数值原样转字符串。
    """
    if v is None:
        return ""
    if isinstance(v, bool):
        return str(v)
    if isinstance(v, (int, float)):
        f = float(v)
        if f == int(f):
            return f"{int(f):,}"
        return f"{f:,.2f}".rstrip("0").rstrip(".")
    return str(v)


def _render_macro_indicators(lines: list[str], macro: dict) -> None:
    """渲染宏观经济指标段：每个指标最新值 + 近 N 期同比走势表。

    macro 形如 {"pmi": {name, period_col, source, latest, trend}, ...}；
    指标级失败为 {name, source, error}；整体失败为 {"error": ...}。
    """
    if not isinstance(macro, dict) or not macro:
        lines.append("- （无宏观经济指标数据）")
        return
    if macro.get("error"):
        lines.append(f"- 宏观经济指标: {macro['error']}")
        return
    keys = [k for k in _MACRO_ORDER if k in macro] + [
        k for k in macro if k not in _MACRO_ORDER
    ]
    rendered = False
    for key in keys:
        block = macro.get(key)
        if not isinstance(block, dict):
            continue
        name = block.get("name", key)
        if block.get("error"):
            lines.append(f"\n### {name}\n")
            lines.append(f"- 获取失败: {block['error']}")
            rendered = True
            continue
        trend = block.get("trend") or []
        latest = block.get("latest") or {}
        if not trend:
            continue
        period_col = block.get("period_col", "period")
        value_cols = [
            c for c in latest.keys() if c not in (period_col, "period", "name", "source")
        ]
        lines.append(f"\n### {name}\n")
        lines.append(
            f"> [事实] 来源: {block.get('source', '')} | 最新期: {latest.get('period', 'N/A')}\n"
        )
        lines.append("| " + period_col + " | " + " | ".join(value_cols) + " |")
        lines.append("|" + "---|" * (len(value_cols) + 1))
        for row in trend:
            cells = [str(row.get(period_col, "") or "")]
            for c in value_cols:
                cells.append(_format_macro_value(row.get(c)))
            lines.append("| " + " | ".join(cells) + " |")
        rendered = True
    if not rendered:
        lines.append("- （无宏观经济指标数据）")


_PHASE_ICON = {
    "启动": "[启动]",
    "发酵": "[发酵]",
    "高潮": "[高潮]",
    "首次分歧": "[分歧]",
    "震荡": "[震荡]",
    "衰退": "[衰退]",
    "观察中": "[观察]",
}


def _generate_auto_analysis(raw_data: dict) -> list[str]:
    """基于采集数据生成客观描述摘要"""
    items: list[str] = []

    def _fmt_pct(v):
        return f"+{v}%" if v >= 0 else f"{v}%"

    # 成交额评估
    vol = raw_data.get("total_volume", {})
    tb = vol.get("total_billion", 0)
    if tb:
        desc = f"两市成交额 {tb:.0f}亿"
        vs = vol.get("vs_yesterday_pct")
        if vs is not None:
            desc += f"，较昨日{'放量' if vs > 0 else '缩量'} {abs(vs):.1f}%"
        vs_ma5 = vol.get("vs_ma5")
        if vs_ma5:
            desc += f"，{vs_ma5}5日均量"
        items.append(desc)

    # 涨跌比评估
    breadth = raw_data.get("breadth", {})
    adv = breadth.get("advance", 0)
    dec = breadth.get("decline", 0)
    if adv or dec:
        ratio = breadth.get("advance_ratio", 0)
        if ratio > 2:
            mood = "赚钱效应强"
        elif ratio > 1:
            mood = "赚钱效应偏强"
        elif ratio > 0.5:
            mood = "赚钱效应偏弱"
        else:
            mood = "亏钱效应显著"
        ratio_str = "∞" if ratio == float("inf") else str(ratio)
        items.append(f"涨跌比 {ratio_str}（涨{adv}/跌{dec}），{mood}")

    # 涨跌停评估
    lu = raw_data.get("limit_up", {})
    ld = raw_data.get("limit_down", {})
    lu_count = lu.get("count", 0)
    ld_count = ld.get("count_ex_st", ld.get("count"))
    if lu_count:
        desc = f"涨停 {lu_count}家，跌停 " + (f"{ld_count}家" if ld_count is not None else "待核")
        seal = lu.get("seal_rate_pct")
        if seal is not None:
            desc += f"，封板率 {seal}%"
            broken = lu.get("broken_count", 0)
            if broken:
                desc += f"（炸板 {broken}家）"
        # 最高连板用排除 ST 口径（与报告涨跌停段一致；老归档缺字段时回退含 ST 值）。
        # 此处兜底用数值 0（非涨跌停段的展示用 "-"）：下面有 `hb >= 2` 比较，必须是数字。
        hb = lu.get("highest_board_ex_st", lu.get("highest_board", 0))
        if hb >= 2:
            desc += f"，最高 {hb}板"
        items.append(desc)

    # 北向资金评估已下线:每日净额停更后 tushare north_money 口径存疑(个股净额全 0 / 聚合非 0),不再纳入盘后评估。

    # 板块评估
    top_ind = raw_data.get("sector_industry", {}).get("data", [])
    if top_ind:
        top3 = [f"{s['name']}({_fmt_pct(s['change_pct'])})" for s in top_ind[:3]]
        items.append(f"行业领涨: {', '.join(top3)}")

    # 均线位置
    ma = raw_data.get("moving_averages", {}).get("shanghai", {})
    if ma:
        above_5w = ma.get("above_ma5w")
        above_20 = ma.get("above_ma20")
        if above_5w is not None:
            pos = "5周线上方" if above_5w else "5周线下方"
            if above_20 is not None:
                pos += f"，MA20{'上' if above_20 else '下'}"
            items.append(f"上证运行于{pos}")

    # 风格化摘要
    sf = raw_data.get("style_factors", {})
    snap = sf.get("premium_snapshot", {})
    fb = snap.get("first_board", {})
    fb_med = fb.get("premium_median")
    fb_rate = fb.get("open_up_rate")
    if fb_med is not None and fb_rate is not None:
        items.append(f"首板溢价中位 {fb_med:+.2f}%，高开率 {fb_rate:.0%}")

    cap = sf.get("cap_preference", {})
    rel = cap.get("relative")
    if rel:
        items.append(
            f"大小盘偏向：{rel}"
            f"（沪深300 {_fmt_pct(cap.get('csi300_chg', 0))}"
            f" vs 中证1000 {_fmt_pct(cap.get('csi1000_chg', 0))}）"
        )

    return items


def _render_stock_event_lines(lines: list[str], stock_name: str, code: str, info: dict, *, pre_market: bool) -> None:
    anns = info.get("announcements", []) or []
    disclosures = info.get("disclosure_dates", []) or []
    if not anns and not disclosures:
        if pre_market:
            lines.append(f"- {stock_name}: 无新公告/披露计划")
        return

    heading = f"### {stock_name} ({code})" if pre_market else f"**{stock_name}** ({code})"
    lines.append(heading)

    ann_limit = 5 if pre_market else 3
    for a in anns[:ann_limit]:
        ann_date = a.get("ann_date", "")
        prefix = "- [事实] ★★★ " if pre_market else "- "
        lines.append(f"{prefix}{a.get('title', '')} ({ann_date})")

    plan_limit = 3 if pre_market else 2
    for item in disclosures[:plan_limit]:
        plan_date = item.get("ann_date") or item.get("pre_date") or ""
        report_end = item.get("report_end") or item.get("end_date") or ""
        if report_end:
            label = f"预约披露: {plan_date}（报告期 {report_end}）"
        else:
            label = f"预约披露: {plan_date}"
        prefix = "- [事实] ★★★ " if pre_market else "- "
        lines.append(f"{prefix}{label}")


def _to_yi(amount) -> float | None:
    try:
        return round(float(amount) / 1e8, 2)
    except (TypeError, ValueError):
        return None


def _finite_float(value) -> float | None:
    """安全转 float：非数值（含 AkShare 历史占位符 '-'/'--'）或非有限值返回 None。"""
    try:
        f = float(value)
    except (TypeError, ValueError):
        return None
    return f if math.isfinite(f) else None


def _render_p0_market_enhancements(
    lines: list[str], raw_data: dict, section_idx: int, *, date: str | None = None,
) -> int:
    limit_step_rows = raw_data.get("limit_step", {}).get("data", []) or []
    # 连板天梯排除 ST：tushare limit_step 含大量 ST 连板（ST 长期连板会霸榜），剔除后才反映真实情绪高度。
    # 提前过滤并用 ladder_rows 参与 has_any：避免"当日 limit_step 全为 ST"时仍生成空的「情绪与资金增强」章节。
    ladder_rows = [r for r in limit_step_rows if not is_st_stock(r.get("name") or r.get("ts_code") or "")]
    strongest_rows = raw_data.get("limit_cpt_list", {}).get("data", []) or []
    ths_rows = raw_data.get("sector_moneyflow_ths", {}).get("data", []) or []
    dc_rows = raw_data.get("sector_moneyflow_dc", {}).get("data", []) or []
    if not ths_rows and dc_rows:
        ths_rows = dc_rows
    concept_ths_rows_raw = raw_data.get("concept_moneyflow_ths", {}).get("data", []) or []
    concept_dc_rows_raw = raw_data.get("concept_moneyflow_dc", {}).get("data", []) or []
    market_flow_rows = raw_data.get("market_moneyflow_dc", {}).get("data", []) or []
    # daily_info（交易所市场统计摘录）已不再渲染，故不参与 has_any 判定，避免"仅有该数据时"出现空章节。
    # etf_flow 在 raw_data 顶层（非 {data: [...]} 包裹）；仅保留份额变动可安全解析为有限数的条目，
    # 预解析为 (row, chg) 避免渲染时重复 float() 并隔离脏数据（如 AkShare 历史占位符字符串）
    etf_rows = []
    rows = raw_data.get("etf_flow") or []
    requested_date = date or raw_data.get("date")
    if rows and requested_date:
        rows = label_etf_flow(rows, requested_date, previous_session=etf_previous_session(requested_date))
    for r in rows:
        chg = _finite_float(r.get("shares_change_billion"))
        if chg is not None:
            etf_rows.append((r, chg))

    has_any = any([ladder_rows, strongest_rows, ths_rows, dc_rows, concept_ths_rows_raw, concept_dc_rows_raw, market_flow_rows, etf_rows])
    if not has_any:
        return section_idx

    lines.append(f"\n## {_roman(section_idx)}、情绪与资金增强\n")
    section_idx += 1

    if ladder_rows:
        top_ladder = sorted(ladder_rows, key=lambda x: int(x.get("nums", 0) or 0), reverse=True)[:10]
        lines.append("### 连板天梯\n")
        lines.append("| 股票 | 连板数 |")
        lines.append("|------|--------|")
        for row in top_ladder:
            # 与上面过滤一致用 or 兜底：name 键存在但值为 None 时 .get('name', x) 会返回 None → 渲染出 "None"
            name = row.get("name") or row.get("ts_code") or "-"
            lines.append(f"| {name} | {row.get('nums', '-')} |")
        lines.append("")

    if strongest_rows:
        # 注：本表「连板家数/连板高度」是 tushare limit_cpt_list 的板块级聚合（每个板块有几只连板），
        # 非个股连板榜，无个股明细可剔 ST，故不在本次「个股连板排除 ST」范围内（仍为含 ST 口径）。
        lines.append("### 最强板块\n")
        lines.append("| 排名 | 板块 | 涨停家数 | 连板家数 | 涨跌幅 | 连板高度 |")
        lines.append("|------|------|----------|----------|--------|----------|")
        for row in strongest_rows[:5]:
            lines.append(
                f"| {row.get('rank', '-')} | {row.get('name', '')} | {row.get('up_nums', '-')} | "
                f"{row.get('cons_nums', '-')} | {row.get('pct_chg', '-')}% | {row.get('up_stat', '-') } |"
            )
        lines.append("")

    if market_flow_rows:
        row = market_flow_rows[0]
        net_main = _to_yi(row.get("net_amount"))
        super_large = _to_yi(row.get("buy_elg_amount"))
        large = _to_yi(row.get("buy_lg_amount"))
        lines.append("### 大盘资金流向\n")
        parts = []
        if net_main is not None:
            parts.append(f"主力净流入 {net_main:+.2f}亿")
        if row.get("net_amount_rate") is not None:
            parts.append(f"净占比 {row.get('net_amount_rate')}%")
        if super_large is not None:
            parts.append(f"超大单 {super_large:+.2f}亿")
        if large is not None:
            parts.append(f"大单 {large:+.2f}亿")
        if parts:
            lines.append(f"- {'，'.join(parts)}")
        lines.append("")

    if ths_rows:
        def _mf_yi(row):
            v = row.get("net_amount_yi")
            if v is not None:
                return float(v)
            return float(row.get("net_amount", 0) or 0)

        # 钉钉单条减负：只取净额前 5（撤离表已删，撤离信息次要）
        top_ths = sorted(ths_rows, key=_mf_yi, reverse=True)[:5]
        lines.append("### 行业资金流入前列\n")
        lines.append("| 板块 | 净额(亿) | 涨跌幅 | 领涨股 |")
        lines.append("|------|----------|--------|--------|")
        for row in top_ths:
            net_v = _mf_yi(row)
            lines.append(
                f"| {row.get('name', row.get('industry', ''))} | {net_v:+.2f} | "
                f"{row.get('pct_change', '-')}% | {row.get('lead_stock', '-')} |"
            )
        lines.append("")

    concept_ths_rows = raw_data.get("concept_moneyflow_ths", {}).get("data", []) or []
    concept_dc_rows = raw_data.get("concept_moneyflow_dc", {}).get("data", []) or []
    concept_rows = concept_ths_rows or concept_dc_rows
    if concept_rows:
        def _concept_yi(row):
            v = row.get("net_amount_yi")
            if v is not None:
                return float(v)
            return float(row.get("net_amount", 0) or 0)

        # 钉钉单条减负：只取净额前 5（撤离表已删）
        top_concept = sorted(concept_rows, key=_concept_yi, reverse=True)[:5]
        lines.append("### 概念板块资金流入前列\n")
        lines.append("| 概念 | 净额(亿) | 涨跌幅 | 领涨股 |")
        lines.append("|------|----------|--------|--------|")
        for row in top_concept:
            net_v = _concept_yi(row)
            lines.append(
                f"| {row.get('name', '')} | {net_v:+.2f} | "
                f"{row.get('pct_change', '-')}% | {row.get('lead_stock', '-')} |"
            )
        lines.append("")

    # 「交易所市场统计摘录」表已删除：与指数/成交额段重复、信息次要，钉钉单条减负。
    # daily_info 既不再渲染也已从 has_any 移除（见函数顶部），不会再单独触发空章节。

    if etf_rows:
        # 按份额变动绝对值降序（净申购与净赎回中变动最大者均靠前，便于一眼看到资金异动）
        ordered = sorted(etf_rows, key=lambda rc: abs(rc[1]), reverse=True)
        lines.append("### ETF 净申购（份额变动）\n")
        lines.append("| ETF | 份额变动(亿份) | 当前份额(亿份) | 份额日期 | 对比数据日 |")
        lines.append("|------|--------------|---------------|----------|------------|")
        for row, chg in ordered[:8]:
            shares = _finite_float(row.get("total_shares_billion"))
            shares_str = str(shares) if shares is not None else "-"
            label = row.get("date_label", "份额日期未核验")
            lines.append(f"| {row.get('name', row.get('code', ''))} | {chg:+.2f} | {shares_str} | "
                         f"{label} | {row.get('prev_date') or '-'} |")
        lines.append("")

    return section_idx


def _render_sector_rhythm(lines: list, raw_data: dict, section_idx: int) -> int:
    """在盘后报告中追加板块节奏分析章节，返回更新后的 section_idx。"""
    industry_rhythm = raw_data.get("sector_rhythm_industry", [])
    concept_rhythm = raw_data.get("sector_rhythm_concept", [])

    coverage = raw_data.get("sector_rhythm_coverage") or {}
    if not isinstance(coverage, dict):
        coverage = {}
    if not coverage and not any(f"sector_rhythm_{kind}" in raw_data for kind in ("industry", "concept")):
        return section_idx

    lines.append(f"\n## {_roman(section_idx)}、板块节奏分析 [判断] ★★☆\n")
    section_idx += 1

    for label, kind, rhythm_list in [("行业板块", "industry", industry_rhythm), ("概念板块", "concept", concept_rhythm)]:
        if f"sector_rhythm_{kind}" not in raw_data and kind not in coverage:
            continue
        lines.append(f"### {label}\n")
        receipt = coverage.get(kind)
        if not isinstance(receipt, dict) or not receipt.get("as_of") or receipt["as_of"] != raw_data.get("date"):
            receipt = {}
        messages = []
        observed, expected = receipt.get("observed"), receipt.get("expected")
        if type(observed) is int and type(expected) is int and 0 <= observed <= expected and expected > 0:
            messages.append(f"历史榜单覆盖 {observed}/{expected} 个开放日")
        else:
            messages.append("历史榜单覆盖待核")
        if receipt.get("calendar_issue"):
            messages.append(str(receipt["calendar_issue"]))
        missing_dates = receipt.get("missing_dates")
        if isinstance(missing_dates, list) and missing_dates and all(isinstance(d, str) for d in missing_dates):
            messages.append("缺榜单 " + "、".join(missing_dates))
        if receipt.get("today_status") == "unavailable":
            messages.append("当日榜单待核")
        elif receipt.get("today_status") == "empty":
            messages.append("来源已确认当日空榜")
        elif not rhythm_list:
            messages.append("当日榜单已核验，未列出节奏对象" if receipt.get("today_status") == "covered"
                            else "旧档未记录当日榜单覆盖，无法核验空榜")
        if messages:
            lines.append(" · ".join(messages) + "\n")
        if not rhythm_list:
            continue
        lines.append("| 板块 | 今日排名 | 今日涨跌幅 | 连续上榜 | 5日区间收益 | 5日上榜日涨幅合计 | 5日上榜天数 | 阶段 | 置信度 |")
        lines.append("|---|---|---|---|---|---|---|---|---|")
        for item in rhythm_list[:8]:
            rank = item.get("rank_today")
            rank_str = f"#{rank}" if rank else "-"
            change_str = signed_pct(item.get("change_today"))
            consecutive = rhythm_streak(item)
            period, listed_sum, listed_days = rhythm_window_cells(item)
            phase = item.get("phase", "观察中")
            phase_label = _PHASE_ICON.get(phase, phase)
            conf = item.get("confidence", "-")
            lines.append(
                f"| {item.get('name', '')} | {rank_str} | {change_str} | "
                f"{consecutive} | {period} | {listed_sum} | {listed_days} | {phase_label} | {conf} |"
            )
        lines.append("")

    return section_idx


# ------------------------------------------------------------------
# 风格化赚钱效应渲染
# ------------------------------------------------------------------

def _render_style_factors(lines: list, raw_data: dict, section_idx: int) -> int:
    """在盘后报告中追加风格化赚钱效应章节，返回更新后的 section_idx。"""
    sf = raw_data.get("style_factors", {})
    snap = sf.get("premium_snapshot", {})
    board_pref = sf.get("board_preference", {})
    cap_pref = sf.get("cap_preference", {})
    trend = sf.get("premium_trend", {})
    signals = sf.get("switch_signals", [])
    popularity = sf.get("popularity", []) or []
    promotion = sf.get("promotion") or {}
    board_break = sf.get("board_break_feedback") or {}

    if (not snap and not board_pref and not cap_pref and not popularity
            and not promotion and not trend and not signals and not board_break):
        return section_idx

    lines.append(f"\n## {_roman(section_idx)}、风格化赚钱效应 [事实] ★★★\n")
    section_idx += 1

    # 溢价率概览表
    if snap:
        lines.append("### 溢价率概览（T-1 涨停 → T 开盘）\n")
        lines.append("| 类型 | 数量 | 高开率 | 溢价中位 | 溢价均值 |")
        lines.append("|------|------|--------|---------|---------|")
        _DISPLAY_ORDER = [
            ("first_board", "首板合计"),
            ("first_board_10cm", "├ 10cm首板"),
            ("first_board_20cm", "├ 20cm首板"),
            ("first_board_30cm", "└ 30cm首板"),
            ("first_board_yizi", "首板一字"),
            ("second_board", "二板"),
            ("third_board_plus", "三板+合计"),
            ("third_board", "├ 三板"),
            ("fourth_board", "├ 四板"),
            ("fifth_board_plus", "└ 五板+"),
            ("yizi_first_open", "一字首开（连板，T日真实打开）"),
            ("yizi_continued", "一字延续（连板，T日仍未开）"),
            ("capacity_top10", "容量票 Top10"),
        ]
        for key, label in _DISPLAY_ORDER:
            grp = snap.get(key)
            if not grp:
                continue
            cnt = grp.get("count", 0)
            rate = grp.get("open_up_rate")
            rate_s = f"{rate:.0%}" if rate is not None else "-"
            med = grp.get("premium_median")
            med_s = f"{med:+.2f}%" if med is not None else "-"
            mean = grp.get("premium_mean")
            mean_s = f"{mean:+.2f}%" if mean is not None else "-"
            lines.append(f"| {label} | {cnt} | {rate_s} | {med_s} | {mean_s} |")
        lines.append("")

    # 晋级率（T-1 涨停 → T 日连板晋级）
    if promotion:
        def _promo_line(label: str, tier: dict) -> str:
            base = tier.get("base", 0)
            promoted = tier.get("promoted", 0)
            rate = tier.get("rate")
            rate_s = f"{rate:.0%}" if rate is not None else "-"
            return f"- {label}: {promoted}/{base}（晋级率 {rate_s}）"

        lines.append("### 晋级率（昨日涨停 → 今日连板）\n")
        lines.append(_promo_line("首板→二板", promotion.get("first_to_second", {})))
        lines.append(_promo_line("二板→三板", promotion.get("second_to_third", {})))
        lines.append("")

    # 溢价趋势
    if trend:
        direction = trend.get("direction", "")
        medians = trend.get("first_board_median_5d", [])
        if medians:
            vals = " → ".join(f"{v:+.2f}%" for v in reversed(medians))
            lines.append(f"**溢价趋势**：{direction}（近5日首板溢价中位 {vals}）\n")

    # 涨停板偏好
    if board_pref:
        lines.append(
            f"**涨停板偏好**：{board_pref.get('dominant_type', '-')} 为主"
            f"（10cm {board_pref.get('pct_10cm', 0)}%"
            f" / 20cm {board_pref.get('pct_20cm', 0)}%"
            f" / 30cm {board_pref.get('pct_30cm', 0)}%）\n"
        )

    # 大小盘偏好
    if cap_pref:
        def _fmt(v):
            return f"+{v}%" if v >= 0 else f"{v}%"
        lines.append(
            f"**大小盘偏好**：{cap_pref.get('relative', '-')}"
            f"（沪深300 {_fmt(cap_pref.get('csi300_chg', 0))}"
            f" / 中证1000 {_fmt(cap_pref.get('csi1000_chg', 0))}"
            f"，价差 {cap_pref.get('spread', 0):+.2f}%）\n"
        )

    # 断板股次日赚钱效应（逐股明细仍由独立反馈章节承载）
    if board_break:
        lines.append("### 断板股次日赚钱效应（T-2 连板 → T-1 断板 → T 反馈）\n")
        status = board_break.get("status")
        sample_count = int(board_break.get("sample_count") or 0)
        if status in {"partial", "source_failed"} and sample_count <= 0:
            lines.append("- [事实] 断板股次日赚钱效应数据不完整，本日无法判定。\n")
        elif status == "ok" and sample_count <= 0:
            lines.append("- [事实] 本日无断板股次日赚钱效应样本。\n")
        else:
            def _style_pct(value):
                return f"{float(value):+.2f}%" if value is not None else "-"

            def _style_rate(value):
                return f"{float(value):.1%}" if value is not None else "-"

            def _style_count(value):
                return f"{int(value)}只" if value is not None else "未计算"

            break_count = int(board_break.get("break_count") or 0)
            coverage = board_break.get("feedback_coverage_pct")
            coverage_text = (
                f"{float(coverage):.1f}%" if coverage is not None else "-"
            )
            prefix = "[事实] 部分统计；" if status == "partial" else "[事实] "
            lines.append(
                f"- {prefix}反馈样本 {sample_count}/{break_count}只（覆盖 {coverage_text}）｜"
                f"高开 {_style_count(board_break.get('open_up_count'))}"
                f"（{_style_rate(board_break.get('open_up_rate'))}）｜"
                f"收涨 {_style_count(board_break.get('close_up_count'))}"
                f"（{_style_rate(board_break.get('close_up_rate'))}）"
            )
            lines.append(
                f"- [事实] 开盘均值 {_style_pct(board_break.get('open_mean_pct'))}，"
                f"中位 {_style_pct(board_break.get('open_median_pct'))}｜"
                f"收盘均值 {_style_pct(board_break.get('close_mean_pct'))}，"
                f"中位 {_style_pct(board_break.get('close_median_pct'))}"
            )
            lines.append(
                f"- [事实] 再涨停 {_style_count(board_break.get('relimit_count'))}"
                f"（{_style_rate(board_break.get('relimit_rate'))}）｜"
                f"跌停 {_style_count(board_break.get('limit_down_count'))}"
                f"（{_style_rate(board_break.get('limit_down_rate'))}）\n"
            )

    # 风格切换信号
    if signals:
        lines.append("### 风格切换信号\n")
        for sig in signals:
            lines.append(f"- ⚠ {sig}")
        lines.append("")

    # 昨日人气股今日表现（T-1 高标 → T 日结局，具名）
    if popularity:
        _SOURCE_LABEL = {
            "dragon_tiger": "龙虎榜",
            "consecutive": "连板",
            "volume_top10": "量能前10",
        }
        # 按今收涨跌降序，强者在前
        ordered = sorted(
            popularity,
            key=lambda r: (r.get("t_close_change_pct") if r.get("t_close_change_pct") is not None else -999),
            reverse=True,
        )
        lines.append("### 昨日人气股今日表现（T-1 高标 → T 日结局）\n")
        lines.append("| 名称 | 来源 | 昨收 | 今开溢价 | 今收涨跌 | 续板 | 跌停 |")
        lines.append("|------|------|------|---------|---------|------|------|")
        # 钉钉单条减负：人气股表只取今收最强前 8（原无上限，强日可达 20+ 行）
        for row in ordered[:8]:
            srcs = "/".join(_SOURCE_LABEL.get(s, s) for s in (row.get("source") or []))
            prev_close = row.get("prev_close")
            prev_s = f"{prev_close}" if prev_close is not None else "-"
            op = row.get("t_open_premium_pct")
            op_s = f"{op:+.2f}%" if op is not None else "-"
            cc = row.get("t_close_change_pct")
            cc_s = f"{cc:+.2f}%" if cc is not None else "-"
            up_s = "✓" if row.get("t_is_limit_up") else "—"
            down_s = "✓" if row.get("t_is_limit_down") else "—"
            # 量能前10 来源的条目 name 可能为空串（get_top_volume_stocks 只带 code），
            # 用 `or` 链回退到 code（.get 默认值对空串不生效，故不能用 get(k, default)）
            label = row.get("name") or row.get("code") or "-"
            lines.append(
                f"| {label} | {srcs} | {prev_s} | "
                f"{op_s} | {cc_s} | {up_s} | {down_s} |"
            )
        lines.append("")

    return section_idx


def _render_low_price_effect(lines: list, raw_data: dict, section_idx: int) -> int:
    """渲染低价股横截面赚钱效应；来源失败与有效空集严格分开。"""
    effect = raw_data.get("low_price_effect")
    if not isinstance(effect, dict):
        return section_idx

    lines.append(f"\n## {_roman(section_idx)}、低价股赚钱效应 [事实·计算] ★★★\n")
    section_idx += 1
    definition = effect.get("definition") or {}
    low_max = definition.get("low_price_max_yuan", 10)
    very_low_max = definition.get("very_low_price_max_yuan", 5)
    lines.append(
        f"> 口径：当日未复权收盘价 ≤{low_max:g} 元；另拆 ≤{very_low_max:g} 元和"
        f" {very_low_max:g}～{low_max:g} 元。剔除 ST/退市及沪深 B 股，个股等权；"
        "仅描述当日横截面，不构成交易建议。\n"
    )

    status = effect.get("status")
    if status == "source_failed":
        reason = effect.get("error") or "必要来源不可得"
        lines.append(f"- ⚠ **来源失败**：{reason}。本项未计算，不代表低价股样本为 0。")
        return section_idx
    if status not in {"complete", "partial"}:
        lines.append(
            f"- ⚠ **状态不可识别**：{status or 'missing'}。"
            "本项未计算，不代表低价股样本为 0。"
        )
        return section_idx
    gaps = [str(item) for item in (effect.get("gaps") or []) if item]
    if status == "partial":
        lines.append(
            f"- ⚠ **部分统计**：{'；'.join(gaps) or '部分辅助指标不可得'}。"
            "可用数值仅基于已验证来源。"
        )

    def _pct(value, *, signed: bool = False) -> str:
        if value is None:
            return "-"
        number = float(value)
        return f"{number:+.2f}%" if signed else f"{number:.1%}"

    def _row(label: str, data: dict) -> str:
        return (
            f"| {label} | {int(data.get('sample_count') or 0)} | "
            f"{_pct(data.get('pct_chg_median'), signed=True)} | "
            f"{_pct(data.get('pct_chg_mean'), signed=True)} | "
            f"{_pct(data.get('advance_rate'))} | "
            f"{_pct(data.get('strong_gain_rate'))} | "
            f"{_pct(data.get('strong_loss_rate'))} | "
            f"{_pct(data.get('limit_up_rate'))} | "
            f"{_pct(data.get('limit_down_rate'))} |"
        )

    low_price = effect.get("low_price") or {}
    market = effect.get("market_benchmark") or {}
    lines.append("| 区间 | 样本 | 涨跌中位 | 涨跌均值 | 上涨率 | ≥5%占比 | ≤-5%占比 | 涨停率 | 跌停率 |")
    lines.append("|------|------|----------|----------|--------|----------|-----------|--------|--------|")
    lines.append(_row(f"低价股（≤{low_max:g}元）", low_price))
    for band in effect.get("bands") or []:
        if isinstance(band, dict):
            lines.append(_row(str(band.get("label") or "分档"), band))
    lines.append(_row("全市场基准", market))
    lines.append("")

    excess = low_price.get("median_excess_vs_market_pp")
    amount_share = low_price.get("amount_share_pct")
    excess_text = _pct(excess, signed=True) if excess is not None else "未计算"
    amount_text = f"{float(amount_share):.2f}%" if amount_share is not None else "未计算"
    coverage = effect.get("coverage") or {}
    valid_count = coverage.get("unique_quote_count", 0)
    eligible_count = coverage.get("eligible_market_count", 0)
    amount_coverage = coverage.get("amount_coverage_ratio")
    amount_coverage_text = (
        f"{float(amount_coverage):.1%}" if amount_coverage is not None else "-"
    )
    lines.append(
        f"- 低价股涨跌中位相对全市场：**{excess_text}**；"
        f"成交额占全市场：**{amount_text}**。"
    )
    lines.append(
        f"- 覆盖：有效日线 {valid_count} 只，剔除后市场基准 {eligible_count} 只，"
        f"成交额字段覆盖 {amount_coverage_text}。"
    )
    lines.append("")
    return section_idx


def _render_board_break_feedback(lines: list, raw_data: dict, section_idx: int) -> int:
    """渲染 T-2 连板 → T-1 断板 → T 反馈的只读事实统计。"""
    feedback = raw_data.get("board_break_feedback")
    if not isinstance(feedback, dict):
        return section_idx

    lines.append(f"\n## {_roman(section_idx)}、连板断板次日反馈 [事实] ★★★\n")
    section_idx += 1
    source_date = feedback.get("source_connected_date", "-")
    break_date = feedback.get("break_date", "-")
    outcome_date = feedback.get("outcome_date", "-")
    lines.append(
        f"> 口径：{source_date} 连板≥2且非 ST → {break_date} 有交易但不再涨停"
        f" → {outcome_date} 下一交易日反馈；低位=2板、中位=3-4板、高位=5板及以上；"
        "不采用断板反包观察清单的选股门槛。\n"
    )

    status = feedback.get("status")
    errors = [str(item) for item in (feedback.get("errors") or []) if item]
    if status == "source_failed":
        reason = "；".join(errors) or "必要来源不可得"
        lines.append(f"- ⚠ **来源失败**：{reason}。本项未计算，不代表断板样本为 0。")
        return section_idx
    if status == "partial":
        reason = "；".join(errors) or "部分样本不可得"
        lines.append(f"- ⚠ **部分统计**：{reason}。以下仅基于有效样本。")

    sample_count = int(feedback.get("sample_count") or 0)
    break_count = int(feedback.get("break_count") or 0)
    break_candidate_count = int(feedback.get("break_candidate_count") or 0)
    if sample_count == 0:
        empty_reason = feedback.get("empty_reason")
        if empty_reason == "no_connected_candidates":
            lines.append("- 当期无符合口径的非 ST 连板股，反馈样本为空。")
        elif empty_reason == "no_board_breaks":
            lines.append("- 当期连板股均延续涨停，未形成断板反馈样本。")
        else:
            lines.append("- 经核验暂无有效反馈样本。")
        return section_idx

    def _rate(value) -> str:
        return f"{float(value):.1%}" if value is not None else "-"

    def _pct(value) -> str:
        return f"{float(value):+.2f}%" if value is not None else "-"

    def _count(value) -> str:
        return str(value) if value is not None else "-"

    break_coverage = feedback.get("break_coverage_pct")
    feedback_coverage = feedback.get("feedback_coverage_pct", feedback.get("coverage_pct"))
    break_coverage_text = f"{float(break_coverage):.1f}%" if break_coverage is not None else "-"
    feedback_coverage_text = (
        f"{float(feedback_coverage):.1f}%" if feedback_coverage is not None else "-"
    )
    lines.append(
        f"- 断板候选核验: **{break_count}/{break_candidate_count}只**"
        f"（覆盖 {break_coverage_text}）｜反馈行情: **{sample_count}/{break_count}只**"
        f"（覆盖 {feedback_coverage_text}）"
    )
    lines.append(
        f"次日高开 {feedback.get('open_up_count', 0)}只（{_rate(feedback.get('open_up_rate'))}）｜"
        f"次日收涨 {feedback.get('close_up_count', 0)}只（{_rate(feedback.get('close_up_rate'))}）"
    )
    lines.append(
        f"- 开盘反馈: 均值 {_pct(feedback.get('open_mean_pct'))}，"
        f"中位 {_pct(feedback.get('open_median_pct'))}｜"
        f"收盘反馈: 均值 {_pct(feedback.get('close_mean_pct'))}，"
        f"中位 {_pct(feedback.get('close_median_pct'))}"
    )
    lines.append(
        f"- 再涨停: {_count(feedback.get('relimit_count'))}只（{_rate(feedback.get('relimit_rate'))}）｜"
        f"跌停: {_count(feedback.get('limit_down_count'))}只（{_rate(feedback.get('limit_down_rate'))}）\n"
    )

    height_buckets = feedback.get("height_buckets")
    if isinstance(height_buckets, list) and height_buckets:
        def _coverage(count, total, pct) -> str:
            pct_text = f"{float(pct):.1f}%" if pct is not None else "-"
            return f"{int(count or 0)}/{int(total or 0)}（{pct_text}）"

        def _count_rate(count, rate, samples: int) -> str:
            if not samples:
                return "未计算"
            if count is None:
                return "-"
            return f"{int(count)}只（{_rate(rate)}）"

        def _mean_median(mean, median, samples: int) -> str:
            return f"{_pct(mean)} / {_pct(median)}" if samples else "未计算"

        lines.append("### 按断板前连板高度分层\n")
        lines.append("| 层级 | 断板核验 | 反馈行情 | 次日高开 | 次日收涨 | 开盘均值/中位 | 收盘均值/中位 | 再涨停/跌停 |")
        lines.append("|------|----------|----------|----------|----------|---------------|---------------|-------------|")
        for bucket in height_buckets:
            bucket_samples = int(bucket.get("sample_count") or 0)
            label = f"{bucket.get('label', '-')}（{bucket.get('height_range', '-')}）"
            relimit = _count_rate(
                bucket.get("relimit_count"), bucket.get("relimit_rate"), bucket_samples
            )
            limit_down = _count_rate(
                bucket.get("limit_down_count"), bucket.get("limit_down_rate"), bucket_samples
            )
            lines.append(
                f"| {label} | "
                f"{_coverage(bucket.get('break_count'), bucket.get('break_candidate_count'), bucket.get('break_coverage_pct'))} | "
                f"{_coverage(bucket_samples, bucket.get('break_count'), bucket.get('feedback_coverage_pct'))} | "
                f"{_count_rate(bucket.get('open_up_count'), bucket.get('open_up_rate'), bucket_samples)} | "
                f"{_count_rate(bucket.get('close_up_count'), bucket.get('close_up_rate'), bucket_samples)} | "
                f"{_mean_median(bucket.get('open_mean_pct'), bucket.get('open_median_pct'), bucket_samples)} | "
                f"{_mean_median(bucket.get('close_mean_pct'), bucket.get('close_median_pct'), bucket_samples)} | "
                f"{relimit} / {limit_down} |"
            )
        lines.append("")

    lines.append("| 股票 | 层级 | 断板前高度 | 断板日涨跌 | 次日开盘 | 次日收盘 | 结果 |")
    lines.append("|------|------|-----------|-----------|---------|---------|------|")
    details = feedback.get("details") or []
    for row in details[:20]:
        name = str(row.get("name") or row.get("code") or "-").replace("|", "\\|")
        code = str(row.get("code") or "")
        label = f"{name}({code})" if code else name
        lines.append(
            f"| {label} | {row.get('height_bucket_label', '-')} | "
            f"{row.get('previous_height', '-')}板 | "
            f"{_pct(row.get('break_change_pct'))} | {_pct(row.get('feedback_open_pct'))} | "
            f"{_pct(row.get('feedback_close_pct'))} | {row.get('outcome', '-')} |"
        )
    if len(details) > 20:
        lines.append(f"\n> 报告展示前 20 只，完整 {len(details)} 只明细保留在 post-market.yaml。")
    lines.append("")
    return section_idx
