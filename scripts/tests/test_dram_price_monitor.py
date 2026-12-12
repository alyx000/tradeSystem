from __future__ import annotations

import copy
import json
from datetime import date, datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

from services.dram_price import chart, collector, renderer, service


PRICE_HTML = """
<html><body>
<div class="setup col-auto l-gray"><span>reload</span>2026-08-11 11:00</div>
<table class="price-table table">
  <thead><tr>
    <th>产品</th><th>本周价</th><th>涨跌额</th><th>涨跌幅</th>
    <th>上周价</th><th>周高点</th><th>周低点</th><th>走势</th>
  </tr></thead>
  <tbody>
    <tr><th><a href="/price/ews/100222">DDR4 16Gb 3200</a></th>
      <td><span class="new-price"><b>$</b>50.00</span></td><td>+2.00</td><td>+4.17%</td>
      <td>$48.00</td><td>$70.00</td><td>$40.00</td><td>chart</td></tr>
    <tr><th><a href="/price/ews/100266">DDR5 16Gb Major</a></th>
      <td>$40.00</td><td>0.00</td><td>0.00%</td><td>$40.00</td>
      <td>$44.00</td><td>$37.00</td><td>chart</td></tr>
  </tbody>
</table>
</body></html>
"""

INDEX_HTML = """
<script>
var data = [{"date":"08-04","index":2987.73}];
var data1 = [{"date":"08-04","index":4105.19},{"date":"08-11","index":4252.13}];
</script>
"""


class _FakeResponse:
    def __init__(self, text: str):
        self.text = text
        self.apparent_encoding = "utf-8"
        self.encoding = None

    def raise_for_status(self) -> None:
        return None


class _FakeSession:
    def __init__(self, text: str):
        self.text = text
        self.trust_env = True

    def get(self, *args, **kwargs):
        return _FakeResponse(self.text)

    def close(self) -> None:
        return None


def _session_factory(*documents: str):
    remaining = iter(documents)
    return lambda: _FakeSession(next(remaining))


def _snapshot(*, status: str = "complete", price: str = "50.00") -> dict:
    return {
        "schema_version": 1,
        "status": status,
        "source": {
            "name": "CFM闪存市场",
            "price_url": collector.PRICE_URL,
            "index_url": collector.INDEX_URL,
            "source_updated_at": "2026-08-11T11:00:00+08:00",
            "fetched_at": "2026-08-12T10:00:00+08:00",
        },
        "quote_count": 1,
        "quotes": [
            {
                "product_id": "100222",
                "product": "DDR4 16Gb 3200",
                "current_price_usd": price,
                "change_usd": "0.00",
                "change_pct": "0.00",
                "previous_price_usd": price,
                "weekly_high_usd": price,
                "weekly_low_usd": price,
                "product_url": "https://www.chinaflashmarket.com/price/ews/100222",
            }
        ],
        "dram_index": {
            "as_of_date": "2026-08-11",
            "value": "4252.13",
            "previous_value": "4105.19",
            "change_pct": "3.58",
        },
        "errors": [] if status == "complete" else ["index missing"],
    }


def test_parse_price_page_extracts_public_quote_table():
    parsed = collector.parse_price_page(PRICE_HTML)

    assert parsed.source_updated_at == "2026-08-11T11:00:00+08:00"
    assert [item["product_id"] for item in parsed.quotes] == ["100222", "100266"]
    assert parsed.quotes[0]["current_price_usd"] == "50.00"
    assert parsed.quotes[0]["change_pct"] == "4.17"
    assert parsed.errors == []


def test_parse_price_page_fails_closed_on_header_drift():
    drifted = PRICE_HTML.replace("本周价", "当前价", 1)

    with pytest.raises(collector.SourceError, match="字段漂移"):
        collector.parse_price_page(drifted)


def test_parse_price_page_marks_bad_or_duplicate_rows_partial():
    duplicated = PRICE_HTML.replace("100266", "100222")
    parsed = collector.parse_price_page(duplicated)

    assert len(parsed.quotes) == 1
    assert "产品 ID 重复" in parsed.errors[0]


def test_parse_dram_index_uses_source_date_and_computes_change():
    result = collector.parse_dram_index(INDEX_HTML, source_date=date(2026, 8, 11))

    assert result == {
        "as_of_date": "2026-08-11",
        "value": "4252.13",
        "previous_value": "4105.19",
        "change_pct": "3.58",
    }


def test_parse_dram_index_rejects_stale_series():
    stale = INDEX_HTML.replace("08-11", "07-01")

    with pytest.raises(ValueError, match="错位"):
        collector.parse_dram_index(stale, source_date=date(2026, 8, 11))


def test_collect_snapshot_marks_old_source_partial_without_dropping_quotes():
    now = datetime(2026, 9, 5, 12, 0, tzinfo=ZoneInfo("Asia/Shanghai"))

    snapshot = collector.collect_snapshot(
        session_factory=_session_factory(PRICE_HTML, INDEX_HTML),
        now=now,
    )

    assert snapshot["status"] == "partial"
    assert snapshot["quote_count"] == 2
    assert snapshot["source"]["source_age_days"] == 25
    assert "陈旧 25 天" in snapshot["errors"][0]


def test_diff_snapshots_detects_price_and_index_changes():
    previous = _snapshot(price="48.00")
    previous["dram_index"]["value"] = "4105.19"

    changes = service.diff_snapshots(previous, _snapshot(price="50.00"))

    assert [item["kind"] for item in changes] == ["price_changed", "index_changed"]
    assert changes[0]["change_pct"] == "4.17"


def test_run_establishes_atomic_baseline_without_push(tmp_path: Path):
    run_dir = tmp_path / "runs"
    report_dir = tmp_path / "reports"

    outcome = service.run(
        run_dir=run_dir,
        report_dir=report_dir,
        collect_fn=lambda: _snapshot(),
    )

    assert outcome.status == "complete"
    assert outcome.event == "baseline"
    assert outcome.push_status == "not_requested"
    assert outcome.artifact_status == "success"
    assert outcome.artifact_error is None
    assert (run_dir / "latest.json").exists()
    assert (run_dir / "history" / "2026-08-11.json").exists()
    assert (report_dir / "2026-08-11.md").exists()
    assert outcome.chart_path == str(report_dir / "2026-08-11-trend.png")
    chart_bytes = (report_dir / "2026-08-11-trend.png").read_bytes()
    assert chart_bytes.startswith(b"\x89PNG\r\n\x1a\n")
    report = (report_dir / "2026-08-11.md").read_text(encoding="utf-8")
    assert "![CFM DRAM 最近趋势（最近 1 期完整快照）](2026-08-11-trend.png)" in report


def test_recent_trend_uses_only_complete_snapshots_and_current_overrides_history(
    tmp_path: Path,
):
    history = tmp_path / "history"
    history.mkdir()
    old_current = _snapshot(price="48.00")
    partial = _snapshot(status="partial", price="99.00")
    partial["source"]["source_updated_at"] = "2026-08-04T11:00:00+08:00"
    (history / "2026-08-04.json").write_text(
        json.dumps(partial), encoding="utf-8"
    )
    (history / "2026-08-11.json").write_text(
        json.dumps(old_current), encoding="utf-8"
    )

    current = _snapshot(price="50.00")
    current["source"]["source_updated_at"] = "2026-08-11T11:30:00+08:00"
    rows = chart.load_recent_complete_snapshots(history, current)

    assert len(rows) == 1
    assert rows[0]["quotes"][0]["current_price_usd"] == "50.00"


def test_recent_trend_keeps_only_latest_twelve_source_days(tmp_path: Path):
    history = tmp_path / "history"
    history.mkdir()
    for day in range(1, 14):
        snapshot = _snapshot(price=f"{day}.00")
        snapshot["source"]["source_updated_at"] = (
            f"2026-08-{day:02d}T11:00:00+08:00"
        )
        (history / f"2026-08-{day:02d}.json").write_text(
            json.dumps(snapshot), encoding="utf-8"
        )
    current = _snapshot(price="14.00")
    current["source"]["source_updated_at"] = "2026-08-14T11:00:00+08:00"

    rows = chart.load_recent_complete_snapshots(history, current)

    assert len(rows) == 12
    assert rows[0]["source"]["source_updated_at"].startswith("2026-08-03")
    assert rows[-1]["source"]["source_updated_at"].startswith("2026-08-14")


def test_trend_chart_rejects_incomplete_snapshot(tmp_path: Path):
    with pytest.raises(ValueError, match="不得使用"):
        chart.render_trend_chart(
            [_snapshot(status="partial")], tmp_path / "should-not-exist.png"
        )
    assert not (tmp_path / "should-not-exist.png").exists()


def test_chart_failure_returns_structured_receipt_without_advancing_baseline(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    run_dir = tmp_path / "runs"
    report_dir = tmp_path / "reports"
    monkeypatch.setattr(
        chart,
        "render_trend_chart",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(RuntimeError("chart boom")),
    )

    outcome = service.run(
        run_dir=run_dir,
        report_dir=report_dir,
        collect_fn=lambda: _snapshot(),
    )

    assert outcome.event == "artifact_failed"
    assert outcome.exit_code == 5
    assert outcome.artifact_status == "failed"
    assert "chart boom" in str(outcome.artifact_error)
    assert outcome.report_path is None
    assert outcome.chart_path is None
    assert not (run_dir / "latest.json").exists()
    assert not (run_dir / "history" / "2026-08-11.json").exists()
    receipt = json.loads((run_dir / "last_run.json").read_text(encoding="utf-8"))
    assert receipt["event"] == "artifact_failed"


def test_bundle_publish_failure_rolls_back_report_chart_and_baseline(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    run_dir = tmp_path / "runs"
    report_dir = tmp_path / "reports"
    service.run(
        run_dir=run_dir,
        report_dir=report_dir,
        collect_fn=lambda: _snapshot(price="48.00"),
    )
    watched = [
        run_dir / "latest.json",
        run_dir / "history" / "2026-08-11.json",
        report_dir / "2026-08-11.md",
        report_dir / "2026-08-11-trend.png",
    ]
    before = {path: path.read_bytes() for path in watched}
    real_replace = service.os.replace

    def fail_latest_stage(source, target):
        source_path = Path(source)
        target_path = Path(target)
        if (
            target_path.name == "latest.json"
            and ".stage." in source_path.name
            and not source_path.name.endswith(".bak")
        ):
            raise OSError("publish boom")
        return real_replace(source, target)

    monkeypatch.setattr(service.os, "replace", fail_latest_stage)
    outcome = service.run(
        run_dir=run_dir,
        report_dir=report_dir,
        collect_fn=lambda: _snapshot(price="50.00"),
    )

    assert outcome.event == "artifact_failed"
    assert outcome.exit_code == 5
    assert all(path.read_bytes() == before[path] for path in watched)
    receipt = json.loads((run_dir / "last_run.json").read_text(encoding="utf-8"))
    assert receipt["event"] == "artifact_failed"


def test_bundle_publish_keyboard_interrupt_still_restores_previous_files(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    run_dir = tmp_path / "runs"
    report_dir = tmp_path / "reports"
    service.run(
        run_dir=run_dir,
        report_dir=report_dir,
        collect_fn=lambda: _snapshot(price="48.00"),
    )
    watched = [
        run_dir / "latest.json",
        run_dir / "history" / "2026-08-11.json",
        report_dir / "2026-08-11.md",
        report_dir / "2026-08-11-trend.png",
    ]
    before = {path: path.read_bytes() for path in watched}
    real_replace = service.os.replace

    def interrupt_latest_stage(source, target):
        source_path = Path(source)
        target_path = Path(target)
        if (
            target_path.name == "latest.json"
            and ".stage." in source_path.name
            and not source_path.name.endswith(".bak")
        ):
            raise KeyboardInterrupt()
        return real_replace(source, target)

    monkeypatch.setattr(service.os, "replace", interrupt_latest_stage)
    with pytest.raises(KeyboardInterrupt):
        service.run(
            run_dir=run_dir,
            report_dir=report_dir,
            collect_fn=lambda: _snapshot(price="50.00"),
        )

    assert all(path.read_bytes() == before[path] for path in watched)


def test_bundle_keeps_backup_when_restore_itself_fails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    first = tmp_path / "first.txt"
    second = tmp_path / "second.txt"
    staged_first = tmp_path / "staged-first.txt"
    staged_second = tmp_path / "staged-second.txt"
    first.write_text("old-first", encoding="utf-8")
    second.write_text("old-second", encoding="utf-8")
    staged_first.write_text("new-first", encoding="utf-8")
    staged_second.write_text("new-second", encoding="utf-8")
    real_replace = service.os.replace

    def fail_publish_and_first_restore(source, target):
        source_path = Path(source)
        target_path = Path(target)
        if source_path == staged_second:
            raise OSError("publish boom")
        if source_path.name.endswith(".bak") and target_path == first:
            raise OSError("restore boom")
        return real_replace(source, target)

    monkeypatch.setattr(service.os, "replace", fail_publish_and_first_restore)
    with pytest.raises(RuntimeError, match="回滚不完整.*保留备份="):
        service._publish_staged_files(
            [(staged_first, first), (staged_second, second)]
        )

    preserved = list(tmp_path.glob(".first.txt.stage.*.bak"))
    assert len(preserved) == 1
    assert preserved[0].read_text(encoding="utf-8") == "old-first"
    assert second.read_text(encoding="utf-8") == "old-second"


def test_partial_run_does_not_advance_trusted_baseline(tmp_path: Path):
    run_dir = tmp_path / "runs"
    report_dir = tmp_path / "reports"
    service.run(run_dir=run_dir, report_dir=report_dir, collect_fn=lambda: _snapshot(price="48.00"))
    before = (run_dir / "latest.json").read_text(encoding="utf-8")

    outcome = service.run(
        run_dir=run_dir,
        report_dir=report_dir,
        collect_fn=lambda: _snapshot(status="partial", price="50.00"),
    )

    assert outcome.status == "partial"
    assert outcome.exit_code == 2
    assert (run_dir / "latest.json").read_text(encoding="utf-8") == before
    assert (run_dir / "last_run.json").exists()


def test_source_failure_does_not_replace_trusted_baseline(tmp_path: Path):
    run_dir = tmp_path / "runs"
    report_dir = tmp_path / "reports"
    service.run(run_dir=run_dir, report_dir=report_dir, collect_fn=lambda: _snapshot())
    before = (run_dir / "latest.json").read_text(encoding="utf-8")

    def fail():
        raise collector.SourceError("timeout")

    outcome = service.run(run_dir=run_dir, report_dir=report_dir, collect_fn=fail)

    assert outcome.event == "source_failed"
    assert outcome.exit_code == 3
    assert (run_dir / "latest.json").read_text(encoding="utf-8") == before


def test_source_failure_report_never_claims_no_change_or_empty_market():
    failed = {
        "status": "source_failed",
        "source": {"price_url": collector.PRICE_URL, "fetched_at": "2026-08-12T12:00:00+08:00"},
        "quotes": [],
        "dram_index": None,
        "errors": ["timeout"],
    }

    report = renderer.render_report(failed, [])
    push = renderer.render_push(failed, [], "未生成可信报告")

    assert "不能解释为空品种或价格为零" in report
    assert "本次不能与可信基线比较" in report
    assert "未发现价格变化" not in push
    assert "本次不可比较" in push


def test_dry_run_has_zero_file_writes(tmp_path: Path):
    run_dir = tmp_path / "runs"
    report_dir = tmp_path / "reports"

    outcome = service.run(
        dry_run=True,
        run_dir=run_dir,
        report_dir=report_dir,
        collect_fn=lambda: copy.deepcopy(_snapshot()),
    )

    assert outcome.event == "baseline"
    assert not run_dir.exists()
    assert not report_dir.exists()


def test_push_is_change_only_and_opt_in(tmp_path: Path):
    run_dir = tmp_path / "runs"
    report_dir = tmp_path / "reports"
    calls: list[tuple[str, str]] = []
    service.run(run_dir=run_dir, report_dir=report_dir, collect_fn=lambda: _snapshot(price="48.00"))

    outcome = service.run(
        push=True,
        run_dir=run_dir,
        report_dir=report_dir,
        collect_fn=lambda: _snapshot(price="50.00"),
        push_fn=lambda title, body: calls.append((title, body)) or True,
    )

    assert outcome.event == "changed"
    assert outcome.push_status == "success"
    assert len(calls) == 1
