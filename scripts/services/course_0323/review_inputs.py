"""从已确认的三项名单构造本地送审预览。保留全量原名单和分项缺口。"""

import hashlib
import math
from datetime import date, timedelta

from services.course_0811 import open_days
from services.course_model_scanner import _canonical_json_sha256
from services.ma_breakout import detectors
from services.shape_pilot import review
from services.shape_pilot.sources import require

from . import astra, long_rules, rules, sources
from . import weekly_rules as wr
from . import weekly_sources as ws

PREVIEW_VERSION = "0323-preview-v1"


def unavailable():
    return {
        "version": PREVIEW_VERSION,
        "model": review.MODEL,
        "status": "source_failed",
        "ready": None,
        "max_micro_usd": None,
        "reason": "送审前校验失败，保留原始筛选，本次不调用模型",
        "groups": {
            k: {"status": "missing_data", "source_status": "missing_data", "count": None, "ready": None}
            for k in astra.LENGTHS
        },
        "rows": [],
    }


def capture(conn, root, day, wave, receipts):
    """二波使用本次日线的单一60日窗口。逐日对齐原14日，避免收盘价或复权冲突。"""
    codes = (wave.get("changes") or {}).get("amount_above", {}).get("hits")
    if not codes:
        return
    wave["review_bars"] = {}
    try:
        days = open_days(conn, day, astra.DAYS)
        recent, meta = ws._frame(root, days, codes)
        prices = {}
        for d in days[-14:]:
            bars, r = sources.daily(root, d)
            require(r["sha256"] == receipts[d]["sha256"])
            prices[d] = {c: bars[c] for c in codes if c in bars}
        wave["review_source"] = meta
    except ws.BAD_INPUT:
        return
    for code in codes:
        try:
            require(all(code in prices[d] for d in days[-14:]))
            bars, _, _ = ws.join_rows(days, code, (recent, {}, days[0]), prices)
            require(detectors.is_ma_turning_up(bars)[0])
            wave["review_bars"][code] = bars
        except ws.BAD_INPUT:
            continue


def _choose(report, kind, part):
    day = report["date"]
    require(part["status"] in {"complete", "partial"})
    if kind == "weekly":
        require(part["date"] == day and part["phase"] == "final" and part["end"] == day)
        require(part["summary"]["evaluated"] > 0)
        hits = [x for x in part["stocks"] if (x.get("signal") or {}).get("status") == "double"]
        require(sorted(x["code"] for x in hits) == sorted(part["summary"]["double"]))
        anchor = day
    elif kind == "monthly":
        anchor = part["through"]
        prev = date.fromisoformat(day).replace(day=1) - timedelta(days=1)
        require(part["date"] == day and date.fromisoformat(anchor).isoformat()[:7] == prev.isoformat()[:7])
        hits = part["hits"]
    else:
        require(report["days"][0]["date"] == day and (part["scope"] == "frozen" or not report["live"]))
        codes = part["changes"]["amount_above"]["hits"]
        require(sorted(codes) == sorted(c for c, r in part["items"].items() if r["amount_above"] is True))
        hits = [part["items"][c] for c in codes]
        require([r["code"] for r in hits] == codes)
        anchor = day
    require(isinstance(hits, list) and len(hits) == report["summary"][kind])
    require(
        all(rules.CODE.fullmatch(x["code"]) for x in hits) and len({x["code"] for x in hits}) == len(hits)
    )
    return anchor, hits


def _bars(kind, part, hit, anchor):
    if kind == "weekly":
        x = hit["signal"]
        bars = x["weeks"]
        near, far = bars[-wr.NEAR - 1 : -1], bars[: -wr.NEAR - 1]
        require(
            max(b["high"] for b in near) == x["near_high"] and max(b["high"] for b in far) == x["far_high"]
        )
        require(len(wr._touches(far, x["far_high"])) >= 2 and all(b["close"] <= x["far_high"] for b in near))
        require(bars[-1]["close"] == x["close"] and x["close"] > max(x["near_high"], x["far_high"]))
    elif kind == "monthly":
        bars = hit["history"]
        result = long_rules.monthly(bars)
        require(result["hit"] and all(result[k] == hit[k] for k in result))
    else:
        bars = part["review_bars"][hit["code"]]
        require(hit["turn"] is True and hit["limit"] is False and detectors.is_ma_turning_up(bars)[0])
        require(all(b["ts_code"] == hit["code"] for b in bars))
        for k in ("vol", "amount"):
            require(
                all(
                    math.isclose(hit[k][key], v, rel_tol=1e-9, abs_tol=1e-7)
                    for key, v in rules._lines(bars[-14:], k).items()
                )
            )
        require(detectors.is_amount_breakout(bars, rules.WINDOWS)[0])
    require(bars[-1]["date" if kind == "monthly" else "trade_date"] == anchor)
    return bars


def preview(report):
    """只生成内存请求与可归档摘要。命中但缺证、未计算、已核无命中分别报告。"""
    rows, tasks, groups = [], [], {}
    for kind in astra.LENGTHS:
        part = (report["days"][0] if kind == "wave" else report).get(kind) or {}
        group = groups[kind] = {
            "source_status": part.get("status", "missing_data"),
            "status": "missing_data",
            "count": None,
            "ready": None,
        }
        if (
            kind == "weekly"
            and part.get("phase") == "preview"
            and part.get("status") in ("complete", "partial")
        ):
            group.update(status="preview")
            continue
        try:
            anchor, hits = _choose(report, kind, part)
        except ws.BAD_INPUT:
            continue
        group.update(anchor=anchor, count=len(hits), ready=0, status="ready" if hits else "empty")
        for hit in hits:
            row = {"kind": kind, "code": hit["code"], "name": hit.get("name") or "", "anchor": anchor}
            rows.append(row)
            try:
                bars = _bars(kind, part, hit, anchor)
                prompt, proof = astra.prepare(kind, bars)
            except (*ws.BAD_INPUT, ArithmeticError, StopIteration):
                group["status"] = "partial"
                row.update(status="missing_data", reason="连续量价、信号或关键位置未核准")
                continue
            row.update(
                status="not_run",
                reason="尚未调用",
                count=len(bars),
                evidence_sha256=_canonical_json_sha256(bars),
                input_sha256=hashlib.sha256(prompt.encode()).hexdigest(),
                max_micro_usd=review.reserve(prompt),
                proof_dates=proof["dates"],
            )
            group["ready"] += 1
            tasks.append((row, row, prompt, proof))
    return {
        "version": PREVIEW_VERSION,
        "model": review.MODEL,
        "groups": groups,
        "rows": rows,
        "ready": len(tasks),
        "max_micro_usd": sum(r.get("max_micro_usd", 0) for r in rows),
    }, tasks
