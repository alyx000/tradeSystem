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
    assert {s["name"] for s in response.json()["strategies"]} == {
        "board-break",
        "daily-leaders",
        "trend-leader",
        "emotion-leader",
        "volume-buildup",
        "limit-shrink",
        "tgb-wide-range",
        "ma-breakout",
        "string-yang",
        "pattern-scan",
        "tail-scan",
        "no-new-low",
        "opening-large-bearish",
        "course-macd-cyq",
        "course-macd-next",
        "course-amp-20cm",
        "course-yin-break",
        "course-yin-live",
        "course-yin-variant",
        "course-yin-doji",
        "trend-breakout",
        "weekly-dip",
        "course-amp-close",
        "course-yin-close",
        "course-yin-pool",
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
        if mode == "wrong_status":
            response["status"] = "complete"
        if mode == "wrong_count":
            response["trades"] = 99
        return CompletedProcess(
            argv, 0 if mode == "wrong_rc" else 3, json.dumps(response).encode()
        )

    monkeypatch.setattr(bt, "invoke", fake)
    for mode in ("valid", "replay", "wrong_status", "wrong_count", "wrong_rc"):
        r = c.post(BASE + "/runs", json=ENVELOPE)
        assert r.status_code == (201 if mode == "valid" else 502), mode
