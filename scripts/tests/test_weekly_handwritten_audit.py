"""周度综合复盘只读预聚合服务与 CLI 专项测试。"""
from __future__ import annotations

import json
from pathlib import Path
import sqlite3
import subprocess
import sys

import pytest

from services.handwritten_review import SECTIONS, amend_entry, import_entry
from services.weekly_handwritten_audit import build_weekly_audit, render_markdown_summary


def _make_test_db(db_path: Path, *, missing_cal_day: str | None = None, conflict_code: str | None = None) -> None:
    conn = sqlite3.connect(db_path)
    conn.executescript(
        """
        CREATE TABLE trade_calendar (date TEXT PRIMARY KEY, is_open INTEGER, exchange TEXT);
        CREATE TABLE daily_market (
            date TEXT PRIMARY KEY,
            sh_index_close REAL, sh_index_change_pct REAL, sz_index_change_pct REAL,
            total_amount REAL, advance_count INTEGER, decline_count INTEGER,
            limit_up_count INTEGER, limit_down_count INTEGER, broken_rate REAL,
            highest_board INTEGER, margin_balance REAL, raw_data TEXT
        );
        CREATE TABLE raw_interface_payloads (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            interface_name TEXT, target_date TEXT, status TEXT, payload_json TEXT
        );
        CREATE TABLE fact_entities (entity_type TEXT, entity_code TEXT, entity_name TEXT);
        CREATE TABLE broker_executions (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            biz_date TEXT, exec_time TEXT, stock_code TEXT, stock_name TEXT,
            direction TEXT, shares INTEGER, price REAL, amount REAL, net_amount REAL
        );
        CREATE TABLE trade_thesis (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            stock_code TEXT, stock_name TEXT, trade_mode TEXT, status TEXT,
            opened_at TEXT, closed_at TEXT, entry_reason TEXT,
            failure_condition TEXT, stop_loss REAL, sector TEXT
        );
        CREATE TABLE holdings (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            stock_code TEXT, stock_name TEXT, shares INTEGER,
            entry_price REAL, current_price REAL, entry_date TEXT,
            thesis_id INTEGER, status TEXT, updated_at TEXT
        );
        CREATE TABLE teachers (id INTEGER PRIMARY KEY, name TEXT);
        CREATE TABLE teacher_notes (id INTEGER PRIMARY KEY, teacher_id INTEGER, date TEXT);
        CREATE TABLE market_timing_signal (
            trade_date TEXT, index_code TEXT, index_name TEXT,
            close REAL, change_pct REAL, data_source TEXT
        );
        """
    )
    cal = [
        ("2026-11-26", 1),
        ("2026-11-27", 1),
        ("2026-11-28", 0),
        ("2026-11-29", 0),
        ("2026-11-30", 1),
        ("2026-12-01", 1),
        ("2026-12-02", 1),
    ]
    for d, is_open in cal:
        if d == missing_cal_day:
            continue
        conn.execute("INSERT INTO trade_calendar VALUES (?, ?, 'SSE')", (d, is_open))

    conn.execute("INSERT INTO fact_entities VALUES ('stock', '000001.SZ', '平安银行')")
    conn.execute("INSERT INTO fact_entities VALUES ('stock', '600410.SH', '华胜天成')")
    conn.execute("INSERT INTO teachers VALUES (1, '测试老师')")
    conn.execute("INSERT INTO teacher_notes VALUES (1, 1, '2026-11-30')")
    conn.execute(
        "INSERT INTO broker_executions (biz_date, exec_time, stock_code, stock_name, direction, shares, price, amount, net_amount) "
        "VALUES ('2026-11-30', '09:35:00', '600410.SH', '华胜天成', 'buy', 1000, 10.5, 10500, -10505)"
    )

    prices = {
        "2026-11-27": {"600410.SH": (10.0, 1.0), "000001.SZ": (12.0, 1.0)},
        "2026-11-30": {"600410.SH": (11.0, 1.0), "000001.SZ": (11.4, 1.0)},
        "2026-12-01": {"600410.SH": (6.05, 2.0), "000001.SZ": (11.4, 1.0)},  # 除权拆股 2x -> 复权收益 +10%
        "2026-12-02": {"600410.SH": (5.5, 2.0), "000001.SZ": (11.97, 1.0)},
    }
    for d, stock_map in prices.items():
        rows_db = []
        rows_af = []
        for code, (close, af) in stock_map.items():
            rows_db.append({"ts_code": code, "close": close, "turnover_rate": 5.0})
            if conflict_code == code and d == "2026-11-30":
                rows_db.append({"ts_code": code, "close": close + 1.0, "turnover_rate": 5.0})
            rows_af.append({"ts_code": code, "adj_factor": af})
        conn.execute(
            "INSERT INTO raw_interface_payloads (interface_name, target_date, status, payload_json) VALUES ('daily_basic', ?, 'success', ?)",
            (d, json.dumps({"rows": rows_db})),
        )
        conn.execute(
            "INSERT INTO raw_interface_payloads (interface_name, target_date, status, payload_json) VALUES ('adj_factor', ?, 'success', ?)",
            (d, json.dumps({"rows": rows_af})),
        )
        env = {
            "raw_data": {
                "indices": {
                    "shanghai": {"close": 3600.0, "change_pct": 1.0 if d != "2026-12-02" else -0.5},
                    "shenzhen": {"close": 11000.0, "change_pct": 1.5},
                    "chinext": {"close": 2400.0, "change_pct": 2.0},
                    "star50": {"close": 1350.0, "change_pct": 1.2},
                    "csi300": {"close": 4000.0, "change_pct": 0.8},
                    "csi1000": {"close": 6200.0, "change_pct": 1.8},
                },
                "limit_up": {
                    "count_ex_st": 80,
                    "highest_board_ex_st": 5,
                    "broken_rate_pct_ex_st": 20.0,
                    "stocks": (
                        [{"ts_code": "600410.SH", "name": "华胜天成", "close": 11.0, "pct_chg": 10.0, "limit_times": 2}]
                        if d == "2026-11-30"
                        else []
                    ),
                },
                "limit_down": {"count_ex_st": 2, "stocks": []},
                "consecutive_limit_down": {"status": "complete", "count": 0},
            }
        }
        conn.execute(
            "INSERT INTO daily_market VALUES (?, 3600, 1.0, 1.5, 20000, 3500, 1500, 80, 2, 20.0, 5, 22000, ?)",
            (d, json.dumps(env, ensure_ascii=False)),
        )
        conn.execute(
            "INSERT INTO market_timing_signal VALUES (?, 'avg_price', '平均股价', 23.0, ?, 'tdx:880003_daily')",
            (d, 2.0 if d != "2026-12-02" else -1.0),
        )
    conn.commit()
    conn.close()


def _write_handwritten_day(
    archive: Path,
    day: str,
    verify_day: str,
    recorded_at: str,
    *,
    cond_prefix: str,
    perfect_trade: str = "早盘低吸核心",
) -> str:
    raw = (
        f"{day} 短线复盘\n"
        f"- 节点：{day} 不纳入节点。\n"
        f"- L1 情绪核心：保留 1 只（华胜天成）。\n"
        f"- L2 「最」：华胜天成、平安银行。\n"
        f"- 完美交易：{perfect_trade}\n"
    )
    supplement = (
        f"## {SECTIONS[0]}\n"
        f"### {day} 复盘｜测试定性\n"
        f"成交额 `⬆️⬆️⬇️`\n"
        f"> 1. **核心定性**：缩量分歧检验。\n\n"
        f"## {SECTIONS[1]}\n"
        f"#### 情绪核心（L1）\n"
        f"| 股票 | 节点与标签 | 今日表现 |\n"
        f"| --- | --- | --- |\n"
        f"| **华胜天成** `600410.SH` | 华为算力 | +10.00% |\n\n"
        f"#### 9）最（L2 · 定稿 2 只）\n"
        f"| 序号 | 角色 | 股票 | 今日事实 | 明日核心观察点 |\n"
        f"| --- | --- | --- | --- | --- |\n"
        f"| 01 | 华为算力中军 | **华胜天成** `600410.SH` | 涨停 | 看承接 |\n"
        f"| 02 | 银行权重 | **平安银行** `000001.SZ` | 震荡 | 看护盘 |\n\n"
        f"## {SECTIONS[2]}\n"
        f"> 观察日期：**{verify_day}**\n\n"
        f"#### 重点 1 股条件\n"
        f"| ID / 标的 | 09:25 竞价锚 | 盘中核心观察 | 15:00 强弱判定 |\n"
        f"| --- | --- | --- | --- |\n"
        f"| `{cond_prefix}-08` **华胜天成** | 锚 10.0 | 看承接 | 稳守 10.5 为强 |\n\n"
        f"#### 市场级条件\n"
        f"| ID | 验证项 | 满足标准 | 失效标准 |\n"
        f"| --- | --- | --- | --- |\n"
        f"| `{cond_prefix}-01` | 量能底线 | 守住 1.8 万亿 | 缩破 1.5 万亿 |\n\n"
        f"## {SECTIONS[3]}\n"
        f"1. 待核明日两融数据。\n"
    )
    src = archive.parent / f"{day}.src.txt"
    sup = archive.parent / f"{day}.sup.md"
    src.write_text(raw, encoding="utf-8")
    sup.write_text(supplement, encoding="utf-8")
    import_entry(archive, day, src, sup, "USER")
    # 覆写测试用 recorded_at（保持 SHA 完整有效）
    rcpt_path = archive / day / "receipt.json"
    meta = json.loads(rcpt_path.read_text(encoding="utf-8"))
    meta["recorded_at"] = recorded_at
    rcpt_path.write_text(json.dumps(meta, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return meta["supplement_sha256"]


def test_build_weekly_audit_pre_open_and_adj_returns(tmp_path):
    db_path = tmp_path / "trade.db"
    archive = tmp_path / "handwritten"
    _make_test_db(db_path)

    # 11-27 事前录入（早于 11-30 09:30）
    _write_handwritten_day(archive, "2026-11-27", "2026-11-30", "2026-11-30T01:00:00+08:00", cond_prefix="H1127")
    # 11-30 事前录入 + 12-01 开盘后修订 -> 必须采用事前原版且记录 ignored_late_revisions=[1]
    sha_1130 = _write_handwritten_day(archive, "2026-11-30", "2026-12-01", "2026-11-30T23:00:00+08:00", cond_prefix="H1130")
    new_sup = tmp_path / "late_amend.md"
    new_sup.write_text((archive / "2026-11-30" / "supplement.md").read_text(encoding="utf-8") + "\n补注：事后修订。\n", encoding="utf-8")
    amend_entry(archive, "2026-11-30", new_sup, sha_1130, "盘后补注", "USER")
    amend_rcpt = archive / "2026-11-30" / "amendments" / "000001" / "receipt.json"
    ameta = json.loads(amend_rcpt.read_text(encoding="utf-8"))
    ameta["recorded_at"] = "2026-12-01T16:00:00+08:00"
    amend_rcpt.write_text(json.dumps(ameta, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    # 12-01 晚录（12-02 开盘后 10:00 才录入）-> 不计入事前命中率
    _write_handwritten_day(archive, "2026-12-01", "2026-12-02", "2026-12-02T10:00:00+08:00", cond_prefix="H1201")
    # 12-02 缺失 -> 显式标缺口

    audit = build_weekly_audit("2026-11-30", "2026-12-02", db_path=db_path, archive_dir=archive)
    assert audit["schema"] == "weekly-handwritten-audit-v1"
    assert audit["period"]["open_days"] == ["2026-11-30", "2026-12-01", "2026-12-02"]
    assert audit["period"]["prev_session"] == "2026-11-27"
    avg_wk = next(x for x in audit["market_week"]["weekly_indices"] if x["key"] == "avg_price")
    assert avg_wk["status"] == "complete"
    assert avg_wk["weekly_return_pct"] == 3.0  # 1.02 * 1.02 * 0.99 - 1 = +3.00%
    cov = audit["handwritten_coverage"]
    assert cov["own_entries_present"] == 2
    assert cov["own_entries_missing"] == 1
    assert cov["verification_slots_pre_open_valid"] == 2
    assert cov["verification_slots_post_open"] == 1

    slots = {s["verify_date"]: s for s in audit["verification_slots"]}
    assert slots["2026-11-30"]["timing_status"] == "pre_open_valid"
    assert slots["2026-12-01"]["timing_status"] == "pre_open_with_late_revisions"
    assert slots["2026-12-01"]["ignored_late_revisions"] == [1]
    assert slots["2026-12-02"]["timing_status"] == "post_open_late"
    assert slots["2026-12-02"]["pre_open_valid"] is False

    # 验证 11-30 -> 12-01 华胜天成除权拆股 2x 后复权收益精确为 +10.0%
    hs_1130 = next(c for c in audit["rollups"]["l2_calls"] if c["call_date"] == "2026-11-30" and c["ts_code"] == "600410.SH")
    assert hs_1130["t1"]["pct_chg"] == 10.0
    # 晚录的 12-01 不计入事前统计：事前有效 L2 = 11-27(2) + 11-30(2) = 4
    assert audit["rollups"]["l2_summary"]["t1_pre_open_verified_count"] == 4
    assert audit["rollups"]["l2_summary"]["t1_limit_up_count"] == 1
    # 完美交易关联成交流水
    pt_1130 = next(p for p in audit["rollups"]["perfect_trades_vs_executions"] if p["date"] == "2026-11-30")
    assert pt_1130["perfect_trade"] == "早盘低吸核心"
    assert pt_1130["execution_count"] == 1
    assert any("2026-12-02 短线复盘未归档" in g for g in audit["gaps"])
    assert any("晚于 2026-12-02 09:30" in g for g in audit["gaps"])
    assert all("手动复盘" not in g for g in audit["gaps"])

    md = render_markdown_summary(audit)
    assert "2026-11-30 ~ 2026-12-02" in md
    assert "周度短线复盘预聚合" in md
    assert "手动复盘" not in md
    assert "事前可验 T+1：4/" in md


def test_incomplete_calendar_and_corrupted_entry_do_not_guess(tmp_path):
    db_path = tmp_path / "trade_incomplete.db"
    archive = tmp_path / "handwritten"
    _make_test_db(db_path, missing_cal_day="2026-12-01")
    audit = build_weekly_audit("2026-11-30", "2026-12-02", db_path=db_path, archive_dir=archive)
    assert audit["status"] == "source_failed"
    assert audit["period"]["calendar_status"] == "incomplete"

    # 完整日历但 11-27 档案损坏 + 11-30 华胜天成日行情存在重复冲突
    db_path2 = tmp_path / "trade_conflict.db"
    _make_test_db(db_path2, conflict_code="600410.SH")
    _write_handwritten_day(archive, "2026-11-27", "2026-11-30", "2026-11-30T01:00:00+08:00", cond_prefix="H1127")
    (archive / "2026-11-27" / "source.txt").write_text("tampered", encoding="utf-8")
    _write_handwritten_day(archive, "2026-11-30", "2026-12-01", "2026-11-30T23:00:00+08:00", cond_prefix="H1130")

    audit2 = build_weekly_audit("2026-11-30", "2026-12-02", db_path=db_path2, archive_dir=archive)
    assert audit2["handwritten_coverage"]["verification_slots_failed"] == 1
    assert any("校验失败" in g for g in audit2["gaps"])
    assert any("重复代码" in g for g in audit2["gaps"])
    # 11-30 冲突标的不能用 0 替代，必须为 None
    hs_1130 = next(c for c in audit2["rollups"]["l2_calls"] if c["call_date"] == "2026-11-30" and c["ts_code"] == "600410.SH")
    assert hs_1130["t1"]["pct_chg"] is None


def test_cli_readonly_and_atomic_output(tmp_path):
    db_path = tmp_path / "trade.db"
    archive = tmp_path / "handwritten"
    _make_test_db(db_path)
    _write_handwritten_day(archive, "2026-11-27", "2026-11-30", "2026-11-30T01:00:00+08:00", cond_prefix="H1127")
    db_before = db_path.read_bytes()
    out_file = tmp_path / "out" / "weekly.json"

    tool = Path(__file__).resolve().parents[1] / "tools" / "weekly_handwritten_audit.py"
    proc = subprocess.run(
        [
            sys.executable, str(tool),
            "--start-date", "2026-11-30",
            "--end-date", "2026-12-02",
            "--db-path", str(db_path),
            "--archive-dir", str(archive),
            "--output", str(out_file),
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr
    assert out_file.exists()
    payload = json.loads(out_file.read_text(encoding="utf-8"))
    assert payload["schema"] == "weekly-handwritten-audit-v1"
    assert db_path.read_bytes() == db_before


def test_new_v2_headers_late_revision_l2_isolation_and_void_executions(tmp_path):
    """覆盖 12-11 起的新章节标题（3）跨日情绪核心 / 12）当日最票）、事后修订新增 L2 隔离、作废成交过滤。"""
    db_path = tmp_path / "trade_v2.db"
    archive = tmp_path / "handwritten_v2"
    _make_test_db(db_path)

    # 补齐 is_void / total_fees 列并写入一条作废拆单 + 新增股票 002104.SZ（用于测试事后修订隔离）
    conn = sqlite3.connect(db_path)
    conn.execute("ALTER TABLE broker_executions ADD COLUMN total_fees REAL DEFAULT 0.0")
    conn.execute("ALTER TABLE broker_executions ADD COLUMN is_void INTEGER DEFAULT 0")
    conn.execute(
        "INSERT INTO broker_executions "
        "(biz_date, exec_time, stock_code, stock_name, direction, shares, price, amount, net_amount, total_fees, is_void) "
        "VALUES ('2026-11-30', '09:36:00', '600410.SH', '华胜天成', 'sell', 500, 10.6, 5300, 5300, 0.0, 1)"
    )
    conn.execute("INSERT INTO fact_entities VALUES ('stock', '002104.SZ', '恒宝股份')")
    for d, close in (("2026-11-27", 10.0), ("2026-11-30", 11.0), ("2026-12-01", 12.1), ("2026-12-02", 13.31)):
        row_db = conn.execute(
            "SELECT id, payload_json FROM raw_interface_payloads WHERE interface_name='daily_basic' AND target_date=?",
            (d,),
        ).fetchone()
        p_db = json.loads(row_db[1])
        p_db["rows"].append({"ts_code": "002104.SZ", "close": close, "turnover_rate": 8.0})
        conn.execute("UPDATE raw_interface_payloads SET payload_json=? WHERE id=?", (json.dumps(p_db), row_db[0]))
        row_af = conn.execute(
            "SELECT id, payload_json FROM raw_interface_payloads WHERE interface_name='adj_factor' AND target_date=?",
            (d,),
        ).fetchone()
        p_af = json.loads(row_af[1])
        p_af["rows"].append({"ts_code": "002104.SZ", "adj_factor": 1.0})
        conn.execute("UPDATE raw_interface_payloads SET payload_json=? WHERE id=?", (json.dumps(p_af), row_af[0]))
    conn.commit()
    conn.close()

    # 写 11-27 新格式短线复盘（无 source.txt L1/L2 确认行，全靠 supplement.md 新标题与 股票与代码/角色定位 表格抽取）
    raw_v2 = "2026-11-27 短线复盘\n今日无 L1/L2 原文确认行。\n"
    sup_v2 = (
        f"## {SECTIONS[0]}\n"
        f"### 11.27 复盘｜新模板格式验证\n"
        f"成交额 `⬆️⬇️⬆️`\n"
        f"> 1. **核心定性**：新标题解析验证。\n\n"
        f"## {SECTIONS[1]}\n"
        f"#### 1）11-26 当日最票、断板反包 PK 与连跌停反馈\n"
        f"- 昨日最票反馈干扰项不应误识别为今日 L2。\n\n"
        f"#### 2）节点（本轮新周期时间轴 · 既有 2 个）\n"
        f"- `1117` ｜ 起点\n\n"
        f"#### 3）跨日情绪核心（周期风向标 · 人工维护，已确认 1 只）\n"
        f"| 股票与代码 | 节点与标签 | 11-27 表现[事实] | 状态与双线异动 |\n"
        f"| --- | --- | --- | --- |\n"
        f"| **华胜天成** `600410.SH` | 1117｜算力核心 | +10.00% | 保留 |\n\n"
        f"#### 12）当日最票（各方向第一名 · 已确认 1 只）\n"
        f"| 序号 | 角色定位 | 股票与代码 | 11-27 事实 | 11-30 核心观察点 |\n"
        f"| --- | --- | --- | --- | --- |\n"
        f"| **01** | 算力总龙 | **华胜天成** `600410.SH` | 涨停 | 看晋级 |\n\n"
        f"**完美交易（已确认）**：**早盘低吸核心算力龙头**。\n\n"
        f"## {SECTIONS[2]}\n"
        f"> 观察日期：**2026-11-30**\n\n"
        f"#### 市场级条件\n"
        f"| ID | 验证项 | 满足标准 | 失效标准 |\n"
        f"| --- | --- | --- | --- |\n"
        f"| `H1127-01` | 量能 | ≥1.8万亿 | ≤1.5万亿 |\n\n"
        f"## {SECTIONS[3]}\n"
        f"1. 待核项。\n"
    )
    src = tmp_path / "1127.src.txt"
    sup = tmp_path / "1127.sup.md"
    src.write_text(raw_v2, encoding="utf-8")
    sup.write_text(sup_v2, encoding="utf-8")
    import_entry(archive, "2026-11-27", src, sup, "USER")
    rcpt = archive / "2026-11-27" / "receipt.json"
    meta = json.loads(rcpt.read_text(encoding="utf-8"))
    meta["recorded_at"] = "2026-11-30T08:30:00+08:00"
    rcpt.write_text(json.dumps(meta, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    # 事后修订（11-30 16:00）：在 12）当日最票 中新增第 2 只「恒宝股份」
    sup_amended = sup_v2.replace(
        "| **01** | 算力总龙 | **华胜天成** `600410.SH` | 涨停 | 看晋级 |\n",
        "| **01** | 算力总龙 | **华胜天成** `600410.SH` | 涨停 | 看晋级 |\n"
        "| **02** | 事后补入量子核心 | **恒宝股份** `002104.SZ` | 涨停 | 事后补录 |\n",
    )
    sup_late = tmp_path / "1127.late.md"
    sup_late.write_text(sup_amended, encoding="utf-8")
    amend_entry(archive, "2026-11-27", sup_late, meta["supplement_sha256"], "事后补入恒宝股份", "USER")
    arcpt = archive / "2026-11-27" / "amendments" / "000001" / "receipt.json"
    ameta = json.loads(arcpt.read_text(encoding="utf-8"))
    ameta["recorded_at"] = "2026-11-30T16:00:00+08:00"
    arcpt.write_text(json.dumps(ameta, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    # 再写 11-30 完美交易标「暂空」以验证 empty 识别
    _write_handwritten_day(archive, "2026-11-30", "2026-12-01", "2026-11-30T23:00:00+08:00", cond_prefix="H1130", perfect_trade="暂空")

    audit = build_weekly_audit("2026-11-30", "2026-12-02", db_path=db_path, archive_dir=archive)

    # 1. 新标题解析成功（L1 华胜天成、L2 华胜天成，且完美交易（已确认）被提取）
    entry_1127 = next(e for e in audit["daily_entries"] if e["date"] == "2026-11-27")
    assert entry_1127["perfect_trade"] == "早盘低吸核心算力龙头"
    assert entry_1127["perfect_trade_status"] == "present"
    assert [s["name"] for s in entry_1127["l1_stocks"]] == ["华胜天成"]
    assert [x["name"] for x in audit["rollups"]["l1_evolution"]] == ["华胜天成"]
    assert any(s["name"] == "华胜天成" and s["role"] == "算力总龙" for s in entry_1127["l2_stocks"])

    # 2. 事后修订新增的恒宝股份必须被严格隔离，绝不计入事前统计
    calls_1127 = [c for c in audit["rollups"]["l2_calls"] if c["call_date"] == "2026-11-27"]
    hs = next(c for c in calls_1127 if c["ts_code"] == "600410.SH")
    hb = next(c for c in calls_1127 if c["ts_code"] == "002104.SZ")
    assert hs["pre_open_for_t1"] is True and hs["late_revision_only"] is False
    assert hb["pre_open_for_t1"] is False and hb["late_revision_only"] is True
    assert audit["rollups"]["l2_summary"]["late_revision_excluded_count"] == 1
    # 事前可验仅包含 11-27 华胜(1) + 11-30 华胜/平安(2) = 3，恒宝不计入
    assert audit["rollups"]["l2_summary"]["t1_pre_open_verified_count"] == 3
    assert audit["rollups"]["l2_summary"]["t1_eligible_calls"] == 3
    assert any("事后修订新增 L2「恒宝股份」已排除出事前统计" in g for g in audit["gaps"])

    # 3. 11-30「暂空」识别为 empty，且 is_void=1 的作废成交被过滤（仅剩 1 笔有效成交）
    pt_1130 = next(p for p in audit["rollups"]["perfect_trades_vs_executions"] if p["date"] == "2026-11-30")
    assert pt_1130["perfect_trade"] is None and pt_1130["perfect_trade_status"] == "empty"
    assert audit["trading_context"]["executions_count"] == 1
    assert pt_1130["execution_count"] == 1
