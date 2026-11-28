"""在原盘中行情上重排 PK，核对同一组股票的旧逐场回执，另存历史对照。"""
import argparse
from datetime import datetime
from itertools import combinations
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / 'scripts'))

from services.board_break.pk import rank_matches
from services.board_break_intraday import data, pk, pk_report, service, store


def _verified_pairs(standings, codes):
    if standings['status'] != 'complete':
        raise data.EvidenceError('存在未决对局，无法生成名次对照')
    pairs = {}
    wins = dict.fromkeys(codes, 0)
    for match in standings['matches']:
        key = tuple(sorted((match['a'], match['b'])))
        if (key in pairs or match['state'] != 'valid' or match['winner'] not in key
                or any(code not in codes for code in key)):
            raise data.EvidenceError('对局身份、唯一性或胜方异常')
        pairs[key] = match
        wins[match['winner']] += 1
    if set(pairs) != set(combinations(sorted(codes), 2)) or standings['total'] != len(pairs):
        raise data.EvidenceError('对局覆盖不完整')
    ranks = rank_matches(list(codes), wins, standings['matches'])
    if (len(standings['rows']) != len(codes) or {r['code'] for r in standings['rows']} != codes
            or any((r['wins'], r['losses'], r['rank']) !=
                   (wins[r['code']], len(codes)-1-wins[r['code']], ranks[r['code']])
                   for r in standings['rows'])):
        raise data.EvidenceError('逐场结果与名次不一致')
    return pairs


def compare(batch, previous_receipt, sector_report, input_by, output_root):
    source, checksum = store.load(batch)
    raw_receipt = previous_receipt.read_bytes()
    previous = json.loads(raw_receipt)
    if (not input_by.strip() or source['mode'] != 'live' or not source['candidate_coverage']
            or previous['source_sha256'] != checksum or source['stage'] not in ('tail', 'open-review')):
        raise data.EvidenceError('请求者、原时点或旧 PK 回执与正式批次不符')
    if source['candidate_count'] < 2:
        raise data.EvidenceError('新旧对局比较至少需要两只数值候选')
    old = previous['pk']
    if old.get('policy') != 'intraday-pairwise-v1':
        raise data.EvidenceError('旧回执应为原盘中模型 PK v1')
    replay = dict(source, mode='rehearsal')
    standings = service.rank_candidates(replay, False, pk.run, sector_report=sector_report,
                                        sector_root=output_root.parent / 'intraday-events')
    if standings['status'] != 'complete':
        raise data.EvidenceError('新 PK 未完成：' + standings['reason'])
    evidence = standings['evidence']
    sector = evidence['sector']
    if (not sector.get('captured_at') or not sector.get('path')
            or Path(sector['path']).resolve() != sector_report.resolve()
            or not any(s['status'] in ('complete', 'bounded') for s in sector['by_code'].values())):
        raise data.EvidenceError('未能绑定所指定的板块快照')
    def fingerprints(ev):
        return sorted((c['code'], c['name'], c['rows_sha256'], c['pre_close']) for c in ev['candidates'])
    if (old['evidence_sha256'] != data.digest(old['evidence'])
            or any(old['evidence'][k] != evidence[k] for k in ('stage', 'date', 'cutoff'))
            or fingerprints(old['evidence']) != fingerprints(evidence)):
        raise data.EvidenceError('新旧股票集合、参考昨收或分钟路径不同')
    codes = {c['code'] for c in evidence['candidates']}
    old_pairs, new_pairs = (_verified_pairs(s, codes) for s in (old, standings))
    previous_rows = {r['code']: r for r in old['rows']}
    names = {r['code']: r['name'] for r in standings['rows']}
    lines = [f"# {source['date']} {source['cutoff'][11:16]} 盘中 PK 新旧对照", '',
             f"个股截止 {source['cutoff']}。行业快照 {sector['captured_at']}。取自同一正式批次的历史回放。",
             '', '|候选|旧名次（胜）|新名次（胜）|对原对手新增胜场|对原对手新增负场|',
             '|---|---:|---:|---|---|']
    changes = []
    for row in standings['rows']:
        code = row['code']
        previous_row = previous_rows[code]
        gained, lost = [], []
        for key, match in new_pairs.items():
            if code in key and match['winner'] != old_pairs[key]['winner']:
                opponent = key[1] if code == key[0] else key[0]
                (gained if match['winner'] == code else lost).append(opponent)
        changes.append(dict(code=code, old_rank=previous_row['rank'], new_rank=row['rank'],
                            old_wins=previous_row['wins'], new_wins=row['wins'], gained=gained, lost=lost))
        lines.append(f"|{names[code]}（{code}）|{previous_row['rank']}（{previous_row['wins']}）|"
                     f"{row['rank']}（{row['wins']}）|{'、'.join(names[c] for c in gained) or '无'}|"
                     f"{'、'.join(names[c] for c in lost) or '无'}|")
    flipped = [key for key, match in new_pairs.items() if match['winner'] != old_pairs[key]['winner']]
    lines.extend(['', f'### 胜方改变的交手（{len(flipped)} 场）'])
    if flipped:
        lines.extend(['', '|双方|旧胜方及判据|新胜方及判据|', '|---|---|---|'])
        for key in flipped:
            before, after = old_pairs[key], new_pairs[key]
            lines.append(f"|{names[key[0]]}／{names[key[1]]}|{names[before['winner']]}。"
                         f"{before['reason'].replace('|', '／')}|{names[after['winner']]}。"
                         f"{after['reason'].replace('|', '／')}|")
    lines.extend(pk_report.render_rows(dict(replay, pk=standings)))
    result = dict(mode='rehearsal', date=source['date'], stage='pk-compare-'+source['stage'],
                  input_by=input_by, status='complete', replayed_at=datetime.now(data.TZ).isoformat(),
                  source_manifest=str(batch.resolve()), source_sha256=checksum,
                  previous_receipt_sha256=store.sha(raw_receipt), previous_pk=old, pk=standings, changes=changes)
    return store.save(output_root, result, '\n'.join(lines)+'\n')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--batch', type=Path, required=True)
    parser.add_argument('--previous-pk', type=Path, required=True)
    parser.add_argument('--sector-report', type=Path, required=True)
    parser.add_argument('--input-by', required=True)
    args = parser.parse_args()
    try:
        out = compare(args.batch, args.previous_pk, args.sector_report, args.input_by,
                      ROOT/'data/reports/board-break-intraday')
    except (data.EvidenceError, KeyError, ValueError, OSError, TypeError) as exc:
        parser.exit(1, f'对照未完成：{exc}\n')
    print(out)


if __name__ == '__main__':
    main()
