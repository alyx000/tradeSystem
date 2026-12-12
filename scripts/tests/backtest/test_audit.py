from tools.backtest_audit import coverage


def test_open_dates_and_no_fake_denominator():
    cal = {"2026-01-01": 0, "2026-01-02": 1, "2026-01-03": 0, "2026-01-04": 1}
    assert coverage([], cal) == ("—", "—", 0, "—")
    assert coverage(list(cal), cal) == ("2026-01-02", "2026-01-04", 2, "2/2 (100.0%)")
    del cal["2026-01-03"]
    assert coverage(list(cal), cal)[-1] == "日历缺口"
