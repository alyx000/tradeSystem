"""核验 09:40 首次突破近 60 个交易日最大放量阴线。"""
from __future__ import annotations

import argparse
import io
import pickle
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta
from decimal import Decimal
import json
from pathlib import Path
import sqlite3
import sys
from threading import local

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from dotenv import load_dotenv
from pushers.dingtalk_pusher import DingTalkPusher
from services.board_break_intraday.data import EvidenceError, MarketSource, TZ, calendar
from services.board_break_intraday.store import encode, lock, sha
from services.intraday_summary.state import atomic_write_text
from services.selection_risk import SelectionRisk
from tools.tgb_wide_range_archive import archived_day, checked_bytes, read_receipt

ROOT = Path(__file__).resolve().parents[2]
REPORTS = ROOT / 'data/reports'
DESTINATION = REPORTS / 'opening-large-bearish'
CUTOFF = '09:40'
MIN_MARKET_ROWS = 4000
MINUTE_SOURCES = local()


def archived_frame(folder, name, manifest):
    path = folder / name
    if sha(path.read_bytes()) != manifest.get(name):
        raise EvidenceError(f'{path.parent.name} {name} 哈希不符')
    return pd.DataFrame(pd.read_pickle(path))


def historical_limits(days):
    archives = REPORTS / 'volume-buildup/runs'
    frames, missing = [], []
    for day in days:
        name = f'limits-{day}.pkl'
        for path in sorted(archives.glob(f'*/{name}'), reverse=True):
            if path.parent.name > days[-1]:
                continue
            try:
                report = json.loads((path.parent / 'report.json').read_bytes())
                hashes = {Path(key).name: value for key, value in report['source_sha256'].items()}
                frame = archived_frame(path.parent, name, hashes)
                if not frame.ts_code.is_unique or not frame.trade_date.astype(str).eq(day.replace('-', '')).all():
                    continue
            except (OSError, ValueError, KeyError, AttributeError):
                continue
            frames.append(frame[['ts_code', 'up_limit']].assign(trade_date=day))
            break
        else:
            missing.append(day)
    if not frames:
        raise EvidenceError('历史实际涨停价归档缺失')
    return pd.concat(frames), missing


def opening_snapshot(day, cutoff):
    matches = []
    for path in (REPORTS / 'intraday-events' / day).glob('*/receipt.json'):
        try:
            receipt = json.loads(path.read_bytes())
            stamp = datetime.fromisoformat(receipt['captured_at'])
            if receipt['trade_date'] == day and cutoff.replace(minute=30) <= stamp <= cutoff:
                matches.append((stamp, path, receipt['sha256']))
        except (ValueError, OSError, TypeError, KeyError):
            continue
    for _, path, digest in sorted(matches, reverse=True):
        body = (path.parent / 'report.json').read_bytes()
        if sha(body) == digest:
            snapshot = json.loads(body)
            if snapshot.get('trade_date') == day and snapshot['snapshot']['valid'] >= MIN_MARKET_ROWS:
                return snapshot
    raise EvidenceError('缺少 09:40 前已核验的全市场开盘快照')


def find_anchors(daily, limits, days):
    daily = daily.sort_values(['ts_code', 'trade_date']).merge(
        limits, on=['ts_code', 'trade_date'], how='left', validate='one_to_one')
    open_ticks = daily.open.mul(100).round()
    close_ticks = daily.close.mul(100).round()
    daily['body'] = (open_ticks - close_ticks) / open_ticks.where(open_ticks.gt(0))
    daily['mean_volume'] = daily.groupby('ts_code').vol.transform(
        lambda volume: volume.shift().rolling(5).mean())
    # 原始收盘价和实际涨停价按分核验，前 1–3 日按交易日历连接。
    daily['limit_hit'] = daily.close.round(2).eq(daily.up_limit.round(2))
    lookups = daily.set_index(['ts_code', 'trade_date'])[['limit_hit', 'up_limit', 'close']]
    candidates = daily.loc[daily.trade_date.isin(days[3:]) & daily.body.ge(.05)
                           & (daily.vol.gt(daily.mean_volume) | daily.mean_volume.isna())].copy()
    proven = np.zeros(len(candidates), dtype=bool)
    uncertain = np.zeros(len(candidates), dtype=bool)
    for lag in (1, 2, 3):
        earlier = candidates.trade_date.map(dict(zip(days[lag:], days[:-lag])))
        evidence = lookups.reindex(pd.MultiIndex.from_arrays([candidates.ts_code, earlier]))
        proven |= evidence.limit_hit.eq(True).to_numpy()
        uncertain |= (evidence.close.notna() & evidence.up_limit.isna()).to_numpy()
    candidates['verified'] = proven & candidates.mean_volume.notna().to_numpy()
    return (candidates.loc[proven | uncertain]
            .sort_values(['ts_code', 'body', 'trade_date'], ascending=[True, False, False])
            .drop_duplicates('ts_code')), daily


def market_archive(day, days):
    """仅核对上个开放日及开市前夜，两批均须指向同一行情日。"""
    previous = days[-1]
    runs = REPORTS / 'tgb-wide-range/runs'
    eve = (date.fromisoformat(day) - timedelta(days=1)).isoformat()
    errors = []
    for run in dict.fromkeys((previous, eve)):
        state, actual, path, _ = archived_day(runs, run, previous, int(run == previous), int(run == eve))
        if state not in ('collected', 'eve_verified', 'reused') or actual != previous:
            errors.append(f'{run} 回执未通过（{state}）')
            continue
        folder = runs / path
        try:
            if not folder.resolve().is_relative_to(runs.resolve() / run):
                raise EvidenceError('归档目录不符')
            receipt = read_receipt(folder)
            verified = datetime.fromisoformat(receipt['verified_at'])
            if (receipt['market_date'] != previous or receipt['run_date'] != run
                    or verified.tzinfo is None or verified.astimezone(TZ).date().isoformat() != run
                    or receipt['history_calendar_complete'] != 'true'):
                raise EvidenceError('核验时间或历史日历不符')
            hashes = {}

            def frame(name):
                raw = checked_bytes(folder, name)
                hashes[name] = sha(raw)
                return pd.DataFrame(pd.read_pickle(io.BytesIO(raw)))

            daily = frame('daily.pkl')
            basic = frame('basic.pkl')
            st = frame('stock_st.pkl')
            count = int(receipt['market_rows'])
            counts = daily.groupby('trade_date').ts_code.nunique()
            if (not {'open', 'high', 'close', 'vol', 'adj_factor'} <= set(daily)
                    or daily.trade_date.max() != previous or counts.get(previous) != count
                    or daily.duplicated(['ts_code', 'trade_date']).any()):
                raise EvidenceError('日线日期、行数或唯一性不符')
            if any(counts.get(d, 0) < MIN_MARKET_ROWS for d in days):
                raise EvidenceError('前 63 个开放日日线覆盖不足')
            if (len(basic) < MIN_MARKET_ROWS or not basic.ts_code.is_unique or 'list_date' not in basic
                    or st.empty or not st.ts_code.is_unique
                    or not st.trade_date.astype(str).eq(previous.replace('-', '')).all()):
                raise EvidenceError('证券资料或风险警示名单不符')
            audit = {key: receipt[key] for key in ('market_date', 'run_date', 'verified_at', 'status')}
            audit.update(archive=path, source_sha256=hashes, prior_errors=errors)
            return daily, basic, set(st.ts_code), audit
        except EvidenceError as exc:
            errors.append(f'{run} {exc}')
        except (OSError, ValueError, KeyError, TypeError, AttributeError, EOFError, pickle.UnpicklingError):
            errors.append(f'{run} 行情文件缺失或校验失败')
    raise EvidenceError(f'前一交易日 {previous} 行情归档不可用。' + '；'.join(errors))


def screen(day, dates, snapshot, cutoff, archive_audit=None):
    days = dates[-63:]
    previous = days[-1]
    daily, _, st, audit = market_archive(day, days)
    if archive_audit is not None:
        archive_audit.update(audit)
    daily = daily.loc[daily.trade_date.le(previous) & daily.trade_date.ge(dates[0])]
    limits, missing = historical_limits(days)
    anchors, daily = find_anchors(daily, limits, days)
    quotes = {row['code']: row for row in snapshot['snapshot']['raw_rows'] if row['quote_date'] == day}
    industries = snapshot['context']['sources']['industry']['mapping']
    ceilings = {}
    try:
        references = json.loads((REPORTS / 'limit-up-orderbook/references' / f'{day}.json').read_bytes())
        limit_stamp = datetime.fromisoformat(references['source']['requested_at'])
        if references['trade_date'] == day and limit_stamp <= cutoff:
            ceilings = references['ceilings']
    except (OSError, ValueError, KeyError, TypeError):
        pass
    history = {code: rows for code, rows in daily.groupby('ts_code', sort=False) if code in quotes}
    results = []
    for anchor in anchors.itertuples(index=False):
        code = anchor.ts_code
        if code not in quotes or code in st or any(flag in quotes[code]['name'] for flag in ('ST', '退')):
            continue
        quote = quotes[code]
        rows = history[code]
        last = rows.iloc[-1]
        later = rows.loc[rows.trade_date.gt(anchor.trade_date)]
        factor_ok = pd.notna(anchor.adj_factor) and pd.notna(last.adj_factor) and last.adj_factor > 0
        anchor_factor = Decimal(str(anchor.adj_factor)) if factor_ok else None
        basis = Decimal(str(last.adj_factor)) if factor_ok else None
        adjusted_upper = Decimal(str(anchor.open)) * anchor_factor if factor_ok else None
        upper = float(adjusted_upper / basis) if factor_ok else None
        high = float(Decimal(str(anchor.high)) * anchor_factor / basis) if factor_ok else None
        item = dict(code=code, name=quote['name'], industry=industries.get(code, {}).get('sw_l2'),
                    anchor=anchor.trade_date, upper=upper, high=high,
                    body=float(anchor.body), opening=quote.get('open'), status='anchor_unknown')
        if (anchor.verified and upper is not None and last.trade_date == previous
                and last.close == quote.get('pre_close') and later.adj_factor.notna().all()):
            adjusted = [(row.trade_date, Decimal(str(row.close)) * Decimal(str(row.adj_factor)))
                        for row in later.itertuples(index=False)]
            first_crossed = next((day for day, close in adjusted if close > adjusted_upper), None)
            if adjusted:
                highest_day, highest_close = max(adjusted, key=lambda entry: entry[1])
                item.update(subsequent_highest_close=float(highest_close / basis),
                            subsequent_highest_close_date=highest_day)
            if later.empty:
                item['status'] = 'too_recent'
            elif first_crossed is not None:
                item.update(status='prior_breakout', first_close_above=first_crossed)
            elif code in ceilings and adjusted_upper >= Decimal(str(ceilings[code])) * basis:
                item['status'] = 'limit_block'
            else:
                item['status'] = 'minute_needed'
        results.append(item)
    return results, missing, len(quotes)


def collect_minute(day, item, mode):
    if mode == 'live' and datetime.now(TZ).strftime('%H:%M') >= '09:46':
        return {**item, 'status': 'minute_missing'}
    try:
        if not hasattr(MINUTE_SOURCES, 'source'):
            MINUTE_SOURCES.source = MarketSource(require_primary=False)
        result = MINUTE_SOURCES.source.minutes(item['code'], day, CUTOFF, mode,
                                               keep_partial=True, realtime_diagnostic=True)
    except EvidenceError as exc:
        result = getattr(exc, 'partial_minutes', None)
        if not result:
            return {**item, 'status': 'minute_missing'}
    bar = next((row for row in result['rows'] if row['time'] == f'{day} {CUTOFF}:00'), None)
    if bar is None:
        return {**item, 'status': 'minute_missing'}
    if bar['vol'] <= 0:
        return {**item, 'status': 'no_trade', 'minute': bar, 'source': result['source']}
    return {**item, 'status': 'hit' if bar['close'] > item['upper'] else 'below',
            'minute': bar, 'source': result['source']}


def replay(day, cutoff, dates, mode):
    snapshot = opening_snapshot(day, cutoff)
    archive = {}
    results, missing_days, universe = screen(day, dates, snapshot, cutoff, archive)
    risk = SelectionRisk(day, CUTOFF)
    results = risk.keep(results)
    pending = [item for item in results if item['status'] == 'minute_needed']
    with ThreadPoolExecutor(max_workers=6) as pool:
        minutes = {row['code']: row for row in pool.map(lambda item: collect_minute(day, item, mode), pending)}
    return dict(universe=universe, missing_limit_days=missing_days, selection_risk=risk.audit,
                market_archive=archive,
                items=[minutes.get(item['code'], item) for item in results])


def markdown(day, result):
    title = f'开盘十分钟过大阴 · {day}'
    if 'error' in result:
        return title, f'### {title}\n\n09:40 扫描缺口：{result["error"]}'
    counts = Counter(item['status'] for item in result['items'])
    available = counts['hit'] + counts['below']
    wanted = available + counts['minute_missing'] + counts['no_trade']
    body = [f'### {title}',
            f'**待查分钟 {wanted} 只｜已核验 09:40 成交价 {available} 只｜确认命中 {counts["hit"]} 只**',
            f'开盘行情覆盖 {result["universe"]} 只。分钟待核 {counts["minute_missing"]} 只，'
            f'该分钟无成交 {counts["no_trade"]} 只，历史锚点待核 {counts["anchor_unknown"]} 只，'
            f'历史涨停价缺 {len(result["missing_limit_days"])} 日。']
    archive = result.get('market_archive')
    if archive and archive['run_date'] != archive['market_date']:
        body.append(f'{archive["market_date"]} 行情采用 {archive["run_date"]} 核验的前夜归档。')
    for row in result['items']:
        if row['status'] != 'hit':
            continue
        price = row['minute']['close']
        move = ('开盘待核' if not row['opening'] else
                '跳空越过' if row['opening'] > row['upper'] else '盘中越过')
        extent = '过整根' if price > row['high'] else '过实体'
        body.append(f'- **{row["name"]} {row["code"]}**｜{row["industry"] or "行业待核"}｜'
                    f'{row["anchor"]} 阴线跌 {row["body"]:.2%}｜上沿 {row["upper"]:.2f}，最高 {row["high"]:.2f}｜'
                    f'09:40 {price:.2f}（超上沿 {price / row["upper"] - 1:.2%}）｜{move}、{extent}')
    return title, '\n\n'.join(body)


def send(day, input_by, result, title, body):
    folder = DESTINATION / day
    receipt_path = folder / 'delivery.json'
    with lock(DESTINATION, day):
        if receipt_path.exists():
            return 0 if json.loads(receipt_path.read_bytes())['status'] == 'sent' else 1
        result.update(date=day, input_by=input_by, cutoff=CUTOFF)
        atomic_write_text(folder / 'report.json', encode(result).decode())
        atomic_write_text(folder / 'report.md', body)
        pusher = DingTalkPusher({})
        if not pusher.initialize():
            return 1
        receipt = dict(status='sending', date=day, input_by=input_by, sha256=sha(body.encode()))
        atomic_write_text(receipt_path, encode(receipt).decode())
        receipt['status'] = 'sent' if pusher.send_markdown(title, body) else 'unconfirmed'
        atomic_write_text(receipt_path, encode(receipt).decode())
        print(f'钉钉 {receipt["status"]}')
        return int(receipt['status'] != 'sent')


def lookback_dates(schedule, day):
    days = schedule['dates']
    dates = sorted(d for d, opened in days.items() if d < day and opened == 1)[-80:]
    if len(dates) < 65:
        raise EvidenceError('历史开放日不足 65 日')
    start = date.fromisoformat(dates[-65])
    end = date.fromisoformat(day)
    if any(days.get((start + timedelta(days=i)).isoformat()) not in (0, 1)
           for i in range((end - start).days)):
        raise EvidenceError('历史回看窗口的交易日历不连续')
    return dates


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--date', type=date.fromisoformat)
    parser.add_argument('--push', action='store_true')
    parser.add_argument('--input-by', required=True)
    args = parser.parse_args()
    now = datetime.now(TZ)
    day = (args.date or now.date()).isoformat()
    cutoff = datetime.fromisoformat(f'{day}T{CUTOFF}:00').replace(tzinfo=TZ)
    if args.push and not 0 <= (now - cutoff).total_seconds() < 360:
        parser.error('钉钉仅用于当日 09:40 至 09:46 前启动的正式扫描')
    load_dotenv(ROOT / 'scripts/.env')
    try:
        with sqlite3.connect(f'file:{ROOT / "data/trade.db"}?mode=ro', uri=True) as db:
            schedule = calendar(db, day)
        if not schedule['is_open']:
            return 0
        dates = lookback_dates(schedule, day)
        result = replay(day, cutoff, dates, 'live' if args.push else 'historical')
    except EvidenceError as exc:
        result = {'status': 'source_failed', 'error': str(exc)}
    except (OSError, ValueError, KeyError, AttributeError, sqlite3.Error) as exc:
        result = {'error': f'本地行情归档无法通过核验（{type(exc).__name__}）'}
    title, body = markdown(day, result)
    print(body, flush=True)
    return send(day, args.input_by, result, title, body) if args.push else int('error' in result)


if __name__ == '__main__':
    raise SystemExit(main())
