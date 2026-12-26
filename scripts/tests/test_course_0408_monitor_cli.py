"""只在临时目录执行，无网络请求、业务写入或通知。"""

import json
import sqlite3
from unittest.mock import Mock

import pytest
from services.course_0408_monitor import DIRECTORY, billing, facts, observe
from services.shape_pilot import review
from tools import course_0408_monitor as cli

from .test_course_0408_monitor_astra import inputs
from .test_course_0408_monitor_facts import D, T, at
from .test_course_0408_monitor_sessions import baseline, setup_inputs


@pytest.fixture
def local(tmp_path, monkeypatch):
    plan, rows = inputs()
    plan.update(coverage={}, gaps=[], weak_packet=None)
    net = Mock(side_effect=AssertionError("禁止联网"))
    monkeypatch.setattr(review, "request", net)
    monkeypatch.setattr(cli, "REPORTS", tmp_path)
    monkeypatch.setattr(cli, "get_readonly_connection", lambda: sqlite3.connect(":memory:"))
    monkeypatch.setattr(cli, "now", lambda: at("09:43"))
    monkeypatch.setattr(
        facts,
        "calendar",
        lambda c, d: {"is_open": True, "previous": T if d == D else "2026-12-10", "history": ["2026-12-10"]},
    )
    monkeypatch.setattr(facts, "signal", lambda c, r, d: (dict(plan, date=d), {}))
    monkeypatch.setattr(observe, "auction_rows", lambda *a, **kw: (rows, {"status": "partial"}))
    return net


def cmd(args):
    return cli.main(args.split())


@pytest.mark.parametrize(
    "invalid",
    [
        "sample --astra",
        "replay --astra",
        "prepare --astra",
        "intraday --slot 09:42 --save --input-by USER",
        "replay --save --input-by launchd",
        "close --input-by USER --save --astra",
        "intraday --slot 09:52 --astra --input-by launchd --save",
        "prepare --save",
        "close --push",
        "sample --save --input-by USER",
        "sample --days 2",
    ],
)
def test_bad_combination_cannot_write_or_charge(tmp_path, local, invalid):
    with pytest.raises(SystemExit):
        cmd(invalid + " --date " + T)
    local.assert_not_called()
    assert not list(tmp_path.iterdir())


def test_preview_allows_inspection_without_writes(tmp_path, capsys, local):
    assert cmd("sample --date " + T) == 0
    result = json.loads(capsys.readouterr().out)
    assert result["stage"] == "sample" and result["status"] == "preview" and result["request_count"] == 4
    assert "input_sha256" in str(result) and "密码提示" not in str(result)
    assert not list(tmp_path.iterdir())
    local.assert_not_called()


def test_real_slot_without_api_and_escaped_local_only_dashboard(tmp_path, local, capsys, monkeypatch):
    setup_inputs(tmp_path, monkeypatch)
    baseline(tmp_path)
    assert cmd("intraday --slot 09:42 --date " + D + " --input-by launchd --save --no-push") == 2
    obj = json.loads(capsys.readouterr().out)
    assert obj["status"] == "partial" and obj["alerts"] == 3 and obj["slot"] == "09:42"
    page = (tmp_path / DIRECTORY / "index.html").read_text()
    assert "09:42" in page and "实采" in page and "本地提醒" in page and "http://" not in page
    assert "https://" not in page
    local.assert_not_called()


def test_non_open_or_past_never_triggers_billing(tmp_path, local, monkeypatch):
    monkeypatch.setattr(facts, "calendar", lambda c, d: {"is_open": False})
    assert cmd("close --date " + D + " --save --input-by launchd --astra") == 0
    assert not list(tmp_path.iterdir())
    local.assert_not_called()


def test_live_table_reports_partial_slots_separately_from_no_quotes(tmp_path, monkeypatch):
    from services.course_0408_monitor import display

    from .test_course_0408_monitor_sessions import run

    setup_inputs(tmp_path, monkeypatch)
    early = run(tmp_path, "09:42")
    follow = run(tmp_path, "09:52")
    early["proof"]["current"].update(valid=4674, original=5387, captured_at=at("09:42").isoformat())
    early["coverage"]["volume"].update(known=5, expected=233)
    follow["proof"]["current"].update(valid=None)
    for group in follow["coverage"].values():
        group.update(known=0, confirmed=0)
    page = display._live({"09:42": early, "09:52": follow})
    assert "4674/5387" in page and "5/233" in page and "均量线可判" in page
    assert "当前有效报价未核" in page and "未核不计入未满足" in page
    assert "09:42:06" in page and "0/5387" not in page


def test_failures_keep_market_facts_and_late_requests_do_not_charge(tmp_path, local, capsys, monkeypatch):
    setup_inputs(tmp_path, monkeypatch)
    call = Mock(side_effect=ValueError("private-remote-message"))
    monkeypatch.setattr(billing, "process", call)
    args = "intraday --slot 09:42 --date " + D + " --input-by launchd --save --astra --no-push"
    assert cmd(args) == 2
    obj = json.loads(capsys.readouterr().out)
    assert obj["astra"]["status"] == "source_failed" and "private-remote-message" not in str(obj)
    assert (tmp_path / DIRECTORY / "live" / D / "0942.json").is_file()
    monkeypatch.setattr(cli, "now", lambda: at("09:55"))
    assert cmd(args) == 2 and call.call_count == 1
    local.assert_not_called()


def test_html_encodes_candidate_fields(tmp_path, local, monkeypatch):
    plan, _ = inputs()
    plan["models"]["weak"][0]["name"] = "<script>IMPORTANT</script>"
    plan.update(coverage={}, gaps=[], weak_packet=None)
    monkeypatch.setattr(cli, "now", lambda: at("17:30", T))
    monkeypatch.setattr(facts, "signal", lambda *a: (plan, {}))
    assert cmd("prepare --date " + D + " --save --input-by USER --no-push") == 2
    page = (tmp_path / DIRECTORY / "index.html").read_text()
    assert "&lt;script&gt;" in page and "<script>IMPORTANT" not in page and "密码提示" not in page
    local.assert_not_called()


@pytest.mark.parametrize(
    "sub,shown",
    [
        ({"evaluated": 7, "expected": 7, "status": "complete"}, "7/7（已核）"),
        ({"evaluated": 2, "expected": 7, "status": "partial"}, "2/7（部分覆盖）"),
        ({"evaluated": 0, "expected": 7, "status": "source_failed"}, "0/7（来源未核）"),
        (None, "未计算（证据不足）"),
    ],
)
def test_subtype_coverage_separate_from_primary(tmp_path, local, monkeypatch, capsys, sub, shown):
    plan, _ = inputs()
    primary = {"evaluated": 6, "expected": 7, "status": "partial"}
    coverage = {"volume": primary}
    if sub:
        coverage["reexpand"] = sub
    plan.update(coverage=coverage, gaps=[], weak_packet=None)
    monkeypatch.setattr(cli, "now", lambda: at("17:30", T))
    monkeypatch.setattr(facts, "signal", lambda *a: (plan, {}))
    assert cmd("prepare --date " + D + " --save --input-by USER --no-push") == 2
    capsys.readouterr()
    path = tmp_path / DIRECTORY / "prepared" / D / "selection.json"
    original = path.read_bytes()
    assert cmd("summary") == 2
    saved = json.loads(capsys.readouterr().out)["prepared"]
    assert saved["coverage"] == coverage
    assert saved["counts"]["volume"] == len(plan["models"]["volume"])
    page = (tmp_path / DIRECTORY / "index.html").read_text()
    assert "6/7" in page and "缩量再放量子条件可核 " + shown in page
    assert path.read_bytes() == original
    local.assert_not_called()


def test_late_astra_cannot_block_local_close(tmp_path, local, monkeypatch, capsys):
    from services.course_0408_monitor import commands

    setup_inputs(tmp_path, monkeypatch)
    monkeypatch.setattr(cli, "now", lambda: at("23:56"))
    monkeypatch.setattr(commands.pilot, "now", cli.now)
    monkeypatch.setattr(commands, "replay", lambda *a, **kw: {"status": "complete"})
    monkeypatch.setattr(commands, "next_session", lambda *a: "2026-12-15")
    monkeypatch.setattr(commands, "prepare", lambda *a: {"status": "complete"})
    assert cmd("close --date " + D + " --input-by launchd --save --astra") == 2
    result = json.loads(capsys.readouterr().out)
    assert result["next"]["status"] == result["history"]["status"] == "complete"
    assert result["astra"]["status"] in ("skipped", "not_run")
    assert list((tmp_path / DIRECTORY / "close" / D).glob("*.json"))
    local.assert_not_called()


def test_close_to_next_preparation_and_idempotent_billing(tmp_path, local, monkeypatch, capsys):
    from datetime import date, timedelta

    from services.course_0408_monitor import commands, history, sessions
    from services.shape_pilot import pilot

    from .test_course_0408_monitor_astra import answer
    from .test_course_0408_monitor_facts import CODES
    from .test_shape_pilot_run import payload

    following = "2026-12-15"
    setup_inputs(tmp_path, monkeypatch)
    plan, _ = inputs()
    plan.update(coverage={}, gaps=[], weak_packet=None, date=D)
    sessions.track(None, tmp_path, D, "09:42", "launchd", True, lambda: at("09:43"))
    clock = lambda: at("22:55")
    days = [(date.fromisoformat(T) - timedelta(days=n)).isoformat() for n in range(19, -1, -1)]

    def signals(c, r, d):
        if d != D:
            raise ValueError("历史故意留缺")
        return plan, {
            code: {"trade_date": d, "close": 10.5, "open": 10.0, "adj_factor": 1, "pre_close": 10}
            for code in CODES
        }

    monkeypatch.setattr(facts, "signal", signals)
    monkeypatch.setattr(
        facts, "calendar", lambda c, d: {"is_open": True, "previous": D if d == following else T}
    )
    monkeypatch.setattr(history, "calendar", lambda c, d: {"is_open": True, "history": days})
    monkeypatch.setattr(commands, "next_session", lambda c, d: following)
    monkeypatch.setattr(cli, "now", clock)
    monkeypatch.setattr(pilot, "now", clock)
    monkeypatch.setattr(commands, "load_dotenv", lambda *a, **kw: None)
    monkeypatch.setenv("OPENAI_API_KEY", "simulated")
    _, tasks = billing.preview("close", plan, None, None)

    def respond(prompt, seconds):
        row, witness = next((r, expected) for r, _, p, expected in tasks if p == prompt)
        obj = payload()
        obj["output"][0]["content"][0]["text"] = json.dumps(answer(row["kind"], witness))
        return obj

    local.side_effect = respond
    args = "close --date " + D + " --save --input-by launchd --no-push --astra"
    for _ in range(2):
        assert cmd(args) == 2
        obj = json.loads(capsys.readouterr().out)
        assert obj["today"]["sampled"] == 1 and obj["next"]["observation_day"] == following
        assert obj["history"]["observed"] == 1 and obj["astra"]["status"] == "complete"
        assert set(obj["astra"]["reviews"]) == {"mainline", "string", "volume"}
        assert obj.get("local") and "simulated" not in str(obj)
        assert sessions.read_thresholds(tmp_path, following, D)["gates"]["weak"] == "样本不足"
    assert local.call_count == 3 and len(pilot.course_batches(tmp_path / "shape-pilot")) == 1
