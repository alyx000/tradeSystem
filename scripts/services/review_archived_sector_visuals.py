"""Read-only recovery of limit charts from the fact-day post envelope.

These are independently identified archived classifications, never synthetic
index_member_all receipts. They do not restore identities or sector breadth.
"""
from collections import Counter
from datetime import datetime
import hashlib
import io
import json
from pathlib import Path
import pickle
import re
from zoneinfo import ZoneInfo

from services.review_identity_flows import _codes, _height, _limit_board
from services.review_sector_visuals import _limits



class _PlainArchiveUnpickler(pickle.Unpickler):
    def find_class(self, module, name):
        raise ValueError('行业归档只能包含普通数据结构')


def load_archived_industry_mapping(run_dir, day):
    """Verify a separately archived provider result, not raw pagination receipts."""
    root = Path(run_dir)
    receipt_bytes = (root / 'run-receipt.json').read_bytes()
    receipt = json.loads(receipt_bytes)
    def actual_day(value):
        stamp = datetime.fromisoformat(value)
        if stamp.tzinfo is None:
            raise ValueError('行业归档来源时区缺失')
        return stamp.astimezone(ZoneInfo('Asia/Shanghai')).date().isoformat()
    if (receipt.get('market_date') != day or receipt.get('run_date') != day
            or receipt.get('status') not in ('complete', 'partial')
            or receipt.get('delivery_ready') is not True
            or actual_day(receipt.get('completed_at', '')) != day):
        raise ValueError('行业运行回执非目标事实日')
    blobs = {}
    for filename in ('industries.pkl', 'source-receipts.json'):
        blob = (root / filename).read_bytes()
        if hashlib.sha256(blob).hexdigest() != receipt.get('artifact_sha256', {}).get(filename):
            raise ValueError('行业归档或来源回执哈希不符')
        blobs[filename] = blob
    sources = json.loads(blobs['source-receipts.json'])
    matches = [r for r in sources if r.get('capability') == 'get_stock_sw_industry_map']
    if len(matches) != 1:
        raise ValueError('行业来源回执缺失或不唯一')
    source = matches[0]
    if (source.get('success') is not True or source.get('error')
            or source.get('args') != [] or source.get('source') != 'tushare:index_member_all'
            or source.get('cache_reused_from') or actual_day(source.get('fetched_at', '')) != day):
        raise ValueError('行业来源不是事实日成功采集')
    values = _PlainArchiveUnpickler(io.BytesIO(blobs['industries.pkl'])).load()
    if not isinstance(values, dict) or len(values) < 4000:
        raise ValueError('行业归档映射不足4000只')
    mapping = {}
    for code, row in values.items():
        if not isinstance(row, dict):
            raise ValueError('行业归档行非法')
        name, label = row.get('name'), row.get('sw_l2')
        if not isinstance(name, str) or not name.strip() or not isinstance(label, str) or not label.strip():
            raise ValueError('行业归档缺名称或分类')
        if isinstance(code, str) and re.fullmatch(r'T\d{5}\.SH', code) and '退市' in name:
            continue
        _codes([code])
        if label.strip() in ('未分类', 'UNCLASSIFIED'):
            continue
        mapping[code] = label.strip()
    if len(mapping) < 4000:
        raise ValueError('有效行业归档映射不足4000只')
    provenance = dict(source_type='archived_provider_mapping', source=str(root / 'industries.pkl'),
                      as_of=day, fetched_at=source['fetched_at'], raw_mapping_count=len(values),
                      valid_mapping_count=len(mapping),
                      sha256=hashlib.sha256(blobs['industries.pkl']).hexdigest(),
                      source_receipt_sha256=hashlib.sha256(blobs['source-receipts.json']).hexdigest(),
                      run_receipt_sha256=hashlib.sha256(receipt_bytes).hexdigest())
    return mapping, provenance


def _mapping(snapshot, day):
    if not isinstance(snapshot, dict) or snapshot.get('date') != day or snapshot.get('status') == 'source_failed':
        raise ValueError('缺少同日盘后归档')
    body = snapshot['raw_data']
    block = body['sector_increment']
    if (block.get('schema') != 'sector-increment-v1' or block.get('trade_date') != day
            or block.get('status') not in ('complete', 'partial')
            or block.get('industry_basis') != 'current_snapshot'
            or not str(block.get('generated_at', '')).startswith(day)):
        raise ValueError('行业增量归档日期、口径或状态不符')
    sources = block.get('sources', [])
    if not any(s.get('source') == 'tushare:index_member_all'
               and str(s.get('fetched_at', '')).startswith(day) for s in sources):
        raise ValueError('缺少事实日采集的行业来源')
    rows = block['components']
    if not isinstance(rows, list) or len(rows) < 4000:
        raise ValueError('归档行业映射不足4000只')
    _codes([r.get('ts_code') for r in rows])
    mapping = {}
    def add(code, name):
        if not isinstance(name, str):
            return
        name = name.strip()
        if not name or name in ('未分类', 'UNCLASSIFIED'):
            return
        if code in mapping and mapping[code] != name:
            raise ValueError('同日归档行业归属冲突')
        mapping[code] = name
    for row in rows:
        add(row['ts_code'], row.get('industry'))
    # limit_list_d's archived industry labels are a different classification
    # (and can be truncated). Do not merge them into the SW L2 mapping, even
    # when they would fill a missing Beijing listing.
    if not mapping:
        raise ValueError('归档没有有效申万行业映射')
    return mapping


def recover_archived_sector_charts(snapshot, raw, manifest, day):
    """Recover only counts/heatmap; missing memberships remain explicit bounds."""
    try:
        dates = manifest['trade_dates']
        if (manifest.get('as_of') != day or len(dates) < 5 or dates[-1] != day
                or dates != sorted(set(dates)) or manifest.get('prev_as_of') != dates[-2]):
            raise ValueError('缺少严格开放日窗口')
        archived_run = snapshot.get('archived_industry_run_dir') if isinstance(snapshot, dict) else None
        if archived_run:
            if snapshot.get('date') != day or snapshot.get('status') == 'source_failed':
                raise ValueError('盘后图形事实日期不符')
            mapping, provenance = load_archived_industry_mapping(archived_run, day)
        else:
            mapping, provenance = _mapping(snapshot, day), None
        key = lambda name: 'archive-l2:' + name
        days, sectors = [], {}
        for target in dates[-5:]:
            try:
                ups, _ = _limits(raw, target)
                records = [dict(code=r['ts_code'], name=r['name'], height=_height(r['limit_times']),
                                board=_limit_board(r['ts_code']),
                                sector=key(mapping[r['ts_code']]) if r['ts_code'] in mapping else 'UNCLASSIFIED') for r in ups]
                unknown = [r['code'] for r in records if r['sector'] == 'UNCLASSIFIED']
                days.append(dict(date=target, status='partial' if unknown else 'complete', total=len(ups),
                                 unclassified=unknown, counts=dict(Counter(r['sector'] for r in records)), records=records))
            except (ValueError, KeyError, TypeError, AttributeError) as exc:
                days.append(dict(date=target, status='source_failed', reason=str(exc), counts=None, total=None))
        if days[-1]['status'] == 'source_failed':
            raise ValueError('当日涨停来源失败')
        labels = {key(name): name for name in mapping.values()}
        note = (f'按{day}已归档申万行业映射统一回看五日，非逐日历史成分。'
                if provenance else f'按{day}盘后归档行业映射回看五日，非逐日历史成分；原始完整成员快照未恢复。'
                ) + '未分类样本保留；存在缺口时标记数量下限。'
        shared = dict(status='partial', date=day, classification_as_of=day,
                      classification_basis='same_day_archived_provider_mapping' if provenance else 'same_day_archived_components', basis_note=note,
                      source=provenance['source'] if provenance else snapshot.get('source'), mapping_count=len(mapping))
        if provenance:
            shared['archive_provenance'] = provenance
        ranked = sorted((s for s in days[-1]['counts'] if s != 'UNCLASSIFIED'),
                        key=lambda s: (-days[-1]['counts'][s], labels[s], s))
        heat = dict(**shared, dates=dates[-5:], days=days,
                    sectors=[dict(code=s, name=labels[s]) for s in ranked], selected=ranked[:10])
        if provenance and all(d['status'] == 'complete' for d in days):
            heat['status'] = 'complete'
        if days[-2]['status'] == 'source_failed':
            limits = dict(status='source_failed', reason='昨日涨停来源失败，无法生成双日对照')
        else:
            totals, unknown, board_totals = {}, {}, {}
            for slot, data in zip(('previous', 'current'), days[-2:]):
                totals[slot], unknown[slot] = data['total'], data['unclassified']
                board_totals[slot] = {b: sum(r['board'] == b for r in data['records']) for b in ('10', '20', '30', 'unknown')}
                for r in data['records']:
                    code = r['sector']
                    sector = sectors.setdefault(code, dict(code=code, name=labels.get(code, '未分类（缺失或冲突）'), previous=[], current=[]))
                    sector[slot].append({k:r[k] for k in ('code', 'name', 'height', 'board')})
            results = []
            for sector in sectors.values():
                counts = {slot: {b: sum(r['board'] == b for r in sector[slot]) for b in ('10', '20', '30', 'unknown')} for slot in ('previous','current')}
                results.append(dict(**sector, previous_count=len(sector['previous']), current_count=len(sector['current']),
                                    previous_board_counts=counts['previous'], board_counts=counts['current'],
                                    first_count=sum(r['height'] == 1 for r in sector['current']),
                                    consecutive_count=sum(r['height'] >= 2 for r in sector['current'])))
            results.sort(key=lambda s: (-s['current_count'], s['name'], s['code']))
            limits = dict(**shared, previous_date=dates[-2], totals=totals, board_totals=board_totals,
                          unclassified=unknown, sectors=results)
        if (provenance and limits['status'] == 'partial' and not any(unknown.values())
                and not any(v['unknown'] for v in board_totals.values())):
            limits['status'] = 'complete'
        return dict(sector_limits=limits, sector_heatmap=heat)
    except (OSError, ValueError, KeyError, TypeError, AttributeError, pickle.UnpicklingError, EOFError) as exc:
        return {k: dict(status='source_failed', reason=str(exc)) for k in ('sector_limits', 'sector_heatmap')}
