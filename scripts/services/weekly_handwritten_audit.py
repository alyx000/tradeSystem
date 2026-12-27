"""周度综合复盘的只读预聚合服务：校验并关联短线复盘档案与本地行情事实层。

职责边界：
- 严格只读 `data/handwritten-review/` 与 `data/trade.db`，不发起网络请求、不写库、不推送。
- 使用 `load_entry` / `load_entry_before` 校验原文与修订链，严格区分开盘前事前版本与开盘后修订/补记。
- 不替人做主观打分（不自动判「超预期/符合/低于」），只输出已核验的行情事实、覆盖率与缺口。
"""
from __future__ import annotations

from datetime import date, datetime, timedelta
import json
from pathlib import Path
import re
import sqlite3
from statistics import median
import unicodedata
from typing import Any

from services.handwritten_review import DEFAULT_ARCHIVE, load_entry, load_entry_before, valid_date
from services.intraday_events.levels import session_conditions
from utils.trade_date import verified_previous_session


ROOT = Path(__file__).resolve().parents[2]
DEFAULT_DB = ROOT / "data" / "trade.db"
SCHEMA_VERSION = "weekly-handwritten-audit-v1"
INDEX_KEYS = (
    ("shanghai", "上证综指", "000001.SH"),
    ("shenzhen", "深证成指", "399001.SZ"),
    ("chinext", "创业板指", "399006.SZ"),
    ("star50", "科创50", "000688.SH"),
    ("csi300", "沪深300", "000300.SH"),
    ("csi1000", "中证1000", "000852.SH"),
    ("avg_price", "平均股价", "880003.TDX"),
)
TIMING_INDEX_ALIASES = {
    "avg_price": ("avg_price", "880003.TDX"),
}
CODE_RE = re.compile(r"\b(\d{6}\.(?:SH|SZ|BJ))\b")
COND_ID_RE = re.compile(r"\b(H\d{4}-\d{2})\b")


def _plain(text: str) -> str:
    return unicodedata.normalize("NFKC", text).replace("**", "").replace("`", "").strip()


def _open_readonly_db(db_path: Path) -> sqlite3.Connection:
    resolved = Path(db_path).resolve()
    if not resolved.exists():
        raise FileNotFoundError(f"数据库不存在: {resolved}")
    conn = sqlite3.connect(f"file:{resolved}?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    return conn


def resolve_week_calendar(conn: sqlite3.Connection, start_date: str, end_date: str) -> dict[str, Any]:
    """基于完整 SSE 交易日历解析周内开放日及严格上一开放日。"""
    s = valid_date(start_date)
    e = valid_date(end_date)
    if s > e:
        raise ValueError(f"start_date({s}) 不能晚于 end_date({e})")
    d_start, d_end = date.fromisoformat(s), date.fromisoformat(e)
    expected_days = [(d_start + timedelta(days=i)).isoformat() for i in range((d_end - d_start).days + 1)]
    rows = conn.execute(
        "SELECT date, is_open, exchange FROM trade_calendar "
        "WHERE date BETWEEN ? AND ? AND exchange = 'SSE' ORDER BY date",
        (s, e),
    ).fetchall()
    by_day = {r["date"]: int(r["is_open"]) for r in rows}
    missing_days = [d for d in expected_days if d not in by_day]
    if missing_days:
        return {
            "start_date": s,
            "end_date": e,
            "calendar_status": "incomplete",
            "missing_calendar_days": missing_days,
            "open_days": [],
            "prev_session": None,
            "prev_prev_session": None,
        }
    open_days = [d for d in expected_days if by_day[d] == 1]
    prev_session = verified_previous_session(conn, open_days[0]) if open_days else None
    prev_prev_session = verified_previous_session(conn, prev_session) if prev_session else None
    return {
        "start_date": s,
        "end_date": e,
        "calendar_status": "complete",
        "missing_calendar_days": [],
        "open_days": open_days,
        "prev_session": prev_session,
        "prev_prev_session": prev_prev_session,
    }


def _parse_markdown_tables(text: str) -> list[dict[str, Any]]:
    """提取 Markdown 表格，保留紧邻的前置标题上下文。"""
    tables: list[dict[str, Any]] = []
    lines = text.splitlines()
    current_heading = ""
    i = 0
    while i < len(lines):
        raw_line = lines[i]
        stripped = raw_line.strip()
        heading_match = re.match(r"^#{1,6}\s+(.+)$", stripped)
        if heading_match:
            current_heading = _plain(heading_match.group(1))
            i += 1
            continue
        if (
            stripped.startswith("|")
            and stripped.endswith("|")
            and i + 1 < len(lines)
            and re.fullmatch(r"\s*\|[-: |]+\|\s*", lines[i + 1])
        ):
            headers = [_plain(c) for c in stripped.strip("|").split("|")]
            rows: list[list[str]] = []
            i += 2
            while i < len(lines):
                row_line = lines[i].strip()
                if not (row_line.startswith("|") and row_line.endswith("|")):
                    break
                cells = [_plain(c) for c in row_line.strip("|").split("|")]
                if len(cells) == len(headers):
                    rows.append(cells)
                i += 1
            tables.append({"heading": current_heading, "headers": headers, "rows": rows})
            continue
        i += 1
    return tables


def _extract_subsection(text: str, title_pattern: str) -> tuple[str, str]:
    """按标题正则提取单个二级以下小节（直到同级或更高级标题）。"""
    lines = text.splitlines()
    matched_heading = ""
    matched_depth = 0
    body: list[str] = []
    in_section = False
    pat = re.compile(title_pattern)
    for line in lines:
        m = re.match(r"^(#{2,6})\s+(.+)$", line.strip())
        if m:
            depth, title = len(m.group(1)), _plain(m.group(2))
            if in_section:
                if depth <= matched_depth:
                    break
                body.append(line)
                continue
            if pat.search(title):
                in_section = True
                matched_heading = title
                matched_depth = depth
                continue
        elif in_section:
            body.append(line)
    return matched_heading, "\n".join(body).strip()


def _extract_stock_name_and_code(text: str) -> tuple[str, str | None]:
    cleaned = _plain(text)
    cleaned = re.sub(r"^H\d{4}-\d{2}\s*", "", cleaned).strip()
    code_match = CODE_RE.search(cleaned)
    code = code_match.group(1) if code_match else None
    if code_match:
        name = cleaned[: code_match.start()].strip(" ()（）·|/：:")
        if not name:
            name = cleaned[code_match.end() :].strip(" ()（）·|/：:")
    else:
        name = re.sub(r"[（(][^()（）]*[）)]", "", cleaned).strip(" ·|/：:")
    return name, code


def _extract_l1_l2_from_raw(raw_text: str) -> tuple[list[str], list[str], dict[str, Any]]:
    """从 source.txt 确认行提取用户明确点名的 L1/L2 名单及完美交易/节点说明。"""
    l1_names: list[str] = []
    l2_names: list[str] = []
    meta_notes: dict[str, Any] = {
        "perfect_trade": None,
        "perfect_trade_status": "not_mentioned",
        "nodes_note": None,
        "l1_note": None,
        "l2_note": None,
    }
    for line in raw_text.splitlines():
        plain = _plain(line)
        if not plain:
            continue
        if re.match(r"^[-*•]?\s*完美交易(?:\s*[（(][^）)\n]{1,20}[）)])?\s*[：:]", plain):
            val = re.split(r"[：:]", plain, maxsplit=1)[1].strip()
            if not val or any(k in val for k in ("未填写", "留空", "无", "暂缺", "暂空")):
                meta_notes["perfect_trade"] = None
                meta_notes["perfect_trade_status"] = "empty"
            else:
                meta_notes["perfect_trade"] = val
                meta_notes["perfect_trade_status"] = "present"
        elif re.match(r"^[-*•]?\s*节点", plain) and ("：" in plain or ":" in plain):
            meta_notes["nodes_note"] = plain.lstrip("-*• ").strip()
        elif re.match(r"^[-*•]?\s*L1\s*情绪核心", plain):
            meta_notes["l1_note"] = plain.lstrip("-*• ").strip()
            l1_names = _parse_confirmed_stock_list(plain)
        elif re.match(r"^[-*•]?\s*L2\s*[「\"'“]?最", plain):
            meta_notes["l2_note"] = plain.lstrip("-*• ").strip()
            l2_names = _parse_confirmed_stock_list(plain)
    return l1_names, l2_names, meta_notes


def _parse_confirmed_stock_list(line: str) -> list[str]:
    """从类似「保留 6 只（A、B、C）」或「确定 4 只：A、B、C」的确认行抽股票名。"""
    # 优先取最后一个含顿号/逗号的括号列表，否则取冒号后主句（剔除「删除...；」前缀）
    text = line
    # 去掉「删除...」子句，仅保留「保留/确定/完整名单为/共 N 只」之后部分
    for marker in ("完整名单为", "保留", "确定", "共"):
        idx = text.find(marker)
        if idx != -1 and marker in ("完整名单为", "保留", "确定"):
            text = text[idx:]
            break
    # 如果包含「（A、B、C）」且内部有至少一个顿号
    paren_candidates = re.findall(r"[（(]([^()（）]*[、,，][^()（）]*)[）)]", text)
    target = ""
    for cand in paren_candidates:
        # 排除日期/数量/更正注释括号
        if any(k in cand for k in ("同步对齐", "预计", "复牌", "重点监控", "人工", "动态", "更正", "最高价", "表述")):
            continue
        target = cand
        break
    if not target:
        parts = re.split(r"[：:]", text)
        tail = parts[-1] if parts else text
        tail = tail.split("；")[0].split("。")[0]
        target = tail
    # 剥离每个条目附带的括号说明（但保留可能的代码）
    items = []
    # 先移除嵌套说明括号（非纯代码括号）
    cleaned = re.sub(r"[（(](?!\d{6}\.(?:SH|SZ|BJ))[^()（）]*[）)]", "", target)
    cleaned = re.sub(r"^.*?(?:为|只)\s*", "", cleaned).strip()
    for token in re.split(r"[、，,]", cleaned):
        tok = token.strip(" 「」\"'“”。；;")
        if not tok:
            continue
        if any(bad in tok for bad in ("删除", "新增", "移除", "未填", "次日重点股")):
            continue
        items.append(tok)
    return items


def _extract_stocks_from_section(section_body: str, kind: str) -> list[dict[str, Any]]:
    """从 L1/L2 小节正文（表格或项目符号）提取个股清单。"""
    if not section_body:
        return []
    stocks: list[dict[str, Any]] = []
    seen: set[str] = set()
    tables = _parse_markdown_tables(section_body)
    for tbl in tables:
        headers = tbl["headers"]
        stock_col = None
        role_col = None
        for idx, h in enumerate(headers):
            if h in ("股票", "股票与代码", "标的", "股票名称", "对象", "核心股票", "新增股票"):
                stock_col = idx
            elif h in ("角色", "角色定位", "节点与标签", "定位", "观察组", "核心属性标签") and role_col is None:
                role_col = idx
        if stock_col is None:
            continue
        for row in tbl["rows"]:
            name, code = _extract_stock_name_and_code(row[stock_col])
            if not name or name in seen:
                continue
            seen.add(name)
            stocks.append({
                "name": name,
                "code_hint": code,
                "role": row[role_col] if role_col is not None else "",
                "tier": kind,
                "source": "supplement_table",
            })
    if stocks:
        return stocks
    # 兼容项目符号/编号列表格式（如 11-27 / 11-30 / 12-01）
    for line in section_body.splitlines():
        stripped = line.strip()
        if not re.match(r"^(?:[-*•]|\d+[.、）)])\s+", stripped):
            continue
        m = re.match(r"^(?:[-*•]|\d+[.、）)])\s+\*\*([^*]+?)\*\*", stripped)
        if not m:
            continue
        raw_head = m.group(1)
        name, code = _extract_stock_name_and_code(raw_head)
        if not name or len(name) > 16 or name in seen:
            continue
        if code is None:
            code_m = CODE_RE.search(stripped[:80])
            code = code_m.group(1) if code_m else None
        # 抽括号内角色说明
        role_m = re.search(r"[（(]([^()（）]{2,60})[）)]", _plain(stripped[len(m.group(0)) :]))
        role = role_m.group(1) if role_m else ""
        seen.add(name)
        stocks.append({
            "name": name,
            "code_hint": code,
            "role": role,
            "tier": kind,
            "source": "supplement_bullet",
        })
    return stocks


def parse_handwritten_entry(entry: dict[str, Any], *, target_day: str | None = None) -> dict[str, Any]:
    """解析单日已校验短线复盘为结构化只读字典。"""
    meta = entry["meta"]
    raw = entry["raw"]
    sections = entry["sections"]
    sec_prev = sections.get("前日锚点逐条验证", "")
    sec_fb = sections.get("固定对象跨日反馈", "")
    sec_next = sections.get("次日具体条件", "")
    sec_pending = sections.get("原文待核事项", "")

    # 1. 标题、成交额箭头、核心定性
    headline_m = re.search(r"(?m)^###\s+(.+)$", sec_prev)
    headline = _plain(headline_m.group(1)) if headline_m else ""
    arrows_m = re.search(r"([⬆️⬇️↗️↘️]{3,})", sec_prev) or re.search(r"([⬆️⬇️]{3,})", raw)
    volume_arrows = arrows_m.group(1) if arrows_m else ""
    core_judgements: list[str] = []
    for line in sec_prev.splitlines():
        plain = _plain(line)
        if re.match(r"^>\s*\d+\.\s+", plain):
            core_judgements.append(re.sub(r"^>\s*\d+\.\s+", "", plain).strip())

    # 2. source.txt 确认字段（L1/L2/节点/完美交易）
    raw_l1, raw_l2, raw_notes = _extract_l1_l2_from_raw(raw)
    if raw_notes["perfect_trade_status"] == "not_mentioned":
        pt_m = re.search(r"完美交易(?:\s*[（(][^）)\n]{1,20}[）)])?\s*[：:]\s*([^\n]+)", _plain(sec_fb))
        if pt_m:
            val = pt_m.group(1).strip(" 。")
            if not val or any(k in val for k in ("未填写", "留空", "暂空", "暂缺")):
                raw_notes["perfect_trade"] = None
                raw_notes["perfect_trade_status"] = "empty"
            else:
                raw_notes["perfect_trade"] = val
                raw_notes["perfect_trade_status"] = "present"

    # 3. 节点、L1 情绪核心、L2 最
    _, node_body = _extract_subsection(sec_fb, r"节点")
    node_lines = [_plain(ln.lstrip("-*• ")) for ln in node_body.splitlines() if ln.strip() and not ln.strip().startswith(">")]
    l1_heading, l1_body = _extract_subsection(sec_fb, r"(?:^|[)）.\s])(?:跨日)?情绪核心(?:\s*[（(]|$)")
    l1_stocks = _extract_stocks_from_section(l1_body, "L1")
    if not l1_stocks and raw_l1:
        for tok in raw_l1:
            name, code = _extract_stock_name_and_code(tok)
            if name:
                l1_stocks.append({"name": name, "code_hint": code, "role": "", "tier": "L1", "source": "raw_confirm"})

    l2_heading, l2_body = _extract_subsection(sec_fb, r"(?:^|[)）.\s])(?:当日最票|最)(?:\s*[（(]|$)")
    l2_stocks = _extract_stocks_from_section(l2_body, "L2")
    if not l2_stocks and raw_l2:
        for tok in raw_l2:
            name, code = _extract_stock_name_and_code(tok)
            if name:
                l2_stocks.append({"name": name, "code_hint": code, "role": "", "tier": "L2", "source": "raw_confirm"})

    # 4. 次日具体条件（若指定 target_day 则用 session_conditions 做观察日门禁）
    condition_date_match: bool | None = None
    next_scope = sec_next
    if target_day is not None:
        scoped = session_conditions(sec_next, target_day)
        if scoped is None:
            condition_date_match = False
            next_scope = ""
        else:
            condition_date_match = True
            next_scope = scoped

    market_conditions: list[dict[str, Any]] = []
    stock_conditions: list[dict[str, Any]] = []
    for tbl in _parse_markdown_tables(next_scope):
        headers = tbl["headers"]
        if not headers:
            continue
        first_h = re.sub(r"\s+", "", headers[0].replace("／", "/"))
        if first_h in ("ID/对象", "ID/标的") or ("竞价" in "".join(headers) and "收盘" in "".join(headers)):
            for row in tbl["rows"]:
                id_m = COND_ID_RE.search(row[0])
                cond_id = id_m.group(1) if id_m else ""
                name, code = _extract_stock_name_and_code(row[0])
                stock_conditions.append({
                    "id": cond_id,
                    "stock_name": name,
                    "code_hint": code,
                    "auction_anchor": row[1] if len(row) > 1 else "",
                    "intraday_watch": row[2] if len(row) > 2 else "",
                    "close_rule": row[3] if len(row) > 3 else "",
                    "table_heading": tbl["heading"],
                })
        elif first_h == "ID" or (headers[0].startswith("ID") and any("标准" in h or "条件" in h for h in headers)):
            for row in tbl["rows"]:
                id_m = COND_ID_RE.search(row[0])
                cond_id = id_m.group(1) if id_m else row[0]
                if not cond_id.startswith("H"):
                    continue
                if len(headers) >= 4 and ("满足" in headers[2] or "失效" in headers[3]):
                    market_conditions.append({
                        "id": cond_id,
                        "item": row[1],
                        "pass_criteria": row[2],
                        "fail_criteria": row[3],
                        "table_heading": tbl["heading"],
                    })
                else:
                    market_conditions.append({
                        "id": cond_id,
                        "item": row[1] if len(row) > 1 else "",
                        "pass_criteria": row[2] if len(row) > 2 else "",
                        "fail_criteria": row[3] if len(row) > 3 else "",
                        "extra": row[4:] if len(row) > 4 else [],
                        "table_heading": tbl["heading"],
                    })

    # 5. 原文待核事项
    pending_items: list[str] = []
    for line in sec_pending.splitlines():
        plain = _plain(line)
        if re.match(r"^(?:\d+[.、）)]|[-*•])\s+", plain):
            item = re.sub(r"^(?:\d+[.、）)]|[-*•])\s+", "", plain).strip()
            if item and not item.startswith("media_"):
                pending_items.append(item)

    return {
        "date": meta["date"],
        "recorded_at": meta["recorded_at"],
        "input_by": meta["input_by"],
        "revision": meta.get("revision", 0),
        "source_sha256": meta["source_sha256"],
        "supplement_sha256": meta["supplement_sha256"],
        "headline": headline,
        "volume_arrows": volume_arrows,
        "core_judgements": core_judgements,
        "perfect_trade": raw_notes["perfect_trade"],
        "perfect_trade_status": raw_notes["perfect_trade_status"],
        "nodes_note": raw_notes["nodes_note"],
        "nodes_lines": node_lines[:15],
        "l1_heading": l1_heading,
        "l1_note": raw_notes["l1_note"],
        "l1_stocks": l1_stocks,
        "l2_heading": l2_heading,
        "l2_note": raw_notes["l2_note"],
        "l2_stocks": l2_stocks,
        "condition_date_match": condition_date_match,
        "market_conditions": market_conditions,
        "stock_conditions": stock_conditions,
        "pending_items": pending_items,
    }


class StockFactIndex:
    """基于本地 trade.db 的只读个股日行情与身份索引。"""

    def __init__(self, conn: sqlite3.Connection, dates: list[str]) -> None:
        self.dates = sorted(set(dates))
        self.gaps: list[str] = []
        self.name_to_codes: dict[str, set[str]] = {}
        self.code_to_name: dict[str, str] = {}
        # quotes[day][ts_code] = {close, adj_factor, turnover_rate, volume_ratio, conflict}
        self.quotes: dict[str, dict[str, dict[str, Any]]] = {}
        self.limit_up: dict[str, dict[str, dict[str, Any]]] = {}
        self.limit_down: dict[str, dict[str, dict[str, Any]]] = {}
        self.broken_board: dict[str, dict[str, dict[str, Any]]] = {}
        self._load_identities(conn)
        self._load_daily_facts(conn)

    def _register_name(self, name: str | None, code: str | None) -> None:
        if not name or not code:
            return
        n = str(name).strip()
        c = str(code).strip().upper()
        if not n or not CODE_RE.fullmatch(c):
            return
        self.name_to_codes.setdefault(n, set()).add(c)
        self.code_to_name.setdefault(c, n)

    def _load_identities(self, conn: sqlite3.Connection) -> None:
        for r in conn.execute("SELECT entity_code, entity_name FROM fact_entities WHERE entity_type = 'stock'"):
            self._register_name(r["entity_name"], r["entity_code"])
        sb_row = conn.execute(
            "SELECT payload_json FROM raw_interface_payloads "
            "WHERE interface_name = 'stock_basic' AND status = 'success' ORDER BY id DESC LIMIT 1"
        ).fetchone()
        if sb_row and sb_row["payload_json"]:
            try:
                payload = json.loads(sb_row["payload_json"])
                rows = payload.get("rows") if isinstance(payload, dict) else payload
                if isinstance(rows, list):
                    for item in rows:
                        if isinstance(item, dict):
                            self._register_name(item.get("name"), item.get("ts_code"))
            except json.JSONDecodeError:
                self.gaps.append("stock_basic payload JSON 损坏")
        for r in conn.execute("SELECT stock_code, stock_name FROM holdings"):
            self._register_name(r["stock_name"], r["stock_code"])

    def _load_daily_facts(self, conn: sqlite3.Connection) -> None:
        for day in self.dates:
            self.quotes[day] = {}
            self.limit_up[day] = {}
            self.limit_down[day] = {}
            self.broken_board[day] = {}

            # 1. daily_basic
            db_row = conn.execute(
                "SELECT payload_json FROM raw_interface_payloads "
                "WHERE interface_name = 'daily_basic' AND target_date = ? AND status = 'success' "
                "ORDER BY id DESC LIMIT 1",
                (day,),
            ).fetchone()
            if not db_row:
                self.gaps.append(f"{day} 缺少 daily_basic 本地归档")
            else:
                payload = json.loads(db_row["payload_json"])
                rows = payload.get("rows") if isinstance(payload, dict) else payload
                dup_codes: set[str] = set()
                for item in rows or []:
                    code = str(item.get("ts_code") or "").upper()
                    close = item.get("close")
                    if not code or close is None:
                        continue
                    val = float(close)
                    if code in self.quotes[day]:
                        dup_codes.add(code)
                        if abs(self.quotes[day][code]["close"] - val) > 1e-6:
                            self.quotes[day][code]["conflict"] = True
                        continue
                    self.quotes[day][code] = {
                        "close": val,
                        "adj_factor": None,
                        "turnover_rate": item.get("turnover_rate"),
                        "volume_ratio": item.get("volume_ratio"),
                        "conflict": False,
                    }
                if dup_codes:
                    self.gaps.append(f"{day} daily_basic 存在重复代码 {len(dup_codes)} 只")

            # 2. adj_factor
            af_row = conn.execute(
                "SELECT payload_json FROM raw_interface_payloads "
                "WHERE interface_name = 'adj_factor' AND target_date = ? AND status = 'success' "
                "ORDER BY id DESC LIMIT 1",
                (day,),
            ).fetchone()
            if not af_row:
                self.gaps.append(f"{day} 缺少 adj_factor 本地归档")
            else:
                payload = json.loads(af_row["payload_json"])
                rows = payload.get("rows") if isinstance(payload, dict) else payload
                for item in rows or []:
                    code = str(item.get("ts_code") or "").upper()
                    af = item.get("adj_factor")
                    if code in self.quotes[day] and af is not None:
                        self.quotes[day][code]["adj_factor"] = float(af)

            # 3. daily_market raw_data envelope (limit_up / limit_down / broken_board_pool / top_volume)
            dm_row = conn.execute("SELECT raw_data FROM daily_market WHERE date = ?", (day,)).fetchone()
            if dm_row and dm_row["raw_data"]:
                env = json.loads(dm_row["raw_data"])
                rd = env.get("raw_data") if isinstance(env, dict) and isinstance(env.get("raw_data"), dict) else env
                if isinstance(rd, dict):
                    for item in (rd.get("limit_up") or {}).get("stocks") or []:
                        c = str(item.get("ts_code") or item.get("code") or "").upper()
                        self._register_name(item.get("name"), c)
                        if c:
                            self.limit_up[day][c] = {
                                "name": item.get("name"),
                                "close": item.get("close"),
                                "pct_chg": item.get("pct_chg"),
                                "limit_times": item.get("limit_times"),
                            }
                    for item in (rd.get("limit_down") or {}).get("stocks") or []:
                        c = str(item.get("ts_code") or item.get("code") or "").upper()
                        self._register_name(item.get("name"), c)
                        if c:
                            self.limit_down[day][c] = {
                                "name": item.get("name"),
                                "close": item.get("close"),
                                "pct_chg": item.get("pct_chg"),
                            }
                    for item in (rd.get("broken_board_pool") or {}).get("stocks") or []:
                        c = str(item.get("ts_code") or item.get("code") or "").upper()
                        self._register_name(item.get("name"), c)
                        if c:
                            self.broken_board[day][c] = {
                                "name": item.get("name"),
                                "close": item.get("close"),
                                "pct_chg": item.get("pct_chg"),
                            }
                    for item in rd.get("top_volume_stocks") or []:
                        if isinstance(item, dict):
                            self._register_name(item.get("name"), item.get("ts_code") or item.get("code"))

    def resolve_code(self, name: str, code_hint: str | None = None) -> tuple[str | None, str]:
        if code_hint and CODE_RE.fullmatch(code_hint.upper()):
            return code_hint.upper(), "explicit"
        candidates = self.name_to_codes.get(name.strip(), set())
        if len(candidates) == 1:
            return next(iter(candidates)), "exact_name"
        if len(candidates) > 1:
            return None, "ambiguous"
        return None, "unresolved"

    def calc_return_pct(self, ts_code: str, base_day: str, target_day: str) -> float | None:
        q0 = self.quotes.get(base_day, {}).get(ts_code)
        q1 = self.quotes.get(target_day, {}).get(ts_code)
        if not q0 or not q1 or q0.get("conflict") or q1.get("conflict"):
            return None
        c0, c1 = q0.get("close"), q1.get("close")
        a0, a1 = q0.get("adj_factor"), q1.get("adj_factor")
        if not c0 or c0 <= 0 or c1 is None or not a0 or a0 <= 0 or a1 is None:
            return None
        return round(((c1 * a1) / (c0 * a0) - 1.0) * 100.0, 2)

    def day_snapshot(self, ts_code: str, day: str, prev_day: str | None) -> dict[str, Any]:
        q = self.quotes.get(day, {}).get(ts_code)
        lu = self.limit_up.get(day, {}).get(ts_code)
        ld = self.limit_down.get(day, {}).get(ts_code)
        bb = self.broken_board.get(day, {}).get(ts_code)
        pct = self.calc_return_pct(ts_code, prev_day, day) if prev_day else None
        if pct is None and lu and lu.get("pct_chg") is not None:
            pct = round(float(lu["pct_chg"]), 2)
        elif pct is None and ld and ld.get("pct_chg") is not None:
            pct = round(float(ld["pct_chg"]), 2)
        status = "verified" if (q and not q.get("conflict") and pct is not None) else (
            "conflict" if (q and q.get("conflict")) else "unverified"
        )
        return {
            "date": day,
            "status": status,
            "close": round(q["close"], 2) if (q and not q.get("conflict")) else None,
            "pct_chg": pct,
            "turnover_rate": round(float(q["turnover_rate"]), 2) if (q and q.get("turnover_rate") is not None) else None,
            "limit_up": bool(lu),
            "limit_times": lu.get("limit_times") if lu else None,
            "limit_down": bool(ld),
            "broken_board": bool(bb),
        }


def _load_timing_indices(conn: sqlite3.Connection, open_days: list[str]) -> dict[str, dict[str, dict[str, Any]]]:
    """从 market_timing_signal 只读补充平均股价等非 daily_market.indices 指数。"""
    has_table = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'market_timing_signal'"
    ).fetchone()
    if not has_table or not open_days:
        return {}
    placeholders = ",".join("?" for _ in open_days)
    out: dict[str, dict[str, dict[str, Any]]] = {}
    for key, codes in TIMING_INDEX_ALIASES.items():
        code_ph = ",".join("?" for _ in codes)
        rows = conn.execute(
            f"SELECT trade_date, index_code, close, change_pct, data_source FROM market_timing_signal "
            f"WHERE trade_date IN ({placeholders}) AND index_code IN ({code_ph})",
            [*open_days, *codes],
        ).fetchall()
        for r in rows:
            if r["change_pct"] is None:
                continue
            out.setdefault(r["trade_date"], {})[key] = {
                "close": round(float(r["close"]), 2) if r["close"] is not None else None,
                "change_pct": round(float(r["change_pct"]), 4),
                "source": r["data_source"] or "market_timing_signal",
            }
    return out


def _extract_market_week(conn: sqlite3.Connection, open_days: list[str], gaps: list[str]) -> dict[str, Any]:
    daily_rows: list[dict[str, Any]] = []
    index_series: dict[str, list[float]] = {k: [] for k, _, _ in INDEX_KEYS}
    index_missing: dict[str, list[str]] = {k: [] for k, _, _ in INDEX_KEYS}
    timing_by_day = _load_timing_indices(conn, open_days)

    for day in open_days:
        row = conn.execute(
            "SELECT date, sh_index_close, sh_index_change_pct, sz_index_change_pct, total_amount, "
            "advance_count, decline_count, limit_up_count, limit_down_count, broken_rate, highest_board, "
            "margin_balance, raw_data FROM daily_market WHERE date = ?",
            (day,),
        ).fetchone()
        if not row:
            gaps.append(f"{day} 缺少 daily_market 记录")
            daily_rows.append({"date": day, "status": "missing"})
            for k, _, _ in INDEX_KEYS:
                index_missing[k].append(day)
            continue
        env = json.loads(row["raw_data"]) if row["raw_data"] else {}
        rd = env.get("raw_data") if isinstance(env, dict) and isinstance(env.get("raw_data"), dict) else env
        idx_map = (rd.get("indices") or {}) if isinstance(rd, dict) else {}
        idx_summary: dict[str, dict[str, Any]] = {}
        for key, label, code in INDEX_KEYS:
            item = idx_map.get(key) if isinstance(idx_map, dict) else None
            if isinstance(item, dict) and item.get("change_pct") is not None:
                chg_raw = float(item["change_pct"])
                index_series[key].append(chg_raw)
                idx_summary[key] = {
                    "label": label,
                    "code": code,
                    "close": round(float(item["close"]), 2) if item.get("close") is not None else None,
                    "change_pct": round(chg_raw, 2),
                }
            elif key in timing_by_day.get(day, {}):
                t_item = timing_by_day[day][key]
                chg_raw = float(t_item["change_pct"])
                index_series[key].append(chg_raw)
                idx_summary[key] = {
                    "label": label,
                    "code": code,
                    "close": t_item["close"],
                    "change_pct": round(chg_raw, 2),
                    "source": t_item["source"],
                }
            else:
                index_missing[key].append(day)
                idx_summary[key] = {"label": label, "code": code, "close": None, "change_pct": None}

        lu = (rd.get("limit_up") or {}) if isinstance(rd, dict) else {}
        ld = (rd.get("limit_down") or {}) if isinstance(rd, dict) else {}
        cld = (rd.get("consecutive_limit_down") or {}) if isinstance(rd, dict) else {}
        top_themes = []
        cpt_data = ((rd.get("limit_cpt_list") or {}).get("data") or []) if isinstance(rd, dict) else []
        for c in cpt_data[:5]:
            if isinstance(c, dict) and c.get("name"):
                top_themes.append({"name": c["name"], "up_nums": c.get("up_nums"), "pct_chg": c.get("pct_chg")})

        daily_rows.append({
            "date": day,
            "status": "ok",
            "indices": idx_summary,
            "total_amount": round(float(row["total_amount"]), 2) if row["total_amount"] is not None else None,
            "advance_count": row["advance_count"],
            "decline_count": row["decline_count"],
            "limit_up_ex_st": lu.get("count_ex_st", row["limit_up_count"]),
            "limit_down_ex_st": ld.get("count_ex_st", row["limit_down_count"]),
            "consecutive_limit_down_ex_st": cld.get("count") if cld.get("status") in ("complete", "partial") else None,
            "consecutive_limit_down_status": cld.get("status"),
            "broken_rate": lu.get("broken_rate_pct_ex_st", row["broken_rate"]),
            "highest_board_ex_st": lu.get("highest_board_ex_st", row["highest_board"]),
            "margin_balance": row["margin_balance"],
            "top_themes": top_themes,
        })

    weekly_indices = []
    for key, label, code in INDEX_KEYS:
        vals = index_series[key]
        if len(vals) == len(open_days) and open_days:
            prod = 1.0
            for v in vals:
                prod *= 1.0 + v / 100.0
            weekly_return = round((prod - 1.0) * 100.0, 2)
            status = "complete"
        else:
            weekly_return = None
            status = "partial" if vals else "missing"
        weekly_indices.append({
            "key": key,
            "label": label,
            "code": code,
            "weekly_return_pct": weekly_return,
            "status": status,
            "missing_days": index_missing[key],
        })

    return {"daily": daily_rows, "weekly_indices": weekly_indices}


def _load_trading_and_teacher_context(conn: sqlite3.Connection, start_date: str, end_date: str) -> tuple[dict[str, Any], dict[str, Any]]:
    exec_cols = {r["name"] for r in conn.execute("PRAGMA table_info(broker_executions)").fetchall()}
    select_cols = [
        "id", "biz_date", "exec_time", "stock_code", "stock_name",
        "direction", "shares", "price", "amount", "net_amount",
    ]
    if "total_fees" in exec_cols:
        select_cols.append("total_fees")
    where_void = " AND COALESCE(is_void, 0) = 0" if "is_void" in exec_cols else ""
    exec_rows = [
        dict(r)
        for r in conn.execute(
            f"SELECT {', '.join(select_cols)} "
            f"FROM broker_executions WHERE biz_date BETWEEN ? AND ?{where_void} ORDER BY biz_date, exec_time, id",
            (start_date, end_date),
        ).fetchall()
    ]
    thesis_rows = [
        dict(r)
        for r in conn.execute(
            "SELECT id, stock_code, stock_name, trade_mode, status, opened_at, closed_at, "
            "entry_reason, failure_condition, stop_loss, sector FROM trade_thesis "
            "WHERE substr(opened_at, 1, 10) BETWEEN ? AND ? "
            "OR substr(COALESCE(closed_at, ''), 1, 10) BETWEEN ? AND ? "
            "ORDER BY opened_at",
            (start_date, end_date, start_date, end_date),
        ).fetchall()
    ]
    holdings_rows = [
        dict(r)
        for r in conn.execute(
            "SELECT stock_code, stock_name, shares, entry_price, current_price, entry_date, thesis_id, status, updated_at "
            "FROM holdings WHERE status != 'closed' ORDER BY stock_code"
        ).fetchall()
    ]
    trading_context = {
        "executions_status": "present" if exec_rows else "empty",
        "executions_count": len(exec_rows),
        "executions": exec_rows,
        "thesis_count": len(thesis_rows),
        "theses": thesis_rows,
        "active_holdings_count": len(holdings_rows),
        "active_holdings": holdings_rows,
    }

    teacher_rows = conn.execute(
        "SELECT COALESCE(t.name, '未知老师') AS teacher_name, COUNT(*) AS cnt "
        "FROM teacher_notes n LEFT JOIN teachers t ON t.id = n.teacher_id "
        "WHERE n.date BETWEEN ? AND ? GROUP BY teacher_name ORDER BY cnt DESC, teacher_name",
        (start_date, end_date),
    ).fetchall()
    teacher_context = {
        "source_boundary": "老师观点独立于用户短线复盘，不混算命中率",
        "total_notes": sum(int(r["cnt"]) for r in teacher_rows),
        "by_teacher": [{"teacher_name": r["teacher_name"], "count": int(r["cnt"])} for r in teacher_rows],
    }
    return trading_context, teacher_context


def build_weekly_audit(
    start_date: str,
    end_date: str,
    *,
    db_path: Path = DEFAULT_DB,
    archive_dir: Path = DEFAULT_ARCHIVE,
) -> dict[str, Any]:
    """构建周度综合复盘只读预聚合包。"""
    archive = Path(archive_dir)
    gaps: list[str] = []

    conn = _open_readonly_db(Path(db_path))
    try:
        cal = resolve_week_calendar(conn, start_date, end_date)
        if cal["calendar_status"] != "complete":
            return {
                "schema": SCHEMA_VERSION,
                "status": "source_failed",
                "period": cal,
                "gaps": [f"SSE 交易日历不完整，缺失日期: {', '.join(cal['missing_calendar_days'])}"],
            }
        open_days: list[str] = cal["open_days"]
        prev_session: str | None = cal["prev_session"]
        prev_prev_session: str | None = cal["prev_prev_session"]
        if not open_days:
            return {
                "schema": SCHEMA_VERSION,
                "status": "skipped",
                "period": cal,
                "gaps": ["所选日期区间内无 SSE 开放日"],
            }
        if prev_session is None:
            gaps.append(f"{open_days[0]} 无法核验严格上一开放日（SSE 日历边界不足）")

        all_quote_days = [d for d in (prev_prev_session, prev_session, *open_days) if d]
        stock_index = StockFactIndex(conn, all_quote_days)
        gaps.extend(stock_index.gaps)
        market_week = _extract_market_week(conn, open_days, gaps)
        market_by_day = {r["date"]: r for r in market_week["daily"]}
        trading_ctx, teacher_ctx = _load_trading_and_teacher_context(conn, start_date, end_date)
    finally:
        conn.close()

    # 1. 读取本周及前边界日短线复盘（own entries）
    daily_entries: dict[str, dict[str, Any]] = {}
    own_present = 0
    own_missing = 0
    own_failed = 0
    entry_days = ([prev_session] if prev_session else []) + open_days
    for day in entry_days:
        is_week_day = day in open_days
        folder = archive / day
        if not folder.exists():
            daily_entries[day] = {"date": day, "role": "week_day" if is_week_day else "prior_boundary", "status": "missing"}
            if is_week_day:
                own_missing += 1
                gaps.append(f"{day} 短线复盘未归档")
            else:
                gaps.append(f"{day}（周前上一开放日）短线复盘未归档，周一 {open_days[0]} 无法做前日锚点回验")
            continue
        try:
            loaded = load_entry(folder)
            parsed = parse_handwritten_entry(loaded)
            parsed["role"] = "week_day" if is_week_day else "prior_boundary"
            parsed["status"] = "ok"
            daily_entries[day] = parsed
            if is_week_day:
                own_present += 1
        except (OSError, ValueError, KeyError, TypeError) as exc:
            daily_entries[day] = {
                "date": day,
                "role": "week_day" if is_week_day else "prior_boundary",
                "status": "source_failed",
                "error": str(exc),
            }
            if is_week_day:
                own_failed += 1
            gaps.append(f"{day} 短线复盘来源链校验失败: {exc}")

    # 2. 按严格 P -> D 核验事前版本（09:30 开盘前截止）
    verification_slots: list[dict[str, Any]] = []
    conditions_index: list[dict[str, Any]] = []
    pre_open_entries_by_source: dict[str, dict[str, Any]] = {}
    late_revisions_by_source: dict[str, list[int]] = {}
    slots_pre_open = 0
    slots_post_open = 0
    slots_missing = 0
    slots_failed = 0

    for idx, day in enumerate(open_days):
        prev_day = prev_session if idx == 0 else open_days[idx - 1]
        slot: dict[str, Any] = {
            "verify_date": day,
            "source_date": prev_day,
            "cutoff": f"{day}T09:30:00+08:00",
            "pre_open_valid": False,
            "timing_status": "missing",
            "ignored_late_revisions": [],
            "market_facts": market_by_day.get(day),
            "market_conditions": [],
            "stock_conditions": [],
        }
        if not prev_day or not (archive / prev_day).exists():
            slots_missing += 1
            verification_slots.append(slot)
            continue

        cutoff_dt = datetime.fromisoformat(f"{day}T09:30:00+08:00")
        folder = archive / prev_day
        try:
            selected, latest, ignored = load_entry_before(folder, cutoff_dt)
            slot["pre_open_valid"] = True
            slot["timing_status"] = "pre_open_with_late_revisions" if ignored else "pre_open_valid"
            slot["ignored_late_revisions"] = ignored
            slot["recorded_at"] = selected["meta"]["recorded_at"]
            slot["revision"] = selected["meta"].get("revision", 0)
            slot["latest_recorded_at"] = latest["meta"]["recorded_at"]
            slot["source_sha256"] = selected["meta"]["source_sha256"]
            slot["supplement_sha256"] = selected["meta"]["supplement_sha256"]
            slots_pre_open += 1
            parsed_for_day = parse_handwritten_entry(selected, target_day=day)
            parsed_for_day["status"] = "ok"
            pre_open_entries_by_source[prev_day] = parsed_for_day
            if ignored:
                late_revisions_by_source[prev_day] = ignored
        except ValueError as exc:
            if "开盘后录入" in str(exc):
                # 整条链有效，但原稿在开盘后录入：仍展示内容但显式标 post_open_late，不计入事前命中率
                try:
                    latest = load_entry(folder)
                    slot["timing_status"] = "post_open_late"
                    slot["recorded_at"] = latest["meta"]["recorded_at"]
                    slot["revision"] = latest["meta"].get("revision", 0)
                    slot["source_sha256"] = latest["meta"]["source_sha256"]
                    slot["supplement_sha256"] = latest["meta"]["supplement_sha256"]
                    slots_post_open += 1
                    gaps.append(f"{prev_day} 短线复盘录入时间晚于 {day} 09:30（不计入事前命中率）")
                    parsed_for_day = parse_handwritten_entry(latest, target_day=day)
                except (OSError, ValueError, KeyError, TypeError) as inner_exc:
                    slot["timing_status"] = "source_failed"
                    slot["error"] = str(inner_exc)
                    slots_failed += 1
                    verification_slots.append(slot)
                    continue
            else:
                slot["timing_status"] = "source_failed"
                slot["error"] = str(exc)
                slots_failed += 1
                verification_slots.append(slot)
                continue
        except (OSError, KeyError, TypeError) as exc:
            slot["timing_status"] = "source_failed"
            slot["error"] = str(exc)
            slots_failed += 1
            verification_slots.append(slot)
            continue

        if parsed_for_day["condition_date_match"] is False:
            gaps.append(f"{prev_day} 短线复盘的「次日具体条件」观察日期与 {day} 不匹配")

        slot["market_conditions"] = parsed_for_day["market_conditions"]
        enriched_stock_conds = []
        for sc in parsed_for_day["stock_conditions"]:
            code, code_source = stock_index.resolve_code(sc["stock_name"], sc.get("code_hint"))
            snap = stock_index.day_snapshot(code, day, prev_day) if code else None
            if not code:
                gaps.append(f"{prev_day} 条件 {sc['id']} 标的「{sc['stock_name']}」代码状态={code_source}")
            item = dict(sc, ts_code=code, code_source=code_source, verify_day_fact=snap)
            enriched_stock_conds.append(item)
            conditions_index.append({
                "kind": "stock",
                "id": sc["id"],
                "source_date": prev_day,
                "verify_date": day,
                "pre_open_valid": slot["pre_open_valid"],
                "subject": sc["stock_name"],
                "ts_code": code,
                "rule_summary": sc["close_rule"] or sc["intraday_watch"],
                "verify_fact": snap,
            })
        slot["stock_conditions"] = enriched_stock_conds
        for mc in parsed_for_day["market_conditions"]:
            conditions_index.append({
                "kind": "market",
                "id": mc["id"],
                "source_date": prev_day,
                "verify_date": day,
                "pre_open_valid": slot["pre_open_valid"],
                "subject": mc["item"],
                "pass_criteria": mc["pass_criteria"],
                "fail_criteria": mc["fail_criteria"],
                "verify_market": {
                    "total_amount": (market_by_day.get(day) or {}).get("total_amount"),
                    "limit_up_ex_st": (market_by_day.get(day) or {}).get("limit_up_ex_st"),
                    "limit_down_ex_st": (market_by_day.get(day) or {}).get("limit_down_ex_st"),
                    "consecutive_limit_down_ex_st": (market_by_day.get(day) or {}).get("consecutive_limit_down_ex_st"),
                    "highest_board_ex_st": (market_by_day.get(day) or {}).get("highest_board_ex_st"),
                    "indices": (market_by_day.get(day) or {}).get("indices"),
                },
            })
        verification_slots.append(slot)

    # 3. 汇总 L2 「最」点名后 T+1 / T+2 / 周末收益（存在事后修订时严格以盘前版本为准，晚修订新增项独立隔离）
    l2_calls: list[dict[str, Any]] = []
    week_end = open_days[-1]
    all_open_seq = ([prev_session] if prev_session else []) + open_days
    for seq_idx, call_day in enumerate(all_open_seq):
        entry_data = daily_entries.get(call_day)
        if not entry_data or entry_data.get("status") != "ok":
            continue
        t1_day = all_open_seq[seq_idx + 1] if seq_idx + 1 < len(all_open_seq) else None
        t2_day = all_open_seq[seq_idx + 2] if seq_idx + 2 < len(all_open_seq) else None
        # 检查是否满足 t1 事前有效（与 verification_slot 对齐）
        slot_for_t1 = next((s for s in verification_slots if s["verify_date"] == t1_day), None)
        pre_open_for_t1 = bool(slot_for_t1 and slot_for_t1["pre_open_valid"]) if t1_day else None

        pre_open_entry = pre_open_entries_by_source.get(call_day)
        if pre_open_for_t1 is True and pre_open_entry is not None:
            primary_stocks = pre_open_entry.get("l2_stocks") or []
            stock_pairs: list[tuple[dict[str, Any], bool, bool | None]] = [
                (stk, False, True) for stk in primary_stocks
            ]
            if late_revisions_by_source.get(call_day):
                pre_keys: set[str] = set()
                for stk in primary_stocks:
                    c_pre, _ = stock_index.resolve_code(stk["name"], stk.get("code_hint"))
                    pre_keys.add(c_pre or stk["name"])
                for stk in entry_data.get("l2_stocks") or []:
                    c_lat, _ = stock_index.resolve_code(stk["name"], stk.get("code_hint"))
                    if (c_lat or stk["name"]) not in pre_keys:
                        stock_pairs.append((stk, True, False))
                        gaps.append(f"{call_day} 事后修订新增 L2「{stk['name']}」已排除出事前统计")
        else:
            stock_pairs = [
                (stk, False, pre_open_for_t1) for stk in (entry_data.get("l2_stocks") or [])
            ]

        for stk, late_revision_only, call_pre_open in stock_pairs:
            code, code_source = stock_index.resolve_code(stk["name"], stk.get("code_hint"))
            if not code:
                gaps.append(f"{call_day} L2「{stk['name']}」代码状态={code_source}")
            t1_snap = stock_index.day_snapshot(code, t1_day, call_day) if (code and t1_day) else None
            t2_snap = stock_index.day_snapshot(code, t2_day, t1_day) if (code and t2_day and t1_day) else None
            t2_cum = stock_index.calc_return_pct(code, call_day, t2_day) if (code and t2_day) else None
            we_cum = (
                stock_index.calc_return_pct(code, call_day, week_end)
                if (code and call_day != week_end)
                else None
            )
            l2_calls.append({
                "call_date": call_day,
                "name": stk["name"],
                "ts_code": code,
                "code_source": code_source,
                "role": stk.get("role", ""),
                "pre_open_for_t1": call_pre_open,
                "late_revision_only": late_revision_only,
                "t1": t1_snap,
                "t2": (dict(t2_snap, cum_from_call_pct=t2_cum) if t2_snap else None),
                "week_end_date": week_end if call_day != week_end else None,
                "week_end_cum_pct": we_cum,
            })

    t1_eligible = [c for c in l2_calls if c["t1"] is not None and not c.get("late_revision_only")]
    late_excluded = [c for c in l2_calls if c.get("late_revision_only")]
    t1_verified = [c for c in t1_eligible if c["t1"]["pct_chg"] is not None and c["pre_open_for_t1"] is True]
    t1_pcts = [c["t1"]["pct_chg"] for c in t1_verified]
    we_verified = [
        c["week_end_cum_pct"]
        for c in l2_calls
        if c["week_end_cum_pct"] is not None and c["pre_open_for_t1"] is True and not c.get("late_revision_only")
    ]
    l2_summary = {
        "total_calls": len(l2_calls) - len(late_excluded),
        "late_revision_excluded_count": len(late_excluded),
        "t1_eligible_calls": len(t1_eligible),
        "t1_pre_open_verified_count": len(t1_verified),
        "t1_up_count": sum(1 for v in t1_pcts if v > 0),
        "t1_down_count": sum(1 for v in t1_pcts if v < 0),
        "t1_limit_up_count": sum(1 for c in t1_verified if c["t1"]["limit_up"]),
        "t1_limit_down_count": sum(1 for c in t1_verified if c["t1"]["limit_down"]),
        "t1_mean_pct": round(sum(t1_pcts) / len(t1_pcts), 2) if t1_pcts else None,
        "t1_median_pct": round(float(median(t1_pcts)), 2) if t1_pcts else None,
        "week_end_verified_count": len(we_verified),
        "week_end_up_count": sum(1 for v in we_verified if v > 0),
        "week_end_median_pct": round(float(median(we_verified)), 2) if we_verified else None,
    }

    # 4. 汇总 L1 情绪核心一周演变（存在事后修订时沿用盘前版本）
    l1_map: dict[str, dict[str, Any]] = {}
    for day in all_open_seq:
        entry_data = pre_open_entries_by_source.get(day) or daily_entries.get(day)
        if not entry_data or entry_data.get("status") != "ok":
            continue
        for stk in entry_data.get("l1_stocks") or []:
            name = stk["name"]
            code, code_source = stock_index.resolve_code(name, stk.get("code_hint"))
            rec = l1_map.setdefault(name, {
                "name": name,
                "ts_code": code,
                "code_source": code_source,
                "days_present": [],
                "daily_facts": [],
            })
            if not rec["ts_code"] and code:
                rec["ts_code"] = code
                rec["code_source"] = code_source
            rec["days_present"].append(day)
    for rec in l1_map.values():
        code = rec["ts_code"]
        if not code:
            gaps.append(f"L1「{rec['name']}」代码状态={rec['code_source']}")
            continue
        for i, d in enumerate(open_days):
            p = prev_session if i == 0 else open_days[i - 1]
            rec["daily_facts"].append(stock_index.day_snapshot(code, d, p))
        rec["week_cum_pct"] = (
            stock_index.calc_return_pct(code, prev_session, week_end) if prev_session else None
        )
    l1_evolution = sorted(l1_map.values(), key=lambda x: (-len(x["days_present"]), x["days_present"][0], x["name"]))

    # 5. 完美交易 vs 当日成交流水
    exec_by_day: dict[str, list[dict[str, Any]]] = {}
    for ex in trading_ctx["executions"]:
        exec_by_day.setdefault(ex["biz_date"], []).append(ex)
    perfect_trades = []
    for day in open_days:
        ed = daily_entries.get(day) or {}
        perfect_trades.append({
            "date": day,
            "handwritten_status": ed.get("status", "missing"),
            "perfect_trade": ed.get("perfect_trade"),
            "perfect_trade_status": ed.get("perfect_trade_status", "missing"),
            "execution_count": len(exec_by_day.get(day, [])),
            "executions": exec_by_day.get(day, []),
        })

    # 6. 原文待核事项汇总
    pending_rollup = []
    for day in open_days:
        ed = daily_entries.get(day) or {}
        if ed.get("status") == "ok" and ed.get("pending_items"):
            pending_rollup.append({"date": day, "items": ed["pending_items"]})

    coverage = {
        "week_open_days": len(open_days),
        "own_entries_present": own_present,
        "own_entries_missing": own_missing,
        "own_entries_failed": own_failed,
        "verification_slots_total": len(open_days),
        "verification_slots_pre_open_valid": slots_pre_open,
        "verification_slots_post_open": slots_post_open,
        "verification_slots_missing": slots_missing,
        "verification_slots_failed": slots_failed,
    }
    overall_status = "complete"
    if own_failed or slots_failed:
        overall_status = "partial"
    elif own_missing or slots_missing or slots_post_open or gaps:
        overall_status = "partial"

    return {
        "schema": SCHEMA_VERSION,
        "status": overall_status,
        "period": cal,
        "handwritten_coverage": coverage,
        "market_week": market_week,
        "verification_slots": verification_slots,
        "daily_entries": [daily_entries[d] for d in entry_days],
        "rollups": {
            "l2_summary": l2_summary,
            "l2_calls": l2_calls,
            "l1_evolution": l1_evolution,
            "perfect_trades_vs_executions": perfect_trades,
            "conditions_index": conditions_index,
            "pending_items": pending_rollup,
        },
        "trading_context": trading_ctx,
        "teacher_notes_summary": teacher_ctx,
        "gaps": list(dict.fromkeys(gaps)),
    }


def render_markdown_summary(audit: dict[str, Any]) -> str:
    """将预聚合 JSON 转为简洁可读的 Markdown 摘要（只读展示，不写库）。"""
    period = audit["period"]
    cov = audit.get("handwritten_coverage") or {}
    lines = [
        f"# 周度短线复盘预聚合 · {period['start_date']} ~ {period['end_date']}",
        "",
        f"- 状态：`{audit['status']}`｜开放日：{len(period.get('open_days') or [])} 天"
        f"（周前边界：{period.get('prev_session') or '未核验'}）",
        f"- 本周短线复盘归档：{cov.get('own_entries_present', 0)}/{cov.get('week_open_days', 0)}"
        f"（缺失 {cov.get('own_entries_missing', 0)}，损坏 {cov.get('own_entries_failed', 0)}）",
        f"- T+1 事前验证槽位：{cov.get('verification_slots_pre_open_valid', 0)}/{cov.get('verification_slots_total', 0)}"
        f"（晚录 {cov.get('verification_slots_post_open', 0)}，缺失 {cov.get('verification_slots_missing', 0)}）",
        "",
        "## L2「最」点名后事实汇总（仅统计事前有效且行情已核验样本）",
    ]
    l2s = (audit.get("rollups") or {}).get("l2_summary") or {}
    lines.append(
        f"- 总点名 {l2s.get('total_calls', 0)} 次｜事前可验 T+1：{l2s.get('t1_pre_open_verified_count', 0)}/{l2s.get('t1_eligible_calls', 0)}"
        f"｜T+1 收红 {l2s.get('t1_up_count', 0)}｜涨停 {l2s.get('t1_limit_up_count', 0)}｜跌停 {l2s.get('t1_limit_down_count', 0)}"
        f"｜T+1 中位 {l2s.get('t1_median_pct')}% / 均值 {l2s.get('t1_mean_pct')}%"
    )
    if audit.get("gaps"):
        lines.extend(["", "## 数据与口径缺口"])
        for g in audit["gaps"]:
            lines.append(f"- {g}")
    return "\n".join(lines) + "\n"
