from datetime import date, timedelta
from unittest.mock import Mock

import pytest
from providers.base import DataResult
from services import course_0811_close as s
from services import course_0811_rules as rules

DAYS = [(date(2025, 1, 1) + timedelta(days=i)).isoformat() for i in range(rules.HISTORY)]
DAY = DAYS[-1]
CODES = [f"60{i:04}.SH" for i in range(12)]
MEMBERS = {c: "样本" + str(i) for i, c in enumerate(CODES)}
STOCKS = {c: {"name": n, "code": c, "listed": DAYS[0]} for c, n in MEMBERS.items()}
BASIC = "tushare:stock_basic:L+D+P:as_of"


def bar(day, code, close=10, factor=1):
    return {
        "ts_code": code,
        "trade_date": day,
        "open": close - 1,
        "close": close,
        "high": close,
        "low": close - 1,
        "vol": 100,
        "adj_factor": factor,
        "pre_close": 10,
    }


def test_st_delisted_and_identity_gate(monkeypatch):
    monkeypatch.setattr(s, "MIN_UNIVERSE", 2)
    tp = Mock()
    rows = [{"ts_code": c, "name": "样本", "list_date": DAYS[0]} for c in CODES]
    rows[0]["name"] = "*ST样本"
    rows[1]["delist_date"] = DAY
    rows.extend({"ts_code": c, "name": "其他", "list_date": DAYS[0]} for c in ("920001.BJ", "900001.SH"))
    tp.get_stock_universe_as_of.return_value = DataResult(rows, BASIC)
    risk = {"ts_code": CODES[2], "trade_date": DAY}
    tp.get_stock_st.return_value = DataResult([risk], "tushare:stock_st")
    # 后续才戴帽不能改写当日样本，名称优先用当日存档。
    eligible, _ = s.universe(tp, DAY, archived_names={CODES[0]: "原名"})
    assert set(eligible) == {CODES[0], *CODES[3:]}
    assert eligible[CODES[0]]["name"] == "原名"
    tp.get_stock_universe_as_of.assert_called_once_with(DAY, exact_day=True)
    assert CODES[0] in s.universe(tp, DAY)[0]
    risk["trade_date"] = DAYS[-2]
    with pytest.raises(ValueError):
        s.universe(tp, DAY)
    risk["trade_date"] = DAY
    rows.append(rows[-1])
    with pytest.raises(ValueError):
        s.universe(tp, DAY)


def test_cross_section_isolates_corruption():
    tp = Mock()
    rows = [bar(DAY, c) for c in CODES]
    factors = [dict(r) for r in rows]
    rows[0]["high"] = 9
    rows[1]["trade_date"] = DAYS[-2]
    rows.append(rows[2])
    factors[3]["adj_factor"] = 0
    tp.get_market_daily_quotes.return_value = DataResult(rows, "tushare:daily")
    tp.get_adj_factor.return_value = DataResult(factors, "tushare:adj_factor")
    assert set(s.prices(tp, DAY, STOCKS)) == set(CODES[4:])
    tp.get_adj_factor.return_value = DataResult([], "wrong")
    with pytest.raises(ValueError):
        s.prices(tp, DAY, STOCKS)


def test_cannot_compress_suspension_or_replace_missing_with_zero():
    data = {day: {c: bar(day, c) for c in CODES} for day in DAYS[-6:]}
    del data[DAYS[-3]][CODES[1]]
    data[DAY][CODES[3]]["adj_factor"] = 2
    result = s.scan_ladders(DAYS, STOCKS, data)
    assert result["evaluated"] == 10 and result["status"] == "partial"
    data[DAY] = {}
    assert s.scan_ladders(DAYS, STOCKS, data)["status"] == "source_failed"


def test_fixed_five_and_exclusions(monkeypatch):
    board = {"code": "885111.TI", "name": "示例"}
    monkeypatch.setattr(s, "rankings", lambda *_: [board])
    monkeypatch.setattr(s, "_stored", lambda *_: ({"fetched_at": DAY}, MEMBERS))
    monkeypatch.setattr(s, "limit_rows", lambda *_: list(STOCKS.values())[:10])
    stocks = dict(STOCKS)
    stocks[CODES[-1]] = dict(stocks[CODES[-1]], listed=DAYS[-119])
    base = {c: bar(DAYS[-21], c) for c in CODES}
    today = {c: bar(DAY, c, i + 10) for i, c in enumerate(CODES)}
    base[CODES[0]]["adj_factor"] = 0.1
    args = ({"limit_cpt_list": {}}, DAYS, stocks, set(CODES))
    groups, _, gaps = s.discover(*args, {}, today, base)
    assert not gaps and len(groups) == 1
    group = groups[0]
    assert group["start"] == DAYS[-21]
    assert [r["code"] for r in group["top"]] == [CODES[0], CODES[10], CODES[9], CODES[8], CODES[7]]
    today[CODES[3]] = bar(DAY, CODES[3], 500)
    assert not s.discover(*args, {board["code"]: group}, today, base)[0]
    del base[CODES[5]]
    new, evidence, gaps = s.discover(*args, {}, today, base)
    assert not new and gaps and evidence[0]["unknown"] == [CODES[5]]
    monkeypatch.setattr(s, "limit_rows", lambda *_: list(STOCKS.values())[:9])
    assert s.discover(*args, {}, today, base)[2] == []
    monkeypatch.setattr(s, "_stored", lambda *_: (None, None))
    assert s.discover(*args, {}, today, base)[2]


def test_long_history_conflicting_factors_and_discontinuity():
    tp, code = Mock(), CODES[0]
    rows = [bar(d, code) for d in DAYS]
    tp._query_records.return_value = rows + [rows[1]]
    assert len(s.history(tp, code, DAYS, rows[-1])) == len(DAYS)
    tp._query_records.return_value = rows + [dict(rows[1], vol=5)]
    with pytest.raises(ValueError):
        s.history(tp, code, DAYS, rows[-1])
    tp._query_records.return_value = rows[:-5] + rows[-4:]
    assert s.history(tp, code, DAYS, rows[-1]) == [
        {k: r[k] for k in ("trade_date", "open", "close", "high", "low", "adj_factor", "vol")}
        for r in rows[-4:]
    ]
    with pytest.raises(ValueError):
        s.history(tp, code, DAYS, dict(rows[-1], close=11))


def test_missing_latest_bar_requires_same_code_and_verified_previous_snapshot():
    tp, code = Mock(), CODES[0]
    rows = [bar(d, code) for d in DAYS]
    tp._query_records.return_value = rows[:-1]
    snap = {r["trade_date"]: {code: dict(r, code=code)} for r in rows[-2:]}
    tail = s.history(tp, code, DAYS, rows[-1], snapshots=snap)
    assert len(tail) == len(DAYS) and tail[-1]["trade_date"] == DAY
    snap[DAYS[-2]][code]["adj_factor"] = 2
    with pytest.raises(ValueError):
        s.history(tp, code, DAYS, rows[-1], snapshots=snap)


def test_follow_reports_nearest_missing_day_even_for_repeated_seats():
    tp, code = Mock(), CODES[0]
    rows = [bar(d, code) for d in DAYS]
    tp._query_records.return_value = rows[:-1]
    group = {"date": DAYS[-5], "code": "885111.TI", "name": "示例", "top": [STOCKS[code]]}
    waves = s.follow(tp, DAYS, [group, group], {code: rows[-1]}, [], snapshots={})
    assert [r["missing_date"] for r in waves] == [DAY, DAY]
    tp._query_records.assert_called_once()


def test_previous_hit_rebase_and_third_yin():
    code = CODES[0]
    h = {
        "code": code,
        "name": "样本",
        "close": 20,
        "line": 21,
        "floor": 19,
        "yin": 2,
        "first_yin": DAYS[-3],
        "already_crossed": False,
        "broken": False,
    }
    parent = {"ladder": {"hits": [h]}}
    b = {"open": 10, "close": 10.6, "pre_close": 10, "high": 11, "low": 9.5}
    feedback, follow = s.feedback(parent, {code: b})
    assert feedback[0]["line"] == 10.5 and follow[0]["floor"] == 9.5
    b["open"] = 10.7
    feedback, follow = s.feedback(parent, {code: b})
    assert feedback[0]["third_yin"] and not follow
    assert s.feedback(parent, {})[0][0]["gap"]
