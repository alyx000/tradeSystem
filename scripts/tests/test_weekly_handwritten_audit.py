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
        f"{day} 手动复盘\n"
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
    assert any("2026-12-02 手动复盘未归档" in g for g in audit["gaps"])
    assert any("晚于 2026-12-02 09:30" in g for g in audit["gaps"])

    md = render_markdown_summary(audit)
    assert "2026-11-30 ~ 2026-12-02" in md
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
