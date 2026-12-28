#!/usr/bin/env python3
"""只读采集助手：短线复盘（post）、次日盘前预案（pre）与午间复盘（midday），支持指定任意交易日。

严格只读：不写入 SQLite 业务表，不修改任何历史报告，不发送钉钉推送，不暴露 TZZB 原始账户标识。
运行入口（仓库根目录）：
  scripts/project-python .agents/skills/review-and-plan/scripts/collect_review_plan.py post --date YYYY-MM-DD
  scripts/project-python .agents/skills/review-and-plan/scripts/collect_review_plan.py pre --date YYYY-MM-DD
  scripts/project-python .agents/skills/review-and-plan/scripts/collect_review_plan.py midday --date YYYY-MM-DD [--at-time 11:30]
"""
from __future__ import annotations

import argparse
import csv
import hashlib
import io
import json
import os
import re
import sqlite3
import sys
from contextlib import closing, redirect_stdout
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import pandas as pd

REPO_ROOT = Path(__file__).resolve().parents[4]
SCRIPTS_DIR = REPO_ROOT / "scripts"
DB_PATH = REPO_ROOT / "data" / "trade.db"
_SHANGHAI = ZoneInfo("Asia/Shanghai")


def _load_env() -> None:
    env_path = SCRIPTS_DIR / ".env"
    if not env_path.exists():
        return
    for raw in env_path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        os.environ.setdefault(k.strip(), v.strip().strip('"').strip("'"))


def _init_tushare():
    _load_env()
    if str(SCRIPTS_DIR) not in sys.path:
        sys.path.insert(0, str(SCRIPTS_DIR))
    from providers.tushare_provider import TushareProvider

    tp = TushareProvider()
    if not tp.initialize():
        raise RuntimeError(f"TushareProvider 初始化失败: {getattr(tp, '_initialization_error', 'unknown')}")
    return tp.pro


def _init_tdx():
    if str(SCRIPTS_DIR) not in sys.path:
        sys.path.insert(0, str(SCRIPTS_DIR))
    from providers.tdx_provider import TdxProvider

    tp = TdxProvider()
    if not tp.initialize():
        return None
    return tp


def _ymd_to_iso(ymd: str) -> str:
    ymd = ymd.replace("-", "")
    return f"{ymd[:4]}-{ymd[4:6]}-{ymd[6:8]}"


def _iso_to_ymd(iso: str) -> str:
    return iso.replace("-", "")


def _get_open_days(pro, start_ymd: str, end_ymd: str) -> list[str]:
    cal = pro.trade_cal(exchange="SSE", start_date=start_ymd, end_date=end_ymd)
    return sorted(cal[cal["is_open"] == 1]["cal_date"].tolist())


def _board_bucket(ts_code: str) -> str:
    if ts_code.endswith(".BJ"):
        return "30cm"
    if ts_code.startswith("30") or ts_code.startswith("688"):
        return "20cm"
    return "10cm"


def _get_deviation_bench(ts_code: str) -> str | None:
    if ts_code.startswith("688"):
        return "000688.SH"
    if ts_code.startswith("30"):
        return "399102.SZ"
    if ts_code.endswith(".SH"):
        return "000001.SH"
    if ts_code.endswith(".SZ"):
        return "399107.SZ"
    return None


def _parse_codes_from_handwritten(prev_iso: str) -> tuple[list[str], list[str]]:
    """从严格上一开放日已归档手动复盘中自动提取跨日情绪核心（旧称 L1）与当日最票（旧称 L2）代码。"""
    p = REPO_ROOT / "data" / "handwritten-review" / prev_iso / "supplement.md"
    if not p.exists():
        return [], []
    txt = p.read_text(encoding="utf-8")
    code_re = re.compile(r"`(\d{6}\.(?:SH|SZ|BJ))`")

    def _extract_section(start_markers: list[str], next_markers: list[str]) -> list[str]:
        idx = -1
        matched_len = 0
        for sm in start_markers:
            pos = txt.find(sm)
            if pos != -1:
                idx = pos
                matched_len = len(sm)
                break
        if idx == -1:
            return []
        end = len(txt)
        for nm in next_markers:
            nidx = txt.find(nm, idx + matched_len)
            if nidx != -1 and nidx < end:
                end = nidx
        seen: list[str] = []
        for c in code_re.findall(txt[idx:end]):
            if c not in seen:
                seen.append(c)
        return seen

    l1 = _extract_section(["#### 3）跨日情绪核心", "#### 3）情绪核心"], ["#### 4）", "## "])
    l2 = _extract_section(["#### 12）当日最票", "#### 12）最（L2", "#### 12）最"], ["**完美交易**", "## 次日具体条件"])
    return l1, l2


def _parse_pk_codes(report_iso: str) -> list[tuple[str, str, str]]:
    """读取 board-break/<date>.md 的 PK 排名表（只读）。"""
    p = REPO_ROOT / "data" / "reports" / "board-break" / f"{report_iso}.md"
    if not p.exists():
        return []
    rows: list[tuple[str, str, str]] = []
    in_table = False
    for line in p.read_text(encoding="utf-8").splitlines():
        if line.startswith("## 候选清单"):
            in_table = True
            continue
        if in_table and line.startswith("## "):
            break
        if in_table and line.startswith("|") and not line.startswith("| ---") and not line.startswith("| 代码"):
            parts = [x.strip() for x in line.strip("|").split("|")]
            if len(parts) >= 8 and re.fullmatch(r"\d{6}", parts[0]):
                c = parts[0]
                ts_code = f"{c}.SH" if c.startswith(("6", "9")) else f"{c}.SZ"
                rows.append((ts_code, parts[1], f"{parts[7]} | {parts[3]} | close={parts[4]} | 6%={parts[5]} | {parts[6]} | score={parts[8] if len(parts)>8 else ''}"))
    return rows


def _print_kaipanla_etf_and_alerts(td_iso: str, m_map=None, u_set: set[str] | None = None) -> dict[str, tuple[str, str]]:
    kpl_dir = REPO_ROOT / "data" / "reports" / "kaipanla-daily" / td_iso
    kpl_next: dict[str, tuple[str, str]] = {}
    if not kpl_dir.exists():
        print(f"  [missing_data] 未找到 {kpl_dir}")
        return kpl_next

    for fname, title in [("etf-flows.csv", "开盘啦 ETF 方向汇总"), ("etf-trends.csv", "开盘啦 ETF 连续动向榜")]:
        fp = kpl_dir / fname
        print(f"\n--- {title} ({fname}) ---")
        if fp.exists():
            print(fp.read_text(encoding="utf-8").strip())
        else:
            print("  [missing_data]")

    afp = kpl_dir / "market-alerts.csv"
    print("\n--- 开盘啦 异动与重点监控 (market-alerts.csv) ---")
    if not afp.exists():
        print("  [missing_data]")
        return kpl_next

    next_rows, today_rows, active_mon, hist_mon = [], [], [], []
    with afp.open("r", encoding="utf-8-sig") as f:
        for row in csv.DictReader(f):
            sec = row.get("section", "")
            code6 = (row.get("code") or "").strip()
            if sec in ("次日测算", "热门股偏离值", "当日异动") and code6 and row.get("next_space"):
                if code6 not in kpl_next:
                    kpl_next[code6] = (row["next_space"], row.get("next_rule", ""))
            if sec == "次日测算":
                next_rows.append(row)
            elif sec == "当日异动":
                today_rows.append(row)
            elif sec == "监管期证券":
                active_mon.append(row)
            elif sec == "历史监管证券":
                hist_mon.append(row)

    print(f"次日测算 ({len(next_rows)}):")
    for r in next_rows:
        print(f"  {r.get('code')} {r.get('name')} | ref={r.get('forecast_reference_price')} | trigger={r.get('trigger_pct')}/{r.get('trigger_price')} | rule={r.get('next_rule')}")
    print(f"当日异动候选 ({len(today_rows)}):")
    for r in today_rows[:12]:
        print(f"  {r.get('code')} {r.get('name')} | status={r.get('status')} | actual={r.get('actual_pct')}({r.get('actual_price')}) | trigger={r.get('trigger_pct')}({r.get('trigger_price')}) | space={r.get('today_space')}({r.get('today_rule')}) | next={r.get('next_space')}({r.get('next_rule')})")
    def _perf_str(code6: str) -> str:
        if m_map is None or not code6:
            return ""
        for suf in (".SH", ".SZ", ".BJ"):
            tc = f"{code6}{suf}"
            if tc in m_map.index:
                mr = m_map.loc[tc]
                tag = " [涨停]" if u_set and tc in u_set else ""
                return f" | 当日 {mr['pct_chg']:+.2f}% 收={mr['close']:.2f} 额={mr['amt_yi']:.2f}亿{tag}"
        return ""

    print(f"在监证券 ({len(active_mon)}):")
    for r in active_mon:
        print(f"  {r.get('code')} {r.get('name')} | {r.get('monitor_start')} ~ {r.get('monitor_end')}{_perf_str((r.get('code') or '').strip())}")
    print(f"近期已出监证券 ({len(hist_mon)}，核查出监管正反馈):")
    for r in hist_mon[:8]:
        print(f"  {r.get('code')} {r.get('name')} | {r.get('monitor_start')} ~ {r.get('monitor_end')}{_perf_str((r.get('code') or '').strip())}")
    return kpl_next


def _compute_dual_line_deviation(
    pro,
    td_ymd: str,
    open_days: list[str],
    targets: list[tuple[str, str]],
    kpl_next: dict[str, tuple[str, str]],
) -> None:
    idx_td = open_days.index(td_ymd)
    future_5 = open_days[idx_td + 1 : idx_td + 6]
    hist_start = open_days[max(0, idx_td - 40)]
    print(f"未来 5 个严格 SSE 开放日: {future_5}")
    print("口径：每日每只同时计算 10日100%（子窗1..10）与 30日200%（子窗1..30），取较小值；标(30日)为30日线约束。")

    bench_map: dict[str, dict[str, float]] = {}
    for bc in ("000001.SH", "399107.SZ", "399102.SZ", "000688.SH"):
        df = pro.index_daily(ts_code=bc, start_date=hist_start, end_date=td_ymd).sort_values("trade_date")
        bench_map[bc] = dict(zip(df["trade_date"], df["close"].astype(float)))

    for ts_code, name in targets:
        bc = _get_deviation_bench(ts_code)
        if not bc:
            continue
        df = pro.daily(ts_code=ts_code, start_date=hist_start, end_date=td_ymd).sort_values("trade_date")
        if df.empty:
            continue
        p_map = dict(zip(df["trade_date"], df["close"].astype(float)))
        p_today = p_map.get(td_ymd)
        if not p_today:
            continue
        p_series: dict[str, float] = {}
        last_p: float | None = None
        for d in open_days[max(0, idx_td - 35) : idx_td + 1]:
            if d in p_map:
                last_p = p_map[d]
            if last_p is not None:
                p_series[d] = last_p
        i_today = bench_map[bc].get(td_ymd)
        if not i_today:
            continue

        cells: list[str] = []
        for k in range(1, 6):
            def _gp(di: int) -> float | None:
                return p_today if di > idx_td else p_series.get(open_days[di])

            def _gi(di: int) -> float | None:
                return i_today if di > idx_td else bench_map[bc].get(open_days[di])

            max_p_10 = 1e18
            for bi in range(idx_td + k - 10, idx_td + k):
                if bi < 0:
                    continue
                pb, ib = _gp(bi), _gi(bi)
                if pb and ib:
                    lim = pb * (i_today / ib + 1.00)
                    if lim < max_p_10:
                        max_p_10 = lim
            sp10 = (max_p_10 / p_today - 1.0) * 100.0

            max_p_30 = 1e18
            for bi in range(idx_td + k - 30, idx_td + k):
                if bi < 0:
                    continue
                pb, ib = _gp(bi), _gi(bi)
                if pb and ib:
                    lim = pb * (i_today / ib + 2.00)
                    if lim < max_p_30:
                        max_p_30 = lim
            sp30 = (max_p_30 / p_today - 1.0) * 100.0

            if sp30 < sp10:
                cells.append(f"+{sp30:.1f}%(30日)[10d:{sp10:.1f}]")
            else:
                cells.append(f"+{sp10:.1f}%[30d:{sp30:.1f}]")

        kpl = kpl_next.get(ts_code[:6], ("-", "-"))
        print(f"  {ts_code} {name:6s} (close={p_today:.2f}) | kpl_d1={kpl} | " + " / ".join(cells))


def _align_top_list_and_inst(
    tl: pd.DataFrame,
    ti: pd.DataFrame | None,
) -> tuple[pd.DataFrame, pd.DataFrame]:
    """按股票选定单一榜单口径（优先 1 日榜、次选 3 日榜），并将 top_inst 严格对齐到同一口径后双边去重。

    避免同一只股票同时上 1 日榜与 3 日榜时，将两套口径的机构/北向/游资席位净买混加在一起。
    """
    tl_work = tl.copy()
    reason_s = tl_work["reason"].fillna("").astype(str) if "reason" in tl_work.columns else pd.Series("", index=tl_work.index)
    tl_work["is_3d"] = reason_s.str.contains("三个交易日|3个交易日", na=False)
    tl_sel = (
        tl_work.sort_values(["is_3d", "net_amount"], ascending=[True, False])
        .drop_duplicates("ts_code", keep="first")
        .copy()
    )
    empty_cols = ["ts_code", "exalter", "buy", "sell", "net_buy", "reason", "is_3d"]
    if ti is None or ti.empty:
        return tl_sel, pd.DataFrame(columns=empty_cols)

    ti_work = ti.copy()
    has_reason = "reason" in ti_work.columns
    if has_reason:
        ti_work["_reason_str"] = ti_work["reason"].fillna("").astype(str).str.strip()
        ti_work["is_3d"] = ti_work["_reason_str"].map(
            lambda s: None if not s else bool(re.search("三个交易日|3个交易日", s))
        )
    else:
        ti_work["_reason_str"] = ""
        ti_work["is_3d"] = None

    aligned_parts: list[pd.DataFrame] = []
    for _, row in tl_sel.iterrows():
        code = row["ts_code"]
        sel_reason = str(row.get("reason") or "").strip() if pd.notna(row.get("reason")) else ""
        sel_is_3d = bool(row["is_3d"])
        sub = ti_work[ti_work["ts_code"] == code]
        if sub.empty:
            continue
        matched = sub[sub["_reason_str"] == sel_reason] if (has_reason and sel_reason) else sub.iloc[0:0]
        if matched.empty:
            same_horizon = sub[sub["is_3d"].map(lambda v: v is sel_is_3d)]
            if same_horizon.empty:
                continue
            first_reason = same_horizon["_reason_str"].iloc[0]
            matched = same_horizon[same_horizon["_reason_str"] == first_reason]
        deduped = matched.drop_duplicates(subset=["ts_code", "exalter", "buy", "sell", "net_buy"])
        aligned_parts.append(deduped)

    if not aligned_parts:
        return tl_sel, pd.DataFrame(columns=empty_cols)
    ti_aligned = pd.concat(aligned_parts, ignore_index=True).drop(columns=["_reason_str"], errors="ignore")
    return tl_sel, ti_aligned


def _analyze_lhb_seat_premium(
    pro,
    td_ymd: str,
    open_days: list[str],
    all_st: set[str],
    name_map: dict[str, str],
    ti_today_dedup: pd.DataFrame | None,
    lookback_days: int = 15,
) -> None:
    """只读回测截至 td_ymd 的近 15 日龙虎榜席位溢价与竞价跟买胜率（防未来数据截断）。"""
    print("\n--- 近期龙虎榜席位溢价简析 (近15开放日净买>=1500万 · 剔除次日一字不可买) ---")
    try:
        idx_td = open_days.index(td_ymd)
        start_idx = max(0, idx_td - lookback_days)
        window_days = open_days[start_idx : idx_td + 1]
        if len(window_days) < 3:
            print("  [insufficient_history] 交易日样本不足")
            return
        t_days = window_days[:-1]
        daily_map: dict[str, dict[str, Any]] = {}
        limit_map: dict[str, dict[str, Any]] = {}
        for d in window_days:
            df_d = pro.daily(trade_date=d)
            if df_d is not None and not df_d.empty:
                daily_map[d] = df_d.set_index("ts_code").to_dict("index")
            df_l = pro.stk_limit(trade_date=d)
            if df_l is not None and not df_l.empty:
                limit_map[d] = df_l.set_index("ts_code").to_dict("index")

        inst_parts = []
        for d in t_days:
            ti_d = pro.top_inst(trade_date=d)
            if ti_d is not None and not ti_d.empty:
                ti_d = ti_d.drop_duplicates(subset=["trade_date", "ts_code", "exalter", "buy", "sell", "net_buy"]).copy()
                ti_d["is_3d"] = ti_d["reason"].astype(str).str.contains("三个交易日|3个交易日", na=False)
                inst_parts.append(ti_d)
        if not inst_parts:
            print("  [missing_data] 近期 top_inst 无数据")
            return

        all_ti = pd.concat(inst_parts, ignore_index=True)
        all_ti = all_ti.sort_values(["trade_date", "ts_code", "exalter", "is_3d"]).drop_duplicates(
            subset=["trade_date", "ts_code", "exalter"], keep="first"
        )
        day_pos = {d: i for i, d in enumerate(window_days)}
        rows = []
        for _, r in all_ti.iterrows():
            if float(r["net_buy"]) < 1.5e7 or r["ts_code"] in all_st:
                continue
            d0 = r["trade_date"]
            i0 = day_pos.get(d0)
            if i0 is None or i0 + 1 >= len(window_days):
                continue
            d1 = window_days[i0 + 1]
            d2 = window_days[i0 + 2] if i0 + 2 < len(window_days) else None
            q0 = daily_map.get(d0, {}).get(r["ts_code"])
            q1 = daily_map.get(d1, {}).get(r["ts_code"])
            if not q0 or not q1 or q0["close"] <= 0 or q1["open"] <= 0:
                continue
            l1 = limit_map.get(d1, {}).get(r["ts_code"])
            t1_yizi = bool(l1 is not None and q1["open"] >= l1["up_limit"] - 1e-4 and q1["low"] >= l1["up_limit"] - 1e-4)
            q2 = daily_map.get(d2, {}).get(r["ts_code"]) if d2 else None
            rows.append({
                "d0": d0,
                "exalter": str(r["exalter"]),
                "net_wan": float(r["net_buy"]) / 1e4,
                "t1_yizi": t1_yizi,
                "open_prem": (q1["open"] / q0["close"] - 1) * 100,
                "close_prem": (q1["close"] / q0["close"] - 1) * 100,
                "intra_ret": (q1["close"] / q1["open"] - 1) * 100,
                "t2_open": (q2["close"] / q1["open"] - 1) * 100 if q2 else float("nan"),
            })
        if not rows:
            print("  [missing_data] 无有效净买>=1500万样本")
            return
        sdf = pd.DataFrame(rows)
        recent_cut = t_days[-4] if len(t_days) >= 4 else t_days[0]

        def _fmt_summary(sub: pd.DataFrame, lbl: str) -> str:
            trad = sub[~sub["t1_yizi"]]
            t2v = trad["t2_open"].dropna()
            t2_s = f"{t2v.median():+.2f}%" if len(t2v) else "NA"
            win_s = f"{(trad['intra_ret'] > 0).mean() * 100:.1f}%" if len(trad) else "NA"
            intra_s = f"{trad['intra_ret'].median():+.2f}%" if len(trad) else "NA"
            return (
                f"  {lbl}: n={len(sub)}(可买{len(trad)}) | "
                f"次日开盘中位={sub['open_prem'].median():+.2f}%(高开{(sub['open_prem']>0).mean()*100:.1f}%) "
                f"次日收盘中位={sub['close_prem'].median():+.2f}% | "
                f"竞价跟买→T+1={intra_s}(胜率{win_s}) →T+2={t2_s}"
            )

        print(_fmt_summary(sdf, f"全区间({t_days[0]}..{t_days[-1]})"))
        print(_fmt_summary(sdf[sdf["d0"] >= recent_cut], f"近4日窗口({recent_cut}..{t_days[-1]})"))

        seat_rows = []
        for ex, sub in sdf.groupby("exalter"):
            if len(sub) < 6 or "机构专用" in ex or "股通专用" in ex:
                continue
            trad = sub[~sub["t1_yizi"]]
            if trad.empty:
                continue
            t2v = trad["t2_open"].dropna()
            seat_rows.append({
                "exalter": ex,
                "n": len(sub),
                "n_trad": len(trad),
                "avg_net": sub["net_wan"].mean(),
                "open_med": sub["open_prem"].median(),
                "intra_med": trad["intra_ret"].median(),
                "intra_win": (trad["intra_ret"] > 0).mean() * 100,
                "t2_med": t2v.median() if len(t2v) else float("nan"),
            })
        st_df = pd.DataFrame(seat_rows)
        harvest_seats: set[str] = set()
        strong_seats: set[str] = set()
        if not st_df.empty:
            harv = st_df[(st_df["open_med"] >= 1.5) & ((st_df["intra_win"] < 40) | (st_df["intra_med"] <= -1.0))].sort_values("open_med", ascending=False)
            if not harv.empty:
                print("  [高开收割型席位 Top(开盘>=+1.5%但竞价跟买低胜率/大亏)]:")
                for _, x in harv.head(5).iterrows():
                    harvest_seats.add(x["exalter"])
                    print(f"    {x['exalter']} | n={int(x['n'])}(可买{int(x['n_trad'])}) 均{x['avg_net']:.0f}万 | 开盘={x['open_med']:+.2f}% 竞价跟→T+1={x['intra_med']:+.2f}%(胜{x['intra_win']:.0f}%) T+2={x['t2_med']:+.2f}%")
            strong = st_df[(st_df["open_med"] >= 0.0) & (st_df["intra_win"] >= 55) & (st_df["intra_med"] > 0)].sort_values("intra_med", ascending=False)
            if not strong.empty:
                print("  [真持续溢价席位 Top(开盘>=0%且竞价跟买胜率>=55%正收益)]:")
                for _, x in strong.head(5).iterrows():
                    strong_seats.add(x["exalter"])
                    print(f"    {x['exalter']} | n={int(x['n'])}(可买{int(x['n_trad'])}) 均{x['avg_net']:.0f}万 | 开盘={x['open_med']:+.2f}% 竞价跟→T+1={x['intra_med']:+.2f}%(胜{x['intra_win']:.0f}%) T+2={x['t2_med']:+.2f}%")

        if ti_today_dedup is not None and not ti_today_dedup.empty and (harvest_seats or strong_seats):
            today_hits = ti_today_dedup[ti_today_dedup["net_buy"] >= 1.5e7].copy()
            print(f"  [当日({td_ymd})买榜命中焦点席位]:")
            hit_cnt = 0
            for _, r in today_hits.sort_values("net_buy", ascending=False).iterrows():
                ex = str(r["exalter"])
                if ex in harvest_seats or ex in strong_seats:
                    tag = "高开收割型" if ex in harvest_seats else "持续溢价型"
                    print(f"    [{tag}] {ex} -> {r['ts_code']} {name_map.get(r['ts_code'], '')} (净买{r['net_buy']/1e4:+.0f}万)")
                    hit_cnt += 1
            if hit_cnt == 0:
                print("    当日无焦点高开收割/持续溢价席位净买>=1500万上榜")
    except Exception as exc:
        print(f"  [source_failed] 席位溢价简析计算失败: {exc}")


def _check_ath_and_business(pro, td_ymd: str, codes: list[str], name_map: dict[str, str]) -> None:
    dt_obj = datetime.strptime(td_ymd, "%Y%m%d")
    start_10y = (dt_obj - timedelta(days=3653)).strftime("%Y%m%d")
    start_2y = (dt_obj - timedelta(days=731)).strftime("%Y%m%d")

    print("\n=== 2Y / 10Y 前复权历史新高核验 ===")
    unique_codes = list(dict.fromkeys(codes))
    hits = 0
    for c in unique_codes:
        try:
            df = pro.daily(ts_code=c, start_date=start_10y, end_date=td_ymd)
            adj = pro.adj_factor(ts_code=c, start_date=start_10y, end_date=td_ymd)
            if df is None or df.empty or adj is None or adj.empty:
                continue
            df = df.merge(adj[["trade_date", "adj_factor"]], on="trade_date", how="left").sort_values("trade_date")
            latest_adj = float(df["adj_factor"].iloc[-1])
            df["qfq_close"] = df["close"].astype(float) * df["adj_factor"].astype(float) / latest_adj
            cur = df.iloc[-1]
            if cur["trade_date"] != td_ymd:
                continue
            c_td = float(cur["qfq_close"])
            max_10y = float(df["qfq_close"].max())
            max_2y = float(df[df["trade_date"] >= start_2y]["qfq_close"].max())
            f10 = "10Y+ATH" if c_td >= max_10y - 1e-4 else ""
            f2 = "2Y_HIGH" if c_td >= max_2y - 1e-4 else ""
            if f10 or f2:
                hits += 1
                print(f"  {c} {name_map.get(c, '')}: close={cur['close']:.2f} ({cur['pct_chg']:+.2f}%) | {f10} {f2} (max2y={max_2y:.2f}, max10y={max_10y:.2f})")
        except Exception as e:
            print(f"  {c} ATH err: {e}")
    if hits == 0:
        print("  （候选集合当日无 2 年或 10 年前复权新高）")

    print("\n=== 主营业务核验 (stock_company，防概念标签误归) ===")
    for i in range(0, len(unique_codes), 25):
        batch = unique_codes[i : i + 25]
        try:
            comp = pro.stock_company(ts_code=",".join(batch), fields="ts_code,main_business")
            if comp is not None and not comp.empty:
                for _, r in comp.iterrows():
                    print(f"  {r['ts_code']} {name_map.get(r['ts_code'], '')}: {str(r['main_business'])[:160]}")
        except Exception as e:
            print(f"  stock_company batch err: {e}")


def _fmt_macro_val(v: float | None, *, digits: int = 2, suffix: str = "", signed: bool = False) -> str:
    if v is None or isinstance(v, bool):
        return "—"
    try:
        num = float(v)
    except (TypeError, ValueError):
        return "—"
    if num != num or num in (float("inf"), float("-inf")):
        return "—"
    return f"{num:{'+' if signed else ''}.{digits}f}{suffix}"


def _fmt_macro_pctile(block: dict[str, Any] | None) -> str:
    if not isinstance(block, dict) or not block.get("available"):
        if isinstance(block, dict) and block.get("reason") == "zero_variance":
            return "零波动"
        return "样本不足"
    return _fmt_macro_val(block.get("percentile"), digits=1, suffix="%")


def _resolve_macro_cycle_dates(
    *,
    mode: str,
    target_iso: str,
    now_date: str | None = None,
) -> tuple[str, str]:
    """计算中美利率与美元周期锚点的截断截止日与参照今天（严格防未来数据泄露）。

    - post(T): as_of = min(T, today), effective_today = today；
    - pre(T): as_of = min(T - 1 自然日, today)（确保欧美与中债/A股全部严格 < T）；
      当 T >= today（当日实时盘前或周末预演次日盘前）视为实时，历史回看 T < today 传 today
      以触发月初 1..15 日 M-2 保守截断。
    """
    real_today = now_date or datetime.now(_SHANGHAI).date().isoformat()
    if mode == "pre":
        prev_cal = (datetime.strptime(target_iso, "%Y-%m-%d") - timedelta(days=1)).strftime("%Y-%m-%d")
        as_of_iso = min(prev_cal, real_today)
        effective_today = as_of_iso if target_iso >= real_today else real_today
        return as_of_iso, effective_today
    if mode == "post":
        as_of_iso = min(target_iso, real_today)
        return as_of_iso, real_today
    raise ValueError(f"不支持的宏观锚模式: {mode!r}")


def _format_macro_cycle_anchor_lines(
    report: dict[str, Any],
    *,
    origin_label: str,
) -> list[str]:
    """将宏观参照卡结构化结果压缩为 5–7 行高信息密度只读摘要。"""
    lines = [
        f"  [来源: {origin_label} | 状态: {report.get('status')} | 截止日: {report.get('as_of_date')}]"
    ]

    dxy = report.get("dxy") or {}
    if dxy.get("status") == "ok":
        ret = dxy.get("returns_pct") or {}
        pcts = dxy.get("percentiles") or {}
        refs = "/".join(
            f"{int(r['level'])}({r['diff_points']:+.2f})"
            for r in (dxy.get("reference_levels") or [])
        )
        lines.append(
            f"  [美元指数 DXY] dt={dxy.get('latest_date')} close={_fmt_macro_val(dxy.get('latest_close'))} "
            f"(日{_fmt_macro_val(dxy.get('daily_change_pct'), suffix='%', signed=True)} "
            f"20d{_fmt_macro_val(ret.get('20d'), suffix='%', signed=True)} "
            f"60d{_fmt_macro_val(ret.get('60d'), suffix='%', signed=True)} "
            f"250d{_fmt_macro_val(ret.get('250d'), suffix='%', signed=True)}) | "
            f"分位 3Y={_fmt_macro_pctile(pcts.get('3y'))} 5Y={_fmt_macro_pctile(pcts.get('5y'))} 10Y={_fmt_macro_pctile(pcts.get('10y'))} | "
            f"标尺差 {refs}"
        )
    else:
        lines.append("  [美元指数 DXY] [missing]")

    rates = report.get("rates") or {}
    cn = rates.get("cn") or {}
    us = rates.get("us") or {}
    sp10 = rates.get("spread_10y_cn_minus_us") or {}
    if rates.get("status") == "missing":
        lines.append("  [中美国债与利差] [missing]")
    else:
        cn_txt = (
            f"中债({cn.get('latest_date')}): 2Y={_fmt_macro_val(cn.get('y2_pct'), suffix='%')} "
            f"10Y={_fmt_macro_val(cn.get('y10_pct'), suffix='%')}(5Y分位{_fmt_macro_pctile((cn.get('y10_percentiles') or {}).get('5y'))}) "
            f"30Y={_fmt_macro_val(cn.get('y30_pct'), suffix='%')}"
            if cn.get("status") == "ok"
            else "中债: [missing]"
        )
        us_txt = (
            f"美债({us.get('latest_date')}): 2Y={_fmt_macro_val(us.get('y2_pct'), suffix='%')} "
            f"10Y={_fmt_macro_val(us.get('y10_pct'), suffix='%')}(5Y分位{_fmt_macro_pctile((us.get('y10_percentiles') or {}).get('5y'))}) "
            f"30Y={_fmt_macro_val(us.get('y30_pct'), suffix='%')}"
            if us.get("status") == "ok"
            else "美债: [missing]"
        )
        if sp10.get("status") == "ok":
            sch = sp10.get("changes_bp") or {}
            sp_txt = (
                f"中美10Y同日利差({sp10.get('latest_common_date')}): "
                f"{_fmt_macro_val(sp10.get('spread_bp'), digits=1, suffix='bp', signed=True)} "
                f"(5Y分位{_fmt_macro_pctile((sp10.get('percentiles') or {}).get('5y'))}, "
                f"20d{_fmt_macro_val(sch.get('20d'), digits=1, suffix='bp', signed=True)} "
                f"60d{_fmt_macro_val(sch.get('60d'), digits=1, suffix='bp', signed=True)})"
            )
            if sp10.get("date_mismatch_note"):
                sp_txt += f" | 注:{sp10['date_mismatch_note']}"
        else:
            sp_txt = "中美10Y同日利差: [missing]"
        lines.append(f"  [中美国债与利差] {cn_txt} | {us_txt} | {sp_txt}")

    cm = report.get("china_macro") or {}
    ms = cm.get("money_supply") or {}
    cpi = cm.get("cpi") or {}
    ppi = cm.get("ppi") or {}
    if cm.get("status") == "missing":
        lines.append("  [中国货币与通胀] [missing]")
    else:
        ms_txt = (
            f"货币({ms.get('latest_month')}): M2={_fmt_macro_val(ms.get('m2_trillion_cny'), suffix='万亿')}"
            f"({_fmt_macro_val(ms.get('m2_yoy_pct'), suffix='%', signed=True)}) "
            f"M1({_fmt_macro_val(ms.get('m1_yoy_pct'), suffix='%', signed=True)}) "
            f"M1-M2={_fmt_macro_val(ms.get('m1_minus_m2_pp'), suffix='pp', signed=True)}"
            f"(1M{_fmt_macro_val(ms.get('scissors_change_1m_pp'), suffix='pp', signed=True)} "
            f"3M{_fmt_macro_val(ms.get('scissors_change_3m_pp'), suffix='pp', signed=True)} "
            f"5Y分位{_fmt_macro_pctile((ms.get('percentiles') or {}).get('5y'))})"
            if ms.get("status") == "ok"
            else "货币: [missing]"
        )
        cpi_txt = (
            f"CPI({cpi.get('latest_month')})={_fmt_macro_val(cpi.get('cpi_yoy_pct'), suffix='%', signed=True)}"
            if cpi.get("status") == "ok"
            else "CPI=[missing]"
        )
        ppi_txt = (
            f"PPI({ppi.get('latest_month')})={_fmt_macro_val(ppi.get('ppi_yoy_pct'), suffix='%', signed=True)}"
            f"(生产{_fmt_macro_val(ppi.get('ppi_mp_yoy_pct'), suffix='%', signed=True)}/生活{_fmt_macro_val(ppi.get('ppi_cg_yoy_pct'), suffix='%', signed=True)})"
            if ppi.get("status") == "ok"
            else "PPI=[missing]"
        )
        trunc_txt = f" | {cm['historical_truncation_note']}" if cm.get("historical_truncation_note") else ""
        lines.append(f"  [中国货币与通胀] {ms_txt} | {cpi_txt} | {ppi_txt}{trunc_txt}")

    comm_items = (report.get("commodities") or {}).get("items") or []
    comm_parts = []
    for it in comm_items:
        if it.get("status") == "ok":
            r = it.get("returns_pct") or {}
            comm_parts.append(
                f"{it['name']}({it.get('latest_date')})={_fmt_macro_val(it.get('latest_close'))}"
                f"(60d{_fmt_macro_val(r.get('60d'), suffix='%', signed=True)} "
                f"5Y分位{_fmt_macro_pctile((it.get('percentiles') or {}).get('5y'))})"
            )
        else:
            comm_parts.append(f"{it.get('name')}=[missing]")
    if comm_parts:
        lines.append(f"  [全球商品日线分位] {' | '.join(comm_parts)}")

    ash = report.get("ashare_transmission") or {}
    if ash.get("status") in ("ok", "partial"):
        rel = ash.get("relative_spreads_pp") or {}
        r_c = rel.get("resources_minus_consumption") or {}
        r_p = rel.get("resources_minus_pro_cyclical") or {}
        d_t = rel.get("dividend_minus_tech") or {}
        grp_brief = " | ".join(
            f"{g['name'].split('（')[0]} 60d={_fmt_macro_val((g.get('avg_returns_pct') or {}).get('60d'), suffix='%', signed=True)}"
            f"(占比{_fmt_macro_val(g.get('total_share_pct'), suffix='%')})"
            for g in (ash.get("groups") or [])
        )
        lines.append(
            f"  [A股申万L1传导(截至{ash.get('latest_date')})] "
            f"资源-消费 60d={_fmt_macro_val(r_c.get('60d'), suffix='pp', signed=True)}/250d={_fmt_macro_val(r_c.get('250d'), suffix='pp', signed=True)} | "
            f"资源-顺周期 60d={_fmt_macro_val(r_p.get('60d'), suffix='pp', signed=True)} | "
            f"红利-科技 60d={_fmt_macro_val(d_t.get('60d'), suffix='pp', signed=True)}/250d={_fmt_macro_val(d_t.get('250d'), suffix='pp', signed=True)}"
        )
        lines.append(f"    分组60d等权: {grp_brief}")
        if ash.get("status") == "partial":
            gap_parts = []
            if ash.get("missing_sectors"):
                gap_parts.append(f"缺失={','.join(ash['missing_sectors'])}")
            if ash.get("stale_sectors"):
                gap_parts.append(f"滞后剔除={','.join(ash['stale_sectors'])}")
            if gap_parts:
                lines.append(f"    [A股传导局部缺口] {' | '.join(gap_parts)}")
    elif ash.get("status") == "skipped":
        lines.append("  [A股申万L1传导] [skipped]")
    else:
        lines.append("  [A股申万L1传导] [missing]")

    errs = report.get("errors") or []
    if errs:
        brief_errs = "; ".join(f"{e.get('panel')}:{e.get('error')}" for e in errs[:5])
        if len(errs) > 5:
            brief_errs += f" ...（共 {len(errs)} 项）"
        lines.append(f"  [宏观采集缺口] {brief_errs}")
    return lines


def _latest_local_ashare_date(db_path: Path | str | None, as_of_iso: str) -> str | None:
    """只读查询本地 `sector_crowding_daily` 截至 `as_of_iso` 的最新快照日（用于归档新鲜度核验）。"""
    if db_path is None:
        return None
    p = Path(db_path)
    if not p.exists():
        return None
    try:
        from urllib.parse import quote

        uri = f"file:{quote(str(p.resolve()), safe='/:')}?mode=ro"
        with sqlite3.connect(uri, uri=True) as conn:
            row = conn.execute(
                "SELECT MAX(date) FROM sector_crowding_daily WHERE date <= ?",
                (as_of_iso,),
            ).fetchone()
        return str(row[0]) if row and row[0] else None
    except Exception:
        return None


def _print_macro_cycle_anchor(
    *,
    mode: str,
    target_iso: str,
    pro: Any,
    skip: bool = False,
    db_path: Path = DB_PATH,
    archive_root: Path | None = None,
    now_date: str | None = None,
    loader: Any = None,
    collector: Any = None,
) -> None:
    """只读输出「中美利率与美元周期」背景锚（优先已验新鲜本地归档，失败独立降级绝不中断主采集）。"""
    if skip:
        print("  [skipped] 已通过 --no-macro-cycle 跳过中美利率与美元周期背景锚")
        return

    if str(SCRIPTS_DIR) not in sys.path:
        sys.path.insert(0, str(SCRIPTS_DIR))

    try:
        from services.macro_cycle_card import (
            DEFAULT_ARCHIVE_ROOT,
            analyze_macro_cycle_card,
            collect_macro_cycle_inputs,
            load_archived_macro_cycle_card,
        )
        from services.macro_cycle_card.analyzer import all_ashare_sector_codes
        from utils.network_env import without_standard_http_proxy

        as_of_iso, effective_today = _resolve_macro_cycle_dates(
            mode=mode,
            target_iso=target_iso,
            now_date=now_date,
        )
        root = archive_root if archive_root is not None else DEFAULT_ARCHIVE_ROOT
        load_fn = loader if loader is not None else load_archived_macro_cycle_card
        collect_fn = collector if collector is not None else collect_macro_cycle_inputs

        report: dict[str, Any] | None = None
        origin_label = "实时只读拉取"
        expected_db_latest = _latest_local_ashare_date(db_path, as_of_iso)
        try:
            env = load_fn(as_of_iso, archive_root=root)
            cand = env.get("report") if isinstance(env, dict) else None
            ash_cand = (cand.get("ashare_transmission") or {}) if isinstance(cand, dict) else {}
            lookback_ok = int(cand.get("lookback_years") or 0) >= 6 if isinstance(cand, dict) else False
            freshness_ok = (
                expected_db_latest is None
                or ash_cand.get("latest_date") == expected_db_latest
            )
            if (
                isinstance(cand, dict)
                and cand.get("status") == "ok"
                and lookback_ok
                and ash_cand.get("status") == "ok"
                and freshness_ok
            ):
                report = cand
                origin_label = "本地已验归档"
        except (FileNotFoundError, RuntimeError, ValueError, OSError, json.JSONDecodeError):
            report = None

        if report is None:
            with without_standard_http_proxy():
                inputs = collect_fn(
                    as_of_date=as_of_iso,
                    today_date=effective_today,
                    lookback_years=6,
                    db_path=db_path,
                    include_local_db=True,
                    tushare_pro=pro,
                    sector_codes=all_ashare_sector_codes(),
                )
            report = analyze_macro_cycle_card(inputs, today_date=effective_today)

        for line in _format_macro_cycle_anchor_lines(report, origin_label=origin_label):
            print(line)
    except Exception as exc:
        print(f"  [source_failed] 中美利率与美元周期背景锚采集失败（已隔离，不影响短线主采集）: {exc}")


def run_post(args: argparse.Namespace) -> None:
    td_iso = _ymd_to_iso(args.date)
    td_ymd = _iso_to_ymd(td_iso)
    pro = _init_tushare()

    dt_obj = datetime.strptime(td_ymd, "%Y%m%d")
    cal_start = (dt_obj - timedelta(days=120)).strftime("%Y%m%d")
    cal_end = (dt_obj + timedelta(days=30)).strftime("%Y%m%d")
    open_days = _get_open_days(pro, cal_start, cal_end)
    if td_ymd not in open_days:
        print(f"[WARNING] {td_iso} 非 SSE 开放日，请核实目标事实日。")
        return
    idx_td = open_days.index(td_ymd)
    prev_ymd = open_days[idx_td - 1]
    prev_iso = _ymd_to_iso(prev_ymd)
    t2_ymd = open_days[idx_td - 2]
    print(f"=== 短线复盘只读采集 · 事实日 {td_iso} | 严格上一开放日 {prev_iso} ===")

    if args.images:
        print("\n=== 1. 上传配图 SHA-256 指纹 ===")
        for img in args.images:
            p = Path(img)
            if p.exists():
                b = p.read_bytes()
                print(f"  {p.name} | sha256={hashlib.sha256(b).hexdigest()} | bytes={len(b)}")
            else:
                print(f"  [missing] {img}")

    conn = sqlite3.connect(str(DB_PATH))
    conn.row_factory = sqlite3.Row

    print("\n=== 2. 成交额序列与近 7 日箭头（daily_market） ===")
    dm_rows = conn.execute(
        "SELECT date, total_amount FROM daily_market WHERE date <= ? ORDER BY date DESC LIMIT 16",
        (td_iso,),
    ).fetchall()
    dm_rows = list(reversed(dm_rows))
    prev_amt = None
    arrows: list[tuple[str, str]] = []
    for r in dm_rows:
        amt = r["total_amount"]
        arr = ""
        if prev_amt is not None and amt is not None:
            arr = "⬆️" if amt > prev_amt else ("⬇️" if amt < prev_amt else "➡️")
            arrows.append((r["date"], arr))
        if amt is not None:
            print(f"  {r['date']}: {amt:.2f} 亿 ({amt/1e4:.4f} 万亿) {arr}")
        prev_amt = amt
    last7 = arrows[-7:]
    print("近 7 日箭头:", "".join(a for _, a in last7), [d for d, _ in last7])

    print("\n=== 3. Tushare 广度、双口径涨跌停、连跌停、连板梯队与风格原始统计 ===")
    daily = pro.daily(trade_date=td_ymd)
    stk_limit = pro.stk_limit(trade_date=td_ymd)
    sb = pro.stock_basic(exchange="", list_status="L", fields="ts_code,name,industry")
    name_map = dict(zip(sb["ts_code"], sb["name"]))
    ind_map = dict(zip(sb["ts_code"], sb["industry"]))
    st_df = pro.stock_st(trade_date=td_ymd)
    st_set = set(st_df["ts_code"].tolist()) if st_df is not None and not st_df.empty else set()
    all_st = st_set | {c for c, n in name_map.items() if "ST" in str(n).upper() or "退" in str(n)}

    m = daily.merge(stk_limit[["ts_code", "up_limit", "down_limit"]], on="ts_code", how="left")
    m["name"] = m["ts_code"].map(name_map).fillna("")
    m["industry"] = m["ts_code"].map(ind_map).fillna("")
    m["is_st"] = m["ts_code"].isin(all_st)
    m["amt_yi"] = m["amount"] / 1e5
    m_map = m.set_index("ts_code")

    up_cnt = int((m["pct_chg"] > 0).sum())
    dn_cnt = int((m["pct_chg"] < 0).sum())
    flat_cnt = int((m["pct_chg"] == 0).sum())
    print(
        f"广度 (total={len(m)}): {up_cnt} 涨 / {dn_cnt} 跌 / {flat_cnt} 平 | 上涨率={up_cnt/len(m)*100:.1f}% | "
        f"中位={m['pct_chg'].median():.2f}% | >=5%: {(m['pct_chg']>=5).sum()} | <=-5%: {(m['pct_chg']<=-5).sum()}"
    )

    non_st = m[~m["is_st"]]
    exact_up = non_st[non_st["up_limit"].notna() & (non_st["close"] >= non_st["up_limit"] - 1e-4)]
    exact_dn = non_st[non_st["down_limit"].notna() & (non_st["close"] <= non_st["down_limit"] + 1e-4)]

    lld = pro.limit_list_d(trade_date=td_ymd)
    lld_u = lld[(lld["limit"] == "U") & (~lld["ts_code"].isin(all_st))].copy()
    lld_d = lld[(lld["limit"] == "D") & (~lld["ts_code"].isin(all_st))].copy()
    lld_z = lld[(lld["limit"] == "Z") & (~lld["ts_code"].isin(all_st))].copy()
    lld_u["bucket"] = lld_u["ts_code"].map(_board_bucket)

    lld_prev = pro.limit_list_d(trade_date=prev_ymd)
    prev_st_df = pro.stock_st(trade_date=prev_ymd)
    prev_st = set(prev_st_df["ts_code"].tolist()) if prev_st_df is not None and not prev_st_df.empty else set()
    prev_u = lld_prev[(lld_prev["limit"] == "U") & (~lld_prev["ts_code"].isin(prev_st))].copy()
    prev_u["bucket"] = prev_u["ts_code"].map(_board_bucket)
    prev_d_codes = set(lld_prev[(lld_prev["limit"] == "D") & (~lld_prev["ts_code"].isin(prev_st))]["ts_code"])
    consec_d = sorted(set(lld_d["ts_code"]) & prev_d_codes)

    print(
        f"limit_list_d 非ST: U={len(lld_u)} (10cm:{(prev_u.bucket=='10cm').sum()}->{(lld_u.bucket=='10cm').sum()}, "
        f"20cm:{(prev_u.bucket=='20cm').sum()}->{(lld_u.bucket=='20cm').sum()}, "
        f"30cm:{(prev_u.bucket=='30cm').sum()}->{(lld_u.bucket=='30cm').sum()}) | "
        f"D={len(lld_d)} | Z={len(lld_z)} (炸板率={len(lld_z)/(len(lld_u)+len(lld_z))*100:.1f}%)"
    )
    print(f"daily+stk_limit 精确收盘非ST: U={len(exact_up)}, D={len(exact_dn)}")
    diff_u = sorted(set(exact_up["ts_code"]) - set(lld_u["ts_code"]))
    diff_d = sorted(set(exact_dn["ts_code"]) - set(lld_d["ts_code"]))
    if diff_u:
        print("  exact_up 额外多出:", [(c, name_map.get(c), round(float(m_map.loc[c, "pct_chg"]), 2)) for c in diff_u])
    if diff_d:
        print("  exact_dn 额外多出:", [(c, name_map.get(c), round(float(m_map.loc[c, "pct_chg"]), 2)) for c in diff_d])
    print(f"连续跌停 (limit_list_d 非ST >=2日): {len(consec_d)} -> {[(c, name_map.get(c)) for c in consec_d]}")
    print("当日非ST跌停:", [(r["ts_code"], r["name"], round(float(r["amount"]) / 1e8, 2), round(float(r["pct_chg"]), 2)) for _, r in lld_d.iterrows()])

    lld_u_sorted = lld_u.sort_values(["limit_times", "amount"], ascending=[False, False])
    multi = lld_u_sorted[lld_u_sorted["limit_times"] >= 2]
    first_b = lld_u_sorted[lld_u_sorted["limit_times"] == 1]
    yizhi = [
        c for c in lld_u_sorted["ts_code"]
        if c in m_map.index and m_map.loc[c, "open"] == m_map.loc[c, "high"] == m_map.loc[c, "low"] == m_map.loc[c, "close"]
    ]
    promo_all = set(lld_u["ts_code"]) & set(prev_u["ts_code"])
    prev_multi_codes = set(prev_u[prev_u["limit_times"] >= 2]["ts_code"])
    promo_multi = set(lld_u["ts_code"]) & prev_multi_codes
    print(
        f"首板={len(first_b)}, 连板={len(multi)}, 连板额={multi['amount'].sum()/1e8:.2f}亿, 一字={len(yizhi)}({[name_map.get(c) for c in yizhi]}) | "
        f"晋级={len(promo_all)}/{len(prev_u)}({len(promo_all)/max(1,len(prev_u))*100:.1f}%), "
        f"连板晋级={len(promo_multi)}/{len(prev_multi_codes)}({len(promo_multi)/max(1,len(prev_multi_codes))*100:.1f}%)"
    )

    print("\n--- 连板梯队 (>=2板) ---")
    for _, r in multi.iterrows():
        fd = round(float(r["fd_amount"]) / 1e8, 2) if pd.notna(r["fd_amount"]) else 0.0
        print(
            f"  {int(r['limit_times'])}B | {r['ts_code']} {r['name']} | amt={r['amount']/1e8:.2f}亿 | fd={fd}亿 | "
            f"open={r['open_times']} | stat={r['up_stat']} | ind={r['industry']} | {r['first_time']}-{r['last_time']}"
        )

    print("\n--- 20cm/30cm 涨停 ---")
    for _, r in lld_u_sorted[lld_u_sorted["bucket"] != "10cm"].iterrows():
        print(f"  {r['bucket']} {int(r['limit_times'])}B | {r['ts_code']} {r['name']} | amt={r['amount']/1e8:.2f}亿 | stat={r['up_stat']} | ind={r['industry']}")

    # 真正的当日断板反包涨停（T-2涨停 -> T-1断板 -> T涨停）
    lld_t2 = pro.limit_list_d(trade_date=t2_ymd)
    t2_u = set(lld_t2[(lld_t2["limit"] == "U") & (~lld_t2["ts_code"].isin(all_st))]["ts_code"])
    rebreak_u = sorted((t2_u - set(prev_u["ts_code"])) & set(lld_u["ts_code"]))
    print(f"\n--- 真正的当日断板反包涨停 ({t2_ymd} U -> {prev_ymd} break -> {td_ymd} U): {len(rebreak_u)} 只 ---")
    for c in rebreak_u:
        r = lld_u[lld_u["ts_code"] == c].iloc[0]
        print(f"  {c} {r['name']} | amt={r['amount']/1e8:.2f}亿 | stat={r['up_stat']} | ind={r['industry']}")

    ext_neg = non_st[(non_st["amt_yi"] >= 10) & (non_st["pct_chg"] <= -7)].sort_values("pct_chg")
    print(f"\n--- 极端负反馈 (>=10亿且<=-7%): {len(ext_neg)} 只 ---")
    for _, r in ext_neg.iterrows():
        print(f"  {r['ts_code']} {r['name']} {r['pct_chg']:+.2f}% amt={r['amt_yi']:.2f}亿 ind={r['industry']}")

    # 风格分层
    db_basic = pro.daily_basic(trade_date=td_ymd, fields="ts_code,total_mv,turnover_rate")
    ms = m.merge(db_basic, on="ts_code", how="left")
    ms["mv_yi"] = ms["total_mv"] / 1e4
    print("\n--- 风格化原始分层统计 ---")
    for label, sub in [
        ("Top50成交", ms.nlargest(50, "amt_yi")),
        ("大盘(>=500亿)", ms[ms["mv_yi"] >= 500]),
        ("30cm北交", ms[ms["ts_code"].str.endswith(".BJ")]),
        ("最小400股", ms.nsmallest(400, "mv_yi")),
    ]:
        print(f"  {label:12s} (n={len(sub)}): med={sub['pct_chg'].median():+.2f}%, up_rate={(sub['pct_chg']>0).mean()*100:.1f}%")

    print("\n=== 4. A 股主要指数 + TdxProvider 直连 880003/880823 ===")
    idx_start = (dt_obj - timedelta(days=130)).strftime("%Y%m%d")
    for ic, cname in [
        ("000001.SH", "上证"),
        ("399001.SZ", "深成"),
        ("000016.SH", "上证50"),
        ("000300.SH", "沪深300"),
        ("000905.SH", "中证500"),
        ("000852.SH", "中证1000"),
        ("399006.SZ", "创业板"),
        ("000688.SH", "科创50"),
    ]:
        idf = pro.index_daily(ts_code=ic, start_date=idx_start, end_date=td_ymd).sort_values("trade_date")
        last = idf.iloc[-1]
        print(
            f"  {cname:6s} {ic}: close={last['close']:.2f} ({last['pct_chg']:+.2f}%) H={last['high']:.2f} L={last['low']:.2f} | "
            f"MA5={idf['close'].tail(5).mean():.2f} MA10={idf['close'].tail(10).mean():.2f} "
            f"MA20={idf['close'].tail(20).mean():.2f} MA60={idf['close'].tail(60).mean():.2f}"
        )

    tdx = _init_tdx()
    tdx_start = (dt_obj - timedelta(days=130)).strftime("%Y-%m-%d")
    for code, cname in [("avg_price", "通达信平均股价880003"), ("880823.TDX", "通达信微盘股880823")]:
        printed = False
        if tdx is not None:
            res = tdx.get_index_daily_range(code, tdx_start, td_iso)
            if res.success and res.data:
                rows = sorted(res.data, key=lambda x: x.get("trade_date") or x.get("date"))
                closes = [float(r["close"]) for r in rows]
                last, prev = rows[-1], rows[-2]
                pct = (float(last["close"]) / float(prev["close"]) - 1) * 100
                ma60 = sum(closes[-60:]) / 60 if len(closes) >= 60 else 0.0
                print(
                    f"  {cname}: dt={last['trade_date']} O={last['open']:.2f} H={last['high']:.2f} L={last['low']:.2f} "
                    f"C={last['close']:.2f} ({pct:+.2f}%) | MA5={sum(closes[-5:])/5:.2f} MA10={sum(closes[-10:])/10:.2f} "
                    f"MA20={sum(closes[-20:])/20:.2f} MA60={ma60:.2f}"
                )
                printed = True
        if not printed:
            db_rows = conn.execute(
                "SELECT trade_date, close, change_pct FROM market_timing_signal WHERE index_code=? AND trade_date<=? ORDER BY trade_date DESC LIMIT 65",
                (code, td_iso),
            ).fetchall()
            if db_rows and db_rows[0]["trade_date"] == td_iso:
                db_rows = list(reversed(db_rows))
                closes = [float(r["close"]) for r in db_rows]
                last = db_rows[-1]
                ma5 = sum(closes[-5:]) / 5 if len(closes) >= 5 else 0.0
                ma10 = sum(closes[-10:]) / 10 if len(closes) >= 10 else 0.0
                ma20 = sum(closes[-20:]) / 20 if len(closes) >= 20 else 0.0
                ma60 = sum(closes[-60:]) / 60 if len(closes) >= 60 else 0.0
                print(
                    f"  {cname} [fallback:market_timing_signal]: dt={last['trade_date']} C={last['close']:.2f} ({last['change_pct']:+.2f}%) | "
                    f"MA5={ma5:.2f} MA10={ma10:.2f} MA20={ma20:.2f} MA60={ma60:.2f}"
                )
            else:
                err_msg = res.error if (tdx is not None) else "TDX未初始化"
                print(f"  {cname}: [source_failed] {err_msg}")

    print("\n=== 5. daily_market 外围/汇债/掉期/行业/低价效应/断板反馈/溢价快照 ===")
    dm_rec = conn.execute("SELECT raw_data, hk_indices FROM daily_market WHERE date=?", (td_iso,)).fetchone()
    if dm_rec:
        rd_all = json.loads(dm_rec["raw_data"])
        rd = rd_all.get("raw_data", rd_all)
        for k in ["forex", "fx_swaps", "cross_asset_quotes", "global_indices", "global_indices_apac", "us_china_assets", "risk_indicators", "commodities", "margin_data"]:
            if k in rd:
                print(f"[{k}]: {json.dumps(rd[k], ensure_ascii=False)[:900]}")
        print(f"[hk_indices]: {dm_rec['hk_indices']}")
        si = rd.get("sector_industry") or {}
        if isinstance(si, dict):
            print("[SW L2 Top 8]:", (si.get("data") or [])[:8])
            print("[SW L2 Bot 5]:", (si.get("bottom") or [])[:5])
        lp = rd.get("low_price_effect") or {}
        if lp:
            print("[low_price_effect benchmark]:", json.dumps(lp.get("market_benchmark"), ensure_ascii=False))
            print("[low_price_effect <=10元]:", json.dumps(lp.get("low_price"), ensure_ascii=False))
            print("[low_price_effect bands]:", json.dumps(lp.get("bands"), ensure_ascii=False)[:1000])
        sf = rd.get("style_factors") or {}
        if sf:
            print("[style_factors.premium_snapshot]:", json.dumps(sf.get("premium_snapshot"), ensure_ascii=False)[:1000])
        bbf = rd.get("board_break_feedback") or {}
        if bbf:
            print("[board_break_feedback]:", json.dumps({k: v for k, v in bbf.items() if k != "details"}, ensure_ascii=False)[:800])

    # 511090 & 工行
    fd = pro.fund_daily(ts_code="511090.SH", start_date=prev_ymd, end_date=td_ymd)
    if fd is not None and not fd.empty:
        print("511090.SH:", fd[["trade_date", "close", "pct_chg"]].to_dict("records"))
    if "601398.SH" in m_map.index:
        r = m_map.loc["601398.SH"]
        print(f"工行 601398.SH: close={r['close']:.2f} ({r['pct_chg']:+.2f}%)")

    print(f"\n=== 5b. 中美利率与美元周期背景锚（只读，截至 {td_iso}） ===")
    _print_macro_cycle_anchor(
        mode="post",
        target_iso=td_iso,
        pro=pro,
        skip=bool(getattr(args, "no_macro_cycle", False)),
    )

    print("\n=== 6. 两融与开盘啦 ETF / 异动监控 ===")
    for dt in (prev_ymd, td_ymd):
        mg = pro.margin(trade_date=dt)
        if mg is not None and not mg.empty:
            print(f"margin {dt} ({mg['exchange_id'].tolist()}): rzye={mg['rzye'].sum()/1e8:.2f}亿, rzrqye={mg['rzrqye'].sum()/1e8:.2f}亿")
        else:
            print(f"margin {dt}: EMPTY")
    kpl_next = _print_kaipanla_etf_and_alerts(td_iso, m_map=m_map, u_set=set(lld_u["ts_code"]))

    print("\n=== 7. 昨日 L1 / L2 / PK 跨日反馈 ===")
    prev_l1, prev_l2 = _parse_codes_from_handwritten(prev_iso)
    if args.l1:
        prev_l1 = [x.strip() for x in args.l1.split(",") if x.strip()]
    if args.l2:
        prev_l2 = [x.strip() for x in args.l2.split(",") if x.strip()]
    prev_pk = _parse_pk_codes(prev_iso)

    def _print_feedback(label: str, codes: list[str]) -> None:
        print(f"[{label}] ({len(codes)}):")
        for c in codes:
            if c in m_map.index:
                r = m_map.loc[c]
                tag = " [涨停]" if c in set(lld_u["ts_code"]) else (" [跌停]" if c in set(lld_d["ts_code"]) else (" [炸]" if c in set(lld_z["ts_code"]) else ""))
                open_pct = (r["open"] / r["pre_close"] - 1) * 100
                print(f"  {c} {r['name']}: {r['pct_chg']:+.2f}% close={r['close']:.2f} open={open_pct:+.2f}% amt={r['amt_yi']:.2f}亿{tag}")

    _print_feedback(f"昨日L1({prev_iso})", prev_l1)
    _print_feedback(f"昨日L2({prev_iso})", prev_l2)
    _print_feedback(f"昨日PK({prev_iso})", [c for c, _, _ in prev_pk])

    print("\n=== 8. 重点高标双线异动速查（10日100% & 30日200% 取小） ===")
    dev_codes: list[str] = []
    # 自动汇总：昨日L1 + 昨日L2 + 当日>=3板 + 开盘啦次日测算/当日异动前排 + --extra
    for c in prev_l1 + prev_l2 + multi[multi["limit_times"] >= 3]["ts_code"].tolist():
        if c not in dev_codes:
            dev_codes.append(c)
    for c6 in list(kpl_next.keys())[:12]:
        ts_c = f"{c6}.SH" if c6.startswith("6") else (f"{c6}.BJ" if c6.startswith(("8", "9", "4")) else f"{c6}.SZ")
        if ts_c not in dev_codes and ts_c in name_map:
            dev_codes.append(ts_c)
    if args.extra:
        for c in [x.strip() for x in args.extra.split(",") if x.strip()]:
            if c not in dev_codes:
                dev_codes.append(c)
    dev_targets = [(c, name_map.get(c, "")) for c in dev_codes if not c.endswith(".BJ")]
    _compute_dual_line_deviation(pro, td_ymd, open_days, dev_targets, kpl_next)

    print("\n=== 9. 当日断板反包 PK 清单 (board-break) ===")
    today_pk = _parse_pk_codes(td_iso)
    if today_pk:
        for i, (c, nm, desc) in enumerate(today_pk, 1):
            print(f"  #{i} {c} {nm} | {desc}")
    else:
        print(f"  [missing_data] data/reports/board-break/{td_iso}.md 未找到或无候选")

    print("\n=== 10. 龙虎榜精炼速览 (top_list + top_inst 同口径榜单对齐并双边去重，1日/3日不混加) ===")
    tl = pro.top_list(trade_date=td_ymd)
    ti = pro.top_inst(trade_date=td_ymd)
    if tl is not None and not tl.empty:
        tl_1d, ti_dedup = _align_top_list_and_inst(tl, ti)

        def _inst_info(code: str) -> tuple[float | None, float | None]:
            if ti_dedup.empty:
                return None, None
            sub = ti_dedup[ti_dedup["ts_code"] == code]
            if sub.empty:
                return None, None
            inst = sub[sub["exalter"].str.contains("机构专用", na=False)]["net_buy"].sum() / 1e8
            north = sub[sub["exalter"].str.contains("沪股通|深股通", na=False)]["net_buy"].sum() / 1e8
            return round(float(inst), 2), round(float(north), 2)

        def _fmt_flow(val: float | None) -> str:
            return "NA" if val is None else f"{val:+.2f}"

        print(f"上榜去重股数: {tl['ts_code'].nunique()} | Top 10 净买:")
        for _, r in tl_1d.sort_values("net_amount", ascending=False).head(10).iterrows():
            in_net, nb_net = _inst_info(r["ts_code"])
            tag = "[3日]" if r["is_3d"] else "[1日]"
            print(f"  {tag} {r['ts_code']} {r['name']} {r['pct_change']:+.2f}% amt={r['amount']/1e8:.1f}亿 net={r['net_amount']/1e8:+.2f}亿 | 机构={_fmt_flow(in_net)} 北向={_fmt_flow(nb_net)}")
        print("Top 8 净卖:")
        for _, r in tl_1d.sort_values("net_amount", ascending=True).head(8).iterrows():
            in_net, nb_net = _inst_info(r["ts_code"])
            tag = "[3日]" if r["is_3d"] else "[1日]"
            print(f"  {tag} {r['ts_code']} {r['name']} {r['pct_change']:+.2f}% amt={r['amount']/1e8:.1f}亿 net={r['net_amount']/1e8:+.2f}亿 | 机构={_fmt_flow(in_net)} 北向={_fmt_flow(nb_net)}")
        print("Top 6 机构净买:")
        if not ti_dedup.empty:
            inst_grp = ti_dedup[ti_dedup["exalter"].str.contains("机构专用", na=False)].groupby("ts_code")["net_buy"].sum().sort_values(ascending=False)
            for c, val in inst_grp.head(6).items():
                sub_tl = tl_1d[tl_1d["ts_code"] == c]
                if not sub_tl.empty:
                    r = sub_tl.iloc[0]
                    tag = "[3日]" if r["is_3d"] else "[1日]"
                    _, nb_net = _inst_info(c)
                    print(f"  {tag} {c} {r['name']} {r['pct_change']:+.2f}% amt={r['amount']/1e8:.1f}亿 net={r['net_amount']/1e8:+.2f}亿 | 机构={val/1e8:+.2f} 北向={_fmt_flow(nb_net)}")
        _analyze_lhb_seat_premium(pro, td_ymd, open_days, all_st, name_map, ti_dedup)
    else:
        _analyze_lhb_seat_premium(pro, td_ymd, open_days, all_st, name_map, None)

    # ATH & 主营核验集合
    check_codes = list(dict.fromkeys(
        prev_l1 + prev_l2 + multi["ts_code"].tolist() + lld_u_sorted[lld_u_sorted["bucket"] != "10cm"]["ts_code"].tolist()
        + ms.nlargest(10, "amt_yi")["ts_code"].tolist()
    ))
    _check_ath_and_business(pro, td_ymd, check_codes, name_map)

    print("\n=== 11. 当日老师观点、行业/宏观研报、未来7日事件与用户主观交易思路 ===")
    tnotes = conn.execute(
        """SELECT n.id, t.name as teacher_name, n.title, n.core_view, n.position_advice, n.key_points, n.sectors
           FROM teacher_notes n LEFT JOIN teachers t ON n.teacher_id = t.id
           WHERE n.date = ? ORDER BY n.id""",
        (td_iso,),
    ).fetchall()
    print(f"老师观点 ({len(tnotes)} 条):")
    for r in tnotes:
        print(f"  #{r['id']} | {r['teacher_name']} | {r['title']}")
        print(f"    core: {str(r['core_view'] or '')[:300]}")
        if r["position_advice"]:
            print(f"    pos: {str(r['position_advice'])[:220]}")

    inotes = conn.execute("SELECT id, sector_name, info_type, content FROM industry_info WHERE date=? ORDER BY id", (td_iso,)).fetchall()
    print(f"\n行业/研报信息 ({len(inotes)} 条):")
    for r in inotes:
        print(f"  #{r['id']} [{r['sector_name']}|{r['info_type']}] {str(r['content'])[:220]}")

    mnotes = conn.execute("SELECT id, category, title, content FROM macro_info WHERE date=? ORDER BY id", (td_iso,)).fetchall()
    if mnotes:
        print(f"\n宏观信息 ({len(mnotes)} 条):")
        for r in mnotes:
            print(f"  #{r['id']} [{r['category']}] {r['title']}: {str(r['content'])[:220]}")

    ev_start = (dt_obj + timedelta(days=1)).strftime("%Y-%m-%d")
    ev_end = (dt_obj + timedelta(days=7)).strftime("%Y-%m-%d")
    evs = conn.execute(
        "SELECT date, time, country, impact, event, prior, expected FROM calendar_events WHERE date BETWEEN ? AND ? ORDER BY date, time",
        (ev_start, ev_end),
    ).fetchall()
    hi_evs = [e for e in evs if str(e["impact"]).lower() in ("高", "high", "3", "中", "medium", "2")]
    print(f"\n未来 7 日中高重要度事件 ({ev_start}..{ev_end}, {len(hi_evs)} 条):")
    for e in hi_evs:
        print(f"  {e['date']} {e['time']} [{e['country']}|{e['impact']}] {e['event']} (prior={e['prior']}, exp={e['expected']})")

    theses = conn.execute(
        "SELECT id, stock_code, stock_name, status, opened_at, closed_at, trade_mode, mode_note, entry_reason, failure_condition, stop_loss, notes "
        "FROM trade_thesis WHERE opened_at <= ? AND (closed_at IS NULL OR closed_at >= ?) ORDER BY id DESC",
        (td_iso, td_iso),
    ).fetchall()
    print(f"\n用户主观交易思路 (截至 {td_iso} 在持或当日关闭, {len(theses)} 条):")
    for th in theses:
        print(
            f"  #{th['id']} [{th['status']}] {th['stock_code']} {th['stock_name']} ({th['mode_note'] or th['trade_mode']}) | "
            f"失效={th['failure_condition']} (SL={th['stop_loss']}) | 逻辑={str(th['entry_reason'])[:200]}"
        )
    trevs = conn.execute(
        "SELECT thesis_id, exit_trigger, lessons, created_at FROM thesis_review WHERE created_at LIKE ? ORDER BY created_at DESC",
        (f"{td_iso}%",),
    ).fetchall()
    if trevs:
        print(f"当日平仓复盘 (thesis_review, {len(trevs)} 条):")
        for tr in trevs:
            print(f"  thesis#{tr['thesis_id']} ({tr['exit_trigger']}): {tr['lessons']}")

    print(f"\n=== 12. 已录入交易认知只读对照 (截至 {td_iso} · 防未来数据截断) ===")
    ctx_parts = [str(r["title"] or "") + " " + str(r["core_view"] or "") for r in tnotes]
    ctx_parts += [str(th["entry_reason"] or "") + " " + str(th["failure_condition"] or "") for th in theses]
    extra_kws = [x.strip() for x in getattr(args, "cog_keywords", "").split(",") if x.strip()]
    _print_recorded_cognitions(conn, td_iso, context_text=" ".join(ctx_parts), extra_keywords=extra_kws)


def _print_recorded_cognitions(
    conn: sqlite3.Connection,
    cutoff_iso: str,
    context_text: str = "",
    extra_keywords: list[str] | None = None,
) -> None:
    """只读检索截至 cutoff_iso 的已录入交易认知（严守防未来数据截断，不写库）。"""
    tbl_check = conn.execute(
        "SELECT name FROM sqlite_master WHERE type='table' AND name='trading_cognitions'"
    ).fetchone()
    if not tbl_check:
        print("  (trading_cognitions 表不存在，跳过)")
        return

    dt_cutoff = datetime.strptime(cutoff_iso, "%Y-%m-%d")
    recent_14d = (dt_cutoff - timedelta(days=14)).strftime("%Y-%m-%d")

    rows = conn.execute(
        """
        SELECT
            c.cognition_id,
            c.status,
            c.category,
            c.sub_category,
            c.title,
            c.pattern,
            c.action_template,
            c.invalidation_conditions_json,
            c.tags,
            COALESCE(NULLIF(c.first_observed_date, ''), substr(c.created_at, 1, 10)) AS first_dt,
            COUNT(CASE WHEN i.observed_date <= ? THEN 1 END) AS inst_cnt,
            COUNT(CASE WHEN i.observed_date <= ? AND i.outcome = 'validated' THEN 1 END) AS val_cnt,
            COUNT(CASE WHEN i.observed_date <= ? AND i.outcome = 'invalidated' THEN 1 END) AS inv_cnt,
            MAX(CASE WHEN i.observed_date <= ? THEN i.observed_date END) AS last_obs
        FROM trading_cognitions c
        LEFT JOIN cognition_instances i ON c.cognition_id = i.cognition_id
        WHERE c.status != 'deprecated'
          AND COALESCE(NULLIF(c.first_observed_date, ''), substr(c.created_at, 1, 10)) <= ?
        GROUP BY c.cognition_id
        """,
        (cutoff_iso, cutoff_iso, cutoff_iso, cutoff_iso, cutoff_iso),
    ).fetchall()

    act_cnt = sum(1 for r in rows if r["status"] == "active")
    cand_cnt = sum(1 for r in rows if r["status"] == "candidate")
    pend_inst = conn.execute(
        "SELECT COUNT(*) FROM cognition_instances WHERE observed_date <= ? AND outcome = 'pending'",
        (cutoff_iso,),
    ).fetchone()[0]
    print(f"  截至 {cutoff_iso} 有效认知: {len(rows)} 条 (active={act_cnt}, candidate={cand_cnt}) | 待验证实例={pend_inst}")

    def _fmt_row(r: sqlite3.Row, tag: str = "") -> str:
        prefix = f"[{tag}] " if tag else ""
        pat = str(r["pattern"] or "").replace("\n", " ")[:140]
        inv = str(r["invalidation_conditions_json"] or "").replace("\n", " ")[:120]
        return (
            f"  {prefix}{r['cognition_id']} ({r['status']} | inst={r['inst_cnt']} val={r['val_cnt']}/{r['inv_cnt']} | "
            f"last={r['last_obs'] or r['first_dt']} | {r['category']}/{r['sub_category']})\n"
            f"    标题: {r['title']}\n"
            f"    模式: {pat}\n"
            f"    失效: {inv}"
        )

    shown: set[str] = set()

    # 1) 全部 active + 高频候选（按 active 优先、实例数降序，最多 12 条）
    top_core = sorted(
        rows,
        key=lambda r: (0 if r["status"] == "active" else 1, -int(r["inst_cnt"]), -(1 if r["last_obs"] else 0), r["last_obs"] or ""),
    )[:12]
    print("  [核心高频 / Active 认知 Top12]:")
    for r in top_core:
        shown.add(r["cognition_id"])
        print(_fmt_row(r))

    # 2) 近 14 日新增观察或沉淀认知（去重，最多 8 条）
    recent_rows = [
        r for r in rows
        if r["cognition_id"] not in shown and (r["last_obs"] or r["first_dt"] or "") >= recent_14d
    ]
    recent_rows.sort(key=lambda r: (r["last_obs"] or r["first_dt"] or "", int(r["inst_cnt"])), reverse=True)
    if recent_rows:
        print(f"  [近 14 日新沉淀/新实例认知 ({recent_14d}..{cutoff_iso})]:")
        for r in recent_rows[:8]:
            shown.add(r["cognition_id"])
            print(_fmt_row(r, "近期"))

    # 3) 语境关键词自动匹配（结合当日盘面关键词 + 外部指定关键词，去重最多 10 条）
    base_kws = [
        "高开", "缺口", "回流", "轮动", "拥挤", "退潮", "利好钝化",
        "机构", "跨资产", "外盘", "防守", "红利", "跷跷板",
        "龙头", "反包", "断板", "追高", "止损", "剧本", "异动", "监管",
    ]
    active_kws = list(extra_keywords or [])
    if context_text:
        for kw in base_kws:
            if kw in context_text and kw not in active_kws:
                active_kws.append(kw)
    if not active_kws:
        active_kws = ["高开", "回流", "轮动", "退潮", "利好钝化", "跨资产", "防守", "止损", "剧本"]

    kw_scored = []
    for r in rows:
        if r["cognition_id"] in shown:
            continue
        blob = f"{r['title']} {r['pattern']} {r['tags']}"
        hits = [kw for kw in active_kws if kw in blob]
        if hits:
            kw_scored.append((len(hits), int(r["inst_cnt"]), hits, r))
    kw_scored.sort(key=lambda x: (-x[0], -x[1]))
    if kw_scored:
        print(f"  [场景关键词匹配认知 (关键词={','.join(active_kws[:12])})]:")
        for _, _, hits, r in kw_scored[:10]:
            shown.add(r["cognition_id"])
            print(_fmt_row(r, f"命中:{'/'.join(hits[:3])}"))


def run_pre(args: argparse.Namespace) -> None:
    td_iso = _ymd_to_iso(args.date)
    td_ymd = _iso_to_ymd(td_iso)
    pro = _init_tushare()
    dt_obj = datetime.strptime(td_ymd, "%Y%m%d")
    open_days = _get_open_days(pro, (dt_obj - timedelta(days=30)).strftime("%Y%m%d"), (dt_obj + timedelta(days=10)).strftime("%Y%m%d"))
    prev_ymd = _iso_to_ymd(args.prev_date) if args.prev_date else [d for d in open_days if d < td_ymd][-1]
    prev_iso = _ymd_to_iso(prev_ymd)
    prev2_ymd = [d for d in open_days if d < prev_ymd][-1]

    print(f"=== 盘前预案只读采集 · 观察日 {td_iso} | 严格上一开放日 {prev_iso} ===")

    print(f"\n=== 1. 隔夜美股/中概/汇债/商品 (< {td_iso}) 与亚太 (<= {td_iso}) · 防未来数据截断 (yfinance) ===")
    import yfinance as yf

    start_yf = (dt_obj - timedelta(days=12)).strftime("%Y-%m-%d")
    end_us = td_iso  # yfinance end is exclusive -> strictly < td_iso (US session closing before td_iso China open)
    end_apac = (dt_obj + timedelta(days=1)).strftime("%Y-%m-%d")  # strictly <= td_iso

    us_syms = [
        "^DJI", "^GSPC", "^IXIC", "^RUT", "^SOX", "NVDA", "AVGO", "MU",
        "PGJ", "FXI", "KWEB", "CQQQ", "ASHR", "^VIX", "^TNX", "^TYX",
        "DX-Y.NYB", "GC=F", "SI=F", "HG=F", "BZ=F", "CL=F",
    ]
    apac_syms = ["CNY=X", "^N225", "^KS11"]

    for group_label, syms, end_d in [
        ("隔夜欧美与跨资产", us_syms, end_us),
        ("亚太与人民币", apac_syms, end_apac),
    ]:
        print(f"  [{group_label}]")
        for sym in syms:
            try:
                h = yf.Ticker(sym).history(start=start_yf, end=end_d)
                if not h.empty:
                    last = h.iloc[-1]
                    prev = h.iloc[-2] if len(h) >= 2 else None
                    chg = (last["Close"] / prev["Close"] - 1) * 100 if prev is not None else 0.0
                    print(f"    {sym:9s}: dt={str(h.index[-1])[:10]} close={last['Close']:.4f} chg={chg:+.2f}%")
                else:
                    print(f"    {sym:9s}: [no_data <= {end_d}]")
            except Exception as e:
                print(f"    {sym:9s}: err={e}")

    print(f"\n=== 1b. 中美利率与美元周期背景锚（只读，严格 < {td_iso} · 防未来数据截断） ===")
    _print_macro_cycle_anchor(
        mode="pre",
        target_iso=td_iso,
        pro=pro,
        skip=bool(getattr(args, "no_macro_cycle", False)),
    )

    print("\n=== 2. 最新两融披露对照 (Tushare margin) ===")
    for dt in (prev2_ymd, prev_ymd):
        mg = pro.margin(trade_date=dt)
        if mg is not None and not mg.empty:
            for _, r in mg.iterrows():
                print(f"  {dt} {r['exchange_id']}: rzye={r['rzye']/1e8:.2f}亿 rzrqye={r['rzrqye']/1e8:.2f}亿")
        else:
            print(f"  {dt}: EMPTY")

    conn = sqlite3.connect(str(DB_PATH))
    conn.row_factory = sqlite3.Row
    print(f"\n=== 3. 截至 {td_iso} 盘前在持交易思路与明确失效条件 (trade_thesis) ===")
    theses = conn.execute(
        "SELECT id, stock_code, stock_name, opened_at, closed_at, trade_mode, mode_note, entry_reason, failure_condition, stop_loss, notes "
        "FROM trade_thesis WHERE opened_at <= ? AND (closed_at IS NULL OR closed_at >= ?) ORDER BY id DESC",
        (prev_iso, td_iso),
    ).fetchall()
    for th in theses:
        print(
            f"  #{th['id']} {th['stock_code']} {th['stock_name']} (开仓 {th['opened_at']} | {th['mode_note'] or th['trade_mode']})\n"
            f"    失效锚: {th['failure_condition']} (stop_loss={th['stop_loss']})\n"
            f"    逻辑: {str(th['entry_reason'])[:240]}"
        )

    print(f"\n=== 4. 当日 ({td_iso}) 日历事件与盘前新入库资讯 ===")
    evs = conn.execute(
        "SELECT date, time, country, impact, event, prior, expected FROM calendar_events WHERE date=? ORDER BY time",
        (td_iso,),
    ).fetchall()
    for e in evs:
        if str(e["impact"]).lower() in ("高", "high", "3", "中", "medium", "2"):
            print(f"  {e['date']} {e['time']} [{e['country']}|{e['impact']}] {e['event']} (prior={e['prior']}, exp={e['expected']})")

    for tbl in ("teacher_notes", "industry_info", "macro_info"):
        cnt = conn.execute(f"SELECT COUNT(*) FROM {tbl} WHERE date=?", (td_iso,)).fetchone()[0]
        print(f"  当日 {tbl} 新增条数: {cnt}")

    print(f"\n=== 5. 上一开放日 ({prev_iso}) 异动次日测算与在监出监 ===")
    _print_kaipanla_etf_and_alerts(prev_iso)

    print(f"\n=== 6. 上一开放日 ({prev_iso}) 断板反包 PK 前排 ===")
    for i, (c, nm, desc) in enumerate(_parse_pk_codes(prev_iso), 1):
        print(f"  #{i} {c} {nm} | {desc}")

    print(f"\n=== 7. 已录入交易认知纪律锚 (截至 {prev_iso} 盘后 · 防未来数据截断) ===")
    ctx_parts = [str(th["entry_reason"] or "") + " " + str(th["failure_condition"] or "") for th in theses]
    ctx_parts += [str(e["event"] or "") for e in evs]
    extra_kws = [x.strip() for x in getattr(args, "cog_keywords", "").split(",") if x.strip()]
    _print_recorded_cognitions(conn, prev_iso, context_text=" ".join(ctx_parts), extra_keywords=extra_kws)


def _verified_interval(report):
    from math import isfinite
    from services.intraday_summary.analytics import MIN_AMOUNT_COVERAGE

    if not report or report.get("status") != "complete":
        return False
    interval = report["interval"]
    amount = interval.get("amount_yi")
    return (
        amount is not None and isfinite(amount) and amount >= 0
        and MIN_AMOUNT_COVERAGE * 100 <= interval["amount_coverage_pct"] <= 100
    )


def _parse_intraday_slot_summary(md_path: Path) -> dict[str, Any]:
    from services.intraday_summary.archive import parse_report, read_previous_report

    day, slot = md_path.parent.name, md_path.stem[:2] + ":" + md_path.stem[2:]
    try:
        text = md_path.read_text(encoding="utf-8")
        report = parse_report(text, day=day, slot=slot)
    except (OSError, ValueError):
        report = None
    if not _verified_interval(report):
        return {"interval_yi": None, "judgement": "[partial] 缺档、区间不符或覆盖不全"}

    interval = report["interval"]
    headlines = re.findall(r"^\*\*\[判断·机械口径\] (.+)。\*\*$", text, re.M)
    judgement = f"成交覆盖 {interval['amount_coverage_pct']}%"
    if len(headlines) == 1:
        judgement += f"｜[判断·机械口径] {headlines[0]}"
    # 只比较同日相邻两份通过事实段校验的报告。缺前档时不把本期全标成新入。
    prev = report["previous_slot"]
    prior = read_previous_report(md_path.parent.parent, day=day, slot=prev) if prev not in ("09:30", "13:00") else None
    old = prior["interval"]["sectors"] if _verified_interval(prior) else {}
    streaks = []

    def sectors(key, title):
        names = {item["name"] for item in old.get(key, [])}
        out, repeated = [], []
        for row in interval["sectors"][key]:
            name = row["name"]
            if name in names:
                repeated.append(name)
            tag = "未计算" if not names else ("连续两期" if name in names else "本期新入")
            out.append(f"{name}({row['median_pct']}%,涨{row['up_ratio_pct']}%)[{tag}]")
        if names:
            streaks.append(f"{title}：{'、'.join(repeated) or '无'}")
        return out

    top, bottom = sectors("strongest", "前五"), sectors("weakest", "后五")
    return {
        "interval_yi": interval["amount_yi"],
        "interval_up_ratio": f"{interval['up_ratio_pct']}%",
        "interval_median": f"{interval['median_pct']}%",
        "judgement": judgement,
        "indices": [f"{r['code']} 半小时 {r['interval_pct']}%，当日 {r['daily_pct']}%" for r in interval["indices"]],
        "cum_breadth": report["current_breadth"],
        "top5": top, "bot5": bottom, "streaks": streaks,
    }


def _midday_open_days(conn, day, limit):
    """必须逐自然日核对。缺行、重复或未知状态都不能跨过去补足天数。"""
    cursor = datetime.fromisoformat(day).date()
    days = []
    rows = conn.execute(
        "SELECT date, COUNT(*), MIN(is_open) FROM trade_calendar "
        "WHERE exchange='SSE' AND date<? GROUP BY date ORDER BY date DESC", (day,),
    )
    for date, copies, flag in rows:
        cursor -= timedelta(days=1)
        if date != cursor.isoformat() or copies != 1 or flag not in (0, 1):
            return None
        if flag:
            if cursor.weekday() >= 5:
                return None
            days.append(date)
            if len(days) == limit:
                return days
    return None


def _midday_previous(conn, day):
    days = _midday_open_days(conn, day, 1)
    if not days:
        return "", None
    amount = conn.execute("SELECT total_amount FROM daily_market WHERE date=?", (days[0],)).fetchone()
    return days[0], float(amount[0]) if amount and amount[0] is not None else None


def _midday_candidates(root, day, stage, receipt):
    from services.board_break_intraday import store
    digest = receipt.get("manifest_sha256")
    if not isinstance(digest, str) or not re.fullmatch(r"[0-9a-f]{64}", digest):
        return None
    for path in (root / "live" / day / stage).glob("*/manifest.json"):
        if path.is_symlink() or path.parent.is_symlink() or hashlib.sha256(path.read_bytes()).hexdigest() != digest:
            continue
        report, actual = store.load(path)
        rows = report.get("candidates")
        if (actual != digest or (report["date"], report["mode"], report["stage"]) != (day, "live", stage)
                or report.get("candidate_coverage") is not True or report.get("unverified")
                or report.get("status") not in ("complete", "partial") or not isinstance(rows, list)
                or type(report.get("candidate_count")) is not int or len(rows) != report["candidate_count"]
                or not all(isinstance(r, dict) and r.get("code") for r in rows)
                or len({r["code"] for r in rows}) != len(rows)):
            return None
        return rows
    return None


def _compute_local_20d_midday_ratio(
    conn: sqlite3.Connection,
    td_iso: str,
    lookback_days: int = 20,
) -> dict[str, Any]:
    """用本地近 20 个严格早于 td_iso 的开放日计算「全天成交额 / 上午四档累计额」中位系数（降级兜底）。"""
    import statistics

    summary_root = REPO_ROOT / "data" / "reports" / "intraday-summary"
    if not summary_root.exists():
        return {"ok": False, "reason": "intraday-summary 目录不存在", "sample_days": 0}

    dm_map: dict[str, float] = {}
    try:
        for r in conn.execute("SELECT date, total_amount FROM daily_market WHERE date < ? AND total_amount IS NOT NULL", (td_iso,)):
            dm_map[str(r["date"])] = float(r["total_amount"])
    except Exception:
        pass

    morning_slots = ("1000.md", "1030.md", "1100.md", "1130.md")
    all_slots = ("1000.md", "1030.md", "1100.md", "1130.md", "1330.md", "1400.md", "1430.md", "1500.md")

    def _sum_slots(day_dir: Path, slots: tuple[str, ...]) -> float | None:
        total = 0.0
        for s in slots:
            fp = day_dir / s
            if not fp.exists():
                return None
            val = _parse_intraday_slot_summary(fp).get("interval_yi")
            if val is None or val <= 0:
                return None
            total += val
        return round(total, 2)

    days = _midday_open_days(conn, td_iso, lookback_days)
    if not days:
        return {"ok": False, "reason": "上交所日历不连续或开放日不足，未估算", "sample_days": None}
    day_dirs = [summary_root / day for day in days]

    ratios: list[float] = []
    used_dates: list[str] = []
    for ddir in day_dirs:
        if len(ratios) >= lookback_days:
            break
        am_yi = _sum_slots(ddir, morning_slots)
        if not am_yi:
            continue
        full_yi = dm_map.get(ddir.name) or _sum_slots(ddir, all_slots)
        if not full_yi or full_yi <= am_yi:
            continue
        ratio = full_yi / am_yi
        if 1.1 <= ratio <= 2.5:
            ratios.append(ratio)
            used_dates.append(ddir.name)

    today_am_yi = _sum_slots(summary_root / td_iso, morning_slots) if (summary_root / td_iso).exists() else None
    if not ratios:
        return {
            "ok": False,
            "reason": "近 20 日有效上下午成对样本不足",
            "sample_days": 0,
            "today_am_yi": today_am_yi,
        }

    med_ratio = round(statistics.median(ratios), 4)
    est_yi = round(today_am_yi * med_ratio, 2) if today_am_yi is not None else None
    return {
        "ok": True,
        "sample_days": len(ratios),
        "date_range": f"{used_dates[-1]}..{used_dates[0]}",
        "median_ratio": med_ratio,
        "min_ratio": round(min(ratios), 4),
        "max_ratio": round(max(ratios), 4),
        "today_am_yi": today_am_yi,
        "estimated_full_day_yi": est_yi,
    }


def run_midday(args: argparse.Namespace) -> None:
    """午间复盘与午后预案只读采集：开盘啦 HTTP 直连（主源）+ 本地近 20 日中位比例（降级）。"""
    td_iso = _ymd_to_iso(args.date)
    at_time = (getattr(args, "at_time", "") or "11:30").strip()

    if str(SCRIPTS_DIR) not in sys.path:
        sys.path.insert(0, str(SCRIPTS_DIR))
    from providers.kaipanla_http_provider import KaipanlaHttpProvider

    from db.connection import get_readonly_connection
    with closing(get_readonly_connection(DB_PATH)) as conn:
        _midday_report(args, td_iso, at_time, conn, KaipanlaHttpProvider)


def _midday_report(args, td_iso, at_time, conn, KaipanlaHttpProvider):
    prev_iso, prev_full_yi = _midday_previous(conn, td_iso)
    print(f"=== 午间复盘与午后预案只读采集 · 目标日 {td_iso} (切片 {at_time}) | 上一开放日 {prev_iso or '[unknown]'} ===")

    print("\n=== 1. 全天预测量能与情绪快照（主源：开盘啦 HTTP 直连｜备源：本地近 20 日上下午比例） ===")
    kpl = KaipanlaHttpProvider(timeout=10.0, direct_only=True)
    cap_hs = kpl.fetch_market_capacity(date=td_iso, market_type=0, at_time=at_time)
    cap_hsj = kpl.fetch_market_capacity(date=td_iso, market_type=4, at_time=at_time)
    local_fb = _compute_local_20d_midday_ratio(conn, td_iso, lookback_days=20)

    if cap_hs["ok"] and cap_hs["data"]:
        d = cap_hs["data"]
        delta, pct = d.get("delta_vs_prev_same_yi"), d.get("delta_vs_prev_same_pct")
        change = f"同比 {delta:+.2f}亿 / {pct:+.2f}%" if delta is not None and pct is not None else "同期差异未核验"
        print(
            f"  [主源·开盘啦HTTP·{cap_hs['mode']}] {d['market_label']} ({d['date']} {d['as_of_time']}): "
            f"半日实测={d['actual_yi']}亿 | 昨日同时={d['prev_same_time_yi']}亿 "
            f"({change})"
        )
        print(
            f"  [服务端预测量能] 全天预估={d['predicted_yi']}亿 | 原文={d['predicted_str']} | "
            f"昨日全天={d['prev_full_day_yi']}亿 | 近3日均={d['prev_3d_ref_yi']}亿"
        )
    else:
        print(f"  [source_failed] 开盘啦沪深两市量能直连失败: {cap_hs.get('error')}")
        if local_fb.get("ok") and local_fb.get("estimated_full_day_yi") is not None:
            est = local_fb["estimated_full_day_yi"]
            delta_s = f" (较昨全天 {est - prev_full_yi:+.2f}亿)" if prev_full_yi else ""
            print(
                f"  [fallback:local_20d_ratio] 降级本地近 {local_fb['sample_days']} 日中位系数 "
                f"({local_fb['date_range']}, 系数={local_fb['median_ratio']}, 区间 {local_fb['min_ratio']}~{local_fb['max_ratio']}): "
                f"上午四档累计={local_fb['today_am_yi']}亿 -> 推算全天={est}亿{delta_s}"
            )
        else:
            print(f"  [missing_data] 本地近 20 日降级推算不可用: {local_fb.get('reason')}")

    if cap_hsj["ok"] and cap_hsj["data"]:
        dj = cap_hsj["data"]
        print(
            f"  [辅参·沪深京三市] 半日实测={dj['actual_yi']}亿 | 昨日同时={dj['prev_same_time_yi']}亿 | "
            f"全天预估={dj['predicted_str'] or dj['predicted_yi']}"
        )

    if cap_hs["ok"] and local_fb.get("ok"):
        print(
            f"  [本地20日校准参考] 样本={local_fb['sample_days']}日({local_fb['date_range']}) "
            f"全天/上午中位系数={local_fb['median_ratio']} | 今日上午四档累计={local_fb['today_am_yi']}亿 "
            f"-> 本地线性推算={local_fb['estimated_full_day_yi']}亿"
        )

    sent = kpl.fetch_sentiment_snapshot(date=td_iso)
    if sent["ok"] and sent["data"]:
        sd = sent["data"]
        lad = sd.get("ladder")
        lad_str = "/".join(str(x) for x in lad) if isinstance(lad, list) else "NA"
        print(
            f"  [开盘啦情绪快照·{sent['mode']}] 日期={sd['date']} | 综合强度={sd['strength']} | "
            f"涨停={sd['limit_up_count']} | 跌停={sd['limit_down_count']} | 连板高度={sd['highest_board']} | "
            f"连板天梯(1B/2B/3B/4B/5B+)={lad_str}"
        )
        if sd.get("partial_errors"):
            print(f"    [partial] {'; '.join(sd['partial_errors'])}")
    else:
        print(f"  [source_failed] 开盘啦情绪快照拉取失败: {sent.get('error')}")

    broken = kpl.fetch_broken_boards(date=td_iso, limit=30)
    if broken["ok"] and broken["data"]:
        bd = broken["data"]
        zt_cnt = (sent["data"].get("limit_up_count") if sent.get("ok") and sent.get("data") else None)
        rate_str = (
            f" (炸板率≈{bd['count'] / (zt_cnt + bd['count']) * 100:.1f}%)"
            if bd["count"] < 30 and isinstance(zt_cnt, int) and (zt_cnt + bd["count"]) > 0
            else ""
        )
        if bd["count"] >= 30:
            rate_str = " [partial] 达到单页上限，市场总数及炸板率未核验"
        print(f"  [开盘啦炸板明细] 本页 {bd['count']} 只{rate_str}")
        for it in bd["items"][:12]:
            print(f"    {it['code']} {it['name']} | 现价={it['price']} ({it['pct_chg']}%) | 题材={it['theme']}")
    else:
        print(f"  [source_failed] 开盘啦炸板明细拉取失败: {broken.get('error')}")

    print(f"\n=== 2. 上午四档盘中半小时节奏演进 ({td_iso} · 10:00 → 11:30) ===")
    day_summary_dir = REPO_ROOT / "data" / "reports" / "intraday-summary" / td_iso
    if not day_summary_dir.exists():
        print(f"  [missing_data] 未找到 {day_summary_dir}")
    else:
        am_sum = 0.0
        covered = 0
        for slot in ("1000", "1030", "1100", "1130"):
            fp = day_summary_dir / f"{slot}.md"
            if not fp.exists():
                print(f"  [{slot[:2]}:{slot[2:]}] [missing_data]")
                continue
            info = _parse_intraday_slot_summary(fp)
            if info.get("interval_yi") is not None:
                am_sum += float(info["interval_yi"])
                covered += 1
            print(
                f"  [{slot[:2]}:{slot[2:]}] 区间额={info.get('interval_yi')}亿 | "
                f"上涨占比={info.get('interval_up_ratio', 'NA')} | 中位={info.get('interval_median', 'NA')} | "
                f"{info.get('judgement', '')}"
            )
            if info.get("cum_breadth"):
                print(f"    累计广度: {info['cum_breadth']}")
            if info.get("indices"):
                print(f"    宽基指数: {' | '.join(info['indices'])}")
            if info.get("streaks"):
                print(f"    连续上榜: {' ; '.join(info['streaks'])}")
            if info.get("top5"):
                print(f"    前五行业: {', '.join(info['top5'])}")
            if info.get("bot5"):
                print(f"    后五行业: {', '.join(info['bot5'])}")
        if covered == 4:
            print(f"  上午四档区间成交额合计: {am_sum:.1f} 亿")
        else:
            print(f"  [partial] 上午只核实 {covered}/4 档，不计算合计")

    print(f"\n=== 3. 断板反包早盘复核交付 ({td_iso}) ===")
    bb_dir = REPO_ROOT / "data" / "reports" / "board-break-intraday" / "delivery"
    for suffix, label in [("open-review-5m-result.json", "09:35五分钟复核"), ("open-review-result.json", "09:40早盘复核")]:
        fp = bb_dir / f"{td_iso}-{suffix}"
        if not fp.exists():
            print(f"  [{label}] [missing_data] 未找到 {fp.name}")
            continue
        try:
            payload = json.loads(fp.read_text(encoding="utf-8"))
            cands = _midday_candidates(bb_dir.parent, td_iso, suffix.removesuffix("-result.json"), payload)
            state = payload.get("status", "unverified")
            if cands is None:
                print(f"  [{label}] 送达状态={state} | 候选未核验")
                continue
            print(f"  [{label}] 送达状态={state} | 候选={len(cands)}")
            for c in cands[:6]:
                if isinstance(c, dict):
                    code = c.get("ts_code") or c.get("code") or ""
                    name = c.get("name") or c.get("stock_name") or ""
                    verdict = c.get("verdict") or c.get("action") or c.get("conclusion") or ""
                    pct = c.get("pct_chg") or c.get("open_pct") or ""
                    print(f"    - {code} {name} | {verdict} | {pct}")
        except Exception as exc:
            print(f"  [{label}] 解析失败: {exc}")

    def _norm_ts_code(raw: str) -> str:
        s = (raw or "").strip().upper()
        if re.fullmatch(r"\d{6}\.(SH|SZ|BJ)", s):
            return s
        if re.fullmatch(r"\d{6}", s):
            if s.startswith(("6", "9")):
                return f"{s}.SH"
            if s.startswith(("8", "4")):
                return f"{s}.BJ"
            return f"{s}.SZ"
        return ""

    def _print_midday_stock_snapshots(
        targets: list[tuple[str, str, str]],
        target_iso: str,
        prev_day_iso: str,
        cutoff_hm: str,
    ) -> None:
        """用仓库内置 SinaProvider 拉取重点标的指定时刻（默认 11:30）精确切片行情，严防午后未来数据泄露。"""
        if not targets:
            return
        try:
            from providers.sina_provider import SinaProvider

            sp = SinaProvider()
            sp.initialize()
        except Exception as exc:
            print(f"  [source_failed] SinaProvider 初始化失败: {exc}")
            return

        sh_sz_codes = [c for c, _, _ in targets if c.endswith((".SH", ".SZ"))]
        rt_map: dict[str, dict[str, Any]] = {}
        if sh_sz_codes:
            rt_res = sp.get_realtime_quotes(sh_sz_codes)
            if rt_res.success and rt_res.data:
                for q in rt_res.data:
                    qc = q.get("ts_code") or q.get("code")
                    if qc:
                        rt_map[str(qc)] = q

        cutoff_ts = f"{target_iso} {cutoff_hm}:00"
        cutoff_rt_max = f"{cutoff_hm}:59"

        for ts_code, role, hint_name in targets:
            rt_q = rt_map.get(ts_code, {})
            name = str(rt_q.get("name") or hint_name or "")
            if not ts_code.endswith((".SH", ".SZ")):
                print(f"  [{role}] {ts_code} {name} | [unsupported] 仅支持沪深 A 股分钟切片")
                continue

            pre_close: float | None = None
            if rt_q and str(rt_q.get("quote_date") or "") == target_iso and rt_q.get("pre_close"):
                try:
                    pre_close = float(rt_q["pre_close"])
                except (TypeError, ValueError):
                    pre_close = None

            min_res = sp.get_stock_minutes(ts_code, target_iso)
            am_bars = (
                [b for b in min_res.data if str(b.get("trade_time") or "") <= cutoff_ts]
                if (min_res.success and min_res.data)
                else []
            )

            if am_bars:
                if pre_close is None and prev_day_iso:
                    prev_res = sp.get_stock_minutes(ts_code, prev_day_iso)
                    if prev_res.success and prev_res.data:
                        pre_close = float(prev_res.data[-1]["close"])
                last_b = am_bars[-1]
                price = float(last_b["close"])
                open_p = float(am_bars[0]["open"])
                high_p = max(float(b["high"]) for b in am_bars)
                low_p = min(float(b["low"]) for b in am_bars)
                am_amt_yi = sum(float(b.get("amount") or 0.0) for b in am_bars) / 1e8
                t_hm = str(last_b["trade_time"])[11:16]
                pct_s = f"{(price / pre_close - 1.0) * 100.0:+.2f}%" if pre_close else "NA"
                open_s = f"{(open_p / pre_close - 1.0) * 100.0:+.2f}%" if pre_close else "NA"
                pre_s = f"{pre_close:.2f}" if pre_close else "NA"
                print(
                    f"  [{role}] {ts_code} {name:6s} | {t_hm} 现价={price:.2f} ({pct_s}) | "
                    f"昨收={pre_s} 开={open_p:.2f}({open_s}) 高={high_p:.2f} 低={low_p:.2f} | "
                    f"半日额={am_amt_yi:.2f}亿 [sina_1min]"
                )
            elif (
                rt_q
                and str(rt_q.get("quote_date") or "") == target_iso
                and str(rt_q.get("quote_time") or "") <= cutoff_rt_max
                and float(rt_q.get("volume") or 0.0) > 0
            ):
                price = float(rt_q["price"])
                pct_v = rt_q.get("pct_chg")
                pct_s = f"{float(pct_v):+.2f}%" if pct_v is not None else "NA"
                pre_s = f"{pre_close:.2f}" if pre_close else "NA"
                amt_yi = float(rt_q.get("amount") or 0.0) / 1e8
                print(
                    f"  [{role}] {ts_code} {name:6s} | {str(rt_q.get('quote_time'))[:5]} 现价={price:.2f} ({pct_s}) | "
                    f"昨收={pre_s} 半日额={amt_yi:.2f}亿 [sina_rt]"
                )
            elif rt_q and (float(rt_q.get("volume") or 0.0) == 0.0 or float(rt_q.get("price") or 0.0) == 0.0):
                print(f"  [{role}] {ts_code} {name:6s} | [停牌/无成交] (参考价={rt_q.get('pre_close') or rt_q.get('price')})")
            else:
                err_s = min_res.error if not min_res.success else f"{target_iso} <= {cutoff_hm} 无分钟成交"
                print(f"  [{role}] {ts_code} {name:6s} | [missing_data] {err_s}")

    print(f"\n=== 4. 上一开放日 ({prev_iso or 'NA'}) 跨日情绪核心 / 当日最票 / 在持思路 {at_time} 精确快照与异动监控 ===")
    prev_l1: list[str] = []
    prev_l2: list[str] = []
    if prev_iso:
        prev_l1, prev_l2 = _parse_codes_from_handwritten(prev_iso)
        print(f"  昨日跨日情绪核心 ({len(prev_l1)}): {', '.join(prev_l1) or '无'}")
        print(f"  昨日当日最票 ({len(prev_l2)}): {', '.join(prev_l2) or '无'}")
    else:
        print("  [missing_data] 未定位上一开放日")

    theses = conn.execute(
        "SELECT id, stock_code, stock_name, status, opened_at, closed_at, trade_mode, mode_note, entry_reason, failure_condition, stop_loss "
        "FROM trade_thesis WHERE opened_at <= ? AND (closed_at IS NULL OR closed_at >= ?) ORDER BY id DESC",
        (td_iso, td_iso),
    ).fetchall()

    # 聚合 昨日跨日情绪核心 + 昨日当日最票 + 在持交易思路，去重拉取精确时刻快照
    merged_roles: dict[str, list[str]] = {}
    hint_names: dict[str, str] = {}
    for c in prev_l1:
        nc = _norm_ts_code(c)
        if nc:
            merged_roles.setdefault(nc, []).append("跨日情绪核心")
    for c in prev_l2:
        nc = _norm_ts_code(c)
        if nc:
            merged_roles.setdefault(nc, []).append("昨日最票")
    for th in theses:
        nc = _norm_ts_code(str(th["stock_code"] or ""))
        if nc:
            merged_roles.setdefault(nc, []).append(f"在持#{th['id']}")
            hint_names[nc] = str(th["stock_name"] or "")

    snap_targets = [(c, "/".join(dict.fromkeys(roles)), hint_names.get(c, "")) for c, roles in merged_roles.items()]
    print(f"\n--- 重点标的 {td_iso} {at_time} 精确分时快照 ({len(snap_targets)} 只 · 防午后数据泄露) ---")
    _print_midday_stock_snapshots(snap_targets, td_iso, prev_iso, at_time)

    if prev_iso:
        _print_kaipanla_etf_and_alerts(prev_iso)

    print(f"\n=== 5. 在持交易思路 (trade_thesis) 与当日 ({td_iso}) 重要日历事件 ===")
    print(f"  在持或当日关闭思路 ({len(theses)} 条):")
    for th in theses:
        print(
            f"    #{th['id']} [{th['status']}] {th['stock_code']} {th['stock_name']} ({th['mode_note'] or th['trade_mode']}) | "
            f"失效锚={th['failure_condition']} (SL={th['stop_loss']})"
        )

    evs = conn.execute(
        "SELECT date, time, country, impact, event, prior, expected FROM calendar_events WHERE date=? ORDER BY time",
        (td_iso,),
    ).fetchall()
    hi_evs = [e for e in evs if str(e["impact"]).lower() in ("高", "high", "3", "中", "medium", "2")]
    print(f"  当日中高重要度事件 ({len(hi_evs)} 条):")
    for e in hi_evs:
        print(f"    {e['date']} {e['time']} [{e['country']}|{e['impact']}] {e['event']} (prior={e['prior']}, exp={e['expected']})")

    if prev_iso:
        print(f"\n=== 6. 已录入交易认知纪律锚 (截至 {prev_iso} · 防未来数据截断) ===")
        ctx_parts = [str(th["entry_reason"] or "") + " " + str(th["failure_condition"] or "") for th in theses]
        extra_kws = [x.strip() for x in getattr(args, "cog_keywords", "").split(",") if x.strip()]
        _print_recorded_cognitions(conn, prev_iso, context_text=" ".join(ctx_parts), extra_keywords=extra_kws)


def main() -> int:
    parser = argparse.ArgumentParser(description="短线复盘、盘前预案与午间复盘只读采集助手（支持指定任意交易日）")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_post = sub.add_parser("post", help="采集指定交易日盘后短线复盘全量客观数据（只读）")
    p_post.add_argument("--date", required=True, help="目标事实交易日 YYYY-MM-DD（或 YYYYMMDD）")
    p_post.add_argument("--images", nargs="*", default=[], help="可选：用户上传复盘配图路径")
    p_post.add_argument("--l1", default="", help="可选：覆盖昨日 L1 代码，逗号分隔如 002086.SZ,688820.SH")
    p_post.add_argument("--l2", default="", help="可选：覆盖昨日 L2 代码，逗号分隔")
    p_post.add_argument("--extra", default="", help="可选：额外加入双线异动速查的代码，逗号分隔")
    p_post.add_argument("--cog-keywords", default="", help="可选：额外指定交易认知检索关键词，逗号分隔")
    p_post.add_argument("--no-macro-cycle", action="store_true", help="可选：跳过中美利率与美元周期宏观背景锚采集")
    p_post.add_argument("--out", default="", help="可选：将完整输出写入指定文本文件")

    p_pre = sub.add_parser("pre", help="采集指定交易日盘前预案隔夜外盘、两融与持仓思路（只读，防未来数据截断）")
    p_pre.add_argument("--date", required=True, help="目标观察交易日 YYYY-MM-DD（或 YYYYMMDD）")
    p_pre.add_argument("--prev-date", default="", help="可选：显式指定严格上一开放日 YYYY-MM-DD")
    p_pre.add_argument("--cog-keywords", default="", help="可选：额外指定交易认知检索关键词，逗号分隔")
    p_pre.add_argument("--no-macro-cycle", action="store_true", help="可选：跳过中美利率与美元周期宏观背景锚采集")
    p_pre.add_argument("--out", default="", help="可选：将完整输出写入指定文本文件")

    p_mid = sub.add_parser("midday", help="采集指定交易日午间复盘与午后预案数据（主源开盘啦 HTTP 直连 + 本地 20 日降级，只读）")
    p_mid.add_argument("--date", required=True, help="目标交易日 YYYY-MM-DD（或 YYYYMMDD）")
    p_mid.add_argument("--at-time", default="11:30", help="分时量能切片时刻，默认 11:30")
    p_mid.add_argument("--cog-keywords", default="", help="可选：额外指定交易认知检索关键词，逗号分隔")
    p_mid.add_argument("--out", default="", help="可选：将完整输出写入指定文本文件")

    args = parser.parse_args()
    buf = io.StringIO()
    if args.out:
        with redirect_stdout(buf):
            if args.cmd == "post":
                run_post(args)
            elif args.cmd == "pre":
                run_pre(args)
            else:
                run_midday(args)
        Path(args.out).write_text(buf.getvalue(), encoding="utf-8")
        print(f"已写出只读采集结果至 {args.out} ({len(buf.getvalue())} chars)")
    else:
        if args.cmd == "post":
            run_post(args)
        elif args.cmd == "pre":
            run_pre(args)
        else:
            run_midday(args)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
