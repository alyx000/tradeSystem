import pandas as pd
import pytest
from tools.volume_buildup import stage_c as c

DAYS = [f"2026-12-{n:02}" for n in range(1, 10)]
A, B, C, D, E = [f"60000{i}.SH" for i in range(5)]


def sample():
    scans = {}
    for d in DAYS[-5:]:
        hits = {}
        if d in DAYS[-4:-2]:
            for code in (A, B, C, D):
                hits[code] = {
                    "code": code,
                    "date": d,
                    "name": code[:6],
                    "limit_date": DAYS[0],
                    "close": 10,
                    "pullback_bars": 3,
                    "volume_ratio": 3.2,
                    "today_ratio": 0.45,
                }
        if d == DAYS[-1]:
            hits[E] = {"code": E, "date": d, "name": "当日"}
        scans[d] = (
            {k: ("matched" if k in hits else "no_limit") for k in (A, B, C, D, E)},
            hits,
        )
    group = c.summarize(DAYS[-5:], scans)
    rows = []
    limits = {}
    for day in DAYS:
        limits[day] = []
        for code in (A, B, C, D, E):
            close, vol = 10, 100
            if day in DAYS[-2:]:
                if code == A:
                    close = 11 if day == DAYS[-2] else 12.1
                if code == B:
                    close, vol = 10.6, 150
                if code == C:
                    close = 10.5
                if code == D:
                    close = 10.4
            rows.append(
                {
                    "ts_code": code,
                    "trade_date": day,
                    "close": close,
                    "high": max(10.5, close),
                    "adj_factor": 1.0,
                    "vol": vol,
                }
            )
            limits[day].append(
                {
                    "ts_code": code,
                    "trade_date": day,
                    "up_limit": 12.1 if code == A and day == DAYS[-1] else 11,
                }
            )
    return group, pd.DataFrame(rows), limits


def test_history_priority_exact_boundaries_and_latest_match():
    g, df, limits = sample()
    history = c.track_history(g, DAYS, df, limits)
    assert [r["code"] for r in history["rows"]] == [A, B, C, D]
    assert [r["kind"] for r in history["rows"]] == [
        "limit",
        "breakout",
        "strong",
        "other",
    ]
    assert history["rows"][0]["limit_days"] == DAYS[-2:]
    assert history["rows"][0]["hit"] == DAYS[-3]
    assert history["rows"][0]["gain"] == pytest.approx(0.21)
    assert history["samples"] == [A, B, C]
    g["history"] = history
    text = c.history_card(g)
    assert "连续2日涨停" in text and "放量突破" in text and "明显走强" in text
    assert "600003" not in text and "600004" not in text
    history["samples"].reverse()
    with pytest.raises(ValueError):
        c.history_card(g)


@pytest.mark.parametrize("issue", ["day", "limit", "factor", "volume", "source"])
def test_history_gaps_never_turn_into_no_event(issue):
    g, df, limits = sample()
    idx = (df.ts_code == A) & (df.trade_date == DAYS[-2])
    if issue == "day":
        df = df[~idx]
    if issue == "limit":
        limits[DAYS[-2]].pop(0)
    if issue == "factor":
        df.loc[idx, "adj_factor"] = 0
    if issue == "volume":
        df.loc[idx, "vol"] = 0
    if issue == "source":
        g["coverage"][DAYS[-2]]["status"] = "source_failed"
    h = c.track_history(g, DAYS, df, limits)
    assert A not in h["samples"] and h["pending"] >= 1
    assert next(r for r in h["rows"] if r["code"] == A)["kind"] == "unknown"


def test_adjustment_and_nonconsecutive_boards():
    g, df, limits = sample()
    # 原价重新定基后不得误报涨幅或突破。
    idx = (df.ts_code == B) & (df.trade_date >= DAYS[-2])
    df.loc[idx, "adj_factor"] = 0.5
    h = c.track_history(g, DAYS, df, limits)
    assert next(r for r in h["rows"] if r["code"] == B)["kind"] == "other"
    with pytest.raises(ValueError):
        c.track_history(g, DAYS, pd.concat([df, df]), limits)
    # 隔日两次涨停不能合成两连板。
    row = next(r for r in g["rows"] if r["code"] == A)
    row["events"].pop()
    limits[DAYS[-3]][0]["up_limit"] = 10
    limits[DAYS[-2]][0]["up_limit"] = 12
    h = c.track_history(g, DAYS, df, limits)
    g["history"] = h
    assert "连续2日涨停" not in c.history_card(g)
    assert h["rows"][0]["limit_days"] == [DAYS[-3], DAYS[-1]]


def test_no_history_and_full_gap():
    g, df, limits = sample()
    g["rows"] = [r for r in g["rows"] if r["state"] == "matched"]
    g["counts"]["union"] = 1
    g["history"] = c.track_history(g, DAYS, df, limits)
    assert g["history"]["rows"] == [] and "0只" in c.history_card(g)


def test_card_preserves_current_slots_and_rejects_overlapping_history():
    from tools.volume_buildup import phone_card

    g, df, limits = sample()
    g["history"] = c.track_history(g, DAYS, df, limits)
    g["rows"][-1]["events"][-1].update(
        limit_date=DAYS[0], volume_ratio=2.3, pullback_bars=3, today_ratio=0.6
    )
    counts = {
        "current_A": 0,
        "current_B": 0,
        "historical_only_observed": 0,
        "current_unknown_observed": 0,
        "pending_limit_down": 0,
    }
    groups = {
        s: {"new": [], "entry_unknown": [], "exit_unknown": []} for s in ("A", "B")
    }
    recent = {"date": DAYS[-1], "rows": [], "counts": counts}
    data = {
        "stage_c": g,
        "persistence": {"candidates": []},
        "status": "complete",
        "changes": {"stages": groups, "A_to_B": [], "previous_date": None},
    }
    text, codes = phone_card.render(recent, data)
    assert codes == [E] and text.count(c.history_card(g)) == 1
    assert "600003" in c.report(g) and "连续2日涨停" in text
    g["history"]["rows"][0]["code"] = E
    with pytest.raises(ValueError):
        c.history_card(g)


def test_missing_previous_days_and_unverified_pool_do_not_count_as_zero():
    g, df, limits = sample()
    for state in ["source_failed", "partial"]:
        for d in DAYS[-5:-1]:
            g["coverage"][d] = {
                "status": state,
                "total": 1,
                "unknown": {A: "missing_data"},
            }
        g["rows"] = [r for r in g["rows"] if r["state"] == "matched"]
        g["counts"]["union"] = 1
        g["history"] = c.track_history(g, DAYS, df, limits)
        assert "待核" in c.history_card(g) and "0只" not in c.history_card(g)
