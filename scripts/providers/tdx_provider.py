"""通达信行情 provider：平均股价、微盘股与研究行业银行881385。

为什么单独一个 provider：平均股价不是标准市值指数（akshare/tushare/新浪/东财的
指数体系都不收 880xxx 通达信板块指数，实测确认），唯一可达源是 pytdx 直连通达信
行情服务器（TCP 7709，与东财 HTTP 推送服务器分属不同通道，后者在本网络被代理拦）。

周线仅支持 avg_price，日线支持 avg_price/880823.TDX/881385.TDX；
盘中分钟快照支持880003.TDX与881385.TDX。
沪深创科四指数仅由 get_index_amount_5m 提供独立的五分钟成交额备源。
调用方用 registry.call_specific("tdx",…)
直连本 provider，绕开「tushare 对未知 code 返回空列表也算 success」的遮蔽问题。
"""
from __future__ import annotations

import hashlib
import json
import logging
import re
import math
from datetime import date, datetime, time
from time import monotonic

from utils.realtime_quote import quote_is_fresh, shanghai_now

from .base import DataProvider, DataResult, Confidence, Timeliness
from .tdx_amount import MINUTE_ZERO_SENTINEL as _MINUTE_ZERO_SENTINEL

logger = logging.getLogger(__name__)

# 通达信行情主站（多服务器 fallback）。部分节点虽然 TCP 可连，却不再提供 880xxx
# 板块指数，因此节点选择必须以目标代码的有效 K 线为准，不能只验证 connect()。
# 2026-12-23：通达信主站拒收 pytdx 旧版 SetupCmd3（0x0fdb），导致所有 K 线返回两字节 0x2003；
# 已通过 patch_tdx_hq_api_setup 跳过 SetupCmd3，并剔除超时节点 139.9.52.158 / 103.221.142.82。
# 以下节点已实测 880003/880823/881385 日线(800根)、周线(20根)、5分钟(800根)与个股分钟可用。
_DEFAULT_SERVERS = [
    ("122.51.120.217", 7709),
    ("124.71.187.122", 7709),
    ("103.251.85.94", 7709),
    ("111.229.247.189", 7709),
    ("59.36.5.11", 7709),
    ("117.34.114.16", 7709),
    ("159.75.55.232", 7709),
]


def patch_tdx_hq_api_setup(api):
    """在真实 pytdx TdxHq_API 实例上跳过被行情主站拒收的旧版 SetupCmd3（0x0fdb）。

    不修改类对象，也不触碰测试替身（MagicMock / FakeAPI），保持全部既有单测 mock 兼容。
    """
    if type(api).__module__ == "pytdx.hq" and type(api).__name__ == "TdxHq_API":
        from pytdx.parser import setup_commands

        def _setup_without_cmd3() -> None:
            setup_commands.SetupCmd1(api.client).call_api()
            setup_commands.SetupCmd2(api.client).call_api()

        api.setup = _setup_without_cmd3
    return api

_AVG_PRICE_CODE = "880003"  # 通达信「平均股价」
AVG_PRICE_CODE = "880003.TDX"  # 盘中独立规范身份，不复用同花顺全A或ETF
MICROCAP_CODE = "880823.TDX"  # 独立身份，不复用中证2000/同花顺代码
BANK_CODE = "881385.TDX"  # 通达信研究行业银行，不是同花顺881155或申万801780
_INTRADAY_CODES = {AVG_PRICE_CODE: (_AVG_PRICE_CODE, "平均股价"),
                   MICROCAP_CODE: ("880823", "通达信微盘股"),
                   BANK_CODE: ("881385", "银行（通达信研究行业）")}
_DAILY_CODES = {"avg_price": _AVG_PRICE_CODE, MICROCAP_CODE: "880823", BANK_CODE: "881385"}
_TDX_MARKET_SH = 1          # 880xxx 通达信板块指数走沪市站（实测 market=0 返回 0 根）
_KLINE_WEEKLY = 5           # pytdx K 线周期：5=周线
_KLINE_DAILY = 9            # pytdx K 线周期：9=日线（实测 880003 日线可取）
_WEEKLY_COUNT = 20          # 取最近 20 根周线，够算 5 周均线 + 窗口冗余
_DAILY_COUNT = 800          # 单次协议上限；覆盖当前740自然日及20月均线，非无限历史接口
_KLINE_MINUTE = 8
_MINUTE_COUNT = 2
_INTRADAY_BUDGET_SECONDS = 5.0
_INTRADAY_SOCKET_TIMEOUT = 1.0


def _minute_quote(bars: object, code: str = AVG_PRICE_CODE) -> dict:
    """使用最新1分钟K线close及其原始时间，不伪造逐笔时间或当日累计量额。"""
    if not isinstance(bars, list) or len(bars) != _MINUTE_COUNT:
        raise ValueError("分钟响应须含最近2根K线")
    raw_code, name = _INTRADAY_CODES[code]
    previous_at = None
    for bar in bars:
        if not isinstance(bar, dict):
            raise ValueError("分钟行非法")
        if ("code" in bar and bar["code"] != raw_code
                or "market" in bar and (type(bar["market"]) is not int or bar["market"] != _TDX_MARKET_SH)):
            raise ValueError("分钟行身份与请求不一致")
        raw_time = bar.get("datetime")
        try:
            quoted_at = datetime.strptime(raw_time, "%Y-%m-%d %H:%M")
            if quoted_at.strftime("%Y-%m-%d %H:%M") != raw_time:
                raise ValueError("非规范时间")
        except (ValueError, TypeError) as exc:
            raise ValueError("分钟行情缺少合法原始日期时间") from exc
        if (previous_at is not None and quoted_at <= previous_at
                or not (time(9, 30) <= quoted_at.time() <= time(11, 30)
                        or time(13) <= quoted_at.time() <= time(15))):
            raise ValueError("分钟行情时间重复、倒序或非交易时段")
        prices = {}
        for key in ("open", "high", "low", "close"):
            raw = bar.get(key)
            try:
                value = float(raw)
            except (ValueError, TypeError, OverflowError) as exc:
                raise ValueError("分钟行情价格缺失或非法") from exc
            if isinstance(raw, bool) or not math.isfinite(value) or value <= 0:
                raise ValueError("分钟行情价格非有限或非正数")
            prices[key] = value
        if not prices["low"] <= min(prices["open"], prices["close"]) <= max(prices["open"], prices["close"]) <= prices["high"]:
            raise ValueError("分钟行情OHLC冲突")
        previous_at = quoted_at
    # pytdx已将指数价格除以1000，不再缩放；分钟时间的当日/10分钟新鲜度由服务校验。
    return {"code": code, "name": name, "price": prices["close"],
            "quote_date": quoted_at.date().isoformat(), "quote_time": quoted_at.time().isoformat()}


def _daily_rows(bars, index_code: str, start_date: str, end_date: str) -> list[dict]:
    """完整取回800根且覆盖窗口起点；日期/OHLC有效，量额缺失不补零。"""
    # 两个支持的指数均已有超过800根历史。浅历史节点不能抢先成为成功源。
    if len(bars) != _DAILY_COUNT:
        raise ValueError(f"insufficient_depth: 需要{_DAILY_COUNT}根日线，实际{len(bars)}根")
    rows = []
    seen = set()
    for bar in bars:
        if ("code" in bar and bar["code"] != _DAILY_CODES[index_code]
                or "market" in bar and (type(bar["market"]) is not int or bar["market"] != _TDX_MARKET_SH)):
            raise ValueError("日线行身份与请求不一致")
        td = date.fromisoformat(str(bar.get("datetime", "")).split()[0]).isoformat()
        prices = {key: float(bar[key]) for key in ("open", "high", "low", "close")}
        if (td in seen or not all(math.isfinite(v) and v > 0 for v in prices.values())
                or not prices["low"] <= min(prices["open"], prices["close"])
                <= max(prices["open"], prices["close"]) <= prices["high"]):
            raise ValueError("日线日期重复或 OHLC 非法")
        seen.add(td)
        if not start_date <= td <= end_date:
            continue
        row = {"trade_date": td, "ts_code": index_code, "pct_chg": None, **prices}
        for key in ("vol", "amount"):
            try:
                value = float(bar[key])
            except (KeyError, TypeError, ValueError):
                value = None
            row[key] = value if value is not None and math.isfinite(value) and value >= 0 else None
        rows.append(row)
    rows.sort(key=lambda row: row["trade_date"])
    if min(seen) > start_date:
        raise ValueError("insufficient_depth: 最近800根日线未覆盖请求窗口起点")
    if not rows:
        raise ValueError("日线窗口内无有效行")
    return rows


class TdxProvider(DataProvider):
    """pytdx → 通达信专用指数及四宽基独立成交额备源。"""

    name = "tdx"
    priority = 4  # 排在 tushare(1)/akshare(2) 之后；实际通过 call_specific 直连，priority 仅占位

    def __init__(self, config: dict | None = None):
        super().__init__(config)
        self._servers = self.config.get("servers") or _DEFAULT_SERVERS
        self._timeout = self.config.get("timeout", 6)

    def initialize(self) -> bool:
        # 懒连接：每次取数现连现断，不维持长连接（通达信服务器会主动断闲连）
        self._initialized = True
        return True

    def get_capabilities(self) -> list[str]:
        return ["get_index_weekly", "get_index_daily_range", "get_realtime_quotes",
                "get_tdx_index_5m", "get_index_amount_5m"]

    def get_stock_minutes(self, stock_code: str, trade_date: str, *, validate=None, can_request=None) -> DataResult:
        """沪深个股最近800根未复权1分钟（category=8），不与指数身份混用。

        成交量股、成交额元；源自协议原值，包括源返回的零成交分钟，消费方不得补行。
        调用方可提供窗口校验。当前节点校验失败时尝试下一节点。
        """
        source = 'tdx:get_security_bars:1min'
        try:
            if (not re.fullmatch(r'\d{6}\.(SH|SZ)',stock_code)
                    or date.fromisoformat(trade_date).isoformat()!=trade_date):
                raise ValueError()
        except (ValueError,TypeError):
            return DataResult(None,source,error='分钟请求代码或日期非法')
        try:
            from pytdx.hq import TdxHq_API
        except ImportError:
            return DataResult(None,source,error='pytdx不可用')
        preferred = getattr(self,'_minute_server',None)
        servers = ([preferred] if preferred else [])+[s for s in self._servers if s!=preferred]
        rejected = []
        for host,port in servers:
            if can_request is not None and not can_request():
                rejected.append('实时采集窗口已结束')
                break
            api = patch_tdx_hq_api_setup(TdxHq_API())
            try:
                if not api.connect(host,port,time_out=self._timeout):
                    rejected.append(f'{host}:{port} 连接失败')
                    continue
                if can_request is not None and not can_request():
                    rejected.append('实时采集窗口已结束')
                    break
                raw = api.get_security_bars(8,1 if stock_code.endswith('.SH') else 0,stock_code[:6],0,800)
                if not isinstance(raw,list) or not raw or len(raw)>800:
                    rejected.append(f'{host}:{port} K线响应空或非法')
                    continue
                rows,seen=[],set()
                for bar in raw:
                    stamp = bar['datetime']
                    t = datetime.strptime(stamp,'%Y-%m-%d %H:%M')
                    if t.strftime('%Y-%m-%d %H:%M')!=stamp or stamp in seen:
                        raise ValueError('invalid_timestamp')
                    seen.add(stamp)
                    if t.date().isoformat()!=trade_date:
                        continue
                    row=dict(ts_code=stock_code,trade_time=stamp+':00')
                    for key in ('open','high','low','close','vol','amount'):
                        value=bar[key]
                        if isinstance(value,bool):raise ValueError('invalid_number')
                        value=float(value)
                        if not math.isfinite(value) or value<0 or (key in ('open','high','low','close') and value==0):
                            raise ValueError('invalid_number')
                        if key in ('vol','amount') and value == _MINUTE_ZERO_SENTINEL:
                            row['raw_'+key]=value
                            value=0.0
                        if key=='vol' and 0<value<1:
                            raise ValueError('invalid_sub_share_volume')
                        row[key]=value
                    if not row['low']<=min(row['open'],row['close'])<=max(row['open'],row['close'])<=row['high']:
                        raise ValueError('invalid_ohlc')
                    rows.append(row)
                if rows:
                    if validate is not None:
                        try:
                            validate(rows)
                        except ValueError as exc:
                            try:
                                encoded = json.dumps(raw, sort_keys=True, allow_nan=False, separators=(',', ':'))
                                checksum = hashlib.sha256(encoded.encode()).hexdigest()
                            except (TypeError, ValueError):
                                checksum = '不可用'
                            rejected.append(f'{host}:{port} {exc}；节点原始K线SHA256={checksum}')
                            continue
                    self._minute_server=(host,port)
                    note = (f'未复权；vol股/amount元；请求绑定{stock_code}；节点{host}:{port}'
                            '；最近800根，未补行；首根可能含开盘竞价，按通达信分桶，不跨源逐分钟混用')
                    if rejected:
                        note += '；已拒绝节点：' + '；'.join(rejected)
                    return DataResult(sorted(rows,key=lambda r:r['trade_time']),source,timeliness=Timeliness.RECENT,
                                      note=note)
                rejected.append(f'{host}:{port} 无目标日分钟')
            except Exception as exc:
                # 错误不透出网络环境/凭据；节点失败有限回退，数据仍只取单节点原值。
                rejected.append(f'{host}:{port} 请求或分钟解析异常 {type(exc).__name__}')
            finally:
                try:api.disconnect()
                except Exception:pass
        error = '通达信分钟节点失败、数据非法或目标日超出近期窗口'
        if rejected:
            error += '；' + '；'.join(rejected)
        return DataResult(None,source,error=error)

    def get_realtime_quotes(self, codes: list[str], *, now: datetime | None = None) -> DataResult:
        """白名单指数最新分钟价；不以抓取时间填行情日期，不伪造昨收。"""
        normalized = list(dict.fromkeys(str(raw or "").strip().upper() for raw in codes or []))
        if not normalized or any(code not in _INTRADAY_CODES for code in normalized):
            return DataResult(None, self.name, error="tdx盘中快照仅支持880003.TDX平均股价 / 880823.TDX微盘股 / 881385.TDX银行")
        checked_at = shanghai_now(now)
        quotes, errors = [], []
        for code in normalized:
            def validate(bars):
                quote = _minute_quote(bars, code)
                fresh, reason, _ = quote_is_fresh(quote, checked_at)
                if not fresh:
                    raise ValueError(reason)
                return quote

            api, quote, error = self._connect(
                _KLINE_MINUTE, _MINUTE_COUNT, _INTRADAY_CODES[code][0], transform=validate,
                budget_seconds=_INTRADAY_BUDGET_SECONDS, socket_timeout=_INTRADAY_SOCKET_TIMEOUT,
            )
            if api is None:
                errors.append(f"{code}: {error}")
                continue
            try:
                quotes.append(quote)
            finally:
                try:
                    api.disconnect()
                except Exception as exc:
                    logger.debug("tdx分钟连接关闭失败: %s", exc)
        source = f"tdx:{normalized[0][:6]}_1min" if len(normalized) == 1 else "tdx:index_1min"
        return DataResult(quotes or None, source, timeliness=Timeliness.REALTIME,
                          error="; ".join(errors) if not quotes else "",
                          note="最新1分钟K线close，并非逐笔价；不提供昨收及当日累计量额" +
                               ("; " + "; ".join(errors) if errors else ""))

    def get_index_amount_5m(self, code, previous, today, cutoff, *, width=None):
        """两日同一响应。首选原生五分钟；失败再独立取一分钟，合用原五秒软预算。"""
        from services.index_volume_monitor.bar_archive import ENDS
        from services.index_volume_monitor.rules import INDEX_NAMES
        from .tdx_amount import minute_blocks, timestamp, values

        if code not in INDEX_NAMES or previous >= today or cutoff not in ENDS:
            return DataResult(None, self.name, error="invalid_request")
        if width is None:
            width = 15 if int(cutoff[-2:]) % 15 == 0 else 5
        if width not in (5, 15, 30) or (ENDS.index(cutoff) + 1) * 5 % width:
            return DataResult(None, self.name, error="invalid_window")
        market = 1 if code.endswith(".SH") else 0
        wanted = {f"{day} {t}" for day in (previous, today) for t in ENDS
                  if day == previous or t <= cutoff}

        def native(bars):
            selected, last = [], ""
            for row in bars:
                stamp = timestamp(row, code, market)
                if stamp[11:] not in ENDS:
                    raise ValueError("off_grid")
                if stamp <= last:
                    raise ValueError("duplicate_time" if stamp == last else "out_of_order")
                last = stamp
                if stamp in wanted:
                    selected.append(dict(ts_code=code, trade_time=stamp, period_minutes=5,
                                         amount_unit="CNY", **values(row)))
            if len(selected) != len(wanted):
                raise ValueError("missing_bars")
            return selected

        partial = []

        def aggregate(bars):
            rows = minute_blocks(bars, code, market, previous, today, cutoff, width)
            if len(rows) * 5 != 2 * width:
                # 优先另一个完整节点；没有时保留单一响应中可独立判定的短窗。
                if len(rows) > len(partial):
                    partial[:] = rows
                raise ValueError("missing_minutes")
            return rows

        deadline = monotonic() + _INTRADAY_BUDGET_SECONDS
        failures = []
        for category, count, transform, source in (
                (0, 128, native, "tdx:index_5min"), (8, 512, aggregate, "tdx:index_1min")):
            budget = deadline - monotonic()
            if budget <= 0:
                failures.append("budget_exhausted")
                break
            # 不记录原始异常、主站地址或响应内容。
            reason = "no_response"
            def checked(bars):
                nonlocal reason
                try:
                    return transform(bars)
                except ValueError as exc:
                    reason = str(exc)
                    raise
            api, rows, _ = self._connect(category, count, code[:6], transform=checked, market=market,
                                         budget_seconds=min(2.0, budget) if category == 0 else budget,
                                         socket_timeout=_INTRADAY_SOCKET_TIMEOUT)
            if api is not None:
                api.disconnect()
                if rows:
                    return DataResult(rows, source, timeliness=Timeliness.RECENT,
                                      note=failures[0] if failures else "")
            failures.append(reason)
        if partial:
            return DataResult(partial, "tdx:index_1min", timeliness=Timeliness.RECENT, note=failures[0])
        return DataResult(None, self.name, error=failures[-1], note=failures[0])

    def get_tdx_index_5m(self, code, days, cutoff):
        """取同一节点、沪市market=1的原生5分钟指数行情。保留请求身份和响应时间。"""
        from services.index_volume_monitor.bar_archive import ENDS
        if code not in (AVG_PRICE_CODE, MICROCAP_CODE) or not days or cutoff not in ENDS:
            return DataResult(None, self.name, error="通达信5分钟请求身份或截止时间无效")
        day = days[-1]
        wanted = {d + " " + t for d in days for t in ENDS if d != day or t <= cutoff}
        raw_code = code[:6]
        source = "tdx:index_5min"
        best = []
        best_score = (0, False, 0)

        def parse(bars, node):
            nonlocal best_score
            seen = set()
            selected = []
            previous = ""
            for row in bars:
                if (not isinstance(row, dict) or row.get("code", raw_code) != raw_code
                        or type(row.get("market", 1)) is not int or row.get("market", 1) != 1):
                    raise ValueError("通达信5分钟行身份与独立请求不符")
                stamp = row.get("datetime")
                if not isinstance(stamp, str):
                    raise ValueError("通达信5分钟源无时间")
                dt = datetime.strptime(stamp, "%Y-%m-%d %H:%M")
                if (dt.strftime("%Y-%m-%d %H:%M") != stamp or previous >= stamp
                        or dt.strftime("%H:%M") not in ENDS):
                    raise ValueError("通达信5分钟时间重复、倒序或非收盘网格")
                previous = stamp
                if stamp not in wanted:
                    continue
                vals = {}
                for field in ("open", "high", "low", "close"):
                    v = row.get(field)
                    if isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v) or v <= 0:
                        raise ValueError("通达信5分钟OHLC非正或非有限")
                    vals[field] = v
                if not vals["low"] <= min(vals["open"], vals["close"]) <= max(vals["open"], vals["close"]) <= vals["high"]:
                    raise ValueError("通达信5分钟OHLC范围错误")
                seen.add(stamp)
                selected.append({"ts_code":code, "trade_time":stamp, "period_minutes":5, "node":node, **vals})
            score = (sum(stamp.startswith(day + " ") for stamp in seen), day + " " + cutoff in seen,
                     len(selected))
            if score > best_score:
                best_score = score
                best[:] = selected
            if seen != wanted:
                raise ValueError(f"覆盖{len(seen)}/{len(wanted)}个应到槽")
            return selected

        # 800根为协议的有界近端深度；同一代码不混拼不同节点的即时回包。
        api, rows, error = self._connect(0, 800, raw_code, transform=parse, with_node=True,
                                         budget_seconds=_INTRADAY_BUDGET_SECONDS,
                                         socket_timeout=_INTRADAY_SOCKET_TIMEOUT)
        if api is not None:
            try:
                api.disconnect()
            except Exception as exc:
                logger.debug("tdx disconnect 失败: %s", exc)
        if rows or best:
            return DataResult(rows or best, source, note=error or "通达信原生5分钟K线")
        return DataResult(None, source, error=error or "通达信无已闭合5分钟K线")

    def _connect(self, category: int, count: int, code: str = _AVG_PRICE_CODE, transform=None,
                 *, budget_seconds: float | None = None, socket_timeout: float | None = None, with_node=False,
                 market=_TDX_MARKET_SH):
        """逐节点验证目标代码；可转换并校验响应，失败继续下一节点。"""
        try:
            from pytdx.hq import TdxHq_API
        except ImportError:
            return None, None, "pytdx 未安装（pip install pytdx）"
        connected = False
        validation_errors = set()
        deadline = monotonic() + budget_seconds if budget_seconds is not None else None
        for host, port in self._servers:
            remaining = deadline - monotonic() if deadline is not None else None
            if remaining is not None and remaining <= 0:
                validation_errors.add("盘中节点尝试预算耗尽")
                break
            timeout = self._timeout if socket_timeout is None else min(self._timeout, socket_timeout)
            if remaining is not None:
                timeout = min(timeout, remaining)
            api = patch_tdx_hq_api_setup(TdxHq_API(heartbeat=True))
            keep_connection = False
            try:
                if api.connect(host, port, time_out=timeout):
                    connected = True
                    # 5秒为节点尝试软预算；每个socket操作另有<=1秒超时。
                    # 已在途的握手可略跨预算，但不再启动下一次取数/节点尝试。
                    if deadline is not None and monotonic() >= deadline:
                        validation_errors.add("盘中节点尝试预算耗尽")
                        break
                    bars = api.get_index_bars(category, market, code, 0, count)
                    # 空响应无法证明节点提供此指数，可能是不支持该代码或源不可用；
                    # 保留“无有效数据”，不解释成已确认历史深度为0。非空浅历史才
                    # 标 insufficient_depth；两者都会换节点且全部失败时绝不返回成功。
                    if bars and transform is not None:
                        try:
                            bars = transform(bars, f"{host}:{port}") if with_node else transform(bars)
                        except ValueError as exc:
                            validation_errors.add(str(exc))
                            raise
                    if bars:
                        keep_connection = True
                        return api, bars, ""
                    logger.debug("tdx 节点 %s:%s 无 %s 有效数据，尝试下一个", host, port, code)
            except Exception as e:  # 单节点连接或取数失败不致命，退到下一个
                logger.debug("tdx 节点 %s:%s 失败: %s", host, port, e)
            finally:
                if not keep_connection:
                    try:
                        api.disconnect()
                    except Exception as e:
                        logger.debug("tdx 节点 %s:%s disconnect 失败: %s", host, port, e)
        if connected:
            detail = "; ".join(sorted(validation_errors))
            return None, None, f"所有可连接的通达信行情服务器均无 {code} 有效数据" + (f": {detail}" if detail else "")
        detail = "; ".join(sorted(validation_errors))
        return None, None, "所有通达信行情服务器连接失败" + (f": {detail}" if detail else "")

    def get_index_weekly(self, index_code: str, start_date: str, end_date: str) -> DataResult:
        if index_code != "avg_price":
            return DataResult(
                data=None, source=self.name,
                error="tdx provider 仅支持 avg_price（通达信 880003 平均股价）",
            )
        api, bars, err = self._connect(_KLINE_WEEKLY, _WEEKLY_COUNT)
        if api is None:
            return DataResult(data=None, source=self.name, error=err)
        try:
            sd = start_date.replace("-", "")
            ed = end_date.replace("-", "")
            rows = []
            for b in bars:
                # pytdx datetime 形如 '2026-05-29 15:00'，取日期段归一化为 YYYYMMDD
                td = str(b.get("datetime", "")).split()[0].replace("-", "")[:8]
                if not (len(td) == 8 and td.isdigit()):
                    continue
                if td < sd or td > ed:  # 钳到调用方请求窗口内
                    continue
                close = b.get("close")
                if close is None:
                    continue
                rows.append({
                    "trade_date": td,
                    "close": float(close),
                    "open": float(b.get("open", close)),
                    "high": float(b.get("high", close)),
                    "low": float(b.get("low", close)),
                })
            if not rows:
                return DataResult(data=None, source=self.name, error="tdx 880003 周线窗口内无有效行")
            return DataResult(
                data=rows, source="tdx:880003_weekly",
                confidence=Confidence.HIGH, timeliness=Timeliness.HISTORICAL,
            )
        except Exception as e:
            return DataResult(data=None, source=self.name, error=f"tdx 880003 取数异常: {e}")
        finally:
            try:
                api.disconnect()
            except Exception as e:
                logger.debug("tdx disconnect 失败: %s", e)

    def get_index_daily_range(self, index_code: str, start_date: str, end_date: str) -> DataResult:
        """最近800根日线按请求窗口过滤；来源身份固定，不回退到其他指数。"""
        code = _DAILY_CODES.get(index_code)
        if code is None:
            return DataResult(data=None, source=self.name,
                              error="tdx 日线仅支持 avg_price / 880823.TDX / 881385.TDX")
        source = f"tdx:{code}_daily"
        try:
            sd = date.fromisoformat(start_date).isoformat()
            ed = date.fromisoformat(end_date).isoformat()
            if sd > ed:
                raise ValueError("start_date 晚于 end_date")
        except ValueError as exc:
            return DataResult(data=None, source=source, error=str(exc))
        api, rows, err = self._connect(
            _KLINE_DAILY, _DAILY_COUNT, code,
            transform=lambda bars: _daily_rows(bars, index_code, sd, ed),
            **({"budget_seconds": _INTRADAY_BUDGET_SECONDS,
                "socket_timeout": _INTRADAY_SOCKET_TIMEOUT} if index_code == BANK_CODE else {}),
        )
        if api is None:
            return DataResult(data=None, source=source, error=err)
        try:
            return DataResult(data=rows, source=source,
                              confidence=Confidence.HIGH, timeliness=Timeliness.HISTORICAL)
        finally:
            try:
                api.disconnect()
            except Exception as exc:
                logger.debug("tdx disconnect 失败: %s", exc)
