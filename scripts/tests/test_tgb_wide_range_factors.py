"""宽幅震荡的上市首日因子缺口。使用隔离的当日截面和来源回包。"""
import ast
import math
import sys
from types import SimpleNamespace

import pandas as pd
import pytest

from tools import tgb_wide_range_prepare as prepare
from tools.tgb_wide_range_factors import (RAW_LISTING_QUOTES, carry_listing_quotes, checked_listing_gaps,
                                          complete_listing_factors, verification_history)


DAY = "2026-12-31"
COMPACT = "20261231"
IPO = "920316.BJ"


def primary_attempt(n=1):
    return repr(("get_adj_factor", (DAY,), n, True, "tushare:adj_factor", 4000, DAY + "T20:00:08+08:00")) + "\n"


@pytest.fixture
def sample(tmp_path):
    codes = [f"{i:06d}.SZ" for i in range(1, 4001)]
    quotes = pd.DataFrame(dict(ts_code=[*codes, IPO], trade_date=DAY,
                               open=13., high=15., low=12., close=14., vol=250., amount=345.))
    factors = pd.DataFrame(dict(ts_code=codes, trade_date=COMPACT, adj_factor=1.08))
    basic = pd.DataFrame(dict(ts_code=[*codes, IPO], list_date=["20210401"] * len(codes) + [COMPACT]))
    reference = dict(quotes.iloc[-1], trade_date=COMPACT, adj_factor=2.5)
    calls = []
    responses = {"stk_factor_pro": [reference], "daily": [quotes.iloc[-1].to_dict()]}
    (tmp_path / "attempts.txt").write_text(primary_attempt())

    def query(api, **params):
        calls.append((api, params))
        result = responses[api]
        if isinstance(result, Exception):
            raise result
        return result

    tp = SimpleNamespace(_query_records=query)
    return SimpleNamespace(
        f=quotes, af=factors, basic=basic, hist=pd.DataFrame({"ts_code": codes}), frames=[],
        reg=SimpleNamespace(get_provider=lambda name: tp if name == "tushare" else None),
        root=tmp_path, receipt=[("get_adj_factor", str((DAY,)), "tushare:adj_factor", 1)],
        reference=reference, calls=calls, responses=responses,
    )


COLLECTOR = prepare.MARKER + """
ok=legacy_match and ma30_pass
if True:
 for d in dates:
  af.to_pickle(root/('factor-raw-'+d+'.pkl'));f.to_pickle(root/('quote-raw-'+d+'.pkl'));pd.to_pickle(receipt,root/'source_receipt.pkl')
  f=f.merge(af[['ts_code','adj_factor']],on='ts_code',how='left',validate='one_to_one')
  assert f.adj_factor.map(math.isfinite).all() and f.adj_factor.gt(0).all()
  f.to_pickle(root/('market-'+d+'.pkl'));frames.append(f)
 basic=pd.DataFrame(call(reg,'get_stock_basic_list',T));assert not basic.ts_code.duplicated().any();basic.to_pickle(root/'basic.pkl')
"""


def collect(sample):
    source = prepare.collection_script(COLLECTOR)
    assert prepare.collection_script(source) == source
    basic_calls = []

    def call(*args):
        basic_calls.append(args)
        return sample.basic

    namespace = dict(vars(sample), math=math, dates=[DAY], pd=pd, T=DAY, call=call,
                     legacy_match=True, ma30_pass=True)
    exec(compile(source, "collect.py", "exec"), namespace)
    assert len(basic_calls) == 1
    carry_listing_quotes(namespace["f"], sample.hist, sample.root, namespace["listing_gaps"])
    return namespace["f"]


def resolve(sample):
    return complete_listing_factors(DAY, sample.f, sample.af, sample.basic, (sample.hist, *sample.frames),
                                    sample.reg, sample.receipt, sample.root)


def test_prepared_collector_fills_confirmed_ipo_before_join_once(sample):
    result = collect(sample)
    assert len(result) == len(sample.f) and result.adj_factor.iloc[-1] == 2.5
    pd.testing.assert_frame_equal(pd.read_pickle(sample.root / f"market-{DAY}.pkl"), result)
    assert result.adj_factor.iloc[:-1].eq(1.08).all()
    assert len(sample.calls) == 1
    api, params = sample.calls[0]
    assert api == "stk_factor_pro" and params["ts_code"] == IPO
    assert params["start_date"] == params["end_date"] == COMPACT
    assert "adj_factor" in params["fields"]
    pd.testing.assert_frame_equal(pd.read_pickle(sample.root / f"factor-market-{DAY}.pkl"), sample.af)
    assert len(pd.read_pickle(sample.root / f"factor-raw-{DAY}.pkl")) == len(sample.f)
    assert "stk_factor_pro" in str(pd.read_pickle(sample.root / "source_receipt.pkl"))
    assert IPO in (sample.root / "attempts.txt").read_text()


def test_normal_collection_does_not_call_or_add_files(sample):
    sample.af.loc[len(sample.af)] = [IPO, COMPACT, 1.22]
    result = collect(sample)
    assert result.adj_factor.iloc[-1] == 1.22
    assert not sample.calls and (sample.root / "attempts.txt").read_text() == primary_attempt()
    assert not (sample.root / f"factor-market-{DAY}.pkl").exists()


@pytest.mark.parametrize("change", [
    {"ts_code": "920315.BJ"}, {"code": "920315.BJ"}, {"trade_date": "20261230"},
    {"trade_date": "20270104"}, {"adj_factor": None}, {"adj_factor": math.nan},
    {"adj_factor": math.inf}, {"adj_factor": 0}, {"adj_factor": -1}, {"adj_factor": True},
    {"open": 12.99}, {"close": 14.01}, {"high": 15.01}, {"low": 11.99},
])
def test_bad_reference_keeps_original_and_does_not_generate_market(sample, change):
    sample.reference.update(change)
    with pytest.raises(ValueError, match="source_failed.*920316.BJ"):
        collect(sample)
    assert len(sample.calls) == 1
    assert ast.literal_eval((sample.root / "attempts.txt").read_text().splitlines()[-1])[3] is False
    assert not (sample.root / f"market-{DAY}.pkl").exists()
    pd.testing.assert_frame_equal(pd.read_pickle(sample.root / f"factor-raw-{DAY}.pkl"), sample.af)


@pytest.mark.parametrize("response", ["repeat", "conflict", "error"])
def test_no_reference_or_ambiguous_source_fails_safely(sample, response):
    sample.responses["stk_factor_pro"] = {
        "repeat": [sample.reference] * 2,
        "conflict": [sample.reference, dict(sample.reference, adj_factor=2.1)],
        "error": RuntimeError("upstream-private-message"),
    }[response]
    with pytest.raises(ValueError, match="source_failed") as exc:
        collect(sample)
    assert "upstream-private-message" not in str(exc.value) + (sample.root / "attempts.txt").read_text()
    assert len(sample.calls) == 1 and len(sample.receipt) == 1


def test_verified_listing_without_factor_stays_in_raw_coverage_but_outside_price_history(sample):
    sample.responses["stk_factor_pro"] = []
    result = collect(sample)
    assert [name for name, _ in sample.calls] == ["stk_factor_pro", "daily"]
    raw = pd.read_pickle(sample.root / f"quote-raw-{DAY}.pkl")
    pd.testing.assert_frame_equal(raw, sample.f)
    assert len(raw) == len(result) + 1 and set(raw.ts_code) - set(result.ts_code) == {IPO}
    assert result.adj_factor.notna().all()
    assert IPO not in set(pd.read_pickle(sample.root / f"factor-raw-{DAY}.pkl").ts_code)
    evidence = pd.read_csv(sample.root / f"listing-gaps-{DAY}.csv")
    assert evidence.ts_code.tolist() == [IPO] and evidence.status.tolist() == ["sample_insufficient"]
    assert evidence.trade_date.tolist() == [DAY] and evidence.list_date.tolist() == [DAY]
    assert evidence.close.tolist() == [14.]


@pytest.mark.parametrize("change", ["empty", "duplicate", "other_code", "other_day",
                                    "open", "close", "high", "low", "vol", "amount"])
def test_absent_factor_needs_exact_independent_listing_quote(sample, change):
    sample.responses["stk_factor_pro"] = []
    rows = sample.responses["daily"]
    if change == "empty":
        rows.clear()
    elif change == "duplicate":
        rows.append(rows[0])
    elif change == "other_code":
        rows[0]["ts_code"] = "920317.BJ"
    elif change == "other_day":
        rows[0]["trade_date"] = "2026-12-30"
    else:
        rows[0][change] += .01
    with pytest.raises(ValueError, match="source_failed"):
        collect(sample)
    assert [name for name, _ in sample.calls] == ["stk_factor_pro", "daily"]
    assert not (sample.root / f"market-{DAY}.pkl").exists()


def test_missing_factor_does_not_exempt_a_second_listing_day(sample):
    sample.basic.loc[4000, "list_date"] = "20261230"
    sample.responses["stk_factor_pro"] = []
    with pytest.raises(ValueError, match="上市首日"):
        collect(sample)
    assert not sample.calls


@pytest.mark.parametrize("damage", ["listing", "prior", "gap", "missing", "price", "factor", "scope", "raw"])
def test_recheck_rejects_tampered_listing_evidence(sample, damage):
    sample.responses["stk_factor_pro"] = []
    daily = collect(sample)
    run = sample.root
    assert checked_listing_gaps(run, DAY, daily) == [IPO]
    csv = run / f"listing-gaps-{DAY}.csv"
    if damage == "listing":
        sample.basic.loc[4000, "list_date"] = "20261015"
        sample.basic.to_pickle(run / "basic.pkl")
    elif damage == "prior":
        daily.loc[len(daily)] = dict(daily.iloc[0], ts_code=IPO, trade_date="2026-12-30")
    elif damage == "gap":
        csv.write_text(csv.read_text().replace(IPO, "920317.BJ"))
    elif damage == "missing":
        csv.unlink()
    elif damage == "price":
        pd.to_pickle([dict(sample.reference, close=15.)], run / f"listing-daily-{DAY}-{IPO}.pkl")
    elif damage == "factor":
        pd.to_pickle([sample.reference], run / f"factor-reference-{DAY}-{IPO}.pkl")
    elif damage == "scope":
        daily = daily.iloc[1:]
    elif damage == "raw":
        daily.attrs[RAW_LISTING_QUOTES][0]["amount"] += 1
    with pytest.raises(ValueError):
        checked_listing_gaps(run, DAY, daily)


def test_dated_audit_shows_complete_denominator_and_excludes_ipo_only_from_calculation(sample):
    sample.responses["stk_factor_pro"] = []
    run = sample.root / "data/reports/tgb-wide-range/runs" / DAY
    run.mkdir(parents=True)
    (sample.root / "attempts.txt").rename(run / "attempts.txt")
    sample.root = run
    daily = collect(sample)
    namespace = dict(r=run, day=DAY, T=DAY, a=daily, q=sample.f.set_index("ts_code"),
                     af=sample.af, counts={}, meta={}, s=pd.DataFrame({"code": daily.ts_code}),
                     base=pd.DataFrame({"code": []}))
    recheck = """# factor-raw-
assert q.index.is_unique and len(q) == 4000
"""
    code = prepare.recheck_script(recheck)
    assert prepare.recheck_script(code) == code
    exec(code, namespace)
    namespace.update(q=daily)
    audit = """# factor-raw-
latest = set(q.ts_code)
def status(code):
    return 'missing_quote' if code not in latest else 'other'
summary = f'目标日 {len(q)} 条行情与同日 {len(af)} 条唯一因子有效联结率100%'
(r / 'verification.txt').write_text(str(meta))
"""
    patched = prepare._audit_coverage(audit)
    assert prepare._audit_coverage(patched) == patched
    exec(patched, namespace)
    assert namespace["status"](IPO) == "sample_insufficient"
    assert namespace["counts"][IPO] == 1
    assert namespace["meta"] == dict(status="partial", factor_coverage="partial", market_rows=4001,
                                     matched_rows=4000, ipo_factor_gap_codes=IPO)
    assert "4000/4001" in namespace["summary"] and "100%" not in namespace["summary"]
    assert IPO not in set(daily.ts_code)


def test_ipo_market_return_is_present_in_industry_and_raw_crosschecks_only(sample):
    sample.responses["stk_factor_pro"] = []
    sample.f["pct_chg"] = 3.0
    daily = collect(sample)
    code = "q=pd.read_pickle(r/('market-'+day+'.pkl')).set_index('ts_code')"
    env = dict(r=sample.root, day=DAY, pd=pd)
    source = prepare.sector_script(code)
    assert prepare.sector_script(source) == source
    exec(source, env)
    assert env["q"].at[IPO, "pct_chg"] == 3.0
    later = daily.head(100).copy()
    later["trade_date"] = pd.bdate_range("2027-01-04", periods=100).strftime("%Y-%m-%d")
    later["ts_code"] = IPO
    rolled = pd.concat([daily, later], ignore_index=True)
    carry_listing_quotes(rolled, daily, sample.root, {})
    rolled.to_pickle(sample.root / "daily.pkl")
    verify = "a=pd.read_pickle(root/'daily.pkl');receipts=[]\nT=a.trade_date.max()"
    view = prepare.verification_script(verify)
    assert view == prepare.verification_script(view)
    env.update(root=sample.root)
    exec(view, env)
    raw = env["a"].loc[lambda x: x.ts_code == IPO]
    assert len(raw) == 101 and raw.iloc[0].trade_date == DAY and raw.iloc[0].amount == 345.
    assert "adj_factor" not in raw
    assert rolled.ts_code.eq(IPO).sum() == 100
    assert rolled.adj_factor.notna().all()
    expired = later.copy()
    carry_listing_quotes(expired, rolled, sample.root, {})
    assert RAW_LISTING_QUOTES not in expired.attrs
    assert verification_history(expired) is expired


@pytest.mark.parametrize("damage", [
    "quote_duplicate", "factor_duplicate", "factor_invalid", "short", "factor_day",
    "quote_day", "non_ipo", "prior_history", "duplicate_basic", "missing_basic", "sealed",
    "wrong_alias", "wrong_symbol",
    "unknown_attempts", "other_source", "exhausted", "many_gaps",
])
def test_not_a_confirmed_ipo_gap_or_no_remaining_attempts(sample, damage):
    if damage == "quote_duplicate":
        sample.f.loc[1] = sample.f.iloc[0]
    elif damage == "factor_duplicate":
        sample.af.loc[1] = sample.af.iloc[0]
    elif damage == "factor_invalid":
        sample.af.loc[0, "adj_factor"] = math.nan
    elif damage == "short":
        sample.af = sample.af.iloc[1:]
    elif damage == "factor_day":
        sample.af.loc[0, "trade_date"] = "20261230"
    elif damage == "quote_day":
        sample.f.loc[0, "trade_date"] = "2026-12-30"
    elif damage == "non_ipo":
        sample.basic.loc[4000, "list_date"] = "20261230"
    elif damage == "prior_history":
        sample.hist.loc[4000, "ts_code"] = IPO
    elif damage == "duplicate_basic":
        sample.basic.loc[1] = sample.basic.iloc[-1]
    elif damage == "missing_basic":
        sample.basic = sample.basic.iloc[:-1]
    elif damage == "wrong_alias":
        sample.f["code"] = sample.f.ts_code
        sample.f.loc[4000, "code"] = "920317.BJ"
    elif damage == "wrong_symbol":
        sample.basic["symbol"] = sample.basic.ts_code.str[:6]
        sample.basic.loc[4000, "symbol"] = "920317"
    elif damage == "sealed":
        (sample.root / "SHA256SUMS").touch()
    elif damage == "unknown_attempts":
        sample.receipt.clear()
    elif damage == "other_source":
        sample.receipt[0] = (*sample.receipt[0][:2], "other-provider", 1)
    elif damage == "exhausted":
        sample.receipt[0] = (*sample.receipt[0][:3], 3)
    elif damage == "many_gaps":
        for code in ("920111.BJ", "920112.BJ"):
            sample.f.loc[len(sample.f)] = dict(sample.f.iloc[-1], ts_code=code)
            sample.basic.loc[len(sample.basic)] = [code, COMPACT]
    with pytest.raises(ValueError):
        resolve(sample)
    assert not sample.calls


def test_last_permitted_factor_call_has_attempt_receipt(sample):
    sample.receipt[0] = (*sample.receipt[0][:3], 2)
    (sample.root / "attempts.txt").write_text(
        repr(("get_adj_factor", (DAY,), 1, "TimeoutError", DAY + "T20:00:04+08:00")) + "\n" + primary_attempt(2))
    resolve(sample)
    assert sample.receipt[-1][-1] == 3 and len(sample.calls) == 1
    with pytest.raises(ValueError):
        resolve(sample)
    assert len(sample.calls) == 1


def test_prior_day_in_same_batch_disproves_listing(sample):
    sample.frames.append(pd.DataFrame([dict(ts_code=IPO, trade_date="2026-12-30")]))
    with pytest.raises(ValueError, match="上市首日"):
        collect(sample)
    assert not sample.calls


@pytest.mark.parametrize("log", ["", "error", primary_attempt(2), primary_attempt() +
    repr(("get_stock_adj_factor_range", (IPO, DAY, DAY), 1, True, "tushare:adj_factor", 0, DAY)) +
    "\n" + primary_attempt(2)])
def test_incomplete_or_already_spent_log_blocks_even_if_success_receipt_says_one(sample, log):
    (sample.root / "attempts.txt").write_text(log)
    with pytest.raises(ValueError, match="次数"):
        collect(sample)
    assert not sample.calls


def test_two_ipo_gaps_reject_partial_supplement(sample):
    second = "920318.BJ"
    sample.f.loc[len(sample.f)] = dict(sample.f.iloc[-1], ts_code=second)
    sample.basic.loc[len(sample.basic)] = [second, COMPACT]
    # 首只返回正确，第二只返回第一只的代码，不能把首只计为已补齐的批次。
    with pytest.raises(ValueError, match=second):
        collect(sample)
    assert len(sample.calls) == 2 and len(sample.receipt) == 1
    pd.testing.assert_frame_equal(pd.read_pickle(sample.root / f"factor-raw-{DAY}.pkl"), sample.af)


def test_two_ipo_gaps_use_the_final_two_attempts_together(sample):
    second = "920318.BJ"
    sample.f.loc[len(sample.f)] = dict(sample.f.iloc[-1], ts_code=second)
    sample.basic.loc[len(sample.basic)] = [second, COMPACT]

    def query(api, **params):
        code = params["ts_code"]
        return [dict(sample.reference, ts_code=code, adj_factor=2.5 if code == IPO else 1.3)]

    sample.reg.get_provider("tushare")._query_records = query
    joined = collect(sample)
    assert joined.adj_factor.tail(2).tolist() == [2.5, 1.3]
    assert [r[3] for r in sample.receipt] == [1, 2, 3]


def test_prepare_only_changes_unstarted_retry_scripts(tmp_path, monkeypatch):
    run = tmp_path / DAY
    retry = run / "retry-203000"
    retry.mkdir(parents=True)
    (run / "SHA256SUMS").write_text("sealed\n")
    (run / "collect.py").write_text(COLLECTOR)
    (retry / "collect.py").write_text(COLLECTOR)
    (retry / "finalize.py").write_text(prepare.MARKER + "\n# 收盘低于30日均线\n")
    monkeypatch.setattr(prepare, "RUNS", tmp_path)
    monkeypatch.setattr(sys, "argv", ["prepare", "--run-date", DAY, "--input-by", "USER",
                                     "--retry-dir", retry.name])
    prepare.main()
    prepare.main()
    assert (retry / "collect.py").read_text() == prepare.collection_script(COLLECTOR)
    assert (run / "collect.py").read_text() == COLLECTOR
    assert (run / "SHA256SUMS").read_text() == "sealed\n"


def test_prepare_refuses_unrecognized_or_misplaced_factor_check():
    with pytest.raises(ValueError):
        prepare.collection_script(COLLECTOR.replace("f=f.merge", "f = f.merge"))
    with pytest.raises(ValueError):
        prepare.collection_script(prepare.collection_script(COLLECTOR).replace(
            "af=complete_listing_factors(", "wrong=complete_listing_factors("))
