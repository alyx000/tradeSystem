"""断板反包的独立换手限制。保留全部 PK，单票缺证不放行正式观察。"""
from decimal import Decimal
import math
import sqlite3

from db import queries

LEGACY_POLICY = 'float-turnover-50-v1'
POLICY = 'float-turnover-bands-v2'
WARNING_PCT, DIVERGENCE_PCT, LIMIT_PCT = 25, 45, 54
LIMITS = {LEGACY_POLICY: 50, POLICY: LIMIT_PCT}


def band(rate):
    if rate is None:
        return '待核'
    if rate > LIMIT_PCT:
        return '极端换手'
    if rate > DIVERGENCE_PCT:
        return '强分歧'
    if rate > WARNING_PCT:
        return '高换手风险'
    return '正常换手'


def _number(value):
    if isinstance(value, bool):
        return None
    try:
        value = float(value)
    except (ValueError, TypeError, OverflowError):
        return None
    return value if math.isfinite(value) and value >= 0 else None


def load_basic(conn, day, codes):
    """只读指定事实日的最新归档。禁止跨日回退或用自由流通口径替代。"""
    symbols = {code: code if '.' in code else code + ('.SH' if code.startswith('6') else '.SZ')
               for code in codes}
    if not symbols:
        return {}
    try:
        batches = queries.get_raw_interface_daily_payloads_for_dates(
            conn, interface_name='daily_basic', biz_dates=[day]) if conn is not None else []
    except (sqlite3.Error, AttributeError, TypeError, KeyError, ValueError):
        batches = [dict(status='source_failed')]
    batch = batches[0] if batches else {}
    status = batch.get('status', 'missing')
    rows = batch.get('rows') or []
    if status == 'success' and (batch.get('biz_date') != day or len(rows) != batch.get('row_count')):
        status = 'partial'
    indexed = {}
    if status == 'success':
        wanted = set(symbols.values())
        for row in rows:
            symbol = row.get('ts_code')
            if isinstance(symbol, str) and symbol in wanted:
                indexed.setdefault(symbol, []).append(row)
    result = {}
    for code, symbol in symbols.items():
        matches = indexed.get(symbol, [])
        item = dict(source='daily_basic', date=day, ts_code=symbol, status=status,
                    float_share_wan=None, turnover_rate=None)
        if status == 'success':
            if not matches:
                item['status'] = 'missing'
            elif len(matches) != 1 or str(matches[0].get('trade_date')) not in (day, day.replace('-', '')):
                item['status'] = 'invalid'
            else:
                row = matches[0]
                item.update(float_share_wan=_number(row.get('float_share')) or None,
                            turnover_rate=_number(row.get('turnover_rate')))
        result[code] = item
    return result


def assess(basic, *, minute=None, opening=False, policy=POLICY):
    """盘后看断板日收盘。盘中用闭合分钟量估算，次日还要核验断板日收盘。"""
    rates = {}
    evidence = dict(basic=basic, limit_pct=LIMITS[policy], rates=rates)
    if minute is None or opening:
        rates['断板日收盘'] = basic['turnover_rate']
    if minute is not None:
        shares = basic['float_share_wan']
        bars = minute['rows']
        estimate = None
        if (shares and minute.get('volume_unit') == 'share' and minute.get('amount_unit') == 'CNY'
                and minute.get('status') == 'complete' and len(bars) == minute.get('expected')
                and all((bar['vol'] == bar['amount'] == 0) or
                        (bar['vol'] > 0 and bar['amount'] > 0 and
                         bar['low'] - .01000001 <= bar['amount'] / bar['vol'] <= bar['high'] + .01000001)
                        for bar in bars)):
            volume = sum(Decimal(str(bar['vol'])) for bar in bars)
            if volume > 0:
                # 分钟量为股，流通股本为万股。按未舍入的百分数判断。
                estimate = _number(volume / (Decimal(str(shares)) * 100))
                evidence['volume_shares'] = _number(volume)
        rates['盘中估算'] = estimate
    values = rates.values()
    highest = max((v for v in values if v is not None), default=None)
    if policy == POLICY:
        evidence['band'] = band(highest)
    evidence['status'] = ('high' if highest is not None and highest > evidence['limit_pct']
                          else 'unverified' if None in values else 'within_limit')
    return evidence


def verify_intraday(result):
    """只从本批分钟和前收股本复算。旧批次不引入事后数据。"""
    policy = (result.get('context') or {}).get('turnover_policy')
    rows = result['candidates']
    if policy is None and not any('turnover' in row for row in rows):
        return
    if policy not in LIMITS:
        raise ValueError('换手规则版本缺失或未知')
    for row in rows:
        factor = row.get('turnover') or {}
        basic = factor.get('basic') or {}
        if (basic.get('source') != 'daily_basic' or basic.get('date') != result['previous_trade_day']
                or basic.get('ts_code') != row['code']):
            raise ValueError('换手来源、身份或日期不一致')
        for key in ('float_share_wan', 'turnover_rate'):
            value = basic[key]
            if value is not None and (basic.get('status') != 'success' or type(value) not in (float, int)
                                      or _number(value) is None or (key == 'float_share_wan' and not value)):
                raise ValueError('换手来源数值无效')
        if factor != assess(basic, minute=row['minute'], opening=result['stage'] != 'tail', policy=policy):
            raise ValueError('换手率或超限判断与本批证据不一致')


def label(factor):
    limit = factor['limit_pct']
    boundaries = (WARNING_PCT, DIVERGENCE_PCT, limit) if 'band' in factor else (limit,)

    def percent(value):
        if value is None:
            return '待核'
        for boundary in boundaries:
            if value != boundary and round(value, 2) == boundary:
                return ('>' if value > boundary else '<') + f'{boundary}%'
        return f'{value:.2f}%'

    text = '，'.join(key + percent(value) for key, value in factor['rates'].items())
    level = factor.get('band')
    if level and level != '待核' and not (level == '正常换手' and factor['status'] == 'unverified'):
        text += '，' + level
        if level == '强分歧':
            text += '，重点核验承接'
    if factor['status'] == 'high':
        text += f'，换手超过{limit}%，不纳入正式观察'
    elif factor['status'] == 'unverified':
        text += '，换手待核，暂不纳入正式观察'
    return text


def effective_response(result, response):
    """保留模型原始回包及哈希，名单、报告和发送复验共用同一次逐股限制。"""
    if not response or not any('turnover' in row for row in result['candidates']):
        return response
    by_code = {row['code']: row.get('turnover') for row in result['candidates']}
    rows = []
    for verdict in response['candidates']:
        factor = by_code[verdict['code']]
        if factor and factor['status'] != 'within_limit' and verdict['assessment'] == '观察':
            high = factor['status'] == 'high'
            verdict = dict(verdict, assessment='不纳入' if high else '证据不足',
                           reason='换手过高，保留相对排名' if high else '换手证据不足，暂不纳入')
        rows.append(verdict)
    return dict(response, candidates=rows)


def selected_codes(result, response):
    if result['status'] != 'complete':
        return []
    parent = result.get('parent')
    effective = effective_response(result, response)
    return [row['code'] for row in effective['candidates'] if row['assessment'] == '观察'
            and (not parent or row['code'] in parent['selected_codes'])]
