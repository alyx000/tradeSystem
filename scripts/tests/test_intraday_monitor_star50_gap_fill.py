"""科创50 11月25日日线下跳缺口完全回补提醒。"""
import argparse
from datetime import date, datetime, timedelta

import pytest

from cli import intraday_monitor
from services.intraday_monitor.rules import (
    DEFAULT_RULES,
    STAR50_GAP_FILL_1246_39_20261127 as RULE,
)
from services.intraday_monitor.service import run_check
from tests.test_intraday_monitor_service import TZ, _calendar, _Pusher, _Registry


@pytest.mark.parametrize(
    ("session_high", "matched"),
    ((1230.40, False), (1246.38, False), (1246.39, True), (1246.40, True)),
)
def test_rule_uses_inclusive_session_high_boundary(session_high, matched):
    assert RULE.rule_id == "star50-gap-fill-1246-39-20261127"
    assert (RULE.instrument_name, RULE.code, RULE.provider) == ("科创50", "000688.SH", "sina")
    assert RULE.threshold == 1246.39
    assert RULE.direction == "above" and RULE.inclusive and RULE.emit_on_initial_match
    assert RULE.value_mode == "session_high"
    assert RULE.action_text == "完全回补"
    assert RULE.valid_from == RULE.valid_until == date(2026, 11, 27)
    assert RULE.resolve_value({"price": 1200.0, "high": session_high}) == session_high
    assert RULE.is_active(session_high) is matched


def _run(tmp_path, *, day="2026-11-27", price=1235.0, high=1246.39, dry_run=False):
    db = _calendar(tmp_path, dates=("2026-11-26", "2026-11-27", "2026-11-30"))
    registry, pusher = _Registry(price=price), _Pusher()
    registry.now = datetime.fromisoformat(f"{day}T10:00:00").replace(tzinfo=TZ)
    registry.quote_overrides[RULE.code] = {"name": RULE.instrument_name, "high": high}
    result = run_check(
        registry,
        rules=(RULE,),
        now=registry.now,
        db_path=db,
        state_path=tmp_path / "state.json",
        dry_run=dry_run,
        pusher_factory=lambda: pusher,
    )
    return result, registry, pusher


def test_intraday_high_can_trigger_when_latest_price_is_below_gap(tmp_path):
    result, registry, pusher = _run(tmp_path, price=1235.0, high=1246.39)
    assert result["status"] == "complete"
    assert result["events"][0]["value"] == 1246.39
    assert result["events"][0]["price"] == 1235.0
    assert registry.requested_codes == [[RULE.code]]
    assert len(pusher.messages) == 1
    assert "完全回补11月25日日线下跳缺口上沿 **1246.39**" in pusher.messages[0][1]


def test_initial_match_is_emitted_once_while_high_remains_above(tmp_path):
    db = _calendar(tmp_path, dates=("2026-11-27",))
    registry, pusher = _Registry(price=1235.0), _Pusher()
    registry.now = datetime(2026, 11, 27, 10, 0, tzinfo=TZ)
    state = tmp_path / "state.json"
    counts = []
    for high in (1246.38, 1246.39, 1246.40):
        registry.quote_overrides[RULE.code] = {"name": RULE.instrument_name, "high": high}
        result = run_check(
            registry,
            rules=(RULE,),
            now=registry.now,
            db_path=db,
            state_path=state,
            pusher_factory=lambda: pusher,
        )
        counts.append(len(result["events"]))
        registry.now += timedelta(minutes=3)
    assert counts == [0, 1, 0]
    assert len(pusher.messages) == 1


@pytest.mark.parametrize("day", ("2026-11-26", "2026-11-30"))
def test_rule_is_inactive_outside_november_27(tmp_path, day):
    result, registry, pusher = _run(tmp_path, day=day)
    assert result["status"] == "no_active_rules"
    assert not registry.requested_codes and not pusher.messages


@pytest.mark.parametrize("high", (None, 1234.99))
def test_missing_or_contradictory_session_high_fails_closed(tmp_path, high):
    result, _, pusher = _run(tmp_path, price=1235.0, high=high)
    assert result["status"] == "source_failed"
    assert not result["events"] and not pusher.messages


def test_registration_cli_selection_and_dry_run_are_non_sending(tmp_path):
    assert RULE in DEFAULT_RULES
    parser = argparse.ArgumentParser()
    intraday_monitor.register_subparser(parser.add_subparsers())
    args = parser.parse_args(
        ["intraday-monitor", "e2e-test", "--rule-id", RULE.rule_id, "--input-by", "pytest"]
    )
    assert args.rule_id == RULE.rule_id

    result, _, pusher = _run(tmp_path, dry_run=True)
    assert result["status"] == "dry_run" and len(result["events"]) == 1
    assert not (tmp_path / "state.json").exists() and not pusher.messages
