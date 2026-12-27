"""标准入口和只读/写入边界。"""

from __future__ import annotations

import json
import subprocess
import sys
from importlib.util import find_spec
from pathlib import Path

import pytest

from .conftest import DAYS
from .fixture_board import make_tail

ROOT = Path(__file__).resolve().parents[3]


def cli(*args, expect=0):
    launch = ROOT / "scripts/project-python"
    # 真实脚本入口。禁止连接，禁止读 .env/业务 config、写日志、启动运行器。
    guard = r"""
import os,pathlib,runpy,sys
from pathlib import Path
def check(event,values):
    if event in ('socket.connect','socket.getaddrinfo','os.system','subprocess.Popen'):
        raise AssertionError(event)
    if event=='open' and isinstance(values[0],(str,os.PathLike)):
        path=Path(values[0])
        if path.name in ('.env','config.yaml','trade_system.log','trade.db'):
            raise AssertionError(path.name)
sys.addaudithook(check)
runpy.run_path("scripts/main.py",run_name="__main__")
"""
    p = subprocess.run(
        [str(launch), "-B", "-c", guard, "backtest", *args, "--json"],
        capture_output=True,
        text=True,
        cwd=ROOT,
        check=False,
        timeout=40,
    )
    assert p.returncode == expect, p.stderr[-600:] + p.stdout[:300]
    return json.loads(p.stdout)


def test_architecture_parser_isolated_and_reject_push():
    data = cli("list")
    assert any(x["name"] == "board-break" for x in data["strategies"])
    flags = {x["name"]: x["standard_scorecard"] for x in data["strategies"]}
    assert flags["limit-contraction"] and not flags["limit-contraction-close"]
    assert flags["course-amp-20cm"] and not flags["course-amp-close"]
    assert cli("inspect", "--strategy", "course-amp-close")["strategy"] == next(
        x for x in data["strategies"] if x["name"] == "course-amp-close"
    )
    assert flags["string-yang"] and not flags["course-0408-volume"]
    assert "new-high" not in flags and flags["volume-record"]
    assert not flags["board-break-close"]
    high = cli("inspect", "--strategy", "new-high")["strategy"]
    assert high["history_only"] and not high["standard_scorecard"]
    assert high["stages"] == ["close"]
    for name in ("course-0408-weak", "course-0408-string"):
        assert name not in flags
        prepared = cli("inspect", "--strategy", name)["strategy"]
        assert prepared["history_only"] and not prepared["standard_scorecard"]
        assert prepared["stages"] == ["prepared"]
    assert flags["course-macd-cyq"] and "course-macd-next" not in flags
    tracking = cli("inspect", "--strategy", "course-macd-next")["strategy"]
    assert tracking["history_only"] and not tracking["standard_scorecard"]
    assert tracking["stages"] == ["macd-next-0935", "macd-next-1400"]
    assert all(flags["course-yin-" + s] for s in ("break", "live", "variant", "doji"))
    for name, stages in (
        ("course-yin-pool", ["yin-pool"]),
        ("course-yin-close", ["yin-first", "yin-variant", "yin-doji"]),
    ):
        assert name not in flags
        replay = cli("inspect", "--strategy", name)["strategy"]
        assert replay["history_only"] and not replay["standard_scorecard"]
        assert replay["stages"] == stages
    assert cli("inspect", "--strategy", "limit-contraction-close")["strategy"] == next(
        x for x in data["strategies"] if x["name"] == "limit-contraction-close"
    )
    assert all(x["name"] != "trend-breakout" for x in data["strategies"])
    assert cli("inspect", "--strategy", "trend-breakout", expect=2)["status"] == "error"
    metadata = cli("inspect", "--strategy", "board-break")
    assert metadata["strategy"]["stages"] == ["open-review-5m", "open-review", "tail"]
    assert metadata["local_only"]
    assert cli("run", "--input-by", "unit", "--push", expect=2)["status"] == "error"
    assert cli("run", expect=2)["status"] == "error"
    assert cli("inspect", "--strategy", "none", expect=2)["status"] == "error"
    assert cli("compare", "--runs", "../etc", "foo", expect=2)["status"] == "error"


def test_cli_config_and_round_trip(source, tmp_path, monkeypatch, capsys):
    if find_spec("rqalpha") is None:
        pytest.skip("可选依赖")
    pytest.importorskip("vectorbt")
    pytest.importorskip("pyarrow")
    import runpy

    from apscheduler.schedulers.blocking import BlockingScheduler
    from backtest.reports import archive
    from cli import backtest

    out = tmp_path / "experiments"
    monkeypatch.setattr(archive, "OUTPUT", out)
    monkeypatch.setattr(
        BlockingScheduler, "start", lambda *_: pytest.fail("禁止启动生产调度")
    )
    make_tail(source)
    file = tmp_path / "grid.yaml"
    file.write_text(f"""start: {DAYS[0]}
end: {DAYS[-1]}
strategies: [board-break]
params:
  initial_cash: 100000
  hold: 2
  top_k: 1
""")

    def run(*a):
        monkeypatch.setattr(
            sys, "argv", ["scripts/main.py", "backtest", *a, "--no-push", "--json"]
        )
        runpy.run_path(str(ROOT / "scripts/main.py"), run_name="__main__")
        return json.loads(capsys.readouterr().out)

    args = (
        "--strategy",
        "board-break",
        "--source-root",
        str(source),
        "--input-by",
        "unit",
        "--config",
        str(file),
    )
    inspected = run(
        "inspect",
        "--strategy",
        "board-break",
        "--source-root",
        str(source),
        "--start",
        DAYS[0],
        "--end",
        DAYS[-1],
    )
    assert inspected["coverage"]["verified_signals"] == 2
    research = run("run", *args)
    assert research["selected"] == 1
    trade = run("run", *args, "--engine", "rqalpha", "--hold", "1", "--top-k", "3")
    assert trade["selected"] == 2 and trade["hold"] == 1
    assert run("compare", "--runs", research["run_id"], trade["run_id"])[
        "same_universe"
    ]
    assert len(run("list", "--runs")["runs"]) == 2
    file.write_text(
        file.read_text()
        + "grid:\n  axes:\n    hold: [1, 2]\n  train_days: 4\n  test_days: 3\n"
    )
    assert run("optimize", *args)["trials"] == 2
    for text in (
        "push: true",
        "params: {top_k: 1, top_k: 3}",
        "x: &a [*a]",
        "input_by: unit",
        "source_root: .",
        "a: !!python/object:foo {}",
        "operation: optimize",
    ):
        file.write_text(text)
        with pytest.raises((ValueError, SystemExit)):
            run("run", *args)
        capsys.readouterr()
    assert not hasattr(backtest, "push")


def test_json_native_float_and_unique_keys(tmp_path):
    from cli.backtest import _config

    config = tmp_path / "config.json"
    config.write_text(json.dumps({"params": {"participation": 0.00001}}))
    assert _config(config)["params"]["participation"] == 0.00001
    config.write_text('{"params":{"hold":1,"hold":2}}')
    with pytest.raises(ValueError):
        _config(config)
