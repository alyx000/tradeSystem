"""0823 选股采集与次日复核，隔离真实行情、归档和推送。"""

import json
import subprocess
from datetime import date, datetime, timedelta
from unittest.mock import Mock

import pytest
from providers.base import DataResult
from services import course_0823 as s
from services.board_break_intraday.data import expected_minutes
from tools import course_0823 as cli
from utils.realtime_quote import SHANGHAI_TZ

DAY = "2026-12-11"
NEXT = "2026-12-14"
CODE = "000001.SZ"
DAYS = [(date.fromisoformat(DAY) - timedelta(days=i)).isoformat() for i in range(500, -1, -1)]


@pytest.fixture(autouse=True)
def isolated(monkeypatch):
    monkeypatch.setattr(s.astra, "_request", Mock(return_value=answer()))
    monkeypatch.setattr(s, "shanghai_now", lambda: datetime(2026, 12, 15, 10, tzinfo=SHANGHAI_TZ))
    monkeypatch.setattr(s, "get_readonly_connection", lambda: Mock())
    monkeypatch.setattr(s, "archive", lambda *_: ({}, None))


def answer(verdict="成立", touch=-20):
    return json.dumps({"verdict": verdict, "reason": s.astra.REASONS[verdict][0], "touch": touch})


def bars():
    rows = [
        {
            "ts_code": CODE,
            "trade_date": d,
            "open": 9,
            "high": 9.3,
            "low": 8.9,
            "close": 9.2,
            "vol": 100,
            "adj_factor": 1,
        }
        for d in DAYS
    ]
    rows[-81].update(high=10)
    rows[-21].update(high=9.6)
    rows[-1].update(high=11, close=10.1, vol=200)
    return rows


def evaluate(rows):
    return s.evaluate(rows, CODE, DAYS, DAYS[0])


def test_first_break_and_qfq():
    rows = bars()
    for bar in rows[:450]:
        for key in s.OHLC_PRICE_KEYS:
            bar[key] *= 2
        bar["adj_factor"] = 0.5
    result = evaluate(rows + [rows[0]])
    assert [p["window"] for p in result["signals"]] == [120, 250, 500]
    assert result["signals"][0] == {
        "window": 120,
        "age": 80,
        "peak_date": DAYS[-81],
        "level": 10,
        "window_high": 10,
        "retest_date": DAYS[-21],
        "above_pct": 1,
        "above_window_pct": 1,
        "rise_pct": 8.695652,
        "drawdown_pct": 8,
    }
    assert result["volume_ratio"] == 2


@pytest.mark.parametrize("window", [120, 250, 500])
@pytest.mark.parametrize("offset", [0, 9, 10])
def test_peak_requires_left_history_in_each_window(window, offset):
    # 天虹股份型反例：刚好从下降途中截取，末日超过近期上影线。
    rows = bars()[-window - 1 :]
    rows[-81]["high"] = 9.3
    rows[offset]["high"] = 10
    rows[-12]["high"] = 10.08
    signal = s.platform(rows)
    if offset < 10:
        assert signal is None
    else:
        assert signal["peak_date"] == rows[offset]["trade_date"]
        assert signal["above_window_pct"] == 0.2


def test_weak_approach_and_unconfirmed_right_shoulder():
    rows = bars()
    for r in rows[-91:-81]:
        r.update(high=9.9, close=9.6)
    rows[-92]["close"] = 9.1  # 十日以外的低收盘不能证明这次冲高。
    assert not evaluate(rows).get("signals")
    rows[-91]["close"] = 10 / 1.05
    assert evaluate(rows)["signals"][0]["rise_pct"] == 5
    rows = bars()
    rows[-81]["high"] = 9.3
    rows[-61]["high"] = 10
    rows[-56]["high"] = 10.05  # 右侧五日仍在冲高，但只留下上影。
    assert not evaluate(rows).get("signals")
    rows[-56]["high"] = 10
    assert evaluate(rows)["signals"][0]["age"] == 60


@pytest.mark.parametrize("close", [9.7, 9.99, 10])
def test_near_intraday_only_or_equal_excluded(close):
    rows = bars()
    rows[-1]["close"] = close
    assert not evaluate(rows).get("signals")


@pytest.mark.parametrize(
    "case", ["yesterday_high", "recent", "shallow", "deep", "no_retest", "too_early"]
)
def test_reject_rolling_high_or_no_consolidation(case):
    rows = bars()
    if case == "yesterday_high":
        rows[-2].update(high=10.05, close=10.04)
    if case == "recent":
        rows[-60].update(high=10.05, close=10.01)
    if case == "shallow":
        for r in rows[-80:-1]:
            r.update(close=9.7, high=9.8)
    if case == "deep":
        rows[-50].update(low=6, close=6.9)
    if case in ("no_retest", "too_early"):
        rows[-21].update(high=9.3)
        if case == "too_early":
            rows[-62].update(high=9.9)
    assert not evaluate(rows).get("signals")


@pytest.mark.parametrize("i,expected", [(-61, [120, 250, 500]), (-150, [250, 500]), (-400, [500])])
def test_bad_data_by_window(i, expected):
    rows = bars()
    rows.append(dict(rows[i], adj_factor=2))
    assert evaluate(rows)["missing"] == expected
    rows.pop()
    rows[i]["adj_factor"] = None
    assert evaluate(rows)["missing"] == expected
    rows.pop(i)
    assert evaluate(rows)["missing"] == expected


def test_new_listing_not_treated_as_long_history():
    assert s.daily(None, CODE, DAYS, DAYS[-120])["excluded"]
    rows = bars()
    assert [p["window"] for p in s.evaluate(rows[-130:], CODE, DAYS, DAYS[-130])["signals"]] == [120]
    rows[-1]["ts_code"] = "600000.SH"
    with pytest.raises(ValueError):
        evaluate(rows)


@pytest.mark.parametrize("bad", ["prior", "wrong_code", "identity", "wrong_day", "factor",
                                 "factor_change", "pre_close", "earlier_gap", None])
def test_only_append_verified_missing_last_bar(bad):
    tp = Mock()
    rows = bars()
    prev, last = [dict(b, code=CODE, pre_close=9.2) for b in rows[-2:]]
    if bad == "prior":
        prev["vol"] = 900
    if bad == "wrong_code":
        last["code"] = "600001.SH"
    if bad == "identity":
        last["ts_code"] = "600001.SH"
    if bad == "factor_change":
        last["adj_factor"] = prev["adj_factor"] + 1
    if bad == "pre_close":
        last["pre_close"] += 0.01
    if bad == "wrong_day":
        last["trade_date"] = DAYS[-2]
    if bad == "factor":
        last["adj_factor"] = 0
    if bad == "earlier_gap":
        rows.pop(-8)
    tp._query_records.return_value = rows[:-1]
    snap = {DAYS[-2]: {CODE: prev}, DAY: {CODE: last}}
    result = s.daily(tp, CODE, DAYS, DAYS[0], snapshots=snap)
    if bad:
        assert result["missing"] == [120, 250, 500] and not result.get("signals")
    else:
        assert result["checked"] == [120, 250, 500] and result["signals"]
        assert result["close_source"] == "tushare:daily+adj_factor"


def test_invalid_today_is_not_overwritten_by_a_snapshot():
    tp = Mock()
    rows = bars()
    tp._query_records.return_value = rows + [dict(rows[-1], close=10.2)]
    snap = {b["trade_date"]: {CODE: dict(b, code=CODE, pre_close=9.2)} for b in rows[-2:]}
    result = s.daily(tp, CODE, DAYS, DAYS[0], snapshots=snap)
    assert result["missing"] and result["invalid_dates"] == [DAY]


def test_scan_uses_validated_snapshots_only_when_end_is_absent(monkeypatch):
    tp, rows = Mock(), bars()
    sample(tp, monkeypatch)
    monkeypatch.setattr(s, "collect_boards", lambda *_: ([], {CODE: {"code": CODE, "name": "样本"}}, []))
    tp._query_records.return_value = rows[:-1]
    tp.get_market_daily_quotes.side_effect = [
        DataResult([dict(row, pre_close=9.2)], "tushare:daily") for row in rows[-2:]
    ]
    tp.get_adj_factor.side_effect = [DataResult([row], "tushare:adj_factor") for row in rows[-2:]]
    result = s.scan_close(tp, DAY, {}, live=False)
    assert result["evaluated"] == result["supplemented_count"] == 1 and not result["gaps"]
    assert result["hits"][0]["signals"] == evaluate(rows)["signals"]
    assert [c.args[0] for c in tp.get_adj_factor.call_args_list] == DAYS[-2:]
    assert all(c.kwargs["deadline"] > 0 for c in tp.get_adj_factor.call_args_list)
    s.astra._request.assert_not_called()


@pytest.mark.parametrize("remaining", [2, 300])
def test_missing_snapshot_reports_once_and_honors_budget(monkeypatch, remaining):
    tp = Mock()
    rows = bars()
    tp._query_records.return_value = rows[:-1]
    tp.get_market_daily_quotes.return_value = DataResult(None, "tushare:daily", error="private")
    monkeypatch.setattr("services.course_daily_history.monotonic", lambda: 100)
    snapshots, gaps = {}, []
    for _ in range(2):
        result = s.daily(tp, CODE, DAYS, DAYS[0], snapshots=snapshots, universe={CODE},
                         deadline=100 + remaining, gaps=gaps)
        assert result["missing_dates"] == [DAY] and not result.get("signals")
    assert tp.get_market_daily_quotes.call_count == (remaining >= 30)
    tp.get_adj_factor.assert_not_called()
    assert len(gaps) == 1 and DAYS[-2] in gaps[0] and "private" not in gaps[0]


def board(i, pct, prefix="881"):
    return {
        "ts_code": f"{prefix}{i:03d}.TI",
        "trade_date": "20261211",
        "company_num": 1,
        "name": f"板块{prefix}{i}",
        "pct_change": pct,
    }


def test_ranking_and_tie_boundary():
    rows = [board(i, n) for i, n in enumerate([2, 5, 3, 2, 1])]
    top, tied = s.top_three(rows[::-1], DAY, 5)
    assert [r["code"] for r in top] == ["881001.TI", "881002.TI", "881000.TI"]
    assert tied[0]["code"] == "881003.TI"
    for invalid in (
        rows[:2],
        rows + [rows[0]],
        rows + [board(7, float("nan"))],
        rows + [dict(board(7, 8), trade_date="20261210")],
    ):
        with pytest.raises(ValueError):
            s.top_three(invalid, DAY, 5)


def sample(tp, monkeypatch):
    monkeypatch.setattr(s, "BOARDS", tuple((*b[:3], 3) for b in s.BOARDS))
    for prefix, (_, key, source, _) in zip(("881", "885"), s.BOARDS):
        getattr(tp, "get_" + key).return_value = DataResult(
            [board(i, i, prefix) for i in range(4)], source
        )

    def snapshot(day, codes):
        themes = {
            code: {
                "status": "complete",
                "pages": [1, 0],
                "rows": [{"ts_code": code, "con_code": CODE, "con_name": "样本", "is_new": "Y"}],
            }
            for code in codes
        }
        return DataResult(
            {"date": day, "fetched_at": day + "T20:16:00+08:00", "themes": themes},
            "tushare:ths_member:snapshot",
        )

    tp.get_theme_member_snapshot.side_effect = snapshot
    tp.get_stock_universe_as_of.return_value = DataResult(
        [{"ts_code": CODE, "list_date": DAYS[0]}], "mock"
    )
    tp._query_records.return_value = bars()
    monkeypatch.setattr(s.scanner, "resolve_open_dates_ending_at", lambda *_a, **_k: (DAYS, {}))


def test_partial_board_preserves_other_and_no_historical_backfill(monkeypatch):
    tp = Mock()
    sample(tp, monkeypatch)
    tp.get_concept_moneyflow_ths.return_value = DataResult(None, "mock", error="private")
    data = s.scan_close(tp, DAY, {}, live=True, astra_network={})
    assert len(data["boards"]) == 3 and len(data["hits"]) == 1
    assert len(data["gaps"]) == 1 and "private" not in str(data)
    tp.reset_mock()
    assert not s.scan_close(tp, DAY, {}, live=False)["records"]
    tp.get_theme_member_snapshot.assert_not_called()
    tp.get_sector_moneyflow_ths.assert_not_called()


def minutes(cutoff="09:35"):
    return [
        {
            "ts_code": CODE,
            "trade_time": t,
            "open": 10.2,
            "close": p,
            "high": 11,
            "low": min(10.2, p),
            "vol": vol,
            "amount": 1000,
        }
        for t, (p, vol) in zip(
            expected_minutes(NEXT, cutoff),
            [(10.3, 20), (10.25, 5), (10.4, 60), (10.5, 80), (10.6, 100)] + [(11, 1)] * 200,
        )
    ]


def test_intraday_volume_and_recovery():
    stock = evaluate(bars())
    rows = minutes()
    f = s.minute_flags(rows, 10.2, 10.1, stock)
    assert all(f[k] for k in ("open_low", "above", "red_larger", "higher", "ladder"))
    assert not f["gap_open"] and not f["recovered"]
    rows[0].update(low=10, close=10)
    assert s.minute_flags(rows, 10.2, 10.1, stock)["recovered"]
    rows[0]["vol"] = 0
    with pytest.raises(ValueError):
        s.minute_flags(rows, 10.2, 10.1, stock)


@pytest.mark.parametrize("slot,count", [("0935", 5), ("1400", 180)])
@pytest.mark.parametrize("parent_actor", ["codex_automation", "launchd"])
def test_end_to_end_strict_previous_day_and_time(monkeypatch, tmp_path, slot, count, parent_actor):
    tp, sp = Mock(), Mock()
    sample(tp, monkeypatch)
    cal = {DAY: True, "2026-12-12": False, "2026-12-13": False, NEXT: True}
    monkeypatch.setattr(s, "shanghai_now", lambda: datetime(2026, 12, 11, 20, 15, tzinfo=SHANGHAI_TZ))
    opts = {"live": True, "root": tmp_path, "actor": "codex_automation"}
    summary = s.run(tp, None, DAY, "2015", cal, **dict(opts, actor=parent_actor))
    opts["actor"] = "launchd"
    assert summary["status"] == "complete"
    tp._query_records.assert_called_once()
    root = tmp_path / "scheduled"
    parent, digest = s.load_close(root, DAY, True)
    assert len(parent["hits"]) == 1 and len(parent["hits"][0]["boards"]) == 6
    cutoff = slot[:2] + ":" + slot[2:]
    now = datetime.fromisoformat(NEXT + "T" + cutoff + ":10+08:00")
    monkeypatch.setattr(s, "shanghai_now", lambda: now)
    sp.get_realtime_quotes.return_value = DataResult(
        [
            {
                "code": CODE,
                "quote_date": NEXT,
                "quote_time": cutoff + ":05",
                "open": 10.2,
                "pre_close": 10.1,
            }
        ],
        "sina",
    )
    data = minutes("14:01")
    sp.get_stock_minutes.return_value = DataResult(data, "sina")
    assert s.run(tp, sp, NEXT, slot, cal, **opts)["status"] == "complete"
    result = json.loads((root / NEXT / (slot + ".json")).read_text())["report"]
    assert result["parent_sha256"] == digest and result["items"][0]["minutes"] == count
    assert result["items"][0]["bars"][-1]["time"].endswith(cutoff + ":00")
    with pytest.raises(FileExistsError):
        s.run(tp, sp, NEXT, slot, cal, **opts)
    data.pop(1)
    assert s.run(tp, sp, NEXT, slot, cal, live=True, root=tmp_path)["status"] == "source_failed"
    path = root / DAY / "2015.json"
    old = json.loads(path.read_text())
    old["report"]["schema"] = "course-0823-v1"
    old["sha256"] = s.scanner._canonical_json_sha256(old["report"])
    original = path.read_text()
    path.write_text(json.dumps(old))
    with pytest.raises(ValueError):
        s.load_close(root, DAY, True)
    path.write_text(original)
    path.write_text(path.read_text().replace("样本", "改动"))
    result = s.run(tp, sp, NEXT, slot, cal, live=True, root=tmp_path)
    assert result["status"] == "source_failed" and "无命中" not in result["markdown"]


def test_replay_no_parent_no_false_zero(tmp_path):
    data = s.run(None, None, NEXT, "0935", {NEXT: True, "2026-12-13": True}, live=False, root=tmp_path)
    assert "未核实" in data["markdown"] and "无命中" not in data["markdown"]
    assert not list(tmp_path.iterdir())


def test_replay_keeps_v1_archive(tmp_path, monkeypatch):
    tp = Mock()
    sample(tp, monkeypatch)
    old = tmp_path / "replay" / DAY / "2015.json"
    old.parent.mkdir(parents=True)
    old.write_text("旧档")
    result = s.run(tp, None, DAY, "2015", {DAY: True}, live=False, root=tmp_path, actor="USER")
    assert old.read_text() == "旧档"
    assert result["path"] == str(tmp_path / "replay-v2" / DAY / "2015.md")


def test_replay_next_day_reads_new_baseline_only(tmp_path, monkeypatch):
    tp, sp = Mock(), Mock()
    sample(tp, monkeypatch)
    raw = {
        key: {"_source": source, "data": getattr(tp, "get_" + key).return_value.data}
        for _, key, source, _ in s.BOARDS
    }
    monkeypatch.setattr(s, "archive", lambda *_: (raw, "local"))
    monkeypatch.setattr(s, "_stored", lambda *_: ({"fetched_at": DAY}, {CODE: "样本"}))
    cal = {DAY: True, "2026-12-12": False, "2026-12-13": False, NEXT: True}
    opts = {"live": False, "root": tmp_path, "actor": "USER"}
    assert s.run(tp, None, DAY, "2015", cal, **opts)["status"] == "complete"
    tp.get_theme_member_snapshot.assert_not_called()
    root = tmp_path / "replay-v2"
    parent, digest = s.load_close(root, DAY, False)
    assert parent["hits"][0]["code"] == CODE
    tp.get_market_daily_quotes.return_value = DataResult(
        [{"ts_code": CODE, "trade_date": NEXT, "open": 10.2, "pre_close": 10.1}], "mock"
    )
    sp.get_stock_minutes.return_value = DataResult(minutes(), "sina")
    assert s.run(tp, sp, NEXT, "0935", cal, **opts)["status"] == "complete"
    result = json.loads((root / NEXT / "0935.json").read_text())["report"]
    assert result["parent_sha256"] == digest and result["items"][0]["code"] == CODE
    s.astra._request.assert_not_called()


def test_cli_rejects_writes_without_actor_and_push():
    for extra in (["--save"], ["--push"], ["--save", "--input-by", "codex_automation"]):
        with pytest.raises(SystemExit):
            cli.main(["--date", DAY, *extra])


def test_flat_bar_is_not_a_pullback_and_ex_rights_scale():
    rows = minutes()
    for b, price in zip(rows, [5.15, 5.15, 5.2, 5.22, 5.26]):
        b.update(close=price, low=5.1)
    f = s.minute_flags(rows, 5.1, 5.05, evaluate(bars()))
    assert f["peaks"] == [5.26] and f["higher"] is None and f["red_larger"] is None
    assert f["adjusted_level"] == 5 and f["above"]


def test_drawdown_boundary():
    rows = bars()
    for r in rows[-80:-1]:
        r.update(close=9.500000001, high=9.6)
    assert evaluate(rows)["signals"][0]["drawdown_pct"] == 5


@pytest.mark.parametrize("time", ["09:34:59", "09:40:00", "14:05:01"])
def test_live_timing_guard(monkeypatch, tmp_path, time):
    sp = Mock()
    now = datetime.fromisoformat(NEXT + "T" + time + "+08:00")
    monkeypatch.setattr(s, "shanghai_now", lambda: now)
    data = s.run(None, sp, NEXT, "0935", {NEXT: True, "2026-12-13": True}, live=True, root=tmp_path)
    assert "不在分钟复核采集窗口" in data["markdown"]
    sp.get_realtime_quotes.assert_not_called()


def test_all_new_listings_not_a_verified_zero(monkeypatch, tmp_path):
    tp = Mock()
    sample(tp, monkeypatch)
    tp.get_stock_universe_as_of.return_value = DataResult([{"ts_code": CODE, "list_date": DAY}], "mock")
    monkeypatch.setattr(s, "shanghai_now", lambda: datetime(2026, 12, 11, 20, 16, tzinfo=SHANGHAI_TZ))
    result = s.run(tp, None, DAY, "2015", {DAY: True}, live=True, root=tmp_path)
    assert "无符合上市时长" in result["markdown"] and "无命中" not in result["markdown"]
    assert result["evaluated"] == 0
    tp._query_records.assert_not_called()


def test_wick_does_not_move_platform_but_prior_close_consumes_it():
    rows = bars()
    rows[-3].update(high=10.05, close=9.9)
    p = evaluate(rows)["signals"][0]
    assert p["level"] == 10 and p["window_high"] == 10.05 and p["age"] == 80
    rows[-1]["close"] = 10.05
    assert not evaluate(rows).get("signals")
    rows[-1]["close"] = 10.1
    rows[-3]["close"] = 10.01
    assert not evaluate(rows).get("signals")


def test_anonymous_context_and_verified_touch(monkeypatch):
    tp = Mock()
    sample(tp, monkeypatch)
    rows = bars()
    # 500 窗另有更高价。短窗复核仍看前 250 日。
    rows[0].update(high=15)
    for row in rows[:450]:
        for k in s.OHLC_PRICE_KEYS:
            row[k] *= 2
        row["adj_factor"] = 0.5
    tp._query_records.return_value = rows
    report = s.scan_close(tp, DAY, {}, live=True, astra_network={})
    s.astra._request.assert_called_once()
    prompt = s.astra._request.call_args.args[0]
    series = json.loads(prompt.splitlines()[-1])
    assert all(x not in prompt for x in (DAY, CODE, "样本", "板块"))
    assert len(series) == 251 and series[0] == [-250, 90, 93, 89, 92, 50]
    assert series[-1] == [0, 90, 110, 89, 101, 100]
    assert "_context" not in str(report)
    assert report["hits"][0]["review"]["touch_date"] == DAYS[-21]
    assert report["hits"][0]["review"]["model"] == "gpt-6.3-astra"


@pytest.mark.parametrize(
    "bad",
    [
        answer(touch=True),
        answer(touch=0),
        answer(touch=-79),
        answer(touch=-19),
        answer("不成立", -20),
        "not json",
        '{"verdict":"成立","verdict":"不成立"}',
        '{"verdict":"成立","reason":"随意输出","touch":-20}',
        "[]",
        "null",
        subprocess.TimeoutExpired("private", 20),
        RuntimeError("private"),
    ],
)
def test_failure_preserves_signal_but_never_monitors(monkeypatch, bad):
    tp = Mock()
    sample(tp, monkeypatch)
    if isinstance(bad, Exception):
        s.astra._request.side_effect = bad
    else:
        s.astra._request.return_value = bad
    report = s.scan_close(tp, DAY, {}, live=True, astra_network={})
    assert not report["hits"] and report["gaps"] and "private" not in str(report)
    assert report["records"][0]["signals"]
    assert report["records"][0]["review"]["status"] == "source_failed"


def test_no_call_when_no_signal_or_insufficient_context(monkeypatch):
    tp = Mock()
    sample(tp, monkeypatch)
    rows = bars()
    rows[-151]["vol"] = 0
    tp._query_records.return_value = rows
    result = s.scan_close(tp, DAY, {}, live=True, astra_network={})
    assert result["records"][0]["review"]["status"] == "missing_data" and not result["hits"]
    rows[-1]["close"] = 9
    assert not s.scan_close(tp, DAY, {}, live=True, astra_network={})["hits"]
    s.astra._request.assert_not_called()


@pytest.mark.parametrize("verdict,status", [("不成立", "complete"), ("存疑", "partial")])
def test_live_gate_and_next_day_no_call(monkeypatch, tmp_path, verdict, status):
    tp, sp = Mock(), Mock()
    sample(tp, monkeypatch)
    s.astra._request.return_value = answer(verdict, None)
    monkeypatch.setattr(s, "shanghai_now", lambda: datetime(2026, 12, 11, 20, 15, tzinfo=SHANGHAI_TZ))
    cal = {DAY: True, "2026-12-12": False, "2026-12-13": False, NEXT: True}
    opts = {"live": True, "root": tmp_path, "actor": "codex_automation"}
    result = s.run(tp, None, DAY, "2015", cal, **opts)
    assert result["status"] == status and result["astra"]["approved"] == 0
    root = tmp_path / "scheduled"
    assert verdict in (root / DAY / "2015.md").read_text()
    parent, _ = s.load_close(root, DAY, True)
    assert parent["hits"] == [] and parent["records"][0]["signals"]
    monkeypatch.setattr(s, "shanghai_now", lambda: datetime(2026, 12, 14, 9, 35, tzinfo=SHANGHAI_TZ))
    assert s.run(tp, sp, NEXT, "0935", cal, **opts)["status"] == status
    sp.get_realtime_quotes.assert_not_called()
    s.astra._request.assert_called_once()
    parent["hits"] = parent["records"]
    digest = s.scanner._canonical_json_sha256(parent)
    (root / DAY / "2015.json").write_text(json.dumps({"report": parent, "sha256": digest}))
    with pytest.raises(ValueError):
        s.load_close(root, DAY, True)


def test_review_budget_does_not_drop_candidates(monkeypatch):
    tp = Mock()
    sample(tp, monkeypatch)
    monkeypatch.setattr(s.astra, "BUDGET", 0)
    report = s.scan_close(tp, DAY, {}, live=True, astra_network={})
    assert not report["hits"] and report["records"][0]["review"]["status"] == "not_run"
    s.astra._request.assert_not_called()


@pytest.mark.parametrize(
    "actor,hour,minute",
    [(None, 20, 15), ("USER", 20, 15), ("codex_automation", 20, 14), ("codex_automation", 20, 45)],
)
def test_live_manual_or_wrong_time_never_calls_api(monkeypatch, tmp_path, actor, hour, minute):
    tp = Mock()
    sample(tp, monkeypatch)
    now = datetime(2026, 12, 11, hour, minute, tzinfo=SHANGHAI_TZ)
    monkeypatch.setattr(s, "shanghai_now", lambda: now)
    opts = {"live": True, "root": tmp_path, "actor": actor, "astra_network": {}}
    if actor is None:
        result = s.run(tp, None, DAY, "2015", {DAY: True}, **opts)
        assert "预览未调用模型" in result["markdown"] and result["astra"]["incomplete"] == 1
    else:
        with pytest.raises(ValueError):
            s.run(tp, None, DAY, "2015", {DAY: True}, **opts)
    s.astra._request.assert_not_called()
    assert not list(tmp_path.iterdir())


def test_unavailable_boards_do_not_report_zero(monkeypatch, tmp_path):
    tp = Mock()
    sample(tp, monkeypatch)
    monkeypatch.setattr(s, "shanghai_now", lambda: datetime(2026, 12, 11, 20, 15, tzinfo=SHANGHAI_TZ))
    monkeypatch.setattr(s, "collect_boards", lambda *_: ([], {}, ["缺榜单"]))
    result = s.run(
        tp, None, DAY, "2015", {DAY: True}, live=True, root=tmp_path, actor="codex_automation"
    )
    assert result["status"] == "source_failed" and result["astra"]["status"] == "not_run"
    assert "candidates" not in result["astra"] and "stocks" not in result
    md = (tmp_path / "scheduled" / DAY / "2015.md").read_text()
    assert "未运行模型" in md and "初筛 0" not in md
    s.astra._request.assert_not_called()


def test_other_collection_finishes_before_model_timeout(monkeypatch):
    tp = Mock()
    sample(tp, monkeypatch)
    events = []

    def timeout(*args):
        events.append("model")
        raise subprocess.TimeoutExpired("model", 1)

    s.astra._request.side_effect = timeout
    data = s.scan_close(
        tp, DAY, {}, live=True, astra_network={}, before_review=lambda: events.append("collection")
    )
    assert events == ["collection", "model"] and data["gaps"] and not data["hits"]


@pytest.mark.parametrize("elapsed", [0, 61])
def test_review_shares_deadline_with_earlier_collection(monkeypatch, tmp_path, elapsed):
    tp = Mock()
    sample(tp, monkeypatch)
    monkeypatch.setattr(s, "shanghai_now", lambda: datetime(2026, 12, 11, 20, 44, tzinfo=SHANGHAI_TZ))
    monkeypatch.setattr(s, "monotonic", lambda: 100)
    monkeypatch.setattr("services.course_daily_history.monotonic", lambda: 100)
    monkeypatch.setattr(s.astra, "monotonic", lambda: 100)

    def other_job():
        monkeypatch.setattr(s.astra, "monotonic", lambda: 100 + elapsed)

    result = s.run(
        tp,
        None,
        DAY,
        "2015",
        {DAY: True},
        live=True,
        root=tmp_path,
        actor="codex_automation",
        before_review=other_job,
    )
    if elapsed:
        s.astra._request.assert_not_called()
        assert result["status"] == "partial" and result["astra"]["incomplete"] == 1
    else:
        assert s.astra._request.call_args.args[1] == 60
        assert result["astra"]["approved"] == 1
