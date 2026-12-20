"""存储维护只使用隔离文件、模拟日历及进程，不调用真实调度。"""
import hashlib
import json
import os
import plistlib
import stat
import subprocess
from datetime import date, datetime, timedelta
from pathlib import Path

import pytest
from automations import storage_files as files
from automations import storage_maintenance as job

TODAY = date(2026, 12, 19)
COLD = '2026-12-04'
HOT = '2026-12-07'
RAW = b'unchanged data' * 100
SHA = hashlib.sha256(RAW).hexdigest()


def axis():
    return [(str(TODAY - timedelta(days=i)), int((TODAY - timedelta(days=i)).weekday() < 5)) for i in range(30)]


def test_hot_days_are_calendar_days_not_last_ten_files():
    assert job.boundary(axis(), TODAY) == HOT
    assert job.boundary(axis(), TODAY + timedelta(days=1)) == HOT  # closed through yesterday
    assert job.boundary(axis(), date(2026, 12, 18)) == '2026-12-04'


def archive_file(root, relative):
    p = root / relative
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_bytes(RAW * 200)
    os.utime(p, (1_700_000_000, 1_700_000_000))
    return p


@pytest.mark.parametrize('kind,relative', [
    ('review-evidence', 'data/reports/review-evidence/2026-12-04-new-flow/tmp/assembly.pkl'),
    ('research-digest', 'data/runs/research-digest/2026-12-04/candidates.json'),
    ('tradenote-prewrite', 'tmp/tradenote-prewrite/2026-12-04-write-before.json'),
    ('tradenote-prewrite', 'tmp/tradenote-prewrite/2026-12-04-210029/write-after.json'),
])
def test_new_scope_preserves_date_and_avoids_sensitive_neighbors(tmp_path, kind, relative):
    p = archive_file(tmp_path, relative)
    for neighbor in ['trade.db', 'other.py', 'backtest/analysis.json', '.hidden/old.json',
                     'source.txt.bak', 'latest.log', 'report.json.lock', 'a\tb.json']:
        archive_file(p.parent, neighbor)
    archive_file(tmp_path, 'tmp/tradenote-prewrite/2026-12-04/teacher-history.json')
    archive_file(tmp_path, 'data/reports/backtest/2026-12-04/old.json')
    archive_file(tmp_path, 'data/runs/research-digest/drive-archive/candidates.json')
    p.with_name('small.json').write_bytes(RAW)
    assert list(job.candidates(tmp_path, kind)) == [(COLD, p)]
    assert job.source_hash(kind, COLD, p) is None


def test_archive_links_refused(tmp_path):
    d = tmp_path / 'data/reports/review-evidence/2026-12-04'
    d.mkdir(parents=True)
    p = archive_file(tmp_path, 'data/reports/backtest/keep.json')
    (d / 'tmp').symlink_to(p.parent)
    with pytest.raises(ValueError):
        list(job.candidates(tmp_path, 'review-evidence'))


def test_cold_receipts_and_cache_scope(tmp_path):
    m = archive_file(tmp_path, 'data/runs/macro-flash/2026-12-04/flash_raw.json')
    proof = {'run_date': COLD, 'files': {'flash_raw': {'path': m.name, 'sha256': SHA}}}
    manifest = m.with_name('manifest.json')
    manifest.write_text(json.dumps(proof))
    assert list(job.candidates(tmp_path, 'macro-flash')) == [(COLD, m)]
    assert job.source_hash('macro-flash', COLD, m) == SHA
    proof['files']['flash_raw']['path'] = 'another.json'
    manifest.write_text(json.dumps(proof))
    with pytest.raises(ValueError):
        job.source_hash('macro-flash', COLD, m)
    p = artifact(tmp_path, 'volume-buildup')
    f = archive_file(p.parent.parent, 'limits-2026-12-03.pkl')
    archive_file(p.parent.parent, 'attempts/1/limits-2026-12-03.pkl')
    archive_file(p.parent.parent, 'unrelated.pkl')
    assert list(job.candidates(tmp_path, 'volume-cache')) == [(COLD, f)]
    rp = f.with_name('run-receipt.json')
    receipt = json.loads(rp.read_bytes())
    receipt['artifact_sha256'][f.name] = SHA
    rp.write_text(json.dumps(receipt))
    assert job.source_hash('volume-cache', COLD, f) == SHA
    report = f.with_name('report.json')
    report.write_bytes(report.read_bytes() + b' ')
    with pytest.raises(ValueError, match='清单'):
        job.source_hash('volume-cache', COLD, f)
    q = artifact(tmp_path, 'tgb-wide-range')
    basic = archive_file(q.parent, 'basic.pkl')
    q.with_name('SHA256SUMS').write_text(SHA + '  basic.pkl\n')
    assert list(job.candidates(tmp_path, 'wide-cache')) == [(COLD, basic)]
    assert job.source_hash('wide-cache', COLD, basic) == SHA


def test_additional_archives_hot_busy_and_recent(tmp_path, monkeypatch):
    root = tmp_path.resolve()
    monkeypatch.setattr(job, 'cutoff', lambda *a: HOT)
    for kind in job.KINDS:
        artifact(root, kind, HOT)
    folder = root / 'data/reports/review-evidence'
    archive_file(folder, HOT + '/keep.json')
    old = archive_file(folder, COLD + '/market.json')
    recent = archive_file(folder, COLD + '/recent.json')
    stamp = datetime(2026, 12, 12, tzinfo=job.SH).timestamp()
    os.utime(recent, (stamp, stamp))
    busy = archive_file(folder, COLD + '/reader.json')
    monkeypatch.setattr(files, 'opened_inodes', lambda: {busy.stat().st_ino})
    called = []
    def pack(p, work, expected, used, **kwargs):
        assert kwargs['selected'] == files.identity(p.lstat())
        called.append(p)
        raise files.NoSavings()
    monkeypatch.setattr(files, 'repack', pack)
    _, stats, issues = job.process(root, TODAY, root)
    assert called == [old] and not issues
    row = stats['review-evidence']
    assert (row['hot'], row['skipped'], row['unchanged'], row['eligible']) == (2, 1, 1, 0)


def test_inspection_separates_development_from_runtime(tmp_path):
    home = tmp_path.resolve()
    root = home / 'tradeSystem'
    env = archive_file(home, '.codex/worktrees/feature/tradeSystem/.runtime/python/bin/python')
    archive_file(home, '.codex/worktrees/backtest-1212/tradeSystem/.runtime/python/compare/keep')
    archive_file(home, '.codex/worktrees/another/repo/.runtime/keep')
    archive_file(root, 'tmp/tradenote-prewrite/old.json')
    link = home / '.codex/worktrees/feature/tradeSystem/web'
    link.symlink_to(root / 'tmp')
    stats = job.development_usage(root)
    assert set(stats) == {'开发工作区/.runtime', '开发工作区/web/node_modules', '开发工作区/tmp'}
    assert stats['开发工作区/web/node_modules'] == stats['开发工作区/tmp'] == 0
    assert sum(stats.values()) == env.stat().st_blocks * 512
    current = {'tmp': 100, **{k: 6*job.GIB for k in stats}}
    assert not job.alerts(current, {'tmp': 100}, 100*job.GIB)
    assert job.alerts(current, {'tmp': 100, **stats}, 100*job.GIB)


def test_noncompressible_copy_discarded_only_after_verification(tmp_path, monkeypatch):
    import shutil
    p = artifact(tmp_path, 'volume-buildup')
    monkeypatch.setattr(files, '_copy', shutil.copy2)
    monkeypatch.setattr(files, '_swap', lambda *a: pytest.fail('原件必须保持不动'))
    before = []
    with pytest.raises(files.NoSavings):
        files.repack(p, tmp_path, None, set(), record_original=before.append)
    assert before == [SHA] and not (tmp_path / 'pending').exists() and p.read_bytes() == RAW


def test_replacement_after_selection_preserved_even_without_receipt(tmp_path, monkeypatch):
    p = archive_file(tmp_path, 'data/reports/review-evidence/2026-11-02/market.json')
    selected = files.identity(p.lstat())
    p.rename(p.with_name('original'))
    p.write_bytes(RAW)
    monkeypatch.setattr(files, '_copy', lambda *a: pytest.fail('不可复制新版本'))
    with pytest.raises(files.BusyFile):
        files.repack(p, tmp_path, None, set(), selected=selected)
    assert p.read_bytes() == RAW and not (tmp_path / 'pending').exists()


@pytest.mark.parametrize('mutate', [
    lambda rows: rows[:5] + rows[6:], lambda rows: rows[:-28],
    lambda rows: rows + [rows[3]], lambda rows: rows[:3] + [(rows[3][0], None)] + rows[4:],
])
def test_calendar_gap_stops_processing(mutate):
    with pytest.raises(ValueError):
        job.boundary(mutate(axis()), TODAY)


def artifact(root, kind, day=COLD):
    folder = root / 'data/reports' / kind
    if kind == 'intraday-events':
        d = folder / day / ('a' * 32)
        f = d / 'report.json'
    else:
        d = folder / 'runs' / day
        f = d / ('cache/daily.pkl' if kind == 'volume-buildup' else 'daily.pkl')
    f.parent.mkdir(parents=True, exist_ok=True)
    f.write_bytes(RAW)
    if kind == 'tgb-wide-range':
        (d / 'SHA256SUMS').write_text(SHA + '  daily.pkl\n')
    elif kind == 'volume-buildup':
        (d / 'report.json').write_text(json.dumps({'date': day, 'source_sha256': {str(f): SHA}}))
        digest = hashlib.sha256((d / 'report.json').read_bytes()).hexdigest()
        receipt = {'market_date': day, 'artifact_sha256': {'report.json': digest}}
        (d / 'run-receipt.json').write_text(json.dumps(receipt))
    else:
        receipt = {'trade_date': day, 'batch': d.name, 'sha256': SHA}
        (d / 'receipt.json').write_text(json.dumps(receipt))
    return f


@pytest.mark.parametrize('kind', ['tgb-wide-range', 'volume-buildup', 'intraday-events'])
def test_path_scope_and_receipt(tmp_path, kind):
    old = artifact(tmp_path, kind)
    recent = artifact(tmp_path, kind, HOT)
    old.with_name('unrelated.pkl').write_bytes(RAW)
    assert list(job.candidates(tmp_path, kind)) == sorted([(COLD, old), (HOT, recent)])
    assert job.source_hash(kind, COLD, old) == SHA
    with pytest.raises(ValueError):
        job.source_hash(kind, '2026-12-03', old)


def test_legacy_is_distinct_from_missing_new_manifest(tmp_path):
    p = artifact(tmp_path, 'tgb-wide-range', '2026-09-14')
    p.with_name('SHA256SUMS').unlink()
    assert job.source_hash('tgb-wide-range', '2026-09-14', p) is None
    p = artifact(tmp_path, 'tgb-wide-range')
    p.with_name('SHA256SUMS').unlink()
    with pytest.raises((ValueError, FileNotFoundError)):
        job.source_hash('tgb-wide-range', COLD, p)


def test_symlinked_folder_not_traversed(tmp_path):
    p = artifact(tmp_path, 'tgb-wide-range')
    (p.parent.parent / '2026-11-30').symlink_to(p.parent, target_is_directory=True)
    with pytest.raises(ValueError):
        list(job.candidates(tmp_path, 'tgb-wide-range'))


@pytest.mark.parametrize('case', ['empty', 'changed', 'unexpected_digest', 'symlink', 'hardlink', 'busy'])
def test_failed_copy_or_unsafe_source_never_replaces_original(tmp_path, monkeypatch, case):
    p = artifact(tmp_path, 'volume-buildup')
    original = p.stat().st_ino
    if case == 'symlink':
        q = p.rename(p.with_name('original'))
        p.symlink_to(q)
    if case == 'hardlink':
        os.link(p, p.with_name('second'))
    def copy(src, dest):
        dest.write_bytes(b'' if case == 'empty' else b'X' * len(RAW))
    monkeypatch.setattr(files, '_copy', copy)
    monkeypatch.setattr(files, '_swap', lambda *args: pytest.fail('unexpected replace'))
    with pytest.raises((ValueError, OSError)):
        files.repack(p, tmp_path, '0' * 64 if case == 'unexpected_digest' else SHA,
                     {original} if case == 'busy' else set())
    assert p.stat().st_ino == original and p.read_bytes() == RAW


def test_pending_recovery_is_never_overwritten(tmp_path):
    p = artifact(tmp_path, 'tgb-wide-range')
    (tmp_path / 'pending').write_bytes(b'previous')
    with pytest.raises((OSError, ValueError)):
        files.repack(p, tmp_path, SHA, set())
    assert p.read_bytes() == RAW and (tmp_path / 'pending').read_bytes() == b'previous'


def test_schedule_and_sunday_guard():
    root = Path(__file__).resolve().parents[2] / 'deploy/launchd'
    plist = plistlib.loads((root / 'com.alyx.tradesystem.storage-maintenance.plist').read_bytes())
    assert plist['StartCalendarInterval'] == {'Weekday': 0, 'Hour': 14, 'Minute': 10}
    assert not plist['RunAtLoad']
    assert job.in_window(datetime(2026, 12, 20, 14, 10))
    assert not job.in_window(datetime(2026, 12, 21, 9, 31))
    assert not job.in_window(datetime(2026, 12, 20, 15, 30))
    subprocess.run(['/bin/bash', '-n', str(root / 'storage-maintenance-runner.sh')], check=True)


def test_apply_requires_audit_field_and_weekday_skips(monkeypatch):
    with pytest.raises(SystemExit):
        job.main(['--apply'])
    monkeypatch.setattr(job, 'in_window', lambda now: False)
    monkeypatch.setattr(job, 'apply', lambda *a: pytest.fail('不应写入'))
    assert job.main(['--apply', '--input-by', 'launchd']) == 0


def test_wrong_root_stops_before_writing(tmp_path):
    with pytest.raises(ValueError):
        job.apply(tmp_path, datetime.now(job.SH), 'USER')
    assert not list(tmp_path.iterdir())


def test_preview_is_read_only_and_broken_receipt_is_reported(tmp_path, monkeypatch):
    monkeypatch.setattr(job, 'cutoff', lambda *a: HOT)
    for kind in job.KINDS:
        for day in [COLD, HOT]:
            p = artifact(tmp_path, kind, day)
            os.utime(p, (1_700_000_000, 1_700_000_000))
    broken = artifact(tmp_path, 'intraday-events')
    broken.write_bytes(b'invalid')
    os.utime(broken, (1_700_000_000, 1_700_000_000))
    monkeypatch.setattr(files, 'repack', lambda *a: pytest.fail('预览不可交换'))
    _, stats, problems = job.process(tmp_path, TODAY)
    assert len(problems) == 1 and '哈希' in problems[0]
    assert sum(c['hot'] for c in stats.values()) == 3
    assert sum(c['eligible'] for c in stats.values()) == 2
    assert not (tmp_path / 'data/runs').exists()


def test_full_inspection_and_warning(tmp_path):
    (tmp_path / 'data/reports/model').mkdir(parents=True)
    (tmp_path / 'data/reports/model/p').write_bytes(RAW)
    (tmp_path / 'tmp').symlink_to(tmp_path / 'data/reports', target_is_directory=True)
    current = job.usage(tmp_path)
    assert current['reports/model'] > 0 and 'tmp' not in current
    lines, issues = job.inspection(tmp_path, current, 100 * job.GIB)
    assert '未计算' in lines[0] and not issues
    job.save_baseline(tmp_path, current, 'new')
    current['reports/model'] += job.GIB
    lines, issues = job.inspection(tmp_path, current, 20 * job.GIB)
    assert len(issues) == 2 and '+1024.0' in lines[-1]
    assert (tmp_path / 'baseline.tsv').read_text().startswith(f'new\trows={len(current)}\n')


@pytest.mark.parametrize('content', [
    '', 'old\n', 'old\trows=2\ndata/runs\t4096\n', '\ntmp\t0\n', 'tmp\t1\ndata\t0\n', 'old\ntmp\t12',
    'old\n\t0\n', 'old\ntmp\t1\ntmp\t0\n', 'old\ntmp\t-1\n',
    f'old\ntmp\t{2**64}\n', 'old\ntmp\t' + '9' * 400 + '\n', 'old\ntmp\t"0\n',
])
def test_invalid_baseline_keeps_usage_and_does_not_advance_history(tmp_path, monkeypatch, content):
    root = tmp_path.resolve()
    work = root / 'data/runs/storage-maintenance'
    work.mkdir(mode=0o700, parents=True)
    baseline = work / 'baseline.tsv'
    baseline.write_text(content)
    monkeypatch.setattr(job, 'PRIMARY', root)
    monkeypatch.setattr(job, 'process', lambda *a: (HOT, {}, []))
    monkeypatch.setattr(job, 'usage', lambda root: {'tmp': 6 * job.GIB})
    monkeypatch.setattr(job.shutil, 'disk_usage', lambda p: type('Disk', (), {'free': 20 * job.GIB}))

    assert job.apply(root, datetime(2026, 12, 19, 15), 'USER') == 2
    report = (work / 'latest.md').read_text()
    assert '基线' in report and '可用空间不足' in report
    assert '| tmp | 6144.0 | 未计算 |' in report and '新增至少' not in report
    assert baseline.read_text() == content and not (work / 'weeks.tsv').exists()


def test_baseline_detects_loss_of_entire_last_record(tmp_path):
    current = {'data/runs': 4096, 'tmp': 6 * job.GIB}
    job.save_baseline(tmp_path, current, 'old')
    path = tmp_path / 'baseline.tsv'
    path.write_bytes(path.read_bytes().rsplit(b'\n', 2)[0] + b'\n')
    with pytest.raises(ValueError, match='记录数'):
        job.inspection(tmp_path, current, 100 * job.GIB)


def test_legacy_baseline_rejects_links_but_accepts_explicit_zero(tmp_path):
    path = tmp_path / 'baseline.tsv'
    path.write_text('old\ntmp\t0\n')
    lines, issues = job.inspection(tmp_path, {'tmp': job.GIB}, 100 * job.GIB)
    assert '+1024.0' in lines[-1] and issues == ['tmp 新增至少 1 GiB']
    other = path.rename(tmp_path / 'other.tsv')
    path.symlink_to(other)
    with pytest.raises(ValueError):
        job.inspection(tmp_path, {'tmp': job.GIB}, 100 * job.GIB)


def test_job_audit_and_failed_run_does_not_advance_baseline(tmp_path, monkeypatch):
    root = tmp_path.resolve()
    work = root / 'data/runs/storage-maintenance'
    work.parent.mkdir(parents=True)
    monkeypatch.setattr(job, 'PRIMARY', root)
    monkeypatch.setattr(job, 'cutoff', lambda *a: HOT)
    monkeypatch.setattr(files, 'opened_inodes', lambda: set())
    monkeypatch.setattr(job.shutil, 'disk_usage', lambda p: type('Disk', (), {'free': 100 * job.GIB}))
    def pack(p, work, expected, busy, **kwargs):
        assert expected == SHA and work.name == 'storage-maintenance'
        return expected, 100
    monkeypatch.setattr(files, 'repack', pack)
    for kind in job.KINDS:
        path = artifact(root, kind)
        os.utime(path, (1_700_000_000, 1_700_000_000))
    now = datetime(2026, 12, 19, 15, 0)
    old = os.umask(0o077)
    try:
        assert job.apply(root, now, 'USER') == 0
        assert next(work.glob('*.log')).read_text().count('verified') == 3
        assert '容量趋势' in (work / 'latest.md').read_text()
        week_before = (work / 'weeks.tsv').read_bytes()
        before = (work / 'baseline.tsv').read_bytes()
        with monkeypatch.context() as ctx:
            def fail_write(*args, **kwargs):
                raise OSError('report failed')
            ctx.setattr(Path, 'write_text', fail_write)
            with pytest.raises(OSError, match='report failed'):
                job.apply(root, now + timedelta(hours=1), 'USER')
        assert (work / 'baseline.tsv').read_bytes() == before
        assert (work / 'weeks.tsv').read_bytes() == week_before
        (work / 'pending').write_bytes(RAW)
        assert job.apply(root, now + timedelta(days=1), 'USER') == 2
        assert '上次未完成' in (work / 'latest.md').read_text()
        assert (work / 'baseline.tsv').read_bytes() == before
        assert (work / 'weeks.tsv').read_bytes() == week_before
    finally:
        os.umask(old)


@pytest.mark.parametrize('case', ['ok', 'mismatch', 'foreign', 'late_reader'])
def test_swap_success_and_rollback(tmp_path, monkeypatch, case):
    """模拟压缩标记和交换原语，保留真实的文件描述符、校验和回滚。"""
    import shutil
    from types import SimpleNamespace
    p = artifact(tmp_path, 'intraday-events')
    old_inode = p.stat().st_ino
    pending = tmp_path / 'pending'
    real_stat = os.stat
    real_fstat = os.fstat
    original_digest = files.digest
    exchanges = []
    def fake_compressed(s):
        if s.st_ino == old_inode or not stat.S_ISREG(s.st_mode):
            return s
        attrs = {k: getattr(s, k) for k in dir(s) if k.startswith('st_')}
        attrs.update(st_flags=files.COMPRESSED, st_blocks=1)
        return SimpleNamespace(**attrs)
    def swap(*args):
        holder = tmp_path / 'exchange'
        p.rename(holder)
        pending.rename(p)
        holder.rename(pending)
        exchanges.append(True)
        if case == 'foreign' and len(exchanges) == 1:
            pending.rename(tmp_path / 'original')
            pending.write_bytes(b'unrelated')
    def read(stream):
        return 'mismatch' if exchanges and case == 'mismatch' else original_digest(stream)
    monkeypatch.setattr(files, '_copy', shutil.copy2)
    monkeypatch.setattr(files, '_swap', swap)
    monkeypatch.setattr(files, 'digest', read)
    monkeypatch.setattr(files, '_alone', lambda *args: case != 'late_reader')
    monkeypatch.setattr(os, 'stat', lambda *a, **kw: fake_compressed(real_stat(*a, **kw)) if kw.get('dir_fd') else real_stat(*a, **kw))
    monkeypatch.setattr(os, 'fstat', lambda fd: fake_compressed(real_fstat(fd)))
    if case == 'foreign':
        with pytest.raises(ValueError, match='交换时'):
            files.repack(p, tmp_path, SHA, set())
        assert pending.read_bytes() == b'unrelated' and len(exchanges) == 1
        assert (tmp_path / 'original').stat().st_ino == old_inode
    elif case == 'late_reader':
        with pytest.raises(files.BusyFile):
            files.repack(p, tmp_path, SHA, set())
        assert not exchanges and p.stat().st_ino == old_inode and not pending.exists()
    elif case == 'mismatch':
        with pytest.raises(ValueError, match='交换后'):
            files.repack(p, tmp_path, SHA, set())
        assert p.stat().st_ino == old_inode and len(exchanges) == 2
    else:
        assert files.repack(p, tmp_path, SHA, set())[0] == SHA
        assert p.stat().st_ino != old_inode and not pending.exists()
    assert p.read_bytes() == RAW
