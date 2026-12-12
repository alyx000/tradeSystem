"""昨日成交额 Top20 的次日反馈；只读来源，输出独立报告。"""
from __future__ import annotations

import math
import re
from statistics import mean, median


def number(value):
    if isinstance(value, bool):
        return None
    try:
        result = float(value)
        return result if math.isfinite(result) else None
    except (TypeError, ValueError):
        return None


def compute_feedback(envelope, rows, source_date, outcome_date):
    point = dict(date=outcome_date, source_date=source_date, status="source_failed",
                 sample=None, total=20, values={}, details=[], gaps=[])
    raw = envelope.get("raw_data") if isinstance(envelope, dict) else None
    stocks = raw.get("top_volume_stocks") if isinstance(raw, dict) else None
    if not isinstance(envelope, dict) or envelope.get("date") != source_date or not isinstance(stocks, list) or len(stocks) != 20:
        point["gaps"] = ["昨日榜单缺失、日期错位或不足20只"]
        return point
    codes, ranks = set(), set()
    for item in stocks:
        if not isinstance(item, dict):
            return point
        code, rank = item.get("code"), item.get("rank")
        if not isinstance(code, str) or not re.fullmatch(r'\d{6}\.(SH|SZ|BJ)', code) or code in codes or type(rank) is not int or rank not in range(1, 21) or rank in ranks:
            point["gaps"] = ["榜单代码/名次无效或重复"]
            return point
        codes.add(code)
        ranks.add(rank)
    if not isinstance(rows, list) or not rows:
        point["gaps"] = ["反馈日行情来源失败或为空"]
        return point
    quotes = {}
    for row in rows:
        if not isinstance(row, dict):
            point["gaps"] = ["行情结构无效"]
            return point
        code = str(row.get("code") or row.get("ts_code") or "")
        if str(row.get("trade_date")) not in (outcome_date, outcome_date.replace('-', '')) or code in quotes:
            point["gaps"] = ["行情日期错位或代码重复"]
            return point
        quotes[code] = row
    for item in sorted(stocks, key=lambda item: item['rank']):
        quote = quotes.get(item['code'], {})
        op, cl, prev = [number(quote.get(k)) for k in ('open', 'close', 'pre_close')]
        detail = dict(code=item['code'], name=item.get('name', ''), rank=item['rank'], status='missing-data')
        if all(v is not None and v > 0 for v in (op, cl, prev)):
            detail.update(status='ok', open=100*(op/prev-1), close=100*(cl/prev-1),
                          quote_open=op, quote_close=cl, quote_pre_close=prev)
        else:
            point['gaps'].append(item['code'] + ' 缺有效行情（不推定停牌）')
        point['details'].append(detail)
    valid = [r for r in point['details'] if r['status'] == 'ok']
    point['sample'] = len(valid)
    point['status'] = 'ok' if len(valid) == 20 else 'partial'
    if valid:
        closes = [r['close'] for r in valid]
        point['values'] = dict(open=mean(r['open'] for r in valid), close=mean(closes),
                               median=median(closes), up_rate=100*sum(v > 0 for v in closes)/len(valid))
    return point


def validate_point(payload, source_date, outcome_date):
    """从原始逐股报价重新计算，不信任文件内的汇总值。"""
    if not isinstance(payload, dict) or payload.get('date') != outcome_date or payload.get('source_date') != source_date:
        return dict(date=outcome_date, source_date=source_date, status='missing-data', sample=None, total=20, values={})
    details = payload.get('details')
    if not isinstance(details, list) or len(details) != 20:
        return dict(date=outcome_date, source_date=source_date, status='source_failed', sample=None, total=20, values={}, gaps=payload.get('gaps', []))
    envelope = dict(date=source_date, raw_data=dict(top_volume_stocks=details))
    rows = [dict(code=r.get('code'), trade_date=outcome_date, open=r.get('quote_open'),
                 close=r.get('quote_close'), pre_close=r.get('quote_pre_close')) for r in details if isinstance(r, dict)]
    return compute_feedback(envelope, rows, source_date, outcome_date)
