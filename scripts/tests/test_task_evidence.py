"""只用本地合成数据，所有定时任务和删除操作均不启动。"""
from datetime import datetime
import hashlib
import json
from pathlib import Path
import sqlite3
import subprocess
from unittest.mock import Mock
import pytest
import yaml

from tools import task_evidence as tool

DAY = "2026-12-25"
PRIOR = "2026-12-24"


@pytest.fixture(autouse=True)
def clock(monkeypatch):
    class Fixed(datetime):
        @classmethod
        def now(cls, tz=None):
            return cls.fromisoformat("2026-12-27T15:30:00+08:00")
    monkeypatch.setattr(tool, "datetime", Fixed)


@pytest.fixture
def repo(tmp_path):
    base = tmp_path / "tradeSystem"
    (base / "data/reports").mkdir(parents=True)
    with sqlite3.connect(base / "data/trade.db") as db:
        db.executescript("CREATE TABLE trade_calendar(date,exchange,is_open);CREATE TABLE daily_market(date,raw_data)")
        db.executemany("INSERT INTO trade_calendar VALUES (?,'SSE',?)",
                       [(PRIOR,1),(DAY,1),("2026-12-26",0),("2026-12-27",0),("2026-12-28",1)])
    db.close()
    return base


@pytest.mark.parametrize("fault", ["none", "wrong_day", "low", "bad_date", "failed", "nan", "pending", "diff", "empty"])
def test_only_verify_evidence_not_business_coverage(repo, fault):
    data = {k: {"status": "complete"} for k in tool.BLOCKS}
    data.update(date=DAY, low_price_effect={"coverage": {"unique_quote_count": 4000, "valid_quote_ratio": 0.98}})
    if fault == "wrong_day":
        data["date"] = PRIOR
    if fault == "low":
        data["low_price_effect"]["coverage"]["unique_quote_count"] = True
    if fault == "bad_date":
        data["limit_up"]["trade_date"] = PRIOR
    if fault == "failed":
        data["sector_concept"] = {"error": "PRIVATE"}
    if fault == "nan":
        data["dragon_tiger"] = {"v": float("nan")}
    if fault == "empty":
        data["limit_step"] = {"data": []}
    if fault == "pending":
        (repo / "data/pending_writes.json").write_text(json.dumps([{"table":"daily_market","data":{"date":DAY}}]))
    env = {"date": DAY, "raw_data": data, "generated_at": DAY+"T20:10:45+08:00"}
    p = repo / "daily" / DAY / "post-market.yaml"
    p.parent.mkdir(parents=True)
    p.write_text(yaml.safe_dump(env, sort_keys=True))
    if fault == "diff":
        env["raw_data"]["limit_up"]["count"] = 1
    with sqlite3.connect(repo / "data/trade.db") as db:
        db.execute("INSERT INTO daily_market VALUES (?,?)", (DAY, json.dumps(env)))
    db.close()
    before = {f:f.read_bytes() for f in repo.rglob("*") if f.is_file()}
    if fault == "wrong_day":
        with pytest.raises(ValueError):
            tool.inspect(repo, "post", DAY, "USER")
        return
    result = tool.inspect(repo, "post", DAY, "USER")
    assert result["same"] == (fault != "diff")
    assert result["status"] == ("matched" if fault == "none" else "partial")
    assert "PRIVATE" not in json.dumps(result, allow_nan=False)
    assert before == {f:f.read_bytes() for f in repo.rglob("*") if f.is_file()}


def seal(repo, day, market, code="600000.SH", *, rule="ma30_v1", **extra):
    folder = repo / "data/reports/tgb-wide-range/runs" / day
    folder.mkdir(parents=True)
    receipt = dict(run_date=day, market_date=market, input_by="automation-5", run_kind="scheduled",
                   status="partial", screen_rules=rule, candidates="1", verified_at=day+"T20:30:00+08:00")
    receipt.update(extra)
    values = {"verification.txt": "".join(f"{k}={v}\n" for k,v in receipt.items()),
              "report.md": "ok", "candidates.csv": "code,name,close_qfq,ma30_qfq,ma30_pass\n"+code+",测试,10,9,True\n"}
    digest = ""
    for name, content in values.items():
        (folder / name).write_text(content)
        digest += hashlib.sha256(content.encode()).hexdigest()+"  "+name+"\n"
    (folder / "SHA256SUMS").write_text(digest)
    return folder


@pytest.mark.parametrize("case", ["ok", "rule", "count", "corrupt", "wrong_date", "escape", "closed"])
def test_wide_calendar_and_same_screen_only(repo, case):
    seal(repo, PRIOR, PRIOR, rule="old" if case == "rule" else "ma30_v1")
    root = seal(repo, DAY, PRIOR if case == "wrong_date" else DAY, "000001.SZ",
                comparison_baseline_archive="../old" if case == "escape" else PRIOR,
                comparison_baseline_run=PRIOR, comparison_baseline_market=PRIOR, candidates_added=1,
                candidates_removed=2 if case == "count" else 1)
    if case == "corrupt":
        (root / "candidates.csv").write_text("")
    result = tool.inspect(repo, "wide", "2026-12-26" if case == "closed" else DAY, "USER")
    if case == "ok":
        assert result["status"] == "partial" and result["added"] == result["removed"] == 1
    elif case == "closed":
        assert result["status"] == "skipped"
    else:
        assert "added" not in result and result.get("comparison") != "ma30_v1"


def test_eve_does_not_report_weekend_as_market_day(repo):
    result = tool.inspect(repo, "wide", "2026-12-27", "USER")
    assert result["market_date"] == DAY and result["status"] == "missing_receipt"
    with sqlite3.connect(repo / "data/trade.db") as db:
        db.execute("DELETE FROM trade_calendar WHERE date='2026-12-26'")
    db.close()
    with pytest.raises(ValueError):
        tool.inspect(repo, "wide", "2026-12-27", "USER")


def test_emotion_strict_previous_and_no_second_scan(repo, monkeypatch):
    from services.emotion_leader import review_change
    root = repo / "data/reports/emotion-leader"
    root.mkdir()
    current = dict(input_by="codex_automation", date=DAY, generated_at=DAY+"T21:04:11+08:00",
                   lookback_days=90, status="partial")
    previous = dict(current, date=PRIOR, generated_at=PRIOR+"T21:01:15+08:00")
    (root/(PRIOR+".json")).write_text(json.dumps(previous))
    (root/(DAY+".json")).write_text(json.dumps(current))
    (root/(DAY+".md")).write_text("example")
    source = Mock(return_value=dict(previous_date="2026-12-23", status="complete"))
    monkeypatch.setattr(review_change, "build", source)
    assert tool.inspect(repo, "emotion", DAY, "USER")["status"] == "missing_data"
    source.return_value = dict(previous_date=PRIOR, status="partial", transitions=dict(base_count=12, missing=[1]))
    result = tool.inspect(repo, "emotion", DAY, "USER")
    assert result["base_count"] == 12 and result["status"] == "partial" and result["missing"] == [1]


@pytest.mark.parametrize("section", ["cache", "archive"])
def test_pins_readonly_preview_identity_and_no_apply(repo, monkeypatch, section):
    file = "cache_cleanup.py" if section == "cache" else "archive_temp_cleanup.py"
    p = repo / "scripts/automations" / file
    p.parent.mkdir(parents=True)
    p.write_text("# synthetic")
    monkeypatch.setattr(Path, "home", lambda: repo.parent)
    response = ("预览候选 0 个，文件占用 0 字节，跳过 1 个" if section == "cache" else
                json.dumps(dict(action="预览", count=2, allocated_bytes=18, kinds={"copy":2}, skipped={},
                                plan_sha256="a"*64)))
    run = Mock(return_value=subprocess.CompletedProcess([], 0, response, ""))
    monkeypatch.setattr(tool.subprocess, "run", run)
    with pytest.raises(ValueError):
        tool.preview(repo, section, "codex_automation", "2026-12-27")
    monkeypatch.setitem(tool.PINS, file, hashlib.sha256(p.read_bytes()).hexdigest())
    assert tool.preview(repo, section, "USER", "2026-12-27")["preview"] == "not_run"
    run.assert_not_called()
    result = tool.preview(repo, section, "codex_automation", "2026-12-27")
    assert result["count"] == (0 if section == "cache" else 2)
    run.assert_called_once()
    assert "--apply" not in run.call_args.args[0] and run.call_args.kwargs["cwd"] == repo
    p.rename(p.with_suffix(".other"))
    p.symlink_to(p.with_suffix(".other"))
    with pytest.raises(ValueError):
        tool.preview(repo, section, "codex_automation", "2026-12-27")
    run.assert_called_once()


def test_command_never_accepts_apply_future_or_other_actor(repo, monkeypatch, capsys):
    monkeypatch.setattr(tool, "ROOT", repo)
    args = ["wide", "--no-push", "--date", DAY, "--input-by"]
    with pytest.raises(SystemExit):
        tool.main(args + ["USER", "--apply"])
    assert tool.main(args + ["codex_automation"]) == 2
    assert tool.main(["post", "--no-push", "--input-by", "USER", "--date", "2027-01-01"]) == 2
    assert "unverified" in capsys.readouterr().out


@pytest.mark.parametrize("case", ["missing", "manual", "late", "wrong_window", "recalculated", "source_failed"])
def test_previous_emotion_report_must_be_comparable_at_the_time(repo, case):
    reports = repo / "data/reports/emotion-leader"
    reports.mkdir()
    obj = dict(date=DAY, status="ok", generated_at=DAY+"T21:00:00+08:00",
               input_by="codex_automation", lookback_days=90)
    (reports/(DAY+".json")).write_text(json.dumps(obj))
    (reports/(DAY+".md")).write_text("confirmed")
    old = dict(obj, date=PRIOR, generated_at=PRIOR+"T21:00:00+08:00")
    if case == "manual":
        old["input_by"] = "USER"
    elif case == "late":
        old["generated_at"] = DAY+"T20:59:00+08:00"
    elif case == "wrong_window":
        old["lookback_days"] = 60
    elif case == "recalculated":
        old["historical_recalculation"] = True
    elif case == "source_failed":
        old["status"] = "source_failed"
    if case != "missing":
        (reports/(PRIOR+".json")).write_text(json.dumps(old))
    result = tool.inspect(repo, "emotion", DAY, "USER")
    assert result["status"] == "missing_data" and result["note"] == "无可比基线"
    obj["status"] = "source_failed"
    (reports/(DAY+".json")).write_text(json.dumps(obj))
    assert tool.inspect(repo, "emotion", DAY, "USER")["status"] == "source_failed"


@pytest.mark.parametrize("case", ["source", "manual", "wrong_day", "wrong_run", "retry"])
def test_failed_receipt_requires_canonical_identity_and_target(repo, case):
    folder = seal(repo, DAY, DAY, status="source_failed", input_by="USER" if case == "manual" else "automation-5",
                  run_kind="manual_retry" if case == "wrong_run" else "scheduled",
                  market_date_target=PRIOR if case == "wrong_day" else DAY)
    if case == "retry":
        seal(repo, PRIOR, PRIOR)
        retry = seal(repo, DAY+"/retry-212000", DAY, run_date=DAY, verified_at=DAY+"T21:20:00+08:00",
                     input_by="USER", run_kind="manual_retry", comparison_baseline_run=PRIOR,
                     comparison_baseline_market=PRIOR, candidates_added=0, candidates_removed=0)
        assert retry.parent == folder
    result = tool.inspect(repo, "wide", DAY, "USER")
    if case == "retry":
        assert result["status"] == "partial" and result["kind"] == "manual_retry"
        assert result["comparison"] == "ma30_v1"
    else:
        assert result["status"] == ("source_failed" if case == "source" else "unverified")


@pytest.mark.parametrize("case", ["identity", "market", "wrong_run_kind"])
def test_invalid_baseline_never_infers_no_change(repo, case):
    earlier = "2026-12-23"
    with sqlite3.connect(repo / "data/trade.db") as db:
        db.execute("INSERT INTO trade_calendar VALUES (?,'SSE',1)", (earlier,))
    db.close()
    market = earlier if case == "market" else PRIOR
    seal(repo, PRIOR, market, input_by="USER" if case == "identity" else "automation-5",
         run_kind="comparison_replay" if case == "wrong_run_kind" else "scheduled")
    seal(repo, DAY, DAY, comparison_baseline_run=PRIOR, comparison_baseline_market=market,
         candidates_removed=0, candidates_added=0)
    r = tool.inspect(repo, "wide", DAY, "USER")
    assert r["comparison"] == "unverified" and "added" not in r and "removed" not in r


def test_nonfinite_ratio_does_not_hide_other_issues(repo):
    env = {"date": DAY, "raw_data": {"date": DAY, "limit_up": {"error": "PRIVATE"},
           "low_price_effect": {"coverage": {"unique_quote_count": 4200, "valid_quote_ratio": float("nan")}}},
           "generated_at": DAY+"T20:10:45+08:00"}
    p = repo / "daily" / DAY / "post-market.yaml"
    p.parent.mkdir(parents=True)
    p.write_text(yaml.safe_dump(env))
    with sqlite3.connect(repo / "data/trade.db") as db:
        db.execute("INSERT INTO daily_market VALUES (?,?)", (DAY, json.dumps(env)))
    db.close()
    result = tool.inspect(repo, "post", DAY, "USER")
    assert result["low_price_ratio"] is None and result["attention"]["limit_up"] == "source_failed"
    assert result["nonfinite_blocks"] == 1 and "PRIVATE" not in json.dumps(result, allow_nan=False)
