"""从本批截止窗口生成盘中 PK 事实。只读已采集数据，不读取盘后榜或模型判断。"""
from datetime import date, datetime
from math import isclose, isfinite
import re

from services.board_break import turnover
from . import astra_duels, brief_evidence, data
from .windows import OPEN_STAGES, WINDOWS


def _change(price, basis):
    return round((price / basis - 1) * 100, 4)


def _traded(bar):
    return bar['vol'] > 0 and bar['amount'] > 0


def _support(bars):
    # 09:31 的量额可能包括集合竞价；统一从下一根开始累计，首根只提供方向基准。
    continuous = bars[1:]
    audit = dict(start=continuous[0]['time'], end=continuous[-1]['time'],
                 possible_bars=len(continuous), traded_bars=sum(_traded(b) for b in continuous))
    metrics = dict(above_vwap_amount_pct=None, upbar_amount_pct=None, cutoff_vs_vwap_pct=None,
                   support_evidence=audit)
    volume = amount = above_amount = rising_amount = 0.0
    previous = bars[0]['close'] if _traded(bars[0]) else None
    direction_complete = True
    for bar in continuous:
        if bar['amount'] == 0 and bar['vol'] == 0:
            continue
        if not _traded(bar):
            audit['gap'] = bar['time'] + ' 成交量和成交额的零值不匹配'
            return metrics
        mean = bar['amount'] / bar['vol']
        # 归一单位为股、元，成交均价必须落在该分钟成交区间内，允许报价精度一分钱。
        if mean <= 0 or not isfinite(mean) or not bar['low'] - .01000001 <= mean <= bar['high'] + .01000001:
            audit['gap'] = bar['time'] + ' 分钟成交均价与高低价不符'
            return metrics
        volume += bar['vol']
        amount += bar['amount']
        if not isfinite(volume) or not isfinite(amount):
            audit['gap'] = '累计成交量额超出可核验范围'
            return metrics
        vwap = amount / volume
        if bar['close'] > vwap and not isclose(bar['close'], vwap, rel_tol=1e-12):
            above_amount += bar['amount']
        if previous is None:
            direction_complete = False
        elif bar['close'] > previous:
            rising_amount += bar['amount']
        previous = bar['close']
    if not amount:
        audit['gap'] = '排除首分钟后无成交量额'
        return metrics
    audit.update(amount_yuan=amount, volume_shares=volume, above_vwap_amount_yuan=above_amount,
                 vwap=amount / volume)
    metrics['above_vwap_amount_pct'] = round(above_amount / amount * 100, 4)
    if direction_complete:
        audit['upbar_amount_yuan'] = rising_amount
        metrics['upbar_amount_pct'] = round(rising_amount / amount * 100, 4)
    else:
        audit['direction_gap'] = '首笔可比成交之前无成交收价'
    if _traded(bars[-1]):
        metrics['cutoff_vs_vwap_pct'] = _change(bars[-1]['close'], audit['vwap'])
    return metrics


def _trend(bars, stage):
    tail = stage == 'tail'
    window = bars[-30:] if tail else bars
    base = bars[-31] if tail else bars[0]
    base_key = 'close' if tail else 'open'
    setup = WINDOWS[stage]
    recent_base = bars[-1 - setup.recent_minutes]
    audit = dict(start=base['time'], end=bars[-1]['time'], start_field=base_key,
                 high_window_start=window[0]['time'])
    audit[f'last{setup.recent_minutes}_start'] = recent_base['time']
    metrics = dict(trend_window_pct=None, trend_from_high_pct=None, trend_evidence=audit)
    metrics[setup.recent_key] = None
    if not _traded(bars[-1]):
        audit['gap'] = '截止分钟无已核验成交，走势未计算'
        return metrics
    close = bars[-1]['close']
    if _traded(base):
        metrics['trend_window_pct'] = _change(close, base[base_key])
    if _traded(recent_base):
        metrics[setup.recent_key] = _change(close, recent_base['close'])
    # 零成交分钟的延续报价不充作窗口高点。
    if any((b['amount'] == 0) != (b['vol'] == 0) for b in window):
        audit['high_gap'] = '窗口内存在成交量与成交额的零值冲突'
    else:
        high = max(b['high'] for b in window if _traded(b))
        metrics['trend_from_high_pct'] = _change(close, high)
        audit['high'] = high
    return metrics


def _candidate(row, day, prior, cutoff, checkpoints, expected, stage):
    code, minute, limits = row['code'], row['minute'], row['limits']
    if not isinstance(code, str) or not re.fullmatch(r'\d{6}\.(?:SH|SZ)', code):
        raise data.EvidenceError('PK 候选股票身份异常')
    if (minute.get('status') != 'complete' or minute.get('expected') != len(expected)
            or minute.get('amount_unit') != 'CNY' or minute.get('volume_unit') != 'share'
            or not minute.get('source') or not re.fullmatch('[0-9a-f]{64}', minute.get('raw_sha256') or '')):
        raise data.EvidenceError(f'{code} PK 分钟覆盖、单位或来源凭据不足')
    bars = minute['rows']
    if [bar['time'] for bar in bars] != expected:
        raise data.EvidenceError(f'{code} PK 分钟窗口与本阶段截止时点不符')
    if any(bar.get(key, code) != code for bar in bars for key in ('code', 'ts_code')):
        raise data.EvidenceError(f'{code} PK 分钟股票身份不符')
    # 只让既定日期、交易时段、OHLC 与量额进入证据摘要及其哈希。
    raw = [dict(bar, ts_code=code, trade_time=bar['time']) for bar in bars]
    clean = data.normalize_minutes(raw, code, day, cutoff)['rows']
    if sum(bar['vol'] for bar in clean) <= 0:
        raise data.EvidenceError(f'{code} PK 窗口无已核验成交')
    if row.get('reference_day') != prior or limits.get('date') != day or not limits.get('source'):
        raise data.EvidenceError(f'{code} PK 昨收日期或来源不符')
    ref = data.number(limits['pre_close'], positive=True)
    if not data.number(limits['down_limit'], positive=True) < ref < data.number(limits['up_limit'], positive=True):
        raise data.EvidenceError(f'{code} PK 参考昨收与同日涨跌停价不符')
    height = row['height']
    if type(height) is not int or height < 2 or not isinstance(row['name'], str) or not row['name'].strip():
        raise data.EvidenceError(f'{code} PK 原连板身份异常')

    first, last = clean[0]['open'], clean[-1]['close']
    high = max(clean, key=lambda bar: bar['high'])
    low = min(clean, key=lambda bar: bar['low'])
    item = dict(
        code=code, name=row['name'], height=height, industry=row.get('industry') or None,
        pre_close=ref, open=first, close=last, high=high['high'], low=low['low'],
        pct_chg=_change(last, ref), open_pct=_change(first, ref), from_open_pct=_change(last, first),
        high_pct=_change(high['high'], ref), low_pct=_change(low['low'], ref),
        from_high_pct=_change(last, high['high']), from_low_pct=_change(last, low['low']),
        first_high_time=high['time'][11:16], first_low_time=low['time'][11:16],
        amount_yuan=round(data.number(sum(bar['amount'] for bar in clean)), 2),
        path={bar['time'][11:16]: _change(bar['close'], ref) for bar in clean if bar['time'][11:16] in checkpoints},
        bar_count=len(clean), source=minute['source'], pre_close_source=limits['source'],
        rows_sha256=data.digest({'code': code, 'rows': clean}),
        **_support(clean), **_trend(clean, stage),
    )
    if stage in OPEN_STAGES:
        close_check = row['close_check']
        prior_close = data.number(close_check['close'], positive=True)
        upper = data.number(close_check['limits']['up_limit'], positive=True)
        if close_check['date'] != prior or close_check['resealed'] is not False or prior_close >= upper - .005:
            raise data.EvidenceError(f'{code} PK 前日收盘回封证据不符')
        item['prior_close_check'] = dict(date=prior, close=prior_close, up_limit=upper, resealed=False)
    return item


def build_evidence(result):
    """只接受覆盖完整的固定样本；任何单票的必需证据失败均不产出局部输入。"""
    try:
        stage, day, prior = result['stage'], result['date'], result['previous_trade_day']
        setup = WINDOWS[stage]
        cutoff = setup.cutoff
        stamp = datetime.fromisoformat(f'{day}T{cutoff}').replace(tzinfo=data.TZ)
        if (result['mode'] not in ('live', 'rehearsal') or date.fromisoformat(prior) >= date.fromisoformat(day)
                or datetime.fromisoformat(result['cutoff']) != stamp):
            raise data.EvidenceError('PK 阶段、日期或截止时刻不符')
        rows = result['candidates']
        codes = [row['code'] for row in rows]
        if (result['candidate_coverage'] is not True or result.get('unverified')
                or type(result['candidate_count']) is not int
                or result['candidate_count'] != len(codes) or len(set(codes)) != len(codes)):
            raise data.EvidenceError('PK 候选覆盖不完整或代码重复')
        baseline_date = prior
        if stage in OPEN_STAGES:
            parent = result['parent']
            if not set(codes).issubset(parent['candidate_codes']):
                raise data.EvidenceError('开盘 PK 候选超出原尾盘批次')
            baseline_date = parent.get('baseline_date')
            if baseline_date is None:
                # 老批次不带此字段；只从本次已经核验的严格开放日序列定位。
                context = result.get('context') or {}
                opens = context.get('open_days', [])
                if context.get('as_of') != prior or len(opens) < 2 or opens[-1] != prior:
                    raise data.EvidenceError('开盘 PK 原连板基线日期缺失')
                baseline_date = opens[-2]
            if date.fromisoformat(baseline_date) >= date.fromisoformat(prior):
                raise data.EvidenceError('开盘 PK 原连板基线日期异常')
            if rows:
                origin = result.get('close_source') or {}
                if (origin.get('date') != prior or not origin.get('source')
                        or not re.fullmatch('[0-9a-f]{64}', origin.get('sha256') or '')):
                    raise data.EvidenceError('开盘 PK 前日收盘来源或日期未核验')
        expected = data.expected_minutes(day, cutoff)
        cards = [_candidate(row, day, prior, cutoff, setup.checkpoints, expected, stage) for row in rows]
        turnover.verify_intraday(result)
        if len(cards) > 1 and result.get('analysis_version') in astra_duels.POLICIES:
            for card, row in zip(cards, rows):
                card['volume_windows'] = brief_evidence._volume(row['minute']['rows'])
        return dict(
            stage=stage, mode=result['mode'], date=day, cutoff=stamp.isoformat(), previous_trade_day=prior,
            baseline_date=baseline_date, baseline_fields=['height', 'industry'],
            candidates=cards,
        )
    except data.EvidenceError:
        raise
    except (KeyError, TypeError, ValueError, IndexError, AttributeError, OverflowError) as exc:
        raise data.EvidenceError('PK 截止时点证据结构异常') from exc
