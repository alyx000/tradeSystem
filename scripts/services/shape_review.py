"""展示形态扫描的数值证据和归档中的复核意见。"""

VOLUME_NAMES = {"turnover_rate_f": "自由流通换手率", "turnover_rate": "总换手率", "vol": "成交量"}


def label(row):
    check = row.get("review")
    if not check:
        return ""
    scope = "候选" if check["live"] else ""
    suffix = "，待收盘" if check["live"] else ""
    return f"[判断] Astra {scope}{check.get('verdict', '待核')}（{check['reason']}{suffix}）"


def summary(report):
    s = report.get("astra")
    if not s:
        return ""
    if not s["candidates"]:
        if s["status"] == "not_run":
            return "[判断] 行情未核全，暂无可复核样本，未调用 Astra"
        return "[判断] 已核样本无候选，未调用 Astra"
    scope = "盘中候选，待收盘" if report.get("mode") == "live" and "breakouts" in report else "核对"
    return (
        f"[判断] GPT-6.3 Astra {scope} {s['completed']}/{s['candidates']} 只｜"
        f"成立 {s['confirmed']}，存疑 {s['uncertain']}，不成立 {s['rejected']}，未核 {s['unchecked']}"
    )


def yin_gain(row, params, *, signed=False):
    """严格越过涨幅门槛但两位小数看似刚好相等时，保留足够的小数位。"""
    value = row.get("pct_chg")
    if value is None:
        return "—"
    raw, threshold = row.get("pct_chg_raw"), params.get("min_break_pct")
    sign = "+" if signed and value >= 0 else ""
    if raw is not None and threshold is not None and value <= threshold < raw:
        return sign + f"{raw:.9f}".rstrip("0").rstrip(".") + "%"
    return f"{sign}{value:.2f}%"


def detail(row, *, compact=False):
    """历史旧档缺扩展字段时，沿用原卡片。"""
    m = row.get("macd", {})
    facts = ""
    if "dif_margin_bp" in m:
        facts = f"收盘超前高 {m['price_break_pct']:.2f}%｜DIF 超前高 {m['dif_margin_bp']:.2f} 基点"
        if not compact:
            facts += (
                f"（按当日收盘价折算）｜价格前高 {m['previous_high_date']}，"
                f"DIF 前高 {m['previous_dif_high_date']}｜红柱{'同步' if m['hist_new_high'] else '未'}创新高"
            )
    elif "prior_high_cross_count" in row:
        facts = (
            f"超阴线最高 {row['breakout_margin_pct']:.2f}%｜"
            f"此前盘中越过但未收过 {row['prior_high_cross_count']} 日"
        )
        if not compact:
            base = VOLUME_NAMES.get(row.get("yin_volume_metric"))
            current = VOLUME_NAMES.get(row.get("volume_metric"))
            if base and row.get("yin_vol_ratio") is not None:
                facts += f"｜阴线{base}为前涨停日的 {row['yin_vol_ratio']:.2f} 倍"
            if current and row.get("vol_vs_yin") is not None and row.get("first_close_confirmed") is True:
                facts += f"｜突破日{current}为阴线日的 {row['vol_vs_yin']:.2f} 倍"
    return "｜".join(part for part in (facts, label(row)) if part)


def report_lines(report, rows):
    lines = [summary(report)] if report.get("astra") else []
    for row in rows:
        if evidence := detail(row):
            lines.append(f"- {row['name']} {row['ts_code']}｜{evidence}")
    return ["", *lines] if lines else []
