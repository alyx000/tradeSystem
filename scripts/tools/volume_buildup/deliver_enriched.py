"""Explicitly authorized DingTalk delivery of verified v2 observation and peers."""
import argparse, datetime as dt, fcntl, hashlib, json
from pathlib import Path
from zoneinfo import ZoneInfo
from .enrich import ROOT, VERSION, sha, read, dump, verified_base, daily_run_dir

def load_verified(run):
    run = daily_run_dir(run)
    out=run/'enhanced-v2';r=read(out/'report.json');v=read(out/'validation.json')
    verified_base(run)
    assert r['date'] == v['date'] == run.name
    assert r['rule_version']==VERSION and r['status'] in ('complete','partial')
    assert v['status']=='passed' and v['report_sha256']==sha(out/'report.json') and v['markdown_sha256']==sha(out/'report.md')
    assert r['script_sha256']==sha(Path(__file__).with_name('enrich.py'))
    for path,h in r['source_sha256'].items():assert sha(path)==h,path
    return r

def chunks_of(text,limit=12500):
    chunks=[];part=''
    for block in text.splitlines(keepends=True):
        assert len(block.encode())<=limit,'single line too long; preserve content and revise renderer'
        if part and len((part+block).encode())>limit:chunks.append(part);part=''
        part+=block
    if part:chunks.append(part)
    assert ''.join(chunks)==text
    return chunks

def prepare_persistence(run,r,input_by):
    from .persistence import prepare
    return prepare(run,r,input_by)

def prepare_recent_shapes(run,r,input_by,base_report):
    from tools.volume_buildup_recent import prepare
    return prepare(run,r,input_by,base_report)

def prepare_daily_comparison(run,input_by,recent_report):
    from .final_comparison import prepare
    from .phone_card import prepare as prepare_card
    full = Path(recent_report)
    if not full.name.endswith('.full.md'):
        raise ValueError('最终名单缺少已验证的完整报告')
    _, full_report = prepare(run,input_by,full.with_name(full.name[:-len('.full.md')]+'.json'))
    content, card = prepare_card(run, full_report, input_by)
    return content, full_report, card

def report_already_sent(path, ledger, binding, date):
    body_path = path.with_suffix('.md')
    content = body_path.read_text()
    digest = hashlib.sha256(content.encode()).hexdigest()
    part_hashes = [hashlib.sha256(chunk.encode()).hexdigest() for chunk in chunks_of(content)]
    if (ledger['date'] != date or ledger['content_sha256'] != digest or path.stem != digest
            or ledger['part_sha256'] != part_hashes or ledger['total_parts'] != len(part_hashes)
            or sorted(ledger['sent_parts']) != list(range(len(part_hashes)))):
        raise ValueError('成功回执与已发正文或分片记录不符')
    print(json.dumps(dict(status='already_sent', receipt=str(path),
                          same_report_version=all(ledger.get(key) == value for key, value in binding.items()),
                          delivered_full_report=ledger['full_report'],
                          delivered_full_report_sha256=ledger['full_report_sha256'],
                          delivered_card_validation=ledger.get('phone_card_validation')), ensure_ascii=False))


def check_prepared(run,details,body,digest,full_report):
    plan=read(run/'enhanced-v2/delivery-prepared.json')
    if (plan['status']!='prepared' or plan['parts']!=1 or plan['body']!=str(body)
            or plan['sha256']!=digest or sha(body)!=digest or plan['full_report']!=full_report
            or any(plan.get(k)!=v for k,v in details.items())
            or sha(details['phone_card'])!=digest
            or sha(details['phone_card_validation'])!=details['phone_card_validation_sha256']):
        raise ValueError('已核验的短卡、文案或正文发生变化，停止推送')


def main(run,input_by,send,supplement_only=False):
    r=load_verified(run)
    persistence,full_report=prepare_persistence(run,r,input_by)
    details={}
    if supplement_only:
        from .persistence import mobile_section
        content=mobile_section(persistence,True,compact=True)
        kind, title = 'persistence_supplement', '量能持续性补充'
    else:
        _,recent_report=prepare_recent_shapes(run,r,input_by,full_report)
        content,full_report,details=prepare_daily_comparison(run,input_by,recent_report)
        details = dict(details, recent_report=recent_report)
        kind, title = 'daily', '堆量观察'
    chunks=chunks_of(content)
    out=run/'enhanced-v2'/('dingtalk-persistence' if kind=='persistence_supplement' else 'dingtalk');out.mkdir(exist_ok=True);digest=hashlib.sha256(content.encode()).hexdigest();body=out/(digest+'.md')
    if body.exists():assert body.read_text()==content
    else:body.write_text(content)
    tracking = kind == 'daily' and details.get('presentation_version') == 'volume-tracking-2026-12-13'
    if not send:
        info=dict(status='prepared',parts=len(chunks),body=str(body),sha256=digest,full_report=full_report,**details)
        if tracking:
            from .final_comparison import immutable
            from tools.volume_buildup_recent import encode
            immutable(run/'enhanced-v2/delivery-prepared.json', encode(info).encode())
        print(json.dumps(info,ensure_ascii=False));return
    with (out/'.lock').open('a+') as lock:
        fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        if tracking:
            from . import audit_tracking
            audit_tracking.run(run, input_by, False)
            check_prepared(run,details,body,digest,full_report)
        path = out/(digest+'.json')
        binding = dict(report_sha256=sha(run/'enhanced-v2/report.json'), full_report=full_report,
                       full_report_sha256=sha(full_report), delivery_kind=kind, **details)
        facts_sha = details.get('wording', {}).get('facts_sha256')
        same_facts_sent = None
        for old in sorted(out.glob('*.json')):
            previous = read(old)
            if previous.get('status') in ('sending', 'delivery_unknown'):
                raise RuntimeError('prior delivery unknown; no blind resend')
            if (facts_sha and previous.get('status') == 'sent' and previous.get('date') == run.name
                    and previous.get('delivery_kind') == kind
                    and previous.get('wording', {}).get('facts_sha256') == facts_sha):
                same_facts_sent = (old, previous)
        if same_facts_sent:
            old, previous = same_facts_sent
            report_already_sent(old, previous, binding, run.name)
            return
        part_hashes = [hashlib.sha256(chunk.encode()).hexdigest() for chunk in chunks]
        ledger = read(path) if path.exists() else dict(date=run.name, input_by=input_by, status='pending',
                    content_sha256=digest, total_parts=len(chunks), part_sha256=part_hashes,
                    sent_parts=[], attempts=[], **binding)
        if (ledger['date'] != run.name or ledger['content_sha256'] != digest
                or ledger['part_sha256'] != part_hashes or ledger['total_parts'] != len(chunks)):
            raise ValueError('发送回执与日期、正文或分片不符')
        if ledger['status'] == 'sent':
            report_already_sent(path, ledger, binding, run.name)
            return
        same_binding = all(ledger.get(key) == value for key, value in binding.items())
        if not same_binding:
            if ledger['attempts'] or ledger['sent_parts']:
                raise ValueError('发送已开始且报告版本变化，保留原回执待核')
            ledger.setdefault('previous_bindings', []).append({k:ledger[k] for k in binding if k in ledger})
            ledger.update(binding)
        from dotenv import load_dotenv
        from pushers.dingtalk_pusher import DingTalkPusher
        load_dotenv(ROOT/'scripts/.env');sender=DingTalkPusher(config={})
        if not sender.initialize():ledger['status']='failed_configuration';dump(path,ledger);raise SystemExit(2)
        for i,chunk in enumerate(chunks):
            if i in ledger['sent_parts']:continue
            ledger['status']='sending';attempt=dict(part=i,result='unknown',started_at=dt.datetime.now(ZoneInfo('Asia/Shanghai')).isoformat());ledger['attempts'].append(attempt);dump(path,ledger)
            suffix = f'（{i+1}/{len(chunks)}）' if len(chunks)>1 else ''
            try: ok=sender.send_markdown(f"{title} · {run.name}{suffix}",(f"## 量能观察 · {run.name}{suffix}\n\n" if suffix else "")+chunk)
            except Exception as e:ok=False;attempt['error_type']=type(e).__name__
            if not ok:ledger['status']='delivery_unknown';dump(path,ledger);print('delivery_unknown');raise SystemExit(2)
            ledger['sent_parts'].append(i);attempt['result']='confirmed_success';ledger['status']='sent' if len(ledger['sent_parts'])==len(chunks) else 'partial';dump(path,ledger)
        print(json.dumps(dict(status=ledger['status'],parts=ledger['total_parts'],sent_parts=ledger['sent_parts'],receipt=str(path)),ensure_ascii=False))
if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--run-dir', type=Path, required=True)
    parser.add_argument('--input-by', required=True, choices=['codex_automation'])
    parser.add_argument('--send', action='store_true')
    parser.add_argument('--supplement-only', action='store_true')
    args = parser.parse_args()
    main(args.run_dir.resolve(), args.input_by, args.send, args.supplement_only)
