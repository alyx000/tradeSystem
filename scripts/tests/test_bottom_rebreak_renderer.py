"""低位换手再突破报告：事实/判断分层、红线与落盘。"""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor

from services.bottom_rebreak import renderer


def _result(**over) -> dict:
    base = {
        "status": "ok", "date": "2026-08-04", "market_dates": ["2026-07-30", "2026-07-31", "2026-08-03", "2026-08-04"],
        "market_count": 5200, "prefilter_count": 81, "scanned_count": 81,
        "candidates": [{
            "code": "301047", "name": "形态样本", "sw_l2": "生物制品",
            "stage": "confirmed", "setup_date": "2026-08-03", "confirm_date": "2026-08-04",
            "pct_chg": 20.0, "today_amount": 8.0e7, "low_position_250": 0.12,
            "push_gain": 0.30, "push_volume_ratio": 2.55, "pit_drawdown": 0.13,
            "pit_volume_ratio": 0.66, "ma_spread": 0.028, "crossed_ma_count": 3,
            "macd_dif": 1.63, "macd_dea": 1.14, "macd_golden_cross": True,
            "accelerated_today": True, "sector_breadth": 0.63, "sector_avg_pct": 1.2,
        }],
        "rejects": {"setup_not_found": 80}, "data_errors": [], "source_errors": [],
    }
    base.update(over)
    return base


def test_report_separates_facts_from_judgments_and_has_no_action_instruction():
    md = renderer.render_daily(_result())
    assert "[事实]" in md and "[判断]" in md
    assert "不构成买卖建议" in md
    assert "低位放量换手" in md and "缩量挖坑" in md and "一阳穿多线" in md
    body = "\n".join(line for line in md.splitlines() if not line.startswith(">"))
    for word in ("买入", "卖出", "建仓", "加仓", "止损", "目标价"):
        assert word not in body


def test_source_failed_is_not_rendered_as_no_match():
    md = renderer.render_daily(_result(status="source_failed", candidates=[], source_errors=["market_daily_quotes:2026-08-04"]))
    assert "数据源失败" in md
    assert "不代表筛选后无命中" in md
    assert "今日无命中" not in md


def test_partial_receipt_keeps_valid_rows_and_discloses_gap():
    md = renderer.render_daily(_result(
        status="partial", source_errors=["stock_history_unavailable:1/126"],
        data_errors=["300228"],
    ))
    assert "扫描状态：partial" in md
    assert "候选只代表已完成验证部分" in md
    assert "301047" in md
    assert "行情/复权不可判：300228" in md


def test_partial_empty_is_not_claimed_as_full_market_no_match():
    md = renderer.render_daily(_result(
        status="partial", candidates=[], source_errors=["history_scan_timeout:10"],
    ))
    assert "已完成验证部分无命中" in md
    assert "不能代表全市场无命中" in md
    assert "今日无命中" not in md


def test_write_report_is_atomic_and_path_is_independent(tmp_path):
    md = renderer.render_daily(_result())
    path = renderer.write_report(md, "2026-08-04", root=tmp_path)
    assert path.read_text(encoding="utf-8") == md
    assert path.parent.name == "bottom-rebreak"


def test_concurrent_report_writes_do_not_share_temp_file(tmp_path):
    markdown = [renderer.render_daily(_result(date=f"2026-08-0{day}")) for day in (3, 4)]
    with ThreadPoolExecutor(max_workers=2) as executor:
        paths = list(executor.map(
            lambda args: renderer.write_report(*args, root=tmp_path),
            [(markdown[0], "2026-08-03"), (markdown[1], "2026-08-04")],
        ))
    assert [path.read_text(encoding="utf-8") for path in paths] == markdown
    assert list(paths[0].parent.glob("*.tmp")) == []
