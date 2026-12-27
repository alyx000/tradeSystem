"""回测本地 API。所有实验写临时目录，Web 模拟的命令调用也校验参数。"""

from __future__ import annotations

import io
import json
from pathlib import Path
from subprocess import CompletedProcess
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from .conftest import DAYS
from .fixture_board import make_tail
from .test_service import optional

BASE = "/api/backtest"
CFG = {"start": DAYS[0], "end": DAYS[-1], "engine": "rqalpha"}
ENVELOPE = {"job": CFG, "input_by": "USER"}


def test_json_pipe_accepts_only_bounded_job(monkeypatch):
    import sys

    from cli.backtest import _config

    def load(s):
        monkeypatch.setattr(sys, "stdin", io.TextIOWrapper(io.BytesIO(s)))
        return _config(Path("-"))

    assert load(json.dumps(CFG).encode()) == CFG
    for bad in (
        b"!!python/name:os.system",
        b'{"push":true}',
        b'{"seed":4,"seed":5}',
        b'{"seed":1}' + b" " * 1048576,
    ):
        with pytest.raises(ValueError):
            load(bad)


@pytest.fixture()
def app(tmp_path, source, monkeypatch):
    from api.routes import backtest as bt
    from backtest.reports import archive

    app = FastAPI()
    app.include_router(bt.router)
    app.state.backtest_source_root = source
    monkeypatch.setattr(archive, "OUTPUT", tmp_path / "runs")
    return app


def client_for(app, ip="127.0.0.1"):
    return TestClient(app, base_url="http://127.0.0.1:8889", client=(ip, 42123))


def test_catalog_and_loopback_boundary(app):
    c = client_for(app)
    response = c.get(BASE + "/strategies")
    assert response.status_code == 200
    flags = {s["name"]: s["standard_scorecard"] for s in response.json()["strategies"]}
    assert flags["limit-contraction"] and not flags["limit-contraction-close"]
    standard = [s for s in response.json()["strategies"] if s["standard_scorecard"]]
    assert len(standard) == 25
    assert sum(len(s["stages"]) for s in standard) == 32
    assert flags["julei-fractal-first"] and flags["julei-fractal-second"]
    assert flags["course-amp-20cm"] and not flags["course-amp-close"]
    assert {s["name"] for s in response.json()["strategies"]} == {
        "board-break",
        "board-break-close",
        "course-0811",
        "course-0823",
        "course-0323",
        "course-0408-volume",
        "daily-leaders",
        "trend-leader",
        "emotion-leader",
        "volume-buildup",
        "limit-shrink",
        "limit-contraction",
        "limit-contraction-close",
        "tgb-wide-range",
        "ma-breakout",
        "string-yang",
        "pattern-scan",
        "julei-fractal-first",
        "julei-fractal-second",
        "tail-scan",
        "no-new-low",
        "opening-large-bearish",
        "course-macd-cyq",
        "course-amp-20cm",
        "course-yin-break",
        "course-yin-live",
        "course-yin-variant",
        "course-yin-doji",
        "weekly-dip",
        "course-amp-close",
        "volume-record",
        "monthly-focus",
    }
    assert response.json()["local_only"]
    assert c.get(BASE + "/runs").json()["runs"] == []
    assert c.get(BASE + "/runs/not_a_run").status_code == 404
    assert c.get(BASE + "/compare", params={"runs": ["a", "a"]}).status_code == 422
    assert client_for(app, "192.0.2.1").get(BASE + "/runs").status_code == 403
    for headers in (
        {"host": "untrusted.invalid"},
        {"origin": "https://untrusted.invalid"},
        {"origin": "null"},
    ):
        assert c.get(BASE + "/runs", headers=headers).status_code == 403


@pytest.mark.parametrize(
    "payload",
    [
        {"job": CFG},
        {**ENVELOPE, "input_by": "--x"},
        {**ENVELOPE, "push": False},
        {**ENVELOPE, "output": "../"},
        {"job": {**CFG, "source_root": "/"}, "input_by": "USER"},
        {"job": {**CFG, "strategies": ["__import__"]}, "input_by": "USER"},
        {"job": {**CFG, "strategies": ["trend-breakout"]}, "input_by": "USER"},
        {"job": {**CFG, "strategies": ["new-high"]}, "input_by": "USER"},
        {
            "job": {**CFG, "strategies": ["volume-record", "new-high"]},
            "input_by": "USER",
        },
        {"job": {**CFG, "strategies": ["course-0408-weak"]}, "input_by": "USER"},
        {"job": {**CFG, "strategies": ["course-0408-string"]}, "input_by": "USER"},
        {
            "job": {**CFG, "strategies": ["string-yang", "course-0408-string"]},
            "input_by": "USER",
        },
        {"job": {**CFG, "strategies": ["course-yin-pool"]}, "input_by": "USER"},
        {"job": {**CFG, "strategies": ["course-yin-close"]}, "input_by": "USER"},
        {
            "job": {**CFG, "strategies": ["course-yin-variant", "course-yin-close"]},
            "input_by": "USER",
        },
        {
            "job": {**CFG, "strategies": ["course-yin-break", "course-yin-pool"]},
            "input_by": "USER",
        },
        {
            "job": {**CFG, "strategies": ["course-macd-cyq", "course-macd-next"]},
            "input_by": "USER",
        },
        {
            "job": {**CFG, "engine": "vectorbt", "operation": "optimize"},
            "input_by": "USER",
        },
    ],
)
def test_api_rejects_extra_or_missing_identity(app, monkeypatch, payload):
    from api.routes import backtest as bt

    monkeypatch.setattr(bt, "invoke", lambda *a, **k: pytest.fail("不应启动回测"))
    c = client_for(app)
    assert c.post(BASE + "/runs", json=payload).status_code == 422
    assert (
        c.post(
            BASE + "/runs",
            json=ENVELOPE,
            headers={"origin": "http://untrusted.invalid"},
        ).status_code
        == 403
    )


def test_fails_closed_on_busy_and_untrusted_worker_response(app, monkeypatch):
    from api.routes import backtest as bt

    c = client_for(app)
    monkeypatch.setattr(
        bt,
        "invoke",
        lambda *a, **k: SimpleNamespace(
            returncode=0, stdout=b'{"run_id":"../private"}'
        ),
    )
    with bt.SINGLE:
        assert c.post(BASE + "/runs", json=ENVELOPE).status_code == 409
    assert c.post(BASE + "/runs", json=ENVELOPE).status_code == 502
    monkeypatch.setattr(
        bt,
        "invoke",
        lambda *a, **k: SimpleNamespace(returncode=1, stdout=b"private secret"),
    )
    r = c.post(BASE + "/runs", json=ENVELOPE)
    assert r.status_code == 502 and "private" not in r.text


def test_shared_archived_views_and_cli_contract(source, app, monkeypatch):
    optional()
    from api.routes import backtest as bt
    from backtest.reports import archive
    from backtest.service import Job, execute

    make_tail(source)
    c = client_for(app)

    def run(argv, **kw):
        assert kw["cwd"] == archive.ROOT and not kw.get("shell")
        assert argv[1:4] == ["-B", "scripts/main.py", "backtest"]
        assert (
            argv[4] in ("run", "optimize")
            and "--push" not in argv
            and "--no-push" in argv
        )
        assert argv[argv.index("--input-by") + 1] == "USER"
        assert argv[argv.index("--config") + 1] == "-"
        assert Path(argv[argv.index("--source-root") + 1]) == source
        job = Job.model_validate_json(kw["input"])
        result = execute(source, archive.OUTPUT, job, "USER")
        return CompletedProcess(
            argv,
            0,
            json.dumps(
                {**result, "directory": "/private", "local_only": True}
            ).encode(),
        )

    monkeypatch.setattr(bt, "invoke", run)
    r = c.post(BASE + "/runs", json=ENVELOPE)
    assert r.status_code == 201 and "directory" not in r.text
    rid = r.json()["run_id"]
    path = BASE + "/runs/" + rid
    row = c.get(path)
    assert row.status_code == 200
    payload = row.json()
    assert (
        payload["summary"] == r.json() and payload["coverage"]["verified_signals"] == 2
    )
    assert payload["study"]["selected"]["count"] == 2
    assert len(payload["orders"]) == payload["metrics"]["orders"]
    assert len(payload["trades"]) == payload["metrics"]["trades"] and payload["equity"]
    assert payload["versions"]["board-break"]["adapter"] and "actor" not in payload
    assert "input_by" not in row.text and str(source) not in row.text
    assert len(c.get(BASE + "/runs").json()["runs"]) == 1
    html = c.get(path + "/report")
    assert html.status_code == 200 and rid in html.text
    assert "default-src 'none'" in html.headers["content-security-policy"]
    grid = {
        **CFG,
        "operation": "optimize",
        "grid": {"train_days": 3, "test_days": 3, "axes": {"hold": [1, 2]}},
    }
    r = c.post(BASE + "/runs", json={"job": grid, "input_by": "USER"})
    assert r.status_code == 201
    rid2 = r.json()["run_id"]
    opt = c.get(BASE + "/runs/" + rid2).json()["optimization"]
    assert len(opt["trials"]) == 2 and "training" not in opt["folds"][0]
    assert all(isinstance(t["paired_folds"], int) for t in opt["trials"])
    assert "配对有效窗" in c.get(BASE + "/runs/" + rid2 + "/report").text
    diff = c.get(BASE + "/compare", params={"runs": [rid, rid2]})
    assert diff.status_code == 200 and diff.json()["same_universe"]
    (archive.OUTPUT / rid / "equity.parquet").write_bytes(b"tampered")
    assert c.get(path).status_code == 404
    assert c.get(path + "/report").status_code == 404
    assert c.get(BASE + "/compare", params={"runs": [rid, rid2]}).status_code == 422


@pytest.mark.parametrize(
    ("extra", "expected"),
    [
        ('"hold":1,"hold":2', 422),
        ('"weight":NaN', 422),
        ('"stop_loss":1e9999', 422),
        ('"hold":2' + " " * 1048576, 413),
    ],
    ids=("duplicate", "nan", "infinite", "large"),
)
def test_reject_raw_json_before_normalization(app, monkeypatch, extra, expected):
    from api.routes import backtest as bt

    monkeypatch.setattr(bt, "invoke", lambda *a, **k: pytest.fail("无效实验不应启动"))
    raw = (
        '{"input_by":"USER","job":{"start":"2026-12-07","end":"2026-12-11","params":{'
        + extra
        + "}}}"
    )
    r = client_for(app).post(
        BASE + "/runs",
        content=raw.encode(),
        headers={"Content-Type": "application/json"},
    )
    assert r.status_code == expected


def test_optimize_defaults_shared_between_model_and_http(app, monkeypatch):
    from api.routes import backtest as bt
    from backtest.service import Job

    job = {"start": DAYS[0], "end": DAYS[-1], "operation": "optimize"}
    assert Job(**job).engine == "rqalpha"
    monkeypatch.setattr(bt, "_worker", lambda _, body: {"engine": body.job.engine})
    r = client_for(app).post(BASE + "/runs", json={"input_by": "USER", "job": job})
    assert r.status_code == 201 and r.json() == {"engine": "rqalpha"}


def test_http_only_accepts_current_matching_receipt_and_real_gap(
    app, monkeypatch, source
):
    optional()
    from api.routes import backtest as bt
    from backtest.reports import archive
    from backtest.service import Job, execute

    c = client_for(app)
    response = None

    def fake(argv, **kw):
        nonlocal response
        if mode != "replay":
            info = execute(
                source, archive.OUTPUT, Job.model_validate_json(kw["input"]), "USER"
            )
            assert info["status"] == "missing_data"
            response = {**info, "local_only": True, "directory": "/private"}
        if mode == "view_failed":
            response["view_errors"] = ["experiments.html", "/private/not-allowed"]
        if mode == "wrong_status":
            response["status"] = "complete"
        if mode == "wrong_count":
            response["trades"] = 99
        return CompletedProcess(
            argv, 0 if mode == "wrong_rc" else 3, json.dumps(response).encode()
        )

    monkeypatch.setattr(bt, "invoke", fake)
    for mode in (
        "valid",
        "replay",
        "wrong_status",
        "wrong_count",
        "wrong_rc",
        "view_failed",
    ):
        r = c.post(BASE + "/runs", json=ENVELOPE)
        assert r.status_code == (201 if mode in ("valid", "view_failed") else 502), mode
        if mode == "view_failed":
            assert r.json()["view_errors"] == ["experiments.html"]
            assert "/private" not in r.text and r.json()["status"] == "missing_data"


def test_scorecards_are_verified_local_files_with_an_embedded_script(
    app, source, monkeypatch
):
    import socket

    from backtest.data.calendar import local
    from backtest.reports import archive
    from backtest.scorecard.render import HERE, security_policy
    from backtest.scorecard.runner import run

    from .test_scanners import volume

    c = client_for(app)
    route = BASE + "/scorecards"
    assert c.get(route).json() == {"items": [], "invalid": []}
    for limit in [0, 101]:
        assert c.get(route + f"?limit={limit}").status_code == 422
    for d in DAYS[-3:]:
        volume(source, d)
    monkeypatch.setattr(socket.socket, "connect", lambda *a: pytest.fail("不应出网"))
    pub = run(
        source,
        archive.OUTPUT,
        DAYS[-1],
        3,
        "USER",
        ["volume-buildup"],
        now=local(DAYS[-1], "23:30"),
    )
    key = pub["score_id"]
    result = c.get(route + "?limit=1")
    assert result.status_code == 200 and result.headers["cache-control"] == "no-store"
    summary = result.json()["items"][0]
    assert (
        summary["score_id"] == key
        and summary["today_signals"] == 1
        and not summary["standard"]
    )
    assert str(source) not in result.text and "input_by" not in result.text
    item = route + "/" + key
    data = c.get(item)
    assert data.status_code == 200 and data.json()["date"] == DAYS[-1]
    assert data.json()["rows"][0]["scopes"]["observed"]["horizons"]["1"]["n"] == 2
    assert (
        str(source) not in data.text
        and "input_by" not in data.text
        and "samples.jsonl" not in data.text
    )
    response = c.get(item + "/report")
    assert (
        response.status_code == 200
        and response.content == Path(pub["report"]).read_bytes()
    )
    assert (
        response.headers["cache-control"] == "no-store"
        and response.headers["x-content-type-options"] == "nosniff"
    )
    policy = response.headers["content-security-policy"]
    assert (
        "sandbox allow-scripts;" in policy
        and "frame-ancestors 'none'" in policy
        and "allow-same-origin" not in policy
    )
    assert security_policy((HERE / "page.js").read_text()) in policy
    assert c.post(route, json={}).status_code == 405
    assert c.get(route + "/sc-20261211-fake/report").status_code == 404
    assert c.get(item + "/sources.json").status_code == 404
    for url in (route, item, item + "/report"):
        assert client_for(app, "10.0.0.1").get(url).status_code == 403
        assert c.get(url, headers={"origin": "https://other.test"}).status_code == 403
    folder = Path(pub["report"]).parent
    (folder / "samples.jsonl.gz").write_bytes(b"broken")
    assert c.get(route).json() == {"items": [], "invalid": [key]}
    assert c.get(item).status_code == c.get(item + "/report").status_code == 404


def test_scorecards_missing_dir_never_writes_or_follows_a_link(app, tmp_path):
    from backtest.reports import archive

    c = client_for(app)
    route = BASE + "/scorecards"
    assert c.get(route).json() == {"items": [], "invalid": []}
    assert not archive.OUTPUT.exists()
    archive.OUTPUT.symlink_to(tmp_path, target_is_directory=True)
    assert c.get(route).status_code == 409


def test_known_script_only_and_old_version_static_summary(
    app, source, monkeypatch, tmp_path
):
    from backtest.data.calendar import local
    from backtest.reports import archive
    from backtest.scorecard import render
    from backtest.scorecard.runner import run

    from .test_scanners import volume

    volume(source, DAYS[-1])
    pub = run(
        source,
        archive.OUTPUT,
        DAYS[-1],
        2,
        "USER",
        ["volume-buildup"],
        now=local(DAYS[-1], "23:30"),
    )
    monkeypatch.setattr(render, "HERE", tmp_path)
    (tmp_path / "page.js").write_text("void 0;")
    response = client_for(app).get(BASE + "/scorecards/" + pub["score_id"] + "/report")
    assert (
        response.status_code == 200
        and "<script" not in response.text
        and "历史展示版本" in response.text
        and f"{DAYS[-2]} 至 {DAYS[-1]}" in response.text
        and "含部分批次" in response.text
        and "未计成本" in response.text
        and render.STATUS[pub["status"]] in response.text
    )
    assert "script-src 'none'" in response.headers["content-security-policy"]
    monkeypatch.setattr(render, "HERE", tmp_path / "missing")
    fallback = client_for(app).get(BASE + "/scorecards/" + pub["score_id"] + "/report")
    assert fallback.status_code == 200 and "历史展示版本" in fallback.text
    assert (
        "<script" not in fallback.text
        and "script-src 'none'" in fallback.headers["content-security-policy"]
    )
