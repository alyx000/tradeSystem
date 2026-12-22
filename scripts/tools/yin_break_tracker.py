"""课程模式三（涨停次日放量大阴线突破）盘后跨日跟踪 CLI。

纯本地研究与看板工具：不写 SQLite 业务表、不推送钉钉、不入关注池或交易计划。

用法示例：
  # 历史冷启动预览（默认不落盘）
  scripts/project-python -B scripts/tools/yin_break_tracker.py rebuild --end-date 2026-12-22 --days 15

  # 历史冷启动并保存本地快照 / Markdown / 交互式 HTML 看板
  scripts/project-python -B scripts/tools/yin_break_tracker.py rebuild --end-date 2026-12-22 --days 15 --save --input-by USER --no-push

  # 单日盘后增量更新（复用前一日快照与当日 20:15/yin-break 突破结果）
  scripts/project-python -B scripts/tools/yin_break_tracker.py update --date 2026-12-23 --save --input-by USER --no-push

  # 纯只读查询当前活跃池或单只股票轨迹（绝不联网、绝不写文件）
  scripts/project-python -B scripts/tools/yin_break_tracker.py status
  scripts/project-python -B scripts/tools/yin_break_tracker.py status --code 603069.SH --json
"""
from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

SCRIPT_DIR = Path(__file__).resolve().parents[1]
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from providers.tencent_provider import normalize_trade_date
from services.course_model_scanner import DEFAULT_ARCHIVE_ROOT
from services.yin_break_tracker.report import render_html, render_markdown
from services.yin_break_tracker.rules import (
    DEFAULT_ARCHIVE_RETENTION_DAYS,
    DEFAULT_EXTENDED_MAX_DAYS,
    DEFAULT_MA10_BREAK_DAYS,
    DEFAULT_MAX_TRACK_DAYS,
    DEFAULT_YIN_OPEN_BREAK_DAYS,
)
from services.yin_break_tracker.service import (
    rebuild_tracker,
    summarize_status_text,
    update_tracker,
)
from services.yin_break_tracker.store import (
    DEFAULT_TRACKER_ROOT,
    load_latest_snapshot,
    load_snapshot,
    save_tracker_bundle,
)
from tools.course_models import _init_tushare_provider
from utils.network_env import without_standard_http_proxy

_SHANGHAI = ZoneInfo("Asia/Shanghai")


def _emit_error(message: str, *, as_json: bool) -> int:
    if as_json:
        print(json.dumps({"status": "error", "error": message}, ensure_ascii=False, indent=2))
    else:
        print(f"[失败] {message}", file=sys.stderr)
    return 2


def _add_common_rule_args(p: argparse.ArgumentParser) -> None:
    p.add_argument("--max-track-days", type=int, default=DEFAULT_MAX_TRACK_DAYS, help="基础最大跟踪有效交易日数（默认 15）")
    p.add_argument("--extended-max-days", type=int, default=DEFAULT_EXTENDED_MAX_DAYS, help="强势顺延上限有效交易日数（默认 30）")
    p.add_argument("--yin-open-break-days", type=int, default=DEFAULT_YIN_OPEN_BREAK_DAYS, help="连续跌破阴线实体上沿退出天数（默认 2）")
    p.add_argument("--ma10-break-days", type=int, default=DEFAULT_MA10_BREAK_DAYS, help="连续同时跌破 MA10 与阴高退出天数（默认 2）")
    p.add_argument("--no-variants", action="store_true", help="仅跟踪标准突破，排除一字板大阴次日反包变体")
    p.add_argument("--archive-retention-days", type=int, default=DEFAULT_ARCHIVE_RETENTION_DAYS, help="历史已退出归档保留开放日数（默认 60）")
    p.add_argument("--no-selection-risk", action="store_true", help="关闭选股风控过滤（仅限离线隔离调试）")
    p.add_argument("--save", action="store_true", help="原子保存快照 JSON、Markdown 与交互式 HTML 看板")
    p.add_argument("--input-by", default="", help="归档审计请求者（使用 --save 时必填）")
    p.add_argument("--no-push", action="store_true", help="兼容参数；本工具始终不推送外部通知")
    p.add_argument("--tracker-root", default=str(DEFAULT_TRACKER_ROOT), help="跟踪归档根目录")
    p.add_argument("--course-root", default=str(DEFAULT_ARCHIVE_ROOT), help="课程模型归档根目录")
    p.add_argument("--json", action="store_true", help="以 JSON 格式输出")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="课程模式三（涨停次日放量大阴线突破）盘后跨日跟踪 CLI（纯本地研究，不推送）"
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p_upd = sub.add_parser("update", help="按指定开放日增量更新跟踪池")
    p_upd.add_argument("--date", default=None, help="目标交易日 YYYY-MM-DD（默认今日）")
    _add_common_rule_args(p_upd)

    p_reb = sub.add_parser("rebuild", help="离线冷启动/区间回放重建最近 N 个开放日跟踪池")
    p_reb.add_argument("--end-date", default=None, help="截止交易日 YYYY-MM-DD（默认今日）")
    p_reb.add_argument("--days", type=int, default=DEFAULT_MAX_TRACK_DAYS, help="回放开放日数（1..60，默认 15）")
    _add_common_rule_args(p_reb)

    p_st = sub.add_parser("status", help="纯只读查询已归档跟踪池与单股轨迹")
    p_st.add_argument("--date", default=None, help="指定交易日 YYYY-MM-DD（默认最新快照）")
    p_st.add_argument("--code", default=None, help="按股票代码过滤（如 603069 或 603069.SH）")
    p_st.add_argument("--include-exited", action="store_true", help="JSON 输出中包含已退出归档明细")
    p_st.add_argument("--tracker-root", default=str(DEFAULT_TRACKER_ROOT), help="跟踪归档根目录")
    p_st.add_argument("--json", action="store_true", help="以 JSON 格式输出")

    return parser


def _handle_update_or_rebuild(
    args: argparse.Namespace,
    *,
    is_rebuild: bool,
    tushare_provider: Any | None = None,
) -> int:
    if args.save and not str(args.input_by or "").strip():
        return _emit_error("使用 --save 写入本地归档时必须提供非空 --input-by", as_json=args.json)
    if args.save and args.no_selection_risk:
        target_root = Path(args.tracker_root).resolve()
        default_root = Path(DEFAULT_TRACKER_ROOT).resolve()
        if target_root == default_root:
            return _emit_error(
                "禁止在使用 --no-selection-risk 时写入默认正式目录，请显式指定独立的 --tracker-root",
                as_json=args.json,
            )
    raw_date = args.end_date if is_rebuild else args.date
    try:
        day_iso = (
            normalize_trade_date(raw_date)
            if raw_date
            else datetime.now(_SHANGHAI).date().isoformat()
        )
        assert day_iso is not None
    except ValueError as exc:
        return _emit_error(str(exc), as_json=args.json)

    try:
        tp = tushare_provider if tushare_provider is not None else _init_tushare_provider()
    except Exception as exc:
        return _emit_error(str(exc), as_json=args.json)

    tracker_root = Path(args.tracker_root)
    course_root = Path(args.course_root)
    actor = str(args.input_by or "USER").strip() or "USER"

    try:
        with without_standard_http_proxy():
            if is_rebuild:
                snapshot = rebuild_tracker(
                    tp,
                    day_iso,
                    days=args.days,
                    course_root=course_root,
                    input_by=actor,
                    use_selection_risk=not args.no_selection_risk,
                    max_track_days=args.max_track_days,
                    extended_max_days=args.extended_max_days,
                    yin_open_break_days=args.yin_open_break_days,
                    ma10_break_days=args.ma10_break_days,
                    include_variants=not args.no_variants,
                    archive_retention_days=args.archive_retention_days,
                )
            else:
                snapshot = update_tracker(
                    tp,
                    day_iso,
                    tracker_root=tracker_root,
                    course_root=course_root,
                    origin="manual_update",
                    input_by=actor,
                    use_selection_risk=not args.no_selection_risk,
                    max_track_days=args.max_track_days,
                    extended_max_days=args.extended_max_days,
                    yin_open_break_days=args.yin_open_break_days,
                    ma10_break_days=args.ma10_break_days,
                    include_variants=not args.no_variants,
                    archive_retention_days=args.archive_retention_days,
                )
    except Exception as exc:
        return _emit_error(str(exc), as_json=args.json)

    md_text = render_markdown(snapshot)
    receipt = None
    if args.save:
        if snapshot.get("chain_broken"):
            return _emit_error(
                f"历史跟踪链缺失严格前驱快照 {snapshot.get('prev_trade_date')}，已阻止写入（最近有效快照：{snapshot.get('last_valid_snapshot_date')}）",
                as_json=args.json,
            )
        html_text = render_html(snapshot)
        try:
            receipt = save_tracker_bundle(
                snapshot,
                md_text,
                html_text,
                root=tracker_root,
                input_by=args.input_by,
            )
        except Exception as exc:
            return _emit_error(str(exc), as_json=args.json)

    if args.json:
        payload: dict[str, Any] = {"snapshot": snapshot}
        if receipt is not None:
            payload["archive"] = receipt
        print(json.dumps(payload, ensure_ascii=False, indent=2))
    else:
        print(md_text)
        if receipt is not None:
            print(f"[归档完成] HTML看板: {receipt.get('index_path') or receipt.get('view_path')}")
            print(f"[归档完成] 快照JSON: {receipt['snapshot_path']}")
            print(f"[归档完成] 盘后报告: {receipt['report_path']}")

    return 0 if snapshot["status"] in ("complete", "empty") else 2


def _handle_status(args: argparse.Namespace) -> int:
    root = Path(args.tracker_root)
    try:
        if args.date:
            day_iso = normalize_trade_date(args.date)
            assert day_iso is not None
            snapshot = load_snapshot(day_iso, root=root)
        else:
            snapshot = load_latest_snapshot(root=root)
            if snapshot is None:
                return _emit_error(f"尚未生成任何跟踪快照（目录：{root}）", as_json=args.json)
    except Exception as exc:
        return _emit_error(str(exc), as_json=args.json)

    if args.json:
        out = dict(snapshot)
        if args.code:
            needle = str(args.code).strip().upper()
            out["active_items"] = [
                it for it in out.get("active_items") or [] if needle in str(it.get("ts_code", "")).upper()
            ]
            out["exited_today"] = [
                it for it in out.get("exited_today") or [] if needle in str(it.get("ts_code", "")).upper()
            ]
            out["archived_items"] = [
                it for it in out.get("archived_items") or [] if needle in str(it.get("ts_code", "")).upper()
            ]
        if not args.include_exited and not args.code:
            out.pop("archived_items", None)
        print(json.dumps(out, ensure_ascii=False, indent=2))
    else:
        print(summarize_status_text(snapshot, filter_code=args.code))
    return 0 if snapshot.get("status") in ("complete", "empty") else 2


def main(argv: list[str] | None = None, *, tushare_provider: Any | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.command == "update":
        return _handle_update_or_rebuild(args, is_rebuild=False, tushare_provider=tushare_provider)
    if args.command == "rebuild":
        return _handle_update_or_rebuild(args, is_rebuild=True, tushare_provider=tushare_provider)
    if args.command == "status":
        return _handle_status(args)
    return _emit_error(f"未知子命令: {args.command}", as_json=False)


if __name__ == "__main__":
    raise SystemExit(main())
