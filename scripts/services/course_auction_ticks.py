"""按股票和交易日读取通达信竞价过程及独立的 09:25 成交，腾讯同日首条用于量额复核。"""
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from decimal import Decimal
import re
import struct

import requests
from pytdx.hq import TdxHq_API
from pytdx.parser.base import BaseParser

from providers.tdx_provider import _DEFAULT_SERVERS, patch_tdx_hq_api_setup
from services.board_break_intraday.data import TZ, number


class AuctionSeries(BaseParser):
    def request(self, market, code, day):
        # 公开的通达信集合竞价序列，显式传 YYYYMMDD；不用“最新一天”替代历史日期。
        params = struct.pack('<H6sIIIII', market, code.encode('ascii'), int(day.replace('-', '')), 3, 0, 0, 500)
        self.send_pkg = bytes.fromhex('0c00000000011e001e006a05') + params
        return self.call_api()

    def parseResponse(self, body):
        count, = struct.unpack_from('<H', body)
        if len(body) != 2 + 16 * count or count >= 500:
            raise ValueError('竞价序列长度或分页未核验')
        points = []
        prev = -1
        for minute, price, matched, unmatched, flags, second in struct.iter_unpack('<HfIiBB', body[2:]):
            if second >= 60 or minute >= 24 * 60 or minute * 60 + second < prev:
                raise ValueError('竞价序列时间异常')
            prev = minute * 60 + second
            if not 555 <= minute < 565:
                continue
            if points and prev == points[-1]['second_of_day']:
                raise ValueError('竞价时点重复')
            points.append(dict(time=f'{minute//60:02}:{minute%60:02}:{second:02}', second_of_day=prev,
                               virtual_price=round(number(price, positive=True), 3), matched_lots=matched,
                               unmatched_signed_lots=unmatched, unmatched_side='buy' if unmatched > 0 else
                               'sell' if unmatched < 0 else 'balanced', flags=flags))
        return points


def opening_print(api, market, code, day):
    """按偏移从近到远定位包含首笔的页，确认 09:25 的成交与代码 8 虚拟快照分离。"""
    def page(n):
        rows = api.get_history_transaction_data(market, code, n * 500, 500, int(day.replace('-', '')))
        if not isinstance(rows, list):
            raise ValueError('分笔请求无有效响应')
        return rows
    lo, hi = 0, 32
    while lo < hi:
        mid = (lo + hi) // 2
        rows = page(mid)
        if rows and rows[0]['time'] > '09:25':
            lo = mid + 1
        else:
            hi = mid
    rows = page(lo)
    if not rows:
        return None
    # 日期请求的最早页偶尔只含盘前快照；成交可能在紧邻的较新一页。
    if lo and rows[-1]['time'] <= '09:25':
        rows += page(lo - 1)
    trades = [r for r in rows if r['time'] == '09:25' and r['buyorsell'] in (0, 1, 2)]
    if len(trades) != 1 or type(trades[0]['vol']) is not int or trades[0]['vol'] <= 0:
        return None
    return dict(time='09:25', price=number(trades[0]['price'], positive=True), lots=trades[0]['vol'],
                source='tdx:history_transaction', raw=dict(trades[0]))


class AmountConflict(ValueError):
    """存在同日旁证，但与按日成交矛盾。"""


def verify_amount(code, day, trade):
    """腾讯标记为09:30；仅当日期、价、手数和价量额完全相合时，作为成交额的独立旁证。"""
    digits, market = code.split('.')
    symbol = market.lower() + digits
    response = requests.get('https://web.ifzq.gtimg.cn/appstock/app/day/query',
                            params={'code': symbol}, timeout=5)
    response.raise_for_status()
    payload = response.json()
    if payload.get('code') != 0:
        raise ValueError('腾讯分时响应异常')
    days = [d for d in payload['data'][symbol]['data'] if d['date'] == day.replace('-', '')]
    if len(days) != 1:
        raise ValueError('腾讯同日分时不可用')
    rows = [r for r in days[0]['data'] if r.startswith('0930 ')]
    if len(rows) != 1:
        raise ValueError('腾讯09:30对照缺失或重复')
    _, price, lots, amount = rows[0].split()
    quantity = int(lots)
    # 沪市科创板的腾讯原始量是股，同一个接口的常规沪深股票为手。
    share_unit = code.startswith(('688', '689')) and code.endswith('.SH')
    shares = quantity if share_unit else quantity * 100
    if (shares <= 0 or Decimal(price) != Decimal(str(trade['price'])) or
            abs(shares - trade['lots'] * 100) > (50 if share_unit else 0) or
            abs(Decimal(amount) - Decimal(price) * shares) > Decimal('1')):
        raise AmountConflict('09:25与09:30对照的价、量或金额不一致')
    return dict(volume_shares=shares, amount_cny=float(amount), corroboration='tencent:day:0930',
                quantity_unit='shares' if share_unit else 'lots', raw=rows[0])



def auction_nodes():
    return sorted(_DEFAULT_SERVERS, key=lambda node: node[0] != '103.251.85.94')[:3]


def capture_one(day, code, *, process_only=False, deadline=None):
    stamp = datetime.now(TZ).isoformat()
    out = dict(code=code, trade_date=day, acquired_at=stamp, source='tdx:dated_auction_series',
               points=[], trade=None, gaps=[])
    if not re.fullmatch(r'\d{6}\.(SH|SZ)', code):
        out['gaps'].append('该市场未核验通达信交易所映射')
        return out
    market = int(code.endswith('.SH'))
    # 复用已配置节点，每票独立连接；记录实际应答节点。
    for host, port in auction_nodes():
        budget = (deadline - datetime.now(TZ)).total_seconds() if deadline else None
        if budget is not None and budget < 0.5:
            break
        api = patch_tdx_hq_api_setup(TdxHq_API(raise_exception=True))
        try:
            # 连接还包含初始化握手，给后续请求、断开和落盘留出时间。
            timeout = min(3, budget / 6) if budget is not None else 3
            if not api.connect(host, port, time_out=timeout):
                continue
            if deadline:
                left = (deadline - datetime.now(TZ)).total_seconds()
                if left < 0.3:
                    break
                api.client.settimeout(min(timeout, left / 3))
            points = AuctionSeries(api.client, lock=api.lock).request(market, code[:6], day)
            trade = None if process_only else opening_print(api, market, code[:6], day)
            if not points and not trade:
                continue
            out.update(points=points, trade=trade, host=host)
            break
        except Exception as exc:
            out.setdefault('failed_attempts', []).append(dict(host=host, error=type(exc).__name__))
        finally:
            # connect 失败也可能已分配 socket。关闭异常不能掩盖其他节点和已收到的事实。
            try:
                api.disconnect()
            except Exception as exc:
                out.setdefault('failed_attempts', []).append(dict(host=host, phase='disconnect', error=type(exc).__name__))
    if not out['points']:
        out['gaps'].append('未取得按日竞价过程')
    if process_only:
        out['received_at'] = datetime.now(TZ).isoformat()
        return out
    if not out['trade']:
        out['gaps'].append('未取得唯一09:25实成交')
    else:
        try:
            out['amount_check'] = verify_amount(code, day, out['trade'])
        except AmountConflict:
            out['amount_conflict'] = True
            out['gaps'].append('同日腾讯量额旁证与实成交冲突')
        except (requests.RequestException, KeyError, ValueError, TypeError, ArithmeticError) as exc:
            out['gaps'].append('09:25成交量额旁证不足：'+type(exc).__name__)
    out['received_at'] = datetime.now(TZ).isoformat()
    return out


def collect(day, codes, *, process_only=False, deadline=None):
    def task(code):
        if deadline and datetime.now(TZ) >= deadline:
            return None
        if deadline:
            return capture_one(day, code, process_only=process_only, deadline=deadline)
        return capture_one(day, code, process_only=process_only)

    with ThreadPoolExecutor(max_workers=4) as executor:
        return {r['code']:r for r in executor.map(task, sorted(codes)) if r}
