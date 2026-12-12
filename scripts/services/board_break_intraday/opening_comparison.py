"""从同日同父尾盘的五分钟归档核对十分钟复核，不参与筛选、PK 或模型输入。"""
import json
import re
from collections import Counter
from datetime import datetime
from pathlib import Path

from . import data, store


FIELDS = ('open', 'high', 'low', 'close', 'vol', 'amount')


def _baseline(root, current):
    day, mode = current['date'], current['mode']
    directory = root / mode / day / 'open-review-5m'
    paths = [p / 'manifest.json' for p in directory.glob('*') if p.is_dir() and not p.name.startswith('.')]
    # 有发送意图时以该次绑定的清单为准，即使之后又生成过本地报告。
    marker = root / 'delivery' / (day + '-open-review-5m.json')
    if mode == 'live' and marker.is_file():
        wanted = json.loads(marker.read_bytes())['manifest_sha256']
        paths = [p for p in paths if store.sha(p.read_bytes()) == wanted]
    if len(paths) != 1:
        raise data.EvidenceError('未找到唯一可核验的同日 09:35 清单')
    path, = paths
    earlier, checksum = store.load(path)
    return earlier, str(path.resolve()), checksum


def _same_parent(current, earlier):
    day, mode = current['date'], current['mode']
    if (earlier['date'], earlier['mode'], earlier['stage'], earlier['cutoff']) != (
            day, mode, 'open-review-5m', day + 'T09:35:00+08:00'):
        raise data.EvidenceError('09:35 批次日期、模式或阶段不符')
    if mode == 'live':
        elapsed = (datetime.fromisoformat(earlier['started_at']) - datetime.fromisoformat(earlier['cutoff'])).total_seconds()
        if not 0 <= elapsed <= data.LIVE_COLLECTION_GRACE_SECONDS:
            raise data.EvidenceError('09:35 正式批次启动时点不符')
    for key in ('sha256', 'manifest', 'candidate_codes'):
        if earlier.get('parent', {}).get(key) != current['parent'][key]:
            raise data.EvidenceError('09:35 与 09:40 未绑定同一父尾盘和固定样本')


def _ranks(report):
    rows = report['pk']['rows']
    codes = {r['code'] for r in report['candidates']}
    if (report['candidate_coverage'] is not True or report['candidate_count'] != len(codes)
            or report['pk']['status'] != ('complete' if codes else 'not_needed')
            or len(rows) != len(codes) or {r['code'] for r in rows} != codes
            or any(type(r['rank']) is not int or not 1 <= r['rank'] <= len(rows) for r in rows)):
        return None
    return {r['code']: r for r in rows}


def _minutes(report):
    return {r['code']: r['minute'] for r in report['candidates'] + report['excluded'] if r.get('minute')}


def _bars(minute, expected, code):
    rows = minute['rows']
    if (minute.get('status') != 'complete' or minute.get('volume_unit') != 'share'
            or minute.get('amount_unit') != 'CNY' or not re.fullmatch('[0-9a-f]{64}', minute.get('raw_sha256') or '')
            or [r['time'] for r in rows] != expected
            or any(r.get('ts_code', code) != code or r.get('code', code) != code for r in rows)):
        raise data.EvidenceError('分钟时点、身份、单位或来源凭据不符')
    raw = [dict(r, ts_code=code, trade_time=r['time']) for r in rows]
    return data.normalize_minutes(raw, code, expected[0][:10], expected[-1][11:16])['rows']


def compare(root, current):
    try:
        earlier, path, checksum = _baseline(Path(root), current)
    except data.EvidenceError as exc:
        return dict(status='unavailable', reason=str(exc))
    return compare_reports(current, earlier, path, checksum)


def compare_reports(current, earlier, path, checksum):
    """已核验清单的纯对照。生产仍按发送意图选档，历史调用者须先限制可见时刻。"""
    try:
        _same_parent(current, earlier)
        names = {r['code']: r['name'] for report in (earlier, current)
                 for key in ('candidates', 'excluded', 'unverified') for r in report[key]}
        old, new = _ranks(earlier), _ranks(current)
        ranks = None
        if old is not None and new is not None:
            before_counts = Counter(row['rank'] for row in old.values())
            after_counts = Counter(row['rank'] for row in new.values())
            ranks = [dict(code=c, name=names[c], before=old[c]['rank'] if c in old else None,
                          after=new[c]['rank'] if c in new else None,
                          before_tied=c in old and before_counts[old[c]['rank']] > 1,
                          after_tied=c in new and after_counts[new[c]['rank']] > 1)
                     for c in dict.fromkeys([*new, *old])]

        first, second = _minutes(earlier), _minutes(current)
        five = data.expected_minutes(current['date'], '09:35')
        ten = data.expected_minutes(current['date'], '09:40')
        changes, gaps = [], []
        compared = 0
        for code in current['parent']['candidate_codes']:
            left, right = first.get(code), second.get(code)
            if not left or not right:
                gaps.append(dict(code=code, reason='至少一期无完整分钟'))
                continue
            if not left.get('source') or left['source'] != right.get('source'):
                gaps.append(dict(code=code, reason='两期分钟来源不同或缺失'))
                continue
            try:
                left_rows, right_rows = _bars(left, five, code), _bars(right, ten, code)
            except (TypeError, ValueError, KeyError) as exc:
                reason = str(exc) if isinstance(exc, data.EvidenceError) else '分钟字段结构异常'
                gaps.append(dict(code=code, reason=reason))
                continue
            for a, b in zip(left_rows, right_rows):
                diff = {k: [a[k], b[k]] for k in FIELDS if a[k] != b[k]}
                compared += 1
                if diff:
                    changes.append(dict(code=code, name=names[code], time=a['time'], source=left['source'],
                                        fields=diff))
        return dict(status='partial' if gaps or ranks is None else 'complete', manifest=path,
                    sha256=checksum, ranks=ranks, compared=compared, changes=changes, gaps=gaps)
    except data.EvidenceError as exc:
        return dict(status='unavailable', reason=str(exc))
    except (OSError, KeyError, TypeError, ValueError, AttributeError):
        return dict(status='unavailable', reason='09:35 对照凭据缺失或结构异常')


def previous_notes(root, current, parent=None):
    """对比只解释名次变化。尾盘是新样本，不把不同名单的名次相减。"""
    from .push_report import comparison_lines
    if current['stage'] == 'open-review':
        return comparison_lines(current)
    try:
        if current['stage'] == 'tail':
            day, mode = current['date'], current['mode']
            paths = list((Path(root)/mode/day/'open-review').glob('*/manifest.json'))
            marker = Path(root)/'delivery'/f'{day}-open-review.json'
            if mode == 'live' and marker.is_file():
                target = json.loads(marker.read_bytes())['manifest_sha256']
                paths = [p for p in paths if store.sha(p.read_bytes()) == target]
            path, = paths
            prior, sha = store.load(path)
            if (prior['date'], prior['mode'], prior['stage'], prior['cutoff']) != (
                    day, mode, 'open-review', day+'T09:40:00+08:00'):
                raise ValueError
            if mode == 'live' and not 0 <= (datetime.fromisoformat(prior['started_at'])
                    - datetime.fromisoformat(prior['cutoff'])).total_seconds() <= data.LIVE_COLLECTION_GRACE_SECONDS:
                raise ValueError
            old = _ranks(prior)
            if old is None:
                raise ValueError
            current['comparison_manifest_sha256'] = sha
            common = set(old).intersection(r['code'] for r in current['candidates'])
            return [f'尾盘重筛，与09:40的{len(old)}只重合{len(common)}只，不跨池比较名次。']
        old, new = _ranks(parent), _ranks(current)
        if old is None or new is None:
            raise ValueError
        def place(rows, code):
            rank = rows[code]['rank']
            tied = sum(r['rank'] == rank for r in rows.values()) > 1
            return ('并列' if tied else '') + str(rank)
        changes = [(abs(old[c]['rank']-new[c]['rank']), c) for c in new
                   if place(old, c) != place(new, c)]
        changes.sort(key=lambda x: -x[0])
        top = [f"{new[c]['name']} {place(old,c)}→{place(new,c)}" for _,c in changes[:3]]
        return ['较前日尾盘（复核后重排）｜' + ('、'.join(top) or '在榜名次持平')]
    except (ValueError, TypeError, KeyError, AttributeError, OSError):
        return [('09:40' if current['stage']=='tail' else '前日尾盘') + '对照未核全，变化待核。']
