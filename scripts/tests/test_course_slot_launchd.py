"""课程四个时点共用正式 CLI。测试全部隔离，不请求行情、模型或真实送达。"""
import json
from datetime import datetime
from unittest.mock import Mock

import pytest
import requests

from automations import course_models_daily as job
from services import course_model_delivery as delivery

DAY = "2026-12-25"
KEY = "com.alyx.tradesystem.course-models"


def args(slot):
    return ["--slot", slot, "--save", "--input-by", "launchd", "--push"]


@pytest.fixture
def isolated(monkeypatch, tmp_path):
    monkeypatch.setattr(job, "ROOT", tmp_path / "scheduled")
    monkeypatch.setattr(job, "load_dotenv", lambda *a: None)
    monkeypatch.setattr(job, "_init_tushare_provider", Mock(return_value=object()))
    monkeypatch.setattr(job, "_init_sina_provider", Mock())
    monkeypatch.setattr(job.scanner, "load_verified_calendar_map", lambda *a: {DAY: True})
    monkeypatch.setattr(job.shape_review, "network_settings", lambda: {})
    monkeypatch.setattr(job.shape_review, "review_batch", Mock())
    monkeypatch.setattr(job, "render", lambda *a, **kw: ("测试", "模拟报告"))
    monkeypatch.setattr(job, "combinations", lambda *a: {})
    monkeypatch.setattr(job, "_run_yin_break_tracker", Mock(return_value={"status": "complete"}))
    monkeypatch.setattr(job.course_0811, "run", Mock(return_value={"status": "complete"}))
    monkeypatch.setattr(job.course_0823, "run", Mock(return_value={"status": "complete"}))
    monkeypatch.setattr(job, "scan", Mock(return_value=(
        {"yin-break": {"status": "partial"}}, None,
    )))
    monkeypatch.setenv("TRADE_SLOT_SERVICE", KEY)
    monkeypatch.setenv("TRADE_SLOT_DAY", DAY)
    monkeypatch.setenv("DINGTALK_WEBHOOK_TOKEN", "test")
    monkeypatch.setenv("DINGTALK_WEBHOOK_SECRET", "test")
    post = Mock(return_value=Mock(status_code=200, json=lambda: {"errcode": 0}))
    monkeypatch.setattr(requests.Session, "post", post)

    def at(slot, day=DAY):
        now = datetime.fromisoformat(f"{day}T{slot[:2]}:{slot[2:]}:10+08:00")
        monkeypatch.setenv("TRADE_SLOT_KEY", slot)
        monkeypatch.setattr(job, "shanghai_now", lambda: now)
        monkeypatch.setattr(delivery, "shanghai_now", lambda: now)
    return at, post


@pytest.mark.parametrize("slot", job.SLOTS)
def test_launchd_handoff_and_receipt(isolated, slot):
    at, post = isolated
    at(slot)
    assert job.main(args(slot)) == 2  # 部分数据与送达分列
    folder = job.ROOT / "runs" / DAY / slot
    scan = json.loads((folder / "scan.json").read_text())
    receipt = json.loads((folder / "receipt.json").read_text())
    assert scan["input_by"] == receipt["input_by"] == "launchd"
    assert scan["status"] == "partial" and receipt["status"] == "sent"
    assert job.confirmed({**scan, "delivery": receipt}, slot)
    assert job.scan.call_args.args[-1] == "launchd"
    assert job.course_0823.run.call_count == int(slot != "1450")
    assert job.course_0811.run.call_count == job._run_yin_break_tracker.call_count == int(slot == "2015")
    assert job.shape_review.review_batch.call_count == int(slot != "1450")
    if slot == "2015":
        assert job._run_yin_break_tracker.call_args.args[4] == "launchd"
        assert job.course_0811.run.call_args.kwargs["actor"] == "launchd"
    assert job.main(args(slot)) == 0  # 已核实旧回执，只返回 already_attempted
    assert post.call_count == job.scan.call_count == 1
    stale = dict(receipt, attempted_at="2026-12-24T20:15:01+08:00")
    (folder / "receipt.json").write_text(json.dumps(stale))
    assert not job.confirmed({**scan, "delivery": stale}, slot)
    (folder / "receipt.json").write_text(json.dumps(receipt))
    (folder / "card.md").write_text("已变更")
    assert not job.confirmed({**scan, "delivery": receipt}, slot)


@pytest.mark.parametrize("field,wrong", [
    ("TRADE_SLOT_DAY", "2026-12-24"), ("TRADE_SLOT_KEY", "1400"),
    ("TRADE_SLOT_SERVICE", KEY + "-other"), ("TRADE_SLOT_SERVICE", ""),
])
def test_wrong_service_or_day(monkeypatch, isolated, field, wrong):
    at, post = isolated
    at("0935")
    monkeypatch.setenv(field, wrong)
    with pytest.raises(SystemExit):
        job.main(args("0935"))
    job._init_tushare_provider.assert_not_called()
    post.assert_not_called()


@pytest.mark.parametrize("actor", ["USER", "codex_automation"])
def test_old_job_cannot_send(isolated, actor):
    at, post = isolated
    at("1400")
    with pytest.raises(SystemExit):
        job.main(["--slot", "1400", "--save", "--input-by", actor, "--push"])
    post.assert_not_called()


def test_late_and_closed_do_not_send(monkeypatch, isolated):
    at, post = isolated
    at("0936")
    monkeypatch.setenv("TRADE_SLOT_KEY", "0935")
    assert job.main(args("0935")) == 2
    job._init_tushare_provider.assert_not_called()
    at("0935")
    monkeypatch.setattr(job.scanner, "load_verified_calendar_map", lambda *a: {DAY: False})
    assert job.main(args("0935")) == 0
    monkeypatch.setattr(job.scanner, "load_verified_calendar_map", lambda *a: {})
    assert job.main(args("0935")) == 2
    job.scan.assert_not_called()
    post.assert_not_called()


@pytest.mark.parametrize("fault", ["timeout", "boolean", "platform"])
def test_unknown_is_not_retried(isolated, fault):
    at, post = isolated
    at("1450")
    if fault == "timeout":
        post.side_effect = requests.Timeout("test")
    else:
        post.return_value.json = lambda: {"errcode": False if fault == "boolean" else 123}
    assert job.main(args("1450")) == 2
    assert job.main(args("1450")) == 2
    assert post.call_count == 1
    folder = job.ROOT / "runs" / DAY / "1450"
    receipt = json.loads((folder / "receipt.json").read_text())
    assert receipt["status"] in ("failed", "unknown")


def test_parent_does_not_cross_versions(monkeypatch):
    source = {"status": "complete", "hits": [], "summary": {"hit_count": 0},
              "params": dict(job.PARENT_PARAMS)}
    monkeypatch.setattr(job.scanner, "load_archived_course_model_report",
                        lambda *a, **kw: {"report": source, "input_by": "codex_automation"})
    assert job.load_parent(DAY)["report"] == source
    source["params"].pop("dif_lookback")
    with pytest.raises(ValueError):
        job.load_parent(DAY)


def test_retired_actor_cannot_start_even_without_push(isolated):
    at, post = isolated
    at("2015")
    with pytest.raises(SystemExit):
        job.main(["--slot", "2015", "--save", "--input-by", "codex_automation", "--no-push"])
    job._init_tushare_provider.assert_not_called()
    post.assert_not_called()
