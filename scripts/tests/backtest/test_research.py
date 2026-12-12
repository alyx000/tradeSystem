from dataclasses import replace

import pytest
from backtest.data.point_in_time import Market, local

from .conftest import DAYS, A
from .test_portfolio import stock


def test_factor_input_uses_last_available_signal_and_dated_price(source):
    from backtest.research import FactorSpec, feature_frame

    s = stock(5)
    with Market(source, DAYS[0], DAYS[-1]) as m:
        assert feature_frame(m, [s], as_of=local(DAYS[5], "14:50")).empty
        df = feature_frame(m, [s], as_of=s.available_at)
        assert df.index.names == ["datetime", "instrument", "signal_id"]
        assert next(iter(df.index)) == (s.available_at, A, s.key)
        assert df.iloc[0]["above_ma5"] and df.iloc[0]["advance_share"] == 0.6
        assert not {
            "t1",
            "label",
            "name",
            "price",
            "future_return",
            "actor",
            "signals",
        }.intersection(df.columns)
        assert len(df.columns) == len(FactorSpec().fields)
        later = replace(s, batch="other", available_at=local(DAYS[5], "14:52"))
        assert feature_frame(m, [later, s], as_of=later.available_at).shape[0] == 2
        with pytest.raises(ValueError):
            feature_frame(m, [s, s], as_of=s.available_at)
        with pytest.raises(ValueError):
            feature_frame(m, [s], as_of=local("2026-12-14", "10:00"))
        assert feature_frame(
            m, [replace(s, status="partial")], as_of=s.available_at
        ).empty


@pytest.mark.parametrize(
    "bad", ["t5", "label", "close", "open", "os.system('bad')", "prior_pct + 1"]
)
def test_research_feature_whitelist(bad):
    from backtest.research import FactorSpec

    with pytest.raises(ValueError):
        FactorSpec(fields=("prior_pct", bad))
    with pytest.raises(ValueError):
        FactorSpec(fields=("prior_pct", "prior_pct"))
