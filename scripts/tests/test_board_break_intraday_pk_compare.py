"""冻结行情对照只接受完整的同源旧对局，另存对照报告。"""
from copy import deepcopy
import json

import pytest

from services.board_break_intraday import data, pk, store
from tools import board_break_pk_compare as compare


def test_verify_pairs_rejects_incorrect_rank_and_missing_match():
    result = dict(status='complete', total=1,
                  matches=[dict(a='A', b='B', state='valid', winner='B')],
                  rows=[dict(code='B', wins=1, losses=0, rank=1), dict(code='A', wins=0, losses=1, rank=2)])
    assert list(compare._verified_pairs(result, {'A', 'B'})) == [('A', 'B')]
    invalid = deepcopy(result)
    invalid['rows'][0]['rank'] = 2
    with pytest.raises(data.EvidenceError, match='名次'):
        compare._verified_pairs(invalid, {'A', 'B'})
    invalid['matches'] = []
    with pytest.raises(data.EvidenceError, match='覆盖'):
        compare._verified_pairs(invalid, {'A', 'B'})


def test_comparison_binds_minute_and_sector_sources_and_lists_changed_matches(tmp_path, monkeypatch):
    codes = ['600000.SH', '600001.SH']
    cards = [dict(name=n, code=c, pre_close=10, pct_chg=1, rows_sha256=data.digest([c])) for c, n in zip(codes, '甲乙')]
    source = dict(date='2026-11-27', stage='tail', mode='live', status='complete', candidate_coverage=True,
                  candidate_count=2, cutoff='2026-11-27T14:50:00+08:00', candidates=cards, excluded=[],
                  unverified=[], evaluation={'status': 'not_run'})
    batch = store.save(tmp_path, source, '原始归档')
    snap = tmp_path / '行业.json'
    ev = {k:source[k] for k in ('date','cutoff','stage')}
    ev.update(mode='rehearsal', candidates=cards)

    def standings(winner, policy, evidence):
        ordered = sorted(cards, key=lambda row: row['code'] != winner)
        rows = [dict(code=row['code'], name=row['name'], reason='胜负依据',
                     wins=1-i, losses=i, rank=i+1) for i, row in enumerate(ordered)]
        return dict(status='complete', policy=policy, total=1, evidence=evidence, evidence_sha256=data.digest(evidence),
                    matches=[dict(a=codes[0], b=codes[1], state='valid', method='sector', winner=winner,
                                  reason='同一窗口原值比较')], rows=rows)

    old = standings(codes[0], 'intraday-pairwise-v1', ev)
    old_receipt = tmp_path / 'old.json'
    receipt = dict(pk=old, source_sha256=store.load(batch)[1])
    old_receipt.write_bytes(store.encode(receipt))
    sec = dict(path=str(snap), captured_at='2026-11-27T14:46:36+08:00', basis='参考昨收至板块快照',
               expected=2, valid=2, by_code={c:{'status':'complete'} for c in codes})
    new = standings(codes[1], pk.POLICY, dict(ev, sector=sec))
    monkeypatch.setattr(compare.service, 'rank_candidates', lambda *a, **kw:new)
    saved = compare.compare(batch, old_receipt, snap, 'USER', tmp_path)
    result, _ = store.load(saved)
    assert result['mode'] == 'rehearsal' and result['stage'] == 'pk-compare-tail'
    assert result['changes'][0]['gained'] == [codes[0]] and result['changes'][1]['lost'] == [codes[1]]
    md = saved.with_name('report.md').read_text()
    assert '14:46:36' in md and '胜方改变的交手（1 场）' in md
    assert store.load(batch)[0] == source
    bad = json.loads(old_receipt.read_text())
    bad['pk']['evidence']['candidates'][0]['pre_close'] = 8
    bad['pk']['evidence_sha256'] = data.digest(bad['pk']['evidence'])
    old_receipt.write_bytes(store.encode(bad))
    with pytest.raises(data.EvidenceError, match='参考昨收'):
        compare.compare(batch, old_receipt, snap, 'USER', tmp_path)
