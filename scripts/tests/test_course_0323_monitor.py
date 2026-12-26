"""只跑临时目录与替身，覆盖自动时钟、部分结果、同日去重及跨日对照。"""

from pathlib import Path
from types import SimpleNamespace

import pytest
from services.course_0323 import monitor as m
from services.course_0323 import service as s
from tools import course_0323 as cli

from .test_course_0323 import batch as batch  # noqa: PLC0414 - 复用同一套隔离的日历与行情 fixture
from .test_course_0323_sources import C, D, P, clock, realtime


def tick(batch, monkeypatch, slot, now=None, price=13):
    time = now or ("22:47" if slot == "close" else slot[:2] + ":" + slot[2:] + ":12")
    monkeypatch.setattr(s, "shanghai_now", lambda: clock(time))

    def quotes(codes):
        return SimpleNamespace(
            success=True,
            source="sina",
            data=[
                realtime(quote_time=time, volume=11000, amount=110000, price=price, pre_close=9, pct_chg=2)
            ],
        )

    return m.tick(D, slot, quote_fetch=quotes, provider_factory=object, **batch)


def test_tick_does_not_take_manual_receipt(batch, monkeypatch):
    monkeypatch.setattr(s, "shanghai_now", lambda: clock("14:30:12"))
    q = realtime(quote_time="14:30:09", price=9, volume=11000, amount=110000)
    s.run(
        D,
        "1430",
        live=True,
        actor="USER",
        quote_fetch=lambda c: SimpleNamespace(success=True, source="sina", data=[q]),
        **batch,
    )
    assert m.status(D, **batch)["status"] == "not_run"
    snap = tick(batch, monkeypatch, "1430")
    assert "scheduled" in snap["path"] and snap["input_by"] == "launchd"
    assert snap["days"][0]["wave"]["changes"]["amount_above"]["hits"] == [C]
    assert tick(batch, monkeypatch, "1430", price=9)["reused"]
    assert m.status(D, **batch)["slots"]["1430"]["status"] == "complete"


def test_scheduled_capture_seals_four_ticks_and_isolates_missing_week(batch, monkeypatch):
    for slot in ("1030", "1430", "1450", "1455"):
        result = tick(batch, monkeypatch, slot)
        assert result["status"] == "complete"
    close = tick(batch, monkeypatch, "close")
    assert close["status"] == "partial" and close["slot"] == "all"
    assert set(close["modes"]) == {"hour", "wave", "ranking", "weekly", "monthly", "earnings"}
    assert close["modes"]["weekly"] == "source_failed"
    assert len(close["days"][0]["wave"]["parents"]) == 3
    assert close["days"][0]["wave"]["changes"]["amount_above"]["kept"] == [C]
    assert close["days"][0]["original_check"]["scope"] == "legacy"
    assert close["monitor"]["previous_status"] == "not_run"
    assert Path(close["path"]).is_file()
    assert "测试&lt;&gt;&amp;" in Path(close["path"]).read_text()
    assert "测试<>&" not in Path(close["path"]).read_text()
    assert m.status(D, **batch)["slots"]["close"]["modes"] == close["modes"]
    monkeypatch.setattr(m, "collect", lambda *a, **k: pytest.fail("禁止重复采集"))
    assert tick(batch, monkeypatch, "close")["reused"]
    Path(close["path"]).write_text("tampered")
    assert m.status(D, **batch)["slots"]["close"]["status"] == "source_failed"
    with pytest.raises(ValueError):
        tick(batch, monkeypatch, "close")


def test_missing_tick_not_zero_or_rebuilt_from_close(batch, monkeypatch):
    tick(batch, monkeypatch, "1430")
    snap = tick(batch, monkeypatch, "close")
    assert snap["slots"]["1450"]["status"] == "not_run"
    assert snap["modes"]["wave"] == "partial" and snap["modes"]["hour"] == "partial"
    assert snap["slots"]["1030"]["status"] == "not_run"
    assert snap["days"][0]["hour"]["today"]


@pytest.mark.parametrize("failure", ["capture", "preview"])
def test_review_preparation_failure_does_not_hide_initial_scan(batch, monkeypatch, failure):
    from services.course_0323 import review_run
    from services.shape_pilot import pilot, review

    def fail(*_):
        raise RuntimeError("sensitive upstream")

    monkeypatch.setattr(m.review_inputs, failure, fail)
    monkeypatch.setattr(review, "request", lambda *_: pytest.fail("不能调用"))
    monkeypatch.setattr(pilot, "now", lambda: clock("23:01"))
    snap = tick(batch, monkeypatch, "close")
    sealed, _ = m._sealed(Path(snap["path"]).parent, D, "all")
    assert sealed["summary"]["wave"] == 1 and sealed["review_preview"]["status"] == "source_failed"
    assert "sensitive upstream" not in str(sealed)
    result = review_run.execute(D, astra=True, **batch)
    assert result["attempted"] == 0 and result["status"] == "partial"


def test_missing_sources_attempt_can_retry_but_not_after_window(batch, monkeypatch):
    monkeypatch.setattr(s, "shanghai_now", lambda: clock("14:30:12"))

    def bad(*a):
        raise RuntimeError("secret")

    failed = m.tick(D, "1430", quote_fetch=bad, **batch)
    assert failed["status"] == "source_failed" and "secret" not in str(failed)
    assert m.status(D, **batch)["slots"]["1430"]["status"] == "source_failed"
    assert tick(batch, monkeypatch, "1430", now="14:31:10")["status"] == "complete"
    assert tick(batch, monkeypatch, "1430", now="14:32")["status"] == "outside_window"
    assert m.status(D, **batch)["slots"]["1430"]["attempts"] == 1


def test_replay_is_local_and_never_acts_as_scheduled_parent(batch, monkeypatch):
    monkeypatch.setattr(m.long_scan.ff, "refresh", lambda *a: pytest.fail("禁止联网"))
    back = m.replay(D, actor="USER", **batch)
    assert back["slot"] == "all" and not back["live"]
    assert "replay" in back["path"] and m.status(D, **batch)["status"] == "not_run"
    assert back["days"][0]["wave"]["scope"] == "legacy"
    assert m.replay(D, actor="USER", **batch)["path"] == back["path"]
    with pytest.raises(ValueError):
        m.replay(D, actor="launchd", **batch)


def test_prevent_wrong_date_and_outside_window(batch, monkeypatch):
    assert tick(batch, monkeypatch, "close", "22:44:59")["status"] == "outside_window"
    assert tick(batch, monkeypatch, "1030", "10:36:00")["status"] == "outside_window"
    assert m.tick(P, "close", **batch)["status"] == "outside_window"
    monkeypatch.setattr(s, "shanghai_now", lambda: clock("22:45", "2026-11-22"))
    assert m.tick("2026-11-22", "close", **batch)["status"] == "market_closed"
    assert not (batch["root"] / "course-models" / "0323" / "scheduled").exists()


def test_only_comparable_universe_generates_movement():
    a = {"eligible": ["A", "B", "C", "F"], "hits": [{"code": c} for c in "ABC"]}
    b = {"eligible": ["A", "D", "F", "C"], "hits": [{"code": c} for c in "ADF"]}
    change = m.movement(a, b)
    assert change == {"common": 3, "kept": ["A"], "lost": ["C"], "new": ["F"], "unknown": ["B", "D"]}
    assert m.movement(a, dict(b, comparable=False)) is None
    assert m.movement(a, dict(b, hits=None)) is None
    assert m.movement(a, dict(b, eligible=[])) is None


@pytest.mark.parametrize(
    "args",
    [
        ["--tick", D, "--slot", "1450", "--save", "--input-by", "USER", "--no-push"],
        ["--tick", D, "--slot", "1450", "--save", "--input-by", "launchd"],
        ["--tick", D, "--slot", "weekly", "--save", "--input-by", "launchd", "--no-push"],
        ["--tick", D, "--slot", "1450", "--save", "--input-by", "launchd", "--no-push", "--date", D],
        ["--tick", D, "--slot", "1450", "--save", "--input-by", "launchd", "--no-push", "--days", "1"],
        ["--status", "--save", "--input-by", "USER"],
        ["--status", "--live"],
        ["--live", "--slot", "all"],
        ["--date", D, "--slot", "all", "--weeks", "1"],
        ["--date", D, "--slot", "all", "--days", "2"],
        ["--date", D, "--slot", "all", "--push"],
    ],
)
def test_bad_cli(args):
    with pytest.raises(SystemExit):
        cli.main(args)


def test_cli_scheduled_args(monkeypatch, capsys):
    def tick(day, slot, **kw):
        assert day == D and slot == "close" and callable(kw["provider_factory"])
        return {"status": "market_closed"}

    monkeypatch.setattr(m, "tick", tick)
    assert cli.main(["--tick", D, "--slot", "close", "--save", "--input-by", "launchd", "--no-push"]) == 0
    assert "休市" in capsys.readouterr().out
    monkeypatch.setattr(m, "status", lambda day: {"date": day, "status": "not_run", "slots": {}})
    assert cli.main(["--status", "--date", D, "--json"]) == 2
    assert '"not_run"' in capsys.readouterr().out


def test_copied_manual_digest_cannot_act_as_official(batch, monkeypatch):
    import shutil

    monkeypatch.setattr(s, "shanghai_now", lambda: clock("14:30:12"))
    q = realtime(quote_time="14:30:09", price=9, volume=11000, amount=110000)
    report = s.run(
        D,
        "1430",
        live=True,
        actor="USER",
        quote_fetch=lambda c: SimpleNamespace(success=True, source="sina", data=[q]),
        **batch,
    )
    target = m._official(batch["root"], D) / "1430"
    shutil.copytree(Path(report["path"]).parent, target)
    with pytest.raises(ValueError):
        tick(batch, monkeypatch, "1430")
    assert tick(batch, monkeypatch, "1450")["status"] == "source_failed"
    assert m.status(D, **batch)["slots"]["1430"]["status"] == "source_failed"


@pytest.mark.parametrize("rewrite", [D, P])
def test_hour_changed_requires_both_values(batch, monkeypatch, rewrite):
    import json

    tick(batch, monkeypatch, "1030")
    path = batch["root"] / "intraday-summary" / rewrite / "1030.md"
    raw = json.loads(path.read_text())
    raw["interval"]["amount_yi"] += 200
    path.write_text(json.dumps(raw))
    out = tick(batch, monkeypatch, "close")
    assert out["modes"]["hour"] == "partial"
    tape = out["days"][0]
    assert tape["hour_at_capture"]["today"]["amount_yi"] == 125
    assert tape["hour_at_capture"]["change_pct"] == 25
    assert tape["hour"]["change_pct"] != 25
    assert "原档有变化" in Path(out["path"]).read_text()


def test_overlay_missing_replay_still_checks_monthly(monkeypatch, tmp_path):
    path = m._official(tmp_path, D) / "all"
    path.mkdir(parents=True)
    monkeypatch.setattr(m, "_sealed", lambda *a: ({"sources": {}}, "sha"))

    def stub(*args, archived, **kwargs):
        assert archived["status"] == "source_failed"
        return {"verified": True}, {}, {}

    monkeypatch.setattr(m.long_scan, "run", stub)
    month, _, _ = m._long(None, tmp_path, D, P, replay=True)
    assert month["verified"]


@pytest.mark.parametrize(
    "new",
    [
        ["2026-06-30", "2026-08-20", "2026-08-21", "hash0"],
        ["2026-09-30", "2026-10-02", "2026-10-21", "hash1"],
        ["2026-09-30", "2026-10-10", "2026-10-11", "hash1"],
        ["2026-09-30", "2026-10-10", "2026-10-21", "changed-same-ann"],
    ],
)
def test_reverted_or_ambiguous_financial_version_not_exit(new):
    prior = ["2026-09-30", "2026-10-10", "2026-10-20", "hash"]
    a = {"eligible": ["A", "B"], "hits": [{"code": "B"}], "versions": {"A": prior, "B": prior}}
    b = {"eligible": ["A", "B"], "hits": [], "versions": {"A": prior, "B": new}}
    assert m.movement(a, b) == {"common": 1, "kept": [], "lost": [], "new": [], "unknown": ["B"]}


def test_valid_hour_sealed_when_only_prior_day_is_missing(batch, monkeypatch):
    p = batch["root"] / "intraday-summary" / P / "1030.md"
    p.rename(p.with_suffix(".missing"))
    start = tick(batch, monkeypatch, "1030")
    assert start["status"] == "partial" and start["days"][0]["hour"]["today"]
    again = tick(batch, monkeypatch, "1030", now="10:31:34")
    assert again.get("reused") and start["path"] == again["path"]
    assert "attempts" not in start["path"]
