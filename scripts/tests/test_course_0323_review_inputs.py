"""只使用六项原始收盘命中。复核证据缺口与初筛状态分开。"""

from copy import deepcopy
from datetime import date

import pytest
from services.course_0323 import long_rules, rules
from services.course_0323 import review_inputs as inp
from services.course_0323.weekly_rules import signal

from .test_course_0323_astra import days, months
from .test_course_0323_weekly_rules import daily

CODE = "600001.SH"


def chart():
    bars = days()
    for b, p in zip(bars[-7:], [10.5, 10.4, 10.3, 10.2, 10.1, 10, 10.5]):
        b["close"] = p
    for i, b in enumerate(bars):
        b.update(ts_code=CODE, adj_factor=1, pre_close=bars[i - 1]["close"], pct_chg=1)
    return bars


def base():
    wk = signal(daily())
    day = wk["weeks"][-1]["trade_date"]
    bar = months()
    for i, b in enumerate(bar):
        b["date"] = f"{2022 + (i + 11) // 12}-{1 + (i + 11) % 12:02d}-28"
    m = long_rules.monthly(bar)
    wave = chart()
    offset = date.fromisoformat(day) - date.fromisoformat(wave[-1]["trade_date"])
    for b in wave:
        b["trade_date"] = (date.fromisoformat(b["trade_date"]) + offset).isoformat()
    sample = rules.wave_signal(CODE, "测试", wave[-14:], [b["trade_date"] for b in wave[-14:]])
    info = {"code": CODE, "name": "测试<>&"}
    return {
        "date": day,
        "live": True,
        "days": [
            {
                "date": day,
                "wave": {
                    "scope": "frozen",
                    "status": "complete",
                    "changes": {"amount_above": {"hits": [CODE]}},
                    "items": {CODE: sample},
                    "review_bars": {CODE: wave},
                },
            }
        ],
        "weekly": {
            "date": day,
            "phase": "final",
            "end": day,
            "status": "partial",
            "summary": {"double": [CODE], "evaluated": 99},
            "stocks": [dict(**info, signal=wk)],
        },
        "monthly": {
            "date": day,
            "status": "complete",
            "through": bar[-1]["date"],
            "hits": [dict(**m, **info, history=bar)],
            "preview_hits": [{"code": "999999.SH"}],
        },
        "summary": {"weekly": 1, "wave": 1, "monthly": 1},
        "earnings": {"hits": [{"code": "400000.BJ"}]},
    }


def test_three_kinds_only_and_no_input_mutation():
    src = base()
    saved = deepcopy(src)
    plan, tasks = inp.preview(src)
    assert src == saved
    assert [row["kind"] for row in plan["rows"]] == ["weekly", "monthly", "wave"]
    assert all(r["status"] == "not_run" and "hold" not in r for r in plan["rows"])
    assert len(tasks) == 3 and plan["ready"] == 3 and plan["max_micro_usd"] > 0
    assert plan["groups"]["weekly"]["source_status"] == "partial"
    assert all(CODE not in prompt and "测试" not in prompt for _, _, prompt, _ in tasks)
    assert all("history" not in r and "series" not in r for r in plan["rows"])


def test_no_mid_period_or_legacy_promotions():
    src = base()
    src["weekly"]["phase"] = "preview"
    src["monthly"]["hits"] = []
    src["summary"]["monthly"] = 0
    src["days"][0]["wave"]["scope"] = "legacy"
    plan, tasks = inp.preview(src)
    assert not tasks and not plan["rows"]
    assert plan["groups"]["weekly"]["status"] == "preview"
    assert plan["groups"]["monthly"]["count"] == 0
    assert plan["groups"]["wave"]["count"] is None


def test_missing_inputs_are_isolated():
    src = base()
    src["monthly"]["hits"][0]["history"].pop()
    src["days"][0]["wave"].pop("review_bars")
    plan, tasks = inp.preview(src)
    assert len(tasks) == 1
    assert [r["status"] for r in plan["rows"]] == ["not_run", "missing_data", "missing_data"]
    assert plan["groups"]["monthly"]["ready"] == 0
    assert plan["groups"]["wave"]["count"] == 1


def test_bad_identity_or_revised_level_stops_only_one_scope():
    src = base()
    src["weekly"]["stocks"][0]["signal"]["far_high"] = 20
    src["monthly"]["hits"][0]["code"] = "injected"
    src["days"][0]["wave"]["items"][CODE]["amount_above"] = False
    plan, tasks = inp.preview(src)
    assert not tasks and plan["ready"] == 0
    assert plan["groups"]["weekly"]["count"] == 1
    assert plan["groups"]["monthly"]["count"] is None


@pytest.mark.parametrize("field", ["weekly", "monthly", "wave"])
def test_missing_group_never_reports_empty(field):
    src = base()
    (src["days"][0] if field == "wave" else src)[field] = {"status": "source_failed"}
    plan, tasks = inp.preview(src)
    assert len(tasks) == 2 and plan["groups"][field]["count"] is None


def test_capture_uses_same_raw_days_and_verified_qfq(monkeypatch, tmp_path):
    bars = chart()
    dates = [b["trade_date"] for b in bars]
    item = rules.wave_signal(CODE, "测试", bars[-14:], dates[-14:])
    part = {"items": {CODE: item}, "changes": {"amount_above": {"hits": [CODE]}}}
    receipts = {d: {"sha256": d} for d in dates[-14:]}
    monkeypatch.setattr(inp, "open_days", lambda *a: dates)
    monkeypatch.setattr(inp.ws, "_frame", lambda *a: ({CODE: bars}, {"sha256": "local"}))
    orig = deepcopy(bars)
    monkeypatch.setattr(inp.sources, "daily", lambda root, d: ({CODE: orig[dates.index(d)]}, receipts[d]))
    inp.capture(None, tmp_path, dates[-1], part, receipts)
    assert len(part["review_bars"][CODE]) == 60 and part["review_source"]["sha256"] == "local"
    bars[-1]["vol"] += 1
    inp.capture(None, tmp_path, dates[-1], part, receipts)
    assert not part["review_bars"]
