"""按事实日回补跌停与连续跌停两个块。价格来源文件为当日五项接口的原始行。"""
from __future__ import annotations

import argparse
from contextlib import closing
from datetime import date, datetime
import hashlib
import json
from pathlib import Path
import sys
from zoneinfo import ZoneInfo

import yaml

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT/'scripts'))

from analyzers import consecutive_limit_down, verified_limit_down
from collectors.market import MarketCollector
from db.connection import get_connection
from services.low_price_effect_history import _atomic_text
from utils.post_archive import archive_lock


def repair(day, *, input_by, load, daily_dir, db_path, receipts_dir, dry_run=False):
    if not input_by.strip() or date.fromisoformat(day).isoformat() != day:
        raise ValueError('日期或请求者无效')
    source = load(day)
    block = consecutive_limit_down.collect(day, limit_down=source, daily_dir=daily_dir,
                                          db_path=db_path, history_loader=load)
    if block['status'] != 'complete':
        raise ValueError(f"无法完整核验，保留原归档：{block['gaps']}")
    patch = dict(limit_down=source)
    MarketCollector._apply_limit_down_structure(patch, block)
    summary = dict(date=day, input_by=input_by, count_ex_st=source['count_ex_st'],
                   daily_count=source['count'], consecutive_ex_st=block['count'],
                   consecutive_st=block['st_verified_count'])
    if dry_run:
        return dict(summary, status='preview')
    path = Path(daily_dir)/day/'post-market.yaml'
    with archive_lock(path), closing(get_connection(db_path)) as conn:
        conn.execute('BEGIN IMMEDIATE')
        original = path.read_bytes()
        env = yaml.load(original, Loader=yaml.CSafeLoader)
        row = conn.execute('SELECT raw_data,limit_down_count FROM daily_market WHERE date=?', (day,)).fetchone()
        if row is None:
            raise ValueError('缺数据库原记录')
        db_env = json.loads(row['raw_data'])
        for payload in (env, db_env):
            if payload.get('date') != day or not isinstance(payload.get('raw_data'), dict):
                raise ValueError('既有归档错日或结构错误')
        if (all(all(e['raw_data'].get(k) == v for k,v in patch.items()) for e in (env, db_env))
                and row['limit_down_count'] == source['count_ex_st']):
            return dict(summary, status='already_current')
        stamp = datetime.now(ZoneInfo('Asia/Shanghai')).strftime('%Y%m%dT%H%M%S%f')
        run = Path(receipts_dir)/day/stamp
        run.mkdir(parents=True, exist_ok=False)
        _atomic_text(run/'before.yaml', original.decode())
        _atomic_text(run/'before-db.json', json.dumps(dict(row), ensure_ascii=False))
        env['raw_data'].update(patch)
        db_env['raw_data'].update(patch)
        content = yaml.dump(env, Dumper=yaml.CSafeDumper, allow_unicode=True, sort_keys=False)
        receipt = dict(summary, backup=str(run), before_sha256=hashlib.sha256(original).hexdigest(),
                       after_sha256=hashlib.sha256(content.encode()).hexdigest())
        _atomic_text(run/'receipt.json', json.dumps(dict(receipt, status='prepared'), ensure_ascii=False))
        conn.execute('UPDATE daily_market SET raw_data=?,limit_down_count=? WHERE date=?',
                     (json.dumps(db_env, ensure_ascii=False, allow_nan=False), source['count_ex_st'], day))
        if path.read_bytes() != original:
            raise ValueError('盘后归档有并发更新，请重新执行')
        _atomic_text(path, content)
        try:
            conn.commit()
        except Exception:
            if path.read_bytes() == content.encode():
                _atomic_text(path, original.decode())
            raise
        receipt['status'] = 'persisted'
        _atomic_text(run/'receipt.json', json.dumps(receipt, ensure_ascii=False, indent=2))
        return receipt


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--date', required=True)
    parser.add_argument('--input-by', required=True)
    parser.add_argument('--facts-dir', type=Path, required=True)
    parser.add_argument('--dry-run', action='store_true')
    args = parser.parse_args()

    def load(day):
        with (args.facts_dir/f'{day}.json').open(encoding='utf-8') as handle:
            data = json.load(handle)
        if data['trade_date'] != day:
            raise ValueError('原始行情包日期错位')
        return verified_limit_down.verified_list(day, **data['inputs'])

    result = repair(args.date, input_by=args.input_by, load=load, daily_dir=ROOT/'daily',
                    db_path=ROOT/'data/trade.db', receipts_dir=ROOT/'data/reports/limit-down-repair',
                    dry_run=args.dry_run)
    print(json.dumps(result, ensure_ascii=False))


if __name__ == '__main__':
    main()
