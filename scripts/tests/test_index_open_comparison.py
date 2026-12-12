"""10:30 指数对照只读同日闭合行情，只落本地。"""
from pathlib import Path
import json

import pytest

from services.index_volume_monitor.rules import INDEX_NAMES
from services.index_volume_monitor.bar_archive import _digest
from services.index_volume_monitor.open_comparison import save_open_comparison
from services.index_volume_monitor.service import run_index_volume
from scripts.tests.test_index_volume_monitor import bars, calendar, moment, setup  # noqa: F401


def prepare_prices(registry):
    for code, close in zip(INDEX_NAMES, ('99.995', '100', '101', '99')):
        rows = bars(code, current='100')
        for row in rows:
            row.update(open='102', close='102', low='98', high='104', volume='10')
            if row['trade_time'] == '2026-11-04 09:35':
                row['open'] = '100'
            if row['trade_time'] == '2026-11-04 10:30':
                row['close'] = close
        registry.dirty[code] = rows


def test_first_closed_window_directions_and_local_delivery(setup):
    registry, pusher, options = setup
    prepare_prices(registry)
    target = options['report_root'] / '2026-11-04' / '1030-vs-open.md'
    options['clock'] = lambda: moment('10:28')
    assert 'open_comparison_1030' not in run_index_volume(registry, **options)
    assert not target.exists()
    options['clock'] = lambda: moment('10:33')
    assert 'open_comparison_1030' not in run_index_volume(registry, dry_run=True, **options)
    assert not target.exists()
    calls = len(registry.calls)
    result = run_index_volume(registry, **options)
    check = result['open_comparison_1030']
    assert check['status'] == 'complete' and check['verified'] == 4 and check['below'] == 2
    assert Path(check['path']) == target and len(registry.calls) == calls + 4
    lines = target.read_text().splitlines()
    for code, meaning in zip(INDEX_NAMES, ('低于', '持平', '高于', '低于')):
        assert meaning in next(line for line in lines if code in line)
    assert '09:35' in target.read_text() and '10:33:00' in target.read_text()
    assert not pusher.messages and not result['events']
    assert not (options['report_root'] / '2026-11-03' / target.name).exists()
    before = target.stat().st_mtime_ns
    run_index_volume(registry, **options)
    assert target.stat().st_mtime_ns == before


def test_late_exact_bar_updates_partial_and_new_conflict_is_scoped(setup):
    registry, pusher, options = setup
    prepare_prices(registry)
    code = next(iter(INDEX_NAMES))
    rows = registry.dirty[code]
    exact = next(row for row in rows if row['trade_time'] == '2026-11-04 10:30')
    rows.remove(exact)
    options['clock'] = lambda: moment('10:33')
    first = run_index_volume(registry, **options)['open_comparison_1030']
    target = Path(first['path'])
    assert first['verified'] == 3 and first['status'] == 'partial'
    assert '10:30' in next(line for line in target.read_text().splitlines() if code in line and '未计算' in line)
    rows.append(exact)
    rows.sort(key=lambda r: r['trade_time'])
    options['clock'] = lambda: moment('10:43')
    assert run_index_volume(registry, **options)['open_comparison_1030']['verified'] == 4
    assert '10:43:00' in target.read_text()
    exact['close'] = '103.5'
    options['clock'] = lambda: moment('10:48')
    assert run_index_volume(registry, **options)['open_comparison_1030']['verified'] == 3
    assert '冲突' in next(line for line in target.read_text().splitlines() if code in line)
    assert not pusher.messages


def test_no_evidence_is_unknown_and_closed_day_has_no_file(setup):
    registry, _, options = setup
    registry.failures.update(INDEX_NAMES)
    options['clock'] = lambda: moment('10:33', '2026-11-01')
    assert run_index_volume(registry, **options)['status'] == 'non_trade_day'
    assert not options['report_root'].exists()
    options['clock'] = lambda: moment('10:33')
    check = run_index_volume(registry, **options)['open_comparison_1030']
    assert check['status'] == 'source_failed' and check['verified'] == 0 and check['below'] is None
    assert '未计算' in Path(check['path']).read_text()


@pytest.mark.parametrize('bad_value', ['2026-11-04T10:28:59+08:00', '2026-11-04T10:42:00+08:00',
                                       '2026-11-03T10:30:00+08:00', '2026-11-04T10:30:00', 'post_close_replay'])
def test_invalid_acquisition_leaves_other_indices_verifiable(setup, bad_value):
    registry, _, options = setup
    prepare_prices(registry)
    as_of = moment('10:33')
    options['clock'] = lambda: as_of
    run_index_volume(registry, **options)
    root = options['report_root']
    path = root / 'ohlcv-5m' / '2026-11-04.json'
    archive = json.loads(path.read_bytes())
    archive.pop('sha256')
    bar = archive['indices'][next(iter(INDEX_NAMES))]['bars']['10:30']
    bar['acquisition' if bad_value == 'post_close_replay' else 'captured_at'] = bad_value
    path.write_text(json.dumps({**archive, 'sha256': _digest(archive)}))
    assert save_open_comparison(root, moment('10:30'), as_of)['verified'] == 3
    previous = (root / '2026-11-04' / '1030-vs-open.md').read_bytes()
    path.write_text(path.read_text().replace('eastmoney:index_5min', 'invalid-source'))
    blocked = save_open_comparison(root, moment('10:30'), as_of)
    assert blocked['below'] is None and '归档无法核验' in blocked['error']
    assert blocked['previous_report_retained'] and Path(blocked['path']).read_bytes() == previous


def test_conflict_time_identity_and_temporary_read_failure(setup, monkeypatch):
    registry, _, options = setup
    prepare_prices(registry)
    options['clock'] = lambda: moment('10:33')
    all_valid = run_index_volume(registry, **options)['open_comparison_1030']
    root = options['report_root']
    path = root / 'ohlcv-5m' / '2026-11-04.json'
    archive = json.loads(path.read_bytes())
    archive.pop('sha256')
    first, second, *_ = INDEX_NAMES
    index = archive['indices'][first]
    index['conflicts']['10:30'] = {**index['bars']['10:30'], 'close': '103',
                                   'captured_at': '2026-11-04T10:49:00+08:00'}
    path.write_text(json.dumps({**archive, 'sha256': _digest(archive)}))
    assert save_open_comparison(root, moment('10:30'), moment('10:33')) == all_valid
    assert save_open_comparison(root, moment('10:30'), moment('10:50'))['verified'] == 3
    archive['indices'][second]['name'] = '其他指数'
    path.write_text(json.dumps({**archive, 'sha256': _digest(archive)}))
    assert save_open_comparison(root, moment('10:30'), moment('10:50'))['verified'] == 2
    target = Path(all_valid['path'])
    before = target.read_bytes()
    assert '名称和代码无法核对' in before.decode()
    def no_access(*_args):
        raise PermissionError
    monkeypatch.setattr('services.index_volume_monitor.open_comparison.load_archive', no_access)
    failed = save_open_comparison(root, moment('10:30'), moment('10:53'))
    assert failed['status'] == 'source_failed' and failed['previous_report_retained']
    assert target.read_bytes() == before


def test_volume_alert_remains_separate_and_local_report_failure_isolated(setup, monkeypatch):
    registry, pusher, options = setup
    prepare_prices(registry)
    for rows in registry.dirty.values():
        for row in rows:
            if row['trade_time'].startswith('2026-11-04'):
                row['amount'] = '200'
    options['clock'] = lambda: moment('10:33')
    def fail_write(*_args):
        raise OSError('unwritable local report')
    monkeypatch.setattr('services.index_volume_monitor.open_comparison.atomic_write_text', fail_write)
    result = run_index_volume(registry, **options)
    assert result['pushed'] and len(pusher.messages) == 1 and len(result['events']) == 8
    assert '相对开盘' not in pusher.messages[0]['content'] and '1030-vs-open' not in pusher.messages[0]['content']
    assert result['open_comparison_1030']['status'] == 'report_error'
