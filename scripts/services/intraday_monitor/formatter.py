"""盘中阈值告警的钉钉 Markdown。"""
from __future__ import annotations

from decimal import Decimal
from .rules import (BANK_BELOW_DAILY_MA20_20261130_1202, NANJIGUANG_BELOW_MA5_20261130_1204,
                    STAR50_BELOW_MA60_20261130)


def _display_digits(event: dict, *, threshold_mode: str | None = None) -> int:
    """百分比严格边界保留计算精度，避免触发值与阈值显示成相等。"""
    if event.get("value_mode") == "daily_pct_change":
        return 8
    if event.get("rule_id") in (BANK_BELOW_DAILY_MA20_20261130_1202.rule_id,
                                NANJIGUANG_BELOW_MA5_20261130_1204.rule_id, STAR50_BELOW_MA60_20261130.rule_id):
        # 同一精度显示点位与均线；即使极小的真实穿线也不能显示为相等或反向。
        price, line = float(event["price"]), float(event["threshold"])
        for digits in range(5, 10):
            if price == line or f"{price:.{digits}f}" != f"{line:.{digits}f}":
                return digits
        return 10
    if (event.get("threshold_mode") == "fixed" and event.get("code") in
            {"000001.SH", "399001.SZ", "399006.SZ", "000688.SH"}):
        digits = -Decimal(str(event["threshold"])).normalize().as_tuple().exponent
        if digits > 2:
            return max(4, min(5, digits))
    if (threshold_mode is None and event.get("threshold_mode") == "fixed"
            and event.get("value_label") == "分钟价" and event.get("direction") in ("below", "above")):
        # 通达信分钟价可带三位小数，保留行情精度以免跌破价四舍五入成监控线。
        return 3
    if threshold_mode in ("previous_close_ma", "intraday_ma"):
        return 3
    return 2


def render_alert(events: list[dict]) -> str:
    lines = ["### ⚠️ 盘中阈值监控告警", ""]
    for event in events:
        if event.get("threshold_mode") == "basket_open":
            legs = event["opened"]
            lines.append(f"- [事实] **{len(legs)} 只一字板已全部打开过**（有效期内跨日累计，已回封也计入）。")
            for leg in legs:
                lines.append(f"  - {leg['name']}（{leg['code']}）：{leg['reason']}，"
                             f"日内最低 {leg['low']:.2f} < 当日涨停 {leg['limit']:.2f} 元；"
                             f"首次确认行情 {leg['quote_at']}")
            lines.append("  - 行情：新浪；当日涨停价：Tushare。")
            continue
        if event.get("divergence_evidence"):
            lines.append("- [事实] **指数微妙分歧**：上证指数守住11月27日阳线实体中点，至少一个对照指数跌破其各自中点。")
            for leg in event["divergence_evidence"]:
                relation = "跌破" if leg["value"] < leg["threshold"] else "守住"
                lines.append(f"  - {leg['name']}（{leg['code']}）：{leg['value']}，"
                             f"{relation} {leg['threshold']}；{leg['quote_at']}，{leg['source']}")
            for reason in event.get("divergence_gaps", []):
                lines.append(f"  - 未参与判定：{reason}")
            continue
        value_label = str(event.get("value_label") or "点位")
        value_unit = str(event.get("value_unit") or "")
        threshold_label = str(event.get("threshold_label") or "监控线")
        value_digits = _display_digits(event)
        threshold_digits = _display_digits(
            event,
            threshold_mode=str(event.get("threshold_mode") or "fixed"),
        )
        observed_value = float(event.get("value", event["price"]))
        lines.extend(
            [
                f"- [事实] **{event['instrument_name']}**（{event['code']}）"
                f"最新{value_label} **{observed_value:.{value_digits}f}**{value_unit}，"
                f"已{event['action_text']}{threshold_label} "
                f"**{event['threshold']:.{threshold_digits}f}**{value_unit}",
                f"  - 行情时间：{event['quote_at']}",
                f"  - 数据来源：{event['source']}",
            ]
        )
        if event.get("direction") == "near":
            tolerance = float(event["proximity_pct"])
            center = float(event["threshold"])
            deviation = (observed_value / center - 1.0) * 100.0
            band_label = "MA" if event.get("threshold_mode") in ("previous_close_ma", "intraday_ma") else threshold_label
            lines.append(
                f"  - 附近范围（含边界）：{band_label}±{tolerance:g}%，"
                f"{center * (1 - tolerance / 100):.4f}～{center * (1 + tolerance / 100):.4f}{value_unit}；"
                f"当前偏离：{deviation:+.4f}%"
            )
        if event.get("value_mode") == "daily_pct_change":
            lines.append(f"  - 最新点位：{event['price']:.3f}")
        if event.get("observation_phase") == "30m_close":
            lines.append(f"  - 连线依据：{event['threshold_source']}")
        if event.get("threshold_mode") == "daily_up_limit_break":
            lines.append(f"  - [事实·炸板] 当日最高价 **{event['session_high']:.2f}**元已触及涨停，最新价已跌离")
        elif event.get("threshold_mode") == "daily_up_limit":
            if event.get("observation_phase") == "close":
                lines.append("  - [事实·收盘] 收盘价低于当日涨停价，按本监控口径确认为当日断板")
            else:
                lines.append(
                    "  - [判断·盘中] 当前未封涨停；盘中仍可能回封，最终是否断板以收盘为准"
                )
        elif event.get("threshold_mode") in ("previous_close_ma", "intraday_ma"):
            period = event.get("threshold_period")
            basis_dates = list(event.get("threshold_basis_dates") or [])
            if basis_dates:
                sample_unit = {"week": "已完成交易周", "month": "已完成交易月"}.get(period, "已收盘交易日")
                basis_label = "指数原始点位" if event.get("threshold_history_mode") == "index" else "前复权"
                lines.append(
                    f"  - 均线样本：{basis_dates[0]} 至 {basis_dates[-1]}，"
                    f"共 {len(basis_dates)} 个{sample_unit}（{basis_label}）"
                )
            if event.get("threshold_mode") == "intraday_ma":
                current_label = {"week": "本周最新价", "month": "本月最新价"}.get(period, "当日最新价")
                lines.append(f"  - 动态均线：上述历史收盘价与{current_label}共同计算，盘中随最新价更新")
            if event.get("threshold_source"):
                lines.append(f"  - 均线数据来源：{event['threshold_source']}")
    lines.extend(["", "> 仅为条件触发提醒，不构成买卖建议。"])
    return "\n".join(lines)


def render_e2e_test_alert(
    event: dict,
    *,
    production_threshold: float,
    production_threshold_mode: str = "fixed",
    production_proximity_pct: float | None = None,
    input_by: str,
) -> str:
    """渲染真实行情端到端测试消息；明确区分临时测试线与正式监控线。"""
    value_label = str(event.get("value_label") or "点位")
    value_unit = str(event.get("value_unit") or "")
    value_digits = _display_digits(event)
    production_digits = _display_digits(
        {**event, "threshold": production_threshold, "threshold_mode": production_threshold_mode},
        threshold_mode=production_threshold_mode,
    )
    production_band_label = "均线" if production_threshold_mode in ("previous_close_ma", "intraday_ma") else "监控价"
    observed_value = float(event.get("value", event["price"]))
    return "\n".join(
        [
            "### ✅ 【测试】盘中监控端到端验证",
            "",
            f"- [事实] **{event['instrument_name']}**（{event['code']}）"
            f"实时{value_label} **{observed_value:.{value_digits}f}**{value_unit}",
            *(
                [f"- [事实] 实时点位 **{event['price']:.3f}**"]
                if event.get("value_mode") == "daily_pct_change"
                else []
            ),
            f"- [测试] 本次临时测试线 "
            f"**{event['threshold']:.{value_digits}f}**{value_unit}，"
            "仅用于验证真实行情 → 阈值判断 → 钉钉送达链路",
            f"- [事实] 正式监控线仍为 "
            f"**{production_threshold:.{production_digits}f}**{value_unit}，"
            "未修改正式规则或去重状态",
            *(
                [f"- [事实] 正式触发范围为{production_band_label}±{production_proximity_pct:g}%（含边界）"]
                if production_proximity_pct is not None
                else []
            ),
            f"- 行情时间：{event['quote_at']}",
            f"- 数据来源：{event['source']}",
            f"- 测试请求者：{input_by}",
            "",
            "> 这是一条链路测试消息，不是正式监控告警，不构成买卖建议。",
        ]
    )
