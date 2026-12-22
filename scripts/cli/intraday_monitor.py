"""CLI: 可扩展盘中实时阈值监控。"""
from __future__ import annotations

import argparse
import json
import logging

from services.intraday_monitor import (
    DEFAULT_MARKET_SCAN_RULES,
    DEFAULT_RULES,
    run_all_checks,
    run_e2e_test,
)
from services.intraday_monitor.guards import shanghai_now
from services.intraday_monitor.catalog import catalog_path, read_book
from cli import intraday_rule_management


logger = logging.getLogger(__name__)


def _known_rule_id(key):
    try:
        book = read_book(catalog_path(), DEFAULT_RULES)
        if key in book.rules and key not in book.disabled:
            return key
    except (ValueError, OSError, TypeError, OverflowError) as exc:
        raise argparse.ArgumentTypeError(f"规则登记簿不可读：{exc}") from exc
    raise argparse.ArgumentTypeError(f"规则不存在或已下线：{key}")


def register_subparser(subparsers: argparse._SubParsersAction) -> None:
    parser = subparsers.add_parser(
        "intraday-monitor",
        help="盘中实时监控（单标的阈值 + 10点前百亿成交涨停板）",
        description=(
            "可扩展盘中实时阈值监控。长期监控上证指数从3955点下方站上"
            "3955点；2026年8月21日与24日监控科创50严格突破1700点及"
            "凯莱英严格突破172.26元；2026年8月31日监控国瓷材料严格跌破"
            "67.22元，8月31日至9月2日监控中科飞测严格跌破前5个已收盘"
            "交易日的前复权MA5；长期监控同花顺全A（沪深）单日跌幅严格超过"
            "4.00%；2026年9月21日至10月21日监控方盛制药达到或高于11.11元；"
            "2026年9月7日至10月6日监控美迪西严格跌破87.65元；"
            "2026年9月9日至22日监控好想你严格突破11.24元、品渥食品严格"
            "突破25.89元、良品铺子严格突破10.17元；"
            "2026年9月17日至28日（7个交易日）监控大金重工严格突破41.96元；"
            "2026年9月14日至22日（7个交易日）监控长春燃气进入动态前复权MA20±1%范围；"
            "MA20使用前19个已收盘交易日与当日最新价；同期另监控长春燃气重新站上动态前复权MA5，"
            "MA5使用前4个已收盘交易日与当日最新价，每日首次采样只建立基线。并在09:30至10:00"
            "（不含10:00）每3分钟扫描"
            "最新价达到正式涨停价且"
            "当日累计成交额不少于100亿元的A股，同股当日只提醒一次。"
            "2026年9月16日至24日（7个交易日）另监控福龙马严格突破14.36元。"
            "2026年9月17日至10月16日（一个月）监控双星新材严格突破12.98元。"
            "2026年9月17日至28日（7个交易日）监控欣旺达严格突破19.94元。"
            "2026年9月17日至10月8日（10个交易日）监控飞龙股份严格突破57.16元。"
            "2026年9月21日至23日（3个交易日）另监控飞龙股份重新站上动态前复权MA5。"
            "科翔股份108.30元监控已下线，其他监控能力保留。"
            "2026年9月22日至10月8日（7个交易日）监控有研硅严格突破57.96元；旧46.14元规则保持下线。"
            "2026年9月23日仅一天监控南华生物断板风险；盘中未封涨停提醒，收盘低于当日涨停价才确认断板。"
            "2026年9月24日至29日（3个交易日）监控中材科技严格跌破59.00元。"
            "气派科技37.11元监控已下线，历史规则与记录保留。"
            "2026年9月29日至10月8日（3个交易日）监控瑞芯微严格跌破203.90元或严格超过219.02元。"
            "2026年9月29日至10月8日（3个交易日）监控先导基电严格突破49.72元。"
            "2026年10月9日至22日（10个交易日）监控圣邦股份严格突破103.41元。"
            "2026年10月12日至20日（7个交易日）监控上证指数严格突破3870/3930点、"
            "创业板指3140点、科创200 1400点及中证1000 7340点。"
            "方盛制药原规则10月12日结束后，10月13日至21日接续7个交易日。"
            "2026年10月13日至26日（10个交易日）监控伊利股份严格跌破27.31元。"
            "2026年10月14日至16日（3个交易日）监控旋极信息严格突破3.76元、"
            "有研新材严格跌破42.40元。"
            "2026年10月14日至22日（7个交易日）监控襄阳轴承严格突破11.97元。"
            "2026年10月27日至11月9日伊利股份追加10个交易日，仍严格跌破27.31元提醒；"
            "10月26日至11月6日方盛制药恢复10个交易日，仍达到或高于11.11元提醒，不追补过期空档。"
            "2026年10月26日至30日（5个交易日）监控云汉芯城严格跌破105.49元，等于不触发。"
            "2026年10月27日至11月9日（10个交易日）监控科创50严格跌破1257点，等于不触发。"
            "2026年10月30日至11月9日（7个交易日）使用东方财富监控中证2000严格跌破2585.35点，等于不触发。"
            "2026年11月2日至27日（20个交易日）监控通达信平均股价880003.TDX分钟价进入26元±1%区间（25.74～26.26元，含边界）。"
            "2026年11月25日和26日（2个交易日）另监控通达信平均股价880003.TDX分钟价严格跌破20.40元。"
            "2026年11月25日至12月1日（5个交易日）监控工商银行601398.SH严格跌破8.88元。"
            "2026年11月3日至30日（20个交易日）监控安图生物603658.SH临近动态五周均线±1%（含边界）。"
            "2026年11月23日至12月18日（20个交易日）另监控安图生物临近动态五个月均线±1%（含边界）。"
            "2026年11月25日至12月1日（5个交易日）监控有研新材600206.SH进入动态前复权MA20±1%（含边界）。"
            "2026年11月3日至16日（10个交易日）监控通达信研究行业银行881385.TDX严格跌破动态五周均线。"
            "泛亚微透688386.SH监控已下线，历史记录保留。"
            "汇顶科技603160.SH、昭衍新药603127.SH、钧达股份002865.SZ监控已于2026年11月15日下线。"
            "2026年11月5日至12月2日（20个交易日）另监控安图生物603658.SH严格突破39.44元，原五周均线规则不变。"
            "2026年11月5日至18日（10个交易日）监控春立医疗688236.SH严格突破14.04元。"
            "瑞芯微603893.SH的209.47元规则已于2026年11月10日下线，保留历史记录。"
            "2026年11月9日至13日监控顺灏股份002565.SZ严格突破10.41元，等于不触发，11月14日起停用。"
            "2026年11月10日至12月7日（20个交易日）监控科创50严格跌破动态5日均线。"
            "2026年11月12日至12月9日（20个交易日）同时监控科创50严格跌破动态20日均线。"
            "2026年11月10日至16日（5个交易日）监控创业板指399006.SZ严格跌破动态5日均线。"
            "2026年11月11日至24日（10个交易日）监控登康口腔001328.SZ触及或跌破动态前复权MA20。"
            "2026年11月13日、16日监控恒玄科技688608.SH触及或跌破动态前复权MA20。"
            "2026年11月11日至12日监控日出东方603366.SH涨停炸板。"
            "2026年11月17日仅当日监控顺钠股份000533.SZ涨停炸板。"
        ),
    )
    commands = parser.add_subparsers(dest="intraday_monitor_command")
    check = commands.add_parser(
        "check",
        help="执行一次当前有效规则的监控检查",
        description=(
            "执行一次监控检查。上证指数从3955点下方站上3955点时推送钉钉；"
            "2026年8月21日与24日科创50严格高于1700点、凯莱英严格高于"
            "172.26元时推送；8月31日国瓷材料严格低于67.22元、8月31日至"
            "9月2日中科飞测严格低于前5个已收盘交易日MA5时推送；同花顺全A"
            "（沪深）单日涨跌幅严格低于-4.00%时推送。"
            "2026年9月21日至10月21日方盛制药达到或高于11.11元时推送。"
            "2026年9月7日至10月6日美迪西严格低于87.65元时推送。"
            "2026年9月9日至22日好想你严格高于11.24元、品渥食品严格高于"
            "25.89元、良品铺子严格高于10.17元时推送。"
            "2026年9月17日至28日大金重工严格高于41.96元时推送；旧35.95元规则已停用。"
            "2026年9月14日至22日长春燃气进入动态前复权MA20±1%范围（含边界）时推送。"
            "同期另监控长春燃气从不高于动态前复权MA5变为严格高于；每日首次采样已在线上不补报。"
            "各规则持续命中去重，恢复后再次命中可重推；"
            "历史已退役规则保持下线；另扫描10点前百亿成交额涨停板。"
            "2026年9月16日至24日福龙马严格高于14.36元时推送；等于不触发，首次已突破提醒。"
            "2026年9月17日至10月16日双星新材严格高于12.98元时推送；等于不触发，首次已突破提醒。"
            "2026年9月17日至28日欣旺达严格高于19.94元时推送；等于不触发，首次已突破提醒。"
            "2026年9月17日至10月8日飞龙股份严格高于57.16元时推送；等于不触发，首次已突破提醒。"
            "2026年9月21日至23日飞龙股份从不高于动态前复权MA5变为严格高于时推送；"
            "MA5使用前4个已收盘交易日与当日最新价，每日首次采样已在线上不补报，57.16元规则保留。"
            "科翔股份108.30元监控已下线，不再为该规则取数或推送。"
            "2026年9月22日至10月8日有研硅严格高于57.96元时推送；等于不触发，首次已突破提醒；旧46.14元规则保持下线。"
            "2026年9月23日南华生物严格低于当日动态涨停价时推送；首次未封板提醒，"
            "回封后再开板可重推，收盘仍未封板另发断板确认，9月24日起停用。"
            "2026年9月24、28、29日中材科技严格低于59.00元时推送；等于不触发，首次已跌破提醒。"
            "气派科技37.11元监控已下线，不再为该规则取数或推送。"
            "2026年9月29、30日和10月8日瑞芯微严格低于203.90元或严格高于219.02元时分别推送；等于不触发，首次已命中提醒。"
            "2026年9月29、30日和10月8日先导基电严格高于49.72元时推送；等于不触发，首次已突破提醒。"
            "2026年10月9日至22日圣邦股份严格高于103.41元时推送；等于不触发，首次已突破提醒。"
            "2026年10月12日至20日上证指数3870/3930点分档独立提醒；创业板指3140点、"
            "科创200 1400点、中证1000 7340点均严格高于压力位时推送，等于不触发，"
            "首次已突破提醒，持续突破去重，回落后再次突破可重推。"
            "方盛制药10月13日至21日接续7个交易日，等于11.11元仍触发，旧窗口及历史状态保留。"
            "2026年10月13日至26日伊利股份严格低于27.31元时推送；等于不触发，"
            "首次已跌破提醒，持续跌破去重，恢复到线或线上后再跌破可重推；原窗口10月26日结束，后续按续期窗口运行。"
            "2026年10月14日至16日旋极信息严格高于3.76元、有研新材严格低于42.40元时分别推送；"
            "等于不触发，首次已命中提醒，持续命中去重，恢复后再次命中可重推，10月17日起停用。"
            "2026年10月14日至22日襄阳轴承严格高于11.97元时推送；等于不触发，"
            "首次已突破提醒，持续突破去重，回落至阈值或以下后再次突破可重推，10月23日起停用。"
            "伊利股份原规则保留至10月26日，10月27日至11月9日追加10个交易日，严格低于27.31元，11月10日起停用。"
            "方盛制药10月26日至11月6日恢复10个交易日，达到或高于11.11元，11月7日起停用；不追补此前空档。"
            "两条续期独立身份、不重叠旧窗口，首次新鲜行情已命中提醒，持续命中去重，恢复后再次命中可重推，历史状态保留。"
            "云汉芯城301563.SZ于2026年10月26日至30日（5个交易日）严格低于105.49元时推送；"
            "等于不触发，首次新鲜行情已跌破提醒、持续跌破去重、恢复后再跌破可重推，10月31日起停用。"
            "科创50于2026年10月27日至11月9日（10个交易日）严格低于1257点时推送；"
            "等于不触发，首次新鲜行情已跌破提醒、持续跌破去重、恢复后再跌破可重推，11月10日起停用。"
            "中证2000于2026年10月30日至11月9日（7个交易日）使用东方财富实时报价严格低于2585.35点时推送；"
            "代码932000.CSI，等于不触发、首次已命中提醒、持续命中去重、恢复后再跌破可重推，11月10日起停用。"
            "平均股价880003.TDX于2026年11月2日至27日（20个交易日）使用通达信1分钟K线最新close进入25.74～26.26元（含边界）时推送；"
            "首次已在区间内提醒、持续在区间内去重、离开后再进入可重推；缺少新鲜分钟行情不触发，11月28日起停用。"
            "通达信平均股价880003.TDX于2026年11月25日和26日另监控1分钟K线最新收盘价严格低于20.40元；"
            "等于不触发，11月27日起停用，原26元附近规则不变。"
            "工商银行A股601398.SH于2026年11月25日至12月1日（5个交易日）严格低于8.88元时提醒；"
            "等于不触发，12月2日起停用。"
            "安图生物603658.SH于2026年11月3日至30日（20个交易日）价格进入动态五周均线±1%（含边界）时提醒；"
            "前4个已完成交易周前复权收盘价加本周最新价除以5，缺日历/日线/因子不触发，12月1日起停用。"
            "安图生物603658.SH于2026年11月23日至12月18日（20个交易日）进入动态五个月均线±1%（含边界）时提醒；"
            "前4个已完成交易月的前复权月末收盘价加本月最新价除以5，12月19日起停用，不替换其他安图生物规则。"
            "有研新材600206.SH于2026年11月25日至12月1日（5个交易日）进入动态前复权MA20±1%（含边界）时提醒；"
            "以前19个已收盘交易日和当日最新价计算，缺日历/历史/新鲜行情时不告警，12月2日起停用。"
            "通达信研究行业银行881385.TDX于2026年11月3日至16日（10个交易日）严格跌破动态五周均线时提醒；"
            "前4个完成周指数收盘点位加本周最新1分钟close除以5，不复权、不以股票/其他银行指数替代，等于不触发；11月17日起停用。"
            "泛亚微透688386.SH监控已下线，不再取数或发送该规则告警；历史规则和账本保留。"
            "汇顶科技60.90元、昭衍新药动态前复权MA5、钧达股份42.15元三条规则于2026年11月15日提前下线，"
            "不再为这些规则取数或推送；历史定义和账本保留。"
            "安图生物603658.SH新增2026年11月5日至12月2日（20个交易日）严格高于39.44元时提醒，12月3日起停用，保留原五周均线规则。"
            "新价格规则均等于不触发，每个交易日首次已在线上提醒、当日持续在线上去重、回落后再突破可重推。"
            "春立医疗A股688236.SH于2026年11月5日至18日（10个交易日）严格高于14.04元时提醒，等于不触发，11月19日起停用；"
            "沿用每个交易日首次新鲜行情已在线上提醒、当日持续在线上去重、回落后再突破可重推。"
            "四指数（上证/深成/创业板/科创50）长期监控完整15/30分钟成交额相对严格上一交易日同窗增加至少50%，"
            "收盘后1～5分钟比较，缺数据不补零，独立去重、窗口过期不补发。"
            "瑞芯微603893.SH的209.47元规则于2026年11月10日下线，不再取数或推送该规则。"
            "科创50 000688.SH于2026年11月10日至12月7日（20个交易日）严格跌破动态5日均线时提醒；"
            "使用前4个开放日指数原始收盘点位加当日最新点位计算，等于不触发，12月8日起停用。"
            "科创50另于2026年11月12日至12月9日（20个交易日）严格跌破动态20日均线时提醒；"
            "使用前19个开放日指数原始收盘点位与当日最新点位求平均，等于不触发，12月10日起停用；不替换5日均线规则。"
            "创业板指399006.SZ于2026年11月10日至16日（5个交易日）沿用同一动态5日均线口径；"
            "严格低于才提醒，11月17日起停用。"
            "登康口腔001328.SZ于2026年11月11日至24日（10个交易日）到达或低于动态前复权MA20时提醒；"
            "使用前19个开放日的前复权收盘价和当日最新价计算，11月25日起停用。"
            "恒玄科技688608.SH于2026年11月13日、16日（2个交易日）触及或跌破动态前复权MA20时提醒；"
            "用前19个开放日的前复权收盘价和当日最新价计算，等于也触发，11月17日起停用。"
            "日出东方603366.SH于2026年11月11日至12日（2个交易日）监控炸板："
            "日内最高价已触及当日涨停价、最新价严格低于该价才提醒；持续炸板去重，观察到回封后再炸可重推。"
            "11月13日起停用。"
            "顺钠股份000533.SZ的炸板规则仅于2026年11月17日有效："
            "日内曾触及当日涨停价且最新价严格低于该价才提醒，11月18日起停用。"
            "顺灏股份002565.SZ于2026年11月9日至13日（5个交易日）严格高于10.41元时提醒，等于不触发；"
            "当日首次新鲜行情已在线上提醒、持续在线上去重、回落至相等或线下后再突破可重推，11月14日起停用。"
        ),
    )
    check.add_argument("--dry-run", action="store_true", help="只预览，不写状态、不推送")
    check.add_argument("--json", action="store_true", help="输出 JSON 结果")
    check.add_argument("--input-by", default="USER", help="检查请求者（自动任务显式传launchd）")
    intraday_rule_management.register(commands)
    calendar = commands.add_parser("sync-calendar", help="校验并补齐上交所年历，不覆盖已有日期")
    calendar.add_argument("--year", type=int, required=True, help="上海当年或下一年")
    calendar.add_argument("--input-by", required=True, help="日历补齐请求者")
    calendar.add_argument("--dry-run", action="store_true", help="联网核对，不写库")
    calendar.add_argument("--json", action="store_true")
    status = commands.add_parser("status", help="只读查看阈值、当天逐规则检查、缺口与发送回执")
    status.add_argument("--all", action="store_true", help="包括当前配置内尚未生效和已过期的规则")
    status.add_argument("--json", action="store_true", help="输出 JSON 结果")
    e2e = commands.add_parser(
        "e2e-test",
        help="对指定生产规则做真实链路测试",
        description=(
            "对指定生产规则做真实链路测试（默认上证指数3955规则）。只使用盘中新鲜"
            "真实行情和本次临时测试线，不读写正式监控状态。"
        ),
    )
    e2e.add_argument("--input-by", required=True, help="测试请求者，用于消息审计")
    e2e.add_argument(
        "--confirm-real-push",
        action="store_true",
        help="确认本次会使用真实行情并发送一条钉钉测试消息",
    )
    e2e.add_argument(
        "--rule-id",
        type=_known_rule_id,
        help="选择要验证的生产规则；默认验证上证指数3955规则",
    )
    e2e.add_argument("--json", action="store_true", help="输出 JSON 结果")


def handle_command(config: dict, args: argparse.Namespace) -> int:
    command = getattr(args, "intraday_monitor_command", None)
    if command == "sync-calendar":
        from providers.tushare_provider import TushareProvider
        from services.intraday_monitor.calendar_sync import sync_calendar

        settings = config.get("providers", {}).get("tushare", {})
        result = sync_calendar(year=args.year, input_by=args.input_by, dry_run=args.dry_run,
                               provider=TushareProvider(settings) if settings.get("enabled") else None)
        if args.json:
            print(json.dumps(result, ensure_ascii=False, indent=2))
        elif result["status"] == "error":
            print(result["error"])
        else:
            print(f"{args.year} 上交所日历：{result['open_days']} 个交易日，"
                  f"原缺 {result['missing']} 天，新增 {result['inserted']} 天")
        return 1 if result["status"] == "error" else 0
    if command == "rule":
        return intraday_rule_management.handle(args)
    if command == "status":
        from services.intraday_monitor.service import rule_status
        result = rule_status(include_inactive=args.all)
        if args.json:
            print(json.dumps(result, ensure_ascii=False, indent=2))
        elif result["status"] != "ok":
            print(result["error"])
        else:
            intraday_rule_management.display(result["rules"])
        return 0 if result["status"] == "ok" else 1
    if command not in {"check", "e2e-test"}:
        logger.error(
            "用法: python3 scripts/main.py intraday-monitor "
            "sync-calendar --year YEAR --input-by USER [--dry-run] [--json] | "
            "status [--all] [--json] | check [--dry-run] [--json] | e2e-test [--rule-id RULE_ID] --input-by USER "
            "--confirm-real-push [--json]"
        )
        return 2

    from main import setup_providers

    if command == "e2e-test":
        key = getattr(args, "rule_id", None) or (DEFAULT_RULES[0].rule_id if DEFAULT_RULES else None)
        try:
            book = read_book(catalog_path(), DEFAULT_RULES)
            if key not in book.rules or key in book.disabled:
                raise ValueError("指定规则不存在或已下线；不会测试其他标的")
            selected_rule = book.rules[key]
        except (ValueError, OSError, TypeError, OverflowError) as exc:
            result = {"status": "inactive_rule", "events": [], "errors": [str(exc)], "pushed": False}
            print(json.dumps(result, ensure_ascii=False) if args.json else result["errors"][0])
            return 1
        confirm_real_push = getattr(args, "confirm_real_push", False)
        if confirm_real_push is not True:
            result = run_e2e_test(
                None,
                input_by=str(args.input_by),
                confirm_real_push=False,
                rule=selected_rule,
            )
        elif selected_rule is not None and not selected_rule.is_effective_on(
            shanghai_now().date()
        ):
            result = run_e2e_test(
                None,
                input_by=str(args.input_by),
                confirm_real_push=True,
                rule=selected_rule,
            )
        else:
            registry = setup_providers(config)
            result = run_e2e_test(
                registry,
                input_by=str(args.input_by),
                confirm_real_push=True,
                rule=selected_rule,
            )
    else:
        from services.index_volume_monitor.rules import DEFAULT_INDEX_VOLUME_RULES
        from services.tdx_index_archive import NAMES as TDX_ARCHIVED_INDICES

        input_by = getattr(args, "input_by", "USER")
        if not isinstance(input_by, str) or not input_by.strip():
            result = {"status": "invalid_request", "events": [], "errors": ["--input-by不能为空"], "pushed": False}
        else:
            enabled = any((DEFAULT_RULES, DEFAULT_MARKET_SCAN_RULES, DEFAULT_INDEX_VOLUME_RULES, TDX_ARCHIVED_INDICES)) or catalog_path().is_file()
            registry = setup_providers(config) if enabled else None
            result = run_all_checks(registry, dry_run=bool(args.dry_run), input_by=input_by.strip())
    if args.json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
    else:
        print(
            f"[intraday-monitor] status={result['status']} "
            f"events={len(result.get('events') or [])} "
            f"pending={result.get('pending_count', 0)}"
        )
        for error in result.get("errors") or []:
            print(f"- {error}")

    if command == "e2e-test" and result["status"] != "complete":
        return 1
    if result["status"] in {
        "blocked_calendar",
        "source_failed",
        "partial",
        "push_failed",
        "state_error",
        "invalid_request",
        "expired_window",
    }:
        return 1
    return 0
