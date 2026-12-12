"""CLI: 严重异常波动个股的后续反馈只读观察。

  shock-feedback daily [--date YYYY-MM-DD] [--lookback-days N] [--reason TEXT]
                       [--dry-run] [--no-push]

从本地 `stk_high_shock` 取回看窗口内的严重异动事件，算触发日之后的 T+1/T+3/T+5/T+10
反馈。逐票数值为 [事实]，汇总规律为 [判断]；不写 SQLite、不入关注池、不写计划层。
"""
from __future__ import annotations

import argparse
import datetime
import logging
import sys

from db.connection import get_connection
from services.shock_feedback import analyzer
from services.shock_feedback import constants as C
from services.shock_feedback import renderer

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
    ps = subparsers.add_parser("shock-feedback", help="严重异动个股后续反馈只读观察")
    sub = ps.add_subparsers(dest="shock_feedback_command")

    daily = sub.add_parser("daily", help="回看窗口内严重异动样本的 T+N 反馈")
    daily.add_argument("--date", default=None, help="目标日 YYYY-MM-DD（默认今天）")
    daily.add_argument("--lookback-days", type=_positive_int, default=C.DEFAULT_LOOKBACK_DAYS,
                       help=f"按触发日回看的自然日数（默认 {C.DEFAULT_LOOKBACK_DAYS}）")
    daily.add_argument("--reason", default=C.DEFAULT_REASON,
                       help="严重异动类型（默认 10 日累计涨幅偏离 100%%）")
    daily.add_argument("--dry-run", action="store_true", help="仅打印，不落报告、不推送")
    daily.add_argument("--no-push", action="store_true", help="落报告但不推送")


def handle_command(config: dict, args: argparse.Namespace) -> None:
    sub = getattr(args, "shock_feedback_command", None)
    if sub == "daily":
        _run_daily(config, args)
    else:
        print("用法：python main.py shock-feedback daily [...]", file=sys.stderr)
        sys.exit(2)


def _today() -> str:
    return datetime.date.today().isoformat()


def _execute(
    config: dict,
    date: str,
    *,
    persist: bool,
    push: bool,
    lookback_days: int = C.DEFAULT_LOOKBACK_DAYS,
    reason: str = C.DEFAULT_REASON,
    registry=None,
    guard_non_trading: bool = True,
    echo: bool = True,
) -> dict:
    """跑一次观察并按开关落盘 / 推送，返回 result。

    **绝不抛 `SystemExit`**：折进 `cmd_post` 时那会绕过调用方的 `except Exception`
    （`SystemExit` 继承 `BaseException`）直接终止整个盘后流程。退出码由 CLI 调用方
    根据返回的 `status` 自行决定。
    """
    from main import setup_providers
    from utils.network_env import without_standard_http_proxy
    from utils.trade_date import is_non_trading_day

    conn = get_connection()
    try:
        with without_standard_http_proxy():
            reg = registry
            if reg is None:
                reg = setup_providers(config)
                reg.initialize_all()
            # 这里用可写连接 + 共享守卫是**有意**的，不是漏改（codex 门2 曾判为违反只读契约）。
            # `is_non_trading_day` → `ensure_trade_calendar` 在该年日历未覆盖时会补写
            # `trade_calendar`，但：① 覆盖已齐时是幂等 no-op（`trade_calendar_year_covered`
            # 命中即 return 0）；② 该守卫的契约就是「日历写入随传入 conn 走，dry-run 调用方
            # 自行豁免」，下面正是这么接的；③ pattern-scan / bottom-rebreak / string-yang /
            # trend-leader 全部共用这一守卫。本模块声明的「不写 SQLite」指不写**业务表**
            # （池 / 计划层 / 持仓 / 关注池）。改成只读连接会让本命令与全项目守卫约定分叉，
            # 且日历缺失时反而失去非交易日保护——代价大于收益。
            if guard_non_trading and persist and is_non_trading_day(conn, reg, date):
                logger.warning("⚠️ %s 为非交易日，跳过异动反馈观察（不落报告、不推送）", date)
                return {"status": "skipped_non_trading", "date": date}
            result = analyzer.run_daily(
                conn, reg, date, lookback_days=lookback_days, reason=reason,
            )
    finally:
        conn.close()

    md = renderer.render_daily(result)
    if echo:
        print(md)
    source_failed = result.get("status") == "source_failed"

    if not persist:
        logger.info("[shock-feedback] dry-run 完成，未落报告/未推送")
        return result

    path = None
    try:
        path = renderer.write_report(md, date)
        logger.info("[shock-feedback] 报告已写入 %s", path)
    except Exception:  # noqa: BLE001 - source_failed 即使落盘失败也要告警
        logger.exception("[shock-feedback] 报告落盘失败")
        if source_failed and push:
            _push_to_dingtalk(f"严重异动反馈数据源失败 · {date}", md, path)
        raise

    if source_failed:
        logger.error("[shock-feedback] %s 数据源失败，未完成观察", date)
        if push:
            _push_to_dingtalk(f"严重异动反馈数据源失败 · {date}", md, path)
        else:
            logger.info("[shock-feedback] 未推送：失败报告已落盘")
        return result

    if not push:
        logger.info("[shock-feedback] 未推送：已落报告")
        return result
    result["pushed"] = _push_to_dingtalk(f"严重异动反馈观察 · {date}", md, path)
    if not result["pushed"]:
        logger.error("[shock-feedback] %s 推送失败", date)
    return result


def run_for_post(config: dict, target_date: str, registry=None) -> dict:
    """供 `main.py cmd_post` 折进盘后采集调用（仅落本地报告，不推钉钉）。

    **本地交易日守卫必须保留**（`guard_non_trading=True`），不能以「上游已保证」为由关掉：
    `cmd_post` 的守卫（`main.py:1007-1016`）整段包在 `try/except Exception: pass` 里，
    且只在 `is_trade_day(...) is False` 时才 return——库锁、日历 provider 失败或日历缺失时
    守卫被静默跳过，`is_trade_day` 本身也会退化成 weekday 近似。删掉独立 launchd 后这是唯一
    生产调度路径，少这层兜底就会在法定假日落报告并推钉钉。代价只是一次
    `trade_calendar_year_covered` 命中查询（覆盖已齐时 `ensure_trade_calendar` 是幂等 no-op）。
    `margin_index_correlation.run_for_post` 同样保留这层冗余兜底，两者约定一致。

    时序优势：事件源 `stk_high_shock` 就在同一次 `cmd_post` 的 `post_extended` 里采集，
    折在其后运行天然满足 `has_fresh_source` 的目标日新鲜度要求——比独立定时任务靠
    「时间点排在 post 之后」的隐式约定更可靠。
    """
    return _execute(
        config, target_date,
        persist=True, push=False, registry=registry,
        guard_non_trading=True, echo=False,
    )


def _run_daily(config: dict, args: argparse.Namespace) -> None:
    date = args.date or _today()
    result = _execute(
        config, date,
        persist=not args.dry_run,
        push=not (args.dry_run or args.no_push),
        lookback_days=args.lookback_days,
        reason=args.reason,
    )
    status = result.get("status")
    if status == "source_failed":
        raise SystemExit(1)
    if result.get("pushed") is False:
        raise SystemExit(1)


def _push_to_dingtalk(title: str, markdown: str, report_path=None) -> bool:
    from pushers.dingtalk_pusher import DingTalkPusher

    pusher = DingTalkPusher(config={})
    if not pusher.initialize():
        logger.error("[shock-feedback] DingTalk pusher 未启用（缺 env DINGTALK_WEBHOOK_TOKEN/SECRET），跳过推送")
        return False
    body = renderer.truncate_for_push(
        markdown, report_path=str(report_path) if report_path else None
    )
    ok = pusher.send_markdown(title=title, content=body)
    logger.info("[shock-feedback] 推送 %s", "成功" if ok else "失败")
    return bool(ok)
