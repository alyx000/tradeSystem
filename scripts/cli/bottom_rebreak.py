"""CLI：低位放量换手、缩量挖坑、均线收敛后的再次突破观察。

  bottom-rebreak daily [--date YYYY-MM-DD] [--min-pct N] [--min-amount N]
                       [--dry-run] [--no-push]

只读扫描；不写 SQLite、持仓池、关注池、TradeDraft 或 TradePlan。
"""
from __future__ import annotations

import argparse
import datetime
import logging
import sys
from zoneinfo import ZoneInfo

from db.connection import get_readonly_connection
from services.bottom_rebreak import constants as C
from services.bottom_rebreak import renderer, scanner

logger = logging.getLogger(__name__)


def _non_negative_float(raw: str) -> float:
    try:
        value = float(raw)
    except ValueError as exc:
        raise argparse.ArgumentTypeError("必须为非负数") from exc
    if value < 0:
        raise argparse.ArgumentTypeError("必须为非负数")
    return value


def register_subparser(subparsers: argparse._SubParsersAction) -> None:
    parser = subparsers.add_parser("bottom-rebreak", help="低位换手、缩量挖坑后的再次突破观察")
    sub = parser.add_subparsers(dest="bottom_rebreak_command")
    daily = sub.add_parser("daily", help="扫描最近完整交易日的形态状态")
    daily.add_argument("--date", default=None, help="交易日 YYYY-MM-DD（默认今天）")
    daily.add_argument("--min-pct", type=_non_negative_float, default=C.DEFAULT_MIN_PCT,
                       help=f"最近四日粗筛最低涨幅（默认 {C.DEFAULT_MIN_PCT}%）")
    daily.add_argument("--min-amount", type=_non_negative_float, default=C.DEFAULT_MIN_AMOUNT_YI,
                       help=f"最近四日粗筛最低成交额，亿元（默认 {C.DEFAULT_MIN_AMOUNT_YI}）")
    daily.add_argument("--dry-run", action="store_true", help="仅打印，不落报告、不推送")
    daily.add_argument("--no-push", action="store_true", help="落报告但不推送")


def handle_command(config: dict, args: argparse.Namespace) -> int:
    if getattr(args, "bottom_rebreak_command", None) != "daily":
        print("用法：python main.py bottom-rebreak daily [...]", file=sys.stderr)
        return 2
    return _run_daily(config, args)


def _run_daily(config: dict, args: argparse.Namespace) -> int:
    from main import setup_providers
    from utils.network_env import without_standard_http_proxy

    conn = get_readonly_connection()
    try:
        now = datetime.datetime.now(ZoneInfo("Asia/Shanghai"))
        date = args.date or now.date().isoformat()
        try:
            parsed_date = datetime.date.fromisoformat(date)
        except ValueError:
            logger.error("[bottom-rebreak] 非法日期：%s", date)
            return 2
        if parsed_date > now.date() or (
            parsed_date == now.date() and (now.hour, now.minute) < (15, 30)
        ):
            logger.error("[bottom-rebreak] %s 尚未成为已收盘交易日（上海 15:30 安全线）", date)
            return 2

        # 只读日历门：不借守卫隐式 upsert 日历；缺口直接 fail-closed。
        calendar_row = conn.execute(
            "SELECT is_open FROM trade_calendar WHERE date=?", (date,),
        ).fetchone()
        if calendar_row is None:
            logger.error("[bottom-rebreak] %s 缺少只读交易日历事实", date)
            return 2
        if not bool(calendar_row[0]):
            logger.info("[bottom-rebreak] %s 为非交易日，跳过（不落报告、不推送）", date)
            return 0
        with without_standard_http_proxy():
            registry = setup_providers(config)
            registry.initialize_all()
            result = scanner.run_daily(
                conn, registry, date,
                min_pct=args.min_pct,
                min_amount_yi=args.min_amount,
            )
    finally:
        conn.close()

    markdown = renderer.render_daily(result)
    print(markdown)
    incomplete = result.get("status") in {"partial", "source_failed"}
    if args.dry_run:
        logger.info("[bottom-rebreak] dry-run 完成，未落报告/未推送")
        return 1 if incomplete else 0

    try:
        path = renderer.write_report(markdown, date)
        logger.info("[bottom-rebreak] 报告已写入 %s", path)
    except Exception:  # noqa: BLE001 - 故障报告也要尽可能推送
        logger.exception("[bottom-rebreak] 报告落盘失败")
        if incomplete and not args.no_push:
            _push_to_dingtalk(f"低位换手再突破数据源失败 · {date}", markdown)
        raise

    if incomplete:
        if not args.no_push:
            label = "数据源失败" if result.get("status") == "source_failed" else "数据不完整"
            _push_to_dingtalk(f"低位换手再突破{label} · {date}", markdown)
        return 1
    if args.no_push:
        logger.info("[bottom-rebreak] --no-push：已落报告，未推送")
        return 0
    return 0 if _push_to_dingtalk(f"低位换手再突破观察 · {date}", markdown) else 1


def _push_to_dingtalk(title: str, markdown: str) -> bool:
    from pushers.dingtalk_pusher import DingTalkPusher

    pusher = DingTalkPusher(config={})
    if not pusher.initialize():
        logger.error("[bottom-rebreak] DingTalk pusher 未启用，跳过推送")
        return False
    ok = pusher.send_markdown(title=title, content=markdown)
    logger.info("[bottom-rebreak] 推送%s", "成功" if ok else "失败")
    return bool(ok)
