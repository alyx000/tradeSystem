"""Seal the prepared card, final research report, and actual DingTalk receipt."""
import argparse
import datetime as dt
import hashlib
import json
import os
import re
import sqlite3
import tempfile
from pathlib import Path
from zoneinfo import ZoneInfo

from .enrich import ROOT, daily_run_dir, read, sha

PROGRAM_DIR = Path(__file__).resolve().parent


def require_edition(full, OUT, DAY):
    assert full.is_relative_to(OUT) and full.name.endswith('.full.md')
    key = full.name[:-len('.full.md')]
    assert re.fullmatch(r'[0-9a-f]{64}', key)
    evidence = full.with_name(key + '.json')
    validation = full.with_name(key + '.validation.json')
    data, receipt = read(evidence), read(validation)
    assert sha(evidence) == key == receipt['evidence_sha256']
    assert data['date'] == receipt['date'] == DAY and receipt['status'] == 'passed'
    assert data['counts'] == receipt['counts'] and sha(full) == receipt['full_report_sha256']
    return evidence, validation, data, receipt


def run(run_dir, input_by, finalize):
    RUN = daily_run_dir(run_dir)
    OUT = RUN / 'enhanced-v2'
    DAY = RUN.name
    now = dt.datetime.now(ZoneInfo('Asia/Shanghai'))
    assert now.date().isoformat() == DAY
    with sqlite3.connect((ROOT/'data/trade.db').as_uri()+'?mode=ro',uri=True) as db:
        found = db.execute("SELECT is_open FROM trade_calendar WHERE exchange='SSE' AND date=?", (DAY,)).fetchall()
        assert found == [(1,)]
        days = [d for d, in db.execute(
            "SELECT date FROM trade_calendar WHERE exchange='SSE' AND is_open=1 AND date<=? ORDER BY date DESC LIMIT 5",
            (DAY,))][::-1]
    prepared_path = OUT / 'delivery-prepared.json'
    plan = read(prepared_path)
    assert plan['status'] == 'prepared' and plan['parts'] == 1
    base_path, strict_path, strict_validation_path = RUN/'run-receipt.json', OUT/'report.json', OUT/'validation.json'
    base, strict, verification = map(read, (base_path, strict_path, strict_validation_path))
    assert base['market_date'] == strict['date'] == DAY and base['delivery_ready']
    assert base['status'] in ('partial', 'complete') and strict['status'] in ('partial', 'complete')
    assert verification['status'] == 'passed' and verification['report_sha256'] == sha(strict_path)
    assert verification['markdown_sha256'] == sha(OUT/'report.md')
    assert all(sha(path) == checksum for path, checksum in strict['source_sha256'].items())
    assert sha(RUN/'report.json') == base['artifact_sha256']['report.json']
    full = Path(plan['full_report'])
    evidence, validation, data, check = require_edition(full, OUT, DAY)
    pre_full = Path(plan['recent_report'])
    prior_evidence, prior_validation, recent, prior_check = require_edition(pre_full, OUT, DAY)
    long_list = full.with_name(evidence.stem + '.mobile.md')
    card, card_validation = Path(plan['phone_card']), Path(plan['phone_card_validation'])
    card_check, body = read(card_validation), Path(plan['body'])
    assert data['status'] in ('partial','complete') and recent['status'] in ('partial','complete')
    assert recent['days'] == days and DAY in recent['verified_dates']
    assert len(recent['verified_dates']) + len(recent['gaps']) == 5
    assert data['selection_version'] == recent['version'] == 'recent-five-raised-range-hs-no-limit-down-2026-11-17'
    assert prior_evidence == Path(data['recent_evidence']) and check['recent_sha256'] == prior_evidence.stem
    assert sha(long_list) == check['mobile_sha256']
    assert all(sha(path) == checksum for path, checksum in data['sources'].items())
    assert sha(card_validation) == plan['phone_card_validation_sha256'] == card_validation.name.split('.')[0]
    assert card_check['status'] == 'passed' and card_check['date'] == DAY and card_check['input_by'] == input_by
    assert card_check['validation_sha256'] == sha(validation) and card_check['detailed_list_sha256'] == sha(long_list)
    assert card_check['collection_status'] == data['status'] and card_check['full_report_sha256'] == sha(full)
    assert card_check['evidence_sha256'] == evidence.stem and card_check['recent_sha256'] == prior_evidence.stem
    assert card_check['format'] == plan['presentation_version'] == 'volume-tracking-2026-12-13'
    wording = card_check['wording']
    assert wording == plan['wording'] and wording['provider'] in ('antigravity','verified_template')
    assert re.fullmatch(r'[0-9a-f]{64}', wording['facts_sha256'])
    wording_path = card.parent/'wording'/(wording['facts_sha256'] + '.json')
    word_record = read(wording_path)
    assert word_record['facts_sha256'] == wording['facts_sha256']
    assert word_record['provider'] == wording['provider'] and word_record['model'] == wording['model']
    assert sha(wording_path) == wording['wording_sha256']
    from .phone_card import render, historical_samples
    from . import phone_tracking
    from .phone_wording import verify_phrases
    from tools.volume_buildup_recent import encode

    def check_wording(template, choices):
        facts = encode(dict(template=template,choices=choices)).encode()
        assert hashlib.sha256(facts).hexdigest() == wording['facts_sha256']
        verify_phrases(choices,word_record['phrases'])
        return word_record['phrases']

    tracking = phone_tracking.build(RUN,recent,data,historical_samples(recent,None))
    assert tracking == card_check['tracking']
    rebuilt, featured = render(recent,data,select_wording=check_wording,
                               history=tracking['samples'],tracking=tracking)
    if wording['provider']=='verified_template':
        assert render(recent,data,history=tracking['samples'],tracking=tracking)[0] == rebuilt
    assert set(card_check['programs']) == {'phone_card.py','phone_tracking.py','phone_wording.py','persistence.py'}
    for name, digest in card_check['programs'].items():
        assert sha(PROGRAM_DIR/name) == digest == sha(card.parent/'program'/(digest+'-'+name))
    assert card.read_text() == rebuilt and featured == card_check['featured_codes']
    assert sha(card) == sha(body) == card_check['content_sha256'] == plan['sha256'] == body.stem
    assert body.parent == OUT/'dingtalk' and ('部分覆盖' in body.read_text()) == (data['status'] == 'partial')
    counts = recent['counts']
    assert counts == data['counts'] == card_check['counts']
    rows = recent['rows']
    assert counts['union_observed'] == len(rows) == card_check['union_checked'] == check['verified_phone_rows']
    stages = {s: {r['code'] for r in rows if s in r['current_stages']} for s in ('A','B')}
    assert set(p['code'] for p in data['persistence']['candidates']) == stages['A']
    assert len(stages['A']) == counts['current_A'] and len(stages['B']) == counts['current_B']
    from . import stage_c
    from .final_comparison import calendar
    group = data['stage_c']
    assert group['date'] == DAY and group['counts'] == check['stage_c'] == card_check['stage_c']
    assert data['program_sha256']['stage_c.py'] == sha(stage_c.__file__)
    open_days = calendar(RUN, data['market_coverage'])
    assert stage_c.build(RUN, open_days, recent, {}) == group
    if DAY >= '2026-12-15' or 'peer_five' in data:
        import pandas as pd
        from . import enrich, final_cohorts, peer_five
        daily_path = RUN / 'cache/daily.pkl'
        assert sha(daily_path) == data['sources'][str(daily_path)]
        members, mapping = final_cohorts.read_members(RUN, recent, {})
        peers = data['peer_five']
        peer_five.verify(peers, open_days, enrich.valid_daily(pd.read_pickle(daily_path)),
                         members, mapping, recent, group)
        assert peer_five.digest(peers) == check['peer_five_sha256'] == card_check['peer_five_sha256']
        assert card_check['peer_five_featured'] == {code: peers['rows'][code] for code in featured}
    c_history = stage_c.checked_history(group)
    assert c_history == card_check['stage_c_history'] and rebuilt.count(stage_c.history_card(group)) == 1
    assert stage_c.report(group) in full.read_text() and stage_c.report(group) in long_list.read_text()
    assert set(card_check['featured_codes']) <= stages['A'] | stages['B'] | set(stage_c.current(group))
    assert len(card_check['featured_codes']) <= 3
    historical = [row for row in rows if not row['current_stages'] and row['current_status'] == '仅历史命中；今日不满足']
    assert len(historical) == counts['historical_only_observed'] - counts['current_unknown_observed']
    samples = card_check['historical_samples']
    assert {p['code'] for p in tracking['rows']} == {r['code'] for r in historical}
    assert samples == tracking['samples'] and len(samples) <= 3
    assert all(p['days']>0 and p['ratio']>=2 for p in samples)
    assert sum(line.startswith('- ') for line in rebuilt.splitlines()) == len(samples)
    assert data['peers']['counts'] == {'A':counts['current_A'], 'B':counts['current_B']}
    assert counts['historical_only_observed'] == len(rows) - len(stages['A'] | stages['B'])
    assert check['persistence']['status'] == 'passed'
    assert not any(r['code'].endswith('.BJ') or r['limit_down_check']['status']!='clear' for r in rows)
    assert data['changes']['previous_date'] in (None, days[-2])
    artifacts = [base_path, strict_path, strict_validation_path, prepared_path,
                 prior_evidence, prior_validation, pre_full, evidence, validation, full, long_list,
                 card, card_validation, wording_path, body]
    transport_path = body.with_suffix('.json')
    if transport_path.exists():
        transport_bytes = transport_path.read_bytes()
        transport = json.loads(transport_bytes)
        assert transport['date'] == DAY and transport['content_sha256'] == sha(body)
        assert transport['full_report'] == str(full) and transport['full_report_sha256'] == sha(full)
        assert transport['delivery_kind'] == 'daily' and transport['part_sha256'] == [sha(body)]
        assert transport['phone_card_validation_sha256'] == sha(card_validation)
        assert transport['wording'] == wording
        assert transport['total_parts'] == 1
        status = transport['status']
        if finalize and status != 'sent':
            # The transport ledger can change on configuration recovery. Keep its
            # exact bytes without sealing a mutable path in the daily baseline.
            from .final_comparison import immutable
            checksum = hashlib.sha256(transport_bytes).hexdigest()
            immutable(OUT/'delivery-failures'/(checksum+'.json'), transport_bytes)
            raise ValueError('送达未确认，已保留独立快照，不封存成功回执')
        artifacts.append(transport_path)
        if status == 'sent':
            assert transport['sent_parts'] == [0]
            assert any(x['result']=='confirmed_success' and x['part']==0 for x in transport['attempts'])
        delivery = dict(status=status, receipt=str(transport_path), sent_parts=transport['sent_parts'],
                        total_parts=transport['total_parts'], content_sha256=sha(body))
    else:
        delivery = dict(status='not_attempted', content_sha256=sha(body), total_parts=1, sent_parts=[])
    payload = dict(date=DAY, input_by=input_by, completed_at=now.isoformat(),
                   market_collection_status=data['status'], v1_collection_status=base['status'], recent_status=recent['status'],
                   rule_version=recent['version'], presentation_version=card_check['format'], coverage=data['market_coverage'],
                   exclusions=data['market_exclusions'], sector_source_status=base['sector_source_status'],
                   verified_dates=recent['verified_dates'], archive_gaps=recent['gaps'],
                   feedback_archive_gaps=data['feedback']['archive_gaps'],
                   counts=counts, stage_c=group['counts'], stage_c_history=c_history, change=data['changes'], source_calls=base['source_calls'],
                   reused_sources=base['reused_historical_sources'], retry_calls=base['retry_calls'],
                   source_failures=base['source_failures'], failed_attempts=base['failed_attempts'],
                   strict_v2_candidate_count=strict['counts'], validation='passed', backtest=data['backtest'],
                   full_report=str(full), recent_report=str(pre_full), detailed_mobile=str(long_list), phone_card=str(card),
                   phone_card_validation=str(card_validation), featured_codes=card_check['featured_codes'],
                   historical_samples=samples, tracking=tracking, audit_program_sha256=sha(__file__),
                   wording=wording, wording_proof=str(wording_path),
                   delivery=delivery,
                   sha256={str(path.relative_to(RUN)):sha(path) for path in artifacts})
    receipt_path = OUT/'run-receipt.json'
    if finalize:
        if delivery['status'] != 'sent':
            raise ValueError('未送达，不能封存成功回执')
        if receipt_path.exists():
            previous = read(receipt_path)
            assert all(previous[key]==value for key,value in payload.items() if key!='completed_at')
        else:
            with tempfile.NamedTemporaryFile(dir=OUT, delete=False, mode='w', encoding='utf-8') as temp:
                path = Path(temp.name)
                json.dump(payload,temp,ensure_ascii=False,indent=2,allow_nan=False)
            try:
                os.link(path,receipt_path)
            finally:
                path.unlink()
            assert read(receipt_path) == payload
    return payload


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--run-dir',type=Path,required=True)
    parser.add_argument('--input-by',required=True,choices=['codex_automation'])
    parser.add_argument('--finalize',action='store_true')
    args = parser.parse_args()
    payload = run(args.run_dir,args.input_by,args.finalize)
    print(json.dumps({k:payload[k] for k in ('date','market_collection_status','verified_dates','counts','stage_c','featured_codes','historical_samples',
                                              'full_report','delivery')},ensure_ascii=False))


if __name__ == '__main__':
    main()
