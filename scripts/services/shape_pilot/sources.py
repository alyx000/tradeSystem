"""读取已封存的名单和价格。原报告、筛选状态和推送均不写入。"""

from __future__ import annotations

import csv
import hashlib
import io
import json
import math
import re
import sqlite3
from functools import lru_cache
from pathlib import Path

from services.emotion_leader.metrics import infer_wave_evidence
from services.emotion_leader.suspensions import load_suspensions
from tools import tgb_wide_range_notify as wide
from tools.tgb_wide_range_archive import checked_artifact, checked_bytes, read_receipt
from tools.tgb_wide_range_evidence import repair_count
from tools.volume_buildup import final_cohorts as cohorts
from tools.volume_buildup_recent import b_structure, shape_a
from utils.qfq import OHLC_PRICE_KEYS, apply_qfq

ADDITIONAL = {"string_yang": "串阳首阴", "board_break": "断板反包观察", "ma_pullback": "均线突破后首次回踩"}
GROUPS = {"wave": "二波候选", "range": "宽幅震荡", "volume": "堆量与缩量", **ADDITIONAL}
LABELS = {
    "wave": "单波转二波候选",
    "range": "宽幅震荡初筛",
    "A": "持续堆量",
    "B": "涨停后缩量",
    **ADDITIONAL,
}
VALID = ("complete", "partial")


def group_for(kind):
    return "volume" if kind in ("A", "B") else kind


def at_least(value, level):
    """只吸收前复权和均值计算的浮点误差，不按展示小数位比较。"""
    return value >= level or math.isclose(value, level, rel_tol=0, abs_tol=1e-9)


def require(ok):
    if not ok:
        raise ValueError("归档内容不符")


def coverage(batch, rows_verified):
    states = [item["status"] for item in batch["sources"].values()]
    if states and all(s == "missing_data" for s in states):
        return "missing_data"
    if not any(s in VALID for s in states):
        return "source_failed"
    return "complete" if rows_verified and all(s == "complete" for s in states) else "partial"


def by_code(rows):
    result = {}
    for row in rows:
        code = row["code"]
        require(re.fullmatch(r"[0-9]{6}\.(SH|SZ|BJ)", code) and code not in result)
        result[code] = row
    return result


def group(statuses, rows, hashes, unknown=0, **extra):
    require(all(s in VALID for s in statuses))
    for row in rows:
        require(isinstance(row.get("name"), str) and row["name"].strip())
        require(re.fullmatch(r"\d{4}-\d{2}-\d{2}", row["anchor"]))
        if row["kind"] == "B":
            require(re.fullmatch(r"\d{4}-\d{2}-\d{2}", row["limit"]))
        if "close" in row:
            require(type(row["close"]) in (int, float) and math.isfinite(row["close"]) and row["close"] > 0)
    return dict(
        status="partial" if unknown or "partial" in statuses else "complete",
        rows=rows,
        selected=len(rows),
        unknown=unknown,
        sha256=hashes,
        **extra,
    )


def waves(root, day, previous):
    def read(d):
        raw = (root / "emotion-leader" / (d + ".json")).read_bytes()
        data = json.loads(raw)
        status = "complete" if data["status"] == "ok" else data["status"]
        require(data["date"] == d and status in VALID and data["lookback_days"] == 90)
        return by_code(data["active"]), status, hashlib.sha256(raw).hexdigest()

    def fresh(row, d):
        return (
            row.get("metric_status") == "ok"
            and row.get("metric_as_of") == d
            and row.get("wave_source") == "mechanical_judgment"
        )

    current, status, digest = read(day)
    before, old_status, old_digest = read(previous)
    rows = []
    unknown = 0
    for code, row in sorted(current.items()):
        if row.get("tracking_group") != "current" or row.get("wave_label") != "二波候选":
            continue
        old = before.get(code, {})
        card = row.get("wave_evidence") or {}
        peak = (card.get("facts") or {}).get("peak_date")
        if (
            not fresh(row, day)
            or not fresh(old, previous)
            or not row.get("launch_date")
            or old.get("launch_date") != row["launch_date"]
            or card.get("date") != day
            or not peak
            or not row.get("current_close_qfq")
            or old.get("wave_label") not in ("单波", "二波候选", "二波", "多波")
        ):
            unknown += 1
        elif old["wave_label"] == "单波":
            rows.append(
                {
                    "kind": "wave",
                    "code": code,
                    "name": row["name"],
                    "anchor": peak,
                    "launch": row["launch_date"],
                    "close": row["current_close_qfq"],
                }
            )
    return group([status, old_status], rows, [digest, old_digest], unknown)


class _RangeGap(ValueError):
    """仅保留白名单诊断，不包含上游异常原文。"""


def _range_receipt(run):
    receipt = read_receipt(run)
    if receipt.get("status") == "source_failed":
        if receipt.get("error") == "duplicate_or_missing_ts_code_pagination_rejected":
            raise _RangeGap("宽幅震荡分页代码重复或缺失")
        raise _RangeGap("宽幅震荡上游采集失败")
    return receipt


def ranges(root, day, previous):
    folder = root / "tgb-wide-range"
    run = wide.run_archive(folder, day)
    receipt = _range_receipt(run)
    require(
        receipt["run_date"] == receipt["market_date"] == day
        and receipt["comparison_baseline_market"] == previous
    )
    # 交易日前夜可能复用上个开放日。只采用回执绑定的那一版。
    base_day = receipt["comparison_baseline_run"]
    require(previous <= base_day < day and re.fullmatch(r"\d{4}-\d{2}-\d{2}", base_day))
    archive = Path(receipt.get("comparison_baseline_archive", base_day))
    runs = (folder / "runs").resolve()
    base = (runs / archive).resolve()
    require(
        archive.parts
        and archive.parts[0] == base_day
        and ".." not in archive.parts
        and base.is_relative_to(runs / base_day)
    )
    old = _range_receipt(base)
    require(old["run_date"] == base_day and old["market_date"] == previous)
    require(receipt["screen_rules"] == old["screen_rules"] == "ma30_v1")
    current = wide.read_candidates(run, require_ma30=True)
    before = wide.read_candidates(base, require_ma30=True)
    by_code(current.values())
    by_code(before.values())
    added = current.keys() - before.keys()
    changes = by_code(csv.DictReader(io.StringIO(checked_artifact(run, "evidence-state-changes.csv"))))
    require(
        len(current) == int(receipt["candidates"])
        and len(before) == int(old["candidates"])
        and len(added) == int(receipt["candidates_added"])
        and len(changes) == int(receipt["evidence_state_changes"])
        and changes.keys() <= (current.keys() & before.keys())
        and all(r["current"] and r["previous"] and r["current"] != r["previous"] for r in changes.values())
    )
    rows = []
    unknown = 0
    for code in sorted(added | changes.keys()):
        row = current[code]
        count = repair_count(row, day)
        if not isinstance(count, int):
            unknown += 1
        elif count >= 2:
            rows.append(
                {
                    "kind": "range",
                    "name": row["name"],
                    "code": code,
                    "anchor": row["onset"],
                    "repairs": count,
                    "close": float(row["close_qfq"]),
                    "ma30": float(row["ma30_qfq"]),
                    "change": "新增" if code in added else "证据变化",
                }
            )
    hashes = [hashlib.sha256((f / "SHA256SUMS").read_bytes()).hexdigest() for f in (run, base)]
    return group([receipt["status"], old["status"]], rows, hashes, unknown, _run=run)


def volumes(root, day, previous):
    def read(d):
        run = root / "volume-buildup" / "runs" / d
        bindings = {}
        path = cohorts.archived_recent(run, bindings)
        report, _ = cohorts.verified_recent(run, path, bindings)
        by_code(report["rows"])
        by_code(report["current_rule_exclusions"])
        return cohorts.snapshot(report), report, path.stem

    current, now, digest = read(day)
    before, old, old_digest = read(previous)
    diff = cohorts.changes(before, current)["stages"]
    rows = []
    for kind, change in diff.items():
        for code in change["new"]:
            event = current["signals"][kind][code]
            require(event["code"] == code and event["stage"] == kind and event["occurrence_date"] == day)
            rows.append(
                {
                    "kind": kind,
                    "code": code,
                    "name": event["name"],
                    "branch": event.get("third_bar"),
                    "anchor": event["start_date"],
                    "limit": event.get("limit_date"),
                }
            )
    path = root / "volume-buildup" / "runs" / day / "cache/daily.pkl"
    return group(
        [now["status"], old["status"]],
        rows,
        [digest, old_digest],
        sum(len(item["entry_unknown"]) for item in diff.values()),
        _path=path,
        _hash=now["sources"][str(path)],
    )


def valid_bars(records, code, dates):
    require(dates and len(records) == len(dates) and dates == sorted(set(dates)))
    for bar, d in zip(records, dates):
        require(bar["ts_code"] == code and bar["trade_date"] == d)
        for k in (*OHLC_PRICE_KEYS, "vol", "adj_factor"):
            n = bar[k]
            require(type(n) in (int, float) and math.isfinite(n) and n > 0)
        require(
            bar["low"] <= min(bar["open"], bar["close"]) <= max(bar["open"], bar["close"]) <= bar["high"]
        )
    adjusted = apply_qfq(records, records, keys=OHLC_PRICE_KEYS)
    require(adjusted and all(min(b[k] for k in OHLC_PRICE_KEYS) > 0 for b in adjusted))
    return adjusted


def quote_groups(meta, codes, dates):
    """仅反序列化来自本机固定归档且摘要相符的字节，绝不按源文件里的任意路径加载。"""
    import pandas as pd

    if "_run" in meta:
        raw = checked_bytes(meta["_run"], "daily.pkl")
    else:
        raw = meta["_path"].read_bytes()
        require(hashlib.sha256(raw).hexdigest() == meta["_hash"])
    meta["_quotes_sha256"] = hashlib.sha256(raw).hexdigest()
    frame = pd.read_pickle(io.BytesIO(raw))
    require(frame.trade_date.max() == dates[-1])
    sub = frame.loc[frame.ts_code.isin(codes) & (frame.trade_date >= dates[0])]
    require(set(sub.trade_date) <= set(dates))
    return {key: rows.sort_values("trade_date").to_dict("records") for key, rows in sub.groupby("ts_code")}


def check_range(row, bars):
    """复算原口径中堆量起点后互不重叠的修复。"""
    close = bars[-1]["close"]
    prior = bars[-16:-1]
    require(min(b["low"] for b in prior) <= close <= max(b["high"] for b in prior))
    require(math.isclose(math.fsum(b["close"] for b in bars[-30:]) / 30, row["ma30"], rel_tol=1e-10))
    i = len(bars) - 20
    count = 0
    while i < len(bars) - 1:
        baseline = bars[i - 1]["close"]
        if (bars[i]["close"] / baseline - 1) * 100 <= -3:
            for j in range(i + 1, min(i + 4, len(bars))):
                if bars[j]["close"] >= baseline:
                    count += int(bars[i]["trade_date"] >= row["anchor"])
                    i = j
                    break
        i += 1
    require(count == row["repairs"] and count >= 2)


def attach(row, raw, dates, conn=None, load=None):
    n = 100 if row["kind"] in ("wave", "range") else 60
    require(len(dates) >= n)
    window = dates[-n:]
    records = [b for b in raw if b["trade_date"] >= window[0]]
    missing = set(window) - {b["trade_date"] for b in records}
    if missing:
        row["missing_dates"] = sorted(missing)
        protected = 2
        if row["kind"] == "board_break":
            protected = max(21, row["height"] + (3 if row["repeat"] else 1))
        require(
            conn is not None
            and (n == 100 or row["kind"] == "board_break")
            and len(missing) <= n // 5
            and not missing.intersection(window[-protected:])
        )
        evidence = {d: load_suspensions(conn, d).get(row["code"]) for d in sorted(missing)}
        row["suspensions"] = [item for item in evidence.values() if item]
        row["missing_dates"] = [d for d, item in evidence.items() if not item]
        require(not row["missing_dates"])
        del row["missing_dates"]
    use = [d for d in window if d not in missing]
    bars = valid_bars(records, row["code"], use)
    for bar in bars:
        bar["offset"] = window.index(bar["trade_date"]) + 1 - n
    require(row["anchor"] in use[:-1])
    if "close" in row:
        require(math.isclose(row["close"], bars[-1]["close"], abs_tol=0.000051))
    if row["kind"] == "wave":
        life = bars[use.index(row["launch"]) :]
        require(
            infer_wave_evidence(life)["wave_label"] == "二波候选"
            and infer_wave_evidence(life[:-1])["wave_label"] == "单波"
            and max(life[:-1], key=lambda b: (b["high"], b["trade_date"]))["trade_date"] == row["anchor"]
        )
    elif row["kind"] == "range":
        check_range(row, bars)
    elif row["kind"] == "A":
        event = shape_a(records)
        require(event and row["anchor"] == event["start_date"] and row["branch"] == event["third_bar"])
    elif row["kind"] == "B":
        require(row["limit"] in use[-6:-1])
        start, limit = use.index(row["anchor"]), use.index(row["limit"])
        require(2 <= limit - start <= 5 and bars[-1]["close"] < bars[limit]["close"])
        event = {"start_date": row["anchor"], "limit_date": row["limit"]}
        require(b_structure(event, records, use, use[-1])["status"] == "未跌破原结构低点")
        post = bars[limit + 1 :]
        ceiling = 0.7 * math.fsum(b["vol"] for b in bars[start : limit + 1]) / (limit + 1 - start)
        require(max(bars[-1]["vol"], math.fsum(b["vol"] for b in post) / len(post)) <= ceiling + 1e-9)
    elif row["kind"] in ADDITIONAL:
        from services.shape_pilot import additional

        additional.verify(row, records, bars, use, conn, load)
        if "_exclude" in row:
            return
    else:
        raise ValueError("未知组别")
    row["_bars"] = bars


def collect(root, dates, conn=None):
    """候选和行情分层核对。缺一组保留其他组，空名单与缺来源分列。"""
    from services.shape_pilot import additional

    @lru_cache(maxsize=32)
    def limits(d):
        return additional.pk_context._archive(conn, d)

    day, previous = dates[-1], dates[-2]
    results, groups, quotes = {}, {}, {}
    readers = {
        "wave": lambda: waves(root, day, previous),
        "range": lambda: ranges(root, day, previous),
        "volume": lambda: volumes(root, day, previous),
        "string_yang": lambda: additional.strings(root, dates),
        "board_break": lambda: additional.breaks(root, dates),
        "ma_pullback": lambda: additional.pullbacks(root, dates),
    }
    for key, reader in readers.items():
        try:
            groups[key] = reader()
        except _RangeGap as exc:
            results[key] = {"status": "source_failed", "reason": str(exc)}
        except FileNotFoundError:
            results[key] = {"status": "missing_data", "reason": "缺所需开放日归档"}
        except (
            OSError,
            ValueError,
            TypeError,
            KeyError,
            IndexError,
            AttributeError,
            csv.Error,
            ArithmeticError,
        ):
            results[key] = {"status": "source_failed", "reason": "候选或基线校验失败"}
    from services.selection_risk import SelectionRisk
    for meta in groups.values():
        risk = SelectionRisk(day)
        meta["rows"] = risk.keep(meta["rows"])
        meta["selected"] = len(meta["rows"])
        meta["selection_risk"] = risk.audit
    providers = {k: groups[k] for k in ("range", "volume") if k in groups}
    extra_codes = {r["code"] for k in ADDITIONAL for r in groups.get(k, {}).get("rows", [])}
    if extra_codes and "range" not in providers:
        # 上一日未采用同版宽幅规则时，差分不可用。新增三组仍可独立核验当日封存行情。
        try:
            run = wide.run_archive(root / "tgb-wide-range", day)
            receipt = read_receipt(run)
            require(receipt["run_date"] == receipt["market_date"] == day and receipt["status"] in VALID)
            providers["range_daily"] = {"_run": run}
        except (OSError, ValueError, KeyError, TypeError, IndexError):
            pass  # 无可信行情时保留逐股缺口，不改原组状态。
    for key, provider in providers.items():
        codes = extra_codes
        if key != "range_daily":
            codes = extra_codes | {
                r["code"] for k in (key, "wave") for r in groups.get(k, {}).get("rows", [])
            }
        if codes:
            try:
                quotes[key] = quote_groups(provider, codes, dates[-100:])
            except Exception:  # noqa: BLE001 -- pandas 的反序列化异常不应中断其他独立来源。
                quotes[key] = {}
    rows = []
    for key, meta in groups.items():
        batch = meta.pop("rows")
        results[key] = {k: v for k, v in meta.items() if not k.startswith("_")}
        for row in batch:
            sources = (key,) if key in ("range", "volume") else ("range", "volume")
            if key in ADDITIONAL:
                sources = tuple(providers)
            gaps = {}
            suspensions = {}
            for origin in sources:
                raw = quotes.get(origin, {}).get(row["code"])
                if not raw:
                    continue
                candidate = row.copy()
                try:
                    attach(candidate, raw, dates, conn, limits)
                except (
                    ValueError,
                    KeyError,
                    TypeError,
                    ArithmeticError,
                    IndexError,
                    AttributeError,
                    sqlite3.Error,
                ):
                    gaps[origin] = candidate.get("missing_dates", [])
                    suspensions[origin] = candidate.get("suspensions", [])
                    continue
                row.update(candidate, quote_source=origin)
                if key in ADDITIONAL:
                    row["quote_sha256"] = providers[origin].get("_quotes_sha256")
                break
            else:
                row.update(status="missing_data", reason="日线不完整、复权或锚点核对失败")
                if gaps:
                    first = next(iter(gaps))
                    row.update(missing_dates=gaps[first], suspensions=suspensions[first])
                results[key]["status"] = "partial"
            if gaps:
                row["failed_quote_sources"] = gaps
            if "_exclude" in row:
                filtered = results[key]["filtered"]
                reason = row["_exclude"]
                filtered[reason] = filtered.get(reason, 0) + 1
                results[key]["selected"] -= 1
            else:
                rows.append(row)
    return {"date": day, "previous": previous, "sources": results, "rows": rows}
