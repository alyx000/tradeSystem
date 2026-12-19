"""第四阶段只读来源和周趋势。临时根、离线样本、无真实业务进程。"""
from datetime import datetime, timedelta
import os

import pytest

from automations import storage_maintenance as job
from automations import storage_watch as watch

NOW = datetime(2026, 12, 19, 10, tzinfo=job.SH)
DATE = '2026-11-01'
CONTENT = b'input' * 14000


def put(root, relative, content=CONTENT, age=45):
    f = root.resolve() / relative
    f.parent.mkdir(parents=True, exist_ok=True)
    f.write_bytes(content)
    t = NOW.timestamp() - age * 86400
    os.utime(f, (t, t))
    return f


def pair(root):
    a = put(root, f'tmp/daily-review-{DATE}/sample.pkl')
    b = put(root, f'data/reports/review-evidence/{DATE}/tmp/approved.pkl')
    return a, b


def test_duplicates_reads_bytes_only_and_keeps_both(tmp_path):
    root = tmp_path.resolve()
    a, b = pair(root)
    initial = (a.stat().st_ino, b.stat().st_ino)
    put(root, f'tmp/review-{DATE}/other.json', b'wrong' * 14000)
    put(root, f'tmp/review-{DATE}/new.pkl', age=2)
    put(root, 'tmp/review-2026-12-11/recent.pkl')
    put(root, f'tmp/review-{DATE}/backtest/avoid.pkl')
    put(root, f'tmp/qq-archive-{DATE}/a.png')
    put(root, 'tmp/tradenote-prewrite/old.pkl')
    put(root, 'tmp/review-2026-13-01/not-a-date.json')
    put(root, f'tmp/review-{DATE}/tiny.png', b'abc')
    (a.parent / 'link.pkl').symlink_to(b)
    (a.parent / 'other').symlink_to(b.parent, target_is_directory=True)
    rows = watch.duplicates(root, NOW)
    assert len(rows) == 1 and rows[0].state == '同日唯一匹配，待复核'
    assert (rows[0].source, rows[0].archive) == (str(a.relative_to(root)), str(b.relative_to(root)))
    assert rows[0].digest == job.hashlib.sha256(CONTENT).hexdigest()
    assert (a.stat().st_ino, b.stat().st_ino) == initial


def test_ambiguous_and_wrong_day_never_selected(tmp_path):
    root = tmp_path.resolve()
    a, b = pair(root)
    b.rename(put(root, 'data/reports/review-evidence/2026-10-30/sample.pkl'))
    one, = watch.duplicates(root, NOW)
    assert one.state == '日期不符，保留' and not one.archive
    put(root, f'data/reports/review-evidence/{DATE}/second.pkl')
    one, = watch.duplicates(root, NOW)
    assert one.state == '多处匹配，保留' and not one.archive
    os.link(a, a.with_name('linked.pkl'))
    assert not watch.duplicates(root, NOW)


def test_missing_cache_unknown_link_ignored(tmp_path, monkeypatch):
    root = tmp_path.resolve() / 'tradeSystem'
    p = put(root.parent, 'Library/Cache/item')
    (p.parent / 'redirect').symlink_to(p)
    (p.parent / 'another').symlink_to(p.parent, target_is_directory=True)
    monkeypatch.setattr(watch, 'CACHES', {'单项': 'Library/Cache', '缺少': 'missing', '链接': 'Library/Cache/another'})
    result = watch.measure(root, {'tmp': 11, 'data/runs': 55}, 100)
    assert result['单项'] == p.stat().st_blocks * 512
    assert result['缺少'] is result['链接'] is result['交易主日志'] is None
    assert result['巡检目录'] == 66 and result['磁盘可用'] == 100


def test_trends_require_consecutive_weeks_and_collapse_same_week():
    data = {}
    for i in range(5):
        now = NOW + timedelta(weeks=i)
        current = {'巡检目录': i*2*job.GIB, '交易主日志': 10}
        data = watch.update_weeks(data, now, current)
        data = watch.update_weeks(data, now + timedelta(hours=1), current)
        if i < 4:
            assert watch.growth(data, '巡检目录', 4) is None
    assert len(data) == 5 and watch.growth(data, '巡检目录', 4) == 8*job.GIB
    assert watch.growth(data, '巡检目录', 1) == 2*job.GIB
    lines, alerts = watch.render(data)
    assert any('四周' in item for item in alerts)
    assert any('8192.0' in item for item in lines)
    middle = sorted(data)[2]
    data[middle]['巡检目录'] = None
    assert watch.growth(data, '巡检目录', 4) is None
    del data[middle]
    assert watch.growth(data, '巡检目录', 4) is None
    assert watch.growth(data, '巡检目录', 1) is not None


def test_cache_alert_and_old_weeks_expire():
    data = watch.update_weeks({}, NOW, {'Chrome': 1})
    data = watch.update_weeks(data, NOW + timedelta(weeks=1), {'Chrome': job.GIB+1})
    assert any('Chrome' in item for item in watch.render(data)[1])
    data = watch.update_weeks(data, NOW + timedelta(weeks=6), {'Chrome': None})
    assert len(data) == 1 and watch.growth(data, 'Chrome', 1) is None
    assert not watch.render(data)[1]


def test_manual_inspect_is_audited_and_never_processes(tmp_path, monkeypatch):
    root = tmp_path.resolve() / 'tradeSystem'
    a, _ = pair(root)
    (root / 'data/runs').mkdir()
    monkeypatch.setattr(job, 'ROOT', root)
    monkeypatch.setattr(job, 'PRIMARY', root)
    monkeypatch.setattr(job, 'process', lambda *a, **kw: pytest.fail('禁止压缩'))
    for args in (['--inspect-only'], ['--inspect-only', '--input-by', 'launchd'],
                 ['--inspect-only', '--apply', '--input-by', 'USER']):
        with pytest.raises(SystemExit):
            job.main(args)
    assert job.apply(root, NOW, 'USER', inspect_only=True) == 0
    w = root / 'data/runs/storage-maintenance'
    assert not (w / 'baseline.tsv').exists()
    assert a.read_bytes() == CONTENT
    assert '待复核' in next(w.glob('*-duplicates.tsv')).read_text()
    assert '仅巡检' in (w / 'latest.md').read_text()
    assert len(watch.history(w)) == 1
    (w / 'pending').write_bytes(b'keep')
    assert job.apply(root, NOW + timedelta(weeks=1), 'USER', inspect_only=True) == 2
    assert (w / 'pending').read_bytes() == b'keep' and len(watch.history(w)) == 1


def test_history_link_or_bad_value_not_reset(tmp_path):
    f = tmp_path / 'weeks.tsv'
    f.write_text('broken\n')
    with pytest.raises(ValueError):
        watch.history(tmp_path)
    f.rename(tmp_path / 'private')
    f.symlink_to(tmp_path / 'private')
    with pytest.raises(ValueError):
        watch.history(tmp_path)


@pytest.mark.parametrize('task', ['flows','theme-members','sector-charts','theme-charts','visuals'])
def test_known_review_folder_names_only(tmp_path, task):
    root = tmp_path.resolve()
    p, _ = pair(root)
    p.parent.rename(root / 'tmp' / f'review-{task}-{DATE}')
    put(root, f'tmp/review-unknown-{DATE}/sample.pkl')
    assert len(watch.duplicates(root, NOW)) == 1


def test_absent_review_roots_are_not_zero_matches(tmp_path):
    root = tmp_path.resolve() / 'tradeSystem'
    root.mkdir()
    work = tmp_path.resolve() / 'work'
    work.mkdir()
    _, lines, _ = watch.prepare(root, work, NOW, {}, 50*job.GIB, 'now')
    assert '复盘目录未核验' in '\n'.join(lines)
    assert not list(work.iterdir())


def test_overlong_tsv_uses_failed_check_not_unhandled_error(tmp_path):
    (tmp_path / 'weeks.tsv').write_text('a'*200000)
    with pytest.raises(ValueError):
        watch.history(tmp_path)


@pytest.mark.parametrize('value', ['-1', str(2**64), '9'*500])
def test_corrupt_capacity_rejected_before_render(tmp_path, value):
    (tmp_path / 'weeks.tsv').write_text(f'2026-12-14\t磁盘可用\t{value}\n2026-12-14\t巡检目录\t42\n')
    with pytest.raises(ValueError):
        watch.history(tmp_path)


@pytest.mark.parametrize('broken', ['prepare', 'save'])
def test_watch_failures_keep_original_low_disk_warning_and_both_baselines(tmp_path, monkeypatch, broken):
    root = tmp_path.resolve() / 'tradeSystem'
    pair(root)
    work = root / 'data/runs/storage-maintenance'
    work.mkdir(mode=0o700, parents=True)
    job.save_baseline(work, {'tmp': 123}, 'old')
    watch.save(work, watch.update_weeks({}, NOW, {'磁盘可用': 65, '巡检目录': 12}), 'old')
    old = [(p, p.read_bytes()) for p in (work / 'baseline.tsv', work / 'weeks.tsv')]
    monkeypatch.setattr(job, 'PRIMARY', root)
    monkeypatch.setattr(job, 'process', lambda *a: ('2026-01-01', {}, []))
    monkeypatch.setattr(job.shutil, 'disk_usage', lambda p: type('Disk', (), {'free': 5*job.GIB}))
    def fail(*args):
        raise OSError('故障注入')
    monkeypatch.setattr(watch, broken, fail)
    assert job.apply(root, NOW, 'USER') == 2
    text = (work / 'latest.md').read_text()
    assert '需检查' in text and '故障注入' in text and '可用空间不足' in text and '| tmp |' in text
    assert all(p.read_bytes() == raw for p, raw in old)
