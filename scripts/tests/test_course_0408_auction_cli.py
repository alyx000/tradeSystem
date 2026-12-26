"""专用入口和报告。只使用隔离目录。"""

from datetime import datetime

import pytest
from services import course_0408_auction as seeds
from services import course_0408_auction_report as report
from services import course_0408_auction_run as run
from tools import course_0408_auction as cli

DAY = "2026-12-11"


def row(code="600001.SH"):
    return {
        "code": code,
        "name": "甲<script>",
        "preferred": False,
        "recorded": {"rising": None, "improving": None, "net_delta": None},
        "reconstructed": {"rising": True, "improving": True, "net_delta": 12},
        "intraday": {"price_0935": 10.3, "price_0940": 10.4},
        "prices": {
            "open_above_previous": False,
            "body_repaired": False,
            "continued": True,
            "over_0940": True,
            "close_above_open": False,
            "closing_return": -1.5,
        },
        "live": {"listed": False, "slots": {}, "open_pct": -1.2, "final_am": None, "price_0932": 10.1},
        "peer": {"synchronous": None, "codes": [], "groups": {}},
        "opening": 10,
        "close": 9.85,
        "trade": None,
        "auction": {"minute_count": 10, "checkpoints": {}},
        "ratios": {"vs_previous_pct": None, "vs_five": None, "above_mean": None},
        "gaps": ["缺少成交旁证"],
        "history": {},
        "official": None,
        "minute": None,
    }


def batch():
    return {
        "trade_date": DAY,
        "stage": "replay",
        "rows": [row()],
        "status": "partial",
        "recorded_at": DAY + "T15:20:00+08:00",
        "input_by": "USER",
        "packet": {
            "previous": "2026-12-10",
            "expected": 5,
            "evaluated": 4,
            "candidates": [
                {
                    "name": "甲",
                    "code": "600001.SH",
                    "preferred": False,
                    "open": 11,
                    "close": 10,
                    "ratio": 2,
                    "vs_five": 1.1,
                }
            ],
        },
        "gaps": [],
    }


def test_no_unknown_in_failed_or_false_denominator():
    x = row()
    y = row("600002.SH")
    y["prices"]["close_above_open"] = None
    y["prices"]["over_0940"] = False
    assert report.pair([x, y], "close_above_open") == (0, 1)
    assert report.pair([x, y], "over_0940") == (1, 2)
    assert report.pair([], "over_0940") == (0, 0)
    assert report.ratio(0, 0) == "未核"


def test_missing_roster_and_benchmark_are_unknown_or_partial():
    b = batch()
    assert report.summary([b], "replay")["registered"] == 0
    b["rows"][0]["live"]["listed"] = None
    assert report.summary([b], "replay")["registered"] is None
    p = dict(b["packet"], status="complete", trade_date=DAY)
    s = report.summary([p], "prepare")
    assert s["status"] == "partial" and s["selection_status"] == "complete"
    assert s["benchmark_five"] == 0 and s["count"] == 1
    p["candidates"] = []
    assert report.summary([p], "prepare")["status"] == "complete"


def test_local_page_cannot_disguise_replay_as_live(tmp_path):
    b = batch()
    s = report.html([b], "replay")
    assert "甲&lt;script&gt;" in s and "甲<script>" not in s
    assert "历史回放" in s and "四槽实采" in s and "未核" in s
    path = report.save(tmp_path, [b], "replay", "USER")
    assert path.exists() and (tmp_path / seeds.DIRECTORY / "index.html").exists()
    assert report.save(tmp_path, [b], "replay", "USER") == path
    path.write_text("损坏的本地档")
    with pytest.raises(ValueError):
        report.save(tmp_path, [b], "replay", "USER")
    assert path.read_text() == "损坏的本地档"


@pytest.mark.parametrize(
    "args",
    [
        ["prepare", "--save"],
        ["replay", "--input-by", "USER"],
        ["replay", "--push"],
        ["replay", "--days", "21"],
        ["replay", "--days", "0"],
        ["morning", "--days", "3"],
        ["replay", "--input-by", "launchd", "--save"],
        ["prepare", "--save", "--input-by", "other"],
    ],
)
def test_cli_invalid_options(args):
    with pytest.raises(SystemExit):
        cli.main(args + ["--date", DAY])


def test_preview_is_readonly_and_no_network(monkeypatch, tmp_path, capsys):
    class Conn:
        def close(self):
            pass

    monkeypatch.setattr(cli, "get_readonly_connection", Conn)
    monkeypatch.setattr(cli, "REPORTS", tmp_path)
    monkeypatch.setattr(cli, "calendar", lambda *a: {"is_open": True})

    def fake(conn, root, day, days, actor, save, now):
        assert not save
        return [batch()]

    monkeypatch.setattr(run, "replay", fake)
    assert cli.main(["replay", "--date", DAY]) == 2
    assert not list(tmp_path.iterdir())
    assert "partial" in capsys.readouterr().out


def test_morning_never_reads_same_date_close(monkeypatch, tmp_path):
    def fail(*a, **kw):
        raise AssertionError("不允许当日收盘")

    monkeypatch.setattr(run, "scan_day", fail)
    monkeypatch.setattr(run, "calendar", lambda *a: {"is_open": True, "previous": "2026-12-10"})
    monkeypatch.setattr(seeds, "read_packet", lambda *a: batch()["packet"])

    def check(root, d, stage, p, quotes, age, actor, save, clock):
        assert not quotes
        return {"status": "partial"}

    monkeypatch.setattr(run, "_observe_once", check)
    run.current_day(
        None, tmp_path, DAY, "morning", "USER", False, lambda: datetime.fromisoformat(DAY + "T09:42:00+08:00")
    )
