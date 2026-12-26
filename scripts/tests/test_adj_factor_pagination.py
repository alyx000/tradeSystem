from unittest.mock import Mock

import pandas as pd
import pytest

from providers.base import DataResult
from providers.tushare_provider import TushareProvider


def row(code, factor=1):
    return dict(ts_code=code, trade_date='20261023', adj_factor=factor)


def provider(pages):
    p = TushareProvider.__new__(TushareProvider)
    p.pro = object()
    p._initialized = True
    calls = []
    def query(api, **params):
        calls.append(params)
        return pages[len(calls)-1]
    p._query_records = query
    return p, calls


def test_pagination_reads_past_short_page_and_ends_at_empty():
    p, calls = provider([[row('A')], [row('B')], []])
    result = p.get_adj_factor('2026-10-23')
    assert result.success and len(result.data) == 2
    assert [c['offset'] for c in calls] == [0, 1, 2]
    assert all(c['limit'] == 5000 for c in calls)


@pytest.mark.parametrize('pages', [
    [[row('A'), row('A')]],
    [[row('A')], [row('A')]],
    [[dict(ts_code='A', trade_date='20261022', adj_factor=1)]],
    [[row('A', 0)]], [[row('A', float('nan'))]],
])
def test_invalid_page_never_returns_partial_success(pages):
    p, _ = provider(pages)
    result = p.get_adj_factor('2026-10-23')
    assert not result.success and result.data is None


def test_failure_after_first_page_returns_error():
    p, _ = provider([[row('A')]])
    result = p.get_adj_factor('2026-10-23')
    assert not result.success and result.data is None


def test_pagination_bound():
    p, calls = provider([[row(str(i))] for i in range(20)])
    result = p.get_adj_factor('2026-10-23')
    assert not result.success and len(calls) == 20


_DAY = "2026-12-25"
_A, _B = "000001.SZ", "600001.SH"


def _recheck_provider():
    tp = TushareProvider({})
    tp.pro = Mock(_timeout=20)
    tp._initialized = True
    return tp


def _factor(code, value=1):
    return dict(ts_code=code, trade_date="20261225", adj_factor=value)


def test_adj_factor_first_pass_stalled_duplicate_page_triggers_clean_repage(monkeypatch):
    tp = _recheck_provider()
    monkeypatch.setattr("utils.market_coverage.check_exchanges", lambda *a: None)
    tp.get_stock_universe_as_of = Mock(return_value=DataResult([{"ts_code": _A}, {"ts_code": _B}], "test"))

    def query(api, **kw):
        if kw["limit"] == 5000:
            # 模拟镜像回卷：页 0 返 A，页 1 全是已出现且完全一致的 A（无新增进展）。
            return [_factor(_A)] if kw["offset"] in (0, 1) else []
        return [_factor(_A), _factor(_B)] if kw["offset"] == 0 else []

    tp._query_records = Mock(side_effect=query)
    res = tp.get_adj_factor(_DAY)
    assert res.success and res.data == [_factor(_A), _factor(_B)]
    assert "首批重复" in res.note


def test_adj_factor_full_page_boundary_triggers_recheck(monkeypatch):
    tp = _recheck_provider()
    monkeypatch.setattr("utils.market_coverage.check_exchanges", lambda *a: None)
    rows_5000 = [_factor(f"{i:06d}.SZ") for i in range(5000)]
    extra_tail = [_factor("920001.BJ")]
    full = rows_5000 + extra_tail
    tp.get_stock_universe_as_of = Mock(return_value=DataResult([{"ts_code": r["ts_code"]} for r in full], "test"))

    def query(api, **kw):
        if kw["limit"] == 5000:
            return rows_5000 if kw["offset"] == 0 else []
        return full[kw["offset"]:kw["offset"] + kw["limit"]]

    tp._query_records = Mock(side_effect=query)
    res = tp.get_adj_factor(_DAY)
    assert res.success and len(res.data) == 5001
    assert "首批满页 5000 行" in res.note


def test_adj_factor_recheck_allows_verified_delisted_within_one_percent(monkeypatch):
    tp = _recheck_provider()
    monkeypatch.setattr("utils.market_coverage.check_exchanges", lambda *a: None)
    listed = [f"{600000 + i:06d}.SH" for i in range(100)]
    delisted_code = "601059.SH"
    second = [_factor(c) for c in listed] + [_factor(delisted_code)]
    first = [_factor(listed[0]), _factor(listed[0])]
    tp.get_stock_universe_as_of = Mock(return_value=DataResult([{"ts_code": c} for c in listed], "test"))
    tp._query_records = Mock(side_effect=lambda api, **kw:
        [] if kw["offset"] else (first if kw["limit"] == 5000 else second))
    tp.pro.stock_basic.side_effect = [
        pd.DataFrame([{"ts_code": delisted_code, "list_date": "20230201", "delist_date": "20261019", "list_status": "D"}]),
        pd.DataFrame(),
    ]
    res = tp.get_adj_factor(_DAY)
    assert res.success and len(res.data) == 101
    assert "含已退市证券 1 只" in res.note


@pytest.mark.parametrize("case", ["unknown_extra", "not_yet_delisted", "over_one_percent", "delisted_fetch_error"])
def test_adj_factor_recheck_rejects_unverified_or_excess_extra_codes(monkeypatch, case):
    tp = _recheck_provider()
    monkeypatch.setattr("utils.market_coverage.check_exchanges", lambda *a: None)
    listed_n = 50 if case == "over_one_percent" else 100
    listed = [f"{600000 + i:06d}.SH" for i in range(listed_n)]
    extra_code = "601059.SH"
    second = [_factor(c) for c in listed] + [_factor(extra_code)]
    first = [_factor(listed[0]), _factor(listed[0])]
    tp.get_stock_universe_as_of = Mock(return_value=DataResult([{"ts_code": c} for c in listed], "test"))
    tp._query_records = Mock(side_effect=lambda api, **kw:
        [] if kw["offset"] else (first if kw["limit"] == 5000 else second))
    if case == "unknown_extra":
        tp.pro.stock_basic.side_effect = [pd.DataFrame()]
    elif case == "not_yet_delisted":
        tp.pro.stock_basic.side_effect = [
            pd.DataFrame([{"ts_code": extra_code, "list_date": "20230201", "delist_date": "20261228", "list_status": "D"}]),
            pd.DataFrame(),
        ]
    elif case == "over_one_percent":
        tp.pro.stock_basic.side_effect = [
            pd.DataFrame([{"ts_code": extra_code, "list_date": "20230201", "delist_date": "20261019", "list_status": "D"}]),
            pd.DataFrame(),
        ]
    elif case == "delisted_fetch_error":
        tp.pro.stock_basic.side_effect = RuntimeError("network")
    res = tp.get_adj_factor(_DAY)
    assert not res.success and res.data is None


def test_adj_factor_recheck_with_long_deadline_and_mirror_client_reuses_delisted_snapshot(monkeypatch):
    from time import monotonic
    from providers.tushare_transport import TushareMirrorClient

    monkeypatch.setattr("utils.market_coverage.check_exchanges", lambda *a: None)
    past_delisted = "601059.SH"
    same_day_delisted = "601198.SH"  # delist_date == DAY 当日退市边界
    # 200 只在市 SH + 2 只退市（2/202 < 1%）。
    listed = [f"{600000 + i:06d}.SH" for i in range(200)]
    all_factors = [_factor(c) for c in listed] + [_factor(past_delisted), _factor(same_day_delisted)]

    stock_basic_d_calls = []
    timeouts = []

    def fake_post(url, json, timeout):
        timeouts.append(timeout)
        api = json["api_name"]
        params = json["params"]
        fields, items = [], []
        if api == "adj_factor":
            fields = ["ts_code", "trade_date", "adj_factor"]
            if params["limit"] == 5000:
                src = [_factor(listed[0]), _factor(listed[0])] if params["offset"] == 0 else []
            else:
                src = all_factors if params["offset"] == 0 else []
            items = [[r[k] for k in fields] for r in src]
        elif api == "stock_basic":
            fields = ["ts_code", "symbol", "name", "area", "industry", "market", "list_date", "delist_date", "list_status"]
            st = params["list_status"]
            if st == "D":
                stock_basic_d_calls.append(params["offset"])
            if params["offset"] == 0:
                if st == "L":
                    items = [[c, c[:6], c, "", "", "", "20200101", "", "L"] for c in listed]
                elif st == "D":
                    items = [
                        [past_delisted, "601059", "退1", "", "", "", "20230201", "20261019", "D"],
                        [same_day_delisted, "601198", "退2", "", "", "", "20150226", "20261225", "D"],
                    ]
                else:
                    items = []
        resp = Mock()
        resp.raise_for_status = Mock()
        resp.json.return_value = {"code": 0, "data": {"fields": fields, "items": items}}
        return resp

    monkeypatch.setattr("providers.tushare_transport.requests.post", fake_post)
    tp = TushareProvider({})
    tp.pro = TushareMirrorClient("test-token", timeout=30)
    tp._initialized = True
    # 模拟长 deadline（如 course_0823 传入 > 30s）。
    res = tp.get_adj_factor(_DAY, deadline=monotonic() + 120)
    assert res.success and len(res.data) == 202
    assert "含已退市证券 2 只" in res.note
    assert timeouts and all(0 < t <= 30 for t in timeouts)
    # 仅在 get_stock_universe_as_of 内分页拉过一次 D 列表（offset=0 与结束空页），未重复拉取。
    assert stock_basic_d_calls == [0, 2]


def test_adj_factor_rejects_second_pass_stalled_dup_and_first_pass_dup_then_conflict(monkeypatch):
    tp = _recheck_provider()
    monkeypatch.setattr("utils.market_coverage.check_exchanges", lambda *a: None)
    tp.get_stock_universe_as_of = Mock(return_value=DataResult([{"ts_code": _A}, {"ts_code": _B}], "test"))
    # 首轮同页先重复后冲突：绝不进入第二轮复查。
    tp._query_records = Mock(return_value=[_factor(_A), _factor(_A), _factor(_A, 3)])
    assert not tp.get_adj_factor(_DAY).success
    assert tp._query_records.call_count == 1

    # 第二轮 retry=True 遇整页重复无进展：严格拒绝。
    def second_stalled(api, **kw):
        if kw["limit"] == 5000:
            return [_factor(_A), _factor(_A)] if kw["offset"] == 0 else []
        return [_factor(_A)] if kw["offset"] in (0, 1) else []

    tp._query_records = Mock(side_effect=second_stalled)
    assert not tp.get_adj_factor(_DAY).success


def test_adj_factor_recheck_cannot_miss_listed_stock(monkeypatch):
    tp = _recheck_provider()
    monkeypatch.setattr("utils.market_coverage.check_exchanges", lambda *a: None)
    tp.get_stock_universe_as_of = Mock(
        return_value=DataResult([{"ts_code": _A}, {"ts_code": _B}, {"ts_code": "600456.SH"}], "test")
    )
    tp._query_records = Mock(side_effect=lambda api, **kw:
        [] if kw["offset"] else ([_factor(_A), _factor(_A)] if kw["limit"] == 5000 else [_factor(_A), _factor(_B)]))
    assert not tp.get_adj_factor(_DAY).success


@pytest.mark.parametrize("case", ["wrong_status", "delist_before_list", "dup_code", "timeout"])
def test_delisted_codes_as_of_validation_guards(monkeypatch, case):
    from time import monotonic
    tp = _recheck_provider()
    if case == "timeout":
        with pytest.raises(TimeoutError):
            tp._delisted_codes_as_of("20261225", monotonic() - 1)
        return
    if case == "wrong_status":
        rows = [{"ts_code": "601059.SH", "list_date": "20230201", "delist_date": "20261019", "list_status": "L"}]
    elif case == "delist_before_list":
        rows = [{"ts_code": "601059.SH", "list_date": "20261020", "delist_date": "20261019", "list_status": "D"}]
    else:
        row = {"ts_code": "601059.SH", "list_date": "20230201", "delist_date": "20261019", "list_status": "D"}
        rows = [row, row]
    tp.pro.stock_basic.side_effect = [pd.DataFrame(rows), pd.DataFrame()]
    with pytest.raises(ValueError):
        tp._delisted_codes_as_of("20261225", monotonic() + 10)


def test_delisted_stock_does_not_fill_exchange_coverage():
    tp = _recheck_provider()
    active = {f"{i:06d}.{ex}" for ex, n in (("BJ", 199), ("SZ", 2551), ("SH", 2250)) for i in range(n)}
    tp._factor_pages = Mock(side_effect=[({}, 5000), ({c: _factor(c) for c in active | {"890000.BJ"}}, 5001)])
    tp.get_stock_universe_as_of = Mock(return_value=DataResult([{"ts_code": c} for c in active], "test"))
    tp._delisted_codes_as_of = Mock(return_value={"890000.BJ"})
    res = tp.get_adj_factor(_DAY)
    assert not res.success and "BJ=199" in res.error
