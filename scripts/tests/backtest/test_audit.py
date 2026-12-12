from tools.backtest_audit import coverage


def test_open_dates_and_no_fake_denominator():
    cal = {"2026-01-01": 0, "2026-01-02": 1, "2026-01-03": 0, "2026-01-04": 1}
    assert coverage([], cal) == ("—", "—", 0, "—")
    assert coverage(list(cal), cal) == ("2026-01-02", "2026-01-04", 2, "2/2 (100.0%)")
    del cal["2026-01-03"]
    assert coverage(list(cal), cal)[-1] == "日历缺口"


def test_events_include_raw_span_even_outside_open_days():
    from tools.backtest_audit import calendar_note

    cal = {"2026-11-15": 0, "2026-11-16": 1}
    assert calendar_note(["2026-11-16"], cal) == ""
    note = calendar_note(
        ["2023-04-08", "2026-11-15", "2026-11-15", "2026-11-16", None], cal
    )
    assert "原始日期 2023-04-08 至 2026-11-16" in note
    assert "休市 1 日" in note and "日历未知 1 日" in note and "缺日期 1 项" in note


def test_chart_zero_line_is_a_labelled_tick_and_missing_values_break():
    import re

    from backtest.reports.charts import series

    equity = [
        {"day": day, "nav": value, "drawdown": dd}
        for day, value, dd in [
            ("2026-12-01", 104.51, 0),
            ("2026-12-02", None, None),
            ("2026-12-03", 91.87, -0.12),
        ]
    ]
    for dd in (False, True):
        svg = series(equity, 100, dd)
        assert ">0.0%</text>" in svg
        path = re.search('<path d="([^"]+)"', svg).group(1)
        assert path.count("M") == 2 and path.count("L") == 1


def test_actual_execution_limits_are_explained_in_chinese():
    from backtest.reports.sections import order_reason

    assert (
        order_reason("Order Cancelled: market order due to volume limit")
        == "触及窗口成交量参与上限"
    )
    assert "预算" in order_reason("Order Cancelled: not enough money")
    assert order_reason("全天停牌") == "全天停牌"
    assert order_reason("") is None
