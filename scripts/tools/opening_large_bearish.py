"""核验 09:40 首次突破近 60 个交易日最大放量阴线。"""
from __future__ import annotations

import argparse
import io
import json
import pickle
import sqlite3
import sys
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from contextlib import nullcontext
from datetime import date, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from threading import local

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from dotenv import load_dotenv
from pushers.dingtalk_pusher import DingTalkPusher
from services.selection_risk import SelectionRisk
from services import shape_review
from services.board_break_intraday.data import (
    TZ,
    EvidenceError,
    MarketSource,
    calendar,
    expected_minutes,
)
from services.board_break_intraday.store import encode, lock, sha
from services.intraday_summary.state import atomic_write_text
from tools.tgb_wide_range_archive import archived_day, checked_bytes, read_receipt
from utils.network_env import without_standard_http_proxy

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


def historical_suspensions(days):
    """各日只用截至昨日最近一次收录该日的原件。损坏或半日停牌不能解释缺行。"""
    sources = {}
    for as_of in reversed(days):
        folder = REPORTS / 'volume-buildup/runs' / as_of
        try:
            report = json.loads((folder / 'report.json').read_bytes())
            if report['date'] != as_of:
                continue
            hashes = {Path(k).name: v for k, v in report['source_sha256'].items()}
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            continue
        for day in days:
            if day <= as_of and f'suspensions-{day}.pkl' in hashes:
                sources.setdefault(day, (folder, hashes))
        if len(sources) == len(days):
            break
    proven = set()
    for day, (folder, hashes) in sources.items():
        name = f'suspensions-{day}.pkl'
        try:
            rows = archived_frame(folder, name, hashes)
            if not rows.empty and rows.ts_code.is_unique:
                proven.update((r.ts_code, day) for r in rows.itertuples(index=False)
                              if r.ts_code == r.code and str(r.trade_date) == day.replace('-', '')
                              and r.suspend_type == 'S' and r.suspend_timing in (None, ''))
        except (OSError, ValueError, KeyError, AttributeError, TypeError):
            continue
    return proven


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
    for stamp, path, digest in sorted(matches, reverse=True):
        body = (path.parent / 'report.json').read_bytes()
        if sha(body) == digest:
            snapshot = json.loads(body)
            snap = snapshot['snapshot']
            if (snapshot.get('trade_date') == snap.get('trade_date') == day
                    and datetime.fromisoformat(snap['captured_at']) == stamp and snap['valid'] >= MIN_MARKET_ROWS):
                return snapshot
    raise EvidenceError('缺少 09:40 前已核验的全市场开盘快照')


def find_anchors(daily, limits, days, *, suspended=frozenset(), listings=None):
    daily = daily.sort_values(['ts_code', 'trade_date']).merge(
        limits, on=['ts_code', 'trade_date'], how='left', validate='one_to_one')
    open_ticks = daily.open.mul(100).round()
    close_ticks = daily.close.mul(100).round()
    daily['body'] = (open_ticks - close_ticks) / open_ticks.where(open_ticks.gt(0))
    valid_volume = daily.vol.where(np.isfinite(daily.vol) & daily.vol.gt(0))
    daily['mean_volume'] = valid_volume.groupby(daily.ts_code).transform(
        lambda volume: volume.shift().rolling(5).mean())
    daily['volume_ratio'] = valid_volume / daily.mean_volume
    # 原始收盘价和实际涨停价按分核验，前 1–3 日按交易日历连接。
    daily['up_limit'] = daily.up_limit.where(np.isfinite(daily.up_limit) & daily.up_limit.gt(0))
    daily['limit_hit'] = daily.close.round(2).eq(daily.up_limit.round(2))
    lookups = daily.set_index(['ts_code', 'trade_date'])[['limit_hit', 'up_limit', 'close']]
    candidates = daily.loc[daily.trade_date.isin(days[-60:]) & daily.body.ge(.05)
                           & (daily.volume_ratio.gt(1) | daily.volume_ratio.isna())].copy()
    # 上市前日期没有涨停或成交。上市未满五个前序开放日，无法形成五日量能基准。
    if listings:
        listed = pd.to_datetime(candidates.ts_code.map(listings))
        fifth = pd.to_datetime(candidates.trade_date.map(dict(zip(days[5:], days[:-5]))))
        candidates = candidates.loc[listed.isna() | fifth.isna() | listed.le(fifth)].copy()
    proven = np.zeros(len(candidates), dtype=bool)
    uncertain = np.zeros(len(candidates), dtype=bool)
    lag_found = np.zeros(len(candidates), dtype=int)
    for lag in (1, 2, 3):
        earlier = candidates.trade_date.map(dict(zip(days[lag:], days[:-lag])))
        index = pd.MultiIndex.from_arrays([candidates.ts_code, earlier])
        evidence = lookups.reindex(index)
        hit = evidence.limit_hit.eq(True).to_numpy()
        lag_found[hit & ~proven] = lag
        proven |= hit
        uncertain |= (evidence.close.isna() | evidence.up_limit.isna()).to_numpy() & ~index.isin(suspended)
    candidates['limit_lag'] = lag_found
    candidates['verified'] = proven & candidates.volume_ratio.notna().to_numpy()
    return (candidates.loc[proven | uncertain]
            .sort_values(['ts_code', 'body', 'trade_date'], ascending=[True, False, False])
            .drop_duplicates('ts_code')), daily


def history_gaps(daily, dates, codes, listings, suspended):
    """先查全部有效开盘股票，防止唯一的锚点或五日均量原件缺失而静默落选。"""
    fields = daily[['open', 'high', 'close', 'adj_factor', 'vol']]
    valid = (np.isfinite(fields) & fields.gt(0)).all(axis=1)
    valid &= daily.high.ge(daily.open) & daily.high.ge(daily.close)
    seen = daily.loc[valid].groupby('ts_code', sort=False).trade_date.agg(set).to_dict()
    gaps = {}
    for code in sorted(codes):
        listed = listings.get(code)
        start = '' if pd.isna(listed) else listed
        prior = 0
        observed = seen.get(code, set())
        for d in reversed(dates):
            if d < start:
                break
            if (code, d) in suspended:
                continue
            if d not in observed:
                gaps.setdefault(code, []).append(d)
            if d < dates[-60]:
                prior += 1
                if prior == 5:
                    break
    return {code: sorted(values) for code, values in gaps.items()}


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
    daily, basic, st, audit = market_archive(day, days)
    if archive_audit is not None:
        archive_audit.update(audit)
    daily = daily.loc[daily.trade_date.isin(dates)]
    limits, missing = historical_limits(days)
    suspended = historical_suspensions(dates)
    # 停牌日的零量占位不进入五日均量。有成交则两源冲突，不能解释为正常缺行。
    paused = pd.MultiIndex.from_frame(daily[['ts_code', 'trade_date']]).isin(suspended)
    matches = daily.loc[paused]
    traded = matches.vol.gt(0)
    if 'amount' in matches:
        traded |= matches.amount.gt(0)
    conflicts = set(zip(matches.ts_code[traded], matches.trade_date[traded]))
    suspended = suspended.difference(conflicts)
    daily = daily.loc[~paused]
    listed = pd.to_datetime(basic.list_date, format='%Y%m%d', errors='coerce').dt.strftime('%Y-%m-%d')
    listings = dict(zip(basic.ts_code, listed))
    # 昨日基本资料可能尚未收录今日上市股。只用截止前快照内的上市日期。
    for row in snapshot['context']['sources'].get('universe', {}).get('rows', []):
        if row.get('list_date') == day.replace('-', '') and pd.isna(listings.get(row['ts_code'])):
            listings[row['ts_code']] = day
    snap = snapshot['snapshot']
    quotes = {row['code']: row for row in snap['raw_rows']
              if row['quote_date'] == day and row['code'] in snap['stocks']}
    if len(quotes) != snap['valid'] or len({r['code'] for r in snap['raw_rows']}) != len(snap['raw_rows']):
        raise EvidenceError('开盘行情身份或有效数不符')
    industries = snapshot['context']['sources']['industry']['mapping']
    eligible = {code for code, q in quotes.items() if code not in st and not any(f in q['name'] for f in ('ST', '退'))}
    gaps = history_gaps(daily, dates, eligible, listings, suspended)
    results = []
    for code, absent in gaps.items():
        inconsistent = [d for d in absent if (code, d) in conflicts]
        results.append({
            'code': code, 'name': quotes[code]['name'], 'status': 'anchor_unknown',
            'missing_days': [d for d in absent if d not in inconsistent],
            'conflicting_suspensions': inconsistent,
            'gap_reason': '全天停牌与成交记录冲突' if inconsistent else '有效日线缺失或无效',
        })
    usable = daily.loc[daily.ts_code.isin(eligible.difference(gaps))]
    anchors, daily = find_anchors(usable, limits, dates[-65:], suspended=suspended, listings=listings)
    ceilings = {}
    try:
        references = json.loads((REPORTS / 'limit-up-orderbook/references' / f'{day}.json').read_bytes())
        limit_stamp = datetime.fromisoformat(references['source']['requested_at'])
        if references['trade_date'] == day and limit_stamp <= cutoff:
            ceilings = references['ceilings']
    except (OSError, ValueError, KeyError, TypeError):
        pass
    history = daily.groupby('ts_code', sort=False)
    for anchor in anchors.itertuples(index=False):
        code = anchor.ts_code
        quote = quotes[code]
        rows = history.get_group(code)
        last = rows.iloc[-1]
        later = rows.loc[rows.trade_date.gt(anchor.trade_date)]
        factor_ok = all(np.isfinite(x) and x > 0 for x in
                        (anchor.adj_factor, last.adj_factor, anchor.high, anchor.open, anchor.close))
        anchor_factor = Decimal(str(anchor.adj_factor)) if factor_ok else None
        basis = Decimal(str(last.adj_factor)) if factor_ok else None
        adjusted_upper = Decimal(str(anchor.open)) * anchor_factor if factor_ok else None
        upper = float(adjusted_upper / basis) if factor_ok else None
        high = float(Decimal(str(anchor.high)) * anchor_factor / basis) if factor_ok else None
        item = {
            'code': code, 'name': quote['name'], 'industry': industries.get(code, {}).get('sw_l2'),
            'anchor': anchor.trade_date, 'upper': upper, 'high': high,
            'body': float(anchor.body), 'opening': quote.get('open'), 'status': 'anchor_unknown',
        }
        if anchor.limit_lag:
            item.update(limit_lag=anchor.limit_lag, limit_date=days[days.index(anchor.trade_date) - anchor.limit_lag])
        if pd.notna(anchor.volume_ratio):
            item['volume_ratio'] = float(anchor.volume_ratio)
        if paused := [d for d in dates[-65:] if (code, d) in suspended]:
            item['suspended_days'] = paused
        series = later[['close', 'adj_factor']].to_numpy()
        if (anchor.verified and upper is not None and anchor.high >= anchor.open and last.trade_date == previous
                and last.close == quote.get('pre_close') and np.isfinite(series).all() and (series > 0).all()):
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
        elif not anchor.verified:
            item['gap_reason'] = '前序涨停或五日量能待核'
        else:
            item['gap_reason'] = '昨收、前收或复权口径不一致'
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
    expected = expected_minutes(day, CUTOFF)
    rows = [r for r in result['rows'] if r['time'] in expected]
    bars = {r['time']: r for r in rows}
    bar = bars.get(expected[-1])
    if bar is None or len(rows) != len(bars) or ('amount' in bar and (bar['amount'] > 0) != (bar['vol'] > 0)):
        return {**item, 'status': 'minute_missing'}
    if bar['vol'] <= 0:
        return {**item, 'status': 'no_trade', 'minute': bar, 'source': result['source']}
    upper = item['upper']
    hit = {**item, 'status': 'hit' if bar['close'] > upper else 'below',
           'minute': bar, 'source': result['source']}
    if hit['status'] == 'hit':
        hit['window_status'] = 'partial'
        if len(bars) == len(expected) and all(r['vol'] > 0 and r.get('amount', 0) > 0 for r in rows):
            above = [i for i, stamp in enumerate(expected) if bars[stamp]['close'] > upper]
            start = above[-1]
            while start and start - 1 in above:
                start -= 1
            volume = sum(r['vol'] for r in rows)
            hit.update(window_status='complete', first_above=expected[above[0]][11:16],
                       above_count=len(above), held_minutes=len(expected) - start,
                       minute_path=[[i, round(bars[t]['close'] / upper * 100, 8),
                                     round(bars[t]['vol'] / volume * 100, 4)]
                                    for i, t in enumerate(expected, 1)])
    return hit


def replay(day, cutoff, dates, mode):
    snapshot = opening_snapshot(day, cutoff)
    archive = {}
    results, missing_days, universe = screen(day, dates, snapshot, cutoff, archive)
    risk = SelectionRisk(day, CUTOFF)
    results = risk.keep(results)
    pending = [item for item in results if item['status'] == 'minute_needed']
    with ThreadPoolExecutor(max_workers=6) as pool:
        minutes = {row['code']: row for row in pool.map(lambda item: collect_minute(day, item, mode), pending)}
    items = [minutes.get(item['code'], item) for item in results]
    incomplete = missing_days or any(r['status'] in ('minute_missing', 'anchor_unknown')
                                     or r.get('window_status') == 'partial' for r in items)
    return {'mode': mode, 'market_archive': archive, 'selection_risk': risk.audit,
            'universe': universe, 'missing_limit_days': missing_days,
            'status': 'partial' if incomplete else 'complete', 'items': items}


def markdown(day, result):
    title = f'开盘十分钟过大阴 · {day}'
    if result.get('mode') == 'historical':
        title += ' · 历史回放'
    if 'error' in result:
        return title, f'### {title}\n\n09:40 扫描缺口：{result["error"]}'
    counts = Counter(item['status'] for item in result['items'])
    available = counts['hit'] + counts['below']
    wanted = available + counts['minute_missing'] + counts['no_trade']
    outcome = f'已核样本命中 {counts["hit"]} 只'
    if result.get('status') == 'partial' and not counts['hit']:
        outcome = '覆盖不全，不能确认无命中'
    body = [
        f'### {title}',
        f'**[事实] 待查分钟 {wanted} 只｜已核验 09:40 成交价 {available} 只｜{outcome}**',
        (f'开盘行情覆盖 {result["universe"]} 只。分钟待核 {counts["minute_missing"]} 只，'
         f'该分钟无成交 {counts["no_trade"]} 只，历史锚点待核 {counts["anchor_unknown"]} 只，'
         f'历史涨停价缺 {len(result["missing_limit_days"])} 日。'),
    ]
    archive = result.get('market_archive')
    if archive and archive['run_date'] != archive['market_date']:
        body.append(f'{archive["market_date"]} 行情采用 {archive["run_date"]} 核验的前夜归档。')
    if result.get('astra'):
        body.append(shape_review.summary(result))
    conflicts = [row['name'] for row in result['items'] if row.get('conflicting_suspensions')]
    if conflicts:
        body.append(f'全天停牌与实际成交冲突 {len(conflicts)} 只，留待核实。' + '、'.join(conflicts[:5]))
    for row in result['items']:
        if row['status'] != 'hit':
            continue
        price = row['minute']['close']
        move = ('开盘待核' if not row['opening'] else
                '跳空越过' if row['opening'] > row['upper'] else '盘中越过')
        extent = '过整根' if price > row['high'] else '过实体'
        path = (f'{row["first_above"]} 首次收过，线上 {row["above_count"]}/10，'
                f'末段连续 {row["held_minutes"]} 分钟' if row.get('window_status') == 'complete'
                else '十分钟路径待核')
        detail = (f'{row["limit_date"]} 涨停，阴线量为前五日均量 {row["volume_ratio"]:.2f} 倍｜'
                  if row.get('limit_date') and row.get('volume_ratio') else '')
        opinion = shape_review.label(row)
        body.append(f'- **{row["name"]} {row["code"]}**｜{row["industry"] or "行业待核"}｜'
                    f'{row["anchor"]} 阴线实体跌 {row["body"]:.2%}｜{detail}上沿 {row["upper"]:.2f}，最高 {row["high"]:.2f}｜'
                    f'09:40 {price:.2f}（超上沿 {price / row["upper"] - 1:.2%}）｜{move}、{extent}｜{path}'
                    + (f'  \n  {opinion}' if opinion else ''))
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
        receipt = {'status': 'sending', 'date': day, 'input_by': input_by, 'sha256': sha(body.encode())}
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


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--date', type=date.fromisoformat)
    output = parser.add_mutually_exclusive_group()
    output.add_argument('--push', action='store_true')
    output.add_argument('--save', action='store_true', help='仅保存到独立历史回放目录，不推送')
    parser.add_argument('--astra', action='store_true', help='手工回放时调用 GPT-6.3 Astra，正式扫描自动复核')
    parser.add_argument('--input-by', required=True, type=str.strip)
    args = parser.parse_args(argv)
    if not args.input_by:
        parser.error('请求者不能为空')
    now = datetime.now(TZ)
    day = (args.date or now.date()).isoformat()
    cutoff = datetime.fromisoformat(f'{day}T{CUTOFF}:00').replace(tzinfo=TZ)
    if args.push and not 0 <= (now - cutoff).total_seconds() < 360:
        parser.error('钉钉仅用于当日 09:40 至 09:46 前启动的正式扫描')
    if not args.push and now < cutoff:
        parser.error('尚未到达观察日 09:40')
    load_dotenv(ROOT / 'scripts/.env')
    # 防止同槽并发在发送锁之前重复请求模型。历史预览不创建任何文件。
    try:
        with lock(DESTINATION, day + '-scan') if args.push else nullcontext():
            receipt = DESTINATION / day / 'delivery.json'
            if args.push and receipt.exists():
                return int(json.loads(receipt.read_bytes())['status'] != 'sent')
            return _run(args, day, cutoff)
    except BlockingIOError:
        print('同日扫描正在进行，未重复请求。')
        return 1


def _run(args, day, cutoff):
    try:
        with sqlite3.connect(f'file:{ROOT / "data/trade.db"}?mode=ro', uri=True) as db:
            schedule = calendar(db, day)
        if not schedule['is_open']:
            return 0
        dates = lookback_dates(schedule, day)
        with without_standard_http_proxy():
            result = replay(day, cutoff, dates, 'live' if args.push else 'historical')
    except EvidenceError as exc:
        result = {'status': 'source_failed', 'error': str(exc)}
    except (OSError, ValueError, KeyError, TypeError, AttributeError, sqlite3.Error) as exc:
        result = {'status': 'source_failed', 'error': f'本地行情归档无法通过核验（{type(exc).__name__}）'}
    if (args.push or args.astra) and 'error' not in result:
        budget = min(45, 345 - (datetime.now(TZ) - cutoff).total_seconds()) if args.push else 120
        shape_review.review_batch({'opening': result}, budget=budget)
    title, body = markdown(day, result)
    print(body, flush=True)
    if args.save:
        result.update(date=day, mode='historical', input_by=args.input_by, cutoff=CUTOFF,
                      generated_at=datetime.now(TZ).isoformat(), markdown_sha256=sha(body.encode()))
        folder = DESTINATION / 'replay' / day / sha(encode(result))
        folder.mkdir(parents=True, exist_ok=False)
        atomic_write_text(folder / 'report.md', body)
        atomic_write_text(folder / 'report.json', encode(result).decode())
        print(f'本地回放 {folder / "report.md"}')
    if args.push and send(day, args.input_by, result, title, body):
        return 1
    if 'error' in result:
        return 1
    return 2 if 'partial' in (result.get('status'), result.get('astra', {}).get('status')) else 0


if __name__ == '__main__':
    raise SystemExit(main())
