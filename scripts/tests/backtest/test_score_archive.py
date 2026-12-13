"""本地归档、标准 CLI、禁写与并发。"""

import gzip
import hashlib
import json
import runpy
import socket
import sys
from pathlib import Path

import pytest
from backtest.data.calendar import local
from backtest.reports import archive
from backtest.scorecard import storage
from backtest.scorecard.runner import run

from .conftest import DAYS, A, B, write_day
from .test_cli import ROOT, cli
from .test_scanners import volume

D = DAYS[-1]
NAMES = ["volume-buildup", "limit-shrink"]
NOW = local(D, "23:20")


def go(source, root, day=D, names=NAMES):
    return run(source, root, day, 4, "USER", names, now=NOW)


def test_evidence_immutable_idempotent_and_new_snapshot(source, tmp_path, monkeypatch):
    root = tmp_path / "history"
    db = source / "data/trade.db"
    before = hashlib.sha256(db.read_bytes()).hexdigest()
    for d in DAYS[-4:]:
        volume(source, d)
    monkeypatch.setattr(socket.socket, "connect", lambda *a: pytest.fail("不能联网"))
    a = go(source, root)
    assert (
        a["status"] == "partial"
        and a["signals"] == 4
        and not a["reused"]
        and a["local_only"]
    )
    same = go(source, root)
    assert same["reused"] and same["score_id"] == a["score_id"]
    assert hashlib.sha256(db.read_bytes()).hexdigest() == before
    folder = Path(a["report"]).parent
    assert folder.parent == root / "scorecards"
    raw = storage.load(root, a["score_id"])
    assert raw["request"]["input_by"] == "USER" and raw["request"]["lookback"] == 4
    doc = json.loads((folder / "scorecard.json").read_text())
    assert doc["days"] == DAYS[-4:] and len(doc["rows"]) == 2
    assert doc["signals"] == len(
        gzip.decompress((folder / "samples.jsonl.gz").read_bytes()).splitlines()
    )
    assert "每日成绩单" in (folder / "index.html").read_text()
    assert a["score_id"] in (root / "scorecards/index.html").read_text()
    write_day(source / "data/reports", D, [A, B], price=11)
    changed = go(source, root)
    assert not changed["reused"] and changed["score_id"] != a["score_id"]
    assert storage.load(root, a["score_id"]) == raw
    old = go(source, root, DAYS[-2])
    hist = storage.history(root)
    assert len(hist["items"]) == 3 and hist["items"][0]["date"] == D
    assert hist["items"][-1]["score_id"] == old["score_id"]


@pytest.mark.parametrize(
    "path",
    [
        "manifest.json",
        "scorecard.json",
        "sources.json",
        "index.html",
        "samples.jsonl.gz",
    ],
)
def test_corruption_never_silently_reused(source, tmp_path, path):
    volume(source, D)
    pub = go(source, tmp_path)
    p = Path(pub["report"]).parent / path
    p.write_text("损坏归档")
    with pytest.raises(ValueError):
        storage.load(tmp_path, pub["score_id"])
    with pytest.raises(ValueError):
        go(source, tmp_path)
    assert p.read_text() == "损坏归档"
    assert storage.history(tmp_path) == {"items": [], "invalid": [pub["score_id"]]}
    storage._directory(tmp_path)
    assert pub["score_id"] not in (tmp_path / "scorecards/index.html").read_text()


def test_reject_escape_symlinks_and_competing_writer(source, tmp_path):
    with pytest.raises(ValueError):
        storage.load(tmp_path, "../anything")
    with storage.lock(tmp_path), pytest.raises(RuntimeError, match="生成"):
        go(source, tmp_path)
    bad = tmp_path / "bad"
    bad.mkdir()
    (bad / "scorecards").symlink_to(tmp_path, target_is_directory=True)
    with pytest.raises(ValueError):
        go(source, bad)
    assert not list((tmp_path / "scorecards").glob("sc-*"))


def test_date_gate_closed_gap_and_missing_source(source, tmp_path):
    assert go(source, tmp_path, "2026-12-05")["status"] == "skipped"
    with pytest.raises(ValueError):
        go(source, tmp_path, "2026-12-13")
    with pytest.raises(ValueError):
        go(source, tmp_path, "2026-10-01")
    assert (
        run(source, tmp_path, D, 3, "USER", NAMES, now=local(D, "14:59"))["status"]
        == "skipped"
    )
    assert not list(tmp_path.glob("scorecards/sc-*"))
    for actor, window, names in [
        ("", 5, NAMES),
        ("USER", 0, NAMES),
        ("USER", 3000, NAMES),
        ("USER", 2, ["tail-scan"] * 2),
        ("USER", 5, ["oops"]),
    ]:
        with pytest.raises(ValueError):
            run(source, tmp_path, D, window, actor, names, now=NOW)
    missing = go(source, tmp_path, names=["course-amp-20cm"])
    assert missing["status"] == "missing_data" and missing["today_signals"] is None
    assert Path(missing["report"]).is_file()


def test_cli_dispatch_rejects_sending_and_skips_holiday(
    source, tmp_path, monkeypatch, capsys
):
    assert (
        cli("scorecard", "--date", D, "--input-by", "USER", "--push", expect=2)[
            "status"
        ]
        == "error"
    )
    assert cli("scorecard", "--date", D, expect=2)["status"] == "error"
    volume(source)
    monkeypatch.setattr(archive, "OUTPUT", tmp_path / "results")

    def call(day):
        monkeypatch.setattr(
            sys,
            "argv",
            [
                "scripts/main.py",
                "backtest",
                "scorecard",
                "--date",
                day,
                "--lookback",
                "4",
                "--source-root",
                str(source),
                "--strategy",
                "volume-buildup",
                "--input-by",
                "USER",
                "--no-push",
                "--json",
            ],
        )
        runpy.run_path(str(ROOT / "scripts/main.py"), run_name="__main__")
        return json.loads(capsys.readouterr().out)

    assert call("2026-12-06")["status"] == "skipped"
    result = call(D)
    assert (
        result["signals"] == 1
        and result["today_signals"] == 1
        and result["status"] == "partial"
    )
    assert Path(result["report"]).exists()


def test_no_partial_after_render_failure(source, tmp_path, monkeypatch):
    def fail(*a, **k):
        raise ValueError("模拟渲染失败")

    monkeypatch.setattr(storage, "render", fail)
    with pytest.raises(ValueError, match="模拟渲染失败"):
        go(source, tmp_path)
    assert not list((tmp_path / "scorecards").glob("sc-*"))


def test_self_contained_report_escapes_embedded_text(source, tmp_path):
    from backtest.scorecard.render import render

    for d in DAYS[-4:]:
        volume(source, d)
    result = go(source, tmp_path)
    folder = Path(result["report"]).parent
    doc = json.loads((folder / "scorecard.json").read_text())
    samples = [
        json.loads(x)
        for x in gzip.decompress(
            (folder / "samples.jsonl.gz").read_bytes()
        ).splitlines()
    ]
    payload = "</script><img src=x onerror=alert(1)>"
    samples[0]["name"] = payload
    doc["rows"][0]["title"] = payload
    page = render(doc, samples)
    assert payload not in page and page.count("</script>") == 2
    assert "script-src 'sha256-" in page and "<script src" not in page
    assert 'header("今日到期"' in page and "其他已知环境的日期" in page
    assert 'data-tab="trends"' in page and "近期趋势" in page
    assert 'id="trend-periods"' in page and "前5日与近5日对比" not in page
    from backtest.scorecard.metrics import recent_trend, trend_options

    payload = json.loads(page.split('id="payload">', 1)[1].split("</script>", 1)[0])
    assert payload["doc"] == doc
    assert len(payload["trends"]) == len(doc["rows"])
    for scope, stats in payload["trends"][0].items():
        entries = doc["rows"][0]["daily"]
        assert stats == trend_options(entries, scope=scope)
        assert stats["auto"] == recent_trend(entries, scope=scope)["period"]
        for n, choice in stats["windows"].items():
            expected = recent_trend(entries, scope=scope, period=int(n))
            assert choice == {k: expected[k] for k in ("before", "recent", "direction")}
    assert set(payload["trends"][0]) == {"observed", "strict", "partial"}


def test_index_skips_replaced_report_symlink(source, tmp_path):
    volume(source, D)
    result = go(source, tmp_path)
    p = Path(result["report"])
    original = tmp_path / "original.html"
    p.rename(original)
    p.symlink_to(original)
    assert storage.history(tmp_path)["invalid"] == [result["score_id"]]
    storage._directory(tmp_path)
    assert result["score_id"] not in (tmp_path / "scorecards/index.html").read_text()
