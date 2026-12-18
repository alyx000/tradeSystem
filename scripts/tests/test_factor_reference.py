"""区间冲突的第二来源核对。"""
import pytest
from providers.tushare_provider import TushareProvider
from providers.factor_reference import verified_reference

CODE = "600123.SH"
DAYS = ["2026-09-29", "2026-09-30", "2026-10-08"]


@pytest.fixture
def sample(monkeypatch):
    tp = TushareProvider()
    tp._initialized, tp.pro = True, object()
    bars = [dict(ts_code=CODE, trade_date=d, open=10, high=11, low=9, close=10, pre_close=10) for d in DAYS]
    refs = [dict(b, adj_factor=1.001) for b in bars]
    factors = [dict(ts_code=CODE, trade_date=d, adj_factor=1.001 if d != DAYS[1] else 1.0009) for d in DAYS]
    factors.append(dict(factors[1], adj_factor=1.0011))
    monkeypatch.setattr(tp, "_query_records", lambda api, **kw: {
        "daily": bars, "adj_factor": factors, "stk_factor_pro": refs}[api])
    monkeypatch.setattr(tp._factor_day_evidence, "for_stock", lambda *a, **kw: (1.001, "certified"))
    return tp, bars, refs, factors


def test_replacement_keeps_uncontested_nontrading_anchor(sample):
    tp, _, _, factors = sample
    factors.append(dict(ts_code=CODE, trade_date="2026-10-09", adj_factor=1.002))
    r = tp.get_stock_adj_factor_range(CODE, DAYS[0], "2026-10-09")
    assert r.success and r.data[-1] == dict(trade_date="2026-10-09", adj_factor=1.002)


def test_replacement_uses_complete_independent_window(sample):
    tp, _, refs, _ = sample
    refs.append(refs[1].copy())
    r = tp.get_stock_adj_factor_range(CODE, DAYS[0], DAYS[-1])
    assert r.success and "stk_factor_pro" in r.note
    assert r.data == [dict(trade_date=d, adj_factor=1.001) for d in DAYS]


@pytest.mark.parametrize("change", [
    lambda rows: rows.pop(),
    lambda rows: rows[1].update(ts_code="600123.SZ"),
    lambda rows: rows[1].update(trade_date="2026-10-09"),
    lambda rows: rows[1].update(close=10.01),
    lambda rows: rows[1].update(adj_factor=1.0009),
    lambda rows: rows.append(dict(rows[0], adj_factor=1.1)),
    lambda rows: rows[0].update(adj_factor=float("nan")),
    lambda rows: rows[0].update(adj_factor=0.05),
])
def test_unsafe_replacement_keeps_failure(sample, change):
    tp, _, refs, _ = sample
    change(refs)
    r = tp.get_stock_adj_factor_range(CODE, DAYS[0], DAYS[-1])
    assert not r.success and "同日记录冲突" in r.error


def test_absent_date_only_skipped_when_both_sources_have_no_bar(sample, monkeypatch):
    tp, bars, refs, _ = sample
    def missing(*args, **kwargs):
        raise ValueError("历史扫描日当时没有可见的同日因子证据")
    monkeypatch.setattr(tp._factor_day_evidence, "for_stock", missing)
    bars.pop(1)
    assert not tp.get_stock_adj_factor_range(CODE, DAYS[0], DAYS[-1]).success
    refs.pop(1)
    r = tp.get_stock_adj_factor_range(CODE, DAYS[0], DAYS[-1])
    assert r.success and [x["trade_date"] for x in r.data] == [DAYS[0], DAYS[2]]
    assert "无日线" in r.note


def test_monthly_reference_requires_independent_exact_match(sample):
    from types import SimpleNamespace
    from services.monthly_pattern.fact_backfill_service import _verify_month_anchor
    tp, bars, refs, factors = sample
    reg = SimpleNamespace(get_provider=lambda _: tp)
    refs.pop()
    raw = dict(adj_factor=1.001)
    args = (None, reg, "600123", DAYS[1], DAYS[2], bars[:2], factors[:2], raw)
    aligned, _, check = _verify_month_anchor(*args)
    assert aligned[-1]["adj_factor"] == 1.001 and check["original_last"] == 1.0009
    refs[1]["adj_factor"] = 1.002
    with pytest.raises(ValueError):
        _verify_month_anchor(*args)


def test_monthly_gap_requires_both_date_receipts(sample, monkeypatch):
    from types import SimpleNamespace
    from services.monthly_pattern import fact_backfill_service as service
    tp, bars, refs, factors = sample
    reg = SimpleNamespace(get_provider=lambda _: tp)
    refs.pop()
    month_end = "2026-10-31"
    for r in (refs, bars, factors):
        for i in range(2):
            r[i]["trade_date"] = f"2026-10-{20+i}"
    raw = dict(adj_factor=1.01)
    args = (None, reg, "600123", month_end, "2026-12-01", bars[:2],
            factors[:2]+[dict(trade_date=month_end, adj_factor=1.01)], raw)
    receipts = {month_end: {CODE: 1.01}}
    monkeypatch.setattr(service, "interface_factors", lambda day, *a, **kw: (receipts.get(day, {}), day))
    with pytest.raises(ValueError):
        service._verify_month_anchor(*args)
    receipts["2026-10-21"] = {CODE: 1.001}
    factors, view, proof = service._verify_month_anchor(*args)
    assert raw["adj_factor"] == proof["monthly_factor"] == 1.01
    assert view is raw and factors[-1]["adj_factor"] == 1.01
    assert factors[-2]["adj_factor"] == proof["last_factor"] == 1.001


@pytest.mark.parametrize("change", ["valid", "cash", "late", "stock", "duplicate", "candidate", "quote", "prior"])
def test_suspended_cash_ex_date_requires_unique_exact_proof(monkeypatch, change):
    from providers.factor_reference import confirmed_cash_ex_date
    from providers import adj_factor_evidence
    prev, ex, day, following = "2026-06-11", "2026-06-26", "2026-06-29", "2026-06-30"
    tp = TushareProvider()
    events = [dict(ts_code=CODE, imp_ann_date="20260622", div_proc="实施", cash_div_tax=0.25,
                   stk_div=0, ex_date=ex, record_date="20260625")]
    bars = [dict(close=46.82), dict(pre_close=46.57), dict(close=66)]
    ref = {prev: 1.054, day: 1.0597, following: 1.0597}
    candidates = {1.0596, 1.0597}
    if change == "cash":
        events[0]["cash_div_tax"] = 0.24
    if change == "late":
        events[0]["imp_ann_date"] = "20260630"
    if change == "stock":
        events[0]["stk_div"] = 0.2
    if change == "duplicate":
        events.append(events[0].copy())
    if change == "candidate":
        candidates.remove(1.0597)
    if change == "quote":
        bars[1]["pre_close"] = 46.56
    monkeypatch.setattr(tp, "_query_records", lambda *a, **kw: events)
    monkeypatch.setattr(adj_factor_evidence, "interface_factors",
                        lambda *a: ({} if change == "prior" else {CODE: 1.054}, "certified"))
    proof = confirmed_cash_ex_date(tp, CODE, day, following, bars, ref, 1.054, candidates)
    assert bool(proof) == (change == "valid")
