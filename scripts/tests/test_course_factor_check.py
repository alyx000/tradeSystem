"""课程模型的事后相对价格核验，模拟数据无联网。"""
from functools import partial
from types import SimpleNamespace
from unittest.mock import Mock

import pandas as pd
import pytest

from providers.base import DataResult
from services import course_model_scanner as scanner
from services.chip_distribution import fetch_stock_cyq_bars
from services.course_factor_check import verify_flat_window

CODE = "600123.SH"
DAYS = ["2025-05-06", "2025-05-07", "2025-05-08", "2025-05-09"]
ERROR = f"adj_factor 同日记录冲突: {CODE} {DAYS[2]}，同日证据与所有区间值均不一致"


@pytest.fixture
def case():
    bars = [dict(ts_code=CODE, trade_date=d, pre_close=9+i, open=9+i, low=8+i,
                 high=11+i, close=10+i) for i, d in enumerate(DAYS)]
    refs = [dict(r, trade_date=r["trade_date"].replace("-", ""),
                 adj_factor=1.0126 if i == 3 else 1.0121,
                 **{k+"_qfq": r[k] for k in ("open", "high", "low", "close")})
            for i, r in enumerate(bars)]
    factors = [dict(ts_code=CODE, trade_date=d, adj_factor=1.0126) for d in DAYS]
    factors += [dict(factors[i], adj_factor=1.012) for i in (1, 2)]
    provider = Mock()
    provider.get_stock_daily_range.return_value = DataResult(data=bars, source="tushare:daily")
    provider.get_stock_adj_factor_range.return_value = DataResult(data=None, error=ERROR, source="tushare")
    provider._query_records.side_effect = lambda api, **kw: {"stk_factor": refs, "adj_factor": factors}[api]
    evidence = Mock()
    evidence.for_stock.return_value = (1.0121, "certified")
    provider.pro.daily_basic.return_value = pd.DataFrame([dict(r, turnover_rate_f=4) for r in bars])
    verifier = partial(verify_flat_window, day_evidence=evidence, calendar_loader=lambda *_: dict.fromkeys(DAYS, True))
    return SimpleNamespace(tp=provider, evidence=evidence, refs=refs, factors=factors, bars=bars, verifier=verifier)


def _fetch(case):
    return fetch_stock_cyq_bars(case.tp, CODE, end_date=DAYS[-1], conflict_verifier=case.verifier)


def test_only_retrospective_prices_verified(case):
    with pytest.raises(RuntimeError, match="同日记录冲突"):
        fetch_stock_cyq_bars(case.tp, CODE, end_date=DAYS[-1])
    case.tp._query_records.assert_not_called()
    case.factors.reverse()
    rows, meta = _fetch(case)
    assert [r["close"] for r in rows] == [10, 11, 12, 13]
    case.tp._factor_day_evidence.for_stock.assert_not_called()
    check = meta["factor_verification"]
    assert check["days"] == 4 and check["relative_multiplier"] == 1
    assert [r["trade_date"] for r in check["conflicts"]] == DAYS[1:3]
    assert all(r["archived_factor"] == 1.0121 and r["candidates"] == [1.012, 1.0126]
               for r in check["conflicts"])


@pytest.mark.parametrize("change", [
    lambda c: c.refs.pop(),
    lambda c: c.refs.append(c.refs[0]),
    lambda c: c.refs[1].update(ts_code="600124.SH"),
    lambda c: c.refs[0].update(open_qfq=10),
    lambda c: c.refs[1].update(high=20),
    lambda c: c.refs[1].update(adj_factor=1.012),
    lambda c: c.refs[-1].update(adj_factor=1.0121),
    lambda c: c.bars[1].update(pre_close=11),
    lambda c: c.bars.pop(0),
    lambda c: c.factors.pop(1),
    lambda c: c.factors.pop(),
    lambda c: c.factors[1].update(adj_factor=1.0123),
    lambda c: c.factors[1].update(adj_factor=float("nan")),
    lambda c: c.factors.append(dict(c.factors[-1], trade_date=DAYS[-1])),
    lambda c: setattr(c.evidence.for_stock, "side_effect", ValueError("缺历史证据")),
    lambda c: setattr(c.tp.get_stock_adj_factor_range.return_value, "error", "超时"),
])
def test_any_gap_preserves_error(case, change):
    change(case)
    with pytest.raises(RuntimeError, match="复权因子失败"):
        _fetch(case)
    case.tp.pro.daily_basic.assert_not_called()


def test_no_current_or_future_repair(case):
    with pytest.raises(ValueError, match="不适用"):
        case.verifier(case.tp, CODE, DAYS[0], "2099-12-12", case.bars, ERROR)
    case.tp._query_records.assert_not_called()


def test_recheck_not_used_as_intraday_pool(case, monkeypatch):
    monkeypatch.setattr(scanner, "resolve_prev_trade_date", lambda *a, **kw: (DAYS[-2], {}))
    monkeypatch.setattr(scanner, "load_archived_course_model_report", lambda *a, **kw: {
        "report": {"status": "complete", "hits": [], "factor_verifications": [{"ts_code": CODE}]}
    })
    result = scanner.scan_macd_cyq_intraday(case.tp, DAYS[-1], slot="0935",
                                           mode="post", auto_scan_prev=False)
    assert "仅有事后核验版" in result["error"]
    assert result["status"] == "source_failed" and result["prev_pool_source"] == "missing"


def test_price_range_even_when_all_sources_agree(case):
    case.bars[1]["open"] = 100
    case.refs[1].update(open=100, open_qfq=100)
    with pytest.raises(RuntimeError, match="高低价范围"):
        _fetch(case)


@pytest.mark.parametrize("problem", ["code", "duplicate", "missing", "invalid"])
def test_turnover_must_match(case, problem):
    basic = case.tp.pro.daily_basic.return_value
    if problem == "code":
        basic["ts_code"] = "600124.SH"
    elif problem == "duplicate":
        basic.loc[0, "trade_date"] = DAYS[1]
    elif problem == "missing":
        basic.drop(index=0, inplace=True)
    else:
        basic.loc[0, "turnover_rate_f"] = -1
    with pytest.raises(RuntimeError, match="历史复核换手率"):
        _fetch(case)
