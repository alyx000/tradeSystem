"""本机看板。临时目录隔离旧档、不同工作树、补跑、部分结果与失败。"""

from __future__ import annotations

from pathlib import Path

import pytest
from backtest.data.calendar import local
from backtest.registry import strategies
from backtest.reports import archive
from backtest.reports.formatting import SLOT
from backtest.scorecard import storage

from .test_scanners import volume
from .test_score_archive import DAYS, D, go


def mounted(tmp_path, monkeypatch):
    home = tmp_path.resolve()
    project = home / "tradeSystem"
    tree = home / ".codex/worktrees/example/tradeSystem"
    (project / ".git").mkdir(parents=True)
    flag = tree / ".runtime/backtest-primary"
    flag.parent.mkdir(parents=True)
    monkeypatch.setattr(archive, "_common_dir", lambda _: project / ".git")
    return tree, project, flag


def test_primary_destination_is_opt_in_unrelated_to_source(tmp_path, monkeypatch):
    tree, project, flag = mounted(tmp_path, monkeypatch)
    assert archive.output_path(tree) == tree / "data/reports/backtest"
    assert archive.output_path(project) == project / "data/reports/backtest"
    flag.touch(mode=0o600)
    assert archive.output_path(tree) == project / "data/reports/backtest"
    assert not (project / "data").exists()


@pytest.mark.parametrize(
    "bad", ["text", "link", "open", "repo", "runtime", "data", "reports", "backtest"]
)
def test_destination_rejects_cross_repo_and_links(tmp_path, monkeypatch, bad):
    tree, project, flag = mounted(tmp_path, monkeypatch)
    flag.touch(mode=0o600)
    if bad == "text":
        flag.write_text("/other/place")
    elif bad == "link":
        flag.symlink_to(flag.rename(flag.with_suffix(".save")))
    elif bad == "runtime":
        old = flag.parent
        old.symlink_to(old.rename(tree / "bad"), target_is_directory=True)
    elif bad == "open":
        flag.chmod(0o666)
    elif bad == "repo":
        monkeypatch.setattr(archive, "_common_dir", lambda _: project / "foreign")
    else:
        target = project / "data/reports/backtest"
        part = next(p for p in (target, *target.parents) if p.name == bad)
        part.parent.mkdir(exist_ok=True, parents=True)
        part.symlink_to(tmp_path, target_is_directory=True)
    with pytest.raises((ValueError, OSError)):
        archive.output_path(tree)


def _publish(source, root, day=D, time="22:30", actor="USER"):
    import gzip
    import json

    data = go(source, root, day)
    path = Path(data["report"]).parent
    meta = storage.load(root, data["score_id"])
    req = {**meta["request"], "standard": True, "input_by": actor}
    return storage.publish(
        root,
        req,
        meta["code"],
        json.loads((path / "sources.json").read_text()),
        json.loads((path / "scorecard.json").read_text()),
        [
            json.loads(s)
            for s in gzip.decompress(
                (path / "samples.jsonl.gz").read_bytes()
            ).splitlines()
        ],
        local(D, time),
    )


def test_home_prefers_latest_standard_and_keeps_the_original(source, tmp_path):
    root = tmp_path / "reports"
    volume(source, DAYS[-2])
    old = _publish(source, root, DAYS[-2])
    home = root / "dashboard.html"
    assert old["score_id"] in home.read_text()
    go(source, root, D)
    assert old["score_id"] in home.read_text()
    new = _publish(source, root, D)
    snapshot = Path(new["report"]).read_bytes()
    _publish(source, root, DAYS[-2], "23:26", "launchd")
    page = home.read_text()
    assert new["score_id"] in page and old["score_id"] not in page
    assert "/worktrees/" not in page and "每日跟踪" in page
    for filename in ["scorecards/index.html", "experiments.html", "models.html"]:
        assert filename in page and (root / filename).is_file()
    assert "market-fit.html" not in page
    assert "dashboard.html" in (root / "scorecards/index.html").read_text()
    assert Path(new["report"]).read_bytes() == snapshot
    assert b"models.html" not in snapshot
    later = _publish(source, root, D, "23:40", "launchd")
    assert later["score_id"] in home.read_text()
    Path(later["report"]).write_text("<script>broken()</script>")
    storage._directory(root)
    assert new["score_id"] in home.read_text() and "校验异常" in home.read_text()
    assert "broken()" not in home.read_text()
    for f in (root / "scorecards").glob("sc-*/scorecard.json"):
        f.write_text("bad")
    storage._directory(root)
    assert (
        "暂无可核的标准日更" in home.read_text()
        and new["score_id"] not in home.read_text()
    )


def test_custom_is_not_a_standard_score(source, tmp_path):
    root = tmp_path / "reports"
    go(source, root)
    assert "暂无可核的标准日更" in (root / "dashboard.html").read_text()
    assert "自选范围" in (root / "scorecards/index.html").read_text()
    assert "仅本机" in (root / "models.html").read_text()


def test_catalog_is_live_and_missing_feedback_is_not_zero(source, tmp_path):
    root = tmp_path / "reports"
    for day in DAYS[-4:]:
        volume(source, day)
    info = _publish(source, root)
    text = (root / "models.html").read_text()
    models = strategies()
    assert len({m.name for m in models}) == len(models)
    for model in models:
        assert model.name in text and model.version and callable(model.replay)
        assert model.stages and len(set(model.stages)) == len(model.stages)
        assert all(s in SLOT for s in model.stages)
    assert "已有到期成绩" in text and "暂无到期成绩" in text
    assert "未在这份成绩单中" in text
    assert info["score_id"] in (root / "dashboard.html").read_text()
    (root / "market-fit.html").write_text("local")
    storage._directory(root)
    assert "market-fit.html" in (root / "dashboard.html").read_text()


def test_no_escape_on_linked_views(tmp_path):
    from backtest.reports.home import write_page

    target = tmp_path / "other"
    target.write_text("keep")
    link = tmp_path / "dashboard.html"
    link.symlink_to(target)
    with pytest.raises(ValueError):
        write_page(link, "danger")
    assert target.read_text() == "keep"


def test_experiment_list_escapes_titles_and_excludes_damaged(tmp_path, monkeypatch):
    from backtest.reports import home

    valid = "bt-20261213T123456123456-aabbccddeeff"
    broken = "bt-20261213T133456123456-aabbccddeeff"
    for name in (valid, broken):
        (tmp_path / name).mkdir()

    def verified(root, name):
        if name == broken:
            raise ValueError("校验异常")
        return archive.Run(
            {
                "operation": "run",
                "summary": {
                    "run_id": valid,
                    "title": "<script>1</script>",
                    "engine": "rqalpha",
                    "status": "partial",
                    "start": "2026-12-01",
                    "end": D,
                    "created_at": "2026-12-11T23:10:00+08:00",
                    "total_return": 0.03,
                    "max_drawdown": -0.01,
                    "signal_t1": None,
                },
            },
            {},
        )

    monkeypatch.setattr(archive, "load", verified)
    home.experiments(tmp_path)
    page = (tmp_path / "experiments.html").read_text()
    assert f"{valid}/report.html" in page and broken not in page
    assert "校验异常 1" in page and "&lt;script&gt;" in page and "<script>" not in page
    assert "3.00%" in page and "部分覆盖" in page


def test_location_is_resolved_on_use_not_import(tmp_path, monkeypatch):
    tree, project, flag = mounted(tmp_path, monkeypatch)
    monkeypatch.setattr(archive, "ROOT", tree)
    monkeypatch.setattr(archive, "OUTPUT", tree / "data/reports/backtest")
    assert archive.destination() == tree / "data/reports/backtest"
    flag.touch(mode=0o600)
    assert archive.destination() == project / "data/reports/backtest"
    flag.write_text("not valid")
    with pytest.raises(ValueError):
        archive.destination()


@pytest.mark.parametrize(
    "bad",
    ["experiments.html", "models.html", "dashboard.html", "scorecards/index.html"],
)
def test_bad_display_never_loses_verified_receipt(tmp_path, source, bad):
    root = tmp_path / "reports"
    target = tmp_path / "private"
    target.write_text("unchanged")
    link = root / bad
    link.parent.mkdir(parents=True)
    link.symlink_to(target)
    result = _publish(source, root)
    assert storage.load(root, result["score_id"])
    assert bad in result["view_errors"] and target.read_text() == "unchanged"
    if bad != "dashboard.html":
        assert result["score_id"] in (root / "dashboard.html").read_text()
    if bad != "scorecards/index.html":
        assert result["score_id"] in (root / "scorecards/index.html").read_text()


def test_busy_experiments_list_does_not_block_score(tmp_path, source):
    import fcntl

    with (tmp_path / ".experiments.lock").open("w") as f:
        fcntl.flock(f, fcntl.LOCK_EX)
        result = _publish(source, tmp_path)
    assert result["view_errors"] == ["experiments.html"]
    assert result["score_id"] in (tmp_path / "dashboard.html").read_text()


def test_recent_custom_history_does_not_hide_standard(tmp_path, source):
    old = _publish(source, tmp_path, DAYS[-2])
    go(source, tmp_path, D)
    recent = storage.history(tmp_path, 1)
    assert not recent["items"][0]["standard"] and len(recent["items"]) == 1
    selected = storage.history(tmp_path, 1, include_standard=True)
    assert len(selected["items"]) == 1
    assert selected["standard"]["score_id"] == old["score_id"]


def test_failed_experiment_view_keeps_receipt(monkeypatch, tmp_path):
    from backtest.reports import home

    def failed(_):
        raise OSError("private error message")

    monkeypatch.setattr(home, "experiments", failed)
    receipt = {"status": "partial", "run_id": "existing"}
    before = receipt.copy()
    assert home.refresh_experiments(tmp_path, receipt) == {
        **before,
        "view_errors": ["experiments.html"],
    }
    assert receipt == before
