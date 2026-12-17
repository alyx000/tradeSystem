"""课程三模式。只读正式批次，不读样卡、复盘、预演或事后重建的名单。"""

from __future__ import annotations

import json
import math
import re
from collections import Counter
from datetime import timedelta
from functools import partial

from services.course_model_scanner import _SLOT_BUCKET_ORDER, _canonical_json_sha256
from utils.course_models import evaluate_20cm_amplitude, is_20cm_code

from ..data.calendar import local, stamp
from .post_sources import Archive, Item
from .scanners import recorded, require

MACD = {
    "first_wave": {"prior_days": 20, "close_above_high_days": 60},
    "dif_lookback": 60,
    "ma_windows": [5, 10, 20],
    "min_profit_ratio": 95.0,
    "max_conc_70": 25.0,
    "require_dense": False,
    "lookback_calendar_days": 210,
    "turnover_mode": "free",
    "decay": 1.0,
    "max_limit_times": None,
}
YIN = {
    "first_close_only": True,
    "watch_days": 40,
    "min_limit_times": 1,
    "max_limit_times": 3,
    "max_mv_billion": 200,
    "min_vol_ratio": 2,
    "min_body_pct": 3,
    "min_break_pct": 5,
}
AMP = {
    "mode": "live",
    "min_amplitude": 8.0,
    "max_drop": 5.0,
    "max_gain": 3.0,
    "exclude_limit_up": True,
}
SLOTS = ("0935", "1400")
ROOT = "course-models"
MODELS = (
    (
        "course-macd-cyq",
        "课程一 · MACD 与筹码涨停",
        "macd-cyq",
        "hits",
        "hit_count",
        ("2015",),
    ),
    (
        "course-macd-next",
        "课程一 · 次日状态全样本",
        "macd-cyq-intraday",
        "items",
        "evaluated_count",
        SLOTS,
    ),
    (
        "course-amp-20cm",
        "课程二 · 20cm 尾盘高振幅",
        "amp-20cm",
        "hits",
        "hit_count",
        ("1450",),
    ),
    (
        "course-yin-break",
        "涨停次日放量大阴线突破 · 收盘首次突破最高价",
        "yin-break",
        "breakouts",
        "breakout_count",
        ("2015",),
    ),
    (
        "course-yin-live",
        "涨停次日放量大阴线突破 · 盘中突破最高价（待收盘确认）",
        "yin-break",
        "breakouts",
        "breakout_count",
        SLOTS,
    ),
    (
        "course-yin-variant",
        "涨停次日放量大阴线突破 · 次日反包",
        "yin-break",
        "variants",
        "variant_hit_count",
        (*SLOTS, "2015"),
    ),
    (
        "course-yin-doji",
        "涨停次日放量大阴线突破 · 突破后缩量十字星",
        "yin-break",
        "pullback_dojis",
        "pullback_doji_count",
        ("2015",),
    ),
)
BUCKETS = {
    "sealed_limit_up": "触及涨停",
    "above_open": "未破开盘",
    "reclaimed_open": "收复开盘",
    "below_open_ok": "开盘下方",
    "broken_3pct": "早盘破线",
    "intact_afternoon": "午后未破线",
    "recovered_from_dip": "午后收回",
    "still_broken": "午后仍破线",
}


def _envelope(m, path, day, model):
    raw, at = recorded(m, path, day, after="09:30")
    env = json.loads(raw)
    doc = env["report"]
    require(
        env["trade_date"] == day
        and env["model"] == model
        and env["schema"] == "course-model-archive-v1"
        and env.get("slot") == doc.get("slot")
        and _canonical_json_sha256(doc) == env["content_sha256"]
        and isinstance(env["input_by"], str)
        and env["input_by"].strip()
        and stamp(doc["generated_at"]) <= stamp(env["archived_at"]) <= at,
        "课程单模归档身份或摘要错误",
    )
    return doc, at, env["content_sha256"]


def _parent(m, day, scan, doc):
    prev = m.shift(day, -1)
    require(
        prev
        and doc["prev_trade_date"] == prev
        and doc["prev_pool_source"] == "archived:" + prev,
        "缺严格上一开放日父池",
    )
    path = m.base / ROOT / "scheduled/close/first-wave-v2/macd-cyq" / (prev + ".json")
    parent, at, sha = _envelope(m, path, prev, "macd-cyq")
    require(
        sha == scan.get("parent_sha256")
        and parent["trade_date"] == prev
        and parent["model"] == "macd-cyq"
        and parent["schema"] == "course-model-macd-cyq-v1"
        and parent["params"] == MACD
        and not parent.get("factor_verifications")
        and not parent.get("origin")
        and parent["status"] in ("complete", "partial", "empty")
        and local(prev, "15:00") <= stamp(parent["generated_at"]) <= at
        and parent["summary"]["hit_count"] == len(parent["hits"]),
        "父池摘要、版本或时间不符",
    )
    for r in parent["hits"]:
        bar = m.daily(prev, r["ts_code"])
        require(
            all(
                r["conditions"][k] is True
                for k in ("first_wave", "ma_aligned", "cyq_passed")
            )
            and bar
            and bar.available.date().isoformat() == prev
            and math.isclose(bar.close, float(r["close"]), abs_tol=0.005),
            "父池命中或收盘价格不符",
        )
    codes = {r["ts_code"] for r in parent["hits"]}
    children = doc["items"] + doc["stale_or_missing"]
    s = doc["summary"]
    require(
        len(children) == len(codes) == len(parent["hits"]) == s["candidate_count"]
        and {r["ts_code"] for r in children} == codes
        and s["stale_or_missing_count"] == len(doc["stale_or_missing"])
        and s["prev_pool_partial"] is (parent["status"] == "partial")
        and set(s["bucket_counts"]) <= set(_SLOT_BUCKET_ORDER[doc["slot"]])
        and all(type(n) is int and n >= 0 for n in s["bucket_counts"].values())
        and Counter(r["bucket"] for r in doc["items"]) == Counter(s["bucket_counts"]),
        "次日状态与父池缺少逐股对应",
    )


def _read(m, day, stage, *, model, group, count, title):
    slot = stage.rsplit("-", 1)[-1]
    scheduled = m.base / ROOT / "scheduled/runs" / day / slot
    path = scheduled / "scan.json"
    start = local(day, slot[:2] + ":" + slot[2:])
    live = slot != "2015"
    scan = {}
    if path.is_file():
        raw, at = recorded(m, path, day, after="09:30")
        scan = json.loads(raw)
        card, card_time = recorded(m, scheduled / "card.md", day, after="09:30")
        at = max(at, card_time)
        require(
            scan["sample"] is False
            and scan["day"] == day
            and scan["slot"] == slot
            and scan["input_by"]
            and scan["card"] == card.decode()
            and scan["status"] in ("partial", "complete")
            and scan["models"][model] == scan["reports"][model]["status"]
            and start <= at < start + timedelta(minutes=15 if live else 120),
            "课程时槽、原始卡片或批次不匹配",
        )
        doc = scan["reports"][model]
        prefix = "reports/" + model
    else:
        if live or (model == "macd-cyq-intraday"):
            return None
        path = m.base / ROOT / model / (day + ".json")
        if not path.is_file():
            return None
        doc, at, _ = _envelope(m, path, day, model)
        prefix = "report"
        start = local(day, "15:00")
    require(
        doc["status"] in ("complete", "partial", "empty")
        and doc["model"] == model
        and doc["schema"] == f"course-model-{model}-v1"
        and doc["trade_date"] == day
        and not doc.get("origin")
        and not doc.get("factor_verifications"),
        "拒绝重建、事后复核或无效课程批次",
    )
    gen = stamp(doc["generated_at"])
    require(start <= gen <= at)
    rows = doc[group]
    s = doc["summary"]
    require(
        isinstance(rows, list)
        and type(s[count]) is int
        and len(rows) == s[count]
        and (not rows or doc["status"] != "empty"),
        "课程命中计数与明细不符",
    )
    params = doc["params"]
    if model == "macd-cyq":
        require(params == MACD and not doc.get("mode"))
    else:
        mode = "live" if live else "post"
        require(doc["mode"] == params["mode"] == mode)
        if model == "amp-20cm":
            require(params == AMP and doc["prev_trade_date"] == m.shift(day, -1))
        elif model == "macd-cyq-intraday":
            require(
                doc["slot"] == params["slot"] == slot
                and params["auto_scan_prev"] is False
                and params["stop_drop_pct"] == 3
                and (
                    not rows
                    or doc["time_basis"] == "live_minute"
                    and doc["observed_slot"] == slot
                )
            )
            _parent(m, day, scan, doc)
        else:
            require(params == {"mode": mode, **YIN}, "大阴线观察窗或首次突破规则已变化")
    if group == "hits":
        require(len(rows) <= s["evaluated_count"] <= s["candidate_count"])
    selected = []
    for i, r in enumerate(rows):
        code = r["ts_code"]
        reason = title
        if live:
            require(
                type(r["price"]) in (int, float) and 0 < r["price"] < math.inf,
                "盘中命中缺有效报价",
            )
            q = r["quote_time"]
            require(
                re.fullmatch(r"\d\d:\d\d:\d\d", q)
                and start <= local(day, q) < start + timedelta(minutes=1)
                and local(day, q) <= gen,
                "盘中证据不在指定分钟",
            )
        else:
            bar = m.daily(day, code)
            price = r["price"] if group == "variants" else r["close"]
            require(
                bar and math.isclose(float(price), bar.close, abs_tol=0.005),
                "命中价格与同日原始价不符",
            )
        if model == "macd-cyq":
            require(
                all(
                    r["conditions"][k] is True
                    for k in ("first_wave", "ma_aligned", "cyq_passed")
                )
            )
        elif model == "macd-cyq-intraday":
            require(r["slot"] == slot and r["state"] == "ok" and float(r["price"]) > 0)
            reason = BUCKETS[r["bucket"]]
        elif model == "amp-20cm":
            require(
                is_20cm_code(code)
                and r["hit_limit_up"] is False
                and all(r[k] is True for k in ("drop_ok", "amp_ok", "gain_ok"))
                and evaluate_20cm_amplitude(r, max_gain=3.0)["passed"] is True
            )
        else:
            require(
                r["signal_date"] == day
                and r["yin_date"] < day
                and r["passed"] is True
                and r["state"] == "ok"
            )
            if group == "breakouts":
                require(r["first_close_confirmed"] is (None if live else True))
            if group == "variants":
                require(r["yin_date"] == m.shift(day, -1))
            if group == "pullback_dojis":
                require(r["yin_date"] < r["breakout_date"] < day)
        selected.append(Item(code, r["name"], reason, f"{prefix}/{group}/{i}"))
    # 定时 scan.json 未逐项签名。名单核对成功也不据此证明整个候选宇宙完整。
    status = "partial" if scan or doc["status"] == "partial" else "complete"
    details = {
        "source_at": gen.isoformat(),
        "source_status": doc["status"],
        "source_gaps": ["独立卡片不含全量候选签名"] if scan else [],
    }
    return path, Archive(
        "archived_course",
        model + "-v1/" + group,
        status,
        max(at, local(day, "15:00")),
        selected,
        details,
    )


def entries():
    for name, title, model, group, count, slots in MODELS:
        stages = tuple(name.removeprefix("course-") + "-" + s for s in slots)
        yield (
            name,
            title,
            ROOT,
            stages,
            partial(_read, model=model, group=group, count=count, title=title),
        )
