from datetime import datetime, timedelta

import pytest

from automations import board_break_tail_wait as runner


def shanghai(hour, minute, second=0):
    return datetime(2026, 11, 20, hour, minute, second, tzinfo=runner.SHANGHAI)


@pytest.mark.parametrize("stage, arrival, cutoff", [
    ("tail", shanghai(14, 38), shanghai(14, 50)),
    ("tail", shanghai(14, 48, 22), shanghai(14, 50)),
    ("open-review-5m", shanghai(9, 23), shanghai(9, 35)),
    ("open-review-5m", shanghai(9, 33), shanghai(9, 35)),
    ("open-review", shanghai(9, 28), shanghai(9, 40)),
    ("open-review", shanghai(9, 37, 15), shanghai(9, 40)),
])
def test_early_dispatch_waits_until_cutoff(stage, arrival, cutoff):
    current = arrival

    def pause(seconds):
        nonlocal current
        current += timedelta(seconds=seconds)

    assert runner.wait_for_cutoff(lambda: current, pause, stage) == cutoff


@pytest.mark.parametrize("stage, arrival, earliest", [
    ("tail", shanghai(14, 37, 59), "14:38"),
    ("open-review-5m", shanghai(9, 22, 59), "09:23"),
    ("open-review", shanghai(9, 27, 59), "09:28"),
])
def test_outside_early_window_does_not_wait(stage, arrival, earliest):
    with pytest.raises(RuntimeError, match=f"早于北京时间{earliest}"):
        runner.wait_for_cutoff(
            lambda: arrival, lambda _: pytest.fail("must not sleep before the early window"), stage,
        )


def test_waking_on_another_date_does_not_dispatch():
    times = iter([shanghai(14, 49), shanghai(14, 49) + timedelta(days=1)])
    with pytest.raises(RuntimeError, match="已跨日"):
        runner.wait_for_cutoff(lambda: next(times), lambda _: None)


@pytest.mark.parametrize("argv, stage, push_flag, late", [
    ([], "tail", "--no-push", shanghai(14, 55, 15)),
    (["--push"], "tail", "--push", shanghai(14, 55, 15)),
    (["--stage", "open-review-5m", "--push"], "open-review-5m", "--push", shanghai(9, 39)),
    (["--stage", "open-review", "--push"], "open-review", "--push", shanghai(9, 44, 20)),
])
def test_late_arrival_reaches_original_cli_immediately_for_skip_receipt(monkeypatch, argv, stage, push_flag, late):
    assert runner.wait_for_cutoff(
        lambda: late, lambda _: pytest.fail("must not wait after the cutoff"), stage,
    ) == late

    command = []
    def wait_for_cutoff(_clock, _pause, actual_stage):
        assert actual_stage == stage
        return late

    monkeypatch.setattr(runner, "wait_for_cutoff", wait_for_cutoff)
    monkeypatch.setattr(runner.os, "execv", lambda executable, args: command.extend(args))
    if push_flag == "--push":
        argv = [*argv, "--input-by", "launchd"]
        monkeypatch.setenv("TRADE_SLOT_SERVICE", "com.alyx.tradesystem.board-break-intraday")
        monkeypatch.setenv("TRADE_SLOT_DAY", late.date().isoformat())
        monkeypatch.setenv("TRADE_SLOT_KEY", stage)
        monkeypatch.setattr(runner, "partial", lambda *args: lambda: late)
        monkeypatch.setattr(runner, "load_dotenv", lambda *_: None)
    runner.main(argv)
    assert command[1:] == [
        str(runner.MAIN), "board-break", stage, "--input-by",
        "launchd" if push_flag == "--push" else "USER", push_flag, "--json",
    ]


@pytest.mark.parametrize("opts", [
    ["--push"], ["--stage", "tail", "--input-by", "launchd", "--push"],
    ["--stage", "open-review", "--input-by", "launchd", "--push"],
    ["--stage", "open-review-5m", "--input-by", "launchd"],
])
def test_wrong_actor_or_slot_rejected_before_timer(monkeypatch, opts):
    monkeypatch.setenv("TRADE_SLOT_SERVICE", "com.alyx.tradesystem.board-break-intraday")
    monkeypatch.setenv("TRADE_SLOT_DAY", "2026-11-20")
    monkeypatch.setenv("TRADE_SLOT_KEY", "open-review-5m")
    monkeypatch.setattr(runner, "partial", lambda *args: lambda: shanghai(9, 28))
    monkeypatch.setattr(runner, "wait_for_cutoff", lambda *a: pytest.fail("wrong timer"))
    with pytest.raises(SystemExit):
        runner.main(opts)


def test_service_claim_rechecked_at_exec(monkeypatch):
    monkeypatch.setenv("TRADE_SLOT_SERVICE", "com.alyx.tradesystem.board-break-intraday")
    monkeypatch.setenv("TRADE_SLOT_DAY", "2026-11-20")
    monkeypatch.setenv("TRADE_SLOT_KEY", "tail")
    monkeypatch.setattr(runner, "partial", lambda *args: lambda: shanghai(14, 43))
    monkeypatch.setattr(runner, "wait_for_cutoff", lambda *a: shanghai(14, 50) + timedelta(days=1))
    monkeypatch.setattr(runner.os, "execv", lambda *a: pytest.fail("cross-day"))
    with pytest.raises(SystemExit, match="跨日"):
        runner.main(["--stage", "tail", "--input-by", "launchd", "--push"])
