"""盘后策略只读回放。测试样本只含公开字段。"""

from __future__ import annotations

import json
import os
import sqlite3
from hashlib import sha256

import pytest
from backtest.data.point_in_time import Market, local
from backtest.registry import strategy
from backtest.service import Job

from .conftest import DAYS, A


def dated(path, data, at):
    path.parent.mkdir(parents=True, exist_ok=True)
    raw = (
        json.dumps(data, ensure_ascii=False) if isinstance(data, dict) else data
    ).encode()
    path.write_bytes(raw)
    os.utime(path, (at.timestamp(), at.timestamp()))
    return sha256(raw).hexdigest()


def proposal(root, *, mutate=None, ident="a" * 32):
    day = DAYS[2]
    folder = root / "data/reports/daily-leaders/runs" / day / ident
    item = {
        "code": "600000",
        "stock": "甲公司",
        "stock_code": "600000",
        "sector": "银行",
        "llm_role": "前排活跃",
        "llm_rank": 1,
    }
    response = {
        "甲公司|银行": {
            "rank": 1,
            "role": "前排活跃",
            "reason": "量价活跃",
            "risk_flags": [],
        }
    }
    at = local(day, "20:35")
    proposal = {
        "date": day,
        "run_id": ident,
        "input_by": "unit",
        "candidate_policy": {
            "history_context_only": True,
            "teacher_context_only": True,
            "backups_observation_only": True,
        },
        "teacher_comparison": {"note": "private raw"},
        "llm_status": {"ok": True},
        "top_leaders": [item],
        "backup_candidates": [],
        "readiness": {
            "status": "ready",
            "trade_date": day,
            "post_generated_at": day + "T20:00:00",
            "quote_count": 5000,
            "universe_count": 5020,
        },
        "llm_audit": {
            "input_date": day,
            "prompt_version": "daily-leaders-market-only-v3",
            "prompt": "private raw",
            "prompt_sha256": sha256(b"private raw").hexdigest(),
            "started_at": day + "T20:25:00+08:00",
            "completed_at": day + "T20:30:00+08:00",
            "response_text": json.dumps(response, ensure_ascii=False),
            "model": "test",
            "provider": "archived",
            "status": {"ok": True},
        },
    }
    from services.daily_leaders import llm, service

    item.pop("llm_role")
    item.pop("llm_rank")
    item.update(amount_yi=100, pct_chg=7, board_type="10cm")
    pool = service.prepare_llm_review_pool(service.attach_role_evidence([item], day))
    prompt = llm._build_prompt({"top_leaders": pool, "date": day})
    proposal["llm_audit"].update(
        prompt=prompt, prompt_sha256=sha256(prompt.encode()).hexdigest()
    )
    proposal["candidate_policy"]["evidence_version"] = 1
    reviewed = [dict(pool[0])]
    assert llm._apply_llm_judgement(reviewed[0], response["甲公司|银行"])
    selected, _ = service.select_confirmation_candidates(reviewed, llm_ok=True)
    proposal["candidate_audit"] = {
        "admitted_candidates": [item],
        "review_pool": pool,
        "reviewed_candidates": reviewed,
    }
    proposal["candidate_limit"] = {
        "max_candidates": 15,
        "original_count": 1,
        "final_count": 1,
        "backup_count": 0,
        "excluded_count": 0,
        "deduped_count": 1,
        "duplicate_trimmed_count": 0,
        "trimmed_count": 0,
        "review_pool_count": 1,
        "review_pool_trimmed_count": 0,
        "sector_role_trimmed_count": 0,
        "stock_duplicate_trimmed_count": 0,
    }
    proposal["top_leaders"] = service._without_internal_fields(selected)
    if mutate:
        mutate(proposal)
    files = {
        "proposal.json": dated(folder / "proposal.json", proposal, at),
        "proposal.md": dated(folder / "proposal.md", "test", at),
    }
    dated(
        folder / "receipt.json",
        {
            "run_id": ident,
            "date": day,
            "created_at": at.isoformat(),
            "input_by": "unit",
            "sha256": files,
        },
        at,
    )
    return folder


def test_post_time_and_default_all_without_ai_reexecution(source, monkeypatch):
    import subprocess

    proposal(source)
    monkeypatch.setattr(subprocess, "run", lambda *_a, **_kw: pytest.fail("禁止重评"))
    with Market(source, DAYS[0], DAYS[-1]) as m:
        b = strategy("daily-leaders").replay(m)
        assert len(b.signals) == 1, (b.batches, m.gaps)
        s = b.signals[0]
        assert s.available_at == local(DAYS[2], "21:00") > local(DAYS[2], "20:35")
        assert s.rank == 1 and s.code == A and s.price == 10
        assert s.origin == "archived_proposal"
        assert s.status == "complete" and s.observed is None
        assert "private raw" not in repr(b)
    args = {
        "start": DAYS[0],
        "end": DAYS[-1],
        "strategies": ["board-break", "daily-leaders"],
    }
    assert Job(**args).params.cohort == "all"
    with pytest.raises(ValueError):
        Job(**args, params={"cohort": "pk"})
    with pytest.raises(ValueError):
        Job(**args, engine="rqalpha", params={"entry": "minute"})


@pytest.mark.parametrize(
    "bad",
    [
        "hash",
        "date",
        "response",
        "clock",
        "duplicate",
        "failed",
        "demoted",
        "insufficient",
        "too_early",
        "audit",
        "coverage",
        "excluded",
        "capacity",
        "incomplete",
    ],
)
def test_daily_leaders_proposal_integrity(source, bad):
    def corrupt(d):
        if bad == "demoted":
            d["top_leaders"][0]["review_status"] = "备选"
        if bad == "insufficient":
            d["readiness"]["quote_count"] = 4000
        if bad == "too_early":
            d["readiness"]["post_generated_at"] = DAYS[2] + "T15:59:59"
        if bad == "audit":
            d["candidate_audit"]["admitted_candidates"][0]["stock_code"] = "600001"
        if bad == "coverage":
            d["candidate_limit"]["final_count"] = 2
        if bad in ("excluded", "capacity"):
            role = "剔除" if bad == "excluded" else "容量领先"
            a = d["llm_audit"]
            result = json.loads(a["response_text"])
            result["甲公司|银行"]["role"] = role
            a["response_text"] = json.dumps(result)
            for r in (
                d["top_leaders"][0],
                d["candidate_audit"]["reviewed_candidates"][0],
            ):
                r["llm_role"] = role
            d["top_leaders"][0].update(leader_role=role, attribute_type=role)
        if bad == "incomplete":
            d["llm_audit"]["response_text"] = (
                '{"甲公司|银行":{"rank":1,"role":"前排活跃"},"其它|多余":{}}'
            )
        if bad == "date":
            d["readiness"]["trade_date"] = DAYS[-1]
        if bad == "response":
            d["top_leaders"][0]["llm_rank"] = 2
        if bad == "clock":
            d["llm_audit"]["completed_at"] = DAYS[3] + "T20:35:00+08:00"
        if bad == "failed":
            d["llm_status"] = {"ok": False}

    folder = proposal(source, mutate=corrupt)
    if bad == "hash":
        (folder / "proposal.md").write_bytes(b"bad")
    if bad == "duplicate":
        proposal(source, ident="b" * 32)
    with Market(source, DAYS[0], DAYS[-1]) as m:
        b = strategy("daily-leaders").replay(m)
        assert not b.signals and b.batches and not b.batches[0]["verified"]


@pytest.mark.parametrize(
    ("case", "expected"),
    [
        ("front", 1),
        ("other_three", 0),
        ("zero", 0),
        ("mismatch", None),
        ("duplicate", None),
        ("unknown_height", None),
        ("unverified_second", None),
        ("unverified_third", None),
        ("conflicting_legacy", None),
        ("missing_price", 1),
        ("source_failed", None),
        ("partial", None),
        ("wrong_date", None),
        ("late", None),
    ],
)
def test_two_to_three_uses_next_open_close_and_same_codes(source, case, expected):
    from backtest.scorecard.build import _score_day

    # 周五的原名单只有 A。周一的另一只三板和 A 的正收益都不能代替晋级。
    before, after = DAYS[1:3]
    selected = [
        {
            "strategy": "emotion-leader",
            "stage": "post-emotion",
            "code": A,
            "returns": {"1": 0.10, "3": None, "5": None},
        }
    ]
    other = {"code": "600003.SH", "name": "其他", "limit_times": 3}
    item = {"code": A, "name": "示例", "limit_times": 3}
    rows = [other, item]
    block = {"_source": "tushare:limit_list_d", "stocks": rows}
    if case == "other_three":
        rows.pop()
    elif case == "zero":
        rows.clear()
    elif case == "mismatch":
        item["limit_times"] = 4
    elif case == "duplicate":
        rows.append(item)
    elif case == "unknown_height":
        del item["limit_times"]
    elif case == "unverified_third":
        item["limit_times_verified"] = False
    elif case == "conflicting_legacy":
        item["limit_stat"] = "1/1"
    elif case == "missing_price":
        selected[0]["returns"]["1"] = None
    elif case == "source_failed":
        block["status"] = "source_failed"
    elif case == "partial":
        block["_status"] = "partial"
    elif case == "wrong_date":
        block["trade_date"] = before
    block["count"] = len(rows)
    base = {
        "_source": "tushare:limit_list_d",
        "stocks": [
            {
                "code": A,
                "name": "示例",
                "limit_times": 2,
                "limit_times_verified": case != "unverified_second",
            }
        ],
        "count": 1,
    }
    with sqlite3.connect(source / "data/trade.db") as db:
        for day, section in ((before, base), (after, block)):
            raw = json.loads(
                db.execute(
                    "SELECT raw_data FROM daily_market WHERE date=?", (day,)
                ).fetchone()[0]
            )
            raw["raw_data"]["limit_up"] = section
            db.execute(
                "UPDATE daily_market SET raw_data=? WHERE date=?",
                (json.dumps(raw), day),
            )
    asof = local(after, "19:00" if case == "late" else "23:20")
    with Market(source, before, after) as m:
        meta = {"day": before, "n": 1}
        h = _score_day(m, meta, selected, asof)["horizons"]
        assert h["1"]["promoted_to_three"] == expected
        assert h["1"]["end"] == after
        assert h["1"]["wins"] == (None if case == "missing_price" else 1)
        assert "promoted_to_three" not in h["3"]
        assert (f"two_to_three:{after}" in m.gaps) == (expected is None)
        if expected is not None:
            assert f"sqlite:daily_market:limit_up:{after}" in m.inputs
        selected[0].update(strategy="trend-leader", stage="post-trend")
        assert (
            "promoted_to_three"
            not in _score_day(m, meta, selected, asof)["horizons"]["1"]
        )


def test_emotion_checks_contemporaneous_limit_chain_and_last_write(source):
    day = DAYS[1]
    r = {
        "code": A,
        "name": "示例",
        "candidate_date": day,
        "launch_date": DAYS[0],
        "last_limit_up_date": day,
        "launch_method": "limit_chain",
        "max_height": 2,
    }
    doc = {
        "date": day,
        "definition": "非ST二连板自动发现；三板或当日连板高度前二自动晋级；复盘第5步人工核心合并",
        "generated_at": day + "T20:45:00+08:00",
        "new_candidates": [r],
        "missing_dates": [DAYS[0]],
        "source_errors": [],
        "current_height": {"as_of": day},
        "status": "partial",
    }
    with sqlite3.connect(source / "data/trade.db") as db:
        raw = json.loads(
            db.execute(
                "select raw_data from daily_market where date=?", (day,)
            ).fetchone()[0]
        )
        raw["raw_data"]["limit_up"] = {
            "_source": "tushare:limit_list_d",
            "count": 3,
            "stocks": [
                {"code": A, "name": "示例", "limit_times": 2},
                {"code": "600003.SH", "name": "前排甲", "limit_times": 3},
                {"code": "600004.SH", "name": "前排乙", "limit_times": 4},
            ],
        }
        db.execute(
            "UPDATE daily_market SET raw_data=? WHERE date=?", (json.dumps(raw), day)
        )
    folder = source / "data/reports/emotion-leader"
    at = local(day, "21:11")
    dated(folder / (day + ".md"), "- 新增二连板候选：示例", at)
    path = folder / (day + ".json")
    dated(path, doc, at)
    with Market(source, DAYS[0], DAYS[-1]) as m:
        b = strategy("emotion-leader").replay(m)
        assert len(b.signals) == 1, (b.batches, m.gaps)
        assert b.signals[0].status == "partial" and b.signals[0].available_at == at
    dated(path, doc, local(DAYS[2], "08:45"))
    with Market(source, DAYS[0], DAYS[-1]) as m:
        assert not strategy("emotion-leader").replay(m).signals
    # 生产会给既有自动候选附加人工状态，但不会据此把该候选晋级。
    r.update(manual_confirmed=True, manual_last_seen_date=day)
    dated(path, doc, at)
    with Market(source, DAYS[0], DAYS[-1]) as m:
        assert len(strategy("emotion-leader").replay(m).signals) == 1
    r["manual_last_seen_date"] = DAYS[2]
    dated(path, doc, at)
    with Market(source, DAYS[0], DAYS[-1]) as m:
        assert not strategy("emotion-leader").replay(m).signals
    del r["manual_last_seen_date"]
    del r["manual_confirmed"]
    r["max_height"] = 4
    dated(path, doc, at)
    with Market(source, DAYS[0], DAYS[-1]) as m:
        assert not strategy("emotion-leader").replay(m).signals
    r["max_height"] = 2
    for key, val in (
        ("promoted_date", day),
        ("manual_confirmed", True),
        ("manual_last_seen_date", DAYS[2]),
    ):
        r[key] = val
        dated(path, doc, at)
        with Market(source, DAYS[0], DAYS[-1]) as m:
            assert not strategy("emotion-leader").replay(m).signals
        del r[key]
    with sqlite3.connect(source / "data/trade.db") as db:
        block = raw["raw_data"]["limit_up"]
        block["count"] = 1
        block["stocks"] = block["stocks"][:1]
        db.execute(
            "UPDATE daily_market SET raw_data=? WHERE date=?", (json.dumps(raw), day)
        )
    dated(path, doc, at)
    with Market(source, DAYS[0], DAYS[-1]) as m:
        assert not strategy("emotion-leader").replay(m).signals


def test_trend_only_dated_launch_not_pool_or_tracking(source):
    from services.trend_leader.observations import LABELS
    from services.trend_leader.review_evidence import SCHEMA

    day = DAYS[2]
    row = {
        "code": "600000",
        "name": "示例",
        "trade_date": day,
        "state": "launched",
        "label": LABELS["launched"],
        "status": "partial",
        "launch_date": day,
        "sector_support": {
            "trade_date": day,
            "status": "missing_data",
            "supported": None,
        },
    }
    other = {
        **row,
        "code": "000001",
        "state": "tracking",
        "launch_date": DAYS[1],
        "label": LABELS["tracking"],
    }
    folder = source / "data/reports/trend-leader"
    at = local(day, "21:22")
    h = dated(folder / (day + ".md"), "dated report", at)
    doc = {
        "schema": SCHEMA,
        "trade_date": day,
        "generated_at": day + "T21:21:00+08:00",
        "report_sha256": h,
        "observations": [row, other],
        "cards": [],
        "source_gaps": [],
        "status": "partial",
        "coverage": {
            "eligible": 2,
            "collected": 0,
            "not_collected": ["600000", "000001"],
        },
    }
    dated(folder / (day + ".review.json"), doc, at)
    with Market(source, DAYS[0], DAYS[-1]) as m:
        b = strategy("trend-leader").replay(m)
        assert len(b.signals) == 1 and len(b.population) == 2, (b.batches, m.gaps)
        assert b.signals[0].code == A and b.signals[0].status == "partial"
    dated(folder / (day + ".md"), "replaced", at)
    with Market(source, DAYS[0], DAYS[-1]) as m:
        assert not strategy("trend-leader").replay(m).signals


def test_later_replay_never_shadows_daily_proposal(source):
    from backtest.reports.coverage import describe

    proposal(source)
    day = DAYS[2]
    job = Job(start=day, end=day, strategies=("daily-leaders",))
    other = proposal(source, mutate=lambda r: r.pop("readiness"), ident="b" * 32)
    rec = other / "receipt.json"
    at = local(DAYS[3], "21:20")
    dated(rec, {**json.loads(rec.read_bytes()), "created_at": at.isoformat()}, at)
    with Market(source, day, day) as m:
        b = strategy("daily-leaders").replay(m)
        assert len(b.signals) == 1 and b.signals[0].code == A
        assert len(b.batches) == 2 and b.batches[1]["outside_session"]
        assert describe(m, b, job)["by_slot"][0]["state"] == "complete"


def test_blocked_proposal_is_a_verified_failure_not_missing(source):
    from backtest.service import inspect

    day = DAYS[2]
    path = source / "data/reports/daily-leaders/readiness" / (day + ".json")
    at = local(day, "23:00")
    rec = {
        "date": day,
        "state": "blocked",
        "stopped_at": at.isoformat(),
        "input_by": "launchd",
        "source": "sector_concept",
        "reason": "日期或目录覆盖未通过",
        "attempts": 24,
    }
    dated(path, rec, at)
    job = Job(start=day, end=day, strategies=("daily-leaders",))
    got = inspect(source, job)
    assert got["status"] == "source_failed" and got["unarchived"] == 0
    assert got["batches_detail"][0]["attempts"] == 24
    assert "sector_concept" in got["batches_detail"][0]["reason"]
    at = local(DAYS[3], "09:55")
    dated(path, {**rec, "stopped_at": at.isoformat()}, at)
    assert inspect(source, job)["status"] == "missing_data"
