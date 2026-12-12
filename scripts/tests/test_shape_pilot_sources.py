"""三种形态仅使用截至事实日可核验的归档。"""

import hashlib
import json
from datetime import date, timedelta

import pandas as pd
import pytest
from services.shape_pilot import sources as s

DAY, PREV, CODE = "2026-12-11", "2026-12-10", "000001.SZ"


def wave(day, label, **extra):
    return {
        "code": CODE,
        "name": "测试",
        "metric_as_of": day,
        "metric_status": "ok",
        "wave_source": "mechanical_judgment",
        "tracking_group": "current",
        "wave_label": label,
        "launch_date": "2026-10-21",
        "current_close_qfq": 51.2,
        "wave_evidence": {"date": day, "facts": {"peak_date": "2026-11-02"}},
        **extra,
    }


def archive(root, day, rows):
    folder = root / "emotion-leader"
    folder.mkdir(exist_ok=True)
    (folder / f"{day}.json").write_text(
        json.dumps(
            {
                "date": day,
                "status": "partial",
                "lookback_days": 90,
                "active": rows,
            }
        )
    )


def test_wave_transition_only_and_preserves_partial(tmp_path):
    archive(tmp_path, PREV, [wave(PREV, "单波", tracking_group="history")])
    archive(tmp_path, DAY, [wave(DAY, "二波候选")])
    result = s.waves(tmp_path, DAY, PREV)
    assert result["status"] == "partial" and result["unknown"] == 0
    assert [(x["code"], x["kind"]) for x in result["rows"]] == [(CODE, "wave")]
    assert result["rows"][0]["anchor"] == "2026-11-02"
    archive(tmp_path, PREV, [wave(PREV, "二波候选")])
    assert s.waves(tmp_path, DAY, PREV)["rows"] == []
    archive(tmp_path, PREV, [wave(PREV, "单波", metric_as_of="2026-12-09")])
    gap = s.waves(tmp_path, DAY, PREV)
    assert gap["unknown"] == 1 and not gap["rows"]


def test_wave_uses_first_complete_feed_never_splices_two_incomplete_feeds(monkeypatch, tmp_path):
    days, bars = quotes()
    bars[-10].update(high=12.0, close=10.0)
    bars[-1].update(close=11.0, high=11.5)
    for bar in bars[-9:-1]:
        bar.update(high=10.3, close=10.0)
    signal = {
        "code": CODE,
        "name": "核验",
        "kind": "wave",
        "anchor": days[-10],
        "launch": days[-10],
        "close": 11.0,
    }
    monkeypatch.setattr(s, "waves", lambda *a: s.group(["complete"], [signal.copy()], []))
    monkeypatch.setattr(s, "ranges", lambda *a: s.group(["complete"], [], [], _feed="range"))
    monkeypatch.setattr(s, "volumes", lambda *a: s.group(["complete"], [], [], _feed="volume"))
    feeds = {"range": bars[1:], "volume": bars}
    monkeypatch.setattr(s, "quote_groups", lambda group, *a: {CODE: feeds[group["_feed"]]})
    row = s.collect(tmp_path, days)["rows"][0]
    assert row["quote_source"] == "volume" and "missing_dates" not in row
    assert row["failed_quote_sources"]["range"] == [days[0]]
    feeds["volume"] = bars[:-1]
    row = s.collect(tmp_path, days)["rows"][0]
    assert row["status"] == "missing_data" and "_bars" not in row


@pytest.mark.parametrize(
    "change", [{"name": None}, {"anchor": None}, {"name": ""}, {"close": float("nan")}]
)
def test_malformed_identity_or_anchor_never_reaches_api(change):
    row = {"kind": "wave", "code": CODE, "name": "测试", "anchor": PREV}
    row.update(change)
    with pytest.raises((ValueError, TypeError)):
        s.group(["complete"], [row], [])


def test_missing_previous_is_not_new_or_empty(tmp_path):
    archive(tmp_path, DAY, [wave(DAY, "二波候选")])
    result = s.collect(tmp_path, [PREV, DAY])
    assert result["rows"] == []
    assert all(g["status"] == "missing_data" and "selected" not in g for g in result["sources"].values())
    assert s.coverage(result, True) == "missing_data"
    result["sources"]["range"]["status"] = "source_failed"
    assert s.coverage(result, True) == "source_failed"
    result["sources"]["wave"]["status"] = "complete"
    assert s.coverage(result, True) == "partial"


def test_partial_suspension_proofs_only_exempt_verified_dates(monkeypatch):
    days, bars = quotes()
    row = {"kind": "wave", "code": CODE}
    monkeypatch.setattr(s, "load_suspensions", lambda conn, d: {CODE: {"date": d}} if d == days[2] else {})
    with pytest.raises(ValueError):
        s.attach(row, bars[:2] + bars[4:], days, object())
    assert row["missing_dates"] == [days[3]] and row["suspensions"] == [{"date": days[2]}]


def test_bad_identity_or_duplicate_fails_group(tmp_path):
    archive(tmp_path, PREV, [wave(PREV, "单波")])
    for rows in ([wave(DAY, "二波候选", code="not-a-code")], [wave(DAY, "二波候选")] * 2):
        archive(tmp_path, DAY, rows)
        assert s.collect(tmp_path, [PREV, DAY])["sources"]["wave"]["status"] == "source_failed"


def test_validated_qfq_and_calendar_continuity():
    days = [(date(2026, 1, 1) + timedelta(days=i)).isoformat() for i in range(80)]
    data = [
        {
            "ts_code": CODE,
            "trade_date": d,
            "open": 10.0,
            "low": 9.0,
            "high": 13.0,
            "close": 12.0,
            "adj_factor": 2.0 if i == 79 else 1.0,
            "vol": 33.0,
        }
        for i, d in enumerate(days)
    ]
    series = s.valid_bars(data, CODE, days)
    assert series[0]["open"] == 5.0 and series[-1]["close"] == 12.0
    for bad in (
        data[:-1],
        data[:22] + data[23:],
        data + [data[0]],
        [*data[:-1], dict(data[-1], trade_date="2027-12-31")],
    ):
        with pytest.raises(ValueError):
            s.valid_bars(bad, CODE, days)
    for change in (
        {"vol": 0},
        {"open": 14},
        {"adj_factor": 0},
        {"close": float("nan")},
        {"ts_code": "000002.SZ"},
        {"high": True},
    ):
        with pytest.raises(ValueError):
            s.valid_bars([dict(data[0], **change), *data[1:]], CODE, days)


def quotes():
    days = [(date(2026, 8, 1) + timedelta(days=i)).isoformat() for i in range(100)]
    bars = [
        {
            "ts_code": CODE,
            "trade_date": d,
            "open": 10.0,
            "high": 12.0,
            "low": 9.0,
            "close": 10.0,
            "vol": 100.0,
            "adj_factor": 1.0,
        }
        for d in days
    ]
    return days, bars


def test_range_suspension_keeps_day_offsets_and_checks_independent_repairs(monkeypatch):
    days, bars = quotes()
    for i in (-17, -13):
        bars[i].update(close=9.5)
    row = {
        "code": CODE,
        "kind": "range",
        "repairs": 2,
        "anchor": days[-18],
        "close": 10.0,
        "ma30": 299 / 30,
    }
    bars.pop(35)
    with pytest.raises(ValueError):
        s.attach(dict(row), bars, days)
    monkeypatch.setattr(s, "load_suspensions", lambda conn, d: {CODE: {"date": d}} if d == days[35] else {})
    s.attach(row, bars, days, object())
    assert len(row["_bars"]) == 99 and row["_bars"][35]["offset"] == -63
    assert row["suspensions"] == [{"date": days[35]}]
    for change in ({"repairs": 3}, {"anchor": days[-14]}, {"ma30": 8.0}):
        with pytest.raises(ValueError):
            s.attach(dict(row, **change), bars, days, object())
    with pytest.raises(ValueError):
        s.attach(dict(row), bars[:-1], days, object())


def test_b_cannot_recover_from_prior_structure_break_or_high_volume():
    days, bars = quotes()
    for i in (-6, -5, -4):
        bars[i].update(close=11.0 + (i + 6) * 0.2, vol=300.0 + (i + 6) * 40.0)
    row = {"kind": "B", "code": CODE, "limit": days[-4], "anchor": days[-6]}
    s.attach(row, bars, days)
    assert len(row["_bars"]) == 60
    for index, change in ((-3, {"low": 8.0}), (-1, {"vol": 300.0}), (-1, {"close": 11.5})):
        invalid = [dict(b) for b in bars]
        invalid[index].update(change)
        with pytest.raises(ValueError):
            s.attach(dict(row), invalid, days)


def test_a_recalculates_third_bar_branch():
    days, bars = quotes()
    for i in (-3, -2, -1):
        bars[i].update(close=11.0 + (i + 3) * 0.2, vol=200.0 + (i + 3) * 40.0)
    row = {"kind": "A", "code": CODE, "anchor": days[-3], "branch": "rising_yang"}
    s.attach(row, bars, days)
    with pytest.raises(ValueError):
        s.attach(dict(row, branch="raised_yin"), bars, days)
    bars[-1].update(close=10.1, open=11.0, high=13.0, low=9.2)
    s.attach(dict(row, branch="raised_yin"), bars, days)


def seal(path, files):
    path.mkdir(parents=True, exist_ok=True)
    lines = []
    for name, content in files.items():
        (path / name).write_text(content)
        lines.append(hashlib.sha256(content.encode()).hexdigest() + "  " + name)
    (path / "SHA256SUMS").write_text("\n".join(lines))


def test_range_uses_exact_sealed_comparison_and_minimum_repair_count(tmp_path):
    runs = tmp_path / "tgb-wide-range/runs"
    header = "code,name,close_qfq,ma30_qfq,ma30_pass,onset,left_censored,post_rebounds,rebounds\n"
    entry = "000001.SZ,样本,12,10,True,2026-11-12,False,"
    receipt = "status=complete\nscreen_rules=ma30_v1\n"
    seal(
        runs / PREV,
        {
            "verification.txt": receipt + f"run_date={PREV}\nmarket_date={PREV}\ncandidates=1",
            "candidates.csv": header + entry + "1,3\n",
        },
    )
    details = (
        f"run_date={DAY}\nmarket_date={DAY}\ncandidates=2\ncandidates_added=1\n"
        f"comparison_baseline_run={PREV}\ncomparison_baseline_market={PREV}\nevidence_state_changes=1"
    )
    seal(
        runs / DAY,
        {
            "verification.txt": receipt + details,
            "candidates.csv": header + entry + "2,3\n" + entry.replace("000001", "000002") + "1,3\n",
            "evidence-state-changes.csv": "code,name,previous,current\n000001.SZ,样本,insufficient,changed\n",
        },
    )
    matched = s.ranges(tmp_path, DAY, PREV)
    assert matched["selected"] == 1 and matched["rows"][0]["change"] == "证据变化"
    with pytest.raises(ValueError):
        s.ranges(tmp_path, DAY, "2026-12-09")
    (runs / PREV / "candidates.csv").write_text(header)
    with pytest.raises(ValueError):
        s.ranges(tmp_path, DAY, PREV)


def test_quote_hash_checked_before_deserialization(tmp_path, monkeypatch):
    path = tmp_path / "daily.pkl"
    path.write_bytes(b"changed")
    monkeypatch.setattr(pd, "read_pickle", lambda *a: pytest.fail("不应反序列化"))
    with pytest.raises(ValueError):
        s.quote_groups({"_path": path, "_hash": "invalid"}, [CODE], [DAY])


def test_final_volume_stages_respect_unknown_prior_membership(tmp_path, monkeypatch):
    path = tmp_path / "volume-buildup/runs" / DAY / "cache/daily.pkl"
    monkeypatch.setattr(s.cohorts, "archived_recent", lambda run, bindings: run / "signed.json")

    def load(run, path_, bindings):
        codes = [CODE, "000002.SZ", "000003.SZ"]
        is_now = run.name == DAY
        rows = [
            {
                "code": c,
                "current_stages": ["A"],
                "events": [
                    {
                        "code": c,
                        "name": "测试",
                        "stage": "A",
                        "occurrence_date": run.name,
                        "start_date": "2026-12-09",
                        "third_bar": "raised_yin",
                    }
                ],
            }
            for c in (codes if is_now else [CODE])
        ]
        prev = [
            {"code": c, "A": reason}
            for c, reason in zip(
                codes, ["matched", "historical_gap_unverified", "volume_shape_not_matched"]
            )
        ]
        return {
            "date": run.name,
            "rows": rows,
            "status": "partial",
            "current_rule_exclusions": prev,
            "counts": {"current_A": len(rows), "current_B": 0},
            "pending_limit_down": [],
            "excluded_beijing": [],
            "excluded_limit_down": [],
            "sources": {str(path): "abc"},
        }, {}

    monkeypatch.setattr(s.cohorts, "verified_recent", load)
    result = s.volumes(tmp_path, DAY, PREV)
    assert [r["code"] for r in result["rows"]] == ["000003.SZ"]
    assert result["unknown"] == 1 and result["status"] == "partial"
