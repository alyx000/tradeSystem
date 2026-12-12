"""采集并解析 CFM 公开 DRAM 报价页。

仅读取公开页面，不登录、不绕过访问控制，也不保存原始 HTML。结构化快照保留
个人监控需要的最小字段：来源时间、DDR 颗粒报价和 DRAM 综合指数。
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from decimal import Decimal, InvalidOperation
from html.parser import HTMLParser
from typing import Any, Callable
from urllib.parse import urljoin
from zoneinfo import ZoneInfo

import requests


TZ = ZoneInfo("Asia/Shanghai")
PRICE_URL = "https://www.chinaflashmarket.com/pricecenter/ddr"
INDEX_URL = "https://www.chinaflashmarket.com/"
USER_AGENT = "tradeSystem-personal-dram-monitor/1.0"
SCHEMA_VERSION = 1
EXPECTED_HEADERS = ("产品", "本周价", "涨跌额", "涨跌幅", "上周价", "周高点", "周低点", "走势")
_SOURCE_TIME_RE = re.compile(r"(?<!\d)(20\d{2}-\d{2}-\d{2}\s+\d{2}:\d{2})\b")
_INDEX_DATA_RE = re.compile(r"\bvar\s+data1\s*=\s*(\[[\s\S]*?\])\s*;")


class SourceError(RuntimeError):
    """公开源不可达或核心 DDR 表无法可信解析。"""


@dataclass(frozen=True)
class ParsedPricePage:
    source_updated_at: str
    quotes: list[dict[str, str]]
    errors: list[str]


class _PriceTableParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self._setup_depth = 0
        self._setup_parts: list[str] = []
        self._table_depth = 0
        self._seen_price_table = False
        self._in_row = False
        self._cell_tag: str | None = None
        self._cell_parts: list[str] = []
        self._row: list[str] = []
        self._row_href: str | None = None
        self.rows: list[tuple[list[str], str | None]] = []

    @staticmethod
    def _classes(attrs: list[tuple[str, str | None]]) -> set[str]:
        value = dict(attrs).get("class") or ""
        return set(value.split())

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        classes = self._classes(attrs)
        if tag == "div" and "setup" in classes:
            self._setup_depth = 1
        elif self._setup_depth:
            self._setup_depth += 1

        if tag == "table" and not self._seen_price_table and "price-table" in classes:
            self._seen_price_table = True
            self._table_depth = 1
            return
        if self._table_depth:
            self._table_depth += 1
            if tag == "tr":
                self._in_row = True
                self._row = []
                self._row_href = None
            elif self._in_row and tag in {"th", "td"}:
                self._cell_tag = tag
                self._cell_parts = []
            elif self._in_row and tag == "a" and self._row_href is None:
                self._row_href = dict(attrs).get("href")

    def handle_endtag(self, tag: str) -> None:
        if self._setup_depth:
            self._setup_depth -= 1

        if not self._table_depth:
            return
        if self._cell_tag == tag:
            self._row.append(_clean_text("".join(self._cell_parts)))
            self._cell_tag = None
            self._cell_parts = []
        if tag == "tr" and self._in_row:
            self.rows.append((self._row, self._row_href))
            self._in_row = False
        self._table_depth -= 1

    def handle_data(self, data: str) -> None:
        if self._setup_depth:
            self._setup_parts.append(data)
        if self._cell_tag is not None:
            self._cell_parts.append(data)

    @property
    def setup_text(self) -> str:
        return _clean_text("".join(self._setup_parts))


def _clean_text(value: str) -> str:
    return " ".join(value.replace("\xa0", " ").split())


def _decimal_text(value: str, *, field: str, allow_percent: bool = False) -> str:
    cleaned = value.strip().replace("$", "").replace(",", "")
    if allow_percent:
        cleaned = cleaned.replace("%", "")
    cleaned = cleaned.lstrip("+")
    try:
        parsed = Decimal(cleaned)
    except (InvalidOperation, ValueError) as exc:
        raise ValueError(f"{field} 非法: {value!r}") from exc
    if not parsed.is_finite():
        raise ValueError(f"{field} 非有限数: {value!r}")
    return str(parsed)


def parse_price_page(html: str) -> ParsedPricePage:
    parser = _PriceTableParser()
    parser.feed(html)
    timestamp_match = _SOURCE_TIME_RE.search(parser.setup_text)
    if not timestamp_match:
        raise SourceError("DDR 报价页缺少来源更新时间")
    source_updated_at = datetime.strptime(timestamp_match.group(1), "%Y-%m-%d %H:%M").replace(
        tzinfo=TZ
    ).isoformat()

    if not parser.rows:
        raise SourceError("DDR 报价页缺少价格表")
    headers = tuple(parser.rows[0][0])
    if headers != EXPECTED_HEADERS:
        raise SourceError(f"DDR 价格表字段漂移: {headers!r}")

    quotes: list[dict[str, str]] = []
    errors: list[str] = []
    seen_ids: set[str] = set()
    for row_no, (cells, href) in enumerate(parser.rows[1:], start=1):
        if not cells:
            continue
        try:
            if len(cells) != len(EXPECTED_HEADERS):
                raise ValueError(f"字段数 {len(cells)} != {len(EXPECTED_HEADERS)}")
            product_id_match = re.search(r"/(\d+)(?:/)?$", href or "")
            if not product_id_match:
                raise ValueError(f"产品链接非法: {href!r}")
            product_id = product_id_match.group(1)
            if product_id in seen_ids:
                raise ValueError(f"产品 ID 重复: {product_id}")
            seen_ids.add(product_id)
            quotes.append(
                {
                    "product_id": product_id,
                    "product": cells[0],
                    "current_price_usd": _decimal_text(cells[1], field="本周价"),
                    "change_usd": _decimal_text(cells[2], field="涨跌额"),
                    "change_pct": _decimal_text(cells[3], field="涨跌幅", allow_percent=True),
                    "previous_price_usd": _decimal_text(cells[4], field="上周价"),
                    "weekly_high_usd": _decimal_text(cells[5], field="周高点"),
                    "weekly_low_usd": _decimal_text(cells[6], field="周低点"),
                    "product_url": urljoin(PRICE_URL, href or ""),
                }
            )
        except ValueError as exc:
            errors.append(f"第 {row_no} 行: {exc}")
    if not quotes:
        raise SourceError("DDR 价格表无可用报价")
    return ParsedPricePage(source_updated_at=source_updated_at, quotes=quotes, errors=errors)


def _resolve_index_date(month_day: str, hint: date) -> date:
    match = re.fullmatch(r"(\d{2})-(\d{2})", month_day)
    if not match:
        raise ValueError(f"DRAM 指数日期非法: {month_day!r}")
    candidate = date(hint.year, int(match.group(1)), int(match.group(2)))
    if candidate > hint + timedelta(days=1):
        candidate = date(hint.year - 1, candidate.month, candidate.day)
    return candidate


def parse_dram_index(html: str, *, source_date: date) -> dict[str, str]:
    match = _INDEX_DATA_RE.search(html)
    if not match:
        raise ValueError("首页缺少 DRAM 指数序列")
    try:
        rows = json.loads(match.group(1))
    except json.JSONDecodeError as exc:
        raise ValueError("DRAM 指数序列不是合法 JSON") from exc
    if len(rows) < 2:
        raise ValueError("DRAM 指数序列少于 2 个点")
    latest, previous = rows[-1], rows[-2]
    as_of = _resolve_index_date(str(latest.get("date") or ""), source_date)
    if abs((source_date - as_of).days) > 14:
        raise ValueError(f"DRAM 指数日期 {as_of} 与报价日 {source_date} 错位")
    try:
        value = Decimal(str(latest.get("index")))
        prev_value = Decimal(str(previous.get("index")))
    except InvalidOperation as exc:
        raise ValueError("DRAM 指数包含非法数值") from exc
    if not value.is_finite() or not prev_value.is_finite() or prev_value == 0:
        raise ValueError("DRAM 指数包含非法数值")
    change_pct = (value / prev_value - Decimal("1")) * Decimal("100")
    return {
        "as_of_date": as_of.isoformat(),
        "value": str(value),
        "previous_value": str(prev_value),
        "change_pct": str(change_pct.quantize(Decimal("0.01"))),
    }


def _fetch(session: requests.Session, url: str) -> str:
    response = session.get(
        url,
        headers={
            "User-Agent": USER_AGENT,
            "Accept": "text/html,application/xhtml+xml",
            "Accept-Language": "zh-CN,zh;q=0.9",
        },
        timeout=(5, 20),
    )
    response.raise_for_status()
    response.encoding = response.apparent_encoding or "utf-8"
    return response.text


def collect_snapshot(
    *,
    session_factory: Callable[[], requests.Session] = requests.Session,
    now: datetime | None = None,
) -> dict[str, Any]:
    fetched_at = (now or datetime.now(TZ)).astimezone(TZ)
    session = session_factory()
    session.trust_env = False
    try:
        price_html = _fetch(session, PRICE_URL)
        price = parse_price_page(price_html)
    except (requests.RequestException, SourceError, ValueError) as exc:
        raise SourceError(f"DDR 报价源失败: {type(exc).__name__}: {exc}") from exc
    finally:
        session.close()

    errors = list(price.errors)
    source_time = datetime.fromisoformat(price.source_updated_at)
    source_age_days = (fetched_at.date() - source_time.date()).days
    if source_age_days < -1:
        errors.append(f"DDR 来源时间晚于抓取日: {price.source_updated_at}")
    elif source_age_days > 21:
        errors.append(f"DDR 来源已陈旧 {source_age_days} 天")
    dram_index: dict[str, str] | None = None
    index_session = session_factory()
    index_session.trust_env = False
    try:
        index_html = _fetch(index_session, INDEX_URL)
        source_date = datetime.fromisoformat(price.source_updated_at).date()
        dram_index = parse_dram_index(index_html, source_date=source_date)
    except (requests.RequestException, ValueError) as exc:
        errors.append(f"DRAM 指数失败: {type(exc).__name__}: {exc}")
    finally:
        index_session.close()

    status = "complete" if not errors else "partial"
    return {
        "schema_version": SCHEMA_VERSION,
        "status": status,
        "source": {
            "name": "CFM闪存市场",
            "price_url": PRICE_URL,
            "index_url": INDEX_URL,
            "source_updated_at": price.source_updated_at,
            "fetched_at": fetched_at.isoformat(),
            "source_age_days": source_age_days,
            "update_cadence": "页面声明通常每周二 11:00（GMT+8），法定节假日除外",
        },
        "quote_count": len(price.quotes),
        "quotes": price.quotes,
        "dram_index": dram_index,
        "errors": errors,
    }
