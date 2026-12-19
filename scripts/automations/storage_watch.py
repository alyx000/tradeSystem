"""本机存储巡检扩展。来源只读，周记录和复盘匹配清单仅写入调用方持锁的私有目录。"""
from __future__ import annotations

import csv
import hashlib
import os
import re
import stat
from collections import defaultdict
from datetime import date, timedelta
from pathlib import Path
from typing import NamedTuple

MIB = 1024**2
GIB = 1024**3
CACHES = {
    'Chrome': 'Library/Caches/Google/Chrome',
    'Codex': 'Library/Caches/Codex/Default',
    'AdsPower': 'Library/Application Support/adspower_global/Cache/Cache_Data',
    '网易云在线播放': 'Library/Application Support/com.netease.163music/Caches/online_play_cache',
}
DAY = r'([0-9]{4}-[0-9]{2}-[0-9]{2})(?:-[a-zA-Z0-9_-]+)?'
REVIEW_PREFIX = r'(?:daily-review|review(?:-(?:flows|theme-members|sector-charts|theme-charts|visuals))?)-'
EXT = {'.json', '.md', '.txt', '.html', '.csv', '.log', '.png', '.pkl'}
MIN_FILE = 64 * 1024
MAX_FILE = 256 * MIB


class Match(NamedTuple):
    source: str
    archive: str
    digest: str
    allocated: int
    state: str


def _files(folder, *, review=False):
    if folder.resolve(strict=True) != folder or not folder.is_dir():
        raise ValueError('巡检路径不可用或含链接')
    with os.scandir(folder) as stream:
        for entry in stream:
            if review and (entry.name.startswith('.') or 'backtest' in entry.name.lower()
                           or '回测' in entry.name or not entry.name.isprintable()):
                continue
            s = entry.stat(follow_symlinks=False)
            if stat.S_ISDIR(s.st_mode):
                yield from _files(Path(entry.path), review=review)
            elif stat.S_ISREG(s.st_mode) and s.st_nlink == 1:
                yield Path(entry.path), s


def _dated(root, temporary, cutoff):
    base = root / ('tmp' if temporary else 'data/reports/review-evidence')
    if base.resolve(strict=True) != base:
        raise ValueError('复盘根目录含链接')
    pattern = (REVIEW_PREFIX if temporary else '') + DAY
    for folder in sorted(base.iterdir()):
        m = re.fullmatch(pattern, folder.name)
        if (not m or 'backtest' in folder.name.lower() or folder.is_symlink() or not folder.is_dir()):
            continue
        try:
            d = date.fromisoformat(m[1])
        except ValueError:
            continue
        if d > cutoff.date():
            continue
        for p, s in _files(folder, review=True):
            if (p.suffix.lower() in EXT and MIN_FILE <= s.st_size <= MAX_FILE
                    and s.st_mtime <= cutoff.timestamp() and s.st_uid == os.getuid()
                    and not getattr(s, 'st_flags', 0) & ~getattr(stat, 'UF_COMPRESSED', 0x20)):
                yield d, p, s


def _hash(p, expected):
    def identity(s):
        return s.st_dev, s.st_ino, s.st_size, s.st_mtime_ns, s.st_ctime_ns, s.st_nlink
    flags = os.O_RDONLY | os.O_NONBLOCK | getattr(os, 'O_NOFOLLOW_ANY', os.O_NOFOLLOW)
    if p.resolve(strict=True) != p:
        raise ValueError('复盘文件路径已变更')
    with os.fdopen(os.open(p, flags), 'rb') as stream:
        before = identity(expected)
        if identity(os.fstat(stream.fileno())) != before:
            raise ValueError('复盘文件身份已变更')
        digest = hashlib.file_digest(stream, 'sha256').hexdigest()
        if identity(os.fstat(stream.fileno())) != before or identity(p.lstat()) != before:
            raise ValueError('校验中复盘文件发生变化')
    return digest


def duplicates(root, now):
    """仅将满 30 天的复盘工作文件与同样满 30 天的本地复盘证据比对。"""
    cutoff = now - timedelta(days=30)
    candidates = list(_dated(root, True, cutoff))
    sizes = {s.st_size for _, _, s in candidates}
    by_hash = defaultdict(list)
    for day, path, s in _dated(root, False, cutoff):
        if s.st_size in sizes:
            by_hash[_hash(path, s)].append((day, path))
    rows = []
    for day, p, s in candidates:
        digest = _hash(p, s)
        matches = by_hash.get(digest)
        if not matches:
            continue
        archive = ''
        if len(matches) > 1:
            state = '多处匹配，保留'
        elif matches[0][0] != day:
            state = '日期不符，保留'
        else:
            archive = str(matches[0][1].relative_to(root))
            state = '同日唯一匹配，待复核'
        rows.append(Match(str(p.relative_to(root)), archive, digest, s.st_blocks * 512, state))
    return sorted(rows)


def measure(root, current, free):
    metrics = {'磁盘可用': free, '巡检目录': sum(current.values()), '交易主日志': None}
    log = root / 'scripts/trade_system.log'
    try:
        s = log.lstat()
        if stat.S_ISREG(s.st_mode) and log.resolve(strict=True) == log:
            metrics['交易主日志'] = s.st_blocks * 512
    except OSError:
        pass
    for key, rel in CACHES.items():
        folder = root.parent / rel
        metrics[key] = None
        try:
            if folder.is_dir() and folder.resolve(strict=True) == folder:
                metrics[key] = sum(s.st_blocks * 512 for _, s in _files(folder))
        except (OSError, ValueError, RuntimeError):
            # 运行中缓存可能变化或不可读，不把部分统计当成确定容量。
            continue
    return metrics


def history(work):
    path = work / 'weeks.tsv'
    if not os.path.lexists(path):
        return {}
    if path.is_symlink() or not path.is_file() or path.stat().st_size > MIB:
        raise ValueError('周记录文件异常')
    data = {}
    try:
        with path.open(encoding='utf-8', newline='') as f:
            for day, key, value in csv.reader(f, delimiter='\t', strict=True):
                monday = date.fromisoformat(day)
                if (monday.weekday() != 0 or key not in ('巡检目录', '磁盘可用', '交易主日志', *CACHES)
                        or key in data.setdefault(monday, {})
                        or (value and (not re.fullmatch('[0-9]{1,20}', value) or int(value) >= 2**64))):
                    raise ValueError('周记录内容异常')
                data[monday][key] = int(value) if value else None
    except csv.Error as exc:
        raise ValueError('周记录格式异常') from exc
    if not data or any('磁盘可用' not in row or '巡检目录' not in row for row in data.values()):
        raise ValueError('周记录不完整')
    return data


def update_weeks(previous, now, metrics):
    monday = now.date() - timedelta(days=now.weekday())
    if previous and max(previous) > monday:
        raise ValueError('当前时间早于巡检记录')
    weeks = {d: row for d, row in previous.items() if d >= monday - timedelta(weeks=4)}
    weeks[monday] = metrics
    return weeks


def growth(weeks, item, n):
    day = max(weeks)
    values = [weeks.get(day - timedelta(weeks=i), {}).get(item) for i in range(n+1)]
    return None if None in values else values[0] - values[-1]


def render(weeks):
    lines = ['', '## 容量趋势（MiB）', '', '每周取上海时间最后一次巡检。缺周、缺值不跨越，应用缓存单列。', '',
             '| 指标 | 当前 | 较上周 | 较四周前 |', '|---|---:|---:|---:|']
    warnings = []
    for key, value in weeks[max(weeks)].items():
        week, month = growth(weeks, key, 1), growth(weeks, key, 4)
        size = '未核验' if value is None else f'{value/MIB:.1f}'
        deltas = ['未计算' if v is None else f'{v/MIB:+.1f}' for v in (week, month)]
        lines.append(f'| {key} | {size} | {deltas[0]} | {deltas[1]} |')
        if key in CACHES and week is not None and week >= GIB:
            warnings.append(f'{key} 缓存本周新增至少 1 GiB')
        if key == '巡检目录' and month is not None and month >= 5 * GIB:
            warnings.append('巡检目录连续四周净增至少 5 GiB')
        if key == '交易主日志' and value is not None and value >= 256 * MIB:
            warnings.append('交易主日志达到 256 MiB，请复核写入进程，巡检不截断日志')
    return lines, warnings


def prepare(root, work, now, current, free, stamp):
    weeks = update_weeks(history(work), now, measure(root, current, free))
    lines, warnings = render(weeks)
    if not all((root / name).is_dir() for name in ('tmp', 'data/reports/review-evidence')):
        return weeks, lines + ['', '复盘目录未核验，副本数未计算。'], warnings
    rows = duplicates(root, now)
    unique = [r for r in rows if r.archive]
    filename = stamp + '-duplicates.tsv'
    with (work / filename).open('x', encoding='utf-8', newline='') as stream:
        writer = csv.writer(stream, delimiter='\t', lineterminator='\n')
        writer.writerow(Match._fields)
        writer.writerows(rows)
    lines += ['', '## 复盘临时副本', '',
              f'满 30 天的复盘临时文件中，{len(rows)} 份与本机复盘证据内容一致。'
              f'其中同日唯一匹配 {len(unique)} 份，占用 {sum(r.allocated for r in unique)/MIB:.1f} MiB。',
              f'[本次复核清单]({filename})。仅供核对，尚需检查归档验收、业务引用和占用，不自动删除。']
    return weeks, lines, warnings


def save(work, weeks, stamp):
    tmp = work / (stamp + '-weeks.tmp')
    with tmp.open('x', encoding='utf-8', newline='') as stream:
        writer = csv.writer(stream, delimiter='\t', lineterminator='\n')
        for monday, row in sorted(weeks.items()):
            for key, value in row.items():
                writer.writerow((monday, key, value))
    tmp.replace(work / 'weeks.tsv')
