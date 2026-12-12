"""复盘⑤：以开盘前名单和实际十分钟采样，回看核心股相对开盘价的位置。"""
from collections import defaultdict
from contextlib import closing
from html import escape
import json
import pickle
from pathlib import Path
import re
import sqlite3

from db.connection import get_readonly_connection
from providers.base import DataResult
from services.board_break_intraday.data import number
from services.course_core_minutes import _daily_rows, _read as read_core_archive
from services.course_intraday_universe import RULE_VERSION, build_universe
from services.dated_market_archive import read_source
from services.intraday_events.archive import read_report
from services.intraday_events.turnover_baseline import _slot, _timestamp
from services.review_visual_context import load_visual_context, validate_visual_context
from services.theme_intraday_breadth import ERRORS, SLOTS, _checked, _compact
from services.volume_concentration.capacity_history import _open_days


MARKER = 'data-course-core-open'
SOURCE_NAMES = {'handwritten': 'recorded_at', 'manual_leaders': 'updated_at'}


def _selection(conn, reports, day, prior):
    archive = read_core_archive(reports/'course-core-minutes'/(day + '.json'), day)
    if archive is None:
        universe = build_universe(conn, day, archive_root=reports.parent/'handwritten-review')
        origin = '从开盘前已归档来源重建名单'
    else:
        universe = archive['universe']
        origin = '核心分钟日档的冻结名单'
    cutoff = _timestamp(day + 'T09:30:00+08:00')
    if (not _checked(universe) or universe['schema'] != 'course-intraday-universe-v1'
            or universe['rule_version'] != RULE_VERSION or universe['trade_date'] != day
            or universe['as_of_date'] != prior or _timestamp(universe['cutoff_at']) != cutoff
            or universe['status'] not in ('complete', 'partial')):
        raise ValueError('开盘前核心名单的版本、哈希、日期或来源待核')
    sources = universe['source']
    identity = sources['identity']
    if (identity['date'] != prior or not identity.get('identity_sha256')
            or _timestamp(identity['generated_at']).date().isoformat() != prior):
        raise ValueError('前夜证券身份来源待核')
    cores = {}
    seen = set()
    for member in universe['members']:
        code = member['code']
        if not re.fullmatch(r'[0-9]{6}\.(SH|SZ|BJ)', code) or code in seen:
            raise ValueError('冻结名单存在非法或重复代码')
        seen.add(code)
        if member['role'] not in ('core', 'peer'):
            raise ValueError('冻结名单角色待核')
        if member['role'] == 'peer':
            continue
        roles = set(member['roles'])
        refs = set()
        if roles & {'手写L1情绪核心', '手写确认L2最票'}:
            refs.add('handwritten')
        if '正式复盘人工最票' in roles:
            refs.add('manual_leaders')
        if (not refs or not (refs | {'identity'}).issubset(member['source_refs'])
                or not isinstance(member['name'], str) or not member['name'].strip()):
            raise ValueError('核心身份或点名来源缺失')
        for kind in refs:
            source = sources[kind]
            at = _timestamp(source[SOURCE_NAMES[kind]])
            if source['date'] != prior or at.date().isoformat() < prior or at >= cutoff:
                raise ValueError('核心点名发生时间与开盘前截止不符')
        cores[code] = member['name']
    if not cores:
        raise ValueError('没有可核验的前夜核心')
    # 对照股或题材成分不足不影响已核验的核心；两类点名来源的缺失单独披露。
    gaps = [label + '来源不全' for key, label in (('handwritten', '前夜手写核心'),
            ('manual_leaders', '人工最票')) if key not in sources]
    return cores, origin, gaps


def _read_slots(reports, day, prior, cores):
    attempts = defaultdict(list)
    gaps = []
    for folder in sorted(p for p in (reports/'intraday-events'/day).glob('*') if p.is_dir()):
        slot = None
        try:
            receipt = json.loads((folder/'receipt.json').read_bytes())
            report = read_report(folder, receipt)
            snap = report.get('snapshot') or {}
            if snap.get('interval_minutes') == 5:
                continue
            slot = _slot(report)
            if (report['schema'] != 'intraday-events-v1' or report['status'] not in ('complete', 'partial')
                    or snap.get('source') != 'sina' or report['context']['trade_date'] != day
                    or report['context']['previous_date'] != prior):
                raise ValueError('十分钟采样来源或上下文日期不符')
            _, sample = _compact(report, receipt, cores.keys(), day)
            quotes = {}
            for raw in snap['raw_rows']:
                code = raw.get('code') if isinstance(raw, dict) else None
                if code not in sample['stocks']:
                    continue
                valid = sample['stocks'][code]
                if (valid['amount'] <= 0 or raw.get('name') != cores[code]
                        or snap['stocks'][code].get('name') != cores[code]):
                    continue
                try:
                    opening = number(raw.get('open'), positive=True)
                except ValueError:
                    continue
                try:
                    low = number(raw.get('low'), positive=True)
                except ValueError:
                    low = None
                quotes[code] = dict(slot=slot, captured_at=sample['captured_at'], open=opening, low=low,
                                    price=valid['price'], pre_close=valid['pre_close'], quote_at=valid['quote_at'])
            attempts[slot].append(quotes)
        except ERRORS as exc:
            if slot is not None:
                attempts[slot].append(None)
            gaps.append(f'批次 {folder.name} 待核（{exc}）')
    points = {code: [] for code in cores}
    for slot in SLOTS:
        batches = attempts[slot]
        if len(batches) > 1:
            gaps.append(f'{slot//60:02d}:{slot%60:02d} 同槽重复')
        elif batches and batches[0] is not None:
            for code, quote in batches[0].items():
                points[code].append(quote)
    return points, gaps


def _daily_bars(reports, day, report_date, codes):
    folder = reports/'volume-buildup'/'runs'/day
    manifest = json.loads((folder/'report.json').read_bytes())
    if manifest['date'] != day:
        raise ValueError('盘后日线归档事实日错位')
    raw, receipt = read_source(folder, manifest, day, 'cache/market.pkl', 'get_market_daily_quotes', 'tushare:daily')
    if _timestamp(receipt['captured_at']).date().isoformat() > report_date:
        raise ValueError('日线取得晚于所选报告日期')
    bars = _daily_rows(DataResult(raw, receipt['source']), receipt['source'], day, codes,
                       ('open', 'pre_close', 'low', 'high', 'close', 'vol'))
    return {code: dict(bar, captured_at=receipt['captured_at'], sha256=receipt['sha256'])
            for code, bar in bars.items()
            if bar['low'] <= min(bar['open'], bar['close']) <= max(bar['open'], bar['close']) <= bar['high']}


def _cumulative_lows(quotes, opening):
    """累计低价应覆盖此前的实际成交价，且同日只可下降或持平。单个缺值不影响报价计数。"""
    accepted, gaps = [], 0
    bound = opening
    for q in quotes:
        bound = min(bound, q['price'])
        low = q['low']
        if low is None or low > min(opening, q['price']):
            gaps += 1
            continue
        if low > bound:
            return [], '同日累计最低价回升或高于此前实际报价'
        bound = low
        accepted.append(q)
    reason = f'{gaps}个时点的累计最低价缺失或无效' if gaps else None
    return accepted, reason


def _stock(code, name, quotes, daily):
    row = dict(code=code, name=name, samples=quotes, daily=daily, valid=0, above=None, equal=None, below=None,
               opening=None, pre_close=None, gain_pct=None, first_below=None, last=None, gap=None,
               low_count=0, low_gap=None, first_breach_by=None, low_at_last=None, daily_confirmed=False,
               daily_gap=None)
    bases = {(q['open'], q['pre_close']) for q in quotes}
    if not bases and daily:
        bases.add((daily['open'], daily['pre_close']))
    if len(bases) != 1:
        row['gap'] = '开盘价或昨收冲突，整票待核' if bases else '无有效报价或收盘日线'
        return row
    opening, pre_close = bases.pop()
    lows, low_gap = _cumulative_lows(quotes, opening)
    below = [q for q in quotes if q['price'] < opening]
    above = sum(q['price'] > opening for q in quotes)
    observed = below + [q for q in lows if q['low'] < opening]
    first_breach = min((q['quote_at'] for q in observed), key=_timestamp, default=None)
    if daily:
        daily_conflict = (daily['open'] != opening or daily['pre_close'] != pre_close
                          or any(not daily['low'] <= q['price'] <= daily['high'] for q in quotes)
                          or any(daily['low'] > q['low'] for q in lows))
        if daily_conflict:
            row['daily_gap'] = '盘后日线与盘中开盘、昨收或价格范围冲突'
        else:
            row['daily_confirmed'] = True
    row.update(opening=opening, pre_close=pre_close, gain_pct=100*(opening/pre_close-1),
               valid=len(quotes), above=above if quotes else None, below=len(below) if quotes else None,
               equal=len(quotes)-above-len(below) if quotes else None,
               first_below=below[0]['quote_at'] if below else None, last=quotes[-1] if quotes else None,
               low_count=len(lows), low_gap=low_gap, first_breach_by=first_breach,
               low_at_last=lows[-1] if lows else None)
    return row


def _checked_rows(rows, day, report_date):
    codes = set()
    for row in rows:
        code = row['code']
        if code in codes or not re.fullmatch(r'[0-9]{6}\.(SH|SZ|BJ)', code):
            raise ValueError('核心代码重复或非法')
        codes.add(code)
        samples = row['samples']
        if type(row['valid']) is not int or not 0 <= row['valid'] <= len(SLOTS):
            raise ValueError('有效次数与逐点报价不符')
        if row['valid'] and not all(type(row[key]) is int and 0 <= row[key] <= row['valid']
                                    for key in ('above', 'equal', 'below')):
            raise ValueError('守住次数与逐点报价不符')
        previous = -1
        for q in samples:
            slot = _slot(dict(trade_date=day, captured_at=q['captured_at']))
            quoted_at, captured_at = _timestamp(q['quote_at']), _timestamp(q['captured_at'])
            if (slot != q['slot'] or slot not in SLOTS or slot <= previous or quoted_at.date() != captured_at.date()
                    or not 0 <= (captured_at - quoted_at).total_seconds() <= 90):
                raise ValueError('逐股样本日期、采样顺序或报价时刻不符')
            previous = slot
            for key in ('open', 'price', 'pre_close'):
                number(q[key], positive=True)
            if q['low'] is not None:
                number(q['low'], positive=True)
        daily = row['daily']
        if daily is not None:
            bar_stamp = _timestamp(daily['captured_at'])
            if (daily['trade_date'] != day or daily['code'] != code or daily['source'] != 'tushare:daily'
                    or bar_stamp < _timestamp(day + 'T15:00:00+08:00') or bar_stamp.date().isoformat() > report_date
                    or not re.fullmatch(r'[0-9a-f]{64}', daily['sha256'])):
                raise ValueError('盘后日线日期、来源或回执无效')
            o, h, lo, c, _, _ = (number(daily[k], positive=True)
                                  for k in ('open', 'high', 'low', 'close', 'vol', 'pre_close'))
            if not lo <= min(o, c) <= max(o, c) <= h:
                raise ValueError('盘后日线价格超出高低范围')
        if _stock(code, row['name'], samples, daily) != row:
            raise ValueError('开盘涨幅、守住次数或覆盖与逐点报价不符')
    return rows


def load(daily_dir, db_path, report_date, *, reports_dir=None):
    context = load_visual_context(db_path, report_date)
    day = context['fact_date']
    result = dict(report_date=report_date, fact_date=day, context=context, previous_date=None,
                  rows=[], origin=None, gaps=[], status='source_failed')
    if not day:
        result['gaps'] = [context['reason']]
        return result
    reports = Path(reports_dir) if reports_dir is not None else Path(daily_dir).parent/'data'/'reports'
    try:
        with closing(get_readonly_connection(db_path)) as conn:
            prior, _ = _open_days(conn, day, 2)
            result['previous_date'] = prior
            cores, result['origin'], gaps = _selection(conn, reports, day, prior)
        quotes, batch_gaps = _read_slots(reports, day, prior, cores)
        try:
            daily = _daily_bars(reports, day, report_date, cores.keys())
            daily_issue = '股票日线缺失或未通过价量核验'
        except FileNotFoundError:
            daily, daily_issue = {}, '缺少同日盘后日线归档'
        except ERRORS + (EOFError, pickle.UnpicklingError) as exc:
            daily = {}
            daily_issue = str(exc)
        rows = [_stock(code, name, quotes[code], daily.get(code)) for code, name in cores.items()]
        incomplete = sum(r['valid'] != len(SLOTS) for r in rows)
        if incomplete:
            gaps.append(f'{incomplete}/{len(rows)}只核心的有效采样不足{len(SLOTS)}个')
        high = [r for r in rows if r['gain_pct'] is not None and r['gain_pct'] > 0]
        missing = [r for r in high if not r['daily_confirmed']]
        if missing:
            reasons = dict.fromkeys(r['daily_gap'] or daily_issue for r in missing)
            gaps.append(f'{len(missing)}/{len(high)}只高开股全天结果待核（{"、".join(reasons)}）')
        if any(r['low_gap'] for r in high):
            gaps.append('部分高开股的盘中累计最低价待核，见逐股明细')
        result.update(rows=rows, gaps=gaps+batch_gaps, status='partial' if gaps or batch_gaps else 'complete')
    except ERRORS + (sqlite3.Error,) as exc:
        result['gaps'] = [str(exc)]
    return result


def _row_html(r):
    if r['gap']:
        gain, counts, conclusion = '待核', '待核', escape(r['gap'])
    else:
        gain = f"{r['opening']:,.2f}（{r['gain_pct']:+.2f}%）"
        counts = f"{r['above']} / {r['equal']} / {r['below']}" if r['valid'] else '待核'
        if r['gain_pct'] <= 0:
            conclusion = '平开' if r['gain_pct'] == 0 else '低开'
        else:
            parts = []
            if r['daily_confirmed']:
                bar = r['daily']
                if bar['low'] < r['opening']:
                    closing = '收回开盘价' if bar['close'] >= r['opening'] else '收盘仍低于开盘价'
                    parts.append(f"全天最低 {bar['low']:.2f}，曾跌破；{closing}（{bar['close']:.2f}）")
                else:
                    parts.append(f"全天守住，最低 {bar['low']:.2f}，收盘 {bar['close']:.2f}")
            if r['first_breach_by']:
                parts.append(f"最迟 {_timestamp(r['first_breach_by']):%H:%M:%S} 已跌破")
            if r['first_below']:
                last = r['last']
                pos = '低于' if last['price'] < r['opening'] else '回到或高于'
                parts.append(f"首次采到最新价低于开盘 {_timestamp(r['first_below']):%H:%M:%S}，"
                             f"末次{_timestamp(last['quote_at']):%H:%M:%S} {pos}开盘价")
            elif r['valid']:
                parts.append('各采样最新价均在开盘价或以上')
            if not r['daily_confirmed']:
                low = r['low_at_last']
                if low:
                    parts.append(f"截至 {_timestamp(low['quote_at']):%H:%M:%S} 累计最低 {low['low']:.2f}")
                parts.append(r['daily_gap'] or '收盘日线待核')
            if r['low_gap']:
                parts.append(r['low_gap'])
            conclusion = '。'.join(parts)
    return (f'<tr><td>{escape(r["name"])} {escape(r["code"])}</td><td>{gain}</td>'
            f'<td>{counts}</td><td>{r["valid"]}/{len(SLOTS)}</td><td>{conclusion}</td></tr>')


def render(payload, report_date):
    title = f'<div {MARKER}="{escape(report_date)}"><h3>前夜核心高开后能否守住开盘价</h3>'
    try:
        context = validate_visual_context(payload['context'], report_date)
        if payload['report_date'] != report_date or payload['fact_date'] != context['fact_date']:
            raise ValueError('核心开盘核验日期错位')
        gaps = list(payload['gaps'])
        if payload['status'] == 'source_failed' or not payload['rows']:
            raise ValueError('；'.join(gaps) or '前夜名单或当日行情待核')
        rows = _checked_rows(payload['rows'], context['fact_date'], report_date)
        high = [r for r in rows if r['gain_pct'] is not None and r['gain_pct'] > 0]
        day_known = [r for r in high if r['daily_confirmed']]
        unknown = sum(r['opening'] is None for r in rows)
        held = sum(r['daily']['low'] == r['opening'] for r in day_known)
        recovered = sum(r['daily']['low'] < r['opening'] <= r['daily']['close'] for r in day_known)
        below = len(day_known) - held - recovered
        ordered = high + [r for r in rows if r not in high]
        meta = (f"<p>[事实] 前夜名单 {escape(payload['previous_date'])}，行情 {escape(payload['fact_date'])}。"
                f"{escape(payload['origin'])}共 {len(rows)} 只，已核高开 {len(high)} 只，开盘待核 {unknown} 只。"
                f"高开股日线覆盖 {len(day_known)}/{len(high)}，全天守住 {held} 只，"
                f"盘中跌破后收盘收复 {recovered} 只，跌破且收盘仍低于开盘价 {below} 只，"
                f"全天待核 {len(high)-len(day_known)} 只。</p>")
        table = ('<table><thead><tr><th>核心股</th><th>开盘价（较昨收）</th><th>高于 / 等于 / 低于开盘价</th>'
                 '<th>有效采样</th><th>高开后表现</th></tr></thead><tbody>'
                 + ''.join(_row_html(r) for r in ordered) + '</tbody></table>')
        text = (meta + table + '<p>按同批新浪实际报价与当日开盘价逐点比较，等于计作守住。'
                '累计最低价可证明此前已跌破；首个可证报价时刻是上界。全天最低与收盘取已核验的同日盘后日线。出处：鞠磊 11 月 24 日午间课 #1313。</p>')
        if gaps:
            text += '<p>覆盖缺口：' + escape('；'.join(gaps)) + '。</p>'
        return title + text + '</div>', gaps
    except ERRORS as exc:
        reason = '核心开盘回看待核：' + str(exc)
        return title + '<p>' + escape(reason) + '</p></div>', [reason]
