"""鞠磊 0323 · 前百、MA4、首小时、周线双突破、月线再启动和低位业绩拐点。仅本地。"""

import argparse
import json
import sys
from datetime import date
from pathlib import Path

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from services.course_0323 import service
from services.course_0323.html_report import STATUS, TITLES
from utils.network_env import without_standard_http_proxy
from utils.realtime_quote import shanghai_now


def _quotes(codes):
    from tools.course_models import _init_sina_provider

    with without_standard_http_proxy():
        return _init_sina_provider().get_realtime_quotes(codes)


def _text(result):
    if "groups" in result and result.get("mode") == "close":
        from services.course_0323.review_report import line

        return line(result)
    if "slots" in result:
        from services.course_0323.all_report import text_report

        return text_report(result)
    if result.get("slot") == "weekly":
        from services.course_0323.weekly_report import text_report

        return text_report(result)
    if "days" not in result:
        return {
            "market_closed": "上交所休市，本次跳过。",
            "outside_window": "不在所选时窗内，已跳过。",
            "in_progress": "同日归档正在运行，本次跳过。",
        }.get(
            result["status"],
            f"未能完成核验（{result.get('error_type', '来源异常')}），请检查交易日历或本地归档。",
        )
    lines = [f"[事实] 鞠磊 0323 · {len(result['days'])} 个开放日 · {STATUS[result['status']]}"]
    for d in reversed(result["days"]):
        lines.append(f"\n{d['date']}　对照 {d['previous']}")
        rank, hour, wave = d.get("ranking", {}), d.get("hour", {}), d.get("wave", {})
        if rank.get("industries"):
            for g in rank["industries"][:3]:
                lines.append(
                    f"  {g['industry']}　前百 {g['count']} 席，其中 {g['up']} 只上涨，金额占比 {g['share_pct']:.2f}%"
                )
            if rank["retained"] is not None:
                lines.append(
                    f"  前十留榜 {rank['retained']} 只，新进 {'、'.join(rank['entered']) or '无'}，"
                    f"退出 {'、'.join(rank['exited']) or '无'}"
                )
        if hour.get("today"):
            h = hour["today"]
            change = (
                f"较上一开放日 {hour['change_pct']:+.2f}%" if hour["change_pct"] is not None else "同窗未核全"
            )
            samples = "、".join(f"{x['common']}/{x['scanned']}" for x in h["halves"])
            lines.append(
                f"  首小时约 {h['amount_yi']:,.1f} 亿，{change}，上涨 {h['up']}/{h['scanned']} 只，两段可比 {samples}"
            )
        if wave.get("changes"):
            scope = "原 14:50 命中复核" if wave["original"] else "同日固定名单"
            lines.append(f"  {scope} {wave['evaluated']}/{len(wave['pool'])} 只")
            for k, label in TITLES.items():
                hits = wave["changes"][k]["hits"]
                names = "、".join(wave["items"][c]["name"] + " " + c for c in hits)
                lines.append(f"    {label} {len(hits)} 只　{names}".rstrip())
        if "original_check" in d:
            ref = d["original_check"]
            if ref.get("changes"):
                kept = ref["changes"]["amount_above"]["hits"]
                lines.append(
                    f"  原 14:50 名单独立对照，命中 {len(ref['pool'])} 只，收盘确认保留 {len(kept)} 只"
                )
            lines.extend("  [原名单缺口] " + note for note in ref["gaps"])
        for block in (rank, hour, wave):
            lines.extend("  [缺口] " + note for note in block.get("gaps", []))
    if "path" in result:
        lines.append(("已回读原报告" if result.get("reused") else "本地报告") + "　" + result["path"])
    return "\n".join(lines)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--date", type=date.fromisoformat, help="指定历史开放日，仅读本地")
    mode.add_argument("--live", action="store_true", help="上海当日采集，须明确时点")
    mode.add_argument("--tick", type=date.fromisoformat, help="仅现有定时入口，传启动时的上海日期")
    parser.add_argument("--status", action="store_true", help="只读正式回执，默认上海今天，可加 --date")
    parser.add_argument(
        "--slot",
        choices=(*service.SLOTS, "weekly", "all", "review"),
        help="历史 all 查六项，review 仅限定时盘后",
    )
    parser.add_argument("--days", type=int, help="截至指定日回看 1 至 60 个开放日，仅盘后")
    parser.add_argument("--weeks", type=int, help="仅 weekly。回看 1 至 12 个交易周，含观察日所在周")
    parser.add_argument("--save", action="store_true", help="保存本地 HTML 和 JSON")
    parser.add_argument("--input-by", choices=("USER", "launchd"), help="手工 USER，定时 launchd")
    parser.add_argument("--no-push", action="store_true", help="本工具始终不推送")
    parser.add_argument("--astra", action="store_true", help="仅正式盘后 review 按共用预算付费复核")
    parser.add_argument("--json", action="store_true", help="输出含来源摘要的完整数据")
    args = parser.parse_args(argv)
    if (args.astra or args.slot == "review") and not (args.tick and args.slot == "review"):
        parser.error("形态复核只允许当日晚间定时入口，回放不调用模型")
    if args.status:
        if (
            args.live
            or args.tick
            or args.slot
            or args.save
            or args.input_by
            or args.days is not None
            or args.weeks is not None
        ):
            parser.error("--status 仅可附日期和输出格式")
    elif args.tick:
        if (
            args.slot not in (*service.SLOTS, "review")
            or not args.save
            or args.input_by != "launchd"
            or not args.no_push
            or args.days is not None
            or args.weeks is not None
        ):
            parser.error("定时须给定采样时点和 --save --input-by launchd --no-push")
    elif not (args.date or args.live) or args.save != bool(args.input_by) or args.input_by == "launchd":
        parser.error("选择 --date 或 --live，手工保存须同时传 --save --input-by USER")
    if args.slot == "all" and (not args.date or args.days is not None or args.weeks is not None):
        parser.error("六项回放只允许 --date 指定一个历史开放日")
    if args.live and not args.slot:
        parser.error("当日观察须指定 --slot")
    if args.weeks is not None and (
        args.slot != "weekly" or not 1 <= args.weeks <= 12 or args.live and args.weeks != 1
    ):
        parser.error("--weeks 仅用于 weekly，回放 1 至 12 周，当日只查本周")
    if args.days is not None and args.slot == "weekly":
        parser.error("周线请使用 --weeks")
    if args.days is None:
        args.days = 1
    if not 1 <= args.days <= 60 or (args.live or args.slot == "1030") and args.days != 1:
        parser.error("仅历史盘后支持 1 至 60 个开放日")
    today = shanghai_now().date()
    if args.status and args.date and args.date > today:
        parser.error("不能查未来的运行状态")
    if not args.status and args.date and (args.slot in service.TAIL or args.date >= today):
        parser.error("回放仅支持过去的开放日和 1030、close、weekly、all")
    try:
        day = (args.date or args.tick or today).isoformat()
        if args.status or args.tick or args.slot == "all":
            from services.course_0323 import monitor

            if args.status:
                result = monitor.status(day)
            elif args.tick and args.slot == "review":
                from services.course_0323 import review_run

                if not args.astra and review_run.enabled():
                    parser.error("正式复核须显式指定 --astra")
                result = review_run.execute(day, astra=args.astra)
            elif args.tick:
                from tools.course_models import _init_tushare_provider

                result = monitor.tick(
                    day, args.slot, quote_fetch=_quotes, provider_factory=_init_tushare_provider
                )
            else:
                result = monitor.replay(day, actor=args.input_by)
        elif args.slot == "weekly":
            from services.course_0323 import weekly

            result = weekly.run(day, live=args.live, count=args.weeks or 1, actor=args.input_by)
        else:
            if args.live and args.slot == "close":
                from tools.course_models import _init_tushare_provider
            else:
                _init_tushare_provider = None
            result = service.run(
                day,
                args.slot or "close",
                live=args.live,
                count=args.days,
                actor=args.input_by,
                quote_fetch=_quotes if args.live else None,
                provider_factory=_init_tushare_provider,
            )
    except BlockingIOError:
        result = {"status": "in_progress"}
    except Exception as exc:  # noqa: BLE001 - 只回显类型，隐藏上游敏感参数。
        result = {"status": "source_failed", "error_type": type(exc).__name__}
    print(json.dumps(result, ensure_ascii=False, allow_nan=False) if args.json else _text(result))
    if result.get("astra", {}).get("status") in ("not_run", "source_failed", "partial"):
        return 2
    return 0 if result["status"] in ("complete", "market_closed", "outside_window", "skipped") else 2


if __name__ == "__main__":
    raise SystemExit(main())
