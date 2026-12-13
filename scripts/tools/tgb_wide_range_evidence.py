"""Human-readable evidence from the wide-range screen's archived values."""

import math
import re
from datetime import date, timedelta


def number(value):
    try:
        result = float(value)
    except (ValueError, TypeError, OverflowError):
        return None
    return result if math.isfinite(result) else None


def count(value):
    result = number(value)
    return int(result) if result is not None and result >= 0 and result.is_integer() else None


def repair_count(row, market):
    try:
        onset = date.fromisoformat(row.get("onset") or "")
    except (TypeError, ValueError):
        onset = None
    if row.get("left_censored") != "False" or onset is None or onset.isoformat() > market:
        return "起点待核"
    value = count(row.get("post_rebounds"))
    total = count(row.get("rebounds"))
    return value if value is not None and (total is None or value <= total) else "修复次数待核"


def repair_text(row, market):
    result = repair_count(row, market)
    if isinstance(result, int):
        return f"堆量后修复 {result} 次"
    if result == "修复次数待核":
        return "堆量后修复次数待核"
    total = count(row.get("rebounds"))
    window = "近20日修复次数待核" if total is None else f"近20日修复 {total} 次"
    return f"{window}，堆量起点待核"


# Thresholds here control display precision only. Admission uses the archived match.
METRICS = {
    "均振幅低于10%": ("amp5", "%", 10),
    "均量比低于1.5": ("volratio", "倍", 1.5),
    "持续放量天数不足": ("high_days", "日", 5),
    "修复不足2次": ("rebounds", "次", 2),
    "20日涨跌超出±20%": ("drift", "%", 20),
    "方向效率超过0.35": ("efficiency", "", 0.35),
    "收盘低于30日均线": ("ma30_gap", "%", 0),
    "收盘处于前15根范围外": ("inside", "", None),
}


def metric_value(row, field, suffix, threshold):
    if field == "inside":
        return {"True": "区间内", "False": "区间外"}.get(row.get(field))
    if field == "ma30_gap":
        close, ma = number(row.get("close_qfq")), number(row.get("ma30_qfq"))
        value = (close / ma - 1) * 100 if close and ma and min(close, ma) > 0 else None
    elif field in ("rebounds", "high_days"):
        n = count(row.get(field))
        return f"{n}{suffix}" if n is not None else None
    else:
        value = number(row.get(field))
    if value is None or not math.isfinite(value):
        return None
    boundary = -threshold if field == "drift" and value < 0 else threshold
    delta = value - boundary
    for places in (2, 4, 6):
        shown = f"{value:.{places}f}"
        if not delta or float(shown) != boundary:
            return shown + suffix
    return ("高于" if delta > 0 else "低于") + f"{boundary:g}{suffix}"


def transition(reason, before, after):
    metric = METRICS.get(reason)
    if not metric:
        return ""
    values = [metric_value(row, *metric) or "待核" for row in (before, after)]
    prefix = "距MA30 " if metric[0] == "ma30_gap" else ""
    return f"（{prefix}{values[0]} → {values[1]}）"


def open_dates(rows, market):
    """Walk consecutive civil dates backwards; a missing flag ends verified coverage."""
    flags = {}
    for row in rows:
        if row.get("exchange", "SSE") != "SSE":
            continue
        day = row.get("date")
        if not day or day > market:
            continue
        flag = row.get("is_open")
        flags[day] = flag if day not in flags and flag in ("0", "1") else None
    day = date.fromisoformat(market)
    days = []
    if flags.get(market) != "1":
        return days
    while flags.get(day.isoformat()) in ("0", "1"):
        if flags[day.isoformat()] == "1":
            days.append(day.isoformat())
        day -= timedelta(days=1)
    return days


def attendance(codes, days, observations):
    result = {}
    for code in codes:
        recent = [observations.get(d) for d in days[:5]]
        observed = [row for row in recent if row is not None]
        hits = sum(code in row for row in observed)
        streak, exact = 0, False
        for day in days:
            stocks = observations.get(day)
            if stocks is None:
                break
            if code not in stocks:
                exact = True
                break
            streak += 1
        if not days:
            result[code] = "连续入选待核 · 近5日入选待核"
            continue
        consecutive = f"连续入选{'' if exact else '至少'}{streak}日"
        frequency = f"近5日入选{hits}日" if len(observed) == 5 else f"近5日已核{len(observed)}日，其中入选{hits}日"
        result[code] = f"{consecutive} · {frequency}"
    return result


def local_report(original, current, market, durations, additions, exits, previous, *, comparison_missing=False,
                 historical_gaps=(), review=""):
    """Update the two dated report tables by their headings, retaining other evidence."""
    by_name = {}
    ambiguous = set()
    for row in current.values():
        if row["name"] in by_name:
            ambiguous.add(row["name"])
        by_name[row["name"]] = row
    begin, end = "<!-- wide-range-evidence -->", "<!-- /wide-range-evidence -->"
    if begin in original:
        start, rest = original.split(begin, 1)
        _, following = rest.split(end, 1)
        original = start.rstrip() + "\n" + following.lstrip("\n")
    result, primary, detail, rendered = [], {}, {}, set()
    for line in original.splitlines():
        if line.startswith("|"):
            cells = line.strip("|").split("|")
            if cells[0] == "股票":
                primary, detail = {}, {}
                if "堆量起点后修复" in cells or "修复记录" in cells:
                    i = cells.index("堆量起点后修复") if "堆量起点后修复" in cells else cells.index("修复记录")
                    cells[i] = "修复记录"
                    primary = {"repair": i, "age": "入选天数" in cells}
                    if not primary["age"]:
                        cells.append("入选天数")
                elif "起点代理" in cells and ("起点后近20日修复" in cells or "修复证据" in cells):
                    i = cells.index("起点后近20日修复") if "起点后近20日修复" in cells else cells.index("修复证据")
                    cells[i] = "修复证据"
                    detail = {v: j for j, v in enumerate(cells)}
            elif primary:
                if cells[0].startswith("-"):
                    if not primary["age"]:
                        cells.append("---")
                else:
                    code = cells[0].rsplit(" ", 1)[-1]
                    row = current.get(code)
                    if row:
                        cells[primary["repair"]] = repair_text(row, market)
                        if primary["age"]:
                            cells[-1] = durations[code]
                        else:
                            cells.append(durations[code])
                        rendered.add(code)
            elif detail and not cells[0].startswith("-"):
                name = cells[0]
                row = by_name.get(name)
                if row:
                    uncertain = name in ambiguous or repair_count(row, market) == "起点待核"
                    cells[detail["修复证据"]] = "同名，见代码明细" if name in ambiguous else repair_text(row, market)
                    if uncertain:
                        for title in ("起点代理", "低于成本代理收盘天数", "当前相对代理"):
                            if title in detail:
                                cells[detail[title]] = "待核"
            line = "|" + "|".join(cells) + "|"
        else:
            primary, detail = {}, {}
            if line.startswith("[判断] ") and "：" in line:
                name = line[5:].split("：", 1)[0]
                row = by_name.get(name)
                if row and (name in ambiguous or repair_count(row, market) == "起点待核"):
                    label = "同名，见代码明细" if name in ambiguous else repair_text(row, market)
                    note = line.split("：", 1)[1]
                    corrected = re.sub(r"起点左截断，时序未确认|起点及其后修复未确认", label, note)
                    corrected = re.sub(r"当前相对成本代理[+-]?[0-9.]+%(?:，起点后[0-9.]+个收盘日低于代理)?",
                                       "起点对应的成本代理待核", corrected)
                    if corrected != note:
                        if label not in corrected:
                            corrected = label + "。" + corrected
                        line = f"[判断] {name}，{corrected}"
        result.append(line)
    result += ["", begin, "## 候选变动依据", "", "指标按两期行情从前到后排列。"]
    for code, row in current.items():
        if code not in rendered:
            result.append(f"- {row['name']}（{code}） · {repair_text(row, market)} · {durations[code]}")
    result += [f"- 新增 {current[c]['name']}（{c}） · 上期未入选，{why}" for c, why in additions.items()]
    result += [f"- 退出 {previous[c]['name']}（{c}） · {why}" for c, why in exits.items()]
    if comparison_missing:
        result.append("同口径比较基线待核。本期新增、退出未计算。")
    elif not additions and not exits:
        result.append("两期名单相同。")
    if historical_gaps:
        sources = "、".join(sorted(historical_gaps))
        result.append(f"上期附件 {sources} 校验失败，涉及的历史指标待核。")
    if review:
        result.extend(["", review, ""])
    return "\n".join(result + [end, ""]).rstrip() + "\n"
