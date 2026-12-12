"""受控补算广度：仅追加缺失块，保留原归档；行业只读同日历史快照。"""
from __future__ import annotations

from copy import deepcopy
from datetime import date, datetime
import hashlib
import json
from pathlib import Path
from zoneinfo import ZoneInfo

import yaml

from utils.post_archive import archive_lock

from analyzers import market_strength as strength
from db.connection import get_readonly_connection
from services.low_price_effect_history import (
    DEFAULT_DAILY_DIR, _atomic_text,
)

ROOT = Path(__file__).resolve().parents[2]
REPORT_DIR = ROOT / 'data/reports/market-strength'
TZ = ZoneInfo('Asia/Shanghai')


def archived_mapping(day, evidence_dir):
    """仅接受对应事实日采集、完整分页的申万原始快照；不请求当前映射。"""
    root = Path(evidence_dir) / day
    paths = sorted(root.rglob(f'visual_identity_sources_{day}.json')) if root.exists() else []
    errors = []
    for path in paths:
        try:
            body = path.read_bytes()
            source = json.loads(body)[day.replace('-', '') + '_identity']
            if not isinstance(source, dict):
                raise ValueError('行业快照非对象')
            if (source.get('api') != 'index_member_all' or source.get('status') != 'complete'
                    or source.get('as_of') != day
                    or not str(source.get('fetched_at', '')).startswith(day)):
                raise ValueError('行业快照非同日完整来源')
            rows, pages = source['rows'], source['pages']
            if (not isinstance(rows, list) or not isinstance(pages, list)
                    or any(not isinstance(row, dict) for row in rows)
                    or any(not isinstance(page, dict) for page in pages)):
                raise ValueError('行业快照明细或分页结构非法')
            if (not rows or not pages or pages[-1]['count'] != 0
                    or sum(p['count'] for p in pages) != len(rows)
                    or any(p['offset'] != i * 2000 or type(p['count']) is not int
                           or not 0 <= p['count'] <= 2000 for i, p in enumerate(pages))
                    or any(p['count'] == 0 for p in pages[:-1])):
                raise ValueError('行业快照分页未闭合')
            mapping = {}
            for row in rows:
                # 申万也含已退市T代码；不属于有效A股身份。
                if str(row.get('ts_code', '')).startswith('T'):
                    continue
                code = strength.sf._code(row['ts_code'])
                industry = row.get('l2_name')
                if row.get('is_new') != 'Y' or not isinstance(industry, str) or not industry.strip():
                    raise ValueError('行业快照归属无效')
                if code in mapping and mapping[code]['sw_l2'] != industry:
                    raise ValueError('行业快照归属冲突')
                name = row.get('name')
                if not isinstance(name, str) or not name.strip():
                    raise ValueError('同日名称缺失')
                if code in mapping and mapping[code]['name'] != name:
                    raise ValueError('同日名称冲突')
                mapping[code] = {'sw_l2': industry, 'name': name}
            if not mapping:
                raise ValueError('行业快照为空')
            return mapping, dict(status='success', source=str(path),
                                 fetched_at=source['fetched_at'], sha256=hashlib.sha256(body).hexdigest())
        except (OSError, ValueError, KeyError, TypeError, AttributeError) as exc:
            errors.append(f'{path}: {exc}')
    return None, dict(status='source_failed', source='archived_same_day_index_member_all',
                      error='；'.join(errors) or '缺少同日历史行业快照；未使用当前成分回填')


def collect_snapshot(registry, day, *, evidence_dir):
    results, sources = {}, {}
    try:
        for key, interface in [('quotes', 'get_market_daily_quotes'),
                               ('st', 'get_stock_st'), ('identity', 'get_stock_universe_as_of')]:
            result = registry.call(interface, day)
            sources[key] = strength._source(result)
            if not result.success:
                raise ValueError(f'{key}来源失败:{result.error}')
            results[key] = result.data
        mapping, sources['industry'] = archived_mapping(day, evidence_dir)
        # 行业成分表的name可能迟更新，不能证明当日ST/退市身份。
        # ST资格使用日期键控stock_st；仍在交易的退市整理股另按更名有效期核验。
        names, name_history = retirement_names(registry, results['identity'], day)
        results['name_history'] = name_history
        sources['name_history'] = dict(status='success', source='tushare:namechange:effective_dates')
        snapshot = strength.calculate(results['quotes'], results['identity'], results['st'], mapping,
                                      day, sources=sources, filter_name_flags=False, historical_names=names)
        snapshot['identity_policy'] = ('历史资格按目标日ST名单、上市/退市日期及退市整理股更名有效期判断；'
                                       '行业表简称不作资格证据，其余名称为补采时静态名称，不据当前名称追溯剔除')
        snapshot['name_evidence'] = dict(verified_count=len(names),
            excluded=[dict(code=c, name=n, reason='同日ST/退市简称') for c,n in names.items()
                      if strength.is_st_stock(n) or '退' in n])
        if mapping is None and snapshot['status'] == 'partial':
            snapshot['gaps'].append('无同日历史行业快照；未用当前成分回填，板块统计未计算')
        return snapshot, results
    except Exception as exc:
        snapshot = strength.failed(day, str(exc))
        snapshot['sources'] = sources
        return snapshot, results


def retirement_names(registry, identities, day):
    """仅核验目标日尚在上市期、当前简称含退的身份，避免混入退市整理期。"""
    names, evidence = {}, {}
    target = date.fromisoformat(day)
    for row in identities:
        if ('退' not in str(row.get('name', '')) or strength._date(row['list_date']) > target
                or (row.get('delist_date') and strength._date(row['delist_date']) <= target)):
            continue
        code = strength.sf._row_code(row)
        provider = registry.get_provider('tushare')
        if provider is None:
            raise ValueError('退市整理期名称历史来源缺失')
        cache = getattr(provider, '_market_strength_name_history', {})
        if code not in cache:
            rows = provider._query_records('namechange', ts_code=code)
            if not isinstance(rows, list) or not rows:
                raise ValueError(f'{code}更名历史缺失')
            cache[code] = rows
            provider._market_strength_name_history = cache
        rows = cache[code]
        active = [r for r in rows if strength.sf._row_code(r) == code
                  and strength._date(r['start_date']) <= target
                  and (not r.get('end_date') or strength._date(r['end_date']) >= target)]
        if len(active) != 1 or not isinstance(active[0].get('name'), str) or not active[0]['name'].strip():
            raise ValueError(f'{code}更名有效期缺失或冲突')
        names[code] = active[0]['name']
        evidence[code] = rows
    return names, evidence


def backfill(registry, end_date, *, days=21, input_by, daily_dir=DEFAULT_DAILY_DIR,
             evidence_dir=ROOT / 'data/reports/review-evidence', report_dir=REPORT_DIR,
             db_path=None, sync_fn=None, now=None, refetch=False):
    """只写 market_strength；默认保留已计算块，显式刷新也不降级覆盖。"""
    if not isinstance(input_by, str) or not input_by.strip():
        raise ValueError('input_by 不能为空')
    if type(days) is not int or not 1 <= days <= 60:
        raise ValueError('days 必须在1..60之间')
    current = now or datetime.now(TZ)
    if current.tzinfo is None:
        raise ValueError('运行时刻缺少时区')
    current = current.astimezone(TZ)
    if date.fromisoformat(end_date) > current.date() or (end_date == current.date().isoformat() and current.hour < 16):
        raise ValueError('目标日尚未收盘')
    conn = get_readonly_connection(db_path)
    try:
        dates = strength._open_days(conn, end_date, days)
    finally:
        conn.close()
    if sync_fn is None:
        from db.dual_write import sync_daily_market_to_db
        sync_fn = lambda d, e: sync_daily_market_to_db(d, e, db_path=db_path)
    run_dir = Path(report_dir) / 'runs' / current.strftime('%Y%m%dT%H%M%S%f')
    run_dir.mkdir(parents=True, exist_ok=False)
    receipts = []
    for day in dates:
        receipt = dict(trade_date=day, input_by=input_by.strip())
        try:
            path = Path(daily_dir) / day / 'post-market.yaml'
            original = path.read_bytes()
            # 校验、备份、并发检查必须基于同一次读取，不能拼接两个版本。
            envelope = yaml.safe_load(original)
            if (not isinstance(envelope, dict) or str(envelope.get('date')) != day
                    or not isinstance(envelope.get('raw_data'), dict)):
                raise ValueError('盘后信封日期或结构无效')
            existing = envelope['raw_data'].get(strength.KEY)
            old = strength.view(existing, day)
            if refetch and existing is not None and (existing.get('collection_receipt') or {}).get('mode') != 'historical_backfill':
                raise ValueError('refetch仅允许刷新本补算入口生成的块')
            if old['status'] in {'complete', 'partial'} and not refetch:
                # 补齐上次可能失败的双写，但绝不重新取数或替换既有历史分类。
                with archive_lock(path):
                    if path.read_bytes() != original:
                        raise ValueError('归档在补采期间变化，拒绝同步，请重试')
                    synced = bool(sync_fn(day, envelope))
                receipt.update(status='already_computed' if synced else 'sync_failed',
                               source_status=old['status'], db_synced=synced)
            elif existing is not None and old['status'] not in {'source_failed', 'not_computed', 'missing-data', 'complete', 'partial'}:
                raise ValueError('现有块不允许补算')
            else:
                snapshot, source_rows = collect_snapshot(registry, day, evidence_dir=evidence_dir)
                snapshot['collection_receipt'] = dict(mode='historical_backfill',
                    input_by=input_by.strip(), collected_at=current.isoformat(),
                    original_sha256=hashlib.sha256(original).hexdigest())
                _atomic_text(run_dir / f'{day}.sources.json', json.dumps(
                    dict(snapshot=snapshot, raw_sources=source_rows), ensure_ascii=False, allow_nan=False))
                # 硬失败只留尝试回执，不用坏结果覆盖原归档。
                checked = strength.view(snapshot, day)
                new_industries = {row['code']: row['industry'] for row in checked['rows']}
                if checked['status'] not in {'complete', 'partial'}:
                    receipt.update(status='source_failed', source_status=checked['status'], gaps=checked['gaps'])
                elif old['status'] in {'complete', 'partial'} and (
                    (old['status'] == 'complete' and checked['status'] != 'complete')
                    or set(checked['coverage']['missing_codes']) - set(old['coverage']['missing_codes'])
                    or set(checked['coverage']['invalid_codes']) - set(old['coverage']['invalid_codes'])
                    or any(row['industry'] != strength.UNKNOWN
                           and new_industries.get(row['code'], row['industry']) == strength.UNKNOWN
                           for row in old['rows'])):
                    receipt.update(status='fallback_preserved',source_status=old['status'],
                                   error='新结果覆盖降级，保留原有效块')
                else:
                    # 防止取数期间另一个任务更新归档后被旧信封覆盖。
                    with archive_lock(path):
                        if path.read_bytes() != original:
                            raise ValueError('归档在补采期间变化，拒绝覆盖，请重试')
                        _atomic_text(run_dir / f'{day}.post-market.before.yaml', original.decode('utf-8'))
                        updated = deepcopy(envelope)
                        updated['raw_data'][strength.KEY] = snapshot
                        _atomic_text(path, yaml.safe_dump(updated, allow_unicode=True, sort_keys=False))
                        synced = bool(sync_fn(day, updated))
                    receipt.update(status='persisted' if synced else 'sync_failed',
                                   source_status=snapshot['status'], db_synced=synced,
                                   market=snapshot['market'], gaps=snapshot['gaps'])
        except Exception as exc:
            receipt.update(status='failed', error=str(exc))
        receipts.append(receipt)
        print(json.dumps(receipt, ensure_ascii=False), flush=True)
        _atomic_text(run_dir / 'receipt.json', json.dumps(receipts, ensure_ascii=False, indent=2))
    return dict(status='complete' if all(r.get('db_synced') and r.get('source_status') == 'complete'
                                        for r in receipts) else 'partial',
                run_dir=str(run_dir), receipts=receipts, push_status='not_requested')
