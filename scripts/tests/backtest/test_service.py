"""服务契约测试只在临时数据根目录运行。"""

from __future__ import annotations

import hashlib
import json
import socket
from importlib.util import find_spec

import pytest

from .conftest import DAYS
from .fixture_board import make_tail


def job(**overrides):
    from backtest.service import Job

    return Job.model_validate({"start": DAYS[0], "end": DAYS[-1], **overrides})


def optional():
    for package in ("vectorbt", "rqalpha", "pyarrow"):
        if find_spec(package) is None:
            pytest.skip("可选依赖")


def test_five_ten_pair_and_slots_count_archive_absence_separately(source):
    from backtest.service import inspect

    _, folder = make_tail(source)
    for stage in ("open-review-5m", "open-review"):
        make_tail(source, 3, stage=stage, parent_path=folder / "manifest.json")
    data = inspect(source, job())
    assert data["verified_signals"] == 6
    assert data["population"] == 6
    assert data["unarchived"] == 18
    assert data["status"] == "partial"
    assert data["opening_compared"] == 10
    assert data["changes"] == 0
    assert len(data["by_slot"]) == 21
    assert data["status_counts"] == {"complete": 3}


def test_empty_not_implicit_zero_and_validation(source):
    from backtest.service import inspect

    assert inspect(source, job())["status"] == "missing_data"
    for config in (
        {"start": "0001-01-02"},
        {"push": True},
        {"params": {"hold": True}},
        {"strategies": ["missing"]},
        {"grid": {"axes": {"hold": [2]}}},
        {"operation": "optimize", "engine": "vectorbt"},
        {"params": {"stages": ["09:35"]}},
    ):
        with pytest.raises(ValueError):
            job(**config)


def test_reproducible_dedicated_archive_no_network_or_db_change(
    source, tmp_path, monkeypatch
):
    optional()
    import pyarrow.parquet as pq
    from backtest.reports.archive import compare, list_runs, load
    from backtest.service import execute
    from services.board_break_intraday import llm, store

    make_tail(source)
    out = tmp_path / "experiments"

    def forbidden(*args, **kwargs):
        pytest.fail("禁止触发外联、生产采集、推送或在线评估")

    for owner, key in [
        (llm, "evaluate"),
        (store, "deliver"),
        (socket.socket, "connect"),
    ]:
        monkeypatch.setattr(owner, key, forbidden, raising=False)
    origin = source / "data"

    def fingerprint():
        return {
            p.relative_to(origin): hashlib.sha256(p.read_bytes()).hexdigest()
            for p in origin.rglob("*")
            if p.is_file()
        }

    before = fingerprint()
    with pytest.raises(ValueError):
        execute(source, out, job(), " ")
    assert not out.exists()
    params = job(
        engine="rqalpha", params={"hold": 1, "initial_cash": 10000, "slippage_bps": 0.0}
    )
    a = execute(source, out, params, "unit")
    b = execute(source, out, params, "unit")
    assert fingerprint() == before
    assert a["run_id"] != b["run_id"] and a["result_sha256"] == b["result_sha256"]
    assert a["total_return"] is not None and a["trades"] == 4
    assert len(list_runs(out)["runs"]) == 2
    assert compare(out, [x["run_id"] for x in [a, b]])["same_universe"]
    run = load(out, a["run_id"])
    assert run.manifest["actor"] == "unit" and run.manifest["seed"] == 1212
    assert run.manifest["frameworks"]["rqalpha"] == "6.5.1"
    assert run.manifest["code"]["commit"]
    assert run.manifest["code"]["source_sha256"]
    assert run.json("metrics")["initial_cash"] == 10000
    assert run.json("study")["selected"]["count"] == 2
    assert run.json("data_coverage")["unarchived"] == 20
    assert run.json("batches")[0]["verified"]
    assert run.rows("orders")[0]["available_at"] < run.rows("orders")[0]["window_start"]
    assert run.rows("trades")[-1]["realized"] is not None
    assert len(run.rows("population")) == 2 and len(run.rows("matches")) == 1
    assert run.rows("signals")[0]["evidence"]
    assert pq.read_table(out / a["run_id"] / "trades.parquet").num_rows == 4
    for file in ("report.html", "report.md"):
        text = (out / a["run_id"] / file).read_text()
        assert "断板反包" in text and "信号" in text and "组合" in text
        assert "甲公司属于核心" not in text and "https://" not in text
    assert "<svg" in (out / a["run_id"] / "report.html").read_text()
    for key in ("..", "/tmp", a["run_id"] + "/../../", "20261212"):
        with pytest.raises(ValueError):
            load(out, key)
    (out / a["run_id"] / "signals.parquet").write_bytes(b"tamper")
    with pytest.raises(ValueError, match="校验"):
        compare(out, [a["run_id"], b["run_id"]])
    assert load(out, b["run_id"]).manifest["run_id"] == b["run_id"]


def test_signal_only_and_empty_artifacts(source, tmp_path):
    optional()
    from backtest.reports.archive import load
    from backtest.service import execute

    out = tmp_path / "artifacts"
    info = execute(source, out, job(), "unit")
    assert info["status"] == "missing_data" and info["total_return"] is None
    run = load(out, info["run_id"])
    assert (
        run.rows("signals") == []
        and run.rows("trades") == []
        and run.rows("equity") == []
    )
    assert "无可核验" in (out / info["run_id"] / "report.html").read_text()
    make_tail(source)
    info = execute(source, out, job(params={"top_k": 1}), "unit")
    run = load(out, info["run_id"])
    assert run.json("study")["selected"]["count"] == 1
    assert info["total_return"] is None and info["trades"] is None
    assert run.json("metrics")["kind"] == "signal"
    assert "信号研究" in (out / info["run_id"] / "report.md").read_text()


def test_optimizer_archive_and_isolation_from_untrusted_input(source, tmp_path):
    optional()
    from backtest.reports.archive import load
    from backtest.service import execute

    for i in range(1, 6):
        make_tail(source, i)
    out = tmp_path / "local"
    args = job(
        operation="optimize",
        engine="rqalpha",
        grid={
            "axes": {"hold": [1, 2], "top_k": [1, 3]},
            "train_days": 4,
            "test_days": 3,
        },
    )
    data = execute(source, out, args, "unit")
    run = load(out, data["run_id"])
    assert len(run.json("optimization")["trials"]) == 4
    html = (out / data["run_id"] / "report.html").read_text()
    assert "滚动" in html and "多重" in html and "敏感性" in html
    doc = out / data["run_id"] / "manifest.json"
    body = json.loads(doc.read_text())
    body["actor"] = "else"
    doc.write_text(json.dumps(body))
    with pytest.raises(ValueError, match="校验"):
        load(out, data["run_id"])
    assert not list_runs_checked(out)


def list_runs_checked(out):
    from backtest.reports.archive import list_runs

    return list_runs(out)["runs"]


def test_missing_five_minute_baseline_is_never_zero_changes(source):
    from backtest.service import inspect

    _, folder = make_tail(source)
    make_tail(source, 3, stage="open-review", parent_path=folder / "manifest.json")
    data = inspect(source, job())
    assert data["changes"] is None
    assert data["missing_comparisons"] == 1


def test_compare_actual_selected_identities_and_execution_assumptions(source, tmp_path):
    optional()
    from backtest.reports.archive import compare, load
    from backtest.service import execute

    make_tail(source)
    out = tmp_path / "local-compare"

    def process(hold, k):
        return execute(
            source,
            out,
            job(engine="rqalpha", params={"hold": hold, "top_k": k}),
            "unit",
        )["run_id"]

    a, b, c = process(1, 3), process(2, 3), process(1, 1)
    x = compare(out, [a, b])
    assert x["same_universe"] and x["same_selected"] and not x["same_execution"]
    y = compare(out, [a, c])
    assert y["same_universe"] and not y["same_selected"]
    r = load(out, c)
    assert len(r.json("study")["selected"]["signal_ids"]) == 1
    assert r.manifest["selected_sha256"]


def test_partial_assessment_does_not_assert_zero_observation(source):
    from backtest.service import inspect

    make_tail(source, mutate=lambda d: d.update(status="partial", selected_codes=[]))
    c = inspect(source, job())
    assert c["model_batches"] == 1
    assert c["formal_batches"] == 0 and c["observations"] is None


def test_filtered_headline_and_real_identities(source, tmp_path):
    optional()
    from backtest.reports.archive import load, summary_for
    from backtest.service import execute

    make_tail(source)
    out = tmp_path / "filtered"
    result = execute(source, out, job(params={"stages": ["tail"], "top_k": 1}), "unit")
    run = load(out, result["run_id"])
    md = run.files["report.md"].decode()
    assert "同榜全体" not in md.split("## 信号研究")[0]
    assert "同榜全体" in md.split("## 信号研究")[1]
    assert (
        summary_for({"operation": "optimize", "summary": {"stable": 5}})["status"]
        == "superseded"
    )


def test_skipped_open_session_does_not_prove_complete_coverage():
    from types import SimpleNamespace

    from backtest.registry import Playback
    from backtest.reports.coverage import describe

    samples = [
        {
            "strategy": "board-break",
            "day": DAYS[0],
            "stage": slot,
            "batch": slot,
            "verified": i > 0,
            "status": "complete" if i else "skipped",
            "candidates": 0,
        }
        for i, slot in enumerate(("open-review-5m", "open-review", "tail"))
    ]
    seen = describe(
        SimpleNamespace(days=[DAYS[0]], gaps={}), Playback(batches=samples), job()
    )
    assert seen["status"] == "partial"
    assert (
        seen["by_slot"][0]["state"] == "skipped"
        and seen["by_slot"][0]["candidates"] is None
    )
    assert seen["by_slot"][1]["candidates"] == 0
