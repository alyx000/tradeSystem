"""本地 0408 入口、信号日归属及报告安全。"""

import json
from datetime import datetime

import pytest
from services import course_0408 as scan
from services import course_0408_observe as obs
from services import course_0408_report as view
from tools import course_0408 as cli

DAY = "2026-12-11"
PREV = "2026-12-10"
NOW = datetime.fromisoformat("2026-12-12T21:20:00+08:00")


def close(day, previous, name="甲<script>"):
    group = {
        "status": "complete",
        "hits": [],
        "unknown": {},
        "expected": 10,
        "evaluated": 10,
    }
    main = {
        "status": "complete",
        "judgement": "llm",
        "top": None,
        "sectors": [name],
        "concepts": [],
        "themes": [],
        "gaps": [],
    }
    return {
        "status": "complete",
        "date": day,
        "previous": previous,
        "sources": {},
        "gaps": [],
        "mainline": main,
        "volume": dict(group, unconfirmed=[]),
        "weak": group,
        "string": group,
        "reexpand": group,
    }


@pytest.fixture
def archive(monkeypatch):
    days = ["2026-12-08", "2026-12-09", PREV, DAY]
    seen = []

    def run(conn, root, day):
        seen.append(day)
        return close(day, days[days.index(day) - 1]), {}

    monkeypatch.setattr(
        scan.evidence,
        "calendar",
        lambda c, d: {"is_open": True, "previous": PREV, "history": days[:-1]},
    )
    monkeypatch.setattr(scan, "scan_day", run)
    return seen


def test_no_future_selection_or_same_day_parent(archive, tmp_path):
    result = obs.replay(None, tmp_path, DAY, 2, False, NOW)
    assert archive == ["2026-12-09", PREV, DAY]
    assert result["sessions"][-1]["review"]["weak"]["previous"] == PREV
    assert result["sessions"][-1]["review"]["weak"]["date"] == DAY
    assert not list(tmp_path.iterdir())


def test_morning_does_not_read_todays_close(archive, tmp_path):
    result = obs.replay(None, tmp_path, DAY, 1, True, NOW)
    assert archive == [PREV] and result["sessions"][0]["close"] is None
    assert result["sessions"][0]["review"]["weak"]["previous"] == PREV
    assert result["as_of"].startswith(DAY + "T09:4")
    page = view.html(result)
    assert "早盘" in page and "09:44:59" in page
    assert "盘后取得终值" not in page
    assert f'<time datetime="{DAY}">{DAY}</time>' in page


def test_open_comparison_only_counts_pairs_and_leaves_missing_unknown():
    samples = [
        {"open": 9, "price_0935": 10, "price_0940": None},
        {"open": 9, "price_0935": 9, "price_0940": None},
        {"open": None, "price_0935": 8, "price_0940": 8},
    ]
    summary = view.above_open(samples)
    assert "09:35 高于开盘价 1/2" in summary
    assert "09:40 高于开盘价 未核" in summary
    assert "0/0" not in summary


def test_history_flags_changing_volume_coverage(archive, tmp_path):
    result = obs.replay(None, tmp_path, DAY, 2, False, NOW)
    result["sessions"][0]["close"]["volume"].update(evaluated=2, status="partial")
    page = view.html(result)
    assert "均量线每日可核 2 至 10 只" in page
    assert "不要直接比较命中家数" in page


def test_string_review_only_joins_next_session_and_same_code(archive, tmp_path):
    items = obs.replay(None, tmp_path, DAY, 2, False, NOW)["sessions"]
    hit = {
        "code": "600000.SH",
        "name": "甲",
        "length": 7,
        "trend": "多头",
        "industry": "行业",
        "over_last": True,
        "over_max": True,
        "mainline": None,
        "vs_max": 1.3,
    }
    for s in items:
        s["close"]["string"] = {"hits": [hit], "status": "partial"}
    items[1]["review"]["string"] = [
        {"code": "600001.SH", "result": {"over_high": False, "under_low": True}},
        {"code": hit["code"], "result": {"over_high": True, "under_low": False}},
    ]
    body = view.string_history(items)
    assert "主线归属待核 2" in body and "主线已核 0" not in body
    assert "<td>2026-12-11</td><td>是</td><td>否</td>" in body
    assert body.count("区间外") == 1
    items[1]["review"]["previous"] = "2026-12-09"
    assert "<td>是</td><td>否</td>" not in view.string_history(items)
    items[0]["close"] = {"status": "source_failed"}
    items[1]["close"]["string"]["status"] = "source_failed"
    assert not view.string_history(items)


def test_missing_parent_is_a_gap_not_an_empty_signal(archive, monkeypatch, tmp_path):
    def missing(conn, root, day):
        if day == PREV:
            raise OSError("不输出未脱敏的来源地址")
        return close(day, PREV), {}

    monkeypatch.setattr(scan, "scan_day", missing)
    result = obs.replay(None, tmp_path, DAY, 1, False, NOW)
    assert result["status"] == "partial" and result["sessions"][0]["review"]["weak"] is None
    assert "未脱敏" not in json.dumps(result, ensure_ascii=False)


def test_report_roundtrip_escape_and_tamper(archive, tmp_path):
    result = obs.replay(None, tmp_path, DAY, 1, False, NOW)
    path = view.save(result, tmp_path, "USER")
    assert path.is_file() and "&lt;script&gt;" in path.read_text()
    assert "甲<script>" not in path.read_text()
    report = json.loads((path.parent / "report.json").read_bytes())
    assert report["report"]["date"] == DAY and report["input_by"] == "USER"
    assert view.save(result, tmp_path, "USER") == path
    path.write_text("过往证据")
    with pytest.raises(ValueError):
        view.save(result, tmp_path, "USER")
    assert path.read_text() == "过往证据"


@pytest.mark.parametrize(
    "args",
    [
        ["--save"],
        ["--input-by", "USER"],
        ["--save", "--input-by", "launchd"],
        ["--push"],
        ["--days", "0"],
        ["--days", "21"],
        ["--morning", "--days", "2"],
    ],
)
def test_cli_rejects_unscoped_writes_and_unsafe_modes(args):
    with pytest.raises(SystemExit):
        cli.main(["--date", DAY, *args])


def test_future_and_before_close_rejected(monkeypatch):
    monkeypatch.setattr(cli, "shanghai_now", lambda: datetime.fromisoformat("2026-12-11T10:45:00+08:00"))
    for day in (DAY, "2026-12-14"):
        with pytest.raises(SystemExit):
            cli.main(["--date", day])


def test_cli_preview_never_saves(archive, monkeypatch, tmp_path, capsys):
    class Fake:
        def execute(self, command):
            assert command == "BEGIN"

        def close(self):
            pass

    monkeypatch.setattr(cli, "get_readonly_connection", Fake)
    monkeypatch.setattr(cli, "shanghai_now", lambda: NOW)
    monkeypatch.setattr(cli, "REPORTS", tmp_path)
    assert cli.main(["--date", DAY, "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["status"] == "complete"
    assert not list(tmp_path.iterdir())


def test_morning_explicit_weak_failure_cannot_be_partial(archive, monkeypatch, tmp_path):
    def unavailable(conn, root, d):
        rep = close(d, "2026-12-09")
        rep["status"] = "partial"
        rep["weak"] = {"status": "source_failed", "hits": []}
        return rep, {}

    monkeypatch.setattr(scan, "scan_day", unavailable)
    result = obs.replay(None, tmp_path, DAY, 1, True, NOW)
    assert result["status"] == result["sessions"][0]["status"] == "source_failed"
