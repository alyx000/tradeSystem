"""CLI: 形态篇选股形态观察清单。

  pattern-scan daily [--date YYYY-MM-DD] [--top-k N] [--top-concepts N]
                     [--dry-run] [--no-push]

主线板块内筛「均线多头排列 + MACD 零上金叉/运行 + 阳放阴缩 + 未加速」四条件共振。
复用串阳首阴同日主线裁决，四条个股条件按行情计算。
"""
from __future__ import annotations

import argparse
import datetime
import logging
import sys

from db.connection import get_connection
from services.pattern_scan import renderer, scanner

logger = logging.getLogger(__name__)


def _positive_int(raw: str) -> int:
    try:
        v = int(raw)
    except ValueError as exc:
        raise argparse.ArgumentTypeError("必须为正整数") from exc
    if v <= 0:
        raise argparse.ArgumentTypeError("必须为正整数")
    return v


def register_subparser(subparsers: argparse._SubParsersAction) -> None:
    ps = subparsers.add_parser("pattern-scan", help="形态篇选股形态观察清单")
    sub = ps.add_subparsers(dest="pattern_scan_command")

    daily = sub.add_parser("daily", help="扫描主线板块内四条件共振的个股")
    daily.add_argument("--date", default=None, help="交易日 YYYY-MM-DD（默认今天）")
    daily.add_argument("--top-k", type=_positive_int,
                       help="按串阳首阴报告顺序最多取 K 个入选行业（默认全取）")
    daily.add_argument("--top-concepts", type=_positive_int,
                       help="按串阳首阴报告顺序最多取 N 个入选概念（默认全取）")
    daily.add_argument("--dry-run", action="store_true", help="仅打印，不落报告、不推送")
    daily.add_argument("--no-push", action="store_true", help="落报告但不推送")
    daily.add_argument("--input-by", default="manual", help="请求者（记录运行日志）")


def handle_command(config: dict, args: argparse.Namespace) -> None:
    sub = getattr(args, "pattern_scan_command", None)
    if sub == "daily":
        _run_daily(config, args)
    else:
        print("用法：python main.py pattern-scan daily [...]", file=sys.stderr)
        sys.exit(2)


def _today() -> str:
    return datetime.date.today().isoformat()


def _run_daily(config: dict, args: argparse.Namespace) -> None:
    from main import setup_providers
    from utils.network_env import without_standard_http_proxy
    from utils.trade_date import is_non_trading_day

    date = args.date or _today()
    logger.info("[pattern-scan daily] date=%s input_by=%s", date,
                getattr(args, "input_by", "manual"))
    conn = get_connection()
    try:
        with without_standard_http_proxy():
            registry = setup_providers(config)
            registry.initialize_all()
            if not args.dry_run and is_non_trading_day(conn, registry, date):
                logger.warning("⚠️ %s 为非交易日，跳过形态扫描（不落报告、不推送）", date)
                return
            result = scanner.run_daily(
                registry, date,
                top_k=args.top_k,
                top_concepts=args.top_concepts,
            )
    finally:
        conn.close()

    md = renderer.render_daily(result)
    print(md)
    source_failed = result.get("status") == "source_failed"
    partial = result.get("status") == "partial"
    if partial:
        logger.warning("[pattern-scan daily] 部分覆盖，已判定 %s/%s，只报告可核验样本",
                       result["evaluated_count"], result["universe_count"])
    if args.dry_run:
        logger.info("[pattern-scan daily] dry-run 完成，未落报告/未推送")
        if source_failed:
            raise SystemExit(1)
        return

    try:
        path = renderer.write_report(md, date)
        logger.info("[pattern-scan daily] 报告已写入 %s", path)
    except Exception:  # noqa: BLE001 - source_failed 即使落盘失败也要告警
        logger.exception("[pattern-scan daily] 报告落盘失败")
        if source_failed and not args.no_push:
            _push_to_dingtalk(f"形态篇扫描数据源失败 · {date}", renderer.render_dingtalk(result))
        raise
    if source_failed:
        logger.error("[pattern-scan daily] %s 数据源失败，未完成扫描", date)
        if args.no_push:
            logger.info("[pattern-scan daily] --no-push：失败报告已落盘，未推送")
            raise SystemExit(1)
        _push_to_dingtalk(f"形态篇扫描数据源失败 · {date}", renderer.render_dingtalk(result))
        raise SystemExit(1)
    if args.no_push:
        logger.info("[pattern-scan daily] --no-push：已落报告，未推送")
        return
    title = "形态篇扫描部分覆盖" if partial else "形态篇选股观察清单"
    ok = _push_to_dingtalk(f"{title} · {date}", renderer.render_dingtalk(result))
    if not ok:
        logger.error("[pattern-scan daily] %s 推送失败", date)
        raise SystemExit(1)


def _push_to_dingtalk(title: str, markdown: str) -> bool:
    from pushers.dingtalk_pusher import DingTalkPusher

    pusher = DingTalkPusher(config={})
    if not pusher.initialize():
        logger.error("[pattern-scan] DingTalk pusher 未启用（缺 env DINGTALK_WEBHOOK_TOKEN/SECRET），跳过推送")
        return False
    ok = pusher.send_markdown(title=title, content=markdown)
    logger.info("[pattern-scan] 推送 %s", "成功" if ok else "失败")
    return bool(ok)
