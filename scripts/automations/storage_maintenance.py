"""每周本机存储巡检。默认只读预览，不解析 pickle，不调用采集或消息服务。"""
from __future__ import annotations

import argparse
import csv
import fcntl
import hashlib
import json
import os
import re
import shutil
import sqlite3
import stat
import subprocess
import sys
from collections import Counter
from contextlib import closing
from datetime import date, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

if __package__:
    from . import storage_archives as archives
    from . import storage_files as files
    from . import storage_watch as watch
else:
    import storage_archives as archives
    import storage_files as files
    import storage_watch as watch

ROOT = Path(__file__).resolve().parents[2]
PRIMARY = Path.home() / 'tradeSystem'
SH = ZoneInfo('Asia/Shanghai')
GIB = 1024 ** 3
KINDS = ('tgb-wide-range', 'volume-buildup', 'intraday-events')
NAMES = dict(zip(KINDS, ('宽幅震荡', '堆量', '盘中异动')))
NAMES.update({'wide-cache': '宽幅震荡其他缓存', 'volume-cache': '堆量其他缓存',
              'review-evidence': '历史复盘证据', 'research-digest': '研报归档',
              'macro-flash': '宏观快讯', 'tradenote-prewrite': '老师笔记录入前后快照'})
ERRORS = (OSError, ValueError, KeyError, TypeError, AttributeError, csv.Error, sqlite3.Error, subprocess.SubprocessError)


def in_window(now):
    return now.weekday() == 6 and now.hour == 14 and now.minute >= 10


def boundary(rows, today):
    """不把今天尚未完成的交易算入保留期，逐个自然日校验到第十个开放日。"""
    flags = dict(rows)
    files.require(len(flags) == len(rows), 'SSE 日历有重复日期')
    count = 0
    for i in range(1, 91):
        day = (today - timedelta(days=i)).isoformat()
        flag = flags.get(day)
        files.require(type(flag) is int and flag in (0, 1), f'SSE 日历缺失或异常 {day}')
        count += flag
        if count == 10:
            return day
    raise ValueError('不足十个开放日')


def cutoff(root, today):
    db = root / 'data/trade.db'
    files.require(db.resolve(strict=True) == db and db.is_file(), '日历库路径异常')
    with closing(sqlite3.connect(db.as_uri() + '?mode=ro', uri=True, timeout=2)) as conn:
        rows = conn.execute("SELECT date,is_open FROM trade_calendar WHERE exchange='SSE' "
                            "AND date >= ? AND date < ? ORDER BY date DESC",
                            (str(today - timedelta(days=90)), str(today))).fetchall()
    return boundary(rows, today)


def candidates(root, kind):
    if kind in archives.BASES:
        yield from archives.candidates(root, kind)
        return
    files.require(kind in KINDS, '未知模块')
    base = root / 'data/reports' / kind
    if kind != 'intraday-events':
        base /= 'runs'
    files.require(base.resolve(strict=True) == base and base.is_dir(), '模块目录异常')
    for folder in sorted(base.iterdir()):
        if not re.fullmatch(r'\d{4}-\d\d-\d\d', folder.name):
            continue
        day = date.fromisoformat(folder.name).isoformat()
        files.require(not folder.is_symlink() and folder.is_dir(), '日期目录异常')
        if kind == 'intraday-events':
            paths = [p / 'report.json' for p in sorted(folder.iterdir()) if re.fullmatch('[0-9a-f]{32}', p.name)]
        elif kind == 'volume-buildup':
            paths = [folder / 'cache/daily.pkl']
        else:
            paths = [folder / 'daily.pkl']
            paths += [p / 'daily.pkl' for p in sorted(folder.iterdir())
                      if re.fullmatch(r'retry-\d{6}|repaired', p.name)]
        for p in paths:
            files.require(not p.parent.is_symlink() and not p.is_symlink(), '归档含链接')
            if p.exists():
                files.require(p.is_file(), '归档路径不是文件')
                yield day, p


def receipt(path):
    files.require(not path.is_symlink() and path.is_file() and path.stat().st_size <= 32 * 1024 ** 2,
                  '回执缺失或路径异常')
    return path.read_bytes()


def source_hash(kind, day, p):
    folder = p.parent
    if kind in archives.UNRECEIPTED:
        return None
    if kind == 'macro-flash':
        manifest = json.loads(receipt(folder / 'manifest.json'))
        item = manifest['files'][{'flash_raw.json': 'flash_raw', 'digest.md': 'digest'}[p.name]]
        files.require(manifest['run_date'] == day == folder.name and item['path'] == p.name, '快讯清单不符')
        sha = item['sha256']
    elif kind in ('tgb-wide-range', 'wide-cache'):
        run = folder if folder.name == day else folder.parent
        files.require(run.name == day and run.parent.name == 'runs', '宽幅震荡目录日期不符')
        sums = folder / 'SHA256SUMS'
        if day <= '2026-10-30' and not os.path.lexists(sums):
            return None
        hashes = [line.split('  ', 1)[0] for line in receipt(sums).decode().splitlines()
                  if line.partition('  ')[2] == p.name]
        files.require(len(hashes) == 1, '日线清单缺项或重复')
        sha = hashes[0]
    elif kind in ('volume-buildup', 'volume-cache'):
        base = folder.parent if folder.name == 'cache' else folder
        raw = receipt(base / 'report.json')
        doc = json.loads(raw)
        files.require(doc['date'] == day == base.name, '堆量日期不符')
        run = json.loads(receipt(base / 'run-receipt.json'))
        files.require(run['artifact_sha256']['report.json'] == hashlib.sha256(raw).hexdigest()
                      and run['market_date'] == day, '堆量来源清单不符')
        if folder.name == 'cache':
            sha = doc['source_sha256'][str(p)]
        else:
            sha = run['artifact_sha256'][p.name]
            files.require(doc['source_sha256'].get(str(p), sha) == sha, '堆量报告与收据哈希冲突')
    else:
        doc = json.loads(receipt(folder / 'receipt.json'))
        files.require(doc['batch'] == folder.name and doc['trade_date'] == day == folder.parent.name,
                      '盘中回执日期或批次不符')
        sha = doc['sha256']
    files.require(re.fullmatch('[0-9a-f]{64}', sha), '来源哈希格式异常')
    return sha


def allocated(path):
    s = path.lstat()
    if stat.S_ISDIR(s.st_mode):
        with os.scandir(path) as entries:
            return sum(allocated(Path(e.path)) for e in entries)
    return s.st_blocks * 512 if stat.S_ISREG(s.st_mode) else 0


DEV_PREFIX = '开发工作区/'


def development_usage(root):
    """仅统计同级 Codex 项目开发依赖和临时文件，不进入回测、运行数据库或外部链接。"""
    base = root.parent / '.codex/worktrees'
    totals = Counter()
    if not base.is_dir() or base.resolve() != base:
        return totals
    names = ('.runtime', 'web/node_modules', 'tmp')
    for name in names:
        totals[DEV_PREFIX + name] = 0
    for child in base.iterdir():
        if 'backtest' in child.name.lower() or '回测' in child.name or child.is_symlink():
            continue
        project = child / 'tradeSystem'
        if not project.is_dir() or project.is_symlink():
            continue
        for name in names:
            path = project / name
            if path.is_dir() and path.resolve() == path:
                totals[DEV_PREFIX + name] += allocated(path)
    return totals


def temporary_breakdown(root):
    tmp = root / 'tmp'
    if not tmp.is_dir() or tmp.resolve() != tmp:
        return []
    totals = Counter()
    for p in tmp.iterdir():
        group = next((key for key in ('tradenote-prewrite', 'qq-archive-', 'daily-review-')
                      if p.name.startswith(key)), '其他')
        totals[group] += allocated(p)
    return ['', '## 主项目 tmp 明细（已包含在上表，仅统计）', ''] + [
        f'- {key}  {size / 2**20:.1f} MiB' for key, size in totals.most_common()]


def usage(root):
    """按报告模块单独计量，其他数据按目录汇总，不沿链接进入其他项目。"""
    totals = Counter()
    for name in ('tmp', 'daily', '.runtime', '.worktrees', '.claude/worktrees'):
        path = root / name
        if path.exists() and path.resolve() == path:
            totals[name] = allocated(path)
    for path in (root / 'data').iterdir():
        if path.name == 'reports':
            files.require(not path.is_symlink(), '报告目录异常')
            for report in path.iterdir():
                key = report.name if report.is_dir() and not report.is_symlink() else '独立文件'
                totals['reports/' + key] += allocated(report)
        else:
            key = path.name if path.is_dir() else '数据库及独立文件'
            totals['data/' + key] += allocated(path)
    totals.update(development_usage(root))
    return totals


def alerts(current, previous, free):
    warnings = []
    if free < 40 * GIB:
        warnings.append('可用空间不足 40 GiB')
    if previous is not None:
        comparable = {k: n for k, n in current.items() if k in previous or not k.startswith(DEV_PREFIX)}
        if sum(comparable.values()) - sum(previous.values()) >= 5 * GIB:
            warnings.append('巡检范围内合计新增至少 5 GiB')
        for key, size in comparable.items():
            if size - previous.get(key, 0) >= GIB:
                warnings.append(f'{key} 新增至少 1 GiB')
    return warnings


def process(root, today, work=None, scheduled=False, log=print):
    keep = cutoff(root, today)
    busy = files.opened_inodes() if work else set()
    stats = {k: Counter() for k in (*KINDS, *archives.BASES)}
    problems = []
    for kind, counts in stats.items():
        for day, path in candidates(root, kind):
            s = path.lstat()
            files.regular(s)
            if day >= keep or (kind in archives.BASES and datetime.fromtimestamp(s.st_mtime, SH).date().isoformat() >= keep):
                counts['hot'] += 1
                continue
            if getattr(s, 'st_flags', 0) & files.COMPRESSED:
                counts['packed'] += 1
                continue
            if s.st_ino in busy or s.st_mtime > datetime.now().timestamp() - 86400:
                counts['skipped'] += 1
                log(f'skipped\t{path.relative_to(root)}')
                continue
            try:
                sha = source_hash(kind, day, path)
                if not work:
                    with path.open('rb') as f:
                        actual = files.digest(f)
                    files.require(sha is None or sha == actual, '与原收据哈希不一致')
            except ERRORS as exc:
                counts['error'] += 1
                problems.append(f'{path.relative_to(root)} 校验未通过 {exc}')
                continue
            counts['eligible'] += 1
            counts['before'] += s.st_blocks * 512
            if sha is None:
                counts['legacy'] += 1
            if work:
                if scheduled and not in_window(datetime.now(SH)):
                    raise ValueError('运行窗口结束，余下文件保持原样')
                files.require(shutil.disk_usage(work).free > 2 * s.st_size + GIB, '可用空间不足以安全交换')
                basis = 'original' if kind in archives.UNRECEIPTED else 'legacy'
                log(f'prepare\t{path.relative_to(root)}\t{sha or basis}\t{s.st_size}')
                try:
                    actual, saved = files.repack(
                        path, work, sha, busy, selected=files.identity(s),
                        record_original=lambda digest: log(f'original_sha256\t{path.relative_to(root)}\t{digest}'))
                except (files.BusyFile, files.NoSavings) as exc:
                    reason = 'skipped' if isinstance(exc, files.BusyFile) else 'unchanged'
                    counts[reason] += 1
                    counts['eligible'] -= 1
                    counts['before'] -= s.st_blocks * 512
                    counts['legacy'] -= int(sha is None)
                    log(f'{reason}\t{path.relative_to(root)}')
                    continue
                counts['saved'] += saved
                log(f'verified\t{path.relative_to(root)}\t{actual}\t{saved}')
    return keep, stats, problems


def summary(result, applied):
    keep, stats, problems = result
    lines = [f'保留 {keep} 起的归档，按上海时间最近 10 个已结束的 SSE 开放日计算。', '',
             '| 模块 | 保留期内 | 此前已压缩 | 本次处理 | 其中无原清单 | 无收益保留 | 跳过 | 校验失败 | 处理前 MiB | 节省 MiB |',
             '|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|']
    for kind, c in stats.items():
        saved = f"{c['saved'] / 2**20:.1f}" if applied else '未执行'
        lines.append(f"| {NAMES[kind]} | {c['hot']} | {c['packed']} | {c['eligible']} | {c['legacy']} "
                     f"| {c['unchanged']} | {c['skipped']} | {c['error']} | {c['before'] / 2**20:.1f} | {saved} |")
    return lines + [''] + problems


def inspection(work, current, free):
    baseline = work / 'baseline.tsv'
    try:
        info = baseline.lstat()
    except FileNotFoundError:
        return _usage_details(current, free, '首次巡检，变化量未计算', None)
    files.require(stat.S_ISREG(info.st_mode) and info.st_nlink == 1, '基线文件异常')
    previous = {}
    with baseline.open(encoding='utf-8', newline='') as f:
        # save_baseline 每行都写入换行符，末行数字截断时也不能拿来比较。
        files.require(info.st_size and os.pread(f.fileno(), 1, info.st_size - 1) == b'\n', '基线不完整')
        rows = csv.reader(f, delimiter='\t', strict=True)
        header = next(rows, [])
        files.require(len(header) in (1, 2) and header[0].strip(), '基线缺少时间标识')
        for key, value in rows:
            files.require(key and key not in previous, '基线目录为空或重复')
            files.require(re.fullmatch('[0-9]{1,20}', value) and int(value) < 2**64, '基线字节数异常')
            previous[key] = int(value)
    files.require(previous, '基线缺少容量记录')
    if len(header) == 2:  # 旧基线只有时间标识。
        files.require(header[1] == f'rows={len(previous)}', '基线记录数不符')
    return _usage_details(current, free, '对比 ' + header[0], previous)


def _usage_details(current, free, label, previous):
    warnings = alerts(current, previous, free)
    lines = [f'磁盘可用 {free / GIB:.2f} GiB。{label}。', '',
             '| 目录或模块 | 当前占用 MiB | 净变化 MiB |', '|---|---:|---:|']
    keys = set(current) | set(previous or {})
    for k in sorted(keys, key=lambda x: (-current.get(x, 0), x)):
        size = current.get(k, 0)
        comparable = previous is not None and (k in previous or not k.startswith(DEV_PREFIX))
        delta = f'{(size - previous.get(k, 0)) / 2**20:+.1f}' if comparable else '未计算'
        lines.append(f'| {k} | {size / 2**20:.1f} | {delta} |')
    return lines, warnings


def save_baseline(work, current, stamp):
    tmp = work / (stamp + '.tsv')
    with tmp.open('x', encoding='utf-8', newline='') as f:
        f.write(f'{stamp}\trows={len(current)}\n')
        csv.writer(f, delimiter='\t', lineterminator='\n').writerows(sorted(current.items()))
    tmp.replace(work / 'baseline.tsv')


def apply(root, now, operator, *, inspect_only=False):
    work = root / 'data/runs/storage-maintenance'
    files.require(root == PRIMARY == root.resolve() and work.parent.resolve(strict=True) == work.parent,
                  '只允许主运行目录执行')
    work.mkdir(mode=0o700, exist_ok=True)
    with files.directory(work) as fd:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        files.require(stat.S_IMODE(os.fstat(fd).st_mode) == 0o700, '巡检目录必须私有')
        stamp = now.strftime('%Y-%m-%d_%H%M%S_%f')
        issues = []
        baseline = None
        weeks = None
        trends = []
        with (work / (stamp + '.log')).open('x', encoding='utf-8') as log:
            def record(text):
                print(text, file=log, flush=True)

            record(f'{stamp}\t{operator}')
            try:
                files.require(not os.path.lexists(work / 'pending'), '存在上次未完成的交换，保留现场待核对')
                if inspect_only:
                    lines = ['仅巡检，不执行压缩或清理，不推进压缩基线。']
                else:
                    result = process(root, now.date(), work, operator == 'launchd', record)
                    lines = summary(result, True)
                    issues.extend(result[2])
                    if any(c['skipped'] for c in result[1].values()):
                        issues.append('有近期变动或正在使用的文件，已跳过')
            except ERRORS as exc:
                issues.append(f'维护中断，未处理项保留。{type(exc).__name__} {exc}')
                record(issues[-1])
                lines = ['处理进度见同名日志，未完成项不计为零。']
            try:
                current = usage(root)
                free = shutil.disk_usage(root).free
                try:
                    detail, alerts_found = inspection(work, current, free)
                except (OSError, ValueError, csv.Error) as exc:
                    issues.append(f'存储基线读取失败，保留原记录。{exc}')
                    detail, alerts_found = _usage_details(current, free, '变化量未计算', None)
                complete = not issues
                issues.extend(alerts_found)
                detail.extend(temporary_breakdown(root))
            except ERRORS as exc:
                issues.append(f'巡检未完成 {exc}')
                detail = ['占用变化未核验。']
            else:
                if complete:
                    try:
                        weeks, trends, notices = watch.prepare(root, work, now, current, free, stamp)
                        issues.extend(notices)
                        if not inspect_only:
                            baseline = current
                    except (*ERRORS, RuntimeError) as exc:
                        issues.append(f'扩展巡检未完成 {exc}')

        def report():
            title = '需检查' if issues else '完成'
            body = '\n'.join([f'# 存储巡检 · {title}', '', f'{stamp} 上海时间 · {operator}', '',
                              *issues, '', *lines, *trends, '', '## 存储变化', '', *detail, ''])
            return title, body

        title, body = report()
        named = work / (stamp + '.md')
        tmp = work / (stamp + '.tmp')
        named.write_text(body, encoding='utf-8')
        tmp.write_text(body, encoding='utf-8')
        tmp.replace(work / 'latest.md')
        try:
            if weeks is not None:
                watch.save(work, weeks, stamp)
            if baseline is not None:
                save_baseline(work, baseline, stamp)
        except ERRORS as exc:
            issues.append(f'巡检记录保存未完成 {exc}')
            title, body = report()
            named.write_text(body, encoding='utf-8')
            tmp.write_text(body, encoding='utf-8')
            tmp.replace(work / 'latest.md')
        print(title, stamp, *lines[:4 + len(NAMES)], sep='\n')
        return 2 if issues else 0


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument('--apply', action='store_true', help='执行压缩并记录本地存储巡检')
    mode.add_argument('--inspect-only', action='store_true', help='只记录容量与复盘副本清单，不执行压缩或清理')
    parser.add_argument('--input-by', choices=('USER', 'launchd'))
    args = parser.parse_args(argv)
    if args.apply and not args.input_by:
        parser.error('执行维护须指定 --input-by')
    if args.inspect_only and args.input_by != 'USER':
        parser.error('手工巡检须指定 --input-by USER')
    now = datetime.now(SH)
    if args.input_by == 'launchd' and not in_window(now):
        print('skipped 上海周日 14:10 至 15:00 以外不执行')
        return 0
    try:
        if args.apply or args.inspect_only:
            previous = os.umask(0o077)
            try:
                return apply(ROOT, now, args.input_by, inspect_only=args.inspect_only)
            finally:
                os.umask(previous)
        result = process(ROOT, now.date())
        print('只读预览', *summary(result, False), sep='\n')
        return 2 if result[2] else 0
    except ERRORS as exc:
        print(f'存储维护未完成 {type(exc).__name__} {exc}', file=sys.stderr)
        return 1


if __name__ == '__main__':
    raise SystemExit(main())
