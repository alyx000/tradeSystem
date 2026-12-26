"""盘中断板反包：独立批次、严格时点与显式请求者。"""
from contextlib import closing
from datetime import datetime
import json
from pathlib import Path
import sqlite3
import sys

from automations.slot_identity import dispatched
from db.connection import get_readonly_connection
from services.board_break_intraday import data, service, store
from services.board_break_intraday.windows import OPEN_STAGES, WINDOWS

ROOT = Path(__file__).resolve().parents[2]
DEFAULT_OUTPUT = ROOT/'data/reports/board-break-intraday'


def register(sub):
    probe = sub.add_parser('minute-check',help='只测试分钟源并归档回执；不生成候选或推送')
    probe.add_argument('--date',required=True)
    probe.add_argument('--code',required=True)
    probe.add_argument('--source',choices=['historical','realtime'],required=True)
    probe.add_argument('--cutoff',choices=sorted(window.cutoff for window in WINDOWS.values()),default='09:40')
    probe.add_argument('--input-by',required=True)
    probe.add_argument('--json',action='store_true')
    for stage, window in WINDOWS.items():
        p = sub.add_parser(stage,help=window.title)
        p.add_argument('--date',default=None)
        p.add_argument('--input-by',required=True)
        p.add_argument('--rehearsal',action='store_true',help='历史分钟证据演练，禁止推送')
        p.add_argument('--no-llm',action='store_true')
        pushes=p.add_mutually_exclusive_group()
        pushes.add_argument('--push',action='store_true',help='将当期完整报告、核验缺口或错过时窗的状态发送到钉钉')
        pushes.add_argument('--no-push',action='store_true',help='只落盘（默认）')
        p.add_argument('--json',action='store_true')
        if stage in OPEN_STAGES:
            p.add_argument('--batch',default=None,help='尾盘批次manifest.json；默认严格上一开放日最新批次')


def verified_receipt(root, manifest, stage, day, delivery):
    """只读核对当前正式批次和全部平台回执，不能把状态通知当作扫描成功。"""
    try:
        if manifest.parent.parent != root / "live" / day / stage:
            return False
        result, digest = store.load(manifest)
        path = root / "delivery" / f"{day}-{stage}-result.json"
        receipt = json.loads(path.read_text(encoding="utf-8"))
        pages = receipt["pages"]
        sent_at = datetime.fromisoformat(receipt["at"])
        cutoff = datetime.fromisoformat(f"{day}T{WINDOWS[stage].cutoff}").replace(tzinfo=data.TZ)
        return (
            (result["date"], result["stage"], result["mode"]) == (day, stage, "live")
            and delivery == {**receipt, "receipt": str(path)}
            and receipt["manifest_sha256"] == digest
            and receipt["report_status"] == result["status"]
            and receipt["input_by"] == result["input_by"] == "launchd"
            and receipt["status"] == "sent"
            and sent_at.astimezone(data.TZ).date() == cutoff.date() and cutoff <= sent_at <= datetime.now(data.TZ)
            and receipt["message_kind"] in ("report", "status")
            and (receipt["message_kind"] == "status" or result["status"] == "complete")
            and all(type(receipt[field]) is int
                    for field in ("pages_total", "pages_sent", "pages_attempted", "pages_unattempted"))
            and receipt["pages_total"] == receipt["pages_sent"] == receipt["pages_attempted"] == len(pages) > 0
            and receipt["pages_unattempted"] == 0
            and all(type(part["page"]) is int and part["page"] == index and part["status"] == "sent"
                    and store._platform_status(part["platform"]) == "sent"
                    for index, part in enumerate(pages, 1))
        )
    except (OSError, ValueError, KeyError, TypeError, AttributeError, data.EvidenceError):
        return False


def handle(args):
    if not args.input_by.strip():
        raise SystemExit('--input-by不能为空')
    if args.board_break_command=='minute-check':
        return minute_check(args)
    if args.rehearsal and args.push:
        raise SystemExit('历史演练禁止推送')
    if args.no_llm and args.push:
        raise SystemExit('关闭LLM时不能推送正式观察')
    now = datetime.now(data.TZ)
    if args.input_by == "launchd" and not (
        args.push and args.json and not args.date and not getattr(args, "batch", None)
        and dispatched("board-break-intraday", args.board_break_command, now)
    ):
        raise SystemExit("断板定时入口的服务、日期或阶段不符")
    day=args.date or now.date().isoformat()
    try:
        # 先验证格式，禁止日期字符串成为任意文件路径。
        parsed=datetime.strptime(day,'%Y-%m-%d').date()
        if parsed.isoformat()!=day:
            raise ValueError()
    except ValueError:
        raise SystemExit('日期必须为YYYY-MM-DD') from None
    mode='rehearsal' if args.rehearsal else 'live'
    try:
        with store.lock(DEFAULT_OUTPUT,mode+'-'+day+'-'+args.board_break_command):
            started = datetime.now(data.TZ)
            try:
                conn = get_readonly_connection()
            except (sqlite3.Error, OSError):
                result = service.initial_result(args.board_break_command, day, mode, args.input_by, started)
                result.update(gaps=['本地只读数据库连接失败，交易日历与候选均未核验'],
                              finished_at=datetime.now(data.TZ).isoformat())
            else:
                with closing(conn):
                    result=service.run(conn,stage=args.board_break_command,day=day,mode=mode,
                                       input_by=args.input_by,root=DEFAULT_OUTPUT,
                                       handwritten_root=ROOT/'data/handwritten-review',
                                       batch=getattr(args,'batch',None),no_llm=args.no_llm)
            manifest=store.save(DEFAULT_OUTPUT,result,service.render(result))
            response=dict(status=result['status'],manifest=str(manifest),candidate_count=result['candidate_count'],
                          selected_codes=result['selected_codes'],gaps=result['gaps'],input_by=args.input_by)
            standings = result['pk']
            response['pk'] = {key: standings[key] for key in ('status', 'reason', 'rows', 'total')}
            for key in ('policy', 'ranking_model'):
                if key in standings:
                    response['pk'][key] = standings[key]
            sector = standings.get('evidence', {}).get('sector')
            if sector:
                response['pk']['sector'] = {k: sector.get(k) for k in ('status', 'captured_at', 'basis', 'reason')}
            if args.input_by == "launchd":
                response["manifest_sha256"] = store.sha(manifest.read_bytes())
                response["parent_validation"] = result.get("parent_validation")
            if args.push:
                try:
                    response['delivery'] = store.deliver(DEFAULT_OUTPUT, manifest, args.input_by)
                    if (args.input_by == "launchd" and response["delivery"]["status"] == "sent"
                            and not verified_receipt(DEFAULT_OUTPUT, manifest, args.board_break_command,
                                                     day, response["delivery"])):
                        response["delivery"].update(status="unknown", reason="本批回执或分段确认不完整")
                except data.EvidenceError as exc:
                    response['delivery'] = dict(status='failed', reason=str(exc))
                except Exception as exc:
                    # 发送后写回执也可能失败，此时只知道送达状态待核。
                    response['delivery'] = dict(status='unknown', reason='钉钉回执未确认：'+type(exc).__name__)
        print(json.dumps(response,ensure_ascii=False) if args.json else service.render(result)+'\n批次：'+str(manifest))
        if args.push and not args.json:
            print('钉钉回执：'+json.dumps(response['delivery'], ensure_ascii=False))
        delivery_unconfirmed = (args.push and response['delivery']['status'] != 'sent'
                                and not response['delivery'].get('market_closed'))
        if result['status'] not in {'complete','skipped'} or delivery_unconfirmed:
            raise SystemExit(1)
    except (data.EvidenceError,OSError) as exc:
        # 不输出网络凭据；本层只接固定证据错误与文件异常类型。
        print(json.dumps(dict(status='failed',input_by=args.input_by,
                              error=str(exc) if isinstance(exc,data.EvidenceError) else type(exc).__name__),ensure_ascii=False),file=sys.stderr)
        raise SystemExit(1) from None


def minute_check(args):
    import re
    from datetime import date
    if not re.fullmatch(r'\d{6}\.(SH|SZ)',args.code):
        raise SystemExit('仅接受沪深股票标准代码')
    if date.fromisoformat(args.date).isoformat()!=args.date:
        raise SystemExit('日期必须为YYYY-MM-DD')
    result=dict(schema='board-break-intraday-v1',stage='minute-check',mode='diagnostic',
                date=args.date,input_by=args.input_by,started_at=datetime.now(data.TZ).isoformat(),
                cutoff=args.date+'T'+args.cutoff+':00+08:00',status='source_failed',
                candidates=[],excluded=[],unverified=[],candidate_count=None,candidate_coverage=False,
                selected_codes=[],gaps=[],evaluation={'status':'not_run'},source_kind=args.source)
    try:
        source=data.MarketSource()
        realtime = args.source == 'realtime'
        result['minute']=source.minutes(args.code, args.date, args.cutoff, 'live' if realtime else 'rehearsal',
                                        realtime_diagnostic=realtime)
        result['status']='complete'
    except data.EvidenceError as exc:
        result['gaps'].append(str(exc))
        result['source_attempts'] = getattr(exc, 'attempts', [])
    result['finished_at']=datetime.now(data.TZ).isoformat()
    text='# 断板反包分钟源诊断（非扫描结果）\n\n'+json.dumps(result,ensure_ascii=False,indent=2)
    manifest=store.save(DEFAULT_OUTPUT,result,text)
    print(json.dumps(dict(status=result['status'],manifest=str(manifest),gaps=result['gaps'],
                          expected=(result.get('minute') or {}).get('expected'),input_by=args.input_by),ensure_ascii=False))
    if result['status']!='complete':
        raise SystemExit(1)
