"""课程模型拆分后，直接导入与既有调用路径遵守相同的归档和展示约定。"""
from pathlib import Path
from typing import get_type_hints

import pytest

from services import course_model_archive as archive
from services import course_model_backtest as backtest
from services import course_model_reports as reports
from services import course_model_yin_backtest as yin_backtest
from services import course_model_yin_engine as engine
from services import course_model_scanner as scanner
from services import course_model_yin_break as yin


@pytest.mark.parametrize("legacy, module, names", [
    (scanner, archive, (
        "archive_course_model_report", "load_archived_course_model_report", "_canonical_json_sha256",
    )),
    (scanner, reports, (
        "render_macd_cyq_markdown", "render_macd_cyq_intraday_markdown",
        "render_20cm_amplitude_markdown", "render_backtest_markdown",
    )),
    (scanner, backtest, ("backtest_20cm_amplitude", "backtest_macd_cyq_limit_up")),
    (yin, reports, ("render_yin_break_markdown", "render_yin_break_backtest_markdown")),
    (yin, yin_backtest, ("backtest_yin_break", "_forward_qfq_outcomes", "simulate_tradable_exit")),
    (yin, engine, ("simulate_yin_break_window", "validate_yin_params", "_MarketDayCache", "_valid_bar")),
])
def test_legacy_exports_share_one_implementation(legacy, module, names):
    for name in names:
        assert getattr(legacy, name) is getattr(module, name)


def test_yin_scan_and_forward_outcomes_resolve_same_cache():
    for func in (yin.simulate_yin_break_window, yin._forward_qfq_outcomes):
        assert get_type_hints(func)["cache"] is yin._MarketDayCache


def test_intraday_revision_keeps_original_bytes_and_rejects_tampering(tmp_path):
    day = "2026-12-10"
    model = "macd-cyq-intraday"
    report = dict(schema="course-model-macd-cyq-intraday-v1", model=model, trade_date=day,
                  mode="live", slot="0935", status="complete", items=[])
    first = scanner.archive_course_model_report(report, "初版", input_by="pytest", archive_root=tmp_path)
    path = tmp_path / model / "2026-12-10-0935.json"
    assert Path(first["json_path"]) == path
    original = path.read_bytes()
    revised = dict(report, items=[{"name": "样例甲"}])
    receipt = archive.archive_course_model_report(revised, "修订版", input_by="pytest", archive_root=tmp_path)
    assert receipt["canonical"]
    previous = path.parent / "revisions" / day / first["content_sha256"]
    assert previous.with_suffix(".json").read_bytes() == original
    assert previous.with_suffix(".md").read_bytes() == "初版\n".encode()
    assert path.with_suffix(".md").read_bytes() == "修订版\n".encode()
    assert scanner.load_archived_course_model_report(
        model, day, slot="0935", archive_root=tmp_path
    )["report"] == revised
    path.write_bytes(path.read_bytes().replace("样例甲".encode(), "样例乙".encode()))
    with pytest.raises(ValueError, match="SHA-256"):
        archive.load_archived_course_model_report(model, day, slot="0935", archive_root=tmp_path)


def test_market_day_cache_get_turnover_map_compat():
    cache = engine._MarketDayCache(None)
    cache._turnover_pair["2026-12-10"] = {
        "000001.SZ": (3.2, 1.5),
        "000002.SZ": (None, 2.4),
        "000003.SZ": (None, None),
    }
    cache._turnover_pair["2026-12-11"] = None
    assert cache.get_turnover_map("2026-12-10") == {
        "000001.SZ": 3.2,
        "000002.SZ": 2.4,
    }
    assert cache.get_turnover_map("2026-12-11") is None
