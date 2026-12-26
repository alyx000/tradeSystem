from contextlib import contextmanager
from datetime import date
import json
from pathlib import Path
import sys

import pytest

from automations import four_trading_day_review as daily_review
from scripts.automations import tzzb_trade_review as ledger


WEEK = ledger.Window("本期", date(2026, 12, 3), date(2026, 12, 9))


def test_ledger_reads_correct_groups_and_distinguishes_failed_window(monkeypatch):
    calls = []

    @contextmanager
    def connect():
        def query(tool, args):
            calls.append((tool, args))
            if tool == "promptAccountSelection":
                return {
                    "fund_key": [
                        {"id": "synthetic-stock", "param": "fundKey", "name": "private-name"}
                    ],
                    "rzrq_fund_key": [],
                    "manual_id": [],
                    "fund_id": [{"id": "synthetic-fund", "param": "fundId"}],
                    "cust_id": [{"id": "synthetic-customer", "param": "custId"}],
                }
            if args["startDate"] == "20261203":
                return {
                    "totalProfitLoss": 120.5,
                    "netValueTrend": [
                        {"time": "2026-12-02"}, {"time": "20261203"}, {"time": "2026-12-07"},
                    ],
                }
            raise OSError("private diagnostic")

        yield query

    monkeypatch.setattr(ledger, "_connect", connect)
    previous = ledger.Window("上期", date(2026, 12, 1), date(2026, 12, 2))
    results = ledger.read_windows([WEEK, previous])
    assert calls == [
        ("promptAccountSelection", {"scope": "all"}),
        ("queryPnlSummary", {
            "startDate": "20261203", "endDate": "20261209",
            "fundKey": "synthetic-stock", "rzrqFundKey": "", "manualId": "",
            "fundId": "synthetic-fund", "custId": "synthetic-customer",
        }),
        ("queryPnlSummary", {
            "startDate": "20261201", "endDate": "20261202",
            "fundKey": "synthetic-stock", "rzrqFundKey": "", "manualId": "",
            "fundId": "synthetic-fund", "custId": "synthetic-customer",
        }),
    ]
    assert [result.status for result in results] == ["ok", "source_failed"]
    assert results[0].observed == (date(2026, 12, 3), date(2026, 12, 7))
    display, statuses = ledger.markdown_section(results, "codex_automation")
    assert statuses == ["ok", "source_failed"]
    assert "+120.50" in display
    assert "来源失败" in display
    assert not any(secret in display for secret in ("synthetic-", "private-name", "private diagnostic"))


@pytest.mark.parametrize(
    "accounts, status",
    [
        ({key: [] for key in ledger.ACCOUNT_PARAMS}, "no_accounts"),
        ({"fund_key": []}, "source_failed"),
        ({
            **{key: [] for key in ledger.ACCOUNT_PARAMS},
            "fund_id": [{"id": "misclassified", "param": "custId"}],
        }, "source_failed"),
    ],
)
def test_ledger_does_not_query_an_empty_or_unverified_account_list(monkeypatch, accounts, status):
    @contextmanager
    def connect():
        def query(tool, arguments):
            assert tool == "promptAccountSelection"
            return accounts

        yield query

    monkeypatch.setattr(ledger, "_connect", connect)
    assert ledger.read_windows([WEEK]) == [ledger.LedgerSummary(WEEK, status)]


def test_ledger_summary_checks_date_coverage_and_keeps_valid_zero():
    result = ledger._summary(WEEK, {"totalProfitLoss": 0, "netValueTrend": [{"time": "20261203"}]})
    assert result.status == "ok"
    assert result.profit_loss == 0
    assert ledger._summary(WEEK, {"netValueTrend": []}).status == "no_period_data"
    with pytest.raises(ValueError):
        ledger._summary(WEEK, {"totalProfitLoss": 1, "netValueTrend": [{"time": "20261210"}]})
    with pytest.raises(ValueError):
        ledger._summary(WEEK, {"totalProfitLoss": float("nan"), "netValueTrend": [{"time": "20261203"}]})


def test_weekly_replaces_only_ledger_section_in_both_outputs(tmp_path):
    report = tmp_path / "weekly"
    md = report.with_suffix(".md")
    html = report.with_suffix(".html")
    md.write_text("# 券商复盘\n原报告\n", encoding="utf-8")
    html.write_text("<html><body><main>原报告</main></body></html>", encoding="utf-8")
    ledger.apply_weekly_section(report, [ledger.LedgerSummary(WEEK, "source_failed")], "USER")
    ledger.apply_weekly_section(
        report, [ledger.LedgerSummary(WEEK, "ok", -10.25, (WEEK.end,))], "USER",
    )
    for path in (md, html):
        content = path.read_text(encoding="utf-8")
        assert content.count(ledger.BEGIN) == 1
        assert "原报告" in content and "-10.25" in content
        assert "来源失败" not in content
    expected_md, expected_html = md.read_text(encoding="utf-8"), html.read_text(encoding="utf-8")
    assert expected_html.index(ledger.END) < expected_html.index("</body>")
    assert not ledger.apply_weekly_section(
        report, [ledger.LedgerSummary(WEEK, "source_failed")], "USER",
    )
    assert md.read_text(encoding="utf-8") == expected_md
    assert html.read_text(encoding="utf-8") == expected_html


def test_two_day_cli_uses_open_day_windows_and_reports_only_status_to_stdout(
    tmp_path, monkeypatch, capsys,
):
    days = ["2026-12-03", "2026-12-04", "2026-12-07", "2026-12-08", "2026-12-09"]
    monkeypatch.setattr(daily_review, "PROJECT_ROOT", tmp_path)
    monkeypatch.setattr(daily_review, "_load_holding_snapshots", lambda days: {})
    monkeypatch.setattr(daily_review, "_load_thesis_reviews", lambda: {})
    monkeypatch.setattr(daily_review, "_try_get_last_n_trade_days", lambda n, as_of: days)
    monkeypatch.setattr(daily_review, "_run_json", lambda cmd: [])
    monkeypatch.setattr(
        sys, "argv", [
            "four_trading_day_review.py", "--date", days[-1], "--days", "2",
            "--tzzb", "--input-by", "codex_automation", "--push",
        ],
    )

    def read(windows):
        assert windows == [
            ledger.Window("本期", date(2026, 12, 8), date(2026, 12, 9)),
            ledger.Window("上期", date(2026, 12, 4), date(2026, 12, 7)),
        ]
        return [
            ledger.LedgerSummary(windows[0], "ok", 432.12, (windows[0].end,)),
            ledger.LedgerSummary(windows[1], "source_failed"),
        ]

    monkeypatch.setattr(ledger, "read_windows", read)
    daily_review.main()
    output = capsys.readouterr().out
    result = json.loads(output)
    assert result["tzzb_status"] == ["ok", "source_failed"]
    assert result["push_paused"] is True
    assert "432.12" not in output
    report = Path(result["report_path"]).read_text(encoding="utf-8")
    assert "## 投资账本区间对照（本地）" in report
    assert "+432.12" in report and "来源失败" in report

    monkeypatch.setattr(ledger, "read_windows", lambda windows: [
        ledger.LedgerSummary(window, "source_failed") for window in windows
    ])
    daily_review.main()
    partial = json.loads(capsys.readouterr().out)
    assert partial["tzzb_status"] == ["fallback_preserved", "source_failed"]
    assert "+432.12" in Path(partial["report_path"]).read_text(encoding="utf-8")

    monkeypatch.setattr(ledger, "read_windows", lambda windows: [
        ledger.LedgerSummary(window, "ok", -12.0, (window.end,)) for window in windows
    ])
    daily_review.main()
    capsys.readouterr()
    monkeypatch.setattr(ledger, "read_windows", lambda windows: [
        ledger.LedgerSummary(window, "source_failed") for window in windows
    ])
    daily_review.main()
    preserved = json.loads(capsys.readouterr().out)
    assert preserved["tzzb_status"] == ["fallback_preserved", "fallback_preserved"]
    assert "-12.00" in Path(preserved["report_path"]).read_text(encoding="utf-8")


def test_repair_daily_queries_only_failed_window_and_protects_archive(tmp_path, monkeypatch, capsys):
    today = daily_review.datetime.now(daily_review.RUN_TZ).date()
    days = ["2026-12-03", "2026-12-04", "2026-12-07", "2026-12-08", "2026-12-09"]
    monkeypatch.setattr(daily_review, "PROJECT_ROOT", tmp_path)
    monkeypatch.setattr(daily_review, "_try_get_last_n_trade_days", lambda n, as_of: days[-n:])
    monkeypatch.setattr(daily_review, "_run_json", lambda cmd: [])
    monkeypatch.setattr(daily_review, "_load_holding_snapshots", lambda days: {})
    monkeypatch.setattr(ledger, "read_windows", lambda ws: [
        ledger.LedgerSummary(ws[0], "ok", 432.12, (ws[0].end,)),
        ledger.LedgerSummary(ws[1], "source_failed"),
    ])
    daily_review.generate(run_date=today, account="default", limit=10000, push=False, tzzb_input_by="USER")
    path = daily_review._report_path(today)
    original = path.read_text(encoding="utf-8")
    assert "avg_win / abs(avg_loss)" in original
    monkeypatch.setattr(daily_review, "generate", lambda **kw: pytest.fail("不得重算券商"))
    monkeypatch.setattr(sys, "argv", ["review", "--tzzb", "--repair-tzzb-only", "--input-by", "USER"])
    def read(ws):
        assert ws == [ledger.Window("上期", date(2026, 12, 4), date(2026, 12, 7))]
        return [ledger.LedgerSummary(ws[0], "ok", 65.43, (ws[0].end,))]
    monkeypatch.setattr(ledger, "read_windows", read)
    daily_review.main()
    receipt = capsys.readouterr().out
    assert "65.43" not in receipt and json.loads(receipt)["tzzb_status"] == ["ok", "ok"]
    repaired = path.read_text(encoding="utf-8")
    assert repaired.partition(ledger.BEGIN)[0] == original.partition(ledger.BEGIN)[0]
    assert "432.12" in repaired and "65.43" in repaired
    monkeypatch.setattr(ledger, "read_windows", lambda ws: pytest.fail("不得重复查询"))
    daily_review.main()
    assert path.read_text(encoding="utf-8") == repaired
    for invalid in (original.replace("2026-12-04", "2026-12-05", 1),
                    original.replace("+432.12", ""),
                    original.replace("运行请求者 USER", "运行请求者 other"),
                    original + daily_review.PUSH_STATUS_HEADING, original + ledger.END):
        path.write_text(invalid, encoding="utf-8")
        with pytest.raises(SystemExit):
            daily_review.main()
        assert path.read_text(encoding="utf-8") == invalid
    path.write_text(original, encoding="utf-8")
    command = sys.argv
    for extra in (["--push"], ["--date", "2001-01-01"], ["--days", "4"]):
        monkeypatch.setattr(sys, "argv", command + extra)
        with pytest.raises(SystemExit):
            daily_review.main()
    monkeypatch.setattr(sys, "argv", command)
    path.with_suffix(".html").touch()
    with pytest.raises(SystemExit):
        daily_review.main()
    assert path.read_text(encoding="utf-8") == original
