"""CLI: 成交额 Top20 板块集中度监控。

  volume-watch daily --input-by USER [--date YYYY-MM-DD] [--dry-run] [--no-push] [--refetch]
  volume-watch trend  [--date YYYY-MM-DD] [--days N]

daily:read-through 采集 + 申万打标 + 区间涨幅榜(成交额前50→申万二级板块榜 + 同花顺概念题材榜)
      + 落库 + 渲染 + 推钉钉(--dry-run 不落库仅打印;--no-push 落库+打印不推送,
      供历史回补避免重推历史日报;--refetch 强制重拉绕过 daily_market 陈旧缓存,回填历史用)。
trend:只读最近 N 日打印,不采集、不落库、不推送。
"""
from __future__ import annotations

import argparse
import datetime
import logging
import sys

from db.connection import get_connection, get_readonly_connection
from db.migrate import migrate
from services.volume_concentration import service

logger = logging.getLogger(__name__)

TREND_DAYS = 30


def _input_by(value: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise argparse.ArgumentTypeError("--input-by 必须是非空请求者")
    return value.strip()


def register_subparser(subparsers: argparse._SubParsersAction) -> None:
    vw = subparsers.add_parser("volume-watch", help="成交额 Top20 板块集中度(日报 / 趋势)")
    sub = vw.add_subparsers(dest="volume_watch_command")

    daily = sub.add_parser("daily", help="采集 + 落库 + 渲染 + 推钉钉")
    daily.add_argument("--input-by", required=True, type=_input_by, help="请求者审计：USER / launchd")
    daily.add_argument("--date", default=None, help="交易日 YYYY-MM-DD(默认今天)")
    daily.add_argument("--dry-run", action="store_true", help="不落库,仅打印 markdown,不推送")
    daily.add_argument("--no-push", action="store_true",
                       help="落库+打印,不推送钉钉(历史回补用,与 market-timing daily 三档语义对齐)")
    daily.add_argument("--refetch", action="store_true",
                       help="强制重拉 top20,绕过 daily_market 陈旧缓存(回填历史用)")

    trend = sub.add_parser("trend", help="只读打印最近 N 日趋势(不采集不推送)")
    trend.add_argument("--date", default=None, help="截止交易日 YYYY-MM-DD(默认今天)")
    trend.add_argument("--days", type=int, default=TREND_DAYS,
                       help=f"趋势窗口天数(默认 {TREND_DAYS})")

    repair = sub.add_parser("repair-capacity", help="从已核验归档补算目标日的容量趋势")
    repair.add_argument("--date", required=True, help="已有成交榜快照的交易日 YYYY-MM-DD")
    repair.add_argument("--archive", required=True, help="已核验的日线、复权因子 CSV")
    repair.add_argument("--input-by", required=True, type=_input_by, help="请求者审计")
    repair.add_argument("--dry-run", action="store_true", help="仅校验、预览，不落库")


def handle_command(config: dict, args: argparse.Namespace) -> None:
    sub = getattr(args, "volume_watch_command", None)
    if sub == "daily":
        _run_daily(config, args)
    elif sub == "trend":
        _run_trend(config, args)
    elif sub == "repair-capacity":
        _repair_capacity(args)
    else:
        print("用法:python main.py volume-watch daily|trend|repair-capacity",
              file=sys.stderr)
        sys.exit(2)


def _today() -> str:
    return datetime.date.today().isoformat()


def _repair_capacity(args: argparse.Namespace) -> None:
    from services.volume_concentration.capacity_repair import repair

    connect = get_readonly_connection if args.dry_run else get_connection
    conn = connect()
    try:
        block = repair(conn, args.date, args.archive, input_by=args.input_by, persist=not args.dry_run)
    except (OSError, ValueError) as exc:
        raise SystemExit(str(exc)) from exc
    finally:
        conn.close()
    print(f"{args.date} 容量趋势 {block['status']}，可计算 {block['complete_count']}/{block['total_count']}。")


def _run_daily(config: dict, args: argparse.Namespace) -> None:
    from main import setup_providers

    input_by = _input_by(getattr(args, "input_by", None))
    date = args.date or _today()
    registry = setup_providers(config)
    registry.initialize_all()  # 必须:register 不自动初始化,漏了则所有 provider 调用返 provider_not_initialized
    conn = get_connection()
    try:
        migrate(conn)  # 必须:对齐全仓库约定(每个写库命令连库后即 migrate),保证 v34 gain_universe_json 列存在,否则老库 save 崩
        # 非交易日守卫(仅 persist 模式):节假日数据源常返上一交易日陈旧数据按当日落库+误推送。
        # --dry-run 业务数据 persist=False 且不推送,故守卫豁免(也避免守卫的日历预取写真实库)。
        # 注(codex 门2 反驳):migrate(conn) 是「连库即迁移」的全仓库既有约定(幂等 schema-only),
        # dry-run 下亦执行,属本文件既有行为、非本次引入,与本守卫无关,不在守卫范围内。
        from utils.trade_date import is_non_trading_day
        if not args.dry_run and is_non_trading_day(conn, registry, date):
            logger.warning("⚠️ %s 为非交易日(周末/法定假日),跳过成交额板块集中度采集(不落库、不推送)", date)
            return
        md = service.run_daily(conn, registry, date,
                               persist=not args.dry_run, refetch=args.refetch, input_by=input_by)
    finally:
        conn.close()

    if md is None:
        logger.info("[volume-watch daily] %s 无成交额数据,跳过(不写库不推送)", date)
        print(f"{date} 无成交额数据,跳过。")
        return
    if args.dry_run:
        print(md)
        logger.info("[volume-watch daily] dry-run 完成,未推送")
        return
    if args.no_push:
        print(md)
        logger.info("[volume-watch daily] no-push 完成:已落库,未推送")
        return
    _push_to_dingtalk(f"成交额板块集中度 · {date}", md)


def _run_trend(config: dict, args: argparse.Namespace) -> None:
    date = args.date or _today()
    conn = get_connection()
    try:
        migrate(conn)  # 对齐全仓库约定:连库后即 migrate(只读路径亦保证 schema 齐全)
        md = service.run_trend(conn, date, days=args.days)
    finally:
        conn.close()
    print(md)  # 只读,不推送


def _push_to_dingtalk(title: str, markdown: str) -> None:
    """走 DingTalkPusher 推送;token/secret 由 pusher.initialize() 从 env 读。"""
    from pushers.dingtalk_pusher import DingTalkPusher

    pusher = DingTalkPusher(config={})
    if not pusher.initialize():
        logger.error("[volume-watch] DingTalk pusher 未启用(缺 env DINGTALK_WEBHOOK_TOKEN/SECRET),跳过推送")
        return
    ok = pusher.send_markdown(title=title, content=markdown)
    logger.info("[volume-watch] 推送 %s", "成功" if ok else "失败")
