"""定时从本机已授权的同花顺投资账本（TZZB）MCP 同步成交流水并生成每日复盘提醒。

设计原则：
1. 复用 tzzb_trade_review 的本机 codex app-server 无模型直连机制（零 LLM token 消耗）。
2. 上游账户与本地 `--account` 严格 1:1 绑定：多股票账户未显式指定 `--fund-key` 时直接拒收防串账。
3. 写入统一走标准 CLI `scripts/main.py executions import --allow-orphan-buy`，绝不直写 SQLite。
4. 每次默认回看最近 5 个自然日，并自动扩展覆盖库内仍处于 `tzzb_fee_pending=1`（最近 30 天内）的待清算流水。
5. 复盘提醒仅聚焦最近 2 个交易日（防欠账滚雪球），钉钉推送严格脱敏（不含账户 ID、总资产、可反推总资产的股数/均价/仓位比组合及原思路自由文本），并发锁串行防双发，异常以非零退出码暴露给调度器。
"""
from __future__ import annotations

import argparse
from collections.abc import Callable
from contextlib import contextmanager
from datetime import date, datetime, timedelta
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import select
import shutil
import sqlite3
import subprocess
import sys
from tempfile import NamedTemporaryFile
import time
from typing import Any
import uuid
from zoneinfo import ZoneInfo

import yaml

PROJECT_ROOT = Path(__file__).resolve().parents[2]
SCRIPT_DIR = PROJECT_ROOT / "scripts"
for _p in (str(PROJECT_ROOT), str(SCRIPT_DIR)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from services.broker_executions.parser import TZZB_SCHEMA_VERSION  # noqa: E402

DESKTOP_CODEX = Path("/Applications/ChatGPT.app/Contents/Resources/codex-cli/bin/codex")
QUERY_TIMEOUT = 45
ACCOUNT_PARAMS = {
    "fund_key": "fundKey",
    "rzrq_fund_key": "rzrqFundKey",
    "manual_id": "manualId",
    "fund_id": "fundId",
    "cust_id": "custId",
}
RUN_TZ = ZoneInfo("Asia/Shanghai")
INBOX_DIR = PROJECT_ROOT / "tmp" / "tzzb-inbox"
MAX_HISTORY_PAGES = 50
PAGE_SIZE = 100
MAX_PENDING_FEE_LOOKBACK_DAYS = 30
REQUIRED_TOOLS = {"promptAccountSelection", "queryMoneyHistory", "queryStockPosition"}
_STOCK_ACCOUNT_GROUPS = (
    ("fund_key", "fundKey"),
    ("rzrq_fund_key", "rzrqFundKey"),
    ("manual_id", "manualId"),
)


def validate_requester(requester: str) -> str:
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,48}", requester):
        raise ValueError("请提供有效的 --input-by")
    return requester


def _codex_rpc(process: subprocess.Popen, deadline: float) -> Callable:
    pending = bytearray()
    sequence = 0

    def send(method: str, params: dict | None = None, *, notify: bool = False) -> dict:
        nonlocal sequence
        request: dict[str, Any] = {"jsonrpc": "2.0", "method": method}
        if params is not None:
            request["params"] = params
        if not notify:
            sequence += 1
            request["id"] = sequence
        assert process.stdin is not None and process.stdout is not None
        process.stdin.write(json.dumps(request).encode() + b"\n")
        if notify:
            return {}
        while (remaining := deadline - time.monotonic()) > 0:
            line_end = pending.find(b"\n")
            if line_end >= 0:
                line = bytes(pending[:line_end])
                del pending[:line_end + 1]
                message = json.loads(line)
                if message.get("id") == sequence:
                    if "error" in message or not isinstance(message.get("result"), dict):
                        raise ValueError("Codex MCP 请求失败")
                    return message["result"]
                continue
            if not select.select([process.stdout], [], [], remaining)[0]:
                break
            chunk = os.read(process.stdout.fileno(), 65536)
            if not chunk:
                raise OSError("Codex 本地会话已关闭")
            pending.extend(chunk)
        raise TimeoutError("Codex MCP 请求超时")

    return send


def _payload(response: dict) -> dict:
    if response.get("isError"):
        raise ValueError("TZZB 工具失败")
    structured = response.get("structuredContent")
    if isinstance(structured, dict):
        return structured
    for block in response.get("content", []):
        if block.get("type") == "text":
            value = block["text"].strip()
            if value.startswith("```") and value.endswith("```") and "\n" in value:
                value = value.split("\n", 1)[1][:-3].strip()
            try:
                parsed = json.loads(value)
            except ValueError:
                continue
            if isinstance(parsed, dict):
                return parsed
    raise ValueError("TZZB 返回格式未核验")


def _account_arguments(accounts: dict) -> dict[str, str]:
    arguments = {}
    for group, param in ACCOUNT_PARAMS.items():
        rows = accounts.get(group)
        if not isinstance(rows, list):
            raise ValueError("TZZB 账户分类未核验")
        ids = []
        for row in rows:
            identity = row.get("id")
            if (
                row.get("param") != param
                or not isinstance(identity, str)
                or not identity.strip()
                or "," in identity
            ):
                raise ValueError("TZZB 账户标识未核验")
            ids.append(identity.strip())
        arguments[param] = ",".join(dict.fromkeys(ids))
    return arguments


def resolve_default_db_path() -> Path:
    """与 `scripts/cli/executions.py` 保持一致，优先读取 `scripts/config.yaml` 中的数据库路径。"""
    cfg_path = SCRIPT_DIR / "config.yaml"
    if cfg_path.is_file():
        try:
            cfg = yaml.safe_load(cfg_path.read_text(encoding="utf-8")) or {}
            db_rel = (cfg.get("database") or {}).get("path")
            if db_rel:
                candidate = Path(str(db_rel)).expanduser()
                if not candidate.is_absolute():
                    # main.py 在 scripts/ 目录下解析相对路径
                    candidate = (SCRIPT_DIR / candidate).resolve()
                return candidate
        except Exception:
            pass
    return (PROJECT_ROOT / "data" / "trade.db").resolve()


@contextmanager
def connect_tzzb(*, timeout_seconds: int = QUERY_TIMEOUT):
    """通过本机已保存的 Codex OAuth 凭证直连 TZZB MCP（无大模型调用）。"""
    binary = str(DESKTOP_CODEX) if DESKTOP_CODEX.is_file() else shutil.which("codex")
    if not binary:
        raise OSError("Codex CLI 不可用")
    with subprocess.Popen(
        [binary, "app-server", "--listen", "stdio://"],
        cwd=PROJECT_ROOT,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        bufsize=0,
    ) as process:
        try:
            rpc = _codex_rpc(process, time.monotonic() + timeout_seconds)
            rpc("initialize", {
                "clientInfo": {"name": "tzzb-executions-sync", "version": "1.0.0"},
                "capabilities": {"experimentalApi": True},
            })
            rpc("initialized", notify=True)
            thread = rpc("thread/start", {
                "cwd": str(PROJECT_ROOT),
                "ephemeral": True,
                "approvalPolicy": "never",
            })["thread"]["id"]
            status = rpc("mcpServerStatus/list", {
                "threadId": thread,
                "serverName": "TZZB",
                "detail": "toolsAndAuthOnly",
            })
            server = next((item for item in status["data"] if item["name"] == "TZZB"), {})
            if server.get("authStatus") != "oAuth" or not server.get("tools"):
                raise ValueError("TZZB 授权或工具不可用")
            if not REQUIRED_TOOLS.issubset(server["tools"]):
                raise ValueError("TZZB 成交流水/持仓工具不完整")

            def query(tool: str, arguments: dict[str, Any]) -> dict[str, Any]:
                return _payload(rpc("mcpServer/tool/call", {
                    "threadId": thread,
                    "server": "TZZB",
                    "tool": tool,
                    "arguments": arguments,
                }))

            yield query
        finally:
            if process.poll() is None:
                process.terminate()
                try:
                    process.wait(timeout=2)
                except subprocess.TimeoutExpired:
                    process.kill()


def _select_single_stock_account(
    accounts_raw: dict[str, Any],
    *,
    requested_fund_key: str | None = None,
) -> tuple[str, dict[str, Any]]:
    """严格绑定单一股票账户，防止多账户静默合并写入同一本地 account_id。"""
    _account_arguments(accounts_raw)  # 复用既有结构校验
    candidates: list[dict[str, Any]] = []
    for group, param in _STOCK_ACCOUNT_GROUPS:
        for row in accounts_raw.get(group) or []:
            acct_id = str(row.get("id") or "").strip()
            if acct_id:
                candidates.append({
                    "group": group,
                    "param": param,
                    "id": acct_id,
                    "lastSyncTime": row.get("lastSyncTime"),
                })

    if not candidates:
        return "no_accounts", {}

    if requested_fund_key:
        matched = [c for c in candidates if c["id"] == requested_fund_key.strip()]
        if not matched:
            return "account_not_found", {}
        if len(matched) > 1:
            return "ambiguous_multiple_accounts", {}
        return "ok", matched[0]

    if len(candidates) > 1:
        return "ambiguous_multiple_accounts", {"account_count": len(candidates)}

    return "ok", candidates[0]


def fetch_tzzb_bundle(
    start_date: date,
    end_date: date,
    *,
    fund_key: str | None = None,
    query_fn=None,
) -> dict[str, Any]:
    """拉取单一绑定股票账户的分页成交流水、实盘持仓与当日盈亏。"""
    def _run(query) -> dict[str, Any]:
        accounts_raw = query("promptAccountSelection", {"scope": "all"})
        sel_status, selected = _select_single_stock_account(
            accounts_raw, requested_fund_key=fund_key,
        )
        if sel_status != "ok":
            return {
                "status": sel_status,
                "last_sync_time": None,
                "fund_key": "",
                "records": [],
                "positions": {},
                "positions_status": "skipped",
                "day_profit": {},
                "day_profit_status": "skipped",
                "pagination": {"pages_fetched": 0, "max_page": 0, "complete": False},
            }

        stock_args = {"fundKey": "", "rzrqFundKey": "", "manualId": ""}
        stock_args[selected["param"]] = selected["id"]
        full_acct_args = {**stock_args, "fundId": "", "custId": ""}
        last_sync_time = str(selected["lastSyncTime"]) if selected.get("lastSyncTime") else None

        records: list[dict[str, Any]] = []
        start_str = start_date.strftime("%Y%m%d")
        end_str = end_date.strftime("%Y%m%d")
        pages_fetched = 0
        expected_max_page: int | None = None
        pagination_status = "ok"
        seen_page_hashes: set[str] = set()

        for page in range(1, MAX_HISTORY_PAGES + 1):
            resp = query("queryMoneyHistory", {
                "page": str(page),
                "count": str(PAGE_SIZE),
                "startDate": start_str,
                "endDate": end_str,
                **stock_args,
            })
            if not isinstance(resp, dict) or not isinstance(resp.get("list"), list):
                return {
                    "status": "source_failed",
                    "error": "invalid_money_history_payload",
                    "last_sync_time": last_sync_time,
                    "fund_key": selected["id"],
                    "records": [],
                    "positions": {},
                    "positions_status": "skipped",
                    "day_profit": {},
                    "day_profit_status": "skipped",
                    "pagination": {"pages_fetched": pages_fetched, "max_page": expected_max_page or 0, "complete": False},
                }

            resp_page = resp.get("page")
            if resp_page is not None and str(resp_page).strip() != str(page):
                pagination_status = "pagination_page_mismatch"
                break

            raw_max_page = resp.get("maxPage")
            try:
                max_page = int(raw_max_page)
            except (TypeError, ValueError):
                max_page = -1
            if max_page < 0:
                return {
                    "status": "source_failed",
                    "error": "invalid_max_page",
                    "last_sync_time": last_sync_time,
                    "fund_key": selected["id"],
                    "records": [],
                    "positions": {},
                    "positions_status": "skipped",
                    "day_profit": {},
                    "day_profit_status": "skipped",
                    "pagination": {"pages_fetched": pages_fetched, "max_page": max_page, "complete": False},
                }

            page_list = resp["list"]
            if expected_max_page is None:
                expected_max_page = max_page
            elif max_page != expected_max_page:
                pagination_status = "pagination_max_page_changed"
                break

            pages_fetched += 1

            # maxPage == 0 必须对应空列表，否则视为上游分页契约异常
            if max_page == 0:
                if page_list:
                    pagination_status = "pagination_inconsistent"
                break
            if not page_list and page <= max_page:
                pagination_status = "pagination_incomplete"
                break

            page_hash = hashlib.sha256(
                json.dumps(page_list, sort_keys=True, ensure_ascii=False).encode("utf-8")
            ).hexdigest()
            if page > 1 and page_hash in seen_page_hashes:
                pagination_status = "pagination_duplicate_page"
                break
            seen_page_hashes.add(page_hash)

            records.extend(item for item in page_list if isinstance(item, dict))
            if page >= max_page:
                break
        else:
            if (expected_max_page or 0) > MAX_HISTORY_PAGES:
                pagination_status = "pagination_truncated"

        if pagination_status != "ok":
            return {
                "status": pagination_status,
                "last_sync_time": last_sync_time,
                "fund_key": selected["id"],
                "records": [],
                "positions": {},
                "positions_status": "skipped",
                "day_profit": {},
                "day_profit_status": "skipped",
                "pagination": {
                    "pages_fetched": pages_fetched,
                    "max_page": expected_max_page,
                    "complete": False,
                },
            }

        positions: dict[str, Any] = {}
        positions_status = "ok"
        try:
            pos_resp = query("queryStockPosition", stock_args)
            if isinstance(pos_resp, dict) and isinstance(pos_resp.get("holdings"), list):
                positions = pos_resp
            else:
                positions_status = "source_failed"
        except Exception:
            positions_status = "source_failed"

        day_profit: dict[str, Any] = {}
        day_profit_status = "ok"
        try:
            dp_resp = query("queryDayProfitSummary", {
                "date": end_str,
                **full_acct_args,
            })
            if isinstance(dp_resp, dict):
                day_profit = dp_resp
            else:
                day_profit_status = "source_failed"
        except Exception:
            day_profit_status = "source_failed"

        return {
            "status": "ok",
            "last_sync_time": last_sync_time,
            "fund_key": selected["id"],
            "records": records,
            "positions": positions,
            "positions_status": positions_status,
            "day_profit": day_profit,
            "day_profit_status": day_profit_status,
            "pagination": {
                "pages_fetched": pages_fetched,
                "max_page": expected_max_page,
                "complete": True,
            },
        }

    if query_fn is not None:
        return _run(query_fn)
    with connect_tzzb(timeout_seconds=max(QUERY_TIMEOUT, 90)) as query:
        return _run(query)


def _write_private_file(path: Path, content: str) -> None:
    """以原子替换和 0o600 权限写入包含账本明细的本地敏感文件。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile(
        mode="w",
        dir=path.parent,
        prefix=f".{path.name}.",
        encoding="utf-8",
        delete=False,
    ) as handle:
        tmp_path = Path(handle.name)
        try:
            os.chmod(tmp_path, 0o600)
            handle.write(content)
            handle.flush()
            tmp_path.replace(path)
        finally:
            tmp_path.unlink(missing_ok=True)


def write_snapshot(
    bundle: dict[str, Any],
    *,
    start_date: date,
    end_date: date,
    out_dir: Path = INBOX_DIR,
) -> Path:
    """将拉取的原始 TZZB 成交明细写入每次运行独立、权限 0o600 的快照文件。"""
    out_dir.mkdir(parents=True, exist_ok=True)
    now = datetime.now(RUN_TZ)
    fetched_at = now.isoformat(timespec="seconds")
    ts = now.strftime("%Y%m%d_%H%M%S")
    nonce = uuid.uuid4().hex[:8]
    payload = {
        "schema_version": TZZB_SCHEMA_VERSION,
        "fetched_at": fetched_at,
        "fund_key": bundle.get("fund_key") or "",
        "last_sync_time": bundle.get("last_sync_time"),
        "start_date": start_date.isoformat(),
        "end_date": end_date.isoformat(),
        "records": bundle.get("records") or [],
    }
    path = out_dir / f"tzzb_money_history_{start_date.isoformat()}_{end_date.isoformat()}_{ts}_{nonce}.json"
    _write_private_file(path, json.dumps(payload, ensure_ascii=False, indent=2) + "\n")
    return path


def run_cli_import(
    snapshot_path: Path,
    *,
    account_id: str,
    input_by: str,
    dry_run: bool,
) -> dict[str, Any]:
    """通过仓库标准 CLI `scripts/main.py executions import` 执行幂等入库。"""
    project_python = PROJECT_ROOT / "scripts" / "project-python"
    python_bin = str(project_python) if project_python.is_file() else sys.executable
    cmd = [
        python_bin,
        str(PROJECT_ROOT / "scripts" / "main.py"),
        "executions",
        "import",
        "--file",
        str(snapshot_path),
        "--account",
        account_id,
        "--input-by",
        input_by,
        "--allow-orphan-buy",
        "--json",
    ]
    if dry_run:
        cmd.append("--dry-run")
    proc = subprocess.run(
        cmd,
        cwd=str(PROJECT_ROOT),
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    if proc.returncode != 0:
        raise RuntimeError(f"executions import failed: {proc.stderr.strip() or proc.stdout.strip()}")
    raw_out = proc.stdout.strip()
    start_idx = raw_out.find("{")
    if start_idx < 0:
        raise RuntimeError(f"executions import returned non-JSON: {raw_out[:200]}")
    return json.loads(raw_out[start_idx:])


def _db_readonly_conn(db_path: Path | None = None) -> sqlite3.Connection:
    target = (db_path or resolve_default_db_path()).resolve()
    conn = sqlite3.connect(f"file:{target}?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    return conn


def _earliest_pending_fee_date(
    *,
    account_id: str,
    as_of: date,
    db_path: Path | None = None,
) -> tuple[date | None, int]:
    """查找库内近 30 天仍待清算的最早交易日，并统计超 30 天未清算的历史行数。"""
    floor_date = (as_of - timedelta(days=MAX_PENDING_FEE_LOOKBACK_DAYS)).isoformat()
    try:
        conn = _db_readonly_conn(db_path)
    except sqlite3.Error:
        return None, 0
    try:
        row = conn.execute(
            """
            SELECT MIN(biz_date) AS earliest
              FROM broker_executions
             WHERE account_id = ?
               AND source_format = 'tzzb-json'
               AND COALESCE(is_void, 0) = 0
               AND ABS(COALESCE(total_fees, 0)) < 1e-9
               AND biz_date >= ?
               AND biz_date <= ?
            """,
            (account_id, floor_date, as_of.isoformat()),
        ).fetchone()
        stale_row = conn.execute(
            """
            SELECT COUNT(*) AS cnt
              FROM broker_executions
             WHERE account_id = ?
               AND source_format = 'tzzb-json'
               AND COALESCE(is_void, 0) = 0
               AND ABS(COALESCE(total_fees, 0)) < 1e-9
               AND biz_date < ?
            """,
            (account_id, floor_date),
        ).fetchone()
        stale_cnt = int(stale_row["cnt"] or 0) if stale_row else 0
        if row and row["earliest"]:
            return date.fromisoformat(str(row["earliest"])), stale_cnt
        return None, stale_cnt
    except (sqlite3.Error, ValueError):
        return None, 0
    finally:
        conn.close()


def _recent_open_dates(conn: sqlite3.Connection, as_of: date, count: int = 2) -> tuple[list[str], bool]:
    """返回最近 N 个开放日及是否触发降级回退（仅当日历覆盖到 as_of 且足额才认为完整）。"""
    try:
        max_row = conn.execute("SELECT MAX(date) AS mx FROM trade_calendar").fetchone()
        cal_max = str(max_row["mx"]) if (max_row and max_row["mx"]) else ""
        if cal_max >= as_of.isoformat():
            rows = conn.execute(
                "SELECT date FROM trade_calendar WHERE date <= ? AND is_open = 1 ORDER BY date DESC LIMIT ?",
                (as_of.isoformat(), count),
            ).fetchall()
            days = [str(r["date"]) for r in rows]
            if len(days) == count:
                return sorted(days), False
    except sqlite3.Error:
        pass
    return [(as_of - timedelta(days=i)).isoformat() for i in range(count - 1, -1, -1)], True


def _to_float(value: Any) -> float | None:
    if value is None or value == "":
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _to_int(value: Any) -> int:
    try:
        return int(float(value or 0))
    except (TypeError, ValueError):
        return 0


def build_daily_review_todo(
    *,
    as_of: date,
    account_id: str,
    bundle: dict[str, Any],
    db_path: Path | None = None,
    window_open_days: int = 2,
) -> dict[str, Any]:
    """构建最近 2 个交易日的「主观复盘待办清单」与实盘持仓对账摘要。"""
    positions_status = str(bundle.get("positions_status") or "source_failed")
    positions = bundle.get("positions") or {}
    total_asset = _to_float(positions.get("totalAsset")) if positions_status == "ok" else None
    position_ratio = _to_float(positions.get("positionRatio")) if positions_status == "ok" else None
    live_holdings_list = (positions.get("holdings") or []) if positions_status == "ok" else []
    live_by_code = {
        str(h.get("stockCode") or "").strip(): h
        for h in live_holdings_list
        if isinstance(h, dict) and h.get("stockCode")
    }

    day_profit_map: dict[str, dict[str, Any]] = {}
    pl_block = (bundle.get("day_profit") or {}).get("profitlossCode") or {}
    cols = pl_block.get("columns") or []
    for row in pl_block.get("rows") or []:
        if isinstance(row, list) and len(row) == len(cols):
            item = dict(zip(cols, row))
            code = str(item.get("code") or "").strip()
            if code:
                day_profit_map[code] = item

    conn = _db_readonly_conn(db_path)
    try:
        recent_days, calendar_fallback = _recent_open_dates(conn, as_of, count=window_open_days)
        date_from = recent_days[0]
        date_to = as_of.isoformat()

        # 1. 最近 2 个开放日内买入且尚未关联 trade_thesis 的标的；
        #    若同标的在窗口内买入后已被完全卖出清仓（净股数 <= 0 且实盘不持有），排除待开仓
        orphan_rows = conn.execute(
            """
            SELECT biz_date, stock_code, stock_name,
                   SUM(shares) AS total_shares,
                   SUM(amount) AS total_amount,
                   COUNT(*) AS fill_count
              FROM broker_executions
             WHERE account_id = ?
               AND direction = 'buy'
               AND thesis_id IS NULL
               AND COALESCE(is_void, 0) = 0
               AND biz_date >= ?
               AND biz_date <= ?
             GROUP BY biz_date, stock_code, stock_name
             ORDER BY biz_date DESC, total_amount DESC
            """,
            (account_id, date_from, date_to),
        ).fetchall()

        # 计算窗口内各股净买入（用于判断孤儿买入是否随后清仓）
        net_rows = conn.execute(
            """
            SELECT stock_code,
                   SUM(CASE WHEN direction = 'buy' THEN shares ELSE -shares END) AS net_shares
              FROM broker_executions
             WHERE account_id = ?
               AND thesis_id IS NULL
               AND COALESCE(is_void, 0) = 0
               AND biz_date >= ?
               AND biz_date <= ?
             GROUP BY stock_code
            """,
            (account_id, date_from, date_to),
        ).fetchall()
        net_by_code = {str(r["stock_code"]): int(r["net_shares"] or 0) for r in net_rows}

        pending_thesis_open: list[dict[str, Any]] = []
        for r in orphan_rows:
            code = str(r["stock_code"])
            live = live_by_code.get(code) or {}
            live_hold_shares = _to_int(live.get("holdQuantity")) if positions_status == "ok" else None
            # 仅在实盘持仓接口健康且明确显示当前已清仓（holdQuantity==0）时，排除窗口内买后即卖的孤儿买单；
            # 若持仓接口不可用则保守保留，避免「先卖旧仓、后新买」被窗口净额误排。
            if positions_status == "ok" and live_hold_shares == 0 and net_by_code.get(code, 0) <= 0:
                continue

            shares = int(r["total_shares"] or 0)
            amount = float(r["total_amount"] or 0.0)
            avg_price = round(amount / shares, 3) if shares > 0 else 0.0
            est_pos_pct = round(amount / total_asset, 4) if (total_asset and total_asset > 0) else None
            pl = day_profit_map.get(code) or {}
            pending_thesis_open.append({
                "biz_date": str(r["biz_date"]),
                "stock_code": code,
                "stock_name": str(r["stock_name"]),
                "shares": shares,
                "avg_price": avg_price,
                "amount": round(amount, 2),
                "fill_count": int(r["fill_count"] or 1),
                "est_position_pct": est_pos_pct,
                "live_hold_shares": live_hold_shares,
                "live_hold_days": _to_int(live.get("holdDays")) if positions_status == "ok" else 0,
                "live_current_price": _to_float(live.get("currentPrice")) if positions_status == "ok" else None,
                "day_profit": _to_float(pl.get("profitloss")),
                "day_profit_rate": _to_float(pl.get("profitloss_rate")),
            })

        # 2. 最近 2 个开放日内关闭且尚未写 thesis_review 的交易思路
        pending_reviews_rows = conn.execute(
            """
            SELECT t.id AS thesis_id, t.stock_code, t.stock_name,
                   t.opened_at, t.closed_at, t.entry_reason, t.sector
              FROM trade_thesis t
              LEFT JOIN thesis_review r ON r.thesis_id = t.id
             WHERE t.account_id = ?
               AND t.status = 'closed'
               AND r.thesis_id IS NULL
               AND t.closed_at >= ?
               AND t.closed_at <= ?
             ORDER BY t.closed_at DESC, t.id DESC
            """,
            (account_id, date_from, date_to),
        ).fetchall()
        pending_thesis_review = [dict(r) for r in pending_reviews_rows]

        # 3. 最近 2 个开放日所有有效成交流水统计
        recent_exec_rows = conn.execute(
            """
            SELECT biz_date, direction, COUNT(*) AS cnt
              FROM broker_executions
             WHERE account_id = ?
               AND COALESCE(is_void, 0) = 0
               AND biz_date >= ?
               AND biz_date <= ?
             GROUP BY biz_date, direction
            """,
            (account_id, date_from, date_to),
        ).fetchall()
        today_buys = sum(int(r["cnt"]) for r in recent_exec_rows if r["biz_date"] == date_to and r["direction"] == "buy")
        today_sells = sum(int(r["cnt"]) for r in recent_exec_rows if r["biz_date"] == date_to and r["direction"] == "sell")

        # 4. 实盘持仓 vs 本地 holdings 对账（仅 positions_status == 'ok' 时执行，防止查询失败误报实盘零持仓）
        reconciliation_diffs: list[dict[str, Any]] = []
        if positions_status == "ok":
            db_holdings = conn.execute(
                "SELECT stock_code, stock_name, shares, entry_price, thesis_id FROM holdings WHERE status = 'active'"
            ).fetchall()
            db_by_code = {str(r["stock_code"]).split(".", 1)[0]: dict(r) for r in db_holdings}

            all_codes = sorted(set(live_by_code.keys()) | set(db_by_code.keys()))
            for code in all_codes:
                live = live_by_code.get(code)
                local = db_by_code.get(code)
                live_shares = _to_int(live.get("holdQuantity")) if live else 0
                local_shares = _to_int(local.get("shares")) if local else 0
                if live_shares != local_shares:
                    reconciliation_diffs.append({
                        "stock_code": code,
                        "stock_name": (live or {}).get("stockName") or (local or {}).get("stock_name") or "",
                        "tzzb_shares": live_shares,
                        "local_shares": local_shares,
                    })
    finally:
        conn.close()

    return {
        "as_of": as_of.isoformat(),
        "window_dates": recent_days,
        "calendar_fallback": calendar_fallback,
        "account_id": account_id,
        "last_sync_time": bundle.get("last_sync_time"),
        "positions_status": positions_status,
        "today_buy_fills": today_buys,
        "today_sell_fills": today_sells,
        "position_ratio": position_ratio,
        "live_holding_count": len(live_by_code) if positions_status == "ok" else None,
        "pending_thesis_open": pending_thesis_open,
        "pending_thesis_review": pending_thesis_review,
        "reconciliation_diffs": reconciliation_diffs,
    }


def render_todo_markdown(todo: dict[str, Any], *, redact_money: bool = False) -> str:
    """渲染每日主观交易复盘待办。

    redact_money=True（钉钉推送专用）：严格只发固定脱敏字段（股票名/代码/日期/标签/计数），
    绝不发送账户 ID、总资产、可反推总资产的股数/均价/仓位比组合，以及 `entry_reason` 自由文本。
    """
    as_of = todo["as_of"]
    opens = todo.get("pending_thesis_open") or []
    reviews = todo.get("pending_thesis_review") or []
    diffs = todo.get("reconciliation_diffs") or []

    if redact_money:
        lines = [
            f"### 今日交易复盘待办（{as_of}）",
            "",
            f"- 今日成交：买入 {todo['today_buy_fills']} 笔 / 卖出 {todo['today_sell_fills']} 笔",
        ]
        if todo.get("last_sync_time"):
            lines.append(f"- 投资账本最近同步：`{todo['last_sync_time']}`")
        if opens:
            lines.extend(["", f"#### 待补开仓思路（{len(opens)} 项，预计 2 分钟）"])
            for item in opens:
                tag = "加仓/做T" if item.get("live_hold_days", 0) > 1 else "新开仓"
                lines.append(
                    f"- **{item['stock_name']}（{item['stock_code']}）** · {item['biz_date']} {tag}"
                )
            lines.append("> 回复 Agent 口头说两句即可：① 买入理由/模式 ② 什么情况算看错")
        if reviews:
            lines.extend(["", f"#### 待做清仓复盘（{len(reviews)} 项）"])
            for item in reviews:
                lines.append(
                    f"- **{item['stock_name']}（{item['stock_code']}）** · {item['opened_at']} → {item['closed_at']}"
                )
            lines.append("> 回复 Agent：① 按计划执行打分（0/1/2） ② 一句话教训")
        if todo.get("positions_status") != "ok":
            lines.append("\n- 持仓对账状态：本次持仓查询未就绪，已跳过对账")
        elif diffs:
            lines.append(f"\n- 持仓对账提示：本地与实盘存在 {len(diffs)} 只标的数量差异（详情见本地待办文件）")
        lines.extend(["", "打开对话发送 **「今日交易复盘」**，即可直接用大白话完成录入。"])
        return "\n".join(lines) + "\n"

    # 本地完整版（含均价/股数/仓位比/盈亏/原思路，仅写本机 0o600 文件）
    pos_ratio = todo.get("position_ratio")
    pos_text = f"{pos_ratio * 100:.1f}%" if pos_ratio is not None else "未知"
    holding_count_text = (
        f"持仓 {todo['live_holding_count']} 只"
        if todo.get("live_holding_count") is not None
        else "持仓未核验"
    )
    lines = [
        f"### 今日交易复盘待办（{as_of}）",
        "",
        f"- 今日成交：买入 {todo['today_buy_fills']} 笔 / 卖出 {todo['today_sell_fills']} 笔 · 当前仓位 {pos_text}（{holding_count_text}）",
    ]
    if todo.get("last_sync_time"):
        lines.append(f"- 投资账本最近同步：`{todo['last_sync_time']}`")

    if opens:
        lines.extend(["", f"#### 待补开仓思路（{len(opens)} 项，预计 2 分钟）"])
        for item in opens:
            pct = f"约 {item['est_position_pct'] * 100:.1f}% 仓" if item.get("est_position_pct") is not None else "仓位待核"
            tag = "加仓/做T" if item.get("live_hold_days", 0) > 1 else "新开仓"
            detail = (
                f"**{item['stock_name']}（{item['stock_code']}）** · {item['biz_date']} {tag} · "
                f"{item['shares']} 股 @ {item['avg_price']:.2f}（{pct}）"
            )
            if item.get("day_profit") is not None:
                detail += f" · 当日盈亏 {item['day_profit']:+.2f}"
            lines.append(f"- {detail}")
        lines.append("> 只需口头回复：① 一句话买入理由/模式 ② 跌破什么条件算看错")

    if reviews:
        lines.extend(["", f"#### 待做清仓复盘（{len(reviews)} 项）"])
        for item in reviews:
            lines.append(
                f"- **{item['stock_name']}（{item['stock_code']}）** · "
                f"{item['opened_at']} → {item['closed_at']}（原思路：{item['entry_reason']}）"
            )
        lines.append("> 只需口头回复：① 按计划执行打分（0/1/2） ② 一句话教训")

    if todo.get("positions_status") != "ok":
        lines.extend(["", "- 持仓对账状态：本次持仓接口未就绪，已跳过对账"])
    elif diffs:
        lines.extend(["", f"#### 持仓对账提示（{len(diffs)} 项差异）"])
        for d in diffs:
            lines.append(
                f"- {d['stock_name']}（{d['stock_code']}）：实盘 {d['tzzb_shares']} 股 vs 本地 {d['local_shares']} 股"
            )

    lines.extend([
        "",
        "打开对话发送 **「今日交易复盘」**，即可直接用大白话完成录入。",
    ])
    return "\n".join(lines) + "\n"


def _reminder_fingerprint(todo: dict[str, Any]) -> str:
    core = {
        "account_id": todo.get("account_id") or "default",
        "as_of": todo["as_of"],
        "opens": [
            (x["biz_date"], x["stock_code"], x["shares"])
            for x in (todo.get("pending_thesis_open") or [])
        ],
        "reviews": [
            int(x["thesis_id"]) for x in (todo.get("pending_thesis_review") or [])
        ],
    }
    raw = json.dumps(core, sort_keys=True, ensure_ascii=False)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]


def maybe_push_reminder(
    todo: dict[str, Any],
    *,
    out_dir: Path = INBOX_DIR,
    pusher=None,
) -> dict[str, Any]:
    """当最近 2 个开放日有待补项时，在文件锁保护下推送脱敏钉钉提醒（同指纹去重，防并发双发）。"""
    opens = todo.get("pending_thesis_open") or []
    reviews = todo.get("pending_thesis_review") or []
    if not opens and not reviews:
        return {"pushed": False, "reason": "nothing_pending"}

    account_id = str(todo.get("account_id") or "default")
    fingerprint = _reminder_fingerprint(todo)
    out_dir.mkdir(parents=True, exist_ok=True)
    lock_path = out_dir / f".reminder-{account_id}-{todo['as_of']}.lock"
    receipt_path = out_dir / f"reminder-sent-{account_id}-{todo['as_of']}.json"

    with open(lock_path, "a+", encoding="utf-8") as lock_file:
        fcntl.flock(lock_file.fileno(), fcntl.LOCK_EX)
        try:
            sent_history: list[str] = []
            if receipt_path.exists():
                try:
                    prev = json.loads(receipt_path.read_text(encoding="utf-8"))
                    if isinstance(prev.get("sent_fingerprints"), list):
                        sent_history = [str(x) for x in prev["sent_fingerprints"]]
                    elif prev.get("fingerprint") and prev.get("pushed") is True:
                        sent_history = [str(prev["fingerprint"])]
                    if fingerprint in sent_history:
                        return {"pushed": False, "reason": "duplicate_fingerprint", "fingerprint": fingerprint}
                except Exception:
                    pass

            if pusher is None:
                from pushers.dingtalk_pusher import DingTalkPusher  # noqa: WPS433

                pusher = DingTalkPusher({})
                if not pusher.initialize():
                    return {"pushed": False, "reason": "dingtalk_not_configured"}

            title = f"今日交易复盘待办（{todo['as_of']}）"
            content = render_todo_markdown(todo, redact_money=True)
            ok = bool(pusher.send_markdown(title, content))
            if ok:
                sent_history.append(fingerprint)
                receipt = {
                    "account_id": account_id,
                    "as_of": todo["as_of"],
                    "fingerprint": fingerprint,
                    "sent_fingerprints": sent_history,
                    "pushed": True,
                    "sent_at": datetime.now(RUN_TZ).isoformat(timespec="seconds"),
                    "pending_open_count": len(opens),
                    "pending_review_count": len(reviews),
                }
                _write_private_file(
                    receipt_path, json.dumps(receipt, ensure_ascii=False, indent=2) + "\n",
                )
            return {"pushed": ok, "reason": "sent" if ok else "send_failed", "fingerprint": fingerprint}
        finally:
            fcntl.flock(lock_file.fileno(), fcntl.LOCK_UN)


def run_sync(
    *,
    start_date: date,
    end_date: date,
    account_id: str,
    input_by: str,
    fund_key: str | None = None,
    dry_run: bool = False,
    push_reminder: bool = False,
    out_dir: Path = INBOX_DIR,
    db_path: Path | None = None,
    query_fn=None,
    pusher=None,
) -> dict[str, Any]:
    bundle = fetch_tzzb_bundle(start_date, end_date, fund_key=fund_key, query_fn=query_fn)
    if bundle.get("status") != "ok":
        return {
            "status": bundle.get("status", "source_failed"),
            "error": bundle.get("error"),
            "pagination": bundle.get("pagination"),
            "imported": None,
            "reminder": None,
        }

    snapshot_path = write_snapshot(bundle, start_date=start_date, end_date=end_date, out_dir=out_dir)
    try:
        import_result = run_cli_import(
            snapshot_path,
            account_id=account_id,
            input_by=input_by,
            dry_run=dry_run,
        )
    finally:
        if dry_run:
            snapshot_path.unlink(missing_ok=True)

    import_failed = int(import_result.get("failed") or 0)
    import_conflicts = int(import_result.get("conflicts") or 0)
    has_import_issues = import_failed > 0 or import_conflicts > 0

    todo = build_daily_review_todo(
        as_of=end_date,
        account_id=account_id,
        bundle=bundle,
        db_path=db_path,
    )
    out_dir.mkdir(parents=True, exist_ok=True)
    todo_json_path = out_dir / f"daily-review-todo-{account_id}-{end_date.isoformat()}.json"
    todo_md_path = out_dir / f"daily-review-todo-{account_id}-{end_date.isoformat()}.md"
    if not dry_run:
        _write_private_file(todo_json_path, json.dumps(todo, ensure_ascii=False, indent=2) + "\n")
        _write_private_file(todo_md_path, render_todo_markdown(todo, redact_money=False))

    reminder_result = None
    if push_reminder and not dry_run:
        if has_import_issues:
            reminder_result = {"pushed": False, "reason": "skipped_due_to_import_issues"}
        elif todo.get("calendar_fallback"):
            reminder_result = {"pushed": False, "reason": "skipped_due_to_calendar_fallback"}
        else:
            reminder_result = maybe_push_reminder(todo, out_dir=out_dir, pusher=pusher)

    reminder_failed = bool(
        reminder_result
        and reminder_result.get("reason") in {"send_failed", "dingtalk_not_configured"}
    )
    if has_import_issues:
        overall_status = "partial_import_error"
    elif reminder_failed:
        overall_status = "reminder_failed"
    else:
        overall_status = "ok"
    return {
        "status": overall_status,
        "start_date": start_date.isoformat(),
        "end_date": end_date.isoformat(),
        "last_sync_time": bundle.get("last_sync_time"),
        "positions_status": bundle.get("positions_status"),
        "day_profit_status": bundle.get("day_profit_status"),
        "pagination": bundle.get("pagination"),
        "fetched_records": len(bundle.get("records") or []),
        "snapshot_path": None if dry_run else str(snapshot_path),
        "import": {
            "parsed": import_result.get("parsed"),
            "inserted": import_result.get("inserted"),
            "updated": import_result.get("updated", 0),
            "skipped": import_result.get("skipped"),
            "conflicts": import_conflicts,
            "failed": import_failed,
            "auto_closed_thesis_ids": import_result.get("auto_closed_thesis_ids") or [],
            "dry_run": import_result.get("dry_run"),
        },
        "todo_summary": {
            "pending_thesis_open": len(todo.get("pending_thesis_open") or []),
            "pending_thesis_review": len(todo.get("pending_thesis_review") or []),
            "reconciliation_diffs": len(todo.get("reconciliation_diffs") or []),
            "calendar_fallback": todo.get("calendar_fallback"),
            "todo_md_path": str(todo_md_path) if not dry_run else None,
        },
        "reminder": reminder_result,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description="从同花顺投资账本 MCP 自动同步成交流水并推送每日复盘提醒")
    parser.add_argument("--start-date", type=date.fromisoformat, help="起始日期 YYYY-MM-DD（默认回看 --lookback-days 天）")
    parser.add_argument("--end-date", type=date.fromisoformat, help="结束日期 YYYY-MM-DD（默认今日）")
    parser.add_argument("--lookback-days", type=int, default=5, help="未指定起始日期时的自然日回看天数（默认 5）")
    parser.add_argument("--account", default="default", help="本地账户标识（默认 default）")
    parser.add_argument("--fund-key", default=None, help="绑定上游 TZZB 账户 ID（多账户时必填）")
    parser.add_argument("--input-by", required=True, help="运行请求者标识（如 launchd / USER）")
    parser.add_argument("--dry-run", action="store_true", help="仅拉取预演，不入库不推送不落盘")
    parser.add_argument("--push-reminder", action="store_true", help="有待补交易思路/清仓复盘时推送脱敏钉钉提醒")
    parser.add_argument("--json", action="store_true", help="输出完整 JSON 摘要")
    args = parser.parse_args()

    try:
        requester = validate_requester(args.input_by)
    except ValueError as exc:
        parser.error(str(exc))

    today = datetime.now(RUN_TZ).date()
    end_d = args.end_date or today
    stale_pending_fee_count = 0
    if args.start_date:
        start_d = args.start_date
    else:
        start_d = end_d - timedelta(days=max(args.lookback_days, 1))
        # 自动覆盖仍处于待清算（total_fees=0，近 30 天内）的历史流水，避免跨过固定滑窗漏补费
        earliest_pending, stale_pending_fee_count = _earliest_pending_fee_date(
            account_id=args.account, as_of=end_d,
        )
        if earliest_pending is not None and earliest_pending < start_d:
            start_d = earliest_pending
    if start_d > end_d:
        parser.error("--start-date 不能晚于 --end-date")

    result = run_sync(
        start_date=start_d,
        end_date=end_d,
        account_id=args.account,
        input_by=requester,
        fund_key=args.fund_key,
        dry_run=args.dry_run,
        push_reminder=args.push_reminder,
    )
    if stale_pending_fee_count:
        result["stale_pending_fee_count"] = stale_pending_fee_count
    if args.json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
    else:
        imp = result.get("import") or {}
        todo = result.get("todo_summary") or {}
        print(
            f"[tzzb-sync] status={result.get('status')} range={start_d}..{end_d} "
            f"fetched={result.get('fetched_records', 0)} "
            f"inserted={imp.get('inserted')} updated={imp.get('updated')} "
            f"skipped={imp.get('skipped')} conflicts={imp.get('conflicts')} "
            f"failed={imp.get('failed')} "
            f"positions={result.get('positions_status')} "
            f"pending_open={todo.get('pending_thesis_open')} "
            f"pending_review={todo.get('pending_thesis_review')} "
            f"reminder={result.get('reminder')}"
        )

    if result.get("status") != "ok":
        sys.exit(1)


if __name__ == "__main__":
    main()
