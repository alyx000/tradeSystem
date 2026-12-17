"""涨停形态扫描的钉钉短卡。只输出行情、条件、覆盖与来源，不转发原始错误。"""

import re

from services import shape_review


def stock(row):
    name = re.sub(r"[^一-鿿A-Za-z0-9Ａ-Ｚａ-ｚ－-]", "", str(row.get("name", "")))[:12]
    code = row["ts_code"].split(".")[0]
    return f"{name} {code}"


def board_count(count):
    return f"{count} 板" if count else "板数待核"


def breakout_gap(report):
    return any(
        None in (r.get("breakout_is_lu"), r.get("breakout_is_shrink"))
        for r in report.get("pullback_dojis", [])
    )


def combinations(reports, parent):
    amp = reports.get("amp-20cm", {})
    yin = reports.get("yin-break", {})
    result = {}
    if (
        amp
        and parent
        and amp["status"] != "source_failed"
        and amp["prev_trade_date"] == parent["trade_date"]
    ):
        codes = {r["ts_code"] for r in parent["hits"]}
        result["①"] = [
            r for r in amp["hits"] if r["tight_close"] and r["ts_code"] in codes
        ]
    if yin.get("mode") == "post" and yin["status"] != "source_failed":
        result["②"] = [
            r
            for r in yin["pullback_dojis"]
            if r.get("breakout_is_lu") is True
            and r.get("breakout_is_shrink") is True
            and r.get("pulled_back") is True
            and r.get("passed") is True
        ]
    return result


def breakout_label(report):
    if not report.get("params", {}).get("first_close_only"):
        return "突破大阴线最高价"
    return (
        "盘中突破大阴线最高价（待收盘确认）"
        if report.get("mode") in ("live", "replay")
        else "收盘首次突破大阴线最高价"
    )


def _breakout_headline(row, report):
    gain = shape_review.yin_gain(row, report.get("params") or {}, signed=True)
    if report.get("mode") != "post":
        return gain
    # 量能倍数展示时会舍入到两位，涨停以当日涨停榜为准。
    volume = {
        (True, False): "缩量突破",
        (False, True): "放量突破",
        (False, False): "平量突破",
    }.get((row.get("is_shrink_vol"), row.get("is_expand_vol")), "量能待核")
    limit = {True: "收盘涨停", False: "收盘未涨停"}.get(row.get("is_limit_up"), "涨停状态待核")
    return f"{gain}｜{volume}｜{limit}"


def _yin_reference(row):
    """大阴线与前一涨停日比较，不能用突破日相对阴线的量比。"""
    day = f"大阴线 {row['yin_date']}" if row.get("yin_date") else "大阴线日期待核"
    body = row.get("yin_body_pct")
    body_text = f"实体跌幅 {body:.2f}%" if body is not None else "实体跌幅待核"
    days = row.get("days_since_yin")
    gap = f"相隔 {days} 个交易日" if days is not None else "相隔交易日数待核"
    high = row.get("yin_high_adj")
    price = row.get("close") if row.get("close") is not None else row.get("price")
    high_text = "复权最高价待核"
    if high is not None:
        high_text = f"复权最高价 {high:.2f} 元"
        if price is not None and f"{high:.2f}" == f"{price:.2f}":
            high_text += "（按未舍入值判定）"
    ratio = row.get("yin_vol_ratio")
    volume = "放量倍数待核"
    if ratio is not None:
        metric = shape_review.VOLUME_NAMES.get(row.get("yin_volume_metric"))
        basis = f"{metric}对比涨停日" if metric else "口径待核"
        volume = f"放量 {ratio:.2f} 倍（{basis}）"
    return f"{day}｜{body_text}｜{gap}  \n  {high_text}｜{volume}"


def _yin_close_reference(row):
    """仅盘后展示突破日收盘价和两日可比的全天量能。"""
    close = row.get("close")
    price = f"突破日收盘价 {close:.2f} 元" if close is not None else "突破日收盘价待核"
    ratio = row.get("vol_vs_yin")
    metric = shape_review.VOLUME_NAMES.get(row.get("volume_metric"))
    volume = "相对大阴线日的量能倍数待核"
    if metric and ratio is not None:
        volume = f"{metric}为大阴线日的 {ratio:.2f} 倍"
    amount = row.get("breakout_amount_yi")
    mv = row.get("breakout_total_mv_yi")
    amount_text = f"突破日成交额 {amount:.2f} 亿元" if amount is not None else "突破日成交额待核"
    mv_text = f"总市值 {mv:.2f} 亿元" if mv is not None else "总市值待核"
    return f"{_yin_reference(row)}  \n  {price}｜{volume}  \n  {amount_text}｜{mv_text}"


def render(day, slot, reports, parent=None, *, sample=False, replay_section=False):
    title = (
        "【历史回放】" if sample else ""
    ) + f"涨停形态扫描 · {day} {slot[:2]}:{slot[2:]}"
    lines = ["### " + title]
    if replay_section:
        lines = [f"### {slot[:2]}:{slot[2:]} · 历史回放"]
    elif sample:
        lines.append("历史样卡 · 截至 14:50，每只核验 230 根分钟线。本次仅回放 20cm 高振幅。")
    elif slot != "2015":
        lines.append("盘中快照 · 未收盘")
    if parent and parent.get("origin") == "initial_rebuild":
        lines.append(
            f"首次启用 · {parent['trade_date']} 基准按原始口径重算，"
            f"核验 {parent['summary']['evaluated_count']}/{parent['summary']['candidate_count']}"
        )
    combos = combinations(reports, parent)

    def group(label, rows, detail=None, *, incomplete=False, reference=None):
        if not rows:
            lines.append(f"- {label} · " + ("未核全" if incomplete else "无"))
            return
        lines.append(f"**{label} · {len(rows)} 只**")
        for r in rows[:6]:
            lines.append("- " + stock(r) + ("  " + detail(r) if detail else ""))
            if reference:
                lines[-1] += "  \n  " + reference(r)
            if evidence := shape_review.detail(r, compact=True):
                lines[-1] += ("  \n  " if reference else "｜") + evidence
        if len(rows) > 6:
            lines.append(f"- 另 {len(rows) - 6} 只见本地报告")

    for model, report in reports.items():
        name = {
            "macd-cyq": "MACD＋筹码涨停",
            "macd-cyq-intraday": "前日涨停池复核",
            "yin-break": "涨停次日放量大阴线突破",
            "amp-20cm": "20cm 高振幅",
        }[model]
        status, summary = report["status"], report.get("summary", {})
        if status == "source_failed":
            lines.append(
                f"**{name} · 未核实**  " + report.get("gap", "行情或基础数据缺失")
            )
            continue
        partial = status == "partial"
        header = f"#### [事实] {name}"
        if "evaluated_count" in summary:
            header += (
                f" · 核验 {summary['evaluated_count']}/{summary['candidate_count']}"
            )
        if partial:
            header += " · 部分覆盖"
        lines.append(header)
        if report.get("astra"):
            lines.append(shape_review.summary(report))
        if model == "amp-20cm":
            lines.append(
                f"{report['prev_trade_date']} 非一字涨停，次日振幅大于 8%，涨跌幅高于 −5% 且不超过 +3%。"
            )
            if not sample:
                if "①" in combos:
                    group(
                        "组合① 前日符合 MACD＋筹码涨停且今日涨跌幅在 ±3% 内",
                        combos["①"],
                        incomplete=partial or parent["status"] == "partial",
                    )
                    if parent["status"] == "partial":
                        lines.append("前日 MACD＋筹码涨停仅部分覆盖")
                else:
                    lines.append("组合① 未计算，缺可用的前日 MACD＋筹码涨停归档")
            group(
                "符合条件",
                report["hits"],
                lambda r: (
                    f"{r['price']:.2f} 元  {r['pct_chg']:+.2f}%  振幅 {r['amplitude_pct']:.2f}%"
                    + (
                        f"  ｜  昨收 {r['pre_close']:.2f}，区间 {r['low']:.2f}–{r['high']:.2f}"
                        if sample
                        else ""
                    )
                ),
                incomplete=partial,
            )
        elif model == "macd-cyq":
            wave = report.get("params", {}).get("first_wave")
            if wave:
                lines.append("收盘价突破前 60 日最高价，DIF 零上创 60 日新高。前 20 根日 K 两项均未突破。")
            group(
                "双突破、均线和筹码均符合" if wave else "三项同时满足",
                report["hits"],
                lambda r: (
                    f"{board_count(r.get('limit_times'))}  筹码获利 {r['cyq']['profit_ratio_pct']:.1f}%"
                ),
                incomplete=partial,
            )
        elif model == "macd-cyq-intraday":
            lines.append(
                "基准日 "
                + report["prev_trade_date"]
                + (" · 前日池未核全" if summary.get("prev_pool_partial") else "")
            )
            group(
                "盘中状态",
                report["items"],
                lambda r: f"前日 {board_count(r.get('prev_limit_times'))}  {r['pct_chg']:+.2f}%  {r['bucket_label']}",
                incomplete=partial,
            )
        else:
            if "②" in combos:
                unknown = breakout_gap(report)
                group(
                    "组合② 缩量涨停突破后回踩十字星",
                    combos["②"],
                    lambda r: "突破日 " + r["breakout_date"],
                    incomplete=partial or unknown,
                )
                if unknown:
                    lines.append("部分突破日量能或涨停状态待核")
                group(
                    "前日一字涨停，今天收大阴线，明天看能否反包",
                    [r for r in report["new_entries"] if r["prev_was_one_word"]],
                    lambda r: f"今日大阴线高点 {r['yin_high']:.2f} 元",
                    incomplete=partial,
                )
            group(
                breakout_label(report),
                report["breakouts"],
                lambda r, source=report: _breakout_headline(r, source),
                incomplete=partial,
                reference=_yin_close_reference if report.get("mode") == "post" else _yin_reference,
            )
            group(
                "一字板后反包形态",
                report["variants"],
                lambda r: f"{r['pct_chg']:+.2f}%",
                incomplete=partial,
            )
            if partial:
                lines.append(
                    f"来源缺口 {summary['source_error_count']} 项，缺失或过期行情 {summary['stale_or_missing_count']} 只"
                )
    if not replay_section:
        lines.append(
            "> 数据源 · Tushare"
            + ("、新浪" if slot != "2015" else "")
            + " ｜ 仅作形态记录"
        )
    return title, "\n\n".join(lines)


def render_non_tail(day, reports, parent):
    """历史样卡复用三个正式时点的排版。"""
    title = f"【历史回放】涨停形态扫描 · {day} 早盘、午后与盘后"
    parts = [
        "### " + title,
        "以下为历史重算。盘中只取截至对应时点的完整分钟线，未核全的部分单列。",
    ]
    if any(
        r.get("trade_date") != day
        or r.get("status") not in ("complete", "empty", "partial")
        for r in reports.values()
    ):
        raise ValueError("历史样卡存在错日或来源失败")
    for slot in ("0935", "1400", "2015"):
        if slot == "2015":
            if reports["yin-break"].get("mode") != "post":
                raise ValueError("盘后时点必须使用收盘结果")
            models = {k: reports[k] for k in ("macd-cyq", "yin-break")}
        else:
            check, yin = reports[slot], reports["yin-" + slot]
            if (
                check["prev_trade_date"] != parent["trade_date"]
                or check["slot"] != slot
                or yin["observed_slot"] != slot
                or not check.get("items")
                or check["mode"] != "replay"
                or yin["mode"] != "replay"
            ):
                raise ValueError("前日池或回放时点未核实")
            models = {"macd-cyq-intraday": check, "yin-break": yin}
        _, body = render(day, slot, models, replay_section=True)
        parts.append(body)
    parts.append("> 数据源 · Tushare、新浪分钟线 ｜ 非实时提醒")
    return title, "\n\n".join(parts)


def render_replay(day, reports, parent):
    """同日三模式回放，只展示实际核实的交集和形态。"""
    macd, amp, yin = (reports[k] for k in ("macd-cyq", "amp-20cm", "yin-break"))
    prev = parent["trade_date"]
    if yin.get("mode") != "post":
        raise ValueError("盘后时点必须使用收盘结果")
    if (
        any(
            r["status"] not in ("complete", "partial") or r["trade_date"] != day
            for r in reports.values()
        )
        or any(
            reports[k]["prev_trade_date"] != prev for k in ("0935", "1400", "amp-20cm")
        )
        or not (macd["hits"] and amp["hits"] and yin["breakouts"])
    ):
        raise ValueError("三种模式未全部核实命中")
    early = {
        r["ts_code"]: r for r in reports["0935"]["items"] if not r["comparison_gap"]
    }
    pairs = [
        (early[r["ts_code"]], r)
        for r in reports["1400"]["items"]
        if r["ts_code"] in early and not r["comparison_gap"]
    ]
    if not pairs:
        raise ValueError("没有两时点均可核实的样本")
    title = f"【历史回放】{day} · 三种模式均有命中"

    def coverage(r):
        s = r["summary"]
        return f"{s['evaluated_count']}/{s['candidate_count']}"

    lines = [
        "### " + title,
        "[事实] 以下为历史重算，盘中数据只取截至对应时点的完整分钟线。",
        f"#### MACD＋筹码涨停 {len(macd['hits'])} 只",
        f"盘后核验 {coverage(macd)}。DIF 创 60 日新高，均线多头，筹码获利比例至少 95%。",
    ]
    if macd.get("params", {}).get("first_wave"):
        lines.append("收盘价突破前 60 日最高价，前 20 根日 K 收盘价及 DIF 均未突破。")
    breakout_codes = {r["ts_code"] for r in yin["breakouts"]}
    both = [stock(r) for r in macd["hits"] if r["ts_code"] in breakout_codes]
    if both:
        lines.insert(1, "**同时符合 MACD＋筹码涨停和大阴线最高价突破** · " + "、".join(both[:3]))
    for row in macd["hits"][:3]:
        lines.append(
            f"- {stock(row)}  {board_count(row.get('limit_times'))}  DIF {row['macd']['dif']:.3f}，筹码获利 {row['cyq']['profit_ratio_pct']:.1f}%"
        )
    lines.append(
        f"**前日池复核** · {prev} 核验 {coverage(parent)}，命中 {len(parent['hits'])} 只，"
        f"其中 {len(pairs)} 只可对照两个时点。"
    )
    for a, b in pairs[:2]:
        lines.append(
            f"- {stock(a)}  前日 {board_count(a.get('prev_limit_times'))}  09:35 {a['pct_chg']:+.2f}% → 14:00 {b['pct_chg']:+.2f}%  {b['bucket_label']}"
        )
    lines += [
        f"#### 20cm 高振幅 · 14:50 {len(amp['hits'])} 只",
        f"前日 20cm 非一字涨停，核验 {coverage(amp)}。振幅大于 8%，涨跌幅高于 −5% 且不超过 +3%。",
    ]
    for row in amp["hits"][:3]:
        lines.append(
            f"- {stock(row)}  {row['price']:.2f} 元  {row['pct_chg']:+.2f}%  振幅 {row['amplitude_pct']:.2f}%"
        )
    lines.append(
        f"#### 涨停次日放量大阴线突破 · {breakout_label(yin)} {len(yin['breakouts'])} 只"
    )
    for row in yin["breakouts"][:3]:
        lines.append(
            f"- {stock(row)}  {_breakout_headline(row, yin)}  \n  {_yin_close_reference(row)}"
        )
    for tag, rows in combinations(reports, parent).items():
        if rows:
            lines.append(f"组合{tag} · " + "、".join(stock(r) for r in rows[:3]))
    if breakout_gap(yin):
        lines.append("组合② 未核全，部分突破日量能或涨停状态待核。")
    if any(r["status"] == "partial" for r in [parent, *reports.values()]):
        lines.append("部分样本未核全，仅列已核实的代表个股。")
    lines.append("> Tushare 日线与新浪分钟线 ｜ 历史样卡")
    return title, "\n\n".join(lines)
