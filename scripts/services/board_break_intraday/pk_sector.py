"""从截止前的盘中异动采样重算申万二级行业表现，每只候选剔除自身。"""
from collections import defaultdict
from datetime import datetime, time
import json
from pathlib import Path
from statistics import median

from analyzers.strong_stock_feedback import _code
from services.board_break.sector_priority import industry_bounds
from services.intraday_events.analytics import INTERVAL_SECONDS
from services.intraday_events.archive import read_report
from services.intraday_events.sources import eligible
from services.intraday_monitor.guards import quote_datetime
from .data import TZ, digest, number
from .windows import OPEN_STAGES, WINDOWS


ROOT = Path(__file__).resolve().parents[3] / 'data/reports/intraday-events'
BASIS = {'tail': '参考昨收至板块快照', **dict.fromkeys(OPEN_STAGES, '同日开盘至板块快照')}


def _local(value):
    stamp = datetime.fromisoformat(value)
    if stamp.tzinfo is None:
        raise ValueError('快照时间缺少时区')
    return stamp.astimezone(TZ)


def _captured(folder, receipt):
    if receipt.get('captured_at'):
        return _local(receipt['captured_at'])
    # 旧回执无时间字段。只用报告顶层采样时刻定位待验批次，选中后再验整份哈希。
    with (folder / 'report.json').open('rb') as stream:
        for line in stream:
            if line.startswith(b'  "captured_at":'):
                return _local(json.loads(line.split(b':', 1)[1].strip().rstrip(b',')))
        stream.seek(0)
        return _local(json.load(stream)['captured_at'])


def _industry_map(context, universe):
    catalog = context['sources']['universe']
    if not catalog.get('source') or catalog['sha256'] != digest(catalog['rows']):
        raise ValueError('冻结证券范围来源或哈希不符')
    expected = set()
    for row in catalog['rows']:
        code = _code(row.get('ts_code') or row['code'])
        if eligible(code, row['name']):
            if code in expected:
                raise ValueError('证券范围存在重复身份')
            expected.add(code)
    if expected != universe:
        raise ValueError('冻结证券范围与原始身份来源不符')
    source = context['sources']['industry']
    raw = source['mapping']
    if source['source'] != 'tushare:index_member_all' or source['sha256'] != digest(raw):
        raise ValueError('冻结行业映射来源或哈希未核验')
    mapping = context['industry_map']
    if not isinstance(mapping, dict) or not set(mapping).issubset(universe):
        raise ValueError('当日冻结行业映射缺失或范围不符')
    verified = {}
    for raw_code, original in raw.items():
        try:
            code = _code(raw_code)
        except ValueError:
            continue  # 原始成分还包含监控范围外的非普通股票记录。
        label = original.get('sw_l2') if isinstance(original, dict) else original
        if code in universe and isinstance(label, str) and label.strip() and label not in ('UNCLASSIFIED', '未分类'):
            if code in verified:
                raise ValueError('冻结申万二级原始成员身份重复')
            verified[code] = label
    # 盘中异动在有未映射证券时停用整张派生表，但保留同次冻结的原始映射与缺口名单。
    missing = sorted(universe - verified.keys())
    if not mapping and verified and missing and missing == context.get('unmapped_codes'):
        return verified
    if not verified or verified != mapping:
        raise ValueError('冻结申万二级行业与原始映射不符')
    return mapping


def _returns(snapshot, universe, start, captured, opening):
    stocks, rows = snapshot['stocks'], snapshot['raw_rows']
    if (snapshot['expected'] != len(universe) or snapshot['valid'] != len(stocks)
            or not stocks.keys() <= universe or snapshot['raw_sha256'] != digest(rows)):
        raise ValueError('快照样本计数或原行情哈希不符')
    changes, seen, times = {}, set(), []
    for row in rows:
        code = _code(row['code'])
        if code not in universe:
            continue
        if code in seen:
            raise ValueError('同一快照内行情身份重复')
        seen.add(code)
        if code not in stocks:
            continue
        stock = stocks[code]
        stamp = quote_datetime(row)
        if stamp is None or _local(stock['quote_at']) != stamp or not start <= stamp <= captured:
            continue
        if (captured - stamp).total_seconds() > 90:
            continue
        try:
            price = number(row.get('price'), positive=True)
            reference = number(row.get('open' if opening else 'pre_close'), positive=True)
        except ValueError:
            continue
        if number(stock['price'], positive=True) != price:
            raise ValueError('快照有效行情与原价不符')
        # 直接比较原价避免上涨/平盘在计算占比时受展示精度影响。
        changes[code] = (price / reference - 1) * 100
        times.append(stamp)
    if not stocks.keys() <= seen or not changes:
        raise ValueError('快照缺少已核验的时段内行情和比较基准')
    return changes, min(times).isoformat(), max(times).isoformat()


def _sectors(codes, universe, mapping, changes):
    members = defaultdict(set)
    for code, industry in mapping.items():
        members[industry].add(code)
    missing = sorted(mapping.keys() - changes.keys())
    audit = dict(status='ok', mapped_missing=[dict(code=c, industry=mapping[c]) for c in missing],
                 unresolved_codes=sorted(universe - mapping.keys()))
    result = {}
    for code in codes:
        industry = mapping.get(code)
        peers = members[industry] - {code}
        valid = peers & changes.keys()
        if not industry or not valid:
            result[code] = dict(status='unavailable', industry=industry, peer_count=len(valid),
                                reason='行业归属或剔除自身后的同行行情缺失')
            continue
        values = [changes[c] for c in valid]
        # 候选自身如缺板块时点行情，已从同行分母剔除，不能再计进最不利补全。
        local_audit = dict(audit, mapped_missing=[r for r in audit['mapped_missing'] if r['code'] != code])
        bounds = industry_bounds(values, industry, local_audit)
        result[code] = dict(
            status=bounds['status'], industry=industry, peer_count=len(valid), mapped_peer_count=len(peers),
            missing_count=bounds['potential_missing_max'], median_pct=median(values),
            up_pct=100 * sum(x > 0 for x in values) / len(values),
            **{k: bounds[k] for k in ('median_lower', 'median_upper', 'up_pct_lower', 'up_pct_upper')},
        )
    return result


def _extract(folder, receipt, captured, cutoff, start, evidence):
    report = read_report(folder, receipt)
    snapshot, context = report['snapshot'], report['context']
    if (report.get('schema') != 'intraday-events-v1' or report.get('status') not in ('complete', 'partial')
            or not snapshot or _local(snapshot['captured_at']) != captured
            or not snapshot.get('source') or context['trade_date'] != evidence['date']
            or context['previous_date'] != evidence['previous_trade_day']
            or _local(context['frozen_at']).date() != captured.date()
            or _local(context['frozen_at']) > captured
            or snapshot['context_sha256'] != digest(context)):
        raise ValueError('板块快照日期、冻结时点、来源或上下文哈希不符')
    cadence = snapshot.get('interval_minutes', 5)
    if cadence not in INTERVAL_SECONDS or (cutoff - captured).total_seconds() > INTERVAL_SECONDS[cadence][1]:
        raise ValueError('最近板块快照已超出采样间隔')
    universe = set(context['universe'])
    if not universe or len(universe) != len(context['universe']):
        raise ValueError('板块样本范围缺失或重复')
    mapping = _industry_map(context, universe)
    changes, earliest, latest = _returns(snapshot, universe, start, captured, evidence['stage'] in OPEN_STAGES)
    by_code = _sectors([row['code'] for row in evidence['candidates']], universe, mapping, changes)
    return dict(status='complete' if all(r['status'] == 'complete' for r in by_code.values()) else 'partial',
                captured_at=captured.isoformat(), quote_range=[earliest, latest], basis=BASIS[evidence['stage']],
                path=str((folder / 'report.json').resolve()), report_sha256=receipt['sha256'],
                raw_sha256=snapshot['raw_sha256'], industry_sha256=context['sources']['industry']['sha256'],
                source=snapshot['source'], archive_status=report['status'], valid=len(changes), expected=len(universe),
                mapped_count=len(mapping), unmapped_codes=sorted(universe - mapping.keys()),
                reason='', by_code=by_code)


def load_sector(evidence, *, root=None, report_path=None):
    """读取一次同日归档，为全体候选生成同一时点板块证据；也可指定原始报告。"""
    day, stage = evidence['date'], evidence['stage']
    cutoff = _local(evidence['cutoff'])
    if stage not in WINDOWS or cutoff.date().isoformat() != day or cutoff.time() != time.fromisoformat(WINDOWS[stage].cutoff):
        raise ValueError('板块证据请求与阶段截止时点不符')
    start = cutoff.replace(hour=9, minute=30) if stage in OPEN_STAGES else cutoff.replace(hour=13, minute=0)
    directory = (Path(root) if root is not None else ROOT) / day
    paths = [Path(report_path)] if report_path is not None else directory.glob('*/report.json')
    candidates, errors = [], []
    for path in paths:
        if path.name != 'report.json' or path.parent.parent.resolve() != directory.resolve():
            errors.append('指定报告不在目标日期采样目录')
            continue
        try:
            receipt = json.loads(path.with_name('receipt.json').read_bytes())
            when = _captured(path.parent, receipt)
            if start <= when <= cutoff:
                candidates.append((when, path.parent, receipt))
        except (OSError, TypeError, KeyError, ValueError, AttributeError):
            errors.append('采样报告缺少有效定位回执')
    for when, folder, receipt in sorted(candidates, key=lambda item: item[0], reverse=True):
        try:
            result = _extract(folder, receipt, when, cutoff, start, evidence)
            if errors:
                result['archive_warnings'] = list(dict.fromkeys(errors))
            return result
        except (OSError, TypeError, KeyError, ValueError, AttributeError) as exc:
            errors.append(str(exc))
    return dict(status='unavailable', captured_at=None, basis=BASIS[stage], path=None, report_sha256=None,
                by_code={}, reason='；'.join(dict.fromkeys(errors)) or '截止前同一交易时段无可用板块采样')
