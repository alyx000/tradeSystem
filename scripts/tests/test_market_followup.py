import pytest
from services.market_followup.capture import validate_chain, validate_hot, validate_tick
from services.market_followup.sources import read, seal

DAY = "2026-12-11"


def test_reject_stale_or_unreconciled():
    with pytest.raises(ValueError):
        validate_tick(
            {"complete": False, "trade_date": DAY, "ts_code": "000409.SZ"},
            DAY,
            "000409.SZ",
        )
    with pytest.raises(ValueError):
        validate_chain(
            {
                "spot_date": DAY,
                "underlying": "510050.SH",
                "latest_option_time": "2026-12-10 15:00:00",
            },
            DAY,
            "510050.SH",
        )
    with pytest.raises(ValueError):
        validate_hot(
            {"date": DAY, "items": [{"rank": 1, "thscode": "000409.SZ"}] * 30}, DAY
        )


def test_digest_and_date(tmp_path):
    path = tmp_path / "archive.json"
    seal(path, {"trade_date": DAY, "status": "complete"}, "test")
    assert read(path, DAY)["input_by"] == "test"
    with pytest.raises(ValueError):
        read(path, "2026-12-10")
    path.write_text(path.read_text().replace("complete", "partial"))
    with pytest.raises(ValueError):
        read(path, DAY)


def test_follow_excludes_self_and_never_interpolates():
    from services.market_followup.analysis import response

    seq = [
        ("09:32:00", {"a": 1, "b": -1, "c": 0}),
        ("09:42:00", {"a": 10, "b": 1, "c": 2}),
    ]
    assert response(seq, "a", "09:40:00") == [
        ("09:32:00", 0, -0.5),
        ("09:42:00", 2, 1.5),
        None,
    ]
    assert response(seq, "a", "09:31:00") is None
    assert response(seq, "x", "09:40:00") is None


def test_profile_freezes_roster_and_intersection():
    from services.market_followup.analysis import profile

    group = {
        "source": {"date": "2026-12-10"},
        "kind": "prior_named_table",
        "members": {"a", "b", "c"},
        "series": [
            {
                "captured_at": DAY + " 09:32:00",
                "pct_chg_by_code": {"a": 1, "b": 2, "c": 4, "d": 5},
            },
            {
                "captured_at": DAY + " 09:42:00",
                "pct_chg_by_code": {"b": 1, "c": 0, "d": 3},
            },
        ],
    }
    seq = profile(group, DAY, "2026-12-10")
    assert all(set(q) == {"b", "c"} for _, q in seq)
    with pytest.raises(ValueError):
        profile(group, DAY, DAY)
    with pytest.raises(ValueError):
        profile(group, "2026-12-12", "2026-12-10")


def test_breakdown_excludes_after_hours_and_later_open():
    from services.market_followup.analysis import breakdown

    p = {
        "ticks": [
            {"time": t, "price": v, "amount": a}
            for t, v, a in [
                ("10:00:00", 9, 20000),
                ("10:01:00", 10, 10000),
                ("14:38:00", 8, 10000),
                ("15:10:00", 7, 100000),
            ]
        ]
    }
    ev = [
        {"event": "首次封板", "feed_price": 10},
        {"event": "开板", "time": "10:00:00"},
        {"event": "回封", "time": "10:01:00"},
    ]
    assert breakdown(p, ev) == [25.0, "10:00:00", "10:01:00", 3.0, -10.0]


def test_private_filters_unbalanced_or_missing_cash():
    from services.market_followup.private import outcomes

    class Conn:
        def execute(self, *args):
            return [
                (i, "A", "a", "code", "a", "code", s, shares, net, "CNY", DAY, DAY)
                for i, qty, amount in [(1, 100, 1100), (2, 50, 550), (3, 100, None)]
                for s, shares, net in [("buy", 100, -1000), ("sell", qty, amount)]
            ]

    assert outcomes(Conn(), DAY, DAY) == ([["A", 1, 1, 10.0]], 3)


def test_empty_sources_no_fake_values_or_private_material(tmp_path):
    from services.market_followup.report import calculate, render

    p = tmp_path / "market-followup" / DAY
    p.mkdir(parents=True)
    (p / "private.html").write_text("secret")
    report = calculate(tmp_path, DAY, "2026-12-10")
    assert report["status"] == "source_failed"
    assert not any(x["rows"] for x in report["sections"])
    html = render(report)
    assert "secret" not in html and "未计算" in html


def test_capture_partial_and_reuse(tmp_path, monkeypatch):
    from services.market_followup import capture

    calls = []

    def fetch(provider, method, *args, **kwargs):
        calls.append(method)
        if method == "get_hot_stock_list_history":
            return {
                "date": args[0],
                "items": [
                    {"rank": i, "name": "A", "thscode": f"{i:06d}.SZ"}
                    for i in range(1, 31)
                ],
            }
        raise RuntimeError("private_url")

    monkeypatch.setattr(capture, "fetch", fetch)
    for _ in range(2):
        r = capture.capture(tmp_path, DAY, "2026-12-10", "test")
        assert r["status"] == "partial" and "private_url" not in str(r)
    assert calls.count("get_hot_stock_list_history") == 2
    assert r["sources"]["hot/" + DAY] == "reused"
    assert not (tmp_path / "etf-options" / DAY / "snapshot.json").exists()


def test_opening_no_fill_missing_minutes():
    from services.market_followup.analysis import auction

    roster = {
        "as_of_date": "2026-12-10",
        "members": [{"code": "a", "name": "A", "core": True}],
    }
    gaps = []
    assert (
        auction(
            {
                "course-opening-auction": {"selection": roster},
                "course-core-minutes": {"universe": roster, "stocks": {}},
            },
            DAY,
            "2026-12-10",
            gaps,
        )
        == []
    )
    assert "0/1" in gaps[0]


def test_plist_and_runner():
    import plistlib
    from pathlib import Path

    deploy = Path(__file__).resolve().parents[2] / "deploy/launchd"
    p = plistlib.loads(
        (deploy / "com.alyx.tradesystem.market-followup.plist").read_bytes()
    )
    assert {
        (e["Weekday"], e["Hour"], e["Minute"]) for e in p["StartCalendarInterval"]
    } == {(i, 21, 55) for i in range(1, 6)}
    assert p["RunAtLoad"] is False
    runner = (deploy / "market-followup-runner.sh").read_text()
    assert "--input-by launchd" in runner and "--push" not in runner


def test_retains_old_version_if_refetch_fails(tmp_path):
    from services.market_followup.capture import cached

    path = tmp_path / "sample.json"
    path.write_text("bad")
    assert cached(path, lambda: read(path, DAY)) is None
    assert path.read_text() == "bad"
    assert next((tmp_path / "revisions").rglob("sample.json")).read_text() == "bad"


def test_assembler_fragment_keeps_budget(tmp_path, monkeypatch):
    from services.market_followup import report

    from tests import test_daily_review_html_report as template

    assembler = template._load_assembler()
    day = template.DATE
    template._write_chunks(tmp_path, day)
    data = report.calculate(tmp_path, day, "2026-07-15")
    data["status"] = "partial"
    data["sections"][0]["rows"] = [["测试 000001.SZ", "核心", 2, 1, 1, 1, 3, 1]] * 7
    data["sections"][1]["rows"] = [
        ["组（点名）", "4/4", ("09:32", 1, 0), None, ("14:52", 2, 1), "扩散"]
    ] * 6
    data["sections"][3]["rows"] = [
        [
            "测试 000001.SZ",
            "测试概念",
            "09:43",
            4,
            ("09:42", 1, 0),
            ("09:52", 2, 1),
            None,
        ]
    ] * 8
    monkeypatch.setattr(
        report, "review_fragment", lambda d, db: (report.compact(data), "partial")
    )
    h = assembler.render_report(tmp_path, day, followup_db_path="fixture")
    assert h.count("data-market-followup=") == 1
    assert h.index('id="s2"') < h.index("data-market-followup=") < h.index('id="s3"')
    assembler.validate_report(h)
    with pytest.raises(assembler.ReportValidationError, match="盘面跟踪"):
        assembler.validate_report(h.replace("测试 000001.SZ", "伪造 000002.SZ", 1))


def test_prior_only_cannot_pass(tmp_path, monkeypatch):
    from services.market_followup import capture

    def fetch(provider, method, *args, **kwargs):
        if method == "get_hot_stock_list_history" and args[0] == "2026-12-10":
            return {
                "date": args[0],
                "items": [
                    {"rank": i, "thscode": f"{i:06d}.SZ", "name": "甲"}
                    for i in range(1, 31)
                ],
            }
        raise RuntimeError

    monkeypatch.setattr(capture, "fetch", fetch)
    assert (
        capture.capture(tmp_path, DAY, "2026-12-10", "test")["status"]
        == "source_failed"
    )


def test_cli_calendar_and_actor_guards(tmp_path, monkeypatch, capsys):
    from unittest.mock import MagicMock

    from tools import market_followup as cli

    monkeypatch.setattr(cli, "ROOT", tmp_path)
    monkeypatch.setattr(cli, "get_readonly_connection", MagicMock())
    monkeypatch.setattr(cli, "calendar", lambda conn, d: {"is_open": False})
    args = ["daily", "--date", "2025-10-01", "--input-by"]
    with pytest.raises(SystemExit):
        cli.main([*args, " "])
    assert cli.main([*args, "test"]) == 0
    assert "skipped" in capsys.readouterr().out

    def invalid(conn, d):
        raise ValueError("bad calendar")

    monkeypatch.setattr(cli, "calendar", invalid)
    assert cli.main([*args, "test"]) == 2
    assert "source_failed" in capsys.readouterr().out
    assert not list(tmp_path.iterdir())


def test_wrong_receipt_is_rejected(tmp_path, monkeypatch):
    from unittest.mock import MagicMock

    from services.market_followup import report

    path = tmp_path / "market-followup" / DAY / "receipt.json"
    monkeypatch.setattr(report, "get_readonly_connection", MagicMock())
    monkeypatch.setattr(
        report, "calendar", lambda conn, d: {"is_open": True, "previous": "2026-12-10"}
    )
    seal(
        path,
        {
            "schema": "market-followup-v1",
            "status": "complete",
            "trade_date": DAY,
            "previous": "2026-12-09",
        },
        "test",
    )
    fragment, gap = report.review_fragment(DAY, None, tmp_path)
    assert not fragment and "日期不符" in gap
    path.write_text("broken")
    fragment, gap = report.review_fragment(DAY, None, tmp_path)
    assert not fragment and "核验" in gap


def test_rejected_tick_fetched_and_replaced(tmp_path, monkeypatch):
    from services.market_followup import capture

    code = "000409.SZ"
    base = tmp_path / "stock-ticks" / DAY
    base.mkdir(parents=True)
    path = base / (code + ".json")
    path.write_text("invalid")
    monkeypatch.setattr(capture, "sample", lambda *args: ({code: "测试"}, 1))
    new = {
        "trade_date": DAY,
        "ts_code": code,
        "complete": True,
        "snapshot_static": True,
        "complete_reason": "verified_session_and_after_hours",
        "ticks": [{}],
        "tick_count": 1,
        "snapshot_clock": "161418",
    }

    def fetch(provider, method, *args, **kwargs):
        if method == "get_stock_ticks":
            return new
        raise RuntimeError

    monkeypatch.setattr(capture, "fetch", fetch)
    monkeypatch.setattr(capture.ticks, "summarize_ticks", lambda p: {})
    monkeypatch.setattr(
        capture.ticks,
        "archive_stock_ticks",
        lambda p, s, **kw: path.write_text(p["trade_date"]),
    )
    result = capture.capture(tmp_path, DAY, "2026-12-10", "test")
    assert result["sources"]["ticks/" + code] == "saved"
    assert path.read_text() == DAY
    assert next((base / "revisions").rglob("*.json")).read_text() == "invalid"


def test_incomplete_chain_is_not_reused(tmp_path, monkeypatch):
    from services.market_followup import capture

    code = "510050.SH"
    file = tmp_path / "market-followup" / DAY / (code + ".chain.json")
    seal(file, {"trade_date": DAY, "chain": {"iv": None}}, "test")
    monkeypatch.setattr(capture.options, "DEFAULT_UNDERLYINGS", (code,))
    monkeypatch.setattr(capture, "validate_chain", lambda *args: None)
    monkeypatch.setattr(capture, "chain_complete", lambda p, i: i["iv"] is not None)
    monkeypatch.setattr(capture.options, "analyze_option_chain", lambda p: p)
    monkeypatch.setattr(
        capture.options, "archive_option_snapshot", lambda *a, **k: None
    )

    def fetch(provider, method, *args, **kwargs):
        if method == "get_etf_option_chain":
            return {"iv": 0.15, "term_spread_pp": 0.3}
        raise RuntimeError

    monkeypatch.setattr(capture, "fetch", fetch)
    capture.capture(tmp_path, DAY, "2026-12-10", "test")
    assert read(file, DAY)["chain"]["iv"] == 0.15
    assert (
        read(next((file.parent / "revisions").rglob("*.json")), DAY)["chain"]["iv"]
        is None
    )
