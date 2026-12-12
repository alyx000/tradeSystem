"""从当日四指数五分钟归档生成 10:30 相对开盘的位置。"""
from collections import Counter
from datetime import datetime
from decimal import Decimal

from services.intraday_monitor.guards import shanghai_now
from services.intraday_summary.state import atomic_write_text
from .bar_archive import load_archive
from .core import money
from .rules import INDEX_NAMES


def _captured_at(record):
    try:
        stamp = datetime.fromisoformat(record['captured_at'])
    except (TypeError, KeyError, ValueError):
        return None
    return shanghai_now(stamp) if stamp.tzinfo is not None else None


def _price(index, day, slot, field, as_of):
    if not isinstance(index, dict) or not isinstance(index.get('bars'), dict):
        return None, None, f'缺 {slot} K 线'
    conflicts = index.get('conflicts')
    if not isinstance(conflicts, dict):
        return None, None, f'{slot} 冲突记录无法核验'
    if slot in conflicts:
        conflict_at = _captured_at(conflicts[slot])
        if conflict_at is None or conflict_at <= as_of:
            return None, None, f'{slot} K 线有冲突'
    bar = index['bars'].get(slot)
    if not isinstance(bar, dict):
        return None, None, f'缺 {slot} K 线'
    try:
        value = money(bar.get(field))
        stamp = _captured_at(bar)
        if (value <= 0 or stamp is None or stamp.date().isoformat() != day or stamp > as_of
                or stamp.strftime('%H:%M') < slot
                or bar.get('acquisition') not in ('monitor_fetch', 'delayed_monitor_fetch', 'intraday_receipt')):
            raise ValueError
    except (ValueError, TypeError, KeyError):
        return None, None, f'{slot} 点位或盘中取得时间未核实'
    return value, stamp.strftime('%H:%M:%S'), None


def _report(archive, day, as_of, error):
    counts = Counter()
    rows = []
    indices = archive.get('indices', {})
    for code, name in INDEX_NAMES.items():
        index = indices.get(code) if isinstance(indices, dict) else None
        source_error = error
        if index is not None and (not isinstance(index, dict) or index.get('name') != name):
            index, source_error = None, '指数名称和代码无法核对'
        opening, opening_at, open_gap = _price(index, day, '09:35', 'open', as_of)
        close, close_at, close_gap = _price(index, day, '10:30', 'close', as_of)
        gaps = [reason for reason in (open_gap, close_gap) if reason]
        difference = '—'
        if gaps:
            position = '未计算'
            detail = source_error or '、'.join(gaps)
        else:
            delta = close - opening
            position = '低于' if delta < 0 else '高于' if delta > 0 else '持平'
            counts[position] += 1
            pct = delta * Decimal(100) / opening
            digits = 4 if 0 < abs(pct) < Decimal('0.01') else 2
            difference = f'{delta:+f} 点（{pct:+.{digits}f}%）'
            detail = '—'
        rows.append(f'| {name} {code} | {opening or "—"} | {close or "—"} | {position} | {difference} | '
                    f'{opening_at or "—"} / {close_at or "—"} | {detail} |')
    verified = sum(counts.values())
    expected = len(INDEX_NAMES)
    summary = (f'已核 {verified}/{expected} 个指数，其中 {counts["低于"]} 个低于开盘，'
               f'{counts["持平"]} 个持平，{counts["高于"]} 个高于开盘。'
               if verified else f'已核 0/{expected} 个指数，低于开盘的数量未计算。')
    lines = [f'# 10:30 指数与开盘点位 · {day}', '', summary, '',
             '| 指数 | 当日开盘 | 10:30 点位 | 相对开盘 | 点差及幅度 | 取得时间（开盘 / 10:30） | 缺口 |',
             '|---|---:|---:|---|---:|---|---|', *rows, '',
             '上海时间。取同一指数当日首根五分钟 K 线（09:35 收盘）的开盘值和 10:30 收盘值。'
             f'幅度以开盘点位为分母。[当日五分钟行情](../ohlcv-5m/{day}.json)', '']
    status = 'complete' if verified == expected else 'partial' if verified else 'source_failed'
    return '\n'.join(lines), {'status': status, 'verified': verified, 'expected': expected,
                              'below': counts['低于'] if verified else None}


def save_open_comparison(reports, end, as_of):
    day = end.date().isoformat()
    if as_of.date() != end.date():
        return {'status': 'outside_trade_date'}
    path = reports / day / '1030-vs-open.md'
    try:
        archive = load_archive(reports / 'ohlcv-5m' / f'{day}.json', day)
        error = None if archive else '缺当日五分钟归档'
        if archive and (archive.get('timezone') != 'Asia/Shanghai' or archive.get('bar_time') != '收盘时刻'
                        or not isinstance(archive.get('indices'), dict)):
            archive, error = {}, '当日五分钟归档的时间或指数范围无法核验'
    except (OSError, ValueError, TypeError, KeyError):
        archive, error = {}, '当日五分钟归档无法核验'
    if error and path.is_file():
        return {'status': 'source_failed', 'verified': 0, 'expected': len(INDEX_NAMES), 'below': None,
                'error': error, 'previous_report_retained': True, 'path': str(path)}
    text, result = _report(archive, day, as_of, error)
    if not path.exists() or path.read_bytes() != text.encode('utf-8'):
        atomic_write_text(path, text)
    return {**result, 'path': str(path)}
