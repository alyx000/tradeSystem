import json
from unittest.mock import Mock

import pytest
from services.shape_pilot import pilot, report, review, sources
from tools import shape_pilot as cli

from .test_shape_pilot_additional import DATES, DAY, pullback_signal
from .test_shape_pilot_run import NOW, batch, payload


@pytest.fixture
def local(tmp_path, monkeypatch):
    monkeypatch.setattr(cli, "ROOT", tmp_path)
    monkeypatch.setattr(pilot, "now", lambda: NOW)
    monkeypatch.setenv("OPENAI_API_KEY", "fake-k")
    transport = Mock(return_value=payload())
    monkeypatch.setattr(review, "request", transport)
    monkeypatch.setattr(cli, "read_batch", lambda *args: batch())
    return transport


def test_preview_never_bills_or_writes(tmp_path, local, capsys):
    assert cli.main(["preview", "--date", "2026-12-14"]) == 0
    out = capsys.readouterr().out
    assert "未调用" in out and "_bars" not in out and not list(tmp_path.iterdir())
    local.assert_not_called()


def test_scheduled_ledger_and_local_feedback(tmp_path, local, capsys):
    run = ["scheduled", "--input-by", "launchd"]
    assert cli.main(run) == cli.main(run) == 0
    assert local.call_count == 2
    html = (tmp_path / "index.html").read_text()
    assert "人工认可" in html and "未标注" in html and "单波转二波候选" in html
    assert "fake-k" not in html and "http://" not in html
    args = [
        "feedback",
        "--date",
        "2026-12-14",
        "--kind",
        "wave",
        "--code",
        "000001.SZ",
        "--input-by",
        "USER",
        "--decision",
        "agree",
    ]
    assert cli.main(args) == 0
    assert cli.main(args[:-1] + ["disagree"]) == 2
    capsys.readouterr()
    assert cli.main(["summary"]) == 0
    result = json.loads(capsys.readouterr().out)
    assert result["human_agreed"] == result["human_total"] == 1 and result["completed"] == 2
    assert result["human_rate"] == 100
    assert local.call_count == 2


def test_partial_metrics_exclude_failures_and_samples(local):
    result = batch(0)
    result.update(
        mode="scheduled",
        rows=[{"status": "complete", "verdict": v} for v in ("成立", "存疑", "不成立", "成立")]
        + [{"status": "not_run"}],
    )
    scored = report.stats([result, dict(result, mode="sample")])
    assert scored["completed"] == 4 and scored["rejection_rate"] == 25
    assert scored["dispute_rate"] == 50 and scored["human_rate"] is None
    assert report.stats([])["rejection_rate"] is None


def test_closed_or_out_of_window_never_bills(tmp_path, local, monkeypatch):
    monkeypatch.setattr(pilot, "now", lambda: NOW.replace(hour=9))
    assert cli.main(["scheduled", "--input-by", "launchd"]) == 0
    assert not list(tmp_path.iterdir())
    local.assert_not_called()


def test_sample_denominator_is_selected_only_never_mixed_into_official_stats(
    local, monkeypatch, capsys, tmp_path
):
    monkeypatch.setattr(cli, "read_batch", lambda *a: dict(batch(6), date="2026-12-11", ordinal=None))
    assert cli.main(["sample", "--date", "2026-12-11", "--input-by", "USER"]) == 0
    data = json.loads(capsys.readouterr().out)
    assert data["batch"]["selected"] == data["batch"]["completed"] == data["batch"]["attempted"] == 1
    assert data["batch"]["candidates"] == 6 and data["overall"]["days"] == 0
    assert data["overall"]["metered_usd"] == 0.024 and local.call_count == 1
    html = (tmp_path / "index.html").read_text()
    assert "已核 1/1" in html and "6 个候选" in html


def test_coverage_missing_group_and_missed_days_have_no_false_zero(tmp_path, local, monkeypatch, capsys):
    row = dict(
        batch(0),
        ordinal=3,
        sources={
            "wave": {"status": "complete", "unknown": 0, "selected": 0},
            "range": {"status": "source_failed", "reason": "候选错位"},
            "volume": {"status": "missing_data", "reason": "缺历史"},
        },
    )
    monkeypatch.setattr(cli, "read_batch", lambda *a: row)
    assert cli.main(["scheduled", "--input-by", "launchd"]) == 2
    overall = json.loads(capsys.readouterr().out)["overall"]
    assert overall["unarchived_days"] == 2 and overall["days"] == 1
    assert overall["by_kind"]["wave"]["selected"] == 0
    for kind in ("range", "A", "B"):
        assert overall["by_kind"][kind]["selected"] is None
        assert overall["by_kind"][kind]["unavailable_days"] == 1
    assert "宽幅震荡初筛　来源未核" in (tmp_path / "index.html").read_text()
    local.assert_not_called()


def test_closed_calendar_gap_never_calls_model(local, monkeypatch, capsys):
    def gap(*args):
        raise pilot.CalendarError("SSE 日历缺失或历史不足")

    monkeypatch.setattr(cli, "read_batch", gap)
    assert cli.main(["scheduled", "--input-by", "launchd"]) == 2
    assert json.loads(capsys.readouterr().out)["status"] == "missing_data"
    local.assert_not_called()


def test_render_bound_to_saved_prompt_and_feed_no_network_or_ledger_edits(
    local, monkeypatch, tmp_path, capsys
):
    data = batch(1)
    bars = data["rows"][0]["_bars"]
    bars[-1]["trade_date"] = data["date"]
    data["rows"][0]["name"] = "<a>形态</a>"
    data["sources"]["wave"]["sha256"] = ["bound"]
    monkeypatch.setattr(cli, "read_batch", lambda *a: data)
    assert cli.main(["scheduled", "--input-by", "launchd"]) == 0
    folder = tmp_path / "scheduled" / data["date"]
    (chart,) = folder.glob("*.html")
    assert chart.name in (tmp_path / "index.html").read_text()
    body = chart.read_text()
    assert "前高后最低收盘" in body and "近 30 根" in body and "&lt;a&gt;" in body
    assert "<script" not in body and body.count("<svg") == 2
    args = ["render", "--date", data["date"], "--input-by", "USER"]
    digest = (folder / "report.json").read_bytes()
    assert cli.main(args) == 0
    data["sources"]["wave"]["sha256"] = ["changed"]
    assert cli.main(args) == 2
    data["sources"]["wave"]["sha256"] = ["bound"]
    bars[0]["vol"] *= 2
    assert cli.main(args) == 2
    assert chart.read_text() == body and (folder / "report.json").read_bytes() == digest
    assert local.call_count == 1


@pytest.mark.parametrize(
    "args",
    [
        ["sample", "--date", "2026-12-11"],
        ["scheduled", "--input-by", "USER"],
        ["scheduled", "--date", "2026-12-11", "--input-by", "launchd"],
        ["sample", "--date", "2026-12-11", "--input-by", "launchd"],
        ["preview", "--date", "2026-12-11", "--push"],
    ],
)
def test_cli_refuses_unsafe_modes(args, local):
    with pytest.raises(SystemExit):
        cli.main(args)
    local.assert_not_called()


def test_group_samples_share_legacy_budget_are_bounded_and_do_not_overwrite(tmp_path, monkeypatch, capsys):
    root = tmp_path / "pilot"
    monkeypatch.setattr(cli, "ROOT", root)
    monkeypatch.setattr(pilot, "now", lambda: NOW)
    monkeypatch.setenv("OPENAI_API_KEY", "mock")
    mock = Mock(return_value=payload())
    monkeypatch.setattr(review, "request", mock)
    # 已有样本回执没有 sample_kind，且以相同月度费用口径继续计费。
    legacy = pilot.process(root, dict(batch(1), date="2026-12-10", ordinal=None), "sample", "USER")
    legacy.pop("sample_kind")
    path = root / "sample/2026-12-10/report.json"
    pilot.save(path, legacy)
    previous = path.read_bytes()
    row, seq = pullback_signal(tmp_path)
    sources.attach(row, seq, DATES)
    row.update(quote_source="range", quote_sha256="stable")
    added = batch(1)
    added["rows"] += [row, dict(row, code="600002.SH")]
    added["sources"]["ma_pullback"] = {
        "selected": 2,
        "unknown": 0,
        "status": "complete",
        "sha256": ["signal"],
    }
    monkeypatch.setattr(cli, "read_batch", lambda d, *args: dict(added, date=d, ordinal=None))
    mock.return_value = payload()
    text = {"verdict": "存疑", "reason": review.REASONS["ma_pullback"]["存疑"][0], "witness": 0}
    mock.return_value["output"][0]["content"][0]["text"] = json.dumps(text)
    args = ["sample", "--kind", "ma_pullback", "--input-by", "USER", "--date"]
    assert cli.main(args + ["2026-12-10"]) == 2
    capsys.readouterr()
    assert cli.main(args + [DAY]) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["batch"]["completed"] == 1 and out["batch"]["candidates"] == 2
    assert out["overall"]["days"] == 0 and out["overall"]["metered_usd"] == 0.048
    html = (root / "index.html").read_text()
    assert "历史样本 · 均线突破后首次回踩" in html and "仅正式批次" in html
    assert "已核 · 已核" not in html and "不计入试点统计" in html
    assert cli.main(args + [DAY]) == 0 and cli.main(args + ["2026-12-09"]) == 2
    assert cli.main(["sample", "--date", "2026-12-08", "--input-by", "USER"]) == 2
    assert path.read_bytes() == previous and mock.call_count == 2
    monkeypatch.setattr(review, "MONTHLY_MICRO_USD", 48000)
    done = pilot.process(root, added, "scheduled", "launchd")
    assert all(r["status"] == "not_run" for r in done["rows"]) and mock.call_count == 2
    assert report.summary([done])["by_kind"]["ma_pullback"]["candidates"] == 2
    assert report.summary([done])["by_kind"]["board_break"]["candidates"] is None
