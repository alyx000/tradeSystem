"""
腾讯分笔成交 provider

直连腾讯行情快照（https://qt.gtimg.cn/q=）与成交明细接口
（https://web.ifzq.gtimg.cn/appstock/app/dealinfo/getMingxiV2），
获取最近一个交易日的全部分笔成交（约 3 秒一笔的 Level-1 分笔，非 Level-2 逐笔）。

核心边界与校验：
- 仅支持沪深 A 股（主板/创业板/科创板）与 ETF（显式号段白名单校验）；
  北交所、指数、B 股、债券及跨所错配畸形代码直接 fail-closed。
- 只保留最近 1 个交易日，不支持历史回补；若调用方指定 trade_date 且与源交易日不符，直接失败。
- 腾讯后台存在多份略有差异的分笔副本，通过整秒分界接头拼接避免页间重发或漏笔，重编 seq 并记录跳号。
- 收盘后/午休（前后快照成交额一致）强制核对连续竞价段（<=15:00:59）成交额与快照误差；
  盘中非静态快照执行区间上下界对账保护；
  15:31 之后且盘后快照一致时进一步核对盘后定价段（>15:00:59）成交额，输出 complete（True/False/None）。
- 科创板 volume 在腾讯明细中被取整为手，统计成交额请以 amount 为准。
"""
from __future__ import annotations

from datetime import date as dt_date
import logging
import math
import re
import time
from typing import Any

import requests
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

from .base import Confidence, DataProvider, DataResult, DataType, Timeliness

logger = logging.getLogger(__name__)

TENCENT_TICK_URL = "https://web.ifzq.gtimg.cn/appstock/app/dealinfo/getMingxiV2"
TENCENT_QT_URL = "https://qt.gtimg.cn/q="
TENCENT_TICK_SOURCE = "tencent:getMingxiV2"

_TICK_BATCH = 100
_TICK_OVERLAP = 20
_TICK_ANCHOR = 5
_TICK_RETRIES = 5
_TICK_MAX_CALLS = 400
_TICK_SESSION_END = "15:00:59"

_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
    ),
    "Referer": "https://gu.qq.com/",
}

_PREFIX_EXCHANGE_MAP = {
    "SH": "sh",
    "XSHG": "sh",
    "SZ": "sz",
    "XSHE": "sz",
    "BJ": "bj",
}
_EXCHANGE_SUFFIX_MAP = {"sh": "SH", "sz": "SZ", "bj": "BJ"}

# 显式白名单号段：仅放行沪深 A 股与 ETF，阻断指数/北交所/B股/债券/跨所错配码
_SH_A_SHARE_PREFIXES = ("600", "601", "603", "605", "688", "689")
_SH_ETF_PREFIXES = ("51", "56", "58")
_SZ_A_SHARE_PREFIXES = ("000", "001", "002", "003", "300", "301")
_SZ_ETF_PREFIXES = ("159",)


def _infer_supported_exchange(digits: str) -> str | None:
    if digits.startswith(_SH_A_SHARE_PREFIXES) or digits.startswith(_SH_ETF_PREFIXES):
        return "sh"
    if digits.startswith(_SZ_A_SHARE_PREFIXES) or digits.startswith(_SZ_ETF_PREFIXES):
        return "sz"
    return None


def is_etf_ts_code(ts_code: str) -> bool:
    """判断规范化的 ts_code 是否为沪深 ETF（价格精度通常为 3 位小数）。"""
    digits, _, exch = str(ts_code or "").upper().partition(".")
    if exch == "SH":
        return digits.startswith(_SH_ETF_PREFIXES)
    if exch == "SZ":
        return digits.startswith(_SZ_ETF_PREFIXES)
    return False


def normalize_tencent_symbol(raw_code: str) -> tuple[str, str]:
    """将常见代码格式规范为 (ts_code, tencent_symbol)。

    支持：600519 / 600519.SH / SH600519 / sh600519 / 600519.XSHG / 510300 / 159915。
    北交所、指数、B 股、债券、跨所错配及畸形代码一律抛出 ValueError。
    """
    raw = str(raw_code or "").strip()
    if not raw:
        raise ValueError("股票代码不能为空")

    upper = raw.upper()
    explicit_prefix: str | None = None
    digits: str | None = None

    m_prefix = re.fullmatch(r"(SH|SZ|BJ)([0-9]{6})", upper)
    m_suffix = re.fullmatch(r"([0-9]{6})\.(SH|SZ|BJ|XSHG|XSHE)", upper)
    m_plain = re.fullmatch(r"([0-9]{6})", upper)

    if m_prefix:
        explicit_prefix = _PREFIX_EXCHANGE_MAP[m_prefix.group(1)]
        digits = m_prefix.group(2)
    elif m_suffix:
        digits = m_suffix.group(1)
        explicit_prefix = _PREFIX_EXCHANGE_MAP[m_suffix.group(2)]
    elif m_plain:
        digits = m_plain.group(1)
    else:
        raise ValueError(
            f"无法将 {raw!r} 解析为 6 位证券代码（支持 600519 / 600519.SH / sh600519 / 600519.XSHG）"
        )

    assert digits is not None
    if explicit_prefix == "bj" or digits.startswith(("43", "82", "83", "87", "88", "89", "92")):
        raise ValueError(f"腾讯分笔不支持北交所标的: {raw}")

    if (explicit_prefix == "sh" and digits.startswith("000")) or (
        explicit_prefix == "sz" and digits.startswith("399")
    ):
        raise ValueError(f"腾讯分笔不支持指数: {explicit_prefix}{digits}")

    inferred = _infer_supported_exchange(digits)
    if inferred is None:
        raise ValueError(f"腾讯分笔仅支持沪深 A 股与 ETF，不支持该代码号段: {raw}")

    if explicit_prefix is not None and explicit_prefix != inferred:
        raise ValueError(
            f"交易所前缀与代码号段冲突: {raw}（期望 {inferred.upper()}，实际 {explicit_prefix.upper()}）"
        )

    prefix = inferred
    ts_code = f"{digits}.{_EXCHANGE_SUFFIX_MAP[prefix]}"
    return ts_code, f"{prefix}{digits}"


def normalize_trade_date(value: str | None) -> str | None:
    """校验并规范为真实日历日期 YYYY-MM-DD。"""
    if value is None or not str(value).strip():
        return None
    text = str(value).strip()
    if re.fullmatch(r"[0-9]{8}", text):
        text = f"{text[:4]}-{text[4:6]}-{text[6:8]}"
    elif not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", text):
        raise ValueError(f"非法 trade_date 格式: {value!r}（需要 YYYY-MM-DD 或 YYYYMMDD）")
    try:
        dt_date.fromisoformat(text)
    except ValueError as exc:
        raise ValueError(f"非法日历日期: {value!r}") from exc
    return text


def _parse_src_date(value: Any) -> str:
    text = str(value or "").strip()
    try:
        normalized = normalize_trade_date(text)
    except ValueError as exc:
        raise RuntimeError(f"腾讯返回日期格式异常: {value!r}") from exc
    if not normalized:
        raise RuntimeError(f"腾讯返回日期为空: {value!r}")
    return normalized


def _req_float(value: Any, label: str, *, non_negative: bool = False) -> float:
    try:
        num = float(str(value).strip())
    except (TypeError, ValueError) as exc:
        raise RuntimeError(f"腾讯返回数值字段 {label} 非法: {value!r}") from exc
    if not math.isfinite(num):
        raise RuntimeError(f"腾讯返回数值字段 {label} 非有限值: {value!r}")
    if non_negative and num < 0:
        raise RuntimeError(f"腾讯返回数值字段 {label} 不得为负: {value!r}")
    return num


def _build_retry_session() -> requests.Session:
    session = requests.Session()
    retry = Retry(
        total=3,
        connect=3,
        read=3,
        status=3,
        status_forcelist=(429, 500, 502, 503, 504),
        backoff_factor=0.4,
        allowed_methods=frozenset({"GET"}),
        raise_on_status=False,
    )
    adapter = HTTPAdapter(max_retries=retry, pool_connections=4, pool_maxsize=4)
    session.mount("https://", adapter)
    session.mount("http://", adapter)
    session.headers.update(_HEADERS)
    return session


def _tick_key(record: dict[str, Any]) -> tuple[Any, ...]:
    return (
        record["time"],
        record["price"],
        record["change"],
        record["volume"],
        record["amount"],
        record["side"],
    )


def _tick_boundary(rows: list[dict[str, Any]]) -> int | None:
    """找到 rows 中第一个整秒分界位置 k（rows[k] 为该秒首笔）。"""
    return next((k for k in range(1, len(rows)) if rows[k]["time"] > rows[k - 1]["time"]), None)


def _tick_anchor_end(rows: list[dict[str, Any]], k: int) -> int | None:
    """从整秒分界 k 起至少 _TICK_ANCHOR 笔，并延伸至下一个整秒分界位置 e。"""
    return next(
        (e for e in range(k + _TICK_ANCHOR, len(rows)) if rows[e]["time"] > rows[e - 1]["time"]),
        None,
    )


def _tick_junction(
    rows: list[dict[str, Any]],
    batch: list[dict[str, Any]],
) -> tuple[int, int, int] | None:
    """计算更早批次 batch 接入 rows 前端的整秒分界位置 (k, j, n)。"""
    k = _tick_boundary(rows)
    e = _tick_anchor_end(rows, k) if k is not None else None
    if e is None:
        return None
    n = e - k
    j = next((i for i, r in enumerate(batch) if r["time"] >= rows[k]["time"]), None)
    if not j or len(batch) <= j + n or batch[j + n]["time"] <= rows[e - 1]["time"]:
        return None
    if [_tick_key(r) for r in batch[j : j + n]] != [_tick_key(r) for r in rows[k:e]]:
        return None
    return k, j, n


class TencentProvider(DataProvider):
    """腾讯分笔成交只读 provider（免鉴权 HTTP）。"""

    name = "tencent"
    priority = 6

    def __init__(self, config: dict | None = None):
        super().__init__(config)
        self.timeout: tuple[float, float] = (
            float(self.config.get("connect_timeout", 5.0)),
            float(self.config.get("read_timeout", 15.0)),
        )
        self.batch_sleep: float = float(self.config.get("batch_sleep", 0.1))
        self.retry_sleep: float = float(self.config.get("retry_sleep", 0.5))

    def initialize(self) -> bool:
        self._initialized = True
        return True

    def get_capabilities(self) -> list[str]:
        return ["get_stock_ticks"]

    def _http_get(
        self,
        session: requests.Session,
        url: str,
        *,
        params: dict[str, Any] | None = None,
    ) -> requests.Response:
        response = session.get(url, params=params, timeout=self.timeout)
        if response.status_code != 200:
            raise RuntimeError(f"腾讯接口返回 HTTP {response.status_code}")
        return response

    def _fetch_qt_snapshot(
        self,
        session: requests.Session,
        symbol: str,
    ) -> tuple[str, str, float, float | None]:
        """获取腾讯行情快照 -> (trade_date, clock_HHMMSS, session_amount_yuan, after_hours_amount_yuan)。"""
        response = self._http_get(session, TENCENT_QT_URL + symbol)
        text = response.content.decode("gbk", "replace")
        if "v_pv_none_match" in text:
            raise ValueError(f"腾讯行情不存在代码: {symbol}")
        match = re.search(rf'v_{re.escape(symbol)}="([^"]*)"', text)
        if not match:
            raise RuntimeError(f"腾讯行情快照 {symbol} 缺少 v_{symbol} 字段，格式可能已变更")
        fields = match.group(1).split("~")
        if len(fields) < 36 or not re.fullmatch(r"[0-9]{14}", fields[30]):
            raise RuntimeError(f"腾讯行情快照 {symbol} 字段数或时间戳异常")
        parts = fields[35].split("/")
        if len(parts) != 3:
            raise RuntimeError(f"腾讯行情快照 {symbol} 价/量/额字段格式异常: {fields[35]!r}")
        after_raw = fields[58] if len(fields) > 58 else ""
        after_hours = (
            round(float(after_raw) * 1e4, 2)
            if re.fullmatch(r"[0-9]+(\.[0-9]+)?", after_raw)
            else None
        )
        return (
            _parse_src_date(fields[30][:8]),
            fields[30][8:],
            _req_float(parts[2], "成交额", non_negative=True),
            after_hours,
        )

    def _fetch_tick_batch(
        self,
        session: requests.Session,
        symbol: str,
        cursor: int | None,
    ) -> tuple[str | None, list[dict[str, Any]]]:
        """抓取序号不超过 cursor 的最近 100 笔明细，返回按时间正序的记录。"""
        params: dict[str, Any] = {
            "code": symbol,
            "limit": _TICK_BATCH,
            "direction": 1,
        }
        if cursor is not None:
            params["id"] = cursor
        response = self._http_get(session, TENCENT_TICK_URL, params=params)
        try:
            payload = response.json()
        except ValueError as exc:
            raise RuntimeError(f"腾讯分笔 {symbol} 返回非 JSON 内容") from exc

        if (
            not isinstance(payload, dict)
            or type(payload.get("code")) is not int
            or payload["code"] != 0
            or not isinstance(payload.get("data"), dict)
        ):
            raise RuntimeError(f"腾讯分笔 {symbol} 返回错误: {str(payload)[:120]}")

        data = payload["data"]
        items = data.get("data")
        if not isinstance(items, list) or not all(isinstance(item, str) for item in items):
            raise RuntimeError(f"腾讯分笔 {symbol} data.data 结构异常")

        records: list[dict[str, Any]] = []
        try:
            for item in reversed(items):
                seq, clock, price, change, volume, amount, side = item.split("/")
                if (
                    not re.fullmatch(r"[0-9]+", seq)
                    or not re.fullmatch(r"([01][0-9]|2[0-3]):[0-5][0-9]:[0-5][0-9]", clock)
                    or side not in ("B", "S", "M")
                ):
                    raise ValueError(item)
                records.append({
                    "seq": int(seq),
                    "time": clock,
                    "price": _req_float(price, "price", non_negative=True),
                    "change": _req_float(change, "change"),
                    "volume": _req_float(volume, "volume", non_negative=True),
                    "amount": _req_float(amount, "amount", non_negative=True),
                    "side": side,
                })
        except ValueError as exc:
            raise RuntimeError(f"腾讯分笔 {symbol} 明细行格式异常: {exc}") from exc

        for a, b in zip(records, records[1:]):
            if b["seq"] <= a["seq"] or b["time"] < a["time"]:
                raise RuntimeError(
                    f"腾讯分笔 {symbol} 批次内序号或时间倒退（{a['seq']} {a['time']} -> {b['seq']} {b['time']}）"
                )
        if cursor is not None and records and records[-1]["seq"] > cursor:
            raise RuntimeError(
                f"腾讯分笔 {symbol} 请求 cursor<={cursor} 但返回最大序号 {records[-1]['seq']}"
            )
        tick_day = _parse_src_date(data.get("date")) if records else None
        return tick_day, records

    def _fetch_tick_day(
        self,
        session: requests.Session,
        symbol: str,
    ) -> tuple[str | None, list[dict[str, Any]], int]:
        """从最新一笔向前翻页拼接至第 0 笔，返回 (trade_date, rows, http_calls)。"""
        day, rows = self._fetch_tick_batch(session, symbol, None)
        for prev, r in zip(rows, rows[1:]):
            r["_step"] = r["seq"] - prev["seq"]
        calls = 1
        edge = len(rows)
        edge_seq: int | None = None

        while rows and rows[0]["seq"] > 0:
            k = _tick_boundary(rows)
            e = _tick_anchor_end(rows, k) if k is not None else None
            if e is None:
                raise RuntimeError(
                    f"腾讯分笔 {symbol} 最早序号 {rows[0]['seq']}（{rows[0]['time']}）不为 0，"
                    f"且无法凑出 >= {_TICK_ANCHOR} 笔的整秒接头区"
                )
            cursor = (edge_seq if e == edge else rows[e]["seq"]) + _TICK_OVERLAP
            saw_earlier = False
            junction: tuple[int, int, int] | None = None
            batch: list[dict[str, Any]] = []

            for attempt in range(_TICK_RETRIES + 1):
                if calls >= _TICK_MAX_CALLS:
                    raise RuntimeError(f"腾讯分笔 {symbol} 请求达到上限 {_TICK_MAX_CALLS} 次仍未到第 0 笔")
                pause = self.batch_sleep if attempt == 0 else self.retry_sleep
                if pause > 0:
                    time.sleep(pause)
                batch_day, batch = self._fetch_tick_batch(session, symbol, cursor)
                calls += 1
                if batch and batch_day != day:
                    raise RuntimeError(f"腾讯分笔 {symbol} 翻页期间交易日变化: {day} -> {batch_day}")
                earlier = bool(batch) and (
                    batch[0]["time"] < rows[0]["time"]
                    or (batch[0]["seq"] == 0 and batch[0]["time"] == rows[0]["time"])
                )
                saw_earlier = saw_earlier or earlier
                junction = _tick_junction(rows, batch) if earlier else None
                if junction is not None:
                    break
            else:
                if not saw_earlier:
                    raise RuntimeError(
                        f"腾讯分笔 {symbol} 最早序号 {rows[0]['seq']}（{rows[0]['time']}）不为 0，"
                        f"重取 {_TICK_RETRIES} 次均无更早明细"
                    )
                raise RuntimeError(
                    f"腾讯分笔 {symbol} 在 {rows[0]['time']} 之前无法与上一批整秒接头（重取 {_TICK_RETRIES} 次失败）"
                )

            assert junction is not None
            k, j, n = junction
            newer = batch[: j + n]
            for prev, r in zip(newer, newer[1:]):
                r["_step"] = r["seq"] - prev["seq"]
            edge, edge_seq = j + n, batch[j + n]["seq"]
            rows = newer + rows[k + n :]

        for i, r in enumerate(rows):
            step = int(r.pop("_step", 1))
            r["_gap"] = step - 1
            r["seq"] = rows[i - 1]["seq"] + step if i else 0

        return day, rows, calls

    def get_stock_ticks(
        self,
        stock_code: str,
        trade_date: str | None = None,
    ) -> DataResult:
        """获取最近一个交易日的约 3 秒分笔成交明细及完整性对账收据。"""
        try:
            ts_code, symbol = normalize_tencent_symbol(stock_code)
            expected_date = normalize_trade_date(trade_date)
        except ValueError as exc:
            return DataResult(data=None, source=TENCENT_TICK_SOURCE, error=str(exc))

        source_url = f"{TENCENT_TICK_URL}?code={symbol}"
        session = _build_retry_session()
        try:
            day_before, clock_before, amount_before, after_before = self._fetch_qt_snapshot(
                session, symbol
            )
            if expected_date is not None and day_before != expected_date:
                return DataResult(
                    data=None,
                    source=TENCENT_TICK_SOURCE,
                    source_url=source_url,
                    error=(
                        f"腾讯仅保留最近一个交易日分笔：目标日 {expected_date}，"
                        f"源当前交易日为 {day_before}（不支持历史回补）"
                    ),
                )
            if amount_before == 0:
                return DataResult(
                    data=None,
                    source=TENCENT_TICK_SOURCE,
                    source_url=source_url,
                    error=f"{symbol} 在 {day_before} 成交额为 0（停牌、尚未开盘或集合竞价未撮合）",
                )

            tick_day, rows, calls = self._fetch_tick_day(session, symbol)
            if not rows:
                if clock_before < "092500":
                    return DataResult(
                        data=None,
                        source=TENCENT_TICK_SOURCE,
                        source_url=source_url,
                        error=f"{symbol} 集合竞价尚未撮合（{clock_before}），暂无分笔明细",
                    )
                return DataResult(
                    data=None,
                    source=TENCENT_TICK_SOURCE,
                    source_url=source_url,
                    error=(
                        f"{symbol} 在 {day_before} 成交 {amount_before:.0f} 元，但腾讯分笔返回为空"
                        "（可能临近开盘已清空上一日明细）"
                    ),
                )
            if tick_day != day_before:
                return DataResult(
                    data=None,
                    source=TENCENT_TICK_SOURCE,
                    source_url=source_url,
                    error=f"腾讯分笔 {symbol} 交易日 {tick_day} 与行情快照 {day_before} 不一致",
                )

            missing_seq: list[int] = []
            for prev, r in zip(rows, rows[1:]):
                if r["time"] < prev["time"]:
                    return DataResult(
                        data=None,
                        source=TENCENT_TICK_SOURCE,
                        source_url=source_url,
                        error=f"腾讯分笔 {symbol} 拼接后时间倒退（{prev['time']} -> {r['time']}）",
                    )
                if r["_gap"]:
                    # 连续竞价段内以及跨越连续竞价/盘后边界的缺号一律 fail-closed（防漏收盘集合竞价）
                    if r["time"] <= _TICK_SESSION_END or prev["time"] <= _TICK_SESSION_END:
                        return DataResult(
                            data=None,
                            source=TENCENT_TICK_SOURCE,
                            source_url=source_url,
                            error=(
                                f"腾讯分笔 {symbol} 连续竞价段缺序号 "
                                f"{prev['seq'] + 1}-{r['seq'] - 1}（{prev['time']} -> {r['time']}）"
                            ),
                        )
                    missing_seq.extend(range(prev["seq"] + 1, r["seq"]))

            clean_ticks: list[dict[str, Any]] = [
                {
                    "seq": r["seq"],
                    "time": r["time"],
                    "price": r["price"],
                    "change": r["change"],
                    "volume": r["volume"],
                    "amount": r["amount"],
                    "side": r["side"],
                }
                for r in rows
            ]

            day_after, clock_after, amount_after, after_after = self._fetch_qt_snapshot(
                session, symbol
            )
            if day_after != day_before:
                return DataResult(
                    data=None,
                    source=TENCENT_TICK_SOURCE,
                    source_url=source_url,
                    error=f"取数期间交易日从 {day_before} 切换为 {day_after}，请重试",
                )

            session_amounts = [r["amount"] for r in clean_ticks if r["time"] <= _TICK_SESSION_END]
            after_amounts = [r["amount"] for r in clean_ticks if r["time"] > _TICK_SESSION_END]
            session_amount = round(sum(session_amounts), 2)
            after_amount = round(sum(after_amounts), 2)
            amount_diff = round(session_amount - amount_before, 2)
            tolerance = min(len(session_amounts) + 1, amount_before * 0.001 + 1000.0)
            static_snapshot = amount_after == amount_before

            if static_snapshot:
                if abs(amount_diff) > tolerance:
                    return DataResult(
                        data=None,
                        source=TENCENT_TICK_SOURCE,
                        source_url=source_url,
                        error=(
                            f"腾讯分笔 {symbol} 连续竞价成交额 {session_amount:.0f} 元与快照 "
                            f"{amount_before:.0f} 元偏差 {amount_diff:+.0f} 元（容差 {tolerance:.0f} 元）"
                        ),
                    )
            else:
                low_bound = min(amount_before, amount_after) - tolerance
                high_bound = max(amount_before, amount_after) + tolerance
                if session_amount < low_bound or session_amount > high_bound:
                    return DataResult(
                        data=None,
                        source=TENCENT_TICK_SOURCE,
                        source_url=source_url,
                        error=(
                            f"腾讯分笔 {symbol} 盘中连续竞价成交额 {session_amount:.0f} 元超出快照区间 "
                            f"[{amount_before:.0f}, {amount_after:.0f}]（容差 {tolerance:.0f} 元）"
                        ),
                    )

            complete: bool | None = None
            complete_reason = ""
            if missing_seq:
                complete = False
                complete_reason = "after_hours_missing_seq"
            elif (
                static_snapshot
                and after_before is not None
                and after_after == after_before
                and clock_before >= "153100"
            ):
                if abs(after_amount - after_before) <= len(after_amounts) + 1:
                    complete = True
                    complete_reason = "verified_session_and_after_hours"
                else:
                    complete = False
                    complete_reason = "after_hours_amount_mismatch"
            elif static_snapshot:
                complete_reason = "session_verified_after_hours_unverified"
            else:
                complete_reason = "intraday_in_progress"

            is_star = ts_code.startswith(("688", "689"))
            payload = {
                "ts_code": ts_code,
                "symbol": symbol,
                "trade_date": day_before,
                "snapshot_clock_before": clock_before,
                "snapshot_clock": clock_after,
                "snapshot_static": static_snapshot,
                "snapshot_amount": amount_before,
                "snapshot_amount_after": amount_after,
                "snapshot_after_hours_amount": after_before,
                "session_amount": session_amount,
                "after_hours_amount": after_amount,
                "amount_diff": amount_diff,
                "complete": complete,
                "complete_reason": complete_reason,
                "missing_seq": missing_seq,
                "http_calls": calls,
                "tick_count": len(clean_ticks),
                "session_tick_count": len(session_amounts),
                "after_hours_tick_count": len(after_amounts),
                "volume_unit": "lot",
                "volume_note": (
                    "科创板成交量在腾讯分笔中被取整为手，累加存在轻微舍入误差，统计请以 amount 为准"
                    if is_star
                    else ""
                ),
                "is_level2": False,
                "granularity": "level1_3s_bucket",
                "ticks": clean_ticks,
            }
            return DataResult(
                data=payload,
                source=TENCENT_TICK_SOURCE,
                source_url=source_url,
                data_type=DataType.FACT,
                confidence=Confidence.HIGH,
                timeliness=Timeliness.REALTIME if not static_snapshot else Timeliness.RECENT,
                note="腾讯约3秒Level-1分笔成交（仅最近交易日，非Level-2逐笔委托）",
            )
        except (ValueError, RuntimeError, requests.RequestException) as exc:
            return DataResult(
                data=None,
                source=TENCENT_TICK_SOURCE,
                source_url=source_url,
                error=str(exc),
            )
        finally:
            session.close()
