"""后验窗口、缺失和比较样本的隔离测试。"""

import pytest
from services.market_followup.history import forward, regime
from services.market_followup.patterns import (
    classify,
    expectation,
    lifecycle,
    tape_patterns,
)


@pytest.mark.parametrize(
    "values,label",
    [
        ([(0, 1), (1, 0), (2, 1), (3, 2)], "主动带动候选"),
        ([(0, 0), (2, 1), (2, 1), (3, 2)], "被动跟随候选"),
        ([(0, 0), (2, 1), (3, 2), (3, 2)], "同步共振"),
        ([(1, 0), (1, 0), (1, 0), (1, 0)], "独立走强"),
    ],
)
def test_classification(values, label):
    assert classify(values, 6) == label
    assert classify(values, 2) is None


def test_forecast_history_gated():
    assert expectation({1: [0] * 30}, 2) is None
    assert expectation({1: [0] * 5, 2: [0] * 5, 3: [0] * 5}, 2) == (0, 2, "高于预期")


def test_missing_never_bridged():
    assert forward([1, None, 3], 3) is None
    assert forward([10, -10, 5], 2) == -1.0
    assert forward([10], 3) is None
    assert regime(1, None) is None
    assert lifecycle([(-1, -1), None, (1, 1)]) is None


def test_no_empty_tape_labels():
    assert tape_patterns([]) is None


def test_frozen_and_no_future_auction():
    from services.market_followup.studies import opening

    d, prev, c = "2026-12-11", "2026-12-10", "000001.SZ"
    selection = {
        "trade_date": d,
        "as_of_date": prev,
        "cutoff_at": d + "T09:15:00+08:00",
        "members": [{"code": c, "name": "甲", "previous_limit_up": True}],
    }
    source = {
        "selection": selection,
        "observations": {
            c: {"status": "matched", "trade_date": d, "price": 10.2, "pre_close": 10}
        },
        "independent_daily_reference": {
            c: {"trade_date": d, "code": c, "open": 10.2, "pre_close": 10}
        },
    }
    prior = [
        (day, {str(i): ("主板昨涨停", 0, "乙") for i in range(5)})
        for day in ("2026-12-08", "2026-12-09", prev)
    ]
    data = {"course-opening-auction": source}

    def run():
        return opening(data, d, prev, prior, lambda *_: None)[1]

    assert run()[0][3:] == [2, 0, 2, "高于预期", None, None]
    selection["cutoff_at"] = d + "T09:15:01+08:00"
    assert not run()
    selection["cutoff_at"] = d + "T09:15:00+08:00"
    source["reference_conflicts"] = {c: "不一致"}
    assert not run()


def test_tape_session_and_nonoverlap():
    def bar(t, a, b, total=100):
        return [
            {"time": t + second, "price": p, "amount": total / 2}
            for second, p in ((":00", a), (":03", b))
        ]

    assert not tape_patterns(bar("11:25", 100, 98) + bar("13:00", 98, 100))
    assert set(
        tape_patterns(
            bar("09:30", 100, 98)
            + bar("09:35", 98, 99.5)
            + bar("09:40", 99.5, 99, 50)
            + bar("09:45", 99, 99, 220)
        )
    ) == {"急跌后承接", "缩量回踩", "放量滞涨"}


@pytest.mark.parametrize(
    "points,label",
    [
        ([(0, 1), (0, 1), (0.5, 1)], "潜伏观察"),
        ([(0, 1), (0, 1), (1, 1)], "启动"),
        ([(0, 1), (1, 1), (2, 2)], "加速"),
        ([(0, 1), (1, 1), (-1, -1)], "分歧"),
        ([(0, 1), (-1, 1), (1, 1)], "修复"),
        ([(0, 1), (-1, 1), (-1, -1)], "退潮"),
    ],
)
def test_stages(points, label):
    assert lifecycle(points) == label


def test_roles_tie_and_no_unverified_laggard():
    from services.market_followup.private import tier
    from services.market_followup.studies import leading, transition

    codes = ("000001.SZ", "000002.SZ", "000003.SZ")
    frame = {
        "same_day": True,
        "lists": {"x": ("测试", dict.fromkeys(codes, "名称"))},
        "limits": {
            k: {"limit_times": n, "limit_times_verified": True}
            for k, n in zip(codes, [2, 2, 1], strict=True)
        },
    }
    assert leading(frame, "x") == set(codes[:2])
    assert tier(frame, "000003", set()) == "同题材后排"
    assert tier(frame, "000004", set()) == "未归组"
    assert transition(set(codes[:2]), set(codes[1:])) == "部分更替"
    frame["limits"][codes[0]]["limit_times_verified"] = False
    assert leading(frame, "x") is None
    assert tier(frame, "000003", set()) == "未归组"
    frame["same_day"] = False
    assert tier(frame, "000001", set()) == "未归组"


def test_chips_use_single_basis_and_require_all_dates(tmp_path, monkeypatch):
    from services.market_followup import studies

    monkeypatch.setattr(
        studies, "volume_rows", lambda *_: [{"code": "a", "name": "甲"}]
    )
    factors = {0: {"a": 1}, 1: {"a": 2}, 2: {"a": 2}}

    def reader(root, d, c):
        return {
            "missing": 0,
            "fallback": 0,
            "window_turnover_warning": False,
            "peak_price": [10, 5.1, 5.2][d],
            "concentration_70_pct": 10 - d,
        }

    def run():
        return studies.chips(tmp_path, [0, 1, 2], 2, reader, factors, lambda *_: None)[
            0
        ]

    assert run()[-1] == "连续收敛·峰上移"
    del factors[1]
    assert run()[-1] is None


def test_maturity_missing_and_continuation():
    from services.market_followup.studies import continuation, replay

    frames = {i: {"pct": {"a": 1}} for i in range(7)}
    data = {("模式", "全部"): {(i, "a") for i in range(7)}}
    row = replay(frames, list(frames), data)[0]
    assert "6/6" in row[3] and "上涨 100%" in row[3]
    assert "2/2" in row[5] and "未计算" in row[5]
    frames[3]["pct"] = {}
    assert "1/4" in replay(frames, list(frames), data)[0][4]
    points = [(i % 3, "高", 0, 1) for i in range(5)]
    assert continuation(points)[0][4:] == [0, 0, 100, 1]
    assert continuation(points[:-1])[0][4:] == [None] * 4


def test_sold_weighted_and_split_excludes_future(monkeypatch):
    from services.market_followup import private

    class Conn:
        def execute(self, *_):
            return [
                (acct, "0", "000001", "SZ", "样本", n, p)
                for acct, n, p in [(1, 100, 9), (1, 300, 11), (2, 100, 10)]
            ]

    quotes = {
        "0": ({}, {"000001.SZ": 1}),
        "1": ({"000001.SZ": 10.5}, {}),
        "3": ({}, {}),
    }
    monkeypatch.setattr(private, "adjusted", lambda _, day: quotes[day])
    rows = private.sold(Conn(), list("0123"), "0", [])
    assert rows[0][2:] == [10.5, 0, None, "未到期"]
    assert rows[1][2:] == [10, 5, None, "未到期"]


def test_earnings_announcement_date(tmp_path):
    from services.market_followup.crosscheck import profit
    from services.market_followup.sources import seal

    day = "2026-12-11"
    c = "000001.SZ"
    summary = {
        "status": "complete",
        "latest": {"end_date": "2026-09-30", "ann_date": "2026-12-12", "value": 11},
        "prior_year": {"end_date": "2025-09-30", "ann_date": "2025-10-18", "value": 10},
    }
    dest = tmp_path / "market-followup" / day / (c + ".income.json")

    def save():
        seal(
            dest,
            {
                "summary": summary,
                "source": "tushare:income",
                "trade_date": day,
                "code": c,
            },
            "test",
        )

    save()
    with pytest.raises(ValueError):
        profit(tmp_path, day, c)
    summary["latest"]["ann_date"] = day
    save()
    assert profit(tmp_path, day, c)[2] == 10


def test_option_rollover_and_minimum(tmp_path, monkeypatch):
    from services.market_followup import crosscheck

    monkeypatch.setattr(crosscheck, "DEFAULT_UNDERLYINGS", ["a"])

    def reader(root, day, code):
        return {
            "near_month": "次月" if day == 10 else "本月",
            "near_atm": {"atm_iv_pct": day + 1},
            "underlying_name": "测试",
            "spot_pct": 1,
            "complete": True,
        }

    assert crosscheck.option_context(tmp_path, list(range(11)), reader, [])[0][3:] == [
        None,
        10,
        100,
        None,
    ]
    assert (
        crosscheck.option_context(tmp_path, list(range(10)), reader, [])[0][5] is None
    )


def test_private_reason_escaped_and_public_has_no_ledger(tmp_path):
    from services.market_followup.private import reasons
    from services.market_followup.report import calculate, render, table

    rows = reasons(
        [{"name": "样本", "code": "a", "entry_reason": "<script>个人原文</script>"}],
        {},
        [1, 2],
    )
    output = table({"title": "测试", "columns": ["理由"], "rows": rows, "note": "本地"})
    assert "个人原文" in output and "<script>" not in output
    (tmp_path / "private.html").write_text(output)
    assert "个人原文" not in render(calculate(tmp_path, "2026-12-11", "2026-12-10"))


def test_no_transition_when_previous_leader_lacks_turnover():
    from services.market_followup.studies import track

    def frame(turnover):
        return {
            "lists": {"x": ("题材", {"a": "甲", "b": "乙"})},
            "limits": None,
            "pct": {"a": 1, "b": 2},
            "amount": turnover,
        }

    data = {0: frame({"a": 3, "b": 2}), 1: frame({"b": 4})}
    signals = []
    _, roles = track(data, [0, 1], 1, {}, lambda mode, _: signals.append(mode))
    assert roles[2][-2:] == ["2/2 → 1/2", None]
    assert "上涨容量退出" not in signals and "上涨容量新进入" not in signals
    data[1]["amount"]["a"] = 3
    assert track(data, [0, 1], 1, {}, lambda *_: None)[1][2][-1] == "全部更替"


def test_left_warmup_keeps_baseline_when_window_rolls(tmp_path, monkeypatch):
    from services.market_followup import studies

    def load(root, key, d):
        return {"d": d}

    def basket(data, d, prev):
        return {
            str(i): ("主板", 4 if d <= 7 else 2 if d == 11 else 0, "样本")
            for i in range(5)
        }

    monkeypatch.setattr(studies, "basket", basket)
    monkeypatch.setattr(studies, "load", load)
    monkeypatch.setattr(studies, "sample", lambda *_: ({}, 0))
    monkeypatch.setattr(studies, "auction", lambda *_: [])

    def run(first):
        return studies.evaluate(
            tmp_path, {}, list(range(first, first + 36)), {}, None, {}
        )[2]

    for first in (0, -1):
        records = run(first)
        assert min(row[1] for row in records) == first + 11
        assert [row[0] for row in records if row[1] == 11] == ["竞价·低于预期"] * 5


def test_disclosures_fail_closed(tmp_path):
    from services.market_followup.crosscheck import research_day, risk, stock_margin

    d = "2026-12-11"
    assert not research_day(d, [])
    row = {"stock_code": "000001", "date": d, "institution": "券商"}
    assert research_day(d, [row])
    assert not research_day(d, [row, {**row, "date": "2026-12-10"}])
    assert not research_day(d, [{**row, "institution": ""}])
    m = {
        "trade_date": "20261211",
        "ts_code": "a",
        "code": "a",
        "rzmre": 10000,
        "rzche": 20000,
    }
    assert stock_margin({d: [m]}, [d]) == {"a": d + " -1.0"}
    assert stock_margin({d: [m, m]}, [d]) == {}
    frames = {
        i: {
            "indices": {"shanghai": -1},
            "up": None,
            "etf": [],
            "margin": {"trade_date": i, "total_rzye_yi": i},
        }
        for i in (1, 2)
    }
    assert not risk(tmp_path, frames, [1, 2], [])


def test_corrupt_payload_rejected():
    import hashlib
    import json

    from services.market_followup.history import raw_rows

    d = "2026-12-11"
    body = json.dumps({"interface_name": "daily_basic", "biz_date": d, "rows": [{}]})
    sha = hashlib.sha256(body.encode()).hexdigest()

    class Fake:
        def execute(self, *_):
            return [(d, d, body, sha, 1)] * 2

    assert raw_rows(Fake(), "daily_basic", d, d) == {}

    class Damaged:
        def execute(self, *_):
            return [(d, d, body + " ", "bad", 1)]

    assert raw_rows(Damaged(), "daily_basic", d, d) == {}
