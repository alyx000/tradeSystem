import hashlib
import json
import os
import subprocess
import sys
from pathlib import Path
from unittest.mock import Mock

import pytest

from tools.volume_buildup import deliver_enriched as delivery
from tools.volume_buildup import enrich, final_comparison, verify_enriched
from tools.volume_buildup import phone_card
from tools.volume_buildup.final_cohorts import VERSION as selection_version
from tools.volume_buildup_recent import encode

DAY = '2026-12-10'
X, Y, Z, OLD = '688262.SH', '300659.SZ', '000003.SZ', '000004.SZ'


def stock(code, name, relative, streak):
    return dict(code=code, name=name, industry='半导体', status='complete', rank5=1, valid_n=40, members=40,
                relative5=relative, streaks={'2': {'days':streak, 'at_least':streak == 10}})


def historical_row(code, name, day, ratio, *, stage='A'):
    event = dict(stage=stage, occurrence_date=day, volume_ratio=ratio,
                 start_date='2026-12-01', limit_date='2026-12-04')
    return dict(code=code, name=name, last_date=day, current_stages=[],
                current_status='仅历史命中；今日不满足', events=[event], B_structures=[])


def sample(a=(), b=()):
    rows = []
    for p, stage in [(x,'A') for x in a] + [(x,'B') for x in b]:
        event=dict(p, stage=stage, occurrence_date=DAY, third_bar='rising_yang',
                   limit_date='2026-12-08', pullback_bars=3, post_mean_ratio=.55)
        rows.append(dict(code=p['code'], current_stages=[stage], events=[event], B_structures=[]))
    rows.append(historical_row(OLD, '历史甲', '2026-12-09', 2.5))
    counts=dict(current_A=len(a), current_B=len(b), union_observed=len(rows), historical_only_observed=1,
                current_unknown_observed=0, pending_limit_down=0)
    recent=dict(date=DAY, counts=counts, rows=rows, verified_dates=[DAY], version=selection_version,
                status='partial', current_rule_exclusions=[], pending_limit_down=[], excluded_beijing=[], excluded_limit_down=[])
    groups={s:dict(new=[], retained=[], exited=[], entry_unknown=[], exit_unknown=[]) for s in ('A','B')}
    data=dict(date=DAY, version=final_comparison.VERSION, selection_version=selection_version, counts=counts,
              status='partial', changes=dict(previous_date='2026-12-09',stages=groups,A_to_B=[]),
              persistence=dict(candidates=list(a)), market_coverage=dict(target_covered=90,eligible_universe=100))
    return recent, data


def test_three_roles_history_only_count_and_zero_does_not_fill_a_slot():
    a=[stock(X,'甲',3.4,2),stock(Y,'乙',2.5,5)]
    recent,data=sample(a,[stock(Z,'丙',0,0)])
    body,codes=phone_card.render(recent,data)
    assert codes == [X,Y,Z] and OLD[:6] not in body
    assert body.splitlines()[2:5] == [
        '三日成交量递增 **2 只**  ',
        '其中连续至少 2 日量达此前 20 日均量的 2 倍 **2 只**  ',
        '涨停后缩量 **1 只**',
    ]
    assert '3.40 倍' in body and '5 天' in body and '55%' in body
    assert '部分覆盖' in body and '1/5 日' in body and '近5日另有 1 只' in body
    assert len(body)<300
    empty, empty_codes = phone_card.render(*sample())
    assert empty_codes == [] and '2 倍 **0 只**' in empty


def test_history_lists_three_verified_stocks_by_date_then_volume(monkeypatch):
    monkeypatch.setattr(phone_card, 'HISTORY_FROM', DAY)
    recent, data = sample([stock(X, '当日甲', 3., 2)])
    recent['rows'][0]['events'].insert(0, historical_row(X, '当日甲', '2026-12-09', 8.)['events'][0])
    yesterday = recent['rows'][-1]
    yesterday['events'].insert(0, historical_row(OLD, '历史甲', '2026-12-08', 8.)['events'][0])
    pullback = historical_row('000005.SZ', '历史乙', '2026-12-08', 4.5, stage='B')
    pullback['B_structures'] = [dict(start_date='2026-12-01', limit_date='2026-12-04', status='结构已失效')]
    unknown = historical_row('000006.SZ', '待核甲', '2026-12-09', 7.)
    unknown['current_status'] = '当前待核验'
    recent['rows'].extend([historical_row('000007.SZ', '历史丁', '2026-12-08', 2.), unknown, pullback,
                           historical_row('000008.SZ', '历史丙', '2026-12-08', 2.),
                           historical_row('000009.SZ', '更早命中', '2026-12-07', 9.)])
    recent['verified_dates'] = ['2026-12-07', '2026-12-08', '2026-12-09', DAY]
    recent['counts'].update(union_observed=7, historical_only_observed=6, current_unknown_observed=1)
    body, codes = phone_card.render(recent, data)
    assert codes == [X]
    assert '**近 5 日仅历史命中 5 只**' in body
    assert '历史命中中 1 只今日待核' in body
    assert [line for line in body.splitlines() if line.startswith('- ')] == [
        '- 历史甲 000004 · 12-09 A · 2.50 倍',
        '- 历史乙 000005 · 12-08 B · 4.50 倍 · 结构失效',
        '- 历史丁 000007 · 12-08 A · 2.00 倍',
    ]
    assert body.count(X[:6]) == 1


def test_history_cannot_use_an_unverified_open_day(monkeypatch):
    monkeypatch.setattr(phone_card, 'HISTORY_FROM', DAY)
    with pytest.raises(ValueError, match='历史命中日期未核验'):
        phone_card.render(*sample())


def test_ties_are_counted_and_a_double_leader_is_printed_once():
    a=[stock(X,'甲',3.,10),stock(Y,'乙',3.,10)]
    text,codes=phone_card.render(*sample(a))
    assert codes == [] and '2 只5日相对放量并列最高' in text and '更早起点待核' in text
    text,codes=phone_card.render(*sample(a[:1]))
    assert codes == [X] and text.count(X[:6]) == 1 and '至少 10 天' in text and '3.00 倍' in text
    text,codes=phone_card.render(*sample(b=a))
    assert codes == [] and '2 只同在最近的' in text


def test_missing_data_unknown_prior_and_structural_alerts():
    a=stock(X,'甲',1,0)
    a.update(status='missing-data')
    recent,data=sample([a])
    recent['counts'].update(current_unknown_observed=1,pending_limit_down=2)
    recent['rows'][-1]['B_structures']=[{'status':'结构已失效'},{'status':'待核验'}]
    data['changes'].update(previous_date=None,A_to_B=None)
    text,codes=phone_card.render(recent,data)
    assert not codes and '上期变化待核' in text and '仅在此前命中' not in text
    for phrase in ('历史命中中 1 只今日待核','跌停资格待核 2','5日板内可比 0/1',
                   '2 倍 **待核**（可核 0/1 只）','结构失效 1','结构待核 1'):
        assert phrase in text


def test_partial_sector_and_missing_candidates_are_scoped():
    a,b=stock(X,'甲',3.,2),stock(Y,'乙',2.,5)
    a['members']=42
    b['status']='missing-data'
    text,codes=phone_card.render(*sample([a,b]))
    assert codes == [X] and '板内第 1，40/42 只可比' in text
    assert '可比候选中' in text and '可核样本中连续达 2 倍最久' in text
    assert '2 倍 **1 只**（可核 1/2 只）' in text


def archived_sample(run):
    recent,data=sample([stock(X,'甲',3.,5),stock(Y,'乙',2.,1)])
    recent['verified_dates'].insert(0, '2026-12-09')
    def seal(folder,obj):
        folder.mkdir(parents=True)
        raw=encode(obj).encode()
        key=hashlib.sha256(raw).hexdigest()
        path=folder/(key+'.json')
        path.write_bytes(raw)
        return path
    source=seal(run/'enhanced-v2/recent-shapes',recent)
    source.with_suffix('.validation.json').write_text(encode(dict(status='passed',date=DAY,version=selection_version,
         evidence_sha256=source.stem, counts=recent['counts'])))
    data['recent_evidence']=str(source)
    evidence=seal(run/'enhanced-v2/final-comparison',data)
    full=evidence.with_suffix('.full.md')
    full.write_text('完整名单')
    long_list=evidence.with_suffix('.mobile.md')
    long_list.write_text('归档逐股长版')
    evidence.with_suffix('.validation.json').write_text(encode(dict(status='passed',date=DAY,
        version=data['version'],evidence_sha256=evidence.stem, full_report_sha256=phone_card.sha(full),
        mobile_sha256=phone_card.sha(long_list), recent_sha256=source.stem, counts=recent['counts'],
        verified_phone_rows=len(recent['rows']))))
    (run/'enhanced-v2/report.json').write_text('{}')
    return source,full


@pytest.fixture
def antigravity(monkeypatch):
    request = Mock(side_effect=lambda brief: {slot: options[-1] for slot, options in brief['choices'].items()})
    monkeypatch.setattr(phone_card.phone_wording, 'request_wording', request)
    return request


def test_daily_sends_only_verified_card_and_deduplicates(tmp_path,monkeypatch,capsys,antigravity):
    monkeypatch.setattr(phone_card, 'HISTORY_FROM', DAY)
    run=tmp_path/DAY
    source,full=archived_sample(run)
    monkeypatch.setattr(delivery,'load_verified',lambda r: {'date':DAY})
    monkeypatch.setattr(delivery,'prepare_persistence',lambda *args: ({},'base.full.md'))
    monkeypatch.setattr(delivery,'prepare_recent_shapes',lambda *args: ({},str(source.with_suffix('.full.md'))))
    monkeypatch.setattr(final_comparison,'prepare',lambda *args: ('归档逐股长版',str(full)))
    sender=Mock()
    monkeypatch.setattr('pushers.dingtalk_pusher.DingTalkPusher',lambda **_: sender)
    delivery.main(run,'codex_automation',False)
    out=json.loads(capsys.readouterr().out)
    card=Path(out['phone_card']).read_text()
    assert out['parts']==1 and Path(out['body']).read_text()==card and '归档逐股长版' not in card
    assert card.splitlines()[2:4] == [
        '三日成交量递增的候选 **2 只**  ',
        '其中连续至少两日放量达 2 倍 **1 只**（逐日比此前 20 日均量）  ',
    ]
    validation = json.loads(Path(out['phone_card_validation']).read_text())
    assert validation['featured_codes'] == [X]
    assert validation['historical_samples'] == [dict(code=OLD, name='历史甲', occurrence_date='2026-12-09',
                                                    stage='A', volume_ratio=2.5)]
    assert '- 历史甲 000004 · 12-09 A · 2.50 倍' in card
    assert validation['wording'] == out['wording'] and out['wording']['provider'] == 'antigravity'
    for _ in range(2):
        delivery.main(run,'codex_automation',True)
    sender.send_markdown.assert_called_once_with('堆量观察 · '+DAY,card)
    receipt=json.loads(Path(out['body']).with_suffix('.json').read_text())
    assert receipt['phone_card_validation_sha256'] == out['phone_card_validation_sha256']
    assert receipt['wording'] == validation['wording']
    antigravity.assert_called_once()
    full.write_text('漂移')
    with pytest.raises(ValueError,match='校验不通过'):
        delivery.main(run,'codex_automation',True)
    assert sender.send_markdown.call_count==1


@pytest.mark.parametrize('first_sent',[True, False])
def test_same_card_after_full_report_revision_keeps_actual_delivery_version(tmp_path,monkeypatch,capsys,
                                                                       first_sent,antigravity):
    run=tmp_path/DAY
    source,full=archived_sample(run)
    monkeypatch.setattr(delivery,'load_verified',lambda r: {'date':DAY})
    monkeypatch.setattr(delivery,'prepare_persistence',lambda *args: ({},'base.full.md'))
    monkeypatch.setattr(delivery,'prepare_recent_shapes',lambda *args: ({},str(source.with_suffix('.full.md'))))
    monkeypatch.setattr(final_comparison,'prepare',lambda *args: ('逐股',str(full)))
    sender=Mock()
    sender.initialize.return_value=first_sent
    monkeypatch.setattr('pushers.dingtalk_pusher.DingTalkPusher',lambda **_: sender)
    if first_sent:
        delivery.main(run,'codex_automation',True)
    else:
        with pytest.raises(SystemExit):
            delivery.main(run,'codex_automation',True)
    original=full
    old_evidence=full.with_name(full.name.replace('.full.md','.json'))
    revised=encode(dict(json.loads(old_evidence.read_text()), supplemental_source='更正版')).encode()
    key=hashlib.sha256(revised).hexdigest()
    updated=full.parent/(key+'.json')
    updated.write_bytes(revised)
    full=updated.with_suffix('.full.md')
    full.write_text('修订后的完整报告')
    updated.with_suffix('.mobile.md').write_bytes(old_evidence.with_suffix('.mobile.md').read_bytes())
    checked=json.loads(old_evidence.with_suffix('.validation.json').read_text())
    checked.update(evidence_sha256=key,full_report_sha256=phone_card.sha(full))
    updated.with_suffix('.validation.json').write_text(encode(checked))
    capsys.readouterr()
    sender.initialize.return_value=True
    delivery.main(run,'codex_automation',True)
    result=json.loads(capsys.readouterr().out)
    receipt=json.loads(Path(result['receipt']).read_text())
    assert sender.send_markdown.call_count==1
    antigravity.assert_called_once()
    if first_sent:
        assert result['status']=='already_sent' and not result['same_report_version']
        assert result['delivered_full_report']==receipt['full_report']==str(original)
    else:
        assert result['status']=='sent' and receipt['full_report']==str(full)
        assert receipt['previous_bindings'][0]['full_report']==str(original)


def test_legacy_fact_day_keeps_its_original_wording(tmp_path, monkeypatch, antigravity):
    monkeypatch.setattr(phone_card, 'ANTIGRAVITY_FROM', '2026-12-11')
    run = tmp_path / DAY
    _, full = archived_sample(run)
    body, details = phone_card.prepare(run, full, 'codex_automation')
    assert '三日成交量递增 **2 只**' in body
    assert details['presentation_version'] == phone_card.LEGACY_FORMAT
    antigravity.assert_not_called()


def test_successful_facts_are_not_sent_again_after_wording_cache_loss(tmp_path, monkeypatch, capsys, antigravity):
    run = tmp_path / DAY
    source, full = archived_sample(run)
    monkeypatch.setattr(delivery, 'load_verified', lambda _: {'date': DAY})
    monkeypatch.setattr(delivery, 'prepare_persistence', lambda *args: ({}, 'base.full.md'))
    monkeypatch.setattr(delivery, 'prepare_recent_shapes', lambda *args: ({}, str(source.with_suffix('.full.md'))))
    monkeypatch.setattr(final_comparison, 'prepare', lambda *args: ('逐股', str(full)))
    sender = Mock()
    monkeypatch.setattr('pushers.dingtalk_pusher.DingTalkPusher', lambda **_: sender)

    delivery.main(run, 'codex_automation', True)
    original = json.loads(capsys.readouterr().out)
    receipt_path = Path(original['receipt'])
    original_receipt = receipt_path.read_bytes()
    original_body = receipt_path.with_suffix('.md').read_text()
    cache, = (full.parent / 'phone-cards/wording').glob('*.json')
    cache.unlink()
    antigravity.side_effect = lambda brief: {slot: options[0] for slot, options in brief['choices'].items()}

    delivery.main(run, 'codex_automation', True)
    retry = json.loads(capsys.readouterr().out)
    sender.send_markdown.assert_called_once_with('堆量观察 · ' + DAY, original_body)
    assert antigravity.call_count == 2
    assert retry['status'] == 'already_sent' and retry['receipt'] == str(receipt_path)
    assert receipt_path.read_bytes() == original_receipt
    assert len(list(receipt_path.parent.glob('*.json'))) == 1


@pytest.mark.parametrize('failure', ['number', 'claim', 'omission', 'timeout'])
def test_unverified_wording_blocks_delivery(tmp_path, monkeypatch, antigravity, failure):
    run = tmp_path / DAY
    source, full = archived_sample(run)
    monkeypatch.setattr(delivery, 'load_verified', lambda _: {'date': DAY})
    monkeypatch.setattr(delivery, 'prepare_persistence', lambda *args: ({}, 'base.full.md'))
    monkeypatch.setattr(delivery, 'prepare_recent_shapes', lambda *args: ({}, str(source.with_suffix('.full.md'))))
    monkeypatch.setattr(final_comparison, 'prepare', lambda *args: ('逐股', str(full)))
    sender = Mock()
    monkeypatch.setattr('pushers.dingtalk_pusher.DingTalkPusher', sender)

    def invalid(brief):
        choices = {slot: options[-1] for slot, options in brief['choices'].items()}
        if failure == 'timeout':
            raise RuntimeError('反重力生成短卡超时')
        if failure == 'omission':
            del choices['two_days']
        elif failure == 'number':
            choices['two_days'] = choices['two_days'].replace('**1 只**', '**8 只**')
        else:
            choices['peer_leader'] += '它是板块龙头。'
        return choices

    antigravity.side_effect = invalid
    with pytest.raises((ValueError, RuntimeError), match='反重力'):
        delivery.main(run, 'codex_automation', True)
    sender.assert_not_called()
    assert full.is_file()
    assert not list((full.parent / 'phone-cards').rglob('*.json'))


def test_historical_daily_entrypoints_preserve_archives(tmp_path, monkeypatch):
    monkeypatch.setattr(enrich, 'ROOT', tmp_path)
    run = tmp_path / 'data/reports/volume-buildup/runs/2020-12-04'
    official = run / 'enhanced-v2/report.json'
    official.parent.mkdir(parents=True)
    official.write_bytes(b'archived report')
    for call in (enrich.build, verify_enriched.main):
        with pytest.raises(ValueError, match='历史请用完整报告预览'):
            call(run, 'codex_automation')
    with pytest.raises(ValueError, match='历史请用完整报告预览'):
        delivery.main(run, 'codex_automation', True)
    assert official.read_bytes() == b'archived report'
    assert not (official.parent / 'dingtalk').exists()


def test_optimized_python_blocks_delivery_before_any_io():
    scripts = Path(__file__).resolve().parents[1]
    result = subprocess.run(
        [sys.executable, '-O', '-m', 'tools.volume_buildup.deliver_enriched', '--run-dir',
         'absent/2020-12-04', '--input-by', 'codex_automation', '--send'],
        cwd=scripts, env={**os.environ, 'PYTHONDONTWRITEBYTECODE': '1'},
        text=True, capture_output=True, timeout=10,
    )
    assert result.returncode != 0 and '需启用 Python 校验断言' in result.stderr
    assert 'FileNotFoundError' not in result.stderr


def test_historical_preview_names_the_short_card_and_keeps_detailed_list(tmp_path, monkeypatch, capsys, antigravity):
    monkeypatch.setattr(enrich, 'ROOT', tmp_path)
    run = tmp_path / 'data/reports/volume-buildup/runs' / DAY
    source, full = archived_sample(run)
    monkeypatch.setattr(final_comparison.cohorts, 'archived_recent', lambda *_: source)
    monkeypatch.setattr(final_comparison, 'prepare', lambda *_: ('逐股', str(full)))
    monkeypatch.setattr(sys, 'argv', ['preview', '--run-dir', str(run), '--input-by', 'codex_automation'])
    final_comparison.main()
    result = json.loads(capsys.readouterr().out)
    assert result['status'] == 'verified_preview'
    assert Path(result['phone_card']).read_text().count('688262') == 1
    assert Path(result['mobile']).read_text() == '归档逐股长版'
    assert not (run / 'enhanced-v2/dingtalk').exists()
    antigravity.assert_not_called()


@pytest.mark.parametrize("day", ["2026-12-14", "2026-12-15"])
def test_new_card_from_sealed_data_to_delivery_and_final_audit(tmp_path, monkeypatch, capsys, day):
    """Exercise the tracking edition with synthetic trading dates and no network."""
    import datetime
    import sqlite3
    import pandas as pd
    from tools.volume_buildup import audit_tracking, stage_c, peer_five

    days = pd.bdate_range(end=day, periods=30).strftime('%Y-%m-%d').tolist()
    run = tmp_path / 'data/reports/volume-buildup/runs' / day
    out = run / 'enhanced-v2'
    out.mkdir(parents=True)
    monkeypatch.setattr(enrich, 'ROOT', tmp_path)
    monkeypatch.setattr(audit_tracking, 'ROOT', tmp_path)
    clock = Mock()
    clock.datetime.now.return_value = datetime.datetime.fromisoformat(day+"T21:40:00")
    for module in (audit_tracking, enrich):
        monkeypatch.setattr(module, 'dt', clock)
    with sqlite3.connect(tmp_path/'data/trade.db') as db:
        db.execute('CREATE TABLE trade_calendar(date TEXT, is_open INTEGER, exchange TEXT)')
        db.executemany("INSERT INTO trade_calendar VALUES(?, ?, 'SSE')",
                       [(d, int(d in days)) for d in pd.date_range(days[0], day).strftime('%Y-%m-%d')])

    def seal(folder, obj):
        folder.mkdir(exist_ok=True)
        raw = encode(obj).encode()
        path = folder/(hashlib.sha256(raw).hexdigest()+'.json')
        path.write_bytes(raw)
        full = path.with_suffix('.full.md')
        full.write_text(stage_c.report(obj['stage_c']) if 'stage_c' in obj else '测试报告')
        if 'peer_five' in obj:
            full.write_text(full.read_text() + '\n' + peer_five.report(obj['peer_five']))
        return path, full, dict(status='passed',date=day,counts=obj['counts'],version=obj['version'],
                                evidence_sha256=path.stem,full_report_sha256=enrich.sha(full))

    monkeypatch.setattr(sys.modules[__name__], 'DAY', day)
    candidate = stock(X, '当日甲', 3., 5)
    candidate.update(ratio5=3.)
    recent, data = sample([candidate])
    recent.update(days=days[-5:], verified_dates=days[-5:], gaps=[])
    for row in recent['rows']:
        row['limit_down_check'] = dict(status='clear')
    source, original, check = seal(out/'recent-shapes', recent)
    enrich.dump(source.with_suffix('.validation.json'), check)
    daily = run/'cache/daily.pkl'
    daily.parent.mkdir()
    df = pd.DataFrame([dict(trade_date=d, ts_code=code, vol=25 if d==day else 10, adj_factor=1,
                             open=10, high=11, low=9, close=10, amount=100)
                       for d in days for code in (X, Y, OLD)])
    df.to_pickle(daily)
    data['market_coverage'].update(start=days[0], open_days=len(days))
    data['persistence'].update(days=days, peers=[candidate])
    data['changes'].update(previous_date=None)
    data.update(recent_evidence=str(source),sources={str(daily):enrich.sha(daily)},
                peers=dict(counts=dict(A=1,B=0)),market_exclusions={},feedback=dict(archive_gaps=[]),
                backtest='not_performed')
    event = dict(code=Y, name='当日丙', date=day, limit_date=days[-6],
                 volume_ratio=2.6, pullback_bars=2, today_ratio=.58)
    if day >= stage_c.MA5_FROM:
        event.update(close=10, ma5_checks=[dict(date=d, close=10, ma5=10, below=False) for d in days[-2:]])
    scans = {d: ({Y: 'no_limit'}, {}) for d in days[-5:-1]}
    historical = dict(event, code=Z, name='历史丙', date=days[-3], limit_date=days[-8], close=10)
    scans[days[-3]] = ({Y: 'no_limit', Z: 'matched'}, {Z: historical})
    scans[day] = ({Y: 'matched', Z: 'latest_limit_too_recent'}, {Y: event})
    group = stage_c.summarize(days[-5:], scans)
    closes = [10] * 6 + [11, 12.1]
    bars = pd.DataFrame([dict(ts_code=Z, trade_date=d, close=v, high=v, vol=100, adj_factor=1)
                         for d, v in zip(days[-8:], closes)])
    limits = {d: [dict(ts_code=Z, trade_date=d, up_limit=v)] for d, v in zip(days[-2:], closes[-2:])}
    group['history'] = stage_c.track_history(group, days, bars, limits)
    replay = Mock(return_value=group)
    monkeypatch.setattr(stage_c, 'build', replay)
    data.update(stage_c=group, program_sha256={'stage_c.py': enrich.sha(stage_c.__file__)})
    if day >= stage_c.MA5_FROM:
        identities = {code: {'name': name} for code, name in ((X,'当日甲'),(Y,'当日丙'))}
        mapping = {code: {'sw_l2':'测试行业'} for code in identities}
        monkeypatch.setattr(final_comparison.cohorts,'read_members',lambda *args: (identities,mapping))
        data['peer_five'] = peer_five.build(days, df, identities, mapping, recent, group)
        data['program_sha256']['peer_five.py'] = enrich.sha(peer_five.__file__)
    evidence, full, check = seal(out/'final-comparison', data)
    mobile = evidence.with_suffix('.mobile.md')
    mobile.write_bytes(full.read_bytes())
    if 'peer_five' in data:
        check['peer_five_sha256'] = peer_five.digest(data['peer_five'])
    check['stage_c'] = group['counts']
    check.update(verified_phone_rows=2, recent_sha256=source.stem, mobile_sha256=enrich.sha(mobile),
                 persistence=dict(status='passed'))
    enrich.dump(evidence.with_suffix('.validation.json'), check)
    enrich.dump(run/'report.json', {})
    enrich.dump(run/'run-receipt.json', dict(market_date=day,delivery_ready=True,status='partial',
        artifact_sha256={'report.json':enrich.sha(run/'report.json')},sector_source_status='partial',
        source_calls=0,reused_historical_sources=1,retry_calls=0,source_failures=0,failed_attempts=0))
    enrich.dump(out/'report.json',dict(date=day, status='partial',source_sha256={},counts={'A':1,'B':0}))
    (out/'report.md').write_text('底稿')
    enrich.dump(out/'validation.json',dict(status='passed',report_sha256=enrich.sha(out/'report.json'),
                                            markdown_sha256=enrich.sha(out/'report.md')))
    monkeypatch.setattr(delivery, 'load_verified', lambda _: {})
    monkeypatch.setattr(delivery, 'prepare_persistence', lambda *a: ({},'unused'))
    monkeypatch.setattr(delivery, 'prepare_recent_shapes', lambda *a: ({},str(original)))
    monkeypatch.setattr(final_comparison, 'prepare', lambda *a: ('详情',str(full)))
    request = Mock(side_effect=RuntimeError('unavailable'))
    monkeypatch.setattr(phone_card.phone_wording, 'request_wording',request)
    monkeypatch.setattr('dotenv.load_dotenv', Mock())
    sender = Mock()
    monkeypatch.setattr('pushers.dingtalk_pusher.DingTalkPusher', lambda **kw:sender)
    delivery.main(run,'codex_automation',False)
    prepared = json.loads(capsys.readouterr().out)
    assert prepared['wording']['provider']=='verified_template'
    assert '2.50倍↑' in Path(prepared['phone_card']).read_text()
    assert '连续2日涨停' in Path(prepared['phone_card']).read_text()
    replay.return_value = dict(group, history={})
    with pytest.raises(AssertionError):
        audit_tracking.run(run, 'codex_automation', False)
    sender.send_markdown.assert_not_called()
    replay.return_value = group
    assert audit_tracking.run(run, 'codex_automation', False)['stage_c_history']['samples'] == [Z]
    sender.initialize.return_value = False
    with pytest.raises(SystemExit):
        delivery.main(run,'codex_automation',True)
    with pytest.raises(ValueError, match='送达未确认'):
        audit_tracking.run(run,'codex_automation',True)
    assert not (out/'run-receipt.json').exists()
    failure, = (out/'delivery-failures').glob('*.json')
    assert enrich.read(failure)['status'] == 'failed_configuration'
    sender.initialize.return_value = True
    delivery.main(run,'codex_automation',True)
    receipt = audit_tracking.run(run,'codex_automation',True)
    assert enrich.sha(failure) == failure.stem
    assert all(enrich.sha(run/name) == digest for name, digest in receipt['sha256'].items())
    assert receipt['delivery']['status']=='sent'
    assert receipt['tracking']['active']==1 and receipt['featured_codes']==[X,Y]
    assert receipt['stage_c'] == group['counts']
    assert receipt['stage_c_history'] == group['history']
    assert '连续缩量2日' in Path(prepared['phone_card']).read_text()
    delivery.main(run,'codex_automation',True)
    sender.send_markdown.assert_called_once()
    request.assert_called_once()
    daily.write_bytes(b'changed')
    with pytest.raises(ValueError,match='摘要'):
        delivery.main(run,'codex_automation',True)
    sender.send_markdown.assert_called_once()


def test_stage_c_does_not_displace_a_or_b_or_use_historical_names():
    from tools.volume_buildup import stage_c

    recent, data = sample()
    event = dict(code=X, name='当日丙', date=DAY, limit_date='2026-11-27',
                 volume_ratio=3, pullback_bars=2, today_ratio=.52)
    group = stage_c.summarize([DAY], {DAY:({X:'matched'},{X:event})})
    data['stage_c'] = group
    body, codes = phone_card.render(recent,data)
    assert codes == [X] and '连续缩量2日' in body and '52%' in body
    assert recent['counts']['current_A'] == recent['counts']['current_B'] == 0
    recent,data = sample([stock(X,'甲',3.4,2),stock(Y,'乙',2.5,5)],[stock(Z,'丙',0,0)])
    data['stage_c'] = group
    body,codes = phone_card.render(recent,data)
    assert codes == [X,Y,Z] and 'C 板后高量再缩量' in body
    assert '当日丙' not in body
