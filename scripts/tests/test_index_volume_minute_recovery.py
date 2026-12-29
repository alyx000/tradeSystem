"""模拟午间五分钟响应漂移，校验独立分钟备源与发送链路。"""
import json
from datetime import timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest

from services.index_volume_monitor.service import run_index_volume
from services.index_volume_monitor.fallback_coverage import slot_observation
from .test_index_volume_monitor import calendar, moment, setup
from .test_index_volume_tdx import backup, raw


def minutes():
    return [dict(datetime=(moment(start, day) + timedelta(minutes=i)).strftime("%Y-%m-%d %H:%M"),
                 amount=amount, open=10, high=12, low=9, close=11)
            for day, amount in (("2026-11-03", 20), ("2026-11-04", 30))
            for start in ("09:30", "13:00") for i in range(1, 121)]


def simulate(backup, monkeypatch, mutate=lambda rows: None):
    registry, sink, options, _ = backup
    provider = registry.get_provider("tdx")
    def connect(period, count, code, transform, *, market, **kwargs):
        assert market == int(not code.startswith("399"))
        if period == 0:
            rows = raw(code)
            rows.insert(71, dict(rows[70], datetime="2026-11-04 11:31"))
        else:
            assert period == 8 and count >= 480
            rows = minutes()
            mutate(rows)
        try:
            return SimpleNamespace(disconnect=lambda: None), transform(rows), ""
        except ValueError as exc:
            return None, None, str(exc)
    monkeypatch.setattr(provider, "_connect", connect)
    return registry, sink, options


@pytest.mark.parametrize("time, period", [("11:27", 5), ("11:32", 15), ("13:07", 5), ("15:02", 15)])
def test_real_service_recovers_closed_slot(backup, monkeypatch, time, period):
    reg, sink, options = simulate(backup, monkeypatch)
    options["clock"] = lambda: moment(time)
    result = run_index_volume(reg, **options)
    assert result["status"] == "complete" and result["pushed"]
    receipt = json.loads(Path(result["report_path"]).read_bytes())
    assert len(receipt["evaluations"]) == (8 if period == 15 else 4)
    for row in receipt["evaluations"]:
        assert row["source"] == "tdx:index_1min" and row["kline_endpoint"] == "tdx_1m"
        assert row["window_price"]["source"] == "tdx:index_1min"
        assert float(row["current_amount"]) == 30 * row["period_minutes"]
        assert float(row["previous_amount"]) == 20 * row["period_minutes"]
        assert row["matched"]
        route = receipt["kline_transport"][row["code"]]
        assert route[-2]["detail"] == "off_grid" and route[-1]["outcome"] == "valid_bars"
    assert "1分钟" in sink.messages[0]["content"]
    assert not list(options["report_root"].glob("ohlcv-5m*/*.json"))
    assert not run_index_volume(reg, **options)["pushed"]
    assert len(sink.messages) == 1
    assert slot_observation([(moment(time), "complete", receipt)], "complete",
                            moment(time) - timedelta(minutes=2), "2026-11-03")["status"] != "invalid_evidence"


@pytest.mark.parametrize("reason", ["missing_minutes", "duplicate_time", "out_of_order", "wrong_identity",
                                    "bad_value", "bad_ohlc", "malformed_time"])
def test_reject_bad_minute_response(backup, monkeypatch, reason):
    def mutate(rows):
        if reason == "missing_minutes":
            del rows[29]  # 当天齐全，但上一开放日缺少 10:00。
        elif reason == "duplicate_time":
            rows.insert(270, rows[269])
        elif reason == "out_of_order":
            rows[268], rows[269] = rows[269], rows[268]
        else:
            rows[269].update({"wrong_identity": {"code": "999999"}, "bad_value": {"amount": float("nan")},
                              "bad_ohlc": {"low": 13}, "malformed_time": {"datetime": "secret"}}[reason])
    reg, sink, options = simulate(backup, monkeypatch, mutate)
    result = run_index_volume(reg, **options)
    assert result["status"] == "source_failed" and not result["events"] and not sink.messages
    receipt = json.loads(Path(result["report_path"]).read_bytes())
    assert "secret" not in str(receipt)
    for route in receipt["kline_transport"].values():
        assert route[-1]["detail"] == reason
        assert route[-1]["outcome"] == "source_failed"


def test_minute_rollup_never_uses_lunch_or_in_progress_bars(backup, monkeypatch):
    def mutate(rows):
        rows.insert(360, dict(rows[359], datetime="2026-11-04 13:00", amount=999999999))
        rows[366]["amount"] = 999999999  # 13:06 尚未闭合
    reg, sink, options = simulate(backup, monkeypatch, mutate)
    options["clock"] = lambda: moment("13:07")
    result = run_index_volume(reg, dry_run=True, **options)
    assert len(result["events"]) == 4 and not sink.messages and not options["state_path"].exists()
    assert all(float(e["current_amount"]) == 150 for e in result["events"])


def test_minute_source_isolated_across_pending_retry(backup, monkeypatch):
    reg, sink, options = simulate(backup, monkeypatch)
    sink.ok = False
    assert run_index_volume(reg, **options)["status"] == "push_failed"
    sink.ok = True
    assert run_index_volume(reg, **options)["pushed"]
    assert not run_index_volume(reg, **options)["pushed"]
    assert len(sink.messages) == 2 and "1分钟" in sink.messages[-1]["content"]


@pytest.mark.parametrize("case", ["protocol_zero", "missing", "unpaired", "wrong_time"])
def test_close_auction_protocol_zero_only(backup, monkeypatch, case):
    def mutate(rows):
        if case == "missing":
            del rows[-2]
        else:
            row = rows[-3 if case == "wrong_time" else -2]
            row["amount"] = 2.0 ** -127
            if case != "unpaired":
                row["vol"] = row["amount"]
    reg, sink, options = simulate(backup, monkeypatch, mutate)
    options["clock"] = lambda: moment("15:02")
    result = run_index_volume(reg, **options)
    if case == "protocol_zero":
        assert result["status"] == "complete"
        assert {float(e["current_amount"]) for e in result["evaluations"]} == {120, 420}
    else:
        assert result["status"] == "source_failed" and not result["evaluations"]
    assert not sink.messages


def test_missing_first_minute_does_not_hide_complete_tail(backup, monkeypatch):
    reg, sink, options = simulate(backup, monkeypatch, lambda rows: rows.pop(15))
    result = run_index_volume(reg, **options)
    assert result["status"] == "partial" and len(result["errors"]) == 4
    assert len(result["evaluations"]) == 4 and len(sink.messages) == 1
    assert all(e["period_minutes"] == 5 for e in result["evaluations"])
    assert all("15分钟" in error for error in result["errors"])


def test_minute_budget_exhausted_before_request(backup, monkeypatch):
    reg, sink, options = simulate(backup, monkeypatch)
    from providers import tdx_provider
    ticks = iter([0, 0, 6])
    monkeypatch.setattr(tdx_provider, "monotonic", lambda: next(ticks))
    from services.index_volume_monitor.service import _fetch
    (rows, error), transport = _fetch(reg, "000001.SH", "2026-11-03", "2026-11-04", cutoff="10:00")
    assert not rows and error
    assert transport[-1] == {"endpoint": "tdx_1m", "route": "direct",
                             "outcome": "skipped", "detail": "budget_exhausted"}
