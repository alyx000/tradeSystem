"""扩展冷归档清单。只识别日期、相对路径和已知文件名，绝不反序列化 pickle。"""
from __future__ import annotations

import os
import re
import stat
from datetime import date
from pathlib import Path

BASES = {
    'review-evidence': 'data/reports/review-evidence',
    'research-digest': 'data/runs/research-digest',
    'macro-flash': 'data/runs/macro-flash',
    'tradenote-prewrite': 'tmp/tradenote-prewrite',
    'wide-cache': 'data/reports/tgb-wide-range/runs',
    'volume-cache': 'data/reports/volume-buildup/runs',
}
DATE = r'[0-9]{4}-[0-9]{2}-[0-9]{2}'
MIN_SIZE = 128 * 1024
SNAPSHOT = r'(?:write-(?:db-)?(?:before|after)(?:-business)?|business-(?:before|after))\.json'
CACHE = {
    'wide-cache': rf'(?:basic|screened|(?:market|quote-raw|factor-raw)-{DATE})\.pkl',
    'volume-cache': rf'(?:candidate-evidence|industries|universe|limits-{DATE})\.pkl',
}
UNRECEIPTED = frozenset({'review-evidence', 'research-digest', 'tradenote-prewrite'})


def _allowed(kind, path, folder):
    if kind == 'review-evidence':
        return path.suffix in {'.json', '.pkl', '.html', '.md', '.csv', '.txt'}
    if kind == 'research-digest':
        return path.suffix in {'.json', '.md', '.txt'}
    if kind == 'macro-flash':
        return path.name in {'flash_raw.json', 'digest.md'}
    if kind == 'tradenote-prewrite':
        return bool(re.fullmatch(SNAPSHOT, path.name))
    if kind == 'volume-cache' and path.parent != folder:
        return path.name in {'market.pkl', 'factors.pkl'}
    return bool(re.fullmatch(CACHE[kind], path.name))


def _descend(kind, name, level):
    if kind == 'review-evidence':
        return level < 3
    if kind == 'wide-cache':
        return level == 0 and re.fullmatch(r'retry-[0-9]{6}|repaired', name)
    return kind == 'volume-cache' and level == 0 and name == 'cache'


def _entries(folder):
    if folder.resolve(strict=True) != folder:
        raise ValueError('冷归档目录含链接')
    for path in sorted(folder.iterdir()):
        name = path.name
        if name.startswith('.') or 'backtest' in name.lower() or '回测' in name or not name.isprintable():
            continue
        s = path.lstat()
        if stat.S_ISLNK(s.st_mode):
            raise ValueError(f'冷归档存在链接 {path.name}')
        yield path, s


def _inside(folder, kind, level, first):
    for p, s in _entries(folder):
        if stat.S_ISDIR(s.st_mode):
            if _descend(kind, p.name, level):
                yield from _inside(p, kind, level + 1, first)
        elif stat.S_ISREG(s.st_mode) and s.st_size >= MIN_SIZE and _allowed(kind, p, first):
            yield p


def candidates(root: Path, kind: str):
    base = root / BASES[kind]
    if not os.path.lexists(base):
        return
    for p, s in _entries(base):
        if kind == 'tradenote-prewrite' and stat.S_ISREG(s.st_mode):
            if s.st_size >= MIN_SIZE and re.fullmatch(rf'{DATE}-{SNAPSHOT}', p.name):
                yield date.fromisoformat(p.name[:10]).isoformat(), p
            continue
        suffix = r'(?:-[a-zA-Z0-9_-]+)?' if kind in {'tradenote-prewrite', 'review-evidence'} else ''
        if not stat.S_ISDIR(s.st_mode) or not re.fullmatch(DATE + suffix, p.name):
            continue
        day = date.fromisoformat(p.name[:10]).isoformat()
        # 最早一批只有报告，没有运行收据。保留该批原始文件。
        if kind == 'volume-cache' and day <= '2026-09-28':
            continue
        for path in _inside(p, kind, 0, p):
            yield day, path
