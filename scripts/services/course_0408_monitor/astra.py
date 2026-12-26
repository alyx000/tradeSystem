"""四项盲审。模型只收到固定问题、批内序号与局部相对证据。"""

import hashlib
import json
import math
from statistics import fmean

from services.course_0408 import require
from services.course_0408_observe import SLOTS
from services.shape_pilot import review

from .observe import _points

REASONS = {
    "weak": {
        "成立": ["竞价递升且开盘后保持强度", "开盘修复且两次复核有承接"],
        "存疑": ["虚拟撮合与开盘后表现不一致", "量价证据不足以确认持续转强"],
        "不成立": ["两次复核均回落到开盘价以下", "分歧后未形成连续修复"],
    },
    "volume": {
        "成立": ["量能扩张且收盘重心跟随", "量能再度增强且回撤有限"],
        "存疑": ["增量集中在末日", "量增与价格重心存在分歧"],
        "不成立": ["放量回落且收在日内下半区", "量能未得到价格配合"],
    },
    "string": {
        "成立": ["首阴回撤有限且串阳重心保持", "回调后仍在前段区间上半部"],
        "存疑": ["首阴承接尚不清晰", "连阳结构的价格重心不够稳定"],
        "不成立": ["首阴收盘跌破首阳开盘", "首阴明显回吐前段涨幅"],
    },
    "mainline": {
        "成立": ["涨停扩散且活跃资金参与", "不同涨幅限制的强势股同时出现且有容量支撑"],
        "存疑": ["强度与集中度存在分歧", "活跃度尚难确认持续扩散"],
        "不成立": ["涨停扩散有限且成交前列占比低", "强度过于局部"],
    },
}
TASKS = {
    "weak": "复核放量分歧后是否出现弱转强。q依次为四个竞价观测点的[相对昨收价格,未匹配量除以已匹配量的千分比]。"
    "p为昨日开盘、今日实际开盘、开盘后5分钟及10分钟价格，昨收为10000。v为竞价量相对过去五次均量的千分比。"
    "后三个竞价点严格递升才可称递升。两次复核均高于开盘才可判成立。witness填四个观测点中价格最高的序号。",
    "volume": "复核5/13均量线交叉或缩量再放量后的量价配合。re表示再放量子型。判断价格重心能否证实量能变化。"
    "witness填含末日在内成交量最大的序号。",
    "string": "复核一串阳线后首次收阴的结构。b从第一根阳线到首阴。判断承接和回撤程度。"
    "witness填阳线段盘中最高价所在序号，排除最后一根阴线。",
    "mainline": "复核题材当日强度。m依次为成分数、核实涨停数、其中约10%和20%涨停数、容量股数、成交前30中的席位数、"
    "题材涨跌基点。综合扩散比例、不同涨幅限制和容量，不能仅凭家数预测持续性。witness填约10%和20%两项家数之和。",
}


def _num(x, positive=False):
    require(type(x) in (float, int) and math.isfinite(x) and (not positive or x > 0), "非法数值")
    return x


def _scaled(values, base, scale=10000):
    """只在相对量价会抹平原本不同的值时细化精度。"""
    raw = [_num(v, True) for v in values]
    for precision in (0, 2, 4, 6):
        relative = [v / _num(base, True) * scale for v in raw]
        scaled = [round(v, precision) if precision else round(v) for v in relative]
        if len(set(scaled)) == len(set(raw)) and min(scaled) > 0:
            return scaled
    raise ValueError("相对值无法保持原序列")


def _checked(kind, seed, rows, replay):
    """新建允许的数值字段，禁止在传入字典上做删字段式脱敏。"""
    excluded = set()
    yes, no = REASONS[kind]["成立"], REASONS[kind]["不成立"]
    if kind == "weak":
        row = rows[seed["code"]]
        points = _points(row, replay)
        ref = _num(row["reference"], True)
        opening = _num(row["opening"], True)
        require(
            set(points) == set(SLOTS)
            and abs(ref - _num(seed["close"], True)) < 0.005
            and abs(_num(row["trade"]["price"], True) - opening) < 0.005
            and _num(row["trade"]["lots"], True) > 0
            and (replay or row["live"]["listed"] is True),
            "四槽、成交或参考价无法核对",
        )
        q = []
        raw = [points[s]["price"] for s in SLOTS]
        prices = _scaled(raw, ref)
        for slot, price in zip(SLOTS, prices, strict=True):
            item = points[slot]
            matched = _num(item["matched"])
            require(item["time"][:5] == slot and matched >= 0, "时点或手数不符")
            q.append(
                [
                    price,
                    round(_num(item["unmatched"]) / matched * 1000) if matched else None,
                ]
            )
        p = _scaled(
            [seed["open"], opening, row["intraday"]["price_0935"], row["intraday"]["price_0940"]], ref
        )
        multiple = row["ratios"]["vs_five"]
        v = None if multiple is None else round(_num(multiple, True) * 1000)
        if not q[1][0] < q[2][0] < q[3][0]:
            excluded.add(yes[0])
        if p[1] < p[0]:
            excluded.add(yes[1])
        if min(p[2:]) <= p[1]:
            excluded.update(yes)
        if max(p[2:]) >= p[1]:
            excluded.add(no[0])
        witness = _latest([[p] for p in raw], 0)
        require(witness == _latest(q, 0), "竞价极值位置不符")
        return {"q": q, "p": p, "v": v}, witness, excluded
    if kind in ("volume", "string"):
        count = _num(seed["length"]) + 1 if kind == "string" else 16 if seed.get("reexpand") else 14
        require(type(count) is int and 6 <= count <= 60 and len(seed["series"]) >= count, "日线数量异常")
        bars = seed["series"][-count:]
        ref = bars[-1][3]
        mean = fmean(_num(b[4], True) for b in bars[:-1])
        prices = _scaled([p for b in bars for p in b[:4]], ref)
        volume = _scaled([b[4] for b in bars], mean, 1000)
        data = [prices[4 * i : 4 * i + 4] + [v] for i, v in enumerate(volume)]
        if kind == "volume":
            subtype = seed.get("reexpand", False)
            require(subtype is None or type(subtype) is bool, "子型身份不符")
            if not subtype:
                excluded.add(yes[1])
            if data[-1][3] * 2 > sum(data[-1][1:3]) or data[-1][3] >= data[-1][0]:
                excluded.add(no[0])
            witness = _latest(bars, 4)
            require(witness == _latest(data, 4), "量能极值位置不符")
            return {"b": data, "re": int(subtype) if subtype is not None else None}, witness, excluded
        if data[-1][3] >= data[0][0]:
            excluded.add(no[0])
        if data[-1][3] * 2 < min(b[2] for b in data[:-1]) + max(b[1] for b in data[:-1]):
            excluded.add(yes[1])
        witness = _latest(bars[:-1], 1)
        require(witness == _latest(data[:-1], 1), "串阳极值位置不符")
        return {"b": data}, witness, excluded
    require(not seed["uncertain"], "题材涨停计数有冲突")
    m = [
        seed["members"],
        len(seed["limits"]),
        seed["n10"],
        seed["n20"],
        len(seed["capacity"]),
        seed["top_count"],
    ]
    require(
        all(type(n) is int and 0 <= n <= 10000 for n in m)
        and m[0] > 0
        and m[1] <= m[0]
        and m[2] + m[3] <= m[1]
        and m[4] <= m[1]
        and m[5] <= 30,
        "题材计数无效",
    )
    if not all(m[2:5]):
        excluded.add(yes[1])
    if not m[1] or (not m[4] and not m[5]):
        excluded.add(yes[0])
    if m[1] >= 10 and m[5] >= 5:
        excluded.add(no[0])
    return {"m": m + [round(_num(seed["change_pct"]) * 100)]}, m[2] + m[3], excluded


def _latest(values, field):
    return 1 + max(range(len(values)), key=lambda i: (values[i][field], i))


def prepare(plan, kind, rows, *, replay, cap):
    candidates = plan["models"][kind]
    if kind == "mainline":
        ordered = sorted(candidates, key=lambda s: (s["rank"], s["code"]))
    else:
        ordered = sorted(candidates, key=lambda s: (-plan["catalog"][s["code"]]["amount"], s["code"]))
    require(len({s["code"] for s in ordered}) == len(ordered) and 1 <= cap <= 10, "重复对象或异常上限")
    ids = []
    expected = []
    numbers = []
    eligible = 0
    for seed in ordered:
        try:
            obj, witness, excluded = _checked(kind, seed, rows, replay)
        except (KeyError, TypeError, ValueError, IndexError, ArithmeticError, AttributeError):
            continue
        eligible += 1
        if len(ids) >= cap:
            continue
        i = len(ids) + 1
        ids.append({"id": i, "code": seed["code"], "name": seed["name"], "excluded": sorted(excluded)})
        expected.append(witness)
        numbers.append(dict(id=i, **obj))
    row = {
        "kind": kind,
        "items": ids,
        "total": len(candidates),
        "eligible": eligible,
        "selected": len(ids),
        "opinions": [],
        "status": "not_run",
        "reason": "尚未调用",
    }
    if not ids:
        if candidates:
            row.update(status="missing_data", reason="无充分匿名证据")
        else:
            row.update(reason="无可核对象")
        return row, None, []
    body = json.dumps(numbers, allow_nan=False, separators=(",", ":"))
    task = TASKS[kind]
    if kind == "weak" and not replay:
        task += (
            "该题内q和p序号都从1起。若最高价相等，选择最靠后的点，例如第3点与第4点同为最高则witness填4。"
            "开盘修复要求今日开盘p[2]不低于昨日开盘p[1]。竞价递升要求第2、3、4点价格依次严格增大，相等不算。"
            "判成立还须同时满足p[3]和p[4]都高于p[2]。两条成立理由都不满足时，在存疑和不成立中据实选择。"
        )
    if kind in ("volume", "string"):
        task += "b按由早及晚排列，每项为[开,高,低,收,量]，末收为10000，末日前均量为1000。"
    prompt = (
        "仅按提供的匿名证据独立判断，不预测、不作交易建议。"
        + task
        + "序号从1开始，并列选最后一个。null表示缺失。每个id只给一项，严格按以下对应关系选择verdict和reason，理由逐字复制。"
        + json.dumps(REASONS[kind], ensure_ascii=False, separators=(",", ":"))
        + '。只输出一个JSON对象，格式为{"items":[{"id":整数,"verdict":"判断","reason":"理由","witness":整数}]}。样本\n'
        + body
    )
    row["input_sha256"] = hashlib.sha256(prompt.encode()).hexdigest()
    return row, prompt, expected


def parse(row, text, expected):
    obj = json.loads(text, object_pairs_hook=review._unique)
    require(type(obj) is dict and set(obj) == {"items"} and type(obj["items"]) is list, "响应字段异常")
    seen = set()
    kept = []
    issues = {}
    for item in obj["items"]:
        require(
            isinstance(item, dict)
            and type(item.get("id")) is int
            and 1 <= item["id"] <= len(expected)
            and item["id"] not in seen,
            "响应编号错误",
        )
        seen.add(item["id"])
        i = item["id"] - 1
        if set(item) != {"id", "verdict", "reason", "witness"} or type(item["verdict"]) is not str:
            issues[i + 1] = "响应字段不合规"
        elif type(item["witness"]) is not int or item["witness"] != expected[i]:
            issues[i + 1] = "证据值与原序列不符"
        elif item["reason"] not in REASONS[row["kind"]].get(item["verdict"], ()):
            issues[i + 1] = "理由不在给定选项"
        elif item["reason"] in row["items"][i]["excluded"]:
            issues[i + 1] = "理由与量价冲突"
        else:
            kept.append(item)
    for idx in set(range(1, len(expected) + 1)) - seen:
        issues[idx] = "缺少该编号"
    status = "complete" if not issues else "partial" if kept else "source_failed"
    return {
        "status": status,
        "opinions": sorted(kept, key=lambda s: s["id"]),
        "rejected": [{"id": k, "issue": v} for k, v in sorted(issues.items())],
        "reason": "回包已核" if not issues else "、".join(sorted(set(issues.values()))),
    }


def checked(row, text, expected):
    try:
        return parse(row, text, expected)
    except (ValueError, KeyError, TypeError, RecursionError):
        return {"status": "source_failed", "reason": "响应格式或编号不符", "opinions": []}
