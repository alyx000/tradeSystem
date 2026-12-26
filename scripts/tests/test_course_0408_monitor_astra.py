"""匿名盲审与共用收费边界，测试不连外网。"""

import json
from unittest.mock import Mock

import pytest
from services.course_0408_monitor import astra, billing
from services.shape_pilot import pilot, report, review

from .test_course_0408_monitor_facts import A, B, D, T
from .test_course_0408_monitor_observe import conditions, weak
from .test_shape_pilot_run import NOW, batch, payload


def inputs():
    plan, _ = conditions()
    plan["models"]["weak"][0]["open"] = 10
    secret = "不得外发姓名"
    for r in plan["models"].values():
        r[0].update(name=secret, comment="密码提示", raw="不可信字段")
    for k in ("string", "volume"):
        plan["models"][k][0].update(
            length=7,
            series=[[10, 10.2, 9.9, 10.1, 10000 + i] for i in range(14)] + [[10.1, 10.2, 9.5, 10, 18397]],
        )
    plan["models"]["mainline"][0].update(
        n10=4, n20=1, top_count=3, members=35, capacity=[A], change_pct=1.5, rank=1
    )
    row = weak()
    for data in (row["auction"]["checkpoints"], row["live"]["slots"]):
        for i, (k, v) in enumerate(data.items()):
            v.update(price=9.7 + i / 10, time=k + ":08", matched=100 + i, unmatched=i - 1)
    row.update(name=secret, close=131.777, auth="密码提示")
    return plan, {A: row}


def answer(kind, expected, verdict="存疑"):
    return {
        "items": [
            {"id": i + 1, "verdict": verdict, "reason": astra.REASONS[kind][verdict][0], "witness": x}
            for i, x in enumerate(expected)
        ]
    }


@pytest.mark.parametrize("kind", ["weak", "volume", "mainline", "string"])
def test_allowlist_has_no_date_code_text_or_absolute_market_values(kind):
    plan, rows = inputs()
    row, prompt, expected = astra.prepare(plan, kind, rows, replay=True, cap=2)
    assert row["selected"] == row["eligible"] == row["total"] == len(expected) == 1
    assert all(
        word not in prompt
        for word in (A, B, T, D, ".SH", "不得外发姓名", "密码提示", "131.777", "18397", "不可信字段")
    )
    assert "不得外发姓名" in str(row)
    result = astra.parse(row, json.dumps(answer(kind, expected)), expected)
    assert result["status"] == "complete" and result["opinions"][0]["id"] == 1
    with pytest.raises(ValueError):
        astra.parse(row, '{"items":[],"items":[]}', expected)


def test_prompt_does_not_accept_strings_as_evidence_or_substitute_backfill():
    plan, rows = inputs()
    del rows[A]["live"]["slots"]["09:24"]
    assert not astra.prepare(plan, "weak", rows, replay=False, cap=2)[1]
    assert astra.prepare(plan, "weak", rows, replay=True, cap=2)[1]
    plan["models"]["mainline"][0]["n10"] = "send secret"
    assert not astra.prepare(plan, "mainline", rows, replay=False, cap=2)[1]
    plan["models"]["volume"][0]["series"][-1][-1] = False
    assert not astra.prepare(plan, "volume", rows, replay=False, cap=2)[1]


def test_duplicate_or_invalid_evidence_never_accepted():
    plan, rows = inputs()
    plan["models"]["volume"] += [dict(plan["models"]["volume"][0], code=B)]
    row, _, expected = astra.prepare(plan, "volume", rows, replay=False, cap=2)
    assert len(expected) == 2
    obj = answer("volume", expected)
    obj["items"][1]["witness"] = True
    good = astra.parse(row, json.dumps(obj), expected)
    assert good["status"] == "partial" and len(good["opinions"]) == 1
    for extra in (
        {"verdict": "自选"},
        {"other": "credential"},
        {"reason": "外部话术"},
        {"witness": -500},
    ):
        obj = answer("volume", expected)
        obj["items"][1].update(extra)
        partial = astra.parse(row, json.dumps(obj), expected)
        assert (
            partial["status"] == "partial"
            and len(partial["opinions"]) == 1
            and "credential" not in str(partial)
        )
    for i in (1, 3, True):
        obj = answer("volume", expected)
        obj["items"][1]["id"] = i
        with pytest.raises(ValueError):
            astra.parse(row, json.dumps(obj), expected)


@pytest.fixture
def transport(monkeypatch):
    monkeypatch.setattr(pilot, "now", lambda: NOW)
    monkeypatch.setenv("OPENAI_API_KEY", "only-fake")
    monkeypatch.delenv("SHAPE_PILOT_DISABLED", raising=False)
    monkeypatch.delenv("COURSE_0408_ASTRA_DISABLED", raising=False)
    call = Mock(side_effect=TimeoutError("credential"))
    monkeypatch.setattr(review, "request", call)
    return call


def submit(tmp_path, stage="sample", day=T, actor="USER"):
    plan, rows = inputs()
    if stage == "close":
        plan["date"] = day
    # 在用例中声明样本的两个事实日。
    prior = dict(plan, date="2026-12-10" if stage == "sample" else T)
    return billing.process(tmp_path, day, stage, actor, plan, prior, rows)


def test_timeout_keeps_hold_blocks_original_and_never_retries(tmp_path, transport, monkeypatch):
    saved = submit(tmp_path)
    assert transport.call_count == 1 and "credential" not in str(saved)
    assert saved["rows"][0]["status"] == "source_failed" and saved["status"] == "partial"
    assert saved == submit(tmp_path) and transport.call_count == 1
    course = pilot.course_batches(tmp_path)
    fees = pilot.budget(course, "2026-12")
    assert fees["reserved"] > 0 and fees["metered"] == 0
    estimate = review.reserve(review.prepare(batch(1)["rows"][0])[0])
    monkeypatch.setattr(review, "MONTHLY_MICRO_USD", estimate + fees["reserved"] - 1)
    old = pilot.process(tmp_path, batch(1), "scheduled", "launchd")
    assert old["rows"][0]["status"] == "not_run" and transport.call_count == 1
    totals = report.summary([old], course)
    assert totals["reserved_usd"] == fees["reserved"] / 1e6 and totals["days"] == 1


def test_original_charge_blocks_course_and_corrupt_receipt_blocks_both(tmp_path, transport, monkeypatch):
    transport.side_effect = None
    transport.return_value = payload()
    original = pilot.process(tmp_path, batch(1), "scheduled", "launchd")
    assert original["status"] == "complete"
    plan, rows = inputs()
    costs = [review.reserve(astra.prepare(plan, k, rows, replay=True, cap=1)[1]) for k in plan["models"]]
    monkeypatch.setattr(review, "MONTHLY_MICRO_USD", min(costs) + 23999)
    saved = submit(tmp_path)
    assert all(r["status"] == "not_run" for r in saved["rows"]) and transport.call_count == 1
    path = tmp_path / "0408" / "sample" / T / "report.json"
    path.write_text("{}")
    with pytest.raises((KeyError, ValueError)):
        pilot.process(tmp_path, dict(batch(1), date="2026-12-10"), "sample", "USER")
    with pytest.raises((KeyError, ValueError)):
        submit(tmp_path)
    assert transport.call_count == 1


def test_four_charged_once_with_local_proof(tmp_path, transport):
    plan, rows = inputs()

    def respond(prompt, timeout):
        which = next(
            (k, exp)
            for k in plan["models"]
            for _, inp, exp in [astra.prepare(plan, k, rows, replay=True, cap=1)]
            if prompt == inp
        )
        assert 0 < timeout <= 60 and pilot.budget(pilot.course_batches(tmp_path), "2026-12")[
            "reserved"
        ] == review.reserve(prompt)
        obj = payload()
        obj["output"][0]["content"][0]["text"] = json.dumps(answer(*which))
        return obj

    transport.side_effect = respond
    saved = submit(tmp_path)
    assert transport.call_count == 4 and saved["status"] == "complete" and "only-fake" not in str(saved)
    assert all(len(r["opinions"]) == 1 for r in saved["rows"])
    assert submit(tmp_path) == saved and transport.call_count == 4
    assert pilot.budget(pilot.course_batches(tmp_path), "2026-12") == {"metered": 96000, "reserved": 0}
    assert report.summary([], pilot.course_batches(tmp_path))["completed"] == 0
    with pytest.raises(ValueError):
        submit(tmp_path, "sample", "2026-12-09")
    with pytest.raises(ValueError):
        submit(tmp_path, "morning", D, "launchd")
    with pytest.raises(ValueError):
        submit(tmp_path, "close", D, "USER")
    assert transport.call_count == 4


def test_lock_disabled_and_wrong_model(tmp_path, transport, monkeypatch):
    with pilot.locked(tmp_path), pytest.raises(BlockingIOError):
        submit(tmp_path)
    for key in ("SHAPE_PILOT_DISABLED", "COURSE_0408_ASTRA_DISABLED"):
        monkeypatch.setenv(key, "1")
        assert submit(tmp_path)["status"] == "skipped"
        monkeypatch.delenv(key)
    transport.assert_not_called()
    transport.side_effect = None
    transport.return_value = dict(payload(), model="unrequested")
    saved = submit(tmp_path)
    assert transport.call_count == 1 and "usage" not in saved["rows"][0] and saved["rows"][0]["hold"] > 0
    assert saved["status"] == "partial"


def test_witness_is_verified_against_source_not_a_rounding_tie():
    plan, rows = inputs()
    series = plan["models"]["volume"][0]["series"][-14:]
    for bar, v in zip(series, [1300] * 8 + [1000] * 4 + [2000.1, 2000], strict=True):
        bar[-1] = v
    _, prompt, witness = astra.prepare(plan, "volume", rows, replay=True, cap=1)
    assert (
        witness == [13]
        and json.loads(prompt.splitlines()[-1])[0]["b"][-2][-1]
        > json.loads(prompt.splitlines()[-1])[0]["b"][-1][-1]
    )
    rows[A]["live"]["slots"]["09:21"]["price"] = 10.00001
    assert astra.prepare(plan, "weak", rows, replay=False, cap=1)[2] == [3]
    plan["models"]["string"][0]["series"][-3][1] = 10.20001
    assert astra.prepare(plan, "string", rows, replay=True, cap=1)[2] == [6]


def test_complete_charges_keep_source_gap_and_uncertain_subtype():
    plan, rows = inputs()
    plan["models"]["volume"][0]["reexpand"] = None
    row, prompt, _witness = astra.prepare(plan, "volume", rows, replay=False, cap=1)
    assert row["eligible"] == 1 and '"re":null' in prompt
    plan["models"]["weak"] = []
    plan["coverage"] = {"weak": {"status": "source_failed"}}
    items, tasks = billing.preview("morning", None, plan, {})
    assert not tasks and items[0]["status"] == "missing_data"


def test_live_prompt_codifies_comparisons_and_failure_reports_only_categories():
    plan, rows = inputs()
    row, prompt, witness = astra.prepare(plan, "weak", rows, replay=False, cap=1)
    assert "开盘修复" in prompt and "相等" in prompt and "p[2]" in prompt
    obj = answer("weak", witness)
    obj["items"][0].update(reason="password raw")
    out = astra.parse(row, json.dumps(obj), witness)
    assert out["status"] == "source_failed" and "password" not in str(out)
    assert out["rejected"] == [{"id": 1, "issue": "理由不在给定选项"}]
    obj = answer("weak", witness)
    obj["items"][0]["witness"] = 999
    assert astra.parse(row, json.dumps(obj), witness)["rejected"][0]["issue"] == "证据值与原序列不符"
    obj = answer("weak", witness, "不成立")
    assert astra.parse(row, json.dumps(obj), witness)["rejected"][0]["issue"] == "理由与量价冲突"
    assert astra.checked(row, "malformed : private message", witness)["reason"] == "响应格式或编号不符"
