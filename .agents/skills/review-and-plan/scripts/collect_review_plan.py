#!/usr/bin/env python3
"""只读采集助手：短线复盘（post）与次日盘前预案（pre），支持指定任意交易日。

严格只读：不写入 SQLite 业务表，不修改任何历史报告，不发送钉钉推送，不暴露 TZZB 原始账户标识。
运行入口（仓库根目录）：
  scripts/project-python .agents/skills/review-and-plan/scripts/collect_review_plan.py post --date YYYY-MM-DD
  scripts/project-python .agents/skills/review-and-plan/scripts/collect_review_plan.py pre --date YYYY-MM-DD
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
from contextlib import redirect_stdout
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

import pandas as pd

REPO_ROOT = Path(__file__).resolve().parents[4]
SCRIPTS_DIR = REPO_ROOT / "scripts"
DB_PATH = REPO_ROOT / "data" / "trade.db"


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
    if tdx is not None:
        tdx_start = (dt_obj - timedelta(days=130)).strftime("%Y-%m-%d")
        for code, cname in [("avg_price", "通达信平均股价880003"), ("880823.TDX", "通达信微盘股880823")]:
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
            else:
                print(f"  {cname}: [source_failed] {res.error}")
    else:
        print("  [TdxProvider unavailable]")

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


def main() -> int:
    parser = argparse.ArgumentParser(description="短线复盘与盘前预案只读采集助手（支持指定任意交易日）")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_post = sub.add_parser("post", help="采集指定交易日盘后短线复盘全量客观数据（只读）")
    p_post.add_argument("--date", required=True, help="目标事实交易日 YYYY-MM-DD（或 YYYYMMDD）")
    p_post.add_argument("--images", nargs="*", default=[], help="可选：用户上传复盘配图路径")
    p_post.add_argument("--l1", default="", help="可选：覆盖昨日 L1 代码，逗号分隔如 002086.SZ,688820.SH")
    p_post.add_argument("--l2", default="", help="可选：覆盖昨日 L2 代码，逗号分隔")
    p_post.add_argument("--extra", default="", help="可选：额外加入双线异动速查的代码，逗号分隔")
    p_post.add_argument("--cog-keywords", default="", help="可选：额外指定交易认知检索关键词，逗号分隔")
    p_post.add_argument("--out", default="", help="可选：将完整输出写入指定文本文件")

    p_pre = sub.add_parser("pre", help="采集指定交易日盘前预案隔夜外盘、两融与持仓思路（只读，防未来数据截断）")
    p_pre.add_argument("--date", required=True, help="目标观察交易日 YYYY-MM-DD（或 YYYYMMDD）")
    p_pre.add_argument("--prev-date", default="", help="可选：显式指定严格上一开放日 YYYY-MM-DD")
    p_pre.add_argument("--cog-keywords", default="", help="可选：额外指定交易认知检索关键词，逗号分隔")
    p_pre.add_argument("--out", default="", help="可选：将完整输出写入指定文本文件")

    args = parser.parse_args()
    buf = io.StringIO()
    if args.out:
        with redirect_stdout(buf):
            if args.cmd == "post":
                run_post(args)
            else:
                run_pre(args)
        Path(args.out).write_text(buf.getvalue(), encoding="utf-8")
        print(f"已写出只读采集结果至 {args.out} ({len(buf.getvalue())} chars)")
    else:
        if args.cmd == "post":
            run_post(args)
        else:
            run_pre(args)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
