import pandas as pd
import pytest
from types import SimpleNamespace

from tools.factor_cache import align_beijing


def sample():
    rows = [dict(ts_code="920227.BJ", trade_date=f"2026-10-{day}",
                 adj_factor=v, pre_close=10., close=10., pct_chg=0.)
            for day, v in [(22, 1000.), (23, 1000.), (26, 1000.), (27, 1.)]]
    ref = [dict(r, adj_factor=1.) for r in rows]
    def query(api, **kw):
        return [r for r in ref if kw["start_date"] <= r["trade_date"].replace("-", "") <= kw["end_date"]]
    return pd.DataFrame(rows, index=[1, 1, 2, 2]), SimpleNamespace(_query_records=query), ref


def test_two_bases_reconcile_without_overwriting_original():
    first, tp, _ = sample()
    second = first.copy()
    second.iloc[1, second.columns.get_loc("adj_factor")] = 1.
    for f in (first, second):
        receipt = []
        x = align_beijing(f, provider=tp, receipt=receipt)
        assert len(receipt) == 1 and "920227.BJ" in receipt[0][1]
        assert x.adj_factor.tolist() == [1.]*4 and x.index.equals(f.index)
        assert x.source_adj_factor.equals(f.adj_factor)
        assert align_beijing(x, provider=tp).equals(x)


@pytest.mark.parametrize("damage", ["missing", "conflict", "identity", "change", "pct", "duplicate"])
def test_cache_never_guesses(damage):
    frame, tp, ref = sample()
    if damage == "missing":
        ref.pop()
    elif damage == "conflict":
        ref.append(dict(ref[-1], adj_factor=5))
    elif damage == "identity":
        ref[-1]["ts_code"] = "920008.BJ"
    elif damage == "change":
        ref[-1]["adj_factor"] = 2.
    elif damage == "pct":
        frame["pct_chg"] = 1.2
    else:
        frame = pd.concat([frame,frame])
    with pytest.raises(ValueError):
        align_beijing(frame, provider=tp)


def test_real_ex_date_is_untouched():
    frame, tp, _ = sample()
    frame["adj_factor"] = [1., 1., 1., 2.]
    frame["pre_close"] = [10., 10., 10., 5.]
    frame["close"] = [10., 10., 10., 5.]
    assert align_beijing(frame, provider=tp).equals(frame)


def test_real_dividend_with_unexplained_scale_change_is_rejected():
    f, tp, _ = sample()
    f["pre_close"] = f["close"] = [10., 10., 10., 5.]
    with pytest.raises(ValueError, match="涉及除权"):
        align_beijing(f, provider=tp)


@pytest.mark.parametrize("mismatch", [True, False])
def test_missing_previous_close_needs_same_daily_quote(mismatch):
    f, tp, ref = sample()
    for key in ("open", "high", "low"):
        f[key] = 10.
    f["pre_close"] = float("nan")
    quote = dict(ref[-1], open=10., high=11. if mismatch else 10., low=10.)
    tp.get_stock_daily_range = lambda *args: SimpleNamespace(
        success=True, source="tushare:daily", data=[quote])
    if mismatch:
        with pytest.raises(ValueError, match="补核日线"):
            align_beijing(f, provider=tp)
    else:
        receipt = []
        out = align_beijing(f, provider=tp, receipt=receipt)
        assert out.pre_close.iloc[-1] == 10. and f.pre_close.isna().all()
        assert [r[0] for r in receipt] == ["get_stock_daily_range", "adj_factor"]


def test_unverified_cache_leaves_failure_receipt(tmp_path, monkeypatch):
    from tools import course_models
    from tools.factor_cache import align_for_run
    f, tp, ref = sample()
    ref.pop()
    monkeypatch.setattr(course_models, "_init_tushare_provider", lambda: tp)
    with pytest.raises(ValueError):
        align_for_run(f, receipt=["earlier call"], folder=tmp_path)
    failure = (tmp_path / "factor-check-failure.log").read_text()
    assert "source_failed" in failure and "920227.BJ" in failure and "earlier call" not in failure


def test_cache_hooks_are_idempotent_and_do_not_touch_sealed_history(tmp_path):
    from tools.volume_buildup_prepare_cache import prepare
    from tools.tgb_wide_range_prepare import collection_script, MARKER
    source = tmp_path / "assemble_cache.py"
    source.write_text("daily = pd.concat([hist, quotes])\nassert sha(history_path) == history_hash\n"
                      "provenance = dict(input_by=user)\n")
    prepare(tmp_path)
    prepare(tmp_path)
    assert source.read_text().count("daily = align_for_run(daily, receipt=factor_checks,") == 1
    assert source.read_text().count("factor_checks=factor_checks") == 1
    (tmp_path / "cache").mkdir()
    (tmp_path / "cache/daily.pkl").touch()
    with pytest.raises(ValueError):
        prepare(tmp_path)
    text = MARKER + "\nok=legacy_match and ma30_pass\na.to_pickle(root/'daily.pkl')\n"
    patched = collection_script(text)
    assert patched == collection_script(patched)
    assert patched.index("align_for_run(a, receipt=receipt, folder=root)") < patched.index("a.to_pickle")
