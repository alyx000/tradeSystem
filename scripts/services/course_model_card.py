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


SLOT_NAMES = {"0935": "早盘复核", "1400": "午后复核", "1450": "尾盘扫描", "2015": "盘后扫描"}
MODEL_NAMES = {
    "macd-cyq": "MACD＋筹码涨停",
    "macd-cyq-intraday": "前日涨停池 · 盘中状态",
    "yin-break": "涨停次日放量大阴线突破",
    "amp-20cm": "20cm 高振幅",
}


def _coverage(report):
    summary = report.get("summary", {})
    total = summary.get("candidate_count")
    done = summary.get("evaluated_count")
    return f"核验 {done}/{total}" if total and done is not None else ""


def _prior_coverage(parent, prev):
    if parent and parent.get("trade_date") == prev and (coverage := _coverage(parent)):
        return f"{prev} {coverage}"
    return f"基准日 {prev}"


def _headline(reports):
    """按已确认的结果计数。缺口、空名单与取数失败分开。"""
    facts = []
    for key, r in reports.items():
        if r["status"] == "source_failed":
            continue
        if key == "yin-break":
            if r.get("breakouts"):
                label = "收盘突破" if r.get("mode") == "post" else "盘中突破"
                facts.append(f"{label} {len(r['breakouts'])} 只")
            if r.get("variants"):
                facts.append(f"反包 {len(r['variants'])} 只")
            watch = sum(bool(x.get("prev_was_one_word")) for x in r.get("new_entries", []))
            if watch:
                facts.append(f"反包观察 {watch} 只")
        elif key == "macd-cyq-intraday":
            if r.get("items"):
                facts.append(f"前日池复核 {len(r['items'])} 只")
        elif key == "macd-cyq" and r.get("hits"):
            label = "MACD 双突破" if r.get("params", {}).get("first_wave") else "MACD＋筹码"
            facts.append(f"{label} {len(r['hits'])} 只")
    return " · ".join(facts)


def _row_text(row, detail, reference):
    heading = "**" + stock(row) + "**"
    if "cyq" in row and row.get("close") is not None:
        heading += f" · 收盘 {row['close']:.2f} 元"
    elif (reference is _yin_reference or "bucket_label" in row) and row.get("price") is not None:
        heading += f" · 现价 {row['price']:.2f} 元"
    parts = [heading]
    if detail:
        parts.append(detail(row))
    if row.get("comparison_gap"):
        parts.append("前日涨停价与今日行情昨收不可比")
    if reference:
        parts.append(reference(row).replace("  \n  ", "  \n"))
    # 先列事实，再单独一行给出已归档的模型意见。
    facts = shape_review.detail({k: v for k, v in row.items() if k != "review"}, compact=True)
    if facts:
        if "prior_high_cross_count" in row:
            facts = facts.split("｜", 1)[0]
            if row["prior_high_cross_count"]:
                facts += f"｜此前 {row['prior_high_cross_count']} 日盘中越线、收盘未过"
        parts.append(facts)
    if opinion := shape_review.label(row):
        parts.append(opinion)
    return "  \n".join(parts)


def _gap_notes(report):
    s = report.get("summary", {})
    notes = []
    for key, label in (("insufficient", "样本不足"), ("errors", "取数异常"), ("stale_or_missing", "行情缺失或过期")):
        rows = report.get(key) or []
        if not rows:
            continue
        names = []
        for row in rows[:3]:
            if not isinstance(row, dict) or not re.fullmatch(r"[0-9]{6}\.(SZ|SH|BJ)", str(row.get("ts_code", ""))):
                continue
            name = stock(row).strip()
            if key == "insufficient" and row.get("missing_open_dates"):
                name += f" 缺 {len(row['missing_open_dates'])} 根日线"
            names.append(name)
        count = f"共 {len(rows)} 只" if len(rows) > len(names) else ""
        notes.append(" · ".join(x for x in (label, "、".join(names), count) if x))
    if s.get("stale_or_missing_count") and not report.get("stale_or_missing"):
        notes.append(f"行情缺失或过期 {s['stale_or_missing_count']} 只")
    if s.get("source_error_count"):
        if any(isinstance(item, (list, tuple)) and len(item) >= 2 and item[0] == report.get("trade_date")
               and item[1] == "adj_factor" for item in (report.get("history_audit") or {}).get("failures", [])):
            notes.append("当日复权因子未核实，无法确认突破和回踩")
        notes.append(f"来源缺口 {s['source_error_count']} 项")
    return notes


def render(day, slot, reports, parent=None, *, sample=False, replay_section=False):
    clock = f"{slot[:2]}:{slot[2:]}"
    title = ("【历史回放】" if sample else "") + f"涨停形态扫描 · {day} {clock}"
    lines = ["### " + title]
    if replay_section:
        lines = [f"### {clock} · 历史回放"]
    elif sample:
        lines.append("历史样卡 · 截至 14:50，每只核验 230 根分钟线。本次仅回放 20cm 高振幅。")
    else:
        lines = [f"### {clock} {SLOT_NAMES[slot]}", f"{day} · 涨停形态扫描" + (" · 未收盘" if slot != "2015" else "")]
    if parent and parent.get("origin") == "initial_rebuild":
        lines.append(f"首次启用 · {parent['trade_date']} 基准按原始口径重算，{_coverage(parent)}")
    combos = combinations(reports, parent)
    for key, report in reports.items():
        if report["status"] != "source_failed":
            continue
        reason = "行情或基础数据缺失"
        if report.get("gap") == "历史池或行情超时":
            reason = "历史池或行情超时"
        elif key == "macd-cyq-intraday":
            reason = "前日候选池或当日行情未核实"
        lines.append(f"**{MODEL_NAMES[key]} · 未核实**  \n{reason}，本次无法判断。")
    if headline := _headline(reports):
        lines.append(f"**{headline}**")

    def group(label, rows, detail=None, reference=None):
        if not rows:
            return
        if label:
            lines.append("**" + label + "**")
        lines.extend(_row_text(r, detail, reference) for r in rows[:6])
        if len(rows) > 6:
            lines.append(f"另 {len(rows) - 6} 只见本地报告")

    for model, report in reports.items():
        if report["status"] == "source_failed":
            continue
        partial = report["status"] == "partial"
        summary = report.get("summary", {})
        header = [MODEL_NAMES[model]]
        if model == "amp-20cm" and report["hits"]:
            header.append(f"命中 {len(report['hits'])} 只")
        if coverage := _coverage(report):
            header.append(coverage)
        if partial:
            header.append("未核全")
        lines.append("#### " + " · ".join(header))
        notes = _gap_notes(report)
        if model == "amp-20cm":
            def amp_line(r):
                line = f"{r['pct_chg']:+.2f}%｜{r['price']:.2f} 元｜振幅 {r['amplitude_pct']:.2f}%"
                if sample:
                    line += f"  \n昨收 {r['pre_close']:.2f}，区间 {r['low']:.2f}–{r['high']:.2f}"
                return line

            group("", report["hits"], amp_line)
            if not report["hits"]:
                excluded = len((report.get("selection_risk") or {}).get("excluded") or {})
                if partial:
                    lines.append("高振幅筛选未核全")
                elif not summary.get("candidate_count") and excluded:
                    lines.append(f"风险过滤 {excluded} 只，筛选后无候选。")
                elif not summary.get("candidate_count"):
                    lines.append("筛选后无候选。")
                else:
                    lines.append("已核验，暂无符合条件的股票。")
            prev = report["prev_trade_date"]
            if not sample:
                if "①" not in combos:
                    notes.append("组合① 未计算，缺可用的前日 MACD＋筹码涨停归档")
                else:
                    uncertain = partial or parent["status"] == "partial"
                    names = "、".join(stock(r) for r in combos["①"][:6])
                    if len(combos["①"]) > 6:
                        names += f" 等 {len(combos['①'])} 只"
                    outcome = names or ("未核全" if uncertain else "无")
                    lines.append(f"**组合① · {outcome}**  \n条件为前日 MACD＋筹码达标，今日涨跌幅在 ±3% 内。")
                    if parent["status"] == "partial":
                        notes.append(f"前日池仅覆盖部分股票 · {_prior_coverage(parent, prev)}")
            notes.append(f"{prev} 非一字涨停，今日振幅 >8%，涨跌幅 >−5% 且 ≤+3%。")
        elif model == "macd-cyq":
            group("", report["hits"], lambda r: (
                f"{board_count(r.get('limit_times'))}｜筹码获利 {r['cyq']['profit_ratio_pct']:.1f}%"
            ))
            if not report["hits"]:
                lines.append("已核验样本无命中，仍有缺口。" if partial and summary.get("evaluated_count")
                             else "名单未核全" if partial else "暂无符合条件的股票。")
            if report.get("params", {}).get("first_wave"):
                notes.append("收盘突破前 60 日最高价，DIF 零上创 60 日新高。前 20 根日 K 两项均未突破。")
        elif model == "macd-cyq-intraday":
            prev = report["prev_trade_date"]
            excluded = len((report.get("selection_risk") or {}).get("excluded") or {})
            group("", report["items"], lambda r: (
                f"前日 {board_count(r.get('prev_limit_times'))}｜{r['pct_chg']:+.2f}%｜{r['bucket_label']}"
            ))
            if excluded:
                notes.append(f"今日风险过滤 {excluded} 只")
            if not report["items"]:
                if summary.get("candidate_count"):
                    lines.append("跟踪标的未取得有效行情。")
                elif excluded:
                    lines.append("今日过滤后没有可跟踪标的。")
                elif summary.get("prev_pool_partial"):
                    lines.append("前日已核验的股票中，没有可跟踪标的。")
                elif not partial:
                    lines.append("本次没有可跟踪标的。")
            gaps = sum(bool(r.get("comparison_gap")) for r in report["items"])
            if gaps and len(report["items"]) > 6:
                notes.append(f"共 {gaps} 只昨收不可比")
            coverage = _prior_coverage(parent, prev)
            if summary.get("prev_pool_partial") and report["items"]:
                coverage += " · 前日池未核全"
            notes.append(coverage)
        else:
            post = report.get("mode") == "post"
            group(breakout_label(report), report["breakouts"],
                  lambda row: _breakout_headline(row, report), _yin_close_reference if post else _yin_reference)
            group("一字板后反包形态", report["variants"], lambda r: f"{r['pct_chg']:+.2f}%")
            if "②" in combos:
                group("组合② · 缩量涨停突破后回踩十字星", combos["②"], lambda r: "突破日 " + r["breakout_date"])
                if not combos["②"]:
                    notes.append("组合② 回踩十字星 · " + ("未核全" if partial or breakout_gap(report) else "无"))
                elif breakout_gap(report):
                    notes.append("组合② 未核全，部分突破日量能或涨停状态待核")
                group("次日反包观察 · 前日一字涨停，今日收大阴线",
                      [r for r in report["new_entries"] if r["prev_was_one_word"]],
                      lambda r: f"今日大阴线高点 {r['yin_high']:.2f} 元")
            if not report["breakouts"] and not report["variants"]:
                if not partial:
                    lines.append("未发现符合条件的突破或反包。")
                elif not notes:
                    lines.append("数据不足，无法判断突破或反包。")
            if post and "active_pool_count" in summary and "new_entry_count" in summary:
                pool, added = summary["active_pool_count"], summary["new_entry_count"]
                pool_text = "观察池待核" if partial and not pool else f"观察池 {pool} 只"
                added_text = "今日新增待核" if partial and not added else f"今日新增 {added} 只"
                prefix = "仅列已核实部分 · " if partial and (pool or added) else ""
                notes.append(f"{prefix}{pool_text} · {added_text}")
        review = report.get("astra") or {}
        if review.get("candidates"):
            if review["confirmed"] == review["candidates"] == review["completed"]:
                notes.append(f"[判断] GPT-6.3 Astra 复核通过 {review['confirmed']}/{review['candidates']} 只")
            else:
                notes.append(shape_review.summary(report))
        if notes:
            lines.append("> " + "  \n> ".join(notes))
    if not replay_section:
        lines.append("> 数据源 · Tushare" + ("、新浪" if slot != "2015" else "") + " ｜ 仅作形态记录")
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
