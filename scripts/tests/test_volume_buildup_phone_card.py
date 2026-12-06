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

DAY = '2026-12-04'
X, Y, Z, OLD = '688262.SH', '300659.SZ', '000003.SZ', '000004.SZ'


def stock(code, name, relative, streak):
    return dict(code=code, name=name, industry='半导体', status='complete', rank5=1, valid_n=40, members=40,
                relative5=relative, streaks={'2': {'days':streak, 'at_least':streak == 10}})


def sample(a=(), b=()):
    rows = []
    for p, stage in [(x,'A') for x in a] + [(x,'B') for x in b]:
        event=dict(p, stage=stage, occurrence_date=DAY, third_bar='rising_yang',
                   limit_date='2026-12-01', pullback_bars=3, post_mean_ratio=.55)
        rows.append(dict(code=p['code'], current_stages=[stage], events=[event], B_structures=[]))
    rows.append(dict(code=OLD, current_stages=[], events=[], B_structures=[]))
    counts=dict(current_A=len(a), current_B=len(b), union_observed=len(rows), historical_only_observed=1,
                current_unknown_observed=0, pending_limit_down=0)
    recent=dict(date=DAY, counts=counts, rows=rows, verified_dates=[DAY], version=selection_version,
                status='partial', current_rule_exclusions=[], pending_limit_down=[], excluded_beijing=[], excluded_limit_down=[])
    groups={s:dict(new=[], retained=[], exited=[], entry_unknown=[], exit_unknown=[]) for s in ('A','B')}
    data=dict(date=DAY, version=final_comparison.VERSION, selection_version=selection_version, counts=counts,
              status='partial', changes=dict(previous_date='2026-12-03',stages=groups,A_to_B=[]),
              persistence=dict(candidates=list(a)), market_coverage=dict(target_covered=90,eligible_universe=100))
    return recent, data


def test_three_roles_history_only_count_and_zero_does_not_fill_a_slot():
    a=[stock(X,'甲',3.4,2),stock(Y,'乙',2.5,5)]
    recent,data=sample(a,[stock(Z,'丙',0,0)])
    body,codes=phone_card.render(recent,data)
    assert codes == [X,Y,Z] and OLD[:6] not in body
    assert '3.40 倍' in body and '5 天' in body and '55%' in body
    assert '部分覆盖' in body and '1/5 日' in body and '近5日另有 1 只' in body
    assert len(body)<300
    assert phone_card.render(*sample())[1] == []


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
    for phrase in ('历史命中中 1 只今日待核','跌停资格待核 2','5日板内可比 0/1','持续性可核 0/1','结构失效 1','结构待核 1'):
        assert phrase in text


def test_partial_sector_and_missing_candidates_are_scoped():
    a,b=stock(X,'甲',3.,2),stock(Y,'乙',2.,5)
    a['members']=42
    b['status']='missing-data'
    text,codes=phone_card.render(*sample([a,b]))
    assert codes == [X] and '板内第 1，40/42 只可比' in text
    assert '可比候选中' in text and '可核样本中放量持续最久' in text


def archived_sample(run):
    recent,data=sample([stock(X,'甲',3.,5),stock(Y,'乙',2.,1)])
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


def test_daily_sends_only_verified_card_and_deduplicates(tmp_path,monkeypatch,capsys):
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
    assert json.loads(Path(out['phone_card_validation']).read_text())['featured_codes'] == [X]
    for _ in range(2):
        delivery.main(run,'codex_automation',True)
    sender.send_markdown.assert_called_once_with('堆量观察 · '+DAY,card)
    receipt=json.loads(Path(out['body']).with_suffix('.json').read_text())
    assert receipt['phone_card_validation_sha256'] == out['phone_card_validation_sha256']
    full.write_text('漂移')
    with pytest.raises(ValueError,match='校验不通过'):
        delivery.main(run,'codex_automation',True)
    assert sender.send_markdown.call_count==1


@pytest.mark.parametrize('first_sent',[True, False])
def test_same_card_after_full_report_revision_keeps_actual_delivery_version(tmp_path,monkeypatch,capsys,first_sent):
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
    if first_sent:
        assert result['status']=='already_sent' and not result['same_report_version']
        assert result['delivered_full_report']==receipt['full_report']==str(original)
    else:
        assert result['status']=='sent' and receipt['full_report']==str(full)
        assert receipt['previous_bindings'][0]['full_report']==str(original)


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


def test_historical_preview_names_the_short_card_and_keeps_detailed_list(tmp_path, monkeypatch, capsys):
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
