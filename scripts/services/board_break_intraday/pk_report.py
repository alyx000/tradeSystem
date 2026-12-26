"""尾盘及次日复核的逐股观察、PK 名次和逐场理由。"""

from collections import Counter
from html import escape

from services.board_break import turnover
from . import astra_duels
from .pk import POLICY, POLICY_FIVE_MINUTES
from .windows import WINDOWS


def _cell(value):
    return escape(" ".join(str(value).splitlines()), quote=False).replace("|", "／")


def _observation(candidate, verdicts):
    verdict = verdicts.get(candidate["code"], {})
    assessment = candidate.get("status") or verdict.get("assessment", "数值初筛")
    reason = candidate.get("reason") or verdict.get("reason", "尚未完成模型判断")
    if candidate.get('turnover'):
        reason = turnover.label(candidate['turnover']) + '。' + reason
    return _cell(assessment), _cell(reason)


def _observations_table(candidates, verdicts):
    lines = ["", "|代码|名称|状态|截止涨幅%|依据／排除原因|", "|---|---|---|---:|---|"]
    for row in candidates:
        assessment, reason = _observation(row, verdicts)
        lines.append(f'|{_cell(row["code"])}|{_cell(row["name"])}|{assessment}|'
                     f'{_cell(row.get("pct_chg", "—"))}|{reason}|')
    return lines


def _standings(rows, candidates, verdicts):
    rank_counts = Counter(row["rank"] for row in rows)
    lines = ["", "|PK 名次|名称（代码）|胜／负|为什么排在这里|截止涨幅%|观察判断及依据|",
             "|---:|---|---:|---|---:|---|"]
    for row in rows:
        candidate = candidates[row["code"]]
        assessment, reason = _observation(candidate, verdicts)
        rank = row["rank"]
        label = f"{'并列' if rank_counts[rank] > 1 else ''}第{rank}名"
        lines.append(f'|{label}|{_cell(candidate["name"])}（{_cell(row["code"])}）|'
                     f'{row["wins"]}／{row["losses"]}|{_cell(row["reason"])}|'
                     f'{_cell(candidate.get("pct_chg", "—"))}|{assessment}：{reason}|')
    return lines


def _match_details(matches, candidates):
    if not matches:
        return []
    lines = ["", f"<details><summary>逐场 PK 胜负与依据（{len(matches)} 场）</summary>", "",
             "|交手双方|胜出|比较依据|", "|---|---|---|"]
    for match in matches:
        a, b = match["a"], match["b"]
        left = f'{_cell(candidates[a]["name"])}（{_cell(a)}）'
        right = f'{_cell(candidates[b]["name"])}（{_cell(b)}）'
        winner = _cell(candidates[match["winner"]]["name"])
        lines.append(f'|{left} / {right}|{winner}|{_cell(match["reason"])}|')
    return lines + ["", "</details>"]


def _percent(value):
    return f"{value:.2f}%" if isinstance(value, (int, float)) else "未计算"


def _sector_summary(pk):
    sector = pk["evidence"].get("sector", {})
    if not sector:
        return []
    stamp = sector.get("captured_at")
    if not stamp:
        return ["行业快照未取得。"+_cell(sector.get("reason") or "缺少可核验的采样时点")+"。"]
    return [f"行业快照采于 {_cell(stamp)}，口径为{_cell(sector['basis'])}；"
            f"采样范围内有效行情 {sector['valid']}/{sector['expected']} 只。行业统计逐只剔除候选自身。"]


def _window_table(pk):
    evidence = pk["evidence"]
    by_code = evidence.get("sector", {}).get("by_code", {})
    cards = {r["code"]: r for r in evidence["candidates"]}
    setup = WINDOWS[evidence["stage"]]
    lines = ["", "### 行业、承接与走势", "",
             f"|候选|行业（有效同行数）|行业中位涨跌|同行上涨占比|均价线上方分钟额占比|上涨分钟额占比|{setup.trend_label}涨跌|距窗口高点|最后{setup.recent_minutes}分钟|",
             "|---|---|---:|---:|---:|---:|---:|---:|---:|"]
    for row in pk["rows"]:
        code = row["code"]
        card = cards[code]
        industry = by_code.get(code, {})
        label = _cell(industry.get("industry") or "未核验")
        n = industry.get("peer_count")
        if n is not None:
            label += f"（{n}）"
        sector_values = []
        for point, low, high in (("median_pct", "median_lower", "median_upper"),
                                 ("up_pct", "up_pct_lower", "up_pct_upper")):
            if industry.get("status") == "bounded":
                sector_values.append(f"{_percent(industry.get(low))} 至 {_percent(industry.get(high))}")
            else:
                sector_values.append(_percent(industry.get(point)))
        metrics = [_percent(card.get(key)) for key in ("above_vwap_amount_pct", "upbar_amount_pct",
                   "trend_window_pct", "trend_from_high_pct", setup.recent_key)]
        lines.append("|" + "|".join([_cell(row["name"]), label, *sector_values, *metrics]) + "|")
    lines += ["", "承接从 09:32 累计，以可比分钟成交额为分母。按每分钟收盘相对累计成交均价、"
              "相对上一有成交分钟收盘的位置归类，可用于比较价格与成交额的配合。"]
    return lines


def render_rows(result):
    """返回 Markdown 行，沿用同批的观察判断和 PK 已核验名次。"""
    candidates = {row["code"]: row for row in result["candidates"]}
    remaining = result["excluded"] + result["unverified"]
    response = turnover.effective_response(result, result['evaluation'].get('response')) or {}
    verdicts = {row['code']: row for row in response.get('candidates', [])}
    pk = result.get("pk")
    if pk is None:
        return _observations_table([*candidates.values(), *remaining], verdicts)

    stage = "09:40 开盘复核" if result["stage"] == "open-review" else WINDOWS[result["stage"]].title
    matches = [match for match in pk.get("matches", []) if match["state"] == "valid"]
    lines = ["", f"## {stage} PK 排名 [判断]", ""]
    ranking = pk.get("ranking_model")
    if ranking and pk.get("policy") == astra_duels.POLICY and not ranking['batches']:
        if pk["status"] == "complete":
            lines.append("全部对局由行业双项判胜，未调用个股 PK 模型。")
    elif ranking:
        label = "核验通过" if ranking["status"] == "complete" else "未通过核验"
        lines.append(f'排名模型 {ranking["model"]}（{label}）。')
    current = pk.get("policy") in {POLICY, POLICY_FIVE_MINUTES, *astra_duels.POLICIES.values()}
    if current:
        lines.extend(_sector_summary(pk))
    if pk["status"] == "complete":
        rows = pk["rows"]
        lines.append(f'{len(rows)} 只数值候选，已完成 {len(matches)} 场交手。'
                     '按总胜场排名，同胜场比较组内交手胜场，仍相同则并列。')
        lines.extend(_standings(rows, candidates, verdicts))
        if current and len(rows) > 1:
            if pk["policy"] == astra_duels.POLICY:
                counts = Counter(m["decision"] for m in matches)
                lines += ["", f"行业双项判胜 {counts['sector_dominance']} 场。"
                              f"Astra 按个股走势判胜 {counts['走势']} 场，按承接判胜 {counts['承接']} 场。"]
            elif pk["policy"] == astra_duels.LEGACY_POLICY:
                counts = Counter(m["decision"] for m in matches)
                lines += ["", "Astra 逐场主要依据为" + "、".join(f"{k} {n} 场" for k, n in counts.items()) + "。"]
            else:
                methods = Counter(m["method"] for m in matches)
                lines += ["", f"行业双项同向裁决 {methods['sector']} 场，分时承接与走势裁决 {methods['intraday']} 场。"
                              "个股相对昨收涨幅仅供参考。"]
            lines.extend(_window_table(pk))
    elif pk["status"] == "not_needed":
        lines.append("本次无数值候选。")
    else:
        reason = pk.get("reason") or "PK 未完成"
        total = pk.get("total")
        count = f' 已完成 {len(matches)}/{total} 场交手。' if total is not None else ""
        lines.append(f"排名未计算。{_cell(reason)}。{count}")
        if candidates:
            lines += ["", "### 数值候选"]
            lines.extend(_observations_table(candidates.values(), verdicts))
    lines.extend(_match_details(matches, candidates))
    if remaining:
        lines += ["", "### 排除及未核验对象"]
        lines.extend(_observations_table(remaining, verdicts))
    return lines
