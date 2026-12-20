"""东方财富指数行情和机构调研。报价只接受显式注册的指数。"""
from __future__ import annotations

import math
import re
import socket
from http.client import RemoteDisconnected
from dataclasses import dataclass
from datetime import date, datetime, time
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

from datetime import date as dt_date
import logging
import threading
import time as clock
from typing import Any

import requests
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

from .base import Confidence, DataProvider, DataResult, DataType, Timeliness


QUOTE_URL = "https://push2.eastmoney.com/api/qt/stock/get"
REQUEST_TIMEOUT = 8
MAX_ATTEMPTS = 2
INSTRUMENTS = {"932000.CSI": ("2.932000", "中证2000")}
FIELDS = "f43,f44,f45,f46,f47,f48,f57,f58,f59,f60,f86"
SHANGHAI = ZoneInfo("Asia/Shanghai")
INDEX_KLINE_URL = "https://push2his.eastmoney.com/api/qt/stock/kline/get"
INDEX_KLINE_BACKUP_URL = "https://7.push2his.eastmoney.com/api/qt/stock/kline/get"
INTRADAY_INSTRUMENTS = {
    "000001.SH": ("1.000001", "上证指数"),
    "399001.SZ": ("0.399001", "深证成指"),
    "399006.SZ": ("0.399006", "创业板指"),
    "000688.SH": ("1.000688", "科创50"),
}


@dataclass
class IndexBarResult(DataResult):
    transport_attempts: tuple = ()


def _configured_kline_proxy(url=INDEX_KLINE_URL):
    """只为固定行情 URL 读取该进程已配置且未排除的代理。"""
    from requests.utils import get_environ_proxies, select_proxy

    try:
        value = select_proxy(url, get_environ_proxies(url))
        if value:
            parsed = urlsplit(value)
            # 访问 port 会校验非数字及越界端口。无显式端口时按协议默认值连接。
            if parsed.scheme in ("http", "https") and parsed.hostname and parsed.port != 0:
                return value
    except (OSError, TypeError, ValueError):
        pass
    return None


def _connection_detail(exc):
    """只输出固定类别，保留原 connection_error 供定向补查识别。"""
    for _ in range(8):
        if isinstance(exc, requests.exceptions.ProxyError):
            return "proxy"
        if isinstance(exc, socket.gaierror):
            return "dns"
        if isinstance(exc, RemoteDisconnected):
            return "remote_close"
        if isinstance(exc, ConnectionResetError):
            return "reset"
        if isinstance(exc, ConnectionRefusedError):
            return "refused"
        exc = exc.__cause__ or exc.__context__
        if exc is None:
            break
    return None


def _request_failure(exc):
    """只保留错误类别和 HTTP 状态，异常正文可能含 URL、请求参数或凭据。"""
    from requests import exceptions as errors

    if isinstance(exc, errors.HTTPError):
        status = getattr(exc.response, "status_code", None)
        return f"http_{status}" if type(status) is int and 100 <= status <= 599 else "http_error"
    if isinstance(exc, errors.SSLError):
        return "tls_error"
    if isinstance(exc, (errors.Timeout, TimeoutError)):
        return "timeout"
    if isinstance(exc, ValueError):
        return "json_decode_error"
    # RequestException 也是 OSError；重定向、内容解码等错误并非网络断连。
    if isinstance(exc, errors.RequestException) and not isinstance(exc, errors.ConnectionError):
        return "request_error"
    if isinstance(exc, (errors.ConnectionError, OSError)):
        return "connection_error"
    return "request_error"


def _parse_index_bars(payload: object, code: str, start_date: str, end_date: str, *, period_minutes: int = 15) -> list[dict]:
    if type(period_minutes) is not int or period_minutes not in (5,15):
        raise ValueError("指数K线周期仅支持5/15分钟")
    if not isinstance(payload, dict) or type(payload.get("rc")) is not int or payload["rc"] != 0:
        raise ValueError("指数K线信封非法")
    data = payload.get("data")
    secid, name = INTRADAY_INSTRUMENTS[code]
    if (not isinstance(data, dict) or data.get("code") != code[:6]
            or data.get("name") != name or type(data.get("market")) is not int
            or data["market"] != int(secid[0])):
        raise ValueError("指数K线身份错位")
    lines = data.get("klines")
    if not isinstance(lines, list) or not lines or len(lines) > 128:
        raise ValueError("指数K线为空或超过有界深度")
    out, previous = [], None
    for line in lines:
        if not isinstance(line, str) or len(line.split(",")) != 7:
            raise ValueError("指数K线行格式非法")
        stamp, *values = line.split(",")
        try:
            dt = datetime.strptime(stamp, "%Y-%m-%d %H:%M")
        except ValueError:
            raise ValueError("指数K线时间格式非法") from None
        t = dt.time()
        if (dt.strftime("%Y-%m-%d %H:%M") != stamp or dt.minute % period_minutes
                or not (time(9,30+period_minutes) <= t <= time(11,30) or time(13,period_minutes) <= t <= time(15))
                or previous is not None and dt <= previous):
            raise ValueError("指数K线时间重复、倒序或不在指定周期收盘网格")
        previous = dt
        open_, close, high, low, volume = [_number(v) for v in values[:5]]
        amount = values[5]
        # 货币保留源十进制值，不用二进制浮点数判断放量的严格边界。
        if not re.fullmatch(r"\d{1,18}(?:\.\d{1,8})?", amount):
            raise ValueError("指数成交额非法")
        if min(open_,close,high,low) <= 0 or volume < 0 or not low <= min(open_,close) <= max(open_,close) <= high:
            raise ValueError("指数K线OHLC或成交量非法")
        if start_date <= dt.date().isoformat() <= end_date:
            out.append({"ts_code":code, "trade_time":stamp, "period_minutes":period_minutes,
                        "amount":amount, "amount_unit":"CNY", "open":open_,
                        "close":close, "high":high, "low":low, "volume":volume})
    if not out:
        raise ValueError("请求日期内无指数K线")
    return out


def _number(raw: object) -> float:
    if isinstance(raw, bool):
        raise ValueError("布尔值不是行情数值")
    try:
        value = float(raw)
    except (TypeError, ValueError, OverflowError) as exc:
        raise ValueError("行情数值缺失或非法") from exc
    if not math.isfinite(value):
        raise ValueError("行情数值非有限")
    return value


def _parse_quote(payload: object, code: str) -> dict:
    if code not in INSTRUMENTS:
        raise ValueError("未注册的指数身份")
    if not isinstance(payload, dict) or type(payload.get("rc")) is not int or payload["rc"] != 0:
        raise ValueError("东方财富行情信封失败或非法")
    data = payload.get("data")
    if not isinstance(data, dict):
        raise ValueError("东方财富行情为空")
    _, expected_name = INSTRUMENTS[code]
    if (data.get("f57") != code[:6]
            or str(data.get("f58") or "").strip() != expected_name):
        raise ValueError("东方财富指数代码或名称错位")
    decimals = _number(data.get("f59"))
    if not decimals.is_integer() or not 0 <= decimals <= 8:
        raise ValueError("行情小数位非法")
    # fltt=2 返回已按小数位还原的点位，不能再次除以10**f59。
    price, pre_close, open_, high, low = [
        _number(data.get(key)) for key in ("f43", "f60", "f46", "f44", "f45")
    ]
    volume, amount = [_number(data.get(key)) for key in ("f47", "f48")]
    if min(price, pre_close, open_, high, low) <= 0 or min(volume, amount) < 0:
        raise ValueError("行情价格或量额非法")
    if not low <= min(price, open_) <= max(price, open_) <= high:
        raise ValueError("行情高低价与最新价冲突")
    epoch = _number(data.get("f86"))
    if epoch <= 0 or not epoch.is_integer():
        raise ValueError("行情时间戳非法")
    quoted_at = datetime.fromtimestamp(epoch, SHANGHAI)
    # 不以抓取时间代替行情时间；当日/10分钟新鲜度仍由监控服务严格检查。
    return {
        "code": code, "name": expected_name, "price": price, "pre_close": pre_close,
        "pct_chg": round((price / pre_close - 1) * 100, 4),
        "open": open_, "high": high, "low": low,
        "volume": volume * 100,  # 东方财富手 -> 统一实时报价的股
        "amount": amount,  # 元
        "quote_date": quoted_at.date().isoformat(),
        "quote_time": quoted_at.time().isoformat(),
    }


logger = logging.getLogger(__name__)

EASTMONEY_DATACENTER_URL = "https://datacenter-web.eastmoney.com/api/data/v1/get"
EASTMONEY_SURVEY_SOURCE = "eastmoney:RPT_ORG_SURVEYNEW"

_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
    ),
    "Referer": "https://data.eastmoney.com/",
}

_SURVEY_SUMMARY_COLUMNS = (
    "SECURITY_CODE,SECURITY_NAME_ABBR,NOTICE_DATE,RECEIVE_START_DATE,"
    "RECEIVE_END_DATE,SUM,RECEIVE_WAY_EXPLAIN,RECEIVE_PLACE,RECEPTIONIST"
)
_SURVEY_DETAIL_COLUMNS = (
    f"{_SURVEY_SUMMARY_COLUMNS},RECEIVE_OBJECT,ORG_TYPE,INVESTIGATORS,NUMBERNEW"
)

_EM_LOCK = threading.Lock()
_LAST_EM_TS = 0.0

_SH_A_PREFIXES = ("600", "601", "603", "605", "688", "689")
_SZ_A_PREFIXES = ("000", "001", "002", "003", "300", "301")
_BJ_A_PREFIXES = ("43", "82", "83", "87", "88", "89", "92")


def _infer_a_share_exchange(digits: str) -> str | None:
    if digits.startswith(_BJ_A_PREFIXES):
        return "BJ"
    if digits.startswith(_SH_A_PREFIXES):
        return "SH"
    if digits.startswith(_SZ_A_PREFIXES):
        return "SZ"
    return None


def _norm_iso_date(raw: str) -> str:
    text = str(raw or "").strip()
    if re.fullmatch(r"[0-9]{8}", text):
        text = f"{text[:4]}-{text[4:6]}-{text[6:8]}"
    elif not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", text):
        raise ValueError(f"非法日期格式: {raw!r}（需要 YYYY-MM-DD 或 YYYYMMDD）")
    dt_date.fromisoformat(text)
    return text


def _norm_a_code(raw: str) -> tuple[str, str]:
    """将 A 股代码严格规范为 (6位纯数字, ts_code)，拦截跨所错配与非 A 股号段。"""
    text = str(raw or "").strip().upper()
    m_prefix = re.fullmatch(r"(SH|SZ|BJ)([0-9]{6})", text)
    m_suffix = re.fullmatch(r"([0-9]{6})\.(SH|SZ|BJ|XSHG|XSHE)", text)
    m_plain = re.fullmatch(r"([0-9]{6})", text)

    explicit_exch: str | None = None
    if m_prefix:
        explicit_exch, digits = m_prefix.group(1), m_prefix.group(2)
    elif m_suffix:
        digits = m_suffix.group(1)
        explicit_exch = {"SH": "SH", "XSHG": "SH", "SZ": "SZ", "XSHE": "SZ", "BJ": "BJ"}[m_suffix.group(2)]
    elif m_plain:
        digits = m_plain.group(1)
    else:
        raise ValueError(f"非法 6 位股票代码: {raw!r}")

    inferred = _infer_a_share_exchange(digits)
    if inferred is None:
        raise ValueError(f"不支持的 A 股代码号段: {raw!r}")
    if explicit_exch is not None and explicit_exch != inferred:
        raise ValueError(f"交易所与代码号段冲突: {raw!r}（期望 {inferred}，实际 {explicit_exch}）")
    return digits, f"{digits}.{inferred}"


def _to_ts_code_from_digits(digits: str) -> str:
    d = str(digits or "").strip()
    if len(d) != 6 or not d.isdigit():
        return d
    exch = _infer_a_share_exchange(d)
    return f"{d}.{exch}" if exch else d


def _parse_em_day(raw: Any) -> str:
    text = str(raw or "").strip()
    if len(text) < 10:
        return ""
    candidate = text[:10]
    if not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", candidate):
        return ""
    try:
        dt_date.fromisoformat(candidate)
    except ValueError:
        return ""
    return candidate


def _survey_count(raw: Any, field: str) -> int:
    """机构数和分页计数只接受明确的非负整数。"""
    if isinstance(raw, float) and raw.is_integer():
        raw = int(raw)
    if not re.fullmatch(r"[0-9]+", str(raw).strip()):
        raise ValueError(f"调研{field}缺失或无效")
    return int(raw)


def _build_session() -> requests.Session:
    session = requests.Session()
    retry = Retry(
        total=3,
        connect=3,
        read=3,
        status=3,
        status_forcelist=(429, 500, 502, 503, 504),
        backoff_factor=0.5,
        allowed_methods=frozenset({"GET"}),
        raise_on_status=False,
    )
    adapter = HTTPAdapter(max_retries=retry, pool_connections=2, pool_maxsize=2)
    session.mount("https://", adapter)
    session.mount("http://", adapter)
    session.headers.update(_HEADERS)
    return session


class EastmoneyProvider(DataProvider):
    name = "eastmoney"
    priority = 7

    def __init__(self, config: dict | None = None):
        super().__init__(config)
        self.timeout: tuple[float, float] = (
            float(self.config.get("connect_timeout", 5.0)),
            float(self.config.get("read_timeout", 15.0)),
        )
        interval = float(self.config.get("min_interval", 0.35))
        if not math.isfinite(interval) or interval < 0:
            raise ValueError("min_interval 必须为非负有限数")
        self.min_interval: float = interval
        self.page_size: int = min(max(int(self.config.get("page_size", 500)), 50), 500)

    def initialize(self) -> bool:
        try:
            import requests  # noqa: F401
        except ImportError:
            self._initialized = False
            return False
        self._initialized = True
        return True

    def get_capabilities(self) -> list[str]:
        return ["get_realtime_quotes", "get_index_intraday_bars", "get_institution_surveys"]

    def get_index_intraday_bars(self, index_code: str, start_date: str, end_date: str, *, period_minutes: int = 15,
                                max_attempts: int = MAX_ATTEMPTS) -> DataResult:
        code = str(index_code or "").strip().upper()
        if code not in INTRADAY_INSTRUMENTS:
            return DataResult(None, self.name, error="未注册的盘中宽基指数")
        source = f"eastmoney:index_{period_minutes}min"
        if type(max_attempts) is not int or not 1 <= max_attempts <= MAX_ATTEMPTS:
            return DataResult(None, source, error="指数K线请求次数无效")
        if type(period_minutes) is not int or period_minutes not in (5,15):
            return DataResult(None, source, error="指数K线周期仅支持5/15分钟")
        try:
            sd, ed = date.fromisoformat(start_date), date.fromisoformat(end_date)
        except (TypeError, ValueError):
            return DataResult(None, source, error="指数K线日期格式非法")
        if sd > ed:
            return DataResult(None, source, error="指数K线起止日期倒置")
        # 盘中保持已验证的滚动请求。历史补采则让服务端按目标日取数，再核验回包日期。
        date_params = {"end": "20500101"}
        if ed < datetime.now(SHANGHAI).date():
            date_params = {"beg": sd.strftime("%Y%m%d"), "end": ed.strftime("%Y%m%d")}
        attempts = []
        url = INDEX_KLINE_URL
        transport = {"route": "direct"}
        try:
            with self._make_session() as session:
                failures = []
                if period_minutes == 5 and sd < ed:
                    session.max_redirects = 0
                for attempt in range(max_attempts):
                    try:
                        response = session.get(url, params={
                            "secid": INTRADAY_INSTRUMENTS[code][0], "klt":str(period_minutes), "fqt":"0",
                            "lmt":"128", **date_params,
                            "fields1":"f1,f2,f3,f4,f5,f6",
                            "fields2":"f51,f52,f53,f54,f55,f56,f57",
                        }, timeout=(2,3))
                        response.raise_for_status()
                        payload = response.json()
                        break
                    except Exception as exc:
                        reason = _request_failure(exc)
                        failures.append(reason)
                        failed = {**transport, "outcome": reason}
                        if reason == "connection_error":
                            detail = _connection_detail(exc)
                            if detail:
                                failed["detail"] = detail
                        attempts.append(failed)
                        if attempt == max_attempts-1:
                            return IndexBarResult(None, source, source_url=url,
                                                  error="指数K线请求失败：" + " → ".join(failures),
                                                  transport_attempts=tuple(attempts))
                        if period_minutes == 5 and reason in ("connection_error", "timeout", "http_502", "http_503", "http_504"):
                            # 双日同窗请求仅在原重试预算内切换东财节点。单日归档仍走原地址。
                            if sd < ed:
                                url = INDEX_KLINE_BACKUP_URL
                                transport["endpoint"] = "eastmoney_7"
                            proxy = _configured_kline_proxy(url)
                            if proxy:
                                transport["route"] = "configured_proxy"
                                session.proxies = {"https": proxy}
                                session.max_redirects = 0
            try:
                rows = _parse_index_bars(payload,code,str(sd),str(ed),period_minutes=period_minutes)
            except ValueError as exc:
                attempts.append({**transport, "outcome": "payload_invalid"})
                return IndexBarResult(None, source, source_url=url, error=f"payload_invalid：{exc}",
                                      transport_attempts=tuple(attempts))
            attempts.append({**transport, "outcome": "valid_bars"})
            return IndexBarResult(rows, source, source_url=url, timeliness=Timeliness.RECENT,
                                  transport_attempts=tuple(attempts))
        except Exception as exc:
            return IndexBarResult(None, source, source_url=url,
                                  error=f"指数K线会话失败：{_request_failure(exc)}", transport_attempts=tuple(attempts))

    def _make_session(self):
        import requests
        session = requests.Session()
        session.trust_env = False
        session.headers.update({"User-Agent": "Mozilla/5.0", "Referer": "https://quote.eastmoney.com/"})
        return session

    def _fetch_one(self, session, secid: str) -> dict:
        for attempt in range(MAX_ATTEMPTS):
            try:
                response = session.get(QUOTE_URL, params={
                    "secid": secid, "fields": FIELDS, "fltt": "2", "invt": "2",
                }, timeout=REQUEST_TIMEOUT)
                response.raise_for_status()
                return response.json()
            except Exception as exc:
                if attempt == MAX_ATTEMPTS - 1:
                    raise RuntimeError(f"东方财富连续{MAX_ATTEMPTS}次请求失败: {type(exc).__name__}") from exc
        raise AssertionError("unreachable")

    def get_realtime_quotes(self, codes: list[str]) -> DataResult:
        normalized = list(dict.fromkeys(str(raw or "").strip().upper() for raw in codes or []))
        valid = [code for code in normalized if code in INSTRUMENTS]
        notes = [f"{code}(不支持的指数代码)" for code in normalized if code not in INSTRUMENTS]
        if not valid:
            return DataResult(data=None, source=self.name, error="无有效东方财富指数代码", note="; ".join(notes))
        quotes = []
        try:
            with self._make_session() as session:
                for code in valid:
                    try:
                        quotes.append(_parse_quote(self._fetch_one(session, INSTRUMENTS[code][0]), code))
                    except (ValueError, TypeError, RuntimeError, OverflowError, OSError) as exc:
                        notes.append(f"{code}({exc})")
        except Exception as exc:
            return DataResult(data=None, source=self.name, error=f"行情会话失败: {type(exc).__name__}")
        if not quotes:
            return DataResult(data=None, source=self.name, source_url=QUOTE_URL,
                              error="全部东方财富指数无有效行情", note="; ".join(notes))
        return DataResult(data=quotes, source="eastmoney:quote", source_url=QUOTE_URL,
                          timeliness=Timeliness.REALTIME, note="; ".join(notes))

    def _throttled_get(self, session: requests.Session, params: dict[str, Any]) -> dict[str, Any]:
        global _LAST_EM_TS
        with _EM_LOCK:
            if self.min_interval > 0:
                wait = self.min_interval - (clock.monotonic() - _LAST_EM_TS)
                if wait > 0:
                    clock.sleep(wait)
            try:
                resp = session.get(EASTMONEY_DATACENTER_URL, params=params, timeout=self.timeout)
            finally:
                _LAST_EM_TS = clock.monotonic()
        if resp.status_code != 200:
            raise RuntimeError(f"东财数据中心返回 HTTP {resp.status_code}")
        try:
            body = resp.json()
        except ValueError as exc:
            raise RuntimeError("东财数据中心返回非 JSON 响应") from exc
        if not isinstance(body, dict):
            raise RuntimeError("东财数据中心响应格式异常")
        # code == 9201 通常表示查询结果为空集，而非服务报错
        if body.get("success") is False and body.get("code") != 9201:
            raise RuntimeError(f"东财数据中心返回错误: {body.get('message') or body.get('code')}")
        return body

    def get_institution_surveys(
        self,
        start_date: str,
        end_date: str,
        *,
        stock_code: str | None = None,
        detail: bool = False,
        limit: int = 2000,
    ) -> DataResult:
        """按公告日区间拉取机构调研记录（支持汇总模式与单票逐机构明细）。"""
        try:
            start_iso = _norm_iso_date(start_date)
            end_iso = _norm_iso_date(end_date)
            if start_iso > end_iso:
                raise ValueError(f"start_date({start_iso}) 晚于 end_date({end_iso})")
            if not isinstance(limit, int) or isinstance(limit, bool) or limit < 1 or limit > 10000:
                raise ValueError("limit 必须在 1..10000 之间")
            code_digits = None
            target_ts_code = None
            if stock_code is not None and str(stock_code).strip():
                code_digits, target_ts_code = _norm_a_code(stock_code)
        except ValueError as exc:
            return DataResult(data=None, source=EASTMONEY_SURVEY_SOURCE, error=str(exc))

        filter_parts = ['(IS_SOURCE="1")']
        if not detail:
            filter_parts.append('(NUMBERNEW="1")')
        if code_digits is not None:
            filter_parts.append(f'(SECURITY_CODE="{code_digits}")')
        filter_parts.append(f"(NOTICE_DATE>='{start_iso}')")
        filter_parts.append(f"(NOTICE_DATE<='{end_iso}')")
        filter_str = "".join(filter_parts)

        sort_cols = (
            "NOTICE_DATE,SECURITY_CODE,RECEIVE_START_DATE,NUMBERNEW"
            if detail
            else "NOTICE_DATE,SECURITY_CODE,RECEIVE_START_DATE"
        )
        sort_types = "-1,1,-1,1" if detail else "-1,1,-1"
        columns = _SURVEY_DETAIL_COLUMNS if detail else _SURVEY_SUMMARY_COLUMNS
        source_url = f"{EASTMONEY_DATACENTER_URL}?reportName=RPT_ORG_SURVEYNEW"

        # 整次查询固定 pageSize，禁止动态缩小 pageSize 导致后端 (page-1)*pageSize 偏移错位
        fixed_page_size = min(self.page_size, limit)

        session = _build_session()
        try:
            collected: list[dict[str, Any]] = []
            seen_raw_rows = 0
            total_count = 0
            pages = 1
            page = 1
            hit_limit = False

            while page <= pages:
                body = self._throttled_get(
                    session,
                    {
                        "reportName": "RPT_ORG_SURVEYNEW",
                        "columns": columns,
                        "filter": filter_str,
                        "sortColumns": sort_cols,
                        "sortTypes": sort_types,
                        "pageNumber": page,
                        "pageSize": fixed_page_size,
                    },
                )
                result = body.get("result")
                if page == 1 and body.get("code") == 9201 and result is None:
                    break
                if not isinstance(result, dict) or not isinstance(result.get("data"), list):
                    raise ValueError("调研分页缺少有效数据列表")
                batch = result["data"]
                count = _survey_count(result.get("count"), "总数")
                if page == 1 and count == 0 and not batch:
                    break
                page_count = _survey_count(result.get("pages"), "页数")
                if not page_count or not batch or seen_raw_rows + len(batch) > count:
                    raise ValueError("调研分页与总数不一致")
                if page == 1:
                    total_count, pages = count, page_count
                elif (count, page_count) != (total_count, pages):
                    raise ValueError("调研分页期间总数或页数变化")

                for r in batch:
                    if len(collected) >= limit:
                        hit_limit = True
                        break
                    if not isinstance(r, dict):
                        raise ValueError("调研行格式异常")
                    seen_raw_rows += 1
                    sec_code = str(r.get("SECURITY_CODE") or "").strip()
                    if code_digits is not None and sec_code != code_digits:
                        raise ValueError("调研证券与请求不符")
                    notice_day = _parse_em_day(r.get("NOTICE_DATE"))
                    if not notice_day or not (start_iso <= notice_day <= end_iso):
                        raise ValueError("调研披露日期与请求不符")
                    row: dict[str, Any] = {
                        "code": sec_code,
                        "ts_code": _to_ts_code_from_digits(sec_code),
                        "name": str(r.get("SECURITY_NAME_ABBR") or "").strip(),
                        "notice_date": notice_day,
                        "survey_date": _parse_em_day(r.get("RECEIVE_START_DATE")),
                        "survey_end": _parse_em_day(r.get("RECEIVE_END_DATE")),
                        "org_count": _survey_count(r.get("SUM"), "机构数"),
                        "survey_way": str(r.get("RECEIVE_WAY_EXPLAIN") or "").strip(),
                        "place": str(r.get("RECEIVE_PLACE") or "").strip(),
                        "receptionist": str(r.get("RECEPTIONIST") or "").strip(),
                    }
                    if detail:
                        row["org_name"] = str(r.get("RECEIVE_OBJECT") or "").strip()
                        row["org_type"] = str(r.get("ORG_TYPE") or "").strip()
                        row["investigators"] = str(r.get("INVESTIGATORS") or "").strip()
                    collected.append(row)

                if hit_limit or len(collected) >= limit:
                    break
                if len(batch) < fixed_page_size:
                    break
                page += 1

            truncated = total_count > seen_raw_rows
            payload = {
                "start_date": start_iso,
                "end_date": end_iso,
                "stock_code": target_ts_code,
                "detail": detail,
                "total_count": total_count,
                "seen_raw_rows": seen_raw_rows,
                "returned_count": len(collected),
                "truncated": truncated,
                "records": collected,
            }
            return DataResult(
                data=payload,
                source=EASTMONEY_SURVEY_SOURCE,
                source_url=source_url,
                data_type=DataType.FACT,
                confidence=Confidence.HIGH,
                timeliness=Timeliness.RECENT,
                note="truncated=True 表示超过 limit 截断" if truncated else "",
            )
        except (ValueError, RuntimeError, requests.RequestException) as exc:
            return DataResult(
                data=None,
                source=EASTMONEY_SURVEY_SOURCE,
                source_url=source_url,
                error=f"{type(exc).__name__}: {exc}",
            )
        finally:
            session.close()
