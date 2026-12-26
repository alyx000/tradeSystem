"""鞠磊 2025-05-06 线下课程第一期只读扫描与历史验证 CLI（不写业务库、不推送）。

用法示例：
  # 模式一：T 日涨停股 MACD(DIF)新高 + 均线多头 + CYQ≥95% 盘后扫描
  scripts/project-python scripts/tools/course_models.py macd-cyq --date 2026-12-11
  scripts/project-python scripts/tools/course_models.py macd-cyq --date 2026-12-11 --save --input-by USER

  # 模式二：20cm 非一字涨停次日高振幅观察（post 日线复盘 / live 14:50 尾盘实时）
  scripts/project-python scripts/tools/course_models.py amp-20cm --date 2026-12-11 --mode post
  scripts/project-python scripts/tools/course_models.py amp-20cm --date 2026-12-11 --mode live --save --input-by USER

  # 模式一次日盘中状态检查（09:35 前5分钟强弱 / 14:00 全天-3%底线与午后承接）
  scripts/project-python scripts/tools/course_models.py macd-cyq-intraday --slot 0935 --mode live
  scripts/project-python scripts/tools/course_models.py macd-cyq-intraday --slot 1400 --date 2026-12-11 --mode post

  # 涨停次日放量大阴线突破
  scripts/project-python scripts/tools/course_models.py yin-break --date 2026-12-16

  # 只读查看本地归档
  scripts/project-python scripts/tools/course_models.py show macd-cyq --date 2026-12-11
  scripts/project-python scripts/tools/course_models.py show macd-cyq-intraday --date 2026-12-11 --slot 1400
  scripts/project-python scripts/tools/course_models.py show amp-20cm --date 2026-12-11

  # 近期区间只读事实回看
  scripts/project-python scripts/tools/course_models.py backtest amp-20cm --end-date 2026-12-11 --days 10
  scripts/project-python scripts/tools/course_models.py backtest macd-cyq --end-date 2026-12-11 --days 5
"""
from __future__ import annotations

import argparse
from datetime import datetime
import json
import math
import os
from pathlib import Path
import sys
from typing import Any
from zoneinfo import ZoneInfo

from dotenv import load_dotenv

SCRIPT_DIR = Path(__file__).resolve().parents[1]
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from providers.sina_provider import SinaProvider
from providers.tencent_provider import normalize_trade_date
from providers.tushare_provider import TushareProvider
from services.course_model_scanner import (
    DEFAULT_ARCHIVE_ROOT,
    VALID_MODELS,
    archive_course_model_report,
    backtest_20cm_amplitude,
    backtest_macd_cyq_limit_up,
    load_archived_course_model_report,
    render_20cm_amplitude_markdown,
    render_backtest_markdown,
    render_macd_cyq_intraday_markdown,
    render_macd_cyq_markdown,
    scan_20cm_amplitude,
    scan_macd_cyq_intraday,
    scan_macd_cyq_limit_up,
)
from services.course_model_yin_break import (
    backtest_yin_break,
    render_yin_break_backtest_markdown,
    render_yin_break_markdown,
    scan_yin_break,
    validate_yin_params,
)
from utils.course_models import (
    DEFAULT_DIF_LOOKBACK,
    DEFAULT_INTRADAY_STOP_DROP_PCT,
    DEFAULT_MAX_CONC_70,
    DEFAULT_MAX_DROP_20CM,
    DEFAULT_MIN_AMPLITUDE_20CM,
    DEFAULT_MIN_PROFIT_RATIO,
    DEFAULT_YIN_MAX_LIMIT_TIMES,
    DEFAULT_YIN_MAX_MV_BILLION,
    DEFAULT_YIN_MIN_BODY_PCT,
    DEFAULT_YIN_MIN_BREAK_PCT,
    DEFAULT_YIN_MIN_VOL_RATIO,
    DEFAULT_YIN_WATCH_DAYS,
    VALID_INTRADAY_SLOTS,
)
from services import shape_review
from services.course_model_yearly import run_yearly_validation
from services.course_model_archive import _atomic_write_text
from tools._common import emit_error as _emit_error
from utils.network_env import without_standard_http_proxy

_SHANGHAI = ZoneInfo("Asia/Shanghai")


def _parse_ma_windows(raw: str) -> tuple[int, ...]:
    parts = [p.strip() for p in str(raw or "").split(",") if p.strip()]
    if len(parts) < 2:
        raise ValueError("--ma-windows 至少需要两个递增正整数，如 5,10,20")
    vals = tuple(int(p) for p in parts)
    if any(v <= 0 for v in vals) or any(a >= b for a, b in zip(vals, vals[1:])):
        raise ValueError("--ma-windows 必须严格递增且为正整数，如 5,10,20")
    return vals


def _init_tushare_provider() -> TushareProvider:
    load_dotenv(SCRIPT_DIR / ".env")
    token = os.getenv("TUSHARE_TOKEN", "").strip()
    if not token:
        raise RuntimeError("未配置 TUSHARE_TOKEN，无法初始化 TushareProvider")
    tp = TushareProvider({"token": token})
    if not tp.initialize():
        raise RuntimeError("TushareProvider 初始化失败")
    return tp


def _init_sina_provider() -> SinaProvider:
    sp = SinaProvider({})
    if not sp.initialize():
        raise RuntimeError("SinaProvider 初始化失败")
    return sp


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="鞠磊涨停形态扫描（MACD＋筹码涨停 / 20cm 高振幅 / 涨停次日放量大阴线突破）"
    )
    sub = parser.add_subparsers(dest="command", required=True)

    # 模式一
    p1 = sub.add_parser("macd-cyq", help="模式一：T日涨停 + 收盘价和DIF双突破（前20根日K无任一突破） + 均线多头 + CYQ获利≥95%%")
    p1.add_argument("--date", default=None, help="交易日 YYYY-MM-DD（默认今日）")
    p1.add_argument("--astra", action="store_true", help="用 GPT-6.3 Astra 逐股复核双突破")
    p1.add_argument("--dif-lookback", type=int, default=DEFAULT_DIF_LOOKBACK, help="DIF 新高回看交易日数（默认 60）")
    p1.add_argument("--ma-windows", default="5,10,20", help="均线多头排列窗口（默认 5,10,20）")
    p1.add_argument("--min-profit", type=float, default=DEFAULT_MIN_PROFIT_RATIO, help="最低筹码获利比例%%（默认 95.0）")
    p1.add_argument("--max-conc-70", type=float, default=DEFAULT_MAX_CONC_70, help="70%%筹码集中度单峰参考上限%%（默认 25.0）")
    p1.add_argument("--require-dense", action="store_true", help="强制要求 70%% 集中度 <= --max-conc-70")
    p1.add_argument("--days", type=int, default=210, help="CYQ/MACD 前复权日线回看自然日数（默认 210，长假按需补足 141 个开放日）")
    p1.add_argument("--turnover-mode", choices=("free", "total"), default="free", help="换手率口径（默认 free）")
    p1.add_argument("--decay", type=float, default=1.0, help="CYQ 衰减系数（默认 1.0）")
    p1.add_argument("--max-limit-times", type=int, default=None, help="可选：限制最大连板数（如 3 表示仅看1~3板）")
    p1.add_argument("--save", action="store_true", help="原子归档 JSON+MD 到 data/reports/course-models/macd-cyq/")
    p1.add_argument("--input-by", default="", help="归档审计请求者（使用 --save 时必填）")
    p1.add_argument("--archive-root", default=str(DEFAULT_ARCHIVE_ROOT), help="归档根目录")
    p1.add_argument("--json", action="store_true", help="以 JSON 格式输出")

    # 模式二
    p2 = sub.add_parser("amp-20cm", help="模式二：昨日 20cm 非一字涨停 + 今日振幅>8%%且跌幅<5%%")
    p2.add_argument("--date", default=None, help="目标观察日 YYYY-MM-DD（默认今日）")
    p2.add_argument("--prev-date", default=None, help="可选核对前日涨停日 YYYY-MM-DD，须与完整 SSE 日历一致")
    p2.add_argument("--mode", choices=("post", "live"), default="post", help="post=盘后日线(默认)，live=新浪实时尾盘快照")
    p2.add_argument("--min-amp", type=float, default=DEFAULT_MIN_AMPLITUDE_20CM, help="最小振幅%%（默认 8.0，严格大于）")
    p2.add_argument("--max-drop", type=float, default=DEFAULT_MAX_DROP_20CM, help="最大允许跌幅%%（默认 5.0，严格小于）")
    p2.add_argument("--max-gain", type=float, default=None, help="可选：最大涨幅上限%%（如 3.0 表示只看小幅博弈区）")
    p2.add_argument("--include-limit-up", action="store_true", help="保留次日继续封 20cm 涨停的标的（默认排除）")
    p2.add_argument("--save", action="store_true", help="原子归档 JSON+MD 到 data/reports/course-models/amp-20cm/")
    p2.add_argument("--input-by", default="", help="归档审计请求者（使用 --save 时必填）")
    p2.add_argument("--archive-root", default=str(DEFAULT_ARCHIVE_ROOT), help="归档根目录")
    p2.add_argument("--json", action="store_true", help="以 JSON 格式输出")

    # 模式一次日盘中状态检查
    p1i = sub.add_parser("macd-cyq-intraday", help="模式一次日 09:35 / 14:00 盘中状态核验")
    p1i.add_argument("--slot", choices=VALID_INTRADAY_SLOTS, default="0935", help="检查槽位：0935(前5分钟) 或 1400(午后底线)")
    p1i.add_argument("--date", default=None, help="目标交易日 YYYY-MM-DD（默认今日）")
    p1i.add_argument("--prev-date", default=None, help="可选显式指定前日涨停池日期 YYYY-MM-DD")
    p1i.add_argument("--mode", choices=("live", "post"), default="live", help="live=新浪实时快照(默认)，post=盘后全天日线复盘")
    p1i.add_argument("--stop-drop", type=float, default=DEFAULT_INTRADAY_STOP_DROP_PCT, help="开盘价回撤红线%%（默认 3.0）")
    p1i.add_argument("--no-auto-scan-prev", action="store_true", help="仅读取前日已归档 macd-cyq，不自动重算")
    p1i.add_argument("--save", action="store_true", help="原子归档 JSON+MD 到 data/reports/course-models/macd-cyq-intraday/")
    p1i.add_argument("--input-by", default="", help="归档审计请求者（使用 --save 时必填）")
    p1i.add_argument("--archive-root", default=str(DEFAULT_ARCHIVE_ROOT), help="归档根目录")
    p1i.add_argument("--json", action="store_true", help="以 JSON 格式输出")

    # 涨停次日放量大阴线突破 + 次日反包变体
    p3 = sub.add_parser("yin-break", help="涨停次日放量大阴线突破，跟踪首次收盘突破及次日反包")
    p3.add_argument("--date", default=None, help="目标交易日 YYYY-MM-DD（默认今日）")
    p3.add_argument("--astra", action="store_true", help="用 GPT-6.3 Astra 逐股复核过整根大阴线")
    p3.add_argument("--mode", choices=("post", "live"), default="post", help="post=盘后日线(默认)，live=盘中新浪实时快照")
    p3.add_argument("--watch-days", type=int, default=DEFAULT_YIN_WATCH_DAYS, help="等待首次收盘突破阴线最高价的交易日数（默认 40）")
    p3.add_argument("--min-limit-times", type=int, default=1, help="前置连板下限（默认 1，设为 2 可只看 2~3 板）")
    p3.add_argument("--max-limit-times", type=int, default=DEFAULT_YIN_MAX_LIMIT_TIMES, help="前置连板上限（默认 3）")
    p3.add_argument("--max-mv", type=float, default=DEFAULT_YIN_MAX_MV_BILLION, help="总市值上限亿元（默认 200，传 0 不限）")
    p3.add_argument("--min-body", type=float, default=DEFAULT_YIN_MIN_BODY_PCT, help="阴线实体最小跌幅%%（默认 3.0）")
    p3.add_argument("--min-vol-ratio", type=float, default=DEFAULT_YIN_MIN_VOL_RATIO, help="大阴线放量最小倍数（默认 2.0）")
    p3.add_argument("--min-break-pct", type=float, default=DEFAULT_YIN_MIN_BREAK_PCT, help="首次收盘站上大阴线高点当日须收阳且涨幅严格超过此值（默认 5%%），后续不补选")
    p3.add_argument("--save", action="store_true", help="原子归档 JSON+MD 到 data/reports/course-models/yin-break/")
    p3.add_argument("--input-by", default="", help="归档审计请求者（使用 --save 时必填）")
    p3.add_argument("--archive-root", default=str(DEFAULT_ARCHIVE_ROOT), help="归档根目录")
    p3.add_argument("--json", action="store_true", help="以 JSON 格式输出")

    # 查看本地归档
    p_show = sub.add_parser("show", help="只读查看本地已归档的模型报告")
    p_show.add_argument("model", choices=VALID_MODELS, help="模型名称：macd-cyq / amp-20cm / macd-cyq-intraday / yin-break")
    p_show.add_argument("--date", required=True, help="归档交易日 YYYY-MM-DD")
    p_show.add_argument("--slot", choices=VALID_INTRADAY_SLOTS, default=None, help="仅 macd-cyq-intraday 必填：0935 或 1400")
    p_show.add_argument("--archive-root", default=str(DEFAULT_ARCHIVE_ROOT), help="归档根目录")
    p_show.add_argument("--json", action="store_true", help="以 JSON 格式输出")

    # 历史回看
    p_bt = sub.add_parser("backtest", help="只读历史区间事实回看（统计命中数与次日/隔日 OHLC 表现）")
    p_bt.add_argument("model", choices=("macd-cyq", "amp-20cm", "yin-break"), help="模型名称：macd-cyq / amp-20cm / yin-break")
    p_bt.add_argument("--end-date", default=None, help="截止日期 YYYY-MM-DD（默认今日，含结算日）")
    p_bt.add_argument("--days", type=int, default=10, help="统计信号交易日数（yin-break 支持 1..260）")
    p_bt.add_argument("--dif-lookback", type=int, default=DEFAULT_DIF_LOOKBACK, help="仅 macd-cyq：DIF 新高回看日数")
    p_bt.add_argument("--min-profit", type=float, default=DEFAULT_MIN_PROFIT_RATIO, help="仅 macd-cyq：最低获利比例%%")
    p_bt.add_argument("--min-amp", type=float, default=DEFAULT_MIN_AMPLITUDE_20CM, help="仅 amp-20cm：最小振幅%%")
    p_bt.add_argument("--max-drop", type=float, default=DEFAULT_MAX_DROP_20CM, help="仅 amp-20cm：最大跌幅%%")
    p_bt.add_argument("--max-gain", type=float, default=None, help="仅 amp-20cm：可选涨幅上限%%（如 3.0）")
    p_bt.add_argument("--watch-days", type=int, default=DEFAULT_YIN_WATCH_DAYS, help="仅 yin-break：观察池开放日数")
    p_bt.add_argument("--min-limit-times", type=int, default=1, help="仅 yin-break：前置连板下限（默认 1）")
    p_bt.add_argument("--max-mv", type=float, default=DEFAULT_YIN_MAX_MV_BILLION, help="仅 yin-break：总市值上限亿元（0不限）")
    p_bt.add_argument("--min-vol-ratio", type=float, default=DEFAULT_YIN_MIN_VOL_RATIO, help="仅 yin-break：最小放量倍数")
    p_bt.add_argument("--json", action="store_true", help="以 JSON 格式输出")

    # 统一三模式年度验证入口（只读，含源码指纹/缺日账本/可执行状态机不变量自检）
    p_yv = sub.add_parser("yearly-validate", help="统一只读三模式年度验证（含源码指纹、缺日账本与可执行状态机）")
    p_yv.add_argument("--end-date", default=None, help="结算截止日期 YYYY-MM-DD（默认今日）")
    p_yv.add_argument("--days", type=int, default=240, help="信号开放日数（1..260，默认 240）")
    p_yv.add_argument("--cost-pct", type=float, default=0.20, help="双边交易成本与滑点%%（默认 0.20）")
    p_yv.add_argument("--input-by", default="", help="指定输出文件时须注明请求者")
    p_yv.add_argument("--json", action="store_true", help="以 JSON 输出")
    p_yv.add_argument("--output", default=None, help="可选：写入 JSON 文件路径（原子写，仅限显式指定路径）")
    p_yv.add_argument("--verbose", action="store_true", help="打印拉取进度")

    return parser


def run_macd_cyq(args: argparse.Namespace, *, tushare_provider: Any | None = None) -> int:
    if args.save and not str(args.input_by or "").strip():
        return _emit_error("使用 --save 写入本地归档时必须提供非空 --input-by", as_json=args.json)
    if not math.isfinite(args.max_conc_70) or not 0 <= args.max_conc_70 <= 100:
        return _emit_error("--max-conc-70 必须在 0..100 之间", as_json=args.json)
    if args.max_limit_times is not None and args.max_limit_times < 1:
        return _emit_error("--max-limit-times 必须为正整数", as_json=args.json)
    if args.days < 180 or args.days > 1500:
        return _emit_error("--days 必须在 180..1500 之间（默认双突破至少需要 141 根日 K）", as_json=args.json)
    if args.dif_lookback < 5 or args.dif_lookback > 250:
        return _emit_error("--dif-lookback 必须在 5..250 之间", as_json=args.json)
    if not math.isfinite(args.min_profit) or not (0.0 <= args.min_profit <= 100.0):
        return _emit_error("--min-profit 必须在 0..100 之间", as_json=args.json)
    if not math.isfinite(args.decay) or args.decay <= 0 or args.decay > 5.0:
        return _emit_error("--decay 必须在 (0, 5.0] 之间", as_json=args.json)
    try:
        ma_windows = _parse_ma_windows(args.ma_windows)
        day_iso = (
            normalize_trade_date(args.date)
            if args.date
            else datetime.now(_SHANGHAI).date().isoformat()
        )
        assert day_iso is not None
    except ValueError as exc:
        return _emit_error(str(exc), as_json=args.json)

    try:
        tp = tushare_provider if tushare_provider is not None else _init_tushare_provider()
    except Exception as exc:
        return _emit_error(str(exc), as_json=args.json)

    with without_standard_http_proxy():
        report = scan_macd_cyq_limit_up(
            tp,
            day_iso,
            dif_lookback=args.dif_lookback,
            ma_windows=ma_windows,
            min_profit_ratio=args.min_profit,
            max_conc_70=args.max_conc_70,
            require_dense=bool(args.require_dense),
            lookback_calendar_days=args.days,
            turnover_mode=args.turnover_mode,
            decay=args.decay,
            max_limit_times=args.max_limit_times,
            retrospective=day_iso < datetime.now(_SHANGHAI).date().isoformat(),
        )

    if args.astra:
        shape_review.review_batch({"macd-cyq": report})
    md = render_macd_cyq_markdown(report)
    receipt = None
    if args.save:
        receipt = archive_course_model_report(
            report,
            md,
            input_by=args.input_by,
            archive_root=Path(args.archive_root),
        )

    if args.json:
        payload: dict[str, Any] = {"report": report}
        if receipt is not None:
            payload["archive"] = receipt
        print(json.dumps(payload, ensure_ascii=False, indent=2))
    else:
        print(md)
        if receipt is not None:
            print(f"\n[已原子归档] {receipt['json_path']} | {receipt['md_path']}")

    return _exit_code(report)


def run_amp_20cm(
    args: argparse.Namespace,
    *,
    tushare_provider: Any | None = None,
    sina_provider: Any | None = None,
) -> int:
    if args.save and not str(args.input_by or "").strip():
        return _emit_error("使用 --save 写入本地归档时必须提供非空 --input-by", as_json=args.json)
    if args.max_gain is not None and not math.isfinite(args.max_gain):
        return _emit_error("--max-gain 必须为有限数", as_json=args.json)
    if not math.isfinite(args.min_amp) or args.min_amp < 0:
        return _emit_error("--min-amp 必须为非负有限数", as_json=args.json)
    if not math.isfinite(args.max_drop) or args.max_drop < 0 or args.max_drop > 25:
        return _emit_error("--max-drop 必须在 0..25 之间", as_json=args.json)
    try:
        day_iso = (
            normalize_trade_date(args.date)
            if args.date
            else datetime.now(_SHANGHAI).date().isoformat()
        )
        assert day_iso is not None
        prev_iso = normalize_trade_date(args.prev_date) if args.prev_date else None
    except ValueError as exc:
        return _emit_error(str(exc), as_json=args.json)

    try:
        tp = tushare_provider if tushare_provider is not None else _init_tushare_provider()
        sp = sina_provider if sina_provider is not None else (_init_sina_provider() if args.mode == "live" else None)
    except Exception as exc:
        return _emit_error(str(exc), as_json=args.json)

    with without_standard_http_proxy():
        report = scan_20cm_amplitude(
            tp,
            day_iso,
            mode=args.mode,
            sina_provider=sp,
            prev_trade_date=prev_iso,
            min_amplitude=args.min_amp,
            max_drop=args.max_drop,
            max_gain=args.max_gain,
            exclude_limit_up=not bool(args.include_limit_up),
        )

    md = render_20cm_amplitude_markdown(report)
    receipt = None
    if args.save:
        receipt = archive_course_model_report(
            report,
            md,
            input_by=args.input_by,
            archive_root=Path(args.archive_root),
        )

    if args.json:
        payload: dict[str, Any] = {"report": report}
        if receipt is not None:
            payload["archive"] = receipt
        print(json.dumps(payload, ensure_ascii=False, indent=2))
    else:
        print(md)
        if receipt is not None:
            print(f"\n[已原子归档] {receipt['json_path']} | {receipt['md_path']}")

    return _exit_code(report)


def run_macd_cyq_intraday(
    args: argparse.Namespace,
    *,
    tushare_provider: Any | None = None,
    sina_provider: Any | None = None,
) -> int:
    if args.save and not str(args.input_by or "").strip():
        return _emit_error("使用 --save 写入本地归档时必须提供非空 --input-by", as_json=args.json)
    if not math.isfinite(args.stop_drop) or args.stop_drop <= 0 or args.stop_drop >= 20:
        return _emit_error("--stop-drop 必须在 (0, 20) 之间", as_json=args.json)
    try:
        day_iso = (
            normalize_trade_date(args.date)
            if args.date
            else datetime.now(_SHANGHAI).date().isoformat()
        )
        assert day_iso is not None
        prev_iso = normalize_trade_date(args.prev_date) if args.prev_date else None
    except ValueError as exc:
        return _emit_error(str(exc), as_json=args.json)

    try:
        tp = tushare_provider if tushare_provider is not None else _init_tushare_provider()
        sp = sina_provider if sina_provider is not None else (_init_sina_provider() if args.mode == "live" else None)
    except Exception as exc:
        return _emit_error(str(exc), as_json=args.json)

    with without_standard_http_proxy():
        report = scan_macd_cyq_intraday(
            tp,
            day_iso,
            slot=args.slot,
            mode=args.mode,
            sina_provider=sp,
            prev_trade_date=prev_iso,
            archive_root=Path(args.archive_root),
            auto_scan_prev=not bool(args.no_auto_scan_prev),
            stop_drop_pct=args.stop_drop,
        )

    md = render_macd_cyq_intraday_markdown(report)
    receipt = None
    if args.save:
        receipt = archive_course_model_report(
            report,
            md,
            input_by=args.input_by,
            archive_root=Path(args.archive_root),
        )

    if args.json:
        payload: dict[str, Any] = {"report": report}
        if receipt is not None:
            payload["archive"] = receipt
        print(json.dumps(payload, ensure_ascii=False, indent=2))
    else:
        print(md)
        if receipt is not None:
            print(f"\n[已原子归档] {receipt['json_path']} | {receipt['md_path']}")

    return _exit_code(report)


def run_yin_break(
    args: argparse.Namespace,
    *,
    tushare_provider: Any | None = None,
    sina_provider: Any | None = None,
) -> int:
    if args.save and not str(args.input_by or "").strip():
        return _emit_error("使用 --save 写入本地归档时必须提供非空 --input-by", as_json=args.json)
    try:
        max_mv = None if args.max_mv == 0 else args.max_mv
        validate_yin_params(args.watch_days, max_mv, args.min_vol_ratio, args.max_limit_times,
                            args.min_body, args.min_break_pct, args.min_limit_times)
        day_iso = (
            normalize_trade_date(args.date)
            if args.date
            else datetime.now(_SHANGHAI).date().isoformat()
        )
        assert day_iso is not None
    except ValueError as exc:
        return _emit_error(str(exc), as_json=args.json)

    try:
        tp = tushare_provider if tushare_provider is not None else _init_tushare_provider()
        sp = sina_provider if sina_provider is not None else (_init_sina_provider() if args.mode == "live" else None)
    except Exception as exc:
        return _emit_error(str(exc), as_json=args.json)

    with without_standard_http_proxy():
        report = scan_yin_break(
            tp,
            day_iso,
            history_root=Path(args.archive_root) / ".cache" if args.save else None,
            history_actor=args.input_by if args.save else None,
            mode=args.mode,
            sina_provider=sp,
            watch_days=args.watch_days,
            min_limit_times=args.min_limit_times,
            max_limit_times=args.max_limit_times,
            max_mv_billion=max_mv,
            min_body_pct=args.min_body,
            min_vol_ratio=args.min_vol_ratio,
            min_break_pct=args.min_break_pct,
        )

    if args.astra:
        shape_review.review_batch({"yin-break": report})
    md = render_yin_break_markdown(report)
    receipt = None
    if args.save:
        receipt = archive_course_model_report(
            report,
            md,
            input_by=args.input_by,
            archive_root=Path(args.archive_root),
        )

    if args.json:
        payload: dict[str, Any] = {"report": report}
        if receipt is not None:
            payload["archive"] = receipt
        print(json.dumps(payload, ensure_ascii=False, indent=2))
    else:
        print(md)
        if receipt is not None:
            print(f"\n[已原子归档] {receipt['json_path']} | {receipt['md_path']}")

    return _exit_code(report)


def run_show(args: argparse.Namespace) -> int:
    try:
        envelope = load_archived_course_model_report(
            args.model,
            args.date,
            slot=args.slot,
            archive_root=Path(args.archive_root),
        )
    except Exception as exc:
        return _emit_error(str(exc), as_json=args.json)

    if args.json:
        print(json.dumps(envelope, ensure_ascii=False, indent=2))
    else:
        rep = envelope["report"]
        if args.model == "macd-cyq":
            print(render_macd_cyq_markdown(rep))
        elif args.model == "macd-cyq-intraday":
            print(render_macd_cyq_intraday_markdown(rep))
        elif args.model == "yin-break":
            print(render_yin_break_markdown(rep))
        else:
            print(render_20cm_amplitude_markdown(rep))
        print(
            f"\n[归档元数据] input_by={envelope.get('input_by')} | "
            f"archived_at={envelope.get('archived_at')} | sha256={envelope.get('content_sha256')[:12]}..."
        )
    return _exit_code(envelope["report"])


def run_backtest(args: argparse.Namespace, *, tushare_provider: Any | None = None) -> int:
    if (not 0 <= args.min_profit <= 100 or not 5 <= args.dif_lookback <= 250
            or not 0 <= args.max_drop <= 25 or not math.isfinite(args.min_amp) or args.min_amp < 0
            or (args.max_gain is not None and not math.isfinite(args.max_gain))):
        return _emit_error("回测参数超出范围或非有限数", as_json=args.json)
    try:
        if args.model == "yin-break":
            max_mv = None if args.max_mv == 0 else args.max_mv
            validate_yin_params(args.watch_days, max_mv, args.min_vol_ratio)
            if not 1 <= args.days <= 260:
                raise ValueError("days 必须在 1..260 之间")
        end_iso = (
            normalize_trade_date(args.end_date)
            if args.end_date
            else datetime.now(_SHANGHAI).date().isoformat()
        )
        assert end_iso is not None
    except ValueError as exc:
        return _emit_error(str(exc), as_json=args.json)

    try:
        tp = tushare_provider if tushare_provider is not None else _init_tushare_provider()
    except Exception as exc:
        return _emit_error(str(exc), as_json=args.json)

    try:
        with without_standard_http_proxy():
            if args.model == "amp-20cm":
                result = backtest_20cm_amplitude(
                    tp,
                    end_date=end_iso,
                    days=args.days,
                    min_amplitude=args.min_amp,
                    max_drop=args.max_drop,
                    max_gain=args.max_gain,
                )
            elif args.model == "yin-break":
                result = backtest_yin_break(
                    tp,
                    end_date=end_iso,
                    days=args.days,
                    watch_days=args.watch_days,
                    min_limit_times=args.min_limit_times,
                    max_mv_billion=max_mv,
                    min_vol_ratio=args.min_vol_ratio,
                )
            else:
                result = backtest_macd_cyq_limit_up(
                    tp,
                    end_date=end_iso,
                    days=args.days,
                    dif_lookback=args.dif_lookback,
                    min_profit_ratio=args.min_profit,
                )
    except Exception as exc:
        return _emit_error(str(exc), as_json=args.json)

    if args.json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
    else:
        if args.model == "yin-break":
            print(render_yin_break_backtest_markdown(result))
        else:
            print(render_backtest_markdown(result))
    return _exit_code(result)


def _exit_code(result):
    if result.get("astra", {}).get("status") == "partial":
        return 2
    return {"source_failed": 1, "partial": 2}.get(result["status"], 0)


def run_yearly_validate(args: argparse.Namespace, *, tushare_provider: Any | None = None) -> int:
    if args.output and not args.input_by.strip():
        return _emit_error("使用 --output 须提供 --input-by", as_json=args.json)
    if not 1 <= args.days <= 260 or not math.isfinite(args.cost_pct) or not 0.0 <= args.cost_pct < 10.0:
        return _emit_error("yearly-validate 参数非法（days 1..260, cost-pct [0, 10)）", as_json=True)
    try:
        end_iso = (
            normalize_trade_date(args.end_date)
            if args.end_date
            else datetime.now(_SHANGHAI).date().isoformat()
        )
        assert end_iso is not None
    except ValueError as exc:
        return _emit_error(str(exc), as_json=True)

    try:
        tp = tushare_provider if tushare_provider is not None else _init_tushare_provider()
    except Exception as exc:
        return _emit_error(str(exc), as_json=True)

    with without_standard_http_proxy():
        result = run_yearly_validation(
            tp,
            end_date=end_iso,
            days=args.days,
            cost_pct=args.cost_pct,
            verbose=bool(args.verbose),
        )

    if args.output:
        result["input_by"] = args.input_by.strip()
        out_path = Path(args.output)
        _atomic_write_text(out_path, json.dumps(result, ensure_ascii=False))
        print(
            json.dumps(
                {
                    "status": result["status"],
                    "output": str(out_path),
                    "input_by": result["input_by"],
                    "schema": result["schema"],
                    "window": result["window"],
                    "invariants": result["invariants"],
                    "excluded_days": [x["date"] for x in result["excluded_days_ledger"]],
                    "m1_meta": result["m1_meta"],
                    "m2_meta": result["m2_meta"],
                    "m3_breakouts": len(result["m3_breakouts"]),
                    "m3_dojis": len(result["m3_dojis"]),
                },
                ensure_ascii=False,
                indent=2,
            )
        )
    else:
        print(json.dumps(result, ensure_ascii=False, indent=2))
    return _exit_code(result)


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        if args.command == "yearly-validate":
            return run_yearly_validate(args)
        if args.command == "macd-cyq":
            return run_macd_cyq(args)
        if args.command == "amp-20cm":
            return run_amp_20cm(args)
        if args.command == "macd-cyq-intraday":
            return run_macd_cyq_intraday(args)
        if args.command == "yin-break":
            return run_yin_break(args)
        if args.command == "show":
            return run_show(args)
        if args.command == "backtest":
            return run_backtest(args)
    except (ValueError, RuntimeError, OSError) as exc:
        return _emit_error(str(exc), as_json=args.json)
    return _emit_error(f"未知子命令: {args.command}", as_json=getattr(args, "json", False))


if __name__ == "__main__":
    raise SystemExit(main())
